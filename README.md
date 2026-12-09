# vnc-use

**让 AI 在后台操作虚拟机，不抢你的鼠标。**

通过 VNC 把虚拟机桌面接入 Claude 等 AI 助手。AI 在虚拟机里操作，你继续使用电脑；虚拟机窗口可以打开查看，也可以在后台运行。

- **宿主机照常用**：键鼠事件直接发送给虚拟机，宿主机无需保持 VMware 前台。
- **完整桌面操作**：截图、点击、拖拽、滚动、文字输入和快捷键。
- **每步都有反馈**：操作后返回新截图，自动换算截图坐标。
- **轻量接入**：两个 MCP 工具，复用 VNC 连接；运行依赖只有 Pillow 和 PyCryptodome。

## 安装

把这句话发给 AI：

> 请把 [vnc-use](https://github.com/ShuangjieGao/vnc-use) 安装并接入当前助手，连接我的虚拟机。

<details>
<summary>手动安装与 MCP 配置</summary>

需要 Python 3.10+、已开启的 VNC 服务端，以及支持图片工具结果的 AI 客户端。

```sh
git clone https://github.com/ShuangjieGao/vnc-use.git
cd vnc-use
python -m pip install .
```

将以下配置加入 MCP 客户端，替换程序和密码文件的路径：

```json
{
  "mcpServers": {
    "vnc-use": {
      "command": "vnc-use",
      "args": [
        "--host", "127.0.0.1",
        "--port", "5900",
        "--password-file", "/absolute/path/vnc-password.txt"
      ]
    }
  }
}
```

Windows 的 `command` 可填写 Python 环境中 `vnc-use.exe` 的绝对路径。密码文件保存 VNC 密码；也可通过环境变量 `VNC_PASSWORD` 提供。

</details>

<details>
<summary>VMware 开启 VNC</summary>

将虚拟机正常关机，备份 `.vmx`，添加以下配置后启动：

```ini
RemoteDisplay.vnc.enabled = "TRUE"
RemoteDisplay.vnc.ip = "127.0.0.1"
RemoteDisplay.vnc.port = "5900"
RemoteDisplay.vnc.password = "CHANGEIT"
```

将 `CHANGEIT` 换成自己的密码，与 MCP 使用的密码一致。

</details>

## 工具

| 工具 | 功能 |
| --- | --- |
| `computer` | 截图、移动、点击、拖拽、滚动、输入、快捷键、等待 |
| `vnc_status` | 连接状态与桌面尺寸 |

让 AI 先截图，再使用图中的坐标操作。同一虚拟机内，人工与 AI 共享桌面；宿主机鼠标独立。

## 连接与兼容

支持 RFB 3.3 / 3.7 / 3.8、None / VNC Password 认证、Raw / CopyRect 编码。经典 VNC 密码前 8 个字节生效，流量未加密，使用本机连接或 SSH 隧道。

中文输入取决于服务端和来宾输入法。输入节奏通过 `--type-delay` 调整，默认 65 毫秒/字符；截图最长边默认 1280 像素，可用 `--max-size` 调整。

## 验证

已通过 Claude + VMware + Windows 11 实测，完成记事本输入和截图核对；10 次 VNC 指针移动均未改变宿主机鼠标坐标。Windows、Ubuntu 的 13 项协议测试通过。

```sh
python -m unittest discover -s tests -v
```

## English

**Let AI operate a VM in the background while you keep using your mouse.**

vnc-use connects an AI assistant to a VNC desktop through MCP. It supports screenshots, clicks, dragging, scrolling, typing, and key chords. Each action returns a fresh screenshot. Input goes directly to the guest; the host desktop stays available.

Install with `python -m pip install .` and add the MCP configuration above. Requires Python 3.10+, a VNC server, and an image-capable MCP client. Use loopback or an SSH tunnel for classic VNC. Unicode input depends on the server and guest input method.

## License & references

[MIT](LICENSE) · [RFB protocol](https://www.rfc-editor.org/rfc/rfc6143.html) · [MCP](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [Computer use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool) · [VMware reference](https://github.com/T-R-I-T-E-J/vmware-mcp)
