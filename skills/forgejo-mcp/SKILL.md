---
name: forgejo-mcp
description: Use the local Forgejo connector to inspect the selected connection, read Forgejo repositories, issues and pull requests, or perform explicitly requested writes as the selected account.
---

Start with the connector's `forgejo_status` tool. Use `forgejo_accounts` if the user wants to choose from saved connections. Pass the matching `account` alias on a repository operation when the user specifies an account. Use `forgejo_select_account` when the user requests a change to the active connection.

An empty active connection means the plugin is running and Forgejo login is still required. Point the user to the [local account commands](../../README.md). The user handles browser authorization and enters PATs in the local account prompt. Keep tokens and authorization codes out of chat, tool arguments, and configuration.

Report Forgejo access errors with the account and repository context needed to resolve them. Use a different account only when the user requests it. Use the connector for Forgejo API operations and native Git for clone, pull, and push.
