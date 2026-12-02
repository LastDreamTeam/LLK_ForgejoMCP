# 回归验证

供维护者和 Agent 复核本仓库的安装、登录与权限。命令与使用方式见 [README](../README.md)。更新时记录复现流程和可核验证据。

1. `uv sync --locked`、`uv run --locked pytest`，从干净安装运行 `forgejo-mcp doctor`。
2. 对有实机的宿主安装两次，用原生工具列表及 `forgejo_status` 检查配置与握手；不可用的宿主单独说明。
3. 在用户指定的实例上登录 OAuth 和 PAT，选择两个明确授权边界的私有仓库运行 `forgejo-mcp verify`。出现 404 要先从授权侧确认目标确实存在。
4. 授权页、回环回调、令牌交换及 API 请求处于不同阶段，按错误发生位置排查。
