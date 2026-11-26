"""Built-in MCP connector catalogue. Preconfigured is not authorised: every entry starts disconnected, and the user
connects it explicitly with their own credential (stored write-only in the SecretStore).

`npx ...@latest` packages are pinned to an exact version on first connect (`npm view <pkg> version`), so later
connections run the same code. Entries list the tools the vendor documents; the real list always comes from the
server's tools/list at connect time. Commands and URLs follow each vendor's published setup; verify them against the
linked docs if a connection fails.
"""

from __future__ import annotations

CATALOG: list[dict] = [
    {"key": "github", "name": "GitHub", "color": "#24292f", "monogram": "GH",
     "description": "Repositories, issues, pull requests, code search and Actions through GitHub's official MCP server.",
     "transport": "streamable_http", "url": "https://api.githubcopilot.com/mcp/",
     "auth": {"type": "bearer", "label": "GitHub personal access token (fine-grained, least privilege)",
              "docs": "https://github.com/settings/personal-access-tokens"},
     "alt": {"transport": "stdio", "command": "docker", "args": ["run", "-i", "--rm", "-e",
                                                                  "GITHUB_PERSONAL_ACCESS_TOKEN",
                                                                  "ghcr.io/github/github-mcp-server"],
             "env_secret": "GITHUB_PERSONAL_ACCESS_TOKEN"},
     "tools_documented": ["search_repositories", "get_file_contents", "list_issues", "create_issue",
                          "create_pull_request", "list_pull_requests"],
     "permissions_note": "Write tools (create_*, merge_*, push_*) always need approval.",
     "docs": "https://github.com/github/github-mcp-server"},
    {"key": "supabase", "name": "Supabase", "color": "#3ecf8e", "monogram": "SB",
     "description": "Database, migrations, logs, edge functions and branching for one Supabase project (read-only mode "
                    "by default).",
     "transport": "stdio", "command": "npx",
     "args": ["-y", "@supabase/mcp-server-supabase@latest", "--read-only", "--project-ref={project_ref}"],
     "config_fields": [{"key": "project_ref", "label": "Project ref", "pattern": "^[a-z0-9]{20}$"}],
     "auth": {"type": "env", "env": "SUPABASE_ACCESS_TOKEN", "label": "Supabase personal access token",
              "docs": "https://supabase.com/dashboard/account/tokens"},
     "tools_documented": ["list_tables", "execute_sql", "apply_migration", "list_migrations", "get_advisors",
                          "generate_typescript_types", "list_edge_functions", "get_logs"],
     "permissions_note": "Started with --read-only; apply_migration and execute_sql still require approval.",
     "docs": "https://supabase.com/docs/guides/getting-started/mcp"},
    {"key": "context7", "name": "Context7", "color": "#0f766e", "monogram": "C7",
     "description": "Up-to-date library documentation and code examples for the agents' prompts.",
     "transport": "streamable_http", "url": "https://mcp.context7.com/mcp",
     "auth": {"type": "header", "header": "CONTEXT7_API_KEY", "optional": True,
              "label": "Context7 API key (optional, raises rate limits)", "docs": "https://context7.com/dashboard"},
     "tools_documented": ["resolve-library-id", "get-library-docs"],
     "permissions_note": "Read-only documentation lookups.", "docs": "https://github.com/upstash/context7"},
    {"key": "playwright", "name": "Playwright", "color": "#2ead33", "monogram": "PW",
     "description": "Browser automation: navigate, read the accessibility snapshot, click, type, screenshot.",
     "transport": "stdio", "command": "npx", "args": ["-y", "@playwright/mcp@latest", "--isolated"],
     "auth": {"type": "none"},
     "tools_documented": ["browser_navigate", "browser_snapshot", "browser_click", "browser_type",
                          "browser_take_screenshot", "browser_close"],
     "permissions_note": "Navigation and form actions require approval; the browser profile is isolated.",
     "docs": "https://github.com/microsoft/playwright-mcp"},
    {"key": "figma", "name": "Figma", "color": "#a259ff", "monogram": "FG",
     "description": "Design context (frames, components, variables) from Figma's Dev Mode MCP server.",
     "transport": "streamable_http", "url": "http://127.0.0.1:3845/mcp",
     "auth": {"type": "none", "label": "Runs inside the Figma desktop app (Preferences -> Enable Dev Mode MCP Server)"},
     "remote_note": "The remote server (https://mcp.figma.com/mcp) needs OAuth, which AgentForge does not implement "
                    "yet; use the desktop server.",
     "tools_documented": ["get_code", "get_variable_defs", "get_image", "get_metadata"],
     "permissions_note": "Read-only design data.", "docs": "https://help.figma.com/hc/en-us/articles/32132100833559"},
    {"key": "firebase", "name": "Firebase", "color": "#ffca28", "monogram": "FB",
     "description": "Firebase projects, Firestore, Auth users and security rules via the Firebase CLI's MCP server.",
     "transport": "stdio", "command": "npx", "args": ["-y", "firebase-tools@latest", "mcp"],
     "auth": {"type": "none", "label": "Uses your Firebase CLI login (run `firebase login` yourself first)"},
     "tools_documented": ["firebase_get_project", "firestore_query_collection", "auth_get_user"],
     "permissions_note": "Writes and rule deployments require approval.", "docs": "https://firebase.google.com/docs/cli/mcp-server"},
    {"key": "docker", "name": "Docker", "color": "#1d63ed", "monogram": "DK",
     "description": "Docker MCP Toolkit gateway: the containerised MCP servers you enabled in Docker Desktop.",
     "transport": "stdio", "command": "docker", "args": ["mcp", "gateway", "run"],
     "auth": {"type": "none", "label": "Uses Docker Desktop's MCP Toolkit (enable it in Docker Desktop first)"},
     "tools_documented": [], "permissions_note": "Tools depend on the servers enabled in the Toolkit; all start as ask.",
     "docs": "https://docs.docker.com/ai/mcp-catalog-and-toolkit/"},
    {"key": "n8n", "name": "n8n", "color": "#ea4b71", "monogram": "n8",
     "description": "Your n8n workflows exposed as tools by an MCP Server Trigger node.",
     "transport": "streamable_http", "url": "",
     "config_fields": [{"key": "url", "label": "MCP Server Trigger URL (production URL of the node)",
                        "pattern": "^https://"}],
     "auth": {"type": "bearer", "optional": True, "label": "Bearer token configured on the trigger node (if any)"},
     "tools_documented": [], "permissions_note": "Workflows can act on external systems: all start as ask.",
     "docs": "https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-langchain.mcptrigger/"},
]


def get(key: str) -> dict | None:
    return next((c for c in CATALOG if c["key"] == key), None)
