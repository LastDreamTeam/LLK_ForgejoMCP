# Forgejo MCP

让 Codex、Antigravity、Cursor、Hermes 和 DeepSeek Harness 用同一套工具读取 Forgejo 仓库、Issue 和 PR，也可按账号权限创建 Issue、PR 和评论。把本仓库链接交给 Agent，它会识别当前宿主并按对应入口安装。[Agent 接入步骤](AGENTS.md)

## 安装连接器

安装 Python 3.11 或更新版本及 [uv](https://docs.astral.sh/uv/getting-started/installation/)。推荐使用已发布版本。[GitHub 发布页](https://github.com/LastDreamTeam/LLK_ForgejoMCP/releases/latest)

### Codex 原生插件

从 Codex CLI 安装插件：

```sh
codex plugin marketplace add https://github.com/LastDreamTeam/LLK_ForgejoMCP.git --ref v0.1.0
codex plugin add forgejo-mcp@lastdreamteam-forgejo
```

重开 Codex，在 **自定义 → 插件 → 已安装** 找到 **Forgejo MCP**。新会话中调用 `forgejo_status` 验收。Codex 启动插件时通过 `uv` 载入发布版，请确保桌面启动环境可以找到 `uv`。首次启动需要安装锁定的 Python 依赖。

如果此前用本项目装过 Codex 独立 MCP 项，运行下述账号工具安装命令后执行 `forgejo-mcp hosts install codex`，可安装同版本插件并迁移旧的默认配置项。自定义过的同名项会保留，可在 Codex 中选择其中一处启用。

### 账号工具与其他宿主

```sh
uv tool install "git+https://github.com/LastDreamTeam/LLK_ForgejoMCP.git@v0.1.0"
forgejo-mcp doctor
```

Codex 插件与账号工具读取同一份本机连接。其他宿主运行 `forgejo-mcp hosts install <宿主>`，将宿主填为 `antigravity`、`cursor`、`hermes` 或 `dsh`。DSH 有多个 profile 时，追加 `--profile <名称>`。如果命令未在 PATH 中，用 `uv tool dir --bin` 找到它的绝对路径。要试用审查中的版本，将安装 URL 的版本替换成分支或提交 SHA。

重载宿主的 MCP 配置，在宿主里调用 `forgejo_status`。本地 `doctor` 检查 stdio 握手和工具发现，宿主调用成功才确认该宿主已接通。[五端的原生配置、重载和验证入口](docs/hosts.md)

## 登录 Forgejo

在运行连接器的同一台机器、同一个系统用户下，打开自己的交互终端并运行 `forgejo-mcp accounts add`。填实例基础地址（支持端口和部署子路径），起一个账号别名，选择登录方式。

### 浏览器 OAuth2

第一次连接时，在 Forgejo 点 **用户设置 → 应用**（实例基础地址后接 `/user/settings/applications`）。在 **管理 OAuth2 应用程序** 中填写：

| 字段 | 值 |
| --- | --- |
| 应用名称 | `LLK Forgejo MCP` |
| 重定向 URI | `http://127.0.0.1:47829/callback` |
| 机密客户端 | 取消勾选，创建公共客户端 |

创建后把 **Client ID** 填入本地终端。连接器会打开 Forgejo 授权页。核对浏览器当前登录的 Forgejo 用户，再授权。采用 Authorization Code + PKCE S256，只需 Client ID。浏览器和连接器在同一台机器上，浏览器才可访问回环回调地址。[Forgejo OAuth2 官方说明](https://forgejo.org/docs/latest/user/authentication/oauth2-provider/)

### 访问令牌（PAT）

在同一个 **用户设置 → 应用** 页面创建访问令牌。根据所需 Forgejo 操作选择范围，把令牌粘贴到 `accounts add` 的隐藏输入。Bot 预先通过本地交互终端配置，之后用同一系统用户和可访问的系统凭据库启动即可。若 Forgejo 允许使用令牌但拒绝身份端点，账号列表显示别名与「身份未核验」。[Forgejo 访问令牌范围](https://forgejo.org/docs/latest/user/authentication/token-scope/)

## 账号管理

| 命令 | 操作 |
| --- | --- |
| `forgejo-mcp accounts list` | 看全部连接与当前选择 |
| `forgejo-mcp accounts status` | 看当前连接 |
| `forgejo-mcp accounts use <别名>` | 切换当前连接 |
| `forgejo-mcp accounts rename <原别名> <新别名>` | 改别名 |
| `forgejo-mcp accounts login <别名>` | OAuth 重新授权或 PAT 换令牌 |
| `forgejo-mcp accounts remove <别名>` | 移除本机连接；可在 Forgejo 撤销服务端授权 |

凭据保存在 Windows 凭据管理器、macOS 钥匙串或 Linux Secret Service。Linux 无桌面流程需要为运行服务的用户提供已解锁的 Secret Service 会话。项目和宿主配置只记录启动方式。终端隐藏输入处理 PAT，浏览器处理 OAuth 授权。别名、实例与身份状态保存在系统用户数据目录。

各宿主共享这个本机系统用户的当前连接。调用工具时可传入 `account` 别名固定该次操作的账号，尤其适合并行任务。API 使用 Forgejo 账号权限，PAT 同时受其范围和可访问仓库限制。账号或权限失败会直接返回，`HTTP 404` 有时表示 Forgejo 隐藏私有仓库。Git 的 clone、pull、push 用原生 Git。

重登会比较此前已核验的 Forgejo 身份。如果一枚新 PAT 的范围使身份无法核验，用新别名添加这枚令牌，可保留原连接和它的身份。

## 验证与排障

- `forgejo-mcp doctor --instance <实例地址>` 检查本地 MCP 以及连接器到 Forgejo 的 API 和 OAuth 发现端点。浏览器打不开、回调超时、令牌交换失败、Forgejo API 拒绝访问各有错误提示。浏览器与连接器都需具备到实例的网络路径。
- 最短读取试用是在宿主调用 `forgejo_status`，再调用 `forgejo_list_repositories`。对已知仓库使用 `forgejo_get_repository`、`forgejo_list_issues` 和 `forgejo_list_pull_requests`。用户可在工具参数指定别名。
- 用两个已登录别名检查真实权限。先由维护者确认两个目标都存在且为私有仓库，并确认有权仓库对两种凭据均可读、无权仓库对两种凭据均不可读。

```sh
forgejo-mcp verify --oauth work --pat bot --allow OWNER/READABLE --deny OWNER/HIDDEN
```

可加 `--issue <数字>` 和 `--pr <数字>` 检查具体记录。验证工具仅做 Forgejo 读取，会切换本地活动连接，两个检查成功后当前连接为 PAT。仓库、Issue 和 PR 内容留在本机工具调用中。

开发环境使用 `uv sync --locked`、`uv run --locked pytest`。项目接入约定见 [USER](Agentic/USER.md)，实现事实见 [MEMORY](Agentic/MEMORY.md)，回归验证入口见 [DEBUG](Agentic/DEBUG.md)。这些资料覆盖本仓库，可随经核实的需求、实现和验证结果更新。
