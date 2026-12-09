"""RFB 3.3/3.7/3.8 client. Protocol reference: RFC 6143.

Only requests Raw/CopyRect encoding, avoiding a second desktop automation stack.
All input goes to the RFB connection; no host input or clipboard APIs are used.
"""
from __future__ import annotations

import socket
import select
import struct
import time
from PIL import Image


class RFBError(Exception):
    pass


MAX_PIXELS = 16_777_216
MAX_TEXT = 1_048_576


class RFBClient:
    def __init__(self, host: str, port: int, password: str = "", timeout: float = 10):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self.sock = None
        self.image = None
        self.name = ""
        self.width = self.height = 0
        self.pointer = (0, 0)
        self.held_keys = set()
        self.button_mask = 0

    def read(self, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            data = self.sock.recv(size - len(chunks))
            if not data:
                raise RFBError("VNC connection closed")
            chunks.extend(data)
        return bytes(chunks)

    def send(self, data: bytes):
        self.sock.sendall(data)

    def reason(self) -> str:
        size, = struct.unpack("!I", self.read(4))
        if size > MAX_TEXT:
            raise RFBError("VNC failure message is too large")
        return self.read(size).decode("utf-8", "replace")

    def connect(self):
        if self.sock:
            return
        try:
            self.sock = socket.create_connection((self.host, self.port), self.timeout)
            self.sock.settimeout(self.timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            banner = self.read(12)
            if not banner.startswith(b"RFB 003.") or banner[11:] != b"\n":
                raise RFBError("Unsupported RFB version")
            minor = int(banner[8:11])
            version = 8 if minor >= 8 else 7 if minor >= 7 else 3
            self.send(f"RFB 003.{version:03d}\n".encode("ascii"))
            if version == 3:
                security, = struct.unpack("!I", self.read(4))
                if security == 0:
                    raise RFBError(self.reason())
            else:
                count = self.read(1)[0]
                if count == 0:
                    raise RFBError(self.reason())
                offered = self.read(count)
                # A supplied password must not silently fall back to unauthenticated access.
                security = 2 if self.password and 2 in offered else 1 if not self.password and 1 in offered else 2 if 2 in offered else 0
                if not security:
                    raise RFBError("Server requires an unsupported VNC security type")
                self.send(bytes([security]))
            if security == 2:
                from Crypto.Cipher import DES
                if not self.password:
                    raise RFBError("VNC password required; configure --password-file or VNC_PASSWORD")
                raw = self.password.encode("latin-1")[:8].ljust(8, b"\0")
                key = bytes(int(f"{b:08b}"[::-1], 2) for b in raw)
                self.send(DES.new(key, DES.MODE_ECB).encrypt(self.read(16)))
            elif security != 1:
                raise RFBError(f"Unsupported security type {security}")
            elif self.password:
                raise RFBError("A password was configured but the server offers unauthenticated access")
            if version >= 8 or security == 2:
                status, = struct.unpack("!I", self.read(4))
                if status:
                    raise RFBError(self.reason() if version >= 8 else "VNC authentication failed")
            self.send(b"\x01")  # Shared desktop: do not evict other VNC viewers.
            header = self.read(24)
            self.resize(*struct.unpack("!HH", header[:4]))
            name_length, = struct.unpack("!I", header[20:])
            if name_length > MAX_TEXT:
                raise RFBError("Desktop name is too large")
            self.name = self.read(name_length).decode("utf-8", "replace")
            pixel_format = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            self.send(b"\0\0\0\0" + pixel_format)
            encodings = (0, 1, -223, -224)  # Raw, CopyRect, DesktopSize, LastRect
            self.send(struct.pack("!BBH4i", 2, 0, len(encodings), *encodings))
        except Exception:
            self.close()
            raise

    def resize(self, width: int, height: int):
        if not width or not height or width * height > MAX_PIXELS:
            raise RFBError("Unsupported desktop dimensions")
        self.width, self.height = width, height
        self.image = Image.new("RGB", (width, height))

    def screenshot(self) -> Image.Image:
        self.connect()
        # VMware may suppress repeated full updates on a static desktop. Reapply
        # our pixel format before requesting a full frame to invalidate its cache.
        # This preserves the socket and never replays keyboard or pointer input.
        pixel_format = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        self.send(b"\0\0\0\0" + pixel_format)
        self.send(struct.pack("!BBHHHH", 3, 0, 0, 0, self.width, self.height))
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            kind = self.read(1)[0]
            if kind == 0:
                _, count = struct.unpack("!BH", self.read(3))
                resized = False
                pixels = False
                for _ in range(count):
                    x, y, width, height, encoding = struct.unpack("!HHHHi", self.read(12))
                    if encoding == -224:
                        break
                    if encoding == -223:
                        self.resize(width, height)
                        resized = True
                        continue
                    if x + width > self.width or y + height > self.height:
                        raise RFBError("Framebuffer rectangle exceeds desktop bounds")
                    if encoding == 0:
                        if width and height:
                            patch = Image.frombytes("RGB", (width, height), self.read(width * height * 4), "raw", "BGRX")
                            self.image.paste(patch, (x, y))
                            pixels = True
                    elif encoding == 1:
                        sx, sy = struct.unpack("!HH", self.read(4))
                        if sx + width > self.width or sy + height > self.height:
                            raise RFBError("CopyRect source exceeds desktop bounds")
                        patch = self.image.crop((sx, sy, sx + width, sy + height))
                        self.image.paste(patch, (x, y))
                        pixels = True
                    else:
                        raise RFBError(f"Server sent unrequested encoding {encoding}")
                if resized:
                    self.send(struct.pack("!BBHHHH", 3, 0, 0, 0, self.width, self.height))
                    continue
                if pixels:
                    # Consoles can queue several updates while input is being
                    # processed. Consume already available updates so a tool
                    # result does not show an older selection or half-typed text.
                    if select.select([self.sock], [], [], 0.05)[0]:
                        continue
                    return self.image.copy()
                # Some servers produce an empty update while waking the display.
                self.send(struct.pack("!BBHHHH", 3, 0, 0, 0, self.width, self.height))
            elif kind == 2:  # Bell
                continue
            elif kind == 3:  # ServerCutText. Never copy it to the host clipboard.
                self.read(3)
                size, = struct.unpack("!I", self.read(4))
                if size > MAX_TEXT:
                    raise RFBError("Clipboard message too large")
                self.read(size)
            else:
                raise RFBError(f"Unexpected VNC server message {kind}")
        raise RFBError("No framebuffer update before deadline")

    def pointer_event(self, x: int, y: int, buttons: int = 0):
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError("Pointer coordinates are outside the desktop")
        self.send(struct.pack("!BBHH", 5, buttons, x, y))
        self.pointer, self.button_mask = (x, y), buttons

    def key_event(self, keysym: int, down: bool):
        self.send(struct.pack("!BBHI", 4, int(down), 0, keysym))
        if down:
            self.held_keys.add(keysym)
        else:
            self.held_keys.discard(keysym)

    def release(self):
        if self.sock:
            try:
                for key in list(self.held_keys):
                    self.key_event(key, False)
                if self.button_mask:
                    self.pointer_event(*self.pointer, 0)
            except (OSError, RFBError):
                pass

    def close(self):
        self.release()
        if self.sock:
            self.sock.close()
        self.sock, self.image = None, None


KEYS = {
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B,
    "esc": 0xFF1B, "backspace": 0xFF08, "delete": 0xFFFF, "insert": 0xFF63,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "shift": 0xFFE1, "shift_l": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3,
    "alt": 0xFFE9, "super": 0xFFEB, "win": 0xFFEB, "meta": 0xFFEB,
    "space": 0x20, "plus": 0x2B, "capslock": 0xFFE5,
}
KEYS.update({f"f{i}": 0xFFBD + i for i in range(1, 25)})


def keysym(text: str) -> int:
    if text.lower() in KEYS:
        return KEYS[text.lower()]
    if len(text) == 1:
        value = ord(text)
        return value if value < 256 else 0x01000000 | value
    raise ValueError(f"Unknown key {text!r}; use Ctrl+L, Alt+F4, Win+R, Enter, etc.")
