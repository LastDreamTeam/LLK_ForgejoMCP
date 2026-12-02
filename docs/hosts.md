# 五个宿主的原生 MCP 接入

在实际运行宿主的机器上安装连接器，再执行一次对应命令。Codex、Antigravity、Cursor、Hermes 和 DSH 共用同一个本地 stdio 服务。以下命令只注册启动器，Forgejo 登录在本机单独完成。

| 宿主 | 安装 | 在宿主验证 |
| --- | --- | --- |
| Codex App、CLI 或 IDE 扩展 | [添加原生市场并安装 Forgejo MCP](../README.md#codex-原生插件)，或用 `forgejo-mcp hosts install codex` | 重开 Codex，在「自定义 → 插件 → 已安装」确认 **Forgejo MCP**，新会话调用 `forgejo_status`。 |
| Antigravity App、IDE 或 CLI | `forgejo-mcp hosts install antigravity` | App 在 Customizations → Installed 查看，IDE 在 Manage MCP Servers 刷新，CLI 用 `/mcp`。看到工具后调用 `forgejo_status`。 |
| Cursor 本地桌面或本地 Agent CLI | `forgejo-mcp hosts install cursor` | 在 Customize → MCP 刷新，或在本地 CLI 用 `/mcp list`。启用后调用 `forgejo_status`。 |
| Hermes Agent | `forgejo-mcp hosts install hermes` | 运行 `hermes mcp test forgejo-mcp` 核对工具发现。启动新会话后调用 `forgejo_status`。 |
| DeepSeek Harness | `forgejo-mcp hosts install dsh --profile desktop` | 把 `desktop` 换成实际 profile。重启相应 profile，调用 `mcp__forgejo-mcp__forgejo_status`。 |

`forgejo_status` 返回空的当前连接表示宿主已经调用到服务，接下来在本机登录 Forgejo。另一个宿主也能读取同一操作系统账户的连接。远程工作环境需要在实际启动 stdio 进程的机器和操作系统账户下安装并登录。

## 手动合并原生配置

自动安装未成功时，运行 `forgejo-mcp hosts show <宿主>` 生成对应片段。把其中的连接器项加入已有配置，保留同级的其他项。若该名称已有一个不同的安装，先检查现有项再更新。默认路径均为宿主的用户级配置。

- **Codex** 可用 `forgejo-mcp hosts install codex --stdio` 单独注册 MCP 服务。手工注册时，将 `[mcp_servers.forgejo-mcp]` 表加入 `$CODEX_HOME/config.toml` 或默认的 `~/.codex/config.toml`，也可在桌面 MCP 设置中添加本地 stdio 服务器。该模式的入口在 MCP 设置，插件安装请使用上表的原生市场命令。 [Codex 插件文档](https://developers.openai.com/plugins/build/plugins#how-local-marketplaces-work)
- **Antigravity** 把 `forgejo-mcp` 条目加入 `~/.gemini/config/mcp_config.json` 的 `mcpServers`。可由 IDE 的 Manage MCP Servers → View raw config 打开文件。 [Antigravity MCP 文档](https://antigravity.google/docs/mcp)
- **Cursor** 把 `forgejo-mcp` 条目加入 `~/.cursor/mcp.json` 的 `mcpServers`。 [Cursor MCP 文档](https://cursor.com/docs/mcp)
- **Hermes** 把 `forgejo-mcp` 条目加入 `$HERMES_HOME/config.yaml` 或默认的 `~/.hermes/config.yaml` 中的 `mcp_servers`。如果启动 Hermes 时用了指定 profile，先确认该 profile 的 Hermes home。 [Hermes MCP 文档](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)
- **DeepSeek Harness** 把 `- insert:` 片段作为新的顶层列表元素合入 `$DSH_HOME/profiles/<profile>/cordis.patch.yml`，默认 home 为 `~/.dsh`。使用已经启动过的 profile。当前 DSH 自带可挂载的 `@deepseek-ai/dsh-mcp-client`。可用 `dsh --profile <profile> --dump-config` 在本机检查合并后的 `mcp-forgejo-mcp` 行。 [DSH CLI 配置参考](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md) · [官方 MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

## 宿主验收记录

以下结果来自隔离的 Windows 宿主配置。登录和仓库权限由 [Forgejo 实例验收](../README.md) 独立验证。

| 宿主版本 | 实测结果 |
| --- | --- |
| Codex CLI 0.147.0 | 原生市场和插件安装通过。App Server 从插件缓存加载 14 个标记为 Forgejo MCP 插件的工具，调用 `forgejo_status` 成功。 |
| Antigravity CLI 1.5.12 | 重复安装无变化。原生 `agy mcp list` 读取配置并列为 enabled。交互 MCP 视图仅在 TUI 提供，隔离的 ACP 会话要求宿主先登录 Google。实际工具发现与调用待验。 |
| Cursor 桌面 3.25.6 | 重复安装无变化，用户级配置形状及同级项保留已验。本机 Cursor CLI 是桌面启动入口，桌面工具发现与调用待验。 |
| Hermes Agent 60f8163 | 重复安装无变化。通过现有 Hermes 运行时执行原生 `mcp test` 实现，stdio 连接成功并发现 14 个工具。会话内调用待验。 |
| DeepSeek Harness Desktop CLI 0.2.2-rc.1 | 重复安装无变化。原生 `--dump-config` 识别了隔离 profile 中的 MCP 插件行。在隔离的 `sdk-minimal` 运行时发现并调用 `mcp__forgejo-mcp__forgejo_status` 成功。 |
