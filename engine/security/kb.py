"""Security knowledge base: one entry per threat category the Security agent covers.

Every scanner rule points at a category here, so a finding always carries the same explanation of impact,
remediation and how the fix is verified, whichever tool reported it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    cwe: str
    owasp: str
    impact: str
    remediation: str
    verify: str


_C = [
    Category("malware", "Malicious code", "CWE-506", "A08:2021",
             "Code that runs attacker logic on install or at runtime: data theft, backdoors, cryptomining.",
             "Remove the code and the package or script that introduced it; rotate any credentials it could read.",
             "Re-scan; the pattern is gone and no install script fetches or executes remote code."),
    Category("xss", "Cross-site scripting", "CWE-79", "A03:2021",
             "Attacker-controlled HTML or script runs in other users' browsers (session theft, actions as the user).",
             "Render user data as text (React escapes by default); never use dangerouslySetInnerHTML/innerHTML with "
             "untrusted data; sanitise rich text with an allowlist; set a Content-Security-Policy.",
             "Static rule no longer matches; the dynamic probe's payload is not reflected unescaped."),
    Category("sqli", "SQL injection", "CWE-89", "A03:2021",
             "Attackers read, change or delete database data, or bypass authentication.",
             "Use parameterised queries (`?` / `%s` placeholders with a parameter tuple) or the ORM's query builder; "
             "never build SQL with f-strings, % or + on request data.",
             "Static rule no longer matches; SQL-metacharacter probes return 4xx, not 500 or a database error."),
    Category("csrf", "Cross-site request forgery", "CWE-352", "A01:2021",
             "Another site makes a logged-in user's browser perform state-changing requests.",
             "Use bearer tokens in headers (not cookies) or SameSite=Strict/Lax cookies plus CSRF tokens; never allow "
             "credentialed CORS from any origin.",
             "Cookies have SameSite; credentialed CORS is limited to known origins."),
    Category("ssrf", "Server-side request forgery", "CWE-918", "A10:2021",
             "The server is made to call internal services or cloud metadata endpoints on the attacker's behalf.",
             "Do not fetch URLs taken from requests; if required, allowlist hosts and block private, loopback and "
             "link-local addresses after DNS resolution.",
             "Static rule no longer matches or the call goes through an allowlist check."),
    Category("command_injection", "Command injection", "CWE-78", "A03:2021",
             "Attackers run arbitrary operating-system commands on the server.",
             "Pass argument lists to subprocess without shell=True; never interpolate request data into commands; "
             "avoid os.system/eval/exec.",
             "Static rule no longer matches."),
    Category("php", "PHP-specific injection", "CWE-94", "A03:2021",
             "Remote code execution, file inclusion or SQL injection through superglobals ($_GET, $_POST, ...).",
             "Validate input; use prepared statements (PDO); never pass superglobals to eval, include, system or "
             "unserialize.",
             "Static rule no longer matches."),
    Category("authn", "Broken authentication", "CWE-287", "A07:2021",
             "Account takeover: weak password storage, predictable tokens, missing login protections.",
             "Hash passwords with a slow salted KDF (pbkdf2/scrypt/bcrypt/argon2); random opaque tokens from "
             "secrets; expire tokens; rate-limit login.",
             "Static rule no longer matches; protected endpoints reject missing or invalid tokens with 401."),
    Category("authz", "Broken access control", "CWE-285", "A01:2021",
             "Users read or modify data that belongs to others, or reach operations the contract marks protected.",
             "Require authentication on every protected operation and scope every query to the current user.",
             "Dynamic probe: protected operations return 401/403 without a token."),
    Category("api", "API security", "CWE-20", "API8:2023",
             "Mass assignment, missing validation, verbose errors and unbounded responses expose or corrupt data.",
             "Validate request bodies with explicit models; return generic errors; paginate list endpoints; do not "
             "leak stack traces.",
             "Dynamic probe: malformed input returns 4xx without a stack trace."),
    Category("database", "Database security", "CWE-284", "A01:2021",
             "Over-privileged database access: any client can read or write every row.",
             "Least privilege: enable row-level security with per-user policies; keep service-role credentials on the "
             "server only; no `using (true)` policies on user data.",
             "RLS lint passes; policies reference auth.uid() or an equivalent ownership check."),
    Category("secrets", "Exposed secrets", "CWE-798", "A07:2021",
             "Credentials in code or config can be used by anyone who reads the repository or the browser bundle.",
             "Remove the secret, rotate it at the provider, load it from an environment variable or secret manager.",
             "Secret scan finds nothing; the credential has been rotated (manual step, cannot be verified by a scan)."),
    Category("dependency_cve", "Vulnerable dependency", "CWE-1395", "A06:2021",
             "A known vulnerability in a third-party package is reachable in the application.",
             "Upgrade to a fixed version (see the advisory) and re-lock dependencies.",
             "Dependency audit no longer reports the advisory."),
    Category("supply_chain", "Supply-chain risk", "CWE-829", "A08:2021",
             "Unpinned, typosquatted or script-running packages let a third party run code in builds.",
             "Pin exact versions with a lockfile; review install scripts; use the exact package name.",
             "Lockfile present; versions pinned; no install scripts that fetch or run remote code."),
    Category("file_upload", "Unsafe file upload", "CWE-434", "A04:2021",
             "Uploaded files overwrite server files, execute as code, or exhaust storage.",
             "Generate server-side file names, check type and size, store outside the web root or in object storage.",
             "Static rule no longer matches."),
    Category("path_traversal", "Path traversal", "CWE-22", "A01:2021",
             "Attackers read or write files outside the intended directory (`../`).",
             "Resolve the path and check it stays inside the base directory; never join raw request data to paths.",
             "Static rule no longer matches; traversal probe returns 4xx."),
    Category("insecure_config", "Insecure configuration", "CWE-16", "A05:2021",
             "Debug modes, missing security headers, permissive CORS or containers running as root widen attacks.",
             "Disable debug in production, add security headers, restrict CORS, run containers as a non-root user.",
             "Config rule no longer matches; headers present in the dynamic probe."),
    Category("prompt_injection", "Prompt injection", "CWE-77", "LLM01:2025",
             "Untrusted text steers an LLM into ignoring instructions, leaking data or misusing tools.",
             "Keep untrusted content out of system prompts, delimit and label it as data, constrain tools, require "
             "approval for sensitive actions.",
             "Static rule no longer matches."),
    Category("agent_tool_abuse", "Agent tool abuse", "CWE-94", "LLM06:2025",
             "Model output is executed (shell, eval, SQL) or reaches powerful tools without checks.",
             "Never execute model output directly; validate tool arguments; allowlist tools; human approval for "
             "destructive operations.",
             "Static rule no longer matches."),
    Category("data_exfiltration", "Data exfiltration", "CWE-200", "LLM02:2025",
             "Sensitive data leaves the system through logs, outbound requests, or model/tool outputs.",
             "Redact secrets and personal data in logs and prompts; restrict outbound hosts; review what tools send.",
             "Static rule no longer matches."),
    Category("insecure_mcp", "Insecure MCP configuration", "CWE-250", "LLM06:2025",
             "MCP servers with inline tokens, unpinned packages or unrestricted filesystem/network access.",
             "Pin server packages, move tokens to environment variables, scope filesystem roots, set per-tool "
             "permissions.",
             "MCP config rule no longer matches."),
    Category("insecure_deployment", "Insecure deployment", "CWE-1188", "A05:2021",
             "CI/CD or container settings let untrusted code run with secrets, or ship secrets in images.",
             "No secrets in Dockerfile ENV/ARG; avoid pull_request_target with checkout of PR code; pin actions; "
             "least-privilege tokens.",
             "Config rule no longer matches."),
]

CATEGORIES: dict[str, Category] = {c.key: c for c in _C}


def category(key: str) -> Category:
    return CATEGORIES[key]


def public() -> list[dict]:
    return [asdict(c) for c in _C]
