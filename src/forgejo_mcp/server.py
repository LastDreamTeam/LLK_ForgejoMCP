"""Host-independent stdio MCP tools for Forgejo."""

import asyncio
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .accounts import AccountError, Accounts
from .api import ForgejoAPI, ForgejoError, path_segment, repository_path

AccountAlias = Annotated[
    str | None,
    Field(description="Saved account alias. Defaults to the current active account."),
]
Page = Annotated[int, Field(ge=1, description="Page number, starting at 1.")]
PageSize = Annotated[
    int, Field(ge=1, description="Requested page size, subject to the instance limit.")
]
Number = Annotated[
    int, Field(ge=1, description="Issue or pull request number in this repository.")
]
Title = Annotated[str, Field(min_length=1, description="Title to send to Forgejo.")]
State = Literal["open", "closed", "all"]

READ_LOCAL = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
READ_FORGEJO = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
)
SELECT_ACCOUNT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
CREATE_FORGEJO = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
)


def build_server(accounts: Accounts | None = None) -> FastMCP:
    """OpenAI: Create the same tool surface for each stdio host."""
    account_store = Accounts() if accounts is None else accounts
    api = ForgejoAPI(account_store)
    server = FastMCP(
        "Forgejo MCP",
        instructions=(
            "Check forgejo_status for the active Forgejo connection. Where the account matters, pass its alias "
            "on every request. Use the local forgejo-mcp accounts commands for login, token changes, and removal."
        ),
        log_level="WARNING",
    )

    async def call(operation, *args, **kwargs) -> dict[str, Any]:
        """OpenAI: Run blocking vault and HTTP work without blocking the MCP event loop."""
        # OpenAI: ToolError is visible to the host. Pass only known sanitized
        # failures across the boundary, never exception tracebacks or upstream bodies.
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except (AccountError, ForgejoError) as exc:
            raise ToolError(str(exc)) from None
        except Exception:  # noqa: BLE001
            raise ToolError(
                "connector_error: The Forgejo connector encountered an internal error."
            ) from None

    async def repository_call(
        method: str,
        owner: str,
        repo: str,
        suffix: str,
        *,
        account: str | None,
        **kwargs,
    ) -> dict[str, Any]:
        """OpenAI: Compose a repository-scoped API route from validated names."""

        def request() -> dict[str, Any]:
            """OpenAI: Keep route validation inside the same tool error boundary as HTTP."""
            return api.request(
                method,
                f"{repository_path(owner, repo)}{suffix}",
                account=account,
                **kwargs,
            )

        return await call(request)

    @server.tool(
        description="Show the active local Forgejo connection and its identity verification status.",
        annotations=READ_LOCAL,
    )
    async def forgejo_status() -> dict[str, Any]:
        """OpenAI: Read the selected profile without opening the vault or making an API request."""
        return await call(account_store.status)

    @server.tool(
        description="List saved Forgejo account aliases and mark the currently active connection.",
        annotations=READ_LOCAL,
    )
    async def forgejo_accounts() -> dict[str, Any]:
        """OpenAI: Return public fields for all saved connections."""
        return await call(account_store.list)

    @server.tool(
        description="Set the active Forgejo account for subsequent calls across local hosts.",
        annotations=SELECT_ACCOUNT,
    )
    async def forgejo_select_account(alias: str) -> dict[str, Any]:
        """OpenAI: Persist an explicit selection through the shared account store."""
        return await call(account_store.select, alias)

    @server.tool(
        description="Search repositories visible to this Forgejo account, including permitted private repositories. Omit query to list.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_list_repositories(
        query: str | None = None,
        page: Page = 1,
        limit: PageSize = 20,
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Use the authenticated Forgejo search endpoint for one repository page."""
        params = {"private": "true"}
        if query is not None:
            params["q"] = query
        return await call(
            api.request,
            "GET",
            "/repos/search",
            account=account,
            params=params,
            page=page,
            limit=limit,
            repository_search=True,
        )

    @server.tool(
        description="Get repository metadata by owner and repository name.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_get_repository(
        owner: str, repo: str, account: AccountAlias = None
    ) -> dict[str, Any]:
        """OpenAI: Fetch the repository as the selected account."""
        return await repository_call("GET", owner, repo, "", account=account)

    @server.tool(
        description="List a repository directory or read a file at an optional branch, tag, or commit. Files use Forgejo's native content format.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_get_repository_contents(
        owner: str,
        repo: str,
        path: str = "",
        ref: str | None = None,
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Resolve a repository-relative contents path without traversing API routes."""

        def request() -> dict[str, Any]:
            """OpenAI: Encode each Git path component while keeping its directory boundaries."""
            relative_path = path.rstrip("/")
            encoded = (
                f"/{'/'.join(path_segment(component) for component in relative_path.split('/'))}"
                if relative_path
                else ""
            )
            return api.request(
                "GET",
                f"{repository_path(owner, repo)}/contents{encoded}",
                account=account,
                params={"ref": ref} if ref is not None else None,
            )

        return await call(request)

    @server.tool(
        description="List issues in a repository with optional state and text filters.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_list_issues(
        owner: str,
        repo: str,
        state: State = "open",
        query: str | None = None,
        page: Page = 1,
        limit: PageSize = 20,
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Request only issues because Forgejo includes pulls in the issue endpoint by default."""
        params = {"state": state, "type": "issues"}
        if query is not None:
            params["q"] = query
        return await repository_call(
            "GET",
            owner,
            repo,
            "/issues",
            account=account,
            params=params,
            page=page,
            limit=limit,
        )

    @server.tool(
        description="Get an issue record by number. For pull request details, use forgejo_get_pull_request.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_get_issue(
        owner: str, repo: str, number: Number, account: AccountAlias = None
    ) -> dict[str, Any]:
        """OpenAI: Fetch the repository issue by its number."""
        return await repository_call(
            "GET", owner, repo, f"/issues/{number}", account=account
        )

    @server.tool(
        description="List pull requests in a repository by state.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_list_pull_requests(
        owner: str,
        repo: str,
        state: State = "open",
        page: Page = 1,
        limit: PageSize = 20,
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Use Forgejo's pull request endpoint and return one page."""
        return await repository_call(
            "GET",
            owner,
            repo,
            "/pulls",
            account=account,
            params={"state": state},
            page=page,
            limit=limit,
        )

    @server.tool(
        description="Get a pull request by its number in a Forgejo repository.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_get_pull_request(
        owner: str, repo: str, number: Number, account: AccountAlias = None
    ) -> dict[str, Any]:
        """OpenAI: Fetch pull request details, including the head and base references."""
        return await repository_call(
            "GET", owner, repo, f"/pulls/{number}", account=account
        )

    @server.tool(
        description="List discussion comments for an issue or pull request by its repository number.",
        annotations=READ_FORGEJO,
    )
    async def forgejo_list_comments(
        owner: str, repo: str, number: Number, account: AccountAlias = None
    ) -> dict[str, Any]:
        """OpenAI: Forgejo shares one discussion endpoint and numbering space for issues and pull requests."""
        return await repository_call(
            "GET", owner, repo, f"/issues/{number}/comments", account=account
        )

    @server.tool(
        description="Create an issue in a Forgejo repository.",
        annotations=CREATE_FORGEJO,
    )
    async def forgejo_create_issue(
        owner: str,
        repo: str,
        title: Title,
        body: str = "",
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Send an issue title and body to Forgejo using the chosen account."""
        return await repository_call(
            "POST",
            owner,
            repo,
            "/issues",
            account=account,
            body={"title": title, "body": body},
        )

    @server.tool(
        description="Post a discussion comment on an issue or pull request by its repository number.",
        annotations=CREATE_FORGEJO,
    )
    async def forgejo_comment(
        owner: str,
        repo: str,
        number: Number,
        body: Annotated[str, Field(min_length=1)],
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Append a comment at the same endpoint Forgejo uses for both discussions."""
        return await repository_call(
            "POST",
            owner,
            repo,
            f"/issues/{number}/comments",
            account=account,
            body={"body": body},
        )

    @server.tool(
        description="Open a pull request from an existing head branch into an existing base branch.",
        annotations=CREATE_FORGEJO,
    )
    async def forgejo_create_pull_request(
        owner: str,
        repo: str,
        title: Title,
        head: Annotated[
            str,
            Field(
                min_length=1,
                description="Source branch. Forgejo accepts owner:branch for a fork.",
            ),
        ],
        base: Annotated[
            str,
            Field(
                min_length=1, description="Target branch in the destination repository."
            ),
        ],
        body: str = "",
        account: AccountAlias = None,
    ) -> dict[str, Any]:
        """OpenAI: Request a pull request between refs already present in Forgejo."""
        return await repository_call(
            "POST",
            owner,
            repo,
            "/pulls",
            account=account,
            body={"title": title, "head": head, "base": base, "body": body},
        )

    return server


def serve() -> None:
    """OpenAI: Launch the Forgejo MCP server over stdio."""
    build_server().run(transport="stdio")
