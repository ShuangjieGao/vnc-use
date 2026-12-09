"""Exercise real RFB packets over loopback, including authentication and input."""
import json
import socket
import struct
import subprocess
import sys
import threading
import unittest
from Crypto.Cipher import DES

from vnc_use.rfb import RFBClient, RFBError, keysym
from vnc_use.server import Computer


class Desktop:
    def __init__(self, password="", version=8, extra_frame=False):
        self.password, self.version = password, version
        self.extra_frame = extra_frame
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.events = []
        self.error = None
        self.closed = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def read(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.conn.recv(n-len(buf))
            if not chunk:
                raise EOFError
            buf += chunk
        return buf

    def run(self):
        try:
            self.conn, _ = self.listener.accept()
            self.conn.settimeout(5)
            # Deliberately fragment the banner to exercise recv_exact.
            self.conn.sendall(b"RFB 003.")
            self.conn.sendall(f"{self.version:03d}\n".encode())
            self.read(12)
            sec = 2 if self.password else 1
            self.conn.sendall(struct.pack("!I", sec) if self.version == 3 else bytes([1, sec]))
            if self.version != 3:
                assert self.read(1) == bytes([sec])
            if sec == 2:
                challenge = bytes(range(16))
                self.conn.sendall(challenge)
                raw = self.password.encode()[:8].ljust(8, b"\0")
                key = bytes(int(f"{b:08b}"[::-1], 2) for b in raw)
                expected = DES.new(key, DES.MODE_ECB).encrypt(challenge)
                if self.read(16) != expected:
                    self.conn.sendall(struct.pack("!II", 1, 3) + b"bad")
                    return
            if self.version >= 8 or sec == 2:
                self.conn.sendall(struct.pack("!I", 0))
            assert self.read(1) == b"\x01"
            pf = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            self.conn.sendall(struct.pack("!HH", 160, 80)+pf+struct.pack("!I", 4)+b"Test")
            while not self.closed:
                kind = self.read(1)[0]
                if kind == 0:
                    self.read(19)
                elif kind == 2:
                    _, n = struct.unpack("!BH", self.read(3))
                    self.read(n*4)
                elif kind == 3:
                    self.read(9)
                    # A clipboard event and bell may precede a framebuffer update.
                    frame = b"\x02\x03\0\0\0"+struct.pack("!I", 3)+b"abc"
                    frame += struct.pack("!BBH", 0, 0, 1)+struct.pack("!HHHHi", 0, 0, 160, 80, 0)
                    frame += b"\x11\x22\x33\0"*(160*80)
                    if self.extra_frame:
                        frame += struct.pack("!BBH", 0, 0, 1)+struct.pack("!HHHHi", 0, 0, 160, 80, 0)+b"\x55\x66\x77\0"*(160*80)
                    self.conn.sendall(frame)
                elif kind == 4:
                    down, _, value = struct.unpack("!BHI", self.read(7))
                    self.events.append(("key", down, value))
                elif kind == 5:
                    mask, x, y = struct.unpack("!BHH", self.read(5))
                    self.events.append(("pointer", mask, x, y))
                else:
                    raise AssertionError(kind)
        except (EOFError, ConnectionError, OSError):
            pass
        except Exception as exc:
            self.error = repr(exc)

    def close(self):
        self.closed = True
        if hasattr(self, "conn"):
            self.conn.close()
        self.listener.close()
        self.thread.join(1)


class VNCProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = Desktop(password="testpass")
        self.client = RFBClient("127.0.0.1", self.server.port, "testpass", timeout=2)
        self.computer = Computer(self.client, max_size=80, settle=0)

    def tearDown(self):
        self.client.close()
        self.server.close()
        self.assertIsNone(self.server.error)

    def test_auth_framebuffer_and_pixel_format(self):
        im = self.client.screenshot()
        self.assertEqual(im.size, (160, 80))
        self.assertEqual(im.getpixel((90, 20)), (0x33, 0x22, 0x11))

    def test_click_scaling_and_buttons(self):
        self.computer.call({"action":"screenshot"})
        result = self.computer.call({"action":"right_click", "coordinate":[40,20]})
        self.assertEqual(result["content"][0]["type"], "image")
        self.assertIn(("pointer",4,80,40), self.server.events)
        self.assertIn(("pointer",0,80,40), self.server.events)

    def test_drag_and_scroll(self):
        self.computer.call({"action":"screenshot"})
        self.computer.call({"action":"left_click_drag", "start_coordinate":[1,2], "coordinate":[10,20], "duration":0})
        self.computer.call({"action":"scroll", "coordinate":[10,20], "scroll_direction":"down", "scroll_amount":2})
        self.assertIn(("pointer",1,2,4),self.server.events)
        self.assertIn(("pointer",1,20,40),self.server.events)
        self.assertEqual(self.server.events.count(("pointer",16,20,40)),2)
        self.assertEqual(self.client.button_mask,0)

    def test_keys_release_and_unicode_packets(self):
        self.computer.call({"action":"key", "text":"Ctrl+A"})
        self.assertIn(("key",1,keysym("Ctrl")),self.server.events)
        self.assertIn(("key",0,keysym("Ctrl")),self.server.events)
        self.computer.call({"action":"type", "text":"a\n中"})
        self.assertIn(("key",1,0x01004E2D),self.server.events)
        self.assertEqual(self.client.held_keys,set())

    def test_uppercase_and_symbols_include_shift(self):
        self.computer.call({"action":"type", "text":"A!a"})
        self.assertEqual(self.server.events.count(("key",1,keysym("Shift"))),2)
        self.assertEqual(self.server.events.count(("key",0,keysym("Shift"))),2)
        self.assertEqual(self.client.held_keys,set())

    def test_static_frame_repeated_requests(self):
        for _ in range(3):
            self.assertEqual(self.client.screenshot().getpixel((0,0)),(0x33,0x22,0x11))

    def test_bad_coordinates_send_no_pointer_input(self):
        self.computer.call({"action":"screenshot"})
        with self.assertRaises(ValueError):
            self.computer.call({"action":"left_click", "coordinate":[80,0]})
        self.assertEqual(self.server.events,[])

    def test_validation_rejects_unknown_keys_and_bad_wait(self):
        for args in [{"action":"shell"},{"action":"wait","duration":float("nan")},{"action":"type","text":""},{"action":"screenshot","host":"other"}]:
            with self.assertRaises(ValueError):
                self.computer.call(args)

    def test_wrong_password_rejected(self):
        other = RFBClient("127.0.0.1", self.server.port, "wrong", timeout=2)
        with self.assertRaises(RFBError):
            other.connect()
        self.assertIsNone(other.sock)


class CompatibilityTests(unittest.TestCase):
    def test_returns_latest_of_queued_frames(self):
        server = Desktop(extra_frame=True)
        client = RFBClient("127.0.0.1",server.port,timeout=2)
        try:
            self.assertEqual(client.screenshot().getpixel((0,0)),(0x77,0x66,0x55))
        finally:
            client.close()
            server.close()
        self.assertIsNone(server.error)

    def test_rfb_37_password(self):
        server = Desktop(password="testpass",version=7)
        client = RFBClient("127.0.0.1",server.port,"testpass",timeout=2)
        try:
            self.assertEqual(client.screenshot().size,(160,80))
        finally:
            client.close()
            server.close()
        self.assertIsNone(server.error)

    def test_rfb_33_no_auth(self):
        server = Desktop(version=3)
        client = RFBClient("127.0.0.1",server.port,timeout=2)
        try:
            self.assertEqual(client.screenshot().size,(160,80))
        finally:
            client.close()
            server.close()
        self.assertIsNone(server.error)

    def test_mcp_stdio_discovery_and_error(self):
        requests=[{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}, {"jsonrpc":"2.0","method":"notifications/initialized"}, {"jsonrpc":"2.0","id":2,"method":"tools/list"}, {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"computer","arguments":{"action":"wrong"}}}]
        proc=subprocess.run([sys.executable,"-m","vnc_use.server"],input="\n".join(map(json.dumps,requests))+"\n",text=True,capture_output=True,timeout=10)
        responses=[json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(len(responses),3)
        self.assertEqual(responses[0]["result"]["protocolVersion"],"2025-03-26")
        self.assertEqual([t["name"] for t in responses[1]["result"]["tools"]],["computer","vnc_status"])
        self.assertTrue(responses[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
