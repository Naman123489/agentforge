"""Pattern rules for JavaScript/TypeScript, PHP, malware indicators, LLM/agent code and deployment config."""

from __future__ import annotations

import re
from pathlib import Path

from ..models import Finding
from ..models import Severity as S
from .base import Rule, regex_scan

JS = ("*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs", "*.vue", "*.svelte", "*.html")
PY = ("*.py",)
PHP = ("*.php",)
TESTS = ("*test_*.py", "*.test.ts", "*.test.tsx", "*.spec.ts", "*/tests/*", "*/test/*")


def rx(p: str, flags: int = 0) -> re.Pattern:
    return re.compile(p, flags | re.MULTILINE)


JS_RULES = [
    Rule("JS-XSS-DSIH", "dangerouslySetInnerHTML", "xss", S.HIGH, rx(r"dangerouslySetInnerHTML\s*=\s*\{\{"), JS,
         "React's escaping is bypassed; if the HTML contains user data it executes in other users' browsers."),
    Rule("JS-XSS-INNER", "Assignment to innerHTML/outerHTML", "xss", S.HIGH,
         rx(r"\.(?:inner|outer)HTML\s*\+?=(?!=)"), JS,
         "Writing HTML strings into the DOM executes any markup they contain."),
    Rule("JS-XSS-DOCWRITE", "document.write", "xss", S.MEDIUM, rx(r"\bdocument\.write(?:ln)?\s*\("), JS,
         "document.write parses its argument as HTML."),
    Rule("JS-EVAL", "eval / new Function", "command_injection", S.HIGH,
         rx(r"(?<![\w.])eval\s*\(|new\s+Function\s*\("), JS, "Strings are executed as code."),
    Rule("JS-TOKEN-STORAGE", "Auth token in localStorage", "authn", S.LOW,
         rx(r"localStorage\.setItem\(\s*['\"][^'\"]*(?:token|jwt|auth|session)[^'\"]*['\"]", re.IGNORECASE), JS,
         "Tokens in localStorage are readable by any script on the page; an XSS bug becomes account takeover.",
         confidence="low"),
    Rule("JS-BLANK", "target=_blank without rel=noopener", "insecure_config", S.LOW,
         rx(r"target=['\"{]+_blank['\"}]+(?![^>]*rel=['\"{][^>]*noopener)"), JS,
         "The opened page can navigate the opener (reverse tabnabbing).", confidence="low"),
    Rule("JS-HTTP", "Plain-HTTP API URL", "insecure_config", S.LOW,
         rx(r"['\"`]http://(?!localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|www\.w3\.org/|schemas\.|purl\.org/)"
            r"[a-z0-9.-]+\.[a-z]{2,}[^'\"`]*['\"`]", re.IGNORECASE), JS,  # XML namespaces (xmlns) are identifiers, not requests
         "Requests over plain HTTP can be read and modified in transit.", exclude_globs=TESTS),
    Rule("JS-SUPA-SERVICE", "Service-role key referenced in frontend", "database", S.CRITICAL,
         rx(r"(?:SERVICE_ROLE|service_role|SUPABASE_SECRET|serviceRoleKey)"),
         ("*/frontend/*", "*/src/*", "*/web/*", "*/client/*", "*/public/*", "src/*", "frontend/*", "web/*"),
         "The frontend refers to a Supabase service-role/secret key; that key bypasses row-level security and "
         "must only exist on the server.", exclude_globs=("*.py", "*.md", "*.sql")),
    Rule("JS-VITE-SECRET", "Secret exposed through a public env prefix", "secrets", S.HIGH,
         rx(r"(?:VITE|NEXT_PUBLIC|REACT_APP)_[A-Z0-9_]*(?:SECRET|PRIVATE|SERVICE_ROLE|PASSWORD)[A-Z0-9_]*"),
         JS + ("*.env*",),
         "Variables with this prefix are compiled into the browser bundle; anything named secret here is public."),
]

PY_RULES = [
    Rule("PY-CORS-CRED", "Wildcard CORS with credentials", "csrf", S.HIGH,
         rx(r"allow_origins\s*=\s*\[\s*['\"]\*['\"]\s*\][^)]*allow_credentials\s*=\s*True", re.DOTALL), PY,
         "Any website can make credentialed requests and read the responses."),
    Rule("PY-DEBUG", "Debug mode enabled", "insecure_config", S.MEDIUM,
         rx(r"\b(?:debug\s*=\s*True|DEBUG\s*=\s*True|app\.run\([^)]*debug\s*=\s*True)"), PY,
         "Debug mode exposes stack traces and sometimes an interactive console.", exclude_globs=TESTS),
    Rule("PY-BIND-ALL", "Server bound to all interfaces", "insecure_config", S.INFO,
         rx(r"host\s*=\s*['\"]0\.0\.0\.0['\"]"), PY,
         "The server listens on every network interface; fine in a container, risky on a laptop.", confidence="low"),
    Rule("PY-VERIFY-FALSE", "TLS verification disabled", "insecure_config", S.HIGH,
         rx(r"verify\s*=\s*False"), PY, "Certificate checks are off: traffic can be intercepted.",
         exclude_globs=TESTS),
    Rule("PY-MD5-PW", "Weak password hash", "authn", S.HIGH,
         rx(r"hashlib\.(?:md5|sha1)\([^)]*(?:pass|pw)", re.IGNORECASE), PY,
         "MD5/SHA-1 password hashes are cracked quickly; use a slow salted KDF."),
]

PHP_RULES = [
    Rule("PHP-EVAL", "eval/assert on request data", "php", S.CRITICAL,
         rx(r"\b(?:eval|assert|create_function)\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP,
         "Request data is executed as PHP code."),
    Rule("PHP-EXEC", "Shell command with request data", "command_injection", S.CRITICAL,
         rx(r"\b(?:system|exec|shell_exec|passthru|popen|proc_open)\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP,
         "Request data reaches a shell command."),
    Rule("PHP-INCLUDE", "File inclusion from request data", "path_traversal", S.CRITICAL,
         rx(r"\b(?:include|require)(?:_once)?\s*\(?[^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP,
         "Request data chooses which file is included (local/remote file inclusion)."),
    Rule("PHP-SQLI", "SQL built from request data", "sqli", S.CRITICAL,
         rx(r"(?:mysqli?_query|->query|->exec)\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP,
         "Request data is concatenated into SQL."),
    Rule("PHP-UNSERIALIZE", "unserialize on request data", "php", S.HIGH,
         rx(r"\bunserialize\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP,
         "Object injection: unserialize on untrusted data can run gadget chains."),
    Rule("PHP-ECHO", "Unescaped echo of request data", "xss", S.HIGH,
         rx(r"\becho\s+[^;]*\$_(?:GET|POST|REQUEST|COOKIE)(?![^;]*htmlspecialchars)"), PHP,
         "Request data is written into the page without escaping."),
    Rule("PHP-UPLOAD", "Upload saved under the client's file name", "file_upload", S.HIGH,
         rx(r"move_uploaded_file\s*\([^;]*\$_FILES\[[^\]]+\]\[['\"]name['\"]\]"), PHP,
         "The client chooses the stored file name and extension (e.g. shell.php)."),
]

MALWARE_RULES = [
    Rule("MAL-REVSHELL", "Reverse shell", "malware", S.CRITICAL,
         rx(r"(?:/bin/(?:ba)?sh\s+-i\s*[<>]&?|nc(?:at)?\s+(?:-e|-c)\s|bash\s+-c\s+['\"]?bash\s+-i|/dev/tcp/\d)"),
         ("*",), "Code that opens an interactive shell to a remote host.", confidence="high"),
    Rule("MAL-OBFUSCATED-EXEC", "Execution of decoded data", "malware", S.HIGH,
         rx(r"(?:exec|eval)\s*\(\s*(?:base64\.b64decode|codecs\.decode|zlib\.decompress|atob|Buffer\.from)\s*\("),
         PY + JS, "Code is decoded at runtime and executed: a common way to hide malicious payloads."),
    Rule("MAL-MINER", "Cryptominer indicator", "malware", S.CRITICAL,
         rx(r"(?i)(?:stratum\+tcp://|xmrig|coinhive|cryptonight)"), ("*",), "Cryptomining code or pool address.",
         confidence="high", exclude_globs=("*.md",)),
    Rule("MAL-PIPE-SHELL", "Remote script piped to a shell", "malware", S.HIGH,
         rx(r"(?:curl|wget)\s+[^|\n]*\|\s*(?:sudo\s+)?(?:ba)?sh\b"), ("*.sh", "*.json", "Dockerfile*", "*.yml", "*.yaml",
                                                                    "*.py", "*.js", "*.ps1"),
         "Downloads and runs code without review or pinning."),
]

AI_RULES = [
    Rule("AI-EXEC-OUTPUT", "Model output executed", "agent_tool_abuse", S.CRITICAL,
         rx(r"(?:exec|eval|subprocess\.\w+|os\.system)\s*\([^)\n]*(?:completion|response|reply|llm|model_output|"
            r"choices\[0\]|\.content\b)", re.IGNORECASE), PY + JS,
         "Text produced by a language model is executed; a prompt injection becomes code execution."),
    Rule("AI-SYSTEM-CONCAT", "Untrusted input in the system prompt", "prompt_injection", S.MEDIUM,
         rx(r"['\"]role['\"]\s*:\s*['\"]system['\"]\s*,\s*['\"]content['\"]\s*:\s*(?:f['\"][^'\"]*\{[^}]*(?:request|body|"
            r"user_input|query|message)|[^,}]*\+\s*(?:request|body|user_input|query))", re.IGNORECASE), PY + JS,
         "User-controlled text is placed in the system prompt, where it carries the most authority."),
    Rule("AI-SQL-OUTPUT", "Model output used as SQL", "agent_tool_abuse", S.HIGH,
         rx(r"\.execute\s*\([^)\n]*(?:completion|llm|model_output|choices\[0\])", re.IGNORECASE), PY + JS,
         "SQL generated by a model is run directly; constrain it to read-only, parameterised templates."),
]

CONFIG_RULES = [
    Rule("CFG-DOCKER-ROOT", "Container runs as root", "insecure_deployment", S.LOW,
         rx(r"\A(?![\s\S]*^\s*USER\s+(?!root)\S)[\s\S]*^FROM\s", re.IGNORECASE), ("Dockerfile*", "*.dockerfile"),
         "No non-root USER instruction: a compromise of the app is a root compromise of the container.",
         confidence="low"),
    Rule("CFG-DOCKER-SECRET", "Secret in Dockerfile ENV/ARG", "insecure_deployment", S.HIGH,
         rx(r"^\s*(?:ENV|ARG)\s+\w*(?:SECRET|TOKEN|PASSWORD|API_?KEY)\w*[ =]\s*\S{6,}", re.IGNORECASE),
         ("Dockerfile*", "*.dockerfile"), "Values set with ENV/ARG are stored in image layers and history."),
    Rule("CFG-DOCKER-LATEST", "Unpinned base image", "supply_chain", S.LOW,
         rx(r"^FROM\s+[^\s:@]+(?::latest)?\s*$", re.IGNORECASE), ("Dockerfile*", "*.dockerfile"),
         "The base image changes under you; pin a version tag or digest.", confidence="low"),
    Rule("CFG-COMPOSE-PRIV", "Privileged container", "insecure_deployment", S.HIGH,
         rx(r"^\s*privileged:\s*true|/var/run/docker\.sock", re.IGNORECASE), ("docker-compose*.yml", "compose*.yml", "*.yaml"),
         "Privileged mode or the Docker socket gives the container control of the host."),
    Rule("CFG-GHA-PRT", "pull_request_target workflow", "insecure_deployment", S.HIGH,
         rx(r"^\s*pull_request_target\s*:", re.IGNORECASE), (".github/workflows/*",),
         "Runs with repository secrets on events from forks; dangerous if it checks out the PR's code."),
    Rule("CFG-GHA-UNPINNED", "Third-party action not pinned to a commit", "supply_chain", S.LOW,
         rx(r"uses:\s*(?!actions/|github/|\./)[\w.-]+/[\w.-]+@(?![0-9a-f]{40}\b)\S+"), (".github/workflows/*",),
         "A moved tag can change the code that runs with your secrets.", confidence="low"),
    Rule("CFG-COOKIE", "Cookie without Secure/HttpOnly", "insecure_config", S.MEDIUM,
         rx(r"set_cookie\s*\((?![^)]*httponly\s*=\s*True)[^)]*\)", re.IGNORECASE | re.DOTALL), PY,
         "Session cookies should be HttpOnly, Secure and SameSite."),
]

MCP_RULES = [
    Rule("MCP-INLINE-TOKEN", "Token inline in MCP config", "insecure_mcp", S.HIGH,
         rx(r"['\"](?:[A-Z_]*(?:TOKEN|KEY|SECRET|PASSWORD)[A-Z_]*)['\"]\s*:\s*['\"](?!\$\{)[^'\"]{12,}['\"]"),
         ("*mcp*.json", ".cursor/mcp.json", ".vscode/mcp.json", "claude_desktop_config.json"),
         "A credential is written into the MCP configuration file instead of an environment variable."),
    Rule("MCP-UNPINNED", "Unpinned MCP server package", "insecure_mcp", S.MEDIUM,
         rx(r"['\"]-y['\"]\s*,\s*['\"](?:@[\w.-]+/)?[\w.-]+(?:@latest)?['\"]"),
         ("*mcp*.json", ".cursor/mcp.json", ".vscode/mcp.json", "claude_desktop_config.json"),
         "`npx -y <package>` without a version runs whatever the registry serves today."),
    Rule("MCP-FS-ROOT", "MCP filesystem server with a root/home path", "insecure_mcp", S.HIGH,
         rx(r"server-filesystem['\"][^\]]*['\"](?:/|[A-Za-z]:\\\\?|~|/home|/Users|C:\\\\Users)['\"]"),
         ("*mcp*.json", ".cursor/mcp.json", ".vscode/mcp.json", "claude_desktop_config.json"),
         "The filesystem server can read and write far more than the project."),
]

ALL_RULES = JS_RULES + PY_RULES + PHP_RULES + MALWARE_RULES + AI_RULES + CONFIG_RULES + MCP_RULES


def scan(root: Path) -> list[Finding]:
    return regex_scan(root, ALL_RULES, "pattern_rules")
