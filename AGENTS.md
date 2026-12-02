# Agent 接入 Forgejo MCP

本文件适用于整个仓库。先用 [README](README.md) 了解安装和登录，再按 [宿主说明](docs/hosts.md) 核对配置入口。以下步骤用于用户请求接入时。

1. 以用户明确指定的宿主为准，否则看本次会话的宿主与对应 CLI/profile。共用电脑可能安装多个宿主，确认当前实际使用的一个。云端或无本地 stdio 的会话，把三条本机安装命令和该宿主的最短配置步骤给用户。
2. Codex 优先走 README 的 `codex plugin marketplace add` 和 `codex plugin add`，确认 **Forgejo MCP** 出现在「自定义 → 插件 → 已安装」。安装账号工具和接入其余四端用 README 的 `uv tool install` 和 `forgejo-mcp hosts install <宿主>`。需要原生配置片段时，用 `forgejo-mcp hosts show <宿主>`，按宿主说明合并同名条目，保留其他 MCP 项。
3. 运行 `forgejo-mcp doctor`。重载宿主 MCP 后，在该宿主调用 `forgejo_status`。向用户说明实际验证到了哪一步。
4. 需要登录、重新授权或换令牌时，请用户在本地交互终端运行 `forgejo-mcp accounts add` 或 `forgejo-mcp accounts login <别名>`。OAuth 先一次给齐 README 的设置路径、应用名、回调 URI 和公共客户端选项。PAT 通过终端隐藏输入。不要接收用户的令牌、授权码、客户端密钥或 OAuth 回调 URL。
5. 用户明确选择账号后才切换，涉及特定账号的调用携带 `account` 别名。权限以 Forgejo 响应为准。用户要求验收时按 README 选真实有权和无权仓库，写入只用已授权的测试仓。

修改连接器前，读 README 中索引的项目约定。提交前运行测试，从干净安装核对 stdio 与变更涉及的宿主。对外资料只使用公开示例地址和脱敏结果。
