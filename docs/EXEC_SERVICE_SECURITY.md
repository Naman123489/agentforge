# Execution service: security model

`exec_service/` runs commands that a model wrote. Treat every request as hostile.

## Controls
| Threat | Control | Code / test |
|---|---|---|
| Network exposure | Binds `127.0.0.1` by default and is reached over an SSH tunnel. A LAN address needs `AGENTFORGE_EXEC_ALLOW_LAN=1`. The service refuses `0.0.0.0`, `::` and public addresses | `exec_service/__main__.py` |
| Unauthenticated use | Bearer token (256-bit, created on first start, file mode 0600), checked in constant time. Only `/v1/health` is public, and it returns no workspace data | `app.py::_guard`, `test_auth_required` |
| Token theft by the agent | The token lives in `AGENTFORGE_EXEC_STATE`, which must be outside the workspace root. It is redacted from every response and the audit log, and never sent to child processes | `support.py::ExecConfig.prepare`, `test_state_dir_inside_workspace_refused`, `test_audit_log_records_actions_without_token` |
| Path traversal | Every path is resolved with symlinks followed and must stay inside the workspace. The service rejects absolute paths, drive and UNC prefixes, `..`, NUL bytes and Windows device names | `policy.py::resolve_in_workspace`, `test_path_traversal_refused`, `test_symlink_escape_refused` |
| Destructive actions | Deletes, `rm`/`del`/`rmdir`, `git push`/`reset --hard`/`clean`/`rebase`/`branch -D`, `sudo`, `dd`/`mkfs`, recursive chmod, kill, `curl \| sh`, package uninstall and global installs, Docker deletes, system configuration changes, paths outside the workspace, and writes to `.git/` all return `409 approval_required`. An approval covers exactly one identical request, once, and expires after 15 minutes | `policy.py::DESTRUCTIVE`, `support.py::Approvals`, `test_destructive_command_needs_approval`, `test_denied_approval_never_runs` |
| Runaway commands | Per-command timeout (maximum 1800 s), kill of the whole process tree, output caps, a concurrency limit, and a cap on background processes | `proc.py`, `test_exec_timeout_kills` |
| Secret leakage | Child processes get a scrubbed environment (no `*_KEY`, `*_TOKEN`, provider variables). `LD_PRELOAD`, `PATH` and `PYTHONPATH` overrides are refused. Output is redacted for known token formats and for the service's own secret values | `proc.py::child_env`, `support.py::Redactor`, `test_exec_env_is_scrubbed_and_secrets_redacted` |
| Accountability | An append-only JSONL audit log records every mutating request: command, approvals, exit codes, failed authentication | `support.py::AuditLog` |
| Oversized requests | 8 MB body limit; 2 MB file limit | `app.py` |

## Known limitations
- **The shell is not sandboxed.** Commands run as the service's user and can reach anything that user can,
  including the network. The workspace jail applies to the file API and to `cwd`. Path checks on shell command
  lines are heuristic and ask for approval rather than refusing. Run the service as a dedicated low-privilege user.
  On the Spark, a Docker-per-workspace backend would add real isolation; it is not built yet.
- **Approval decisions are trusted.** Anyone holding the token can also approve. AgentForge never exposes an
  approval tool to the model; approvals come only from the dashboard user.
- **No TLS.** Rely on the SSH tunnel for encryption, or put the service behind a TLS-terminating proxy on the LAN.
