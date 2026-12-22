# 参与贡献

欢迎提 issue 和 PR。

## 报问题

请写清楚：

- 用的是哪家邮箱（腾讯企业邮箱、阿里企业邮箱、网易企业邮箱、QQ、163 等）
- 在哪个 AI 平台上用、怎么调用的（千问办公的「本地程序（CLI）」，还是自己跑命令行 / MCP）
- 原样的报错和 `hint`，以及 `mail-agent-cli __diagnose` 的输出（只有本机配置信息，不含密码和邮件内容）

**不要**贴邮箱密码、客户端专用密码、真实邮件内容或别人的邮箱地址。

## 改代码

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
uv run pyright mcp_email_server
```

- 每个行为改动都要配测试；单元测试不能依赖真实的 IMAP / SMTP 服务器。
- 和上游 [mcp-email-server](https://github.com/Wh1isper/mcp-email-server) 行为不同的地方，用 `Fork:` 注释写明原因（多半是某家邮箱或某个平台的特殊情况），方便以后合并上游。
- 测试数据只用 `example.com.cn` 这类示例域名和虚构姓名。
- 改了设置页前端，运行 `uv run python dev/build_frontend.py`（需要 Node.js），把 `mcp_email_server/web_ui/static/` 和 `frontend/embedded-assets.json` 一起提交。
- 改了给 AI 看的帮助文字（`mcp_email_server/agent_cli.py` 里的 DESCRIPTION），要保持简短、中文、准确。

## 打包

```powershell
uv run python dev/build_exe.py
```

发布前确认打出来的 exe 是 Windows x64（PE 头机器类型 0x8664）。用 AnyCPU 编译的启动器会被千问办公判成平台不符。

更细的开发规范见 [AGENTS.md](AGENTS.md)。
