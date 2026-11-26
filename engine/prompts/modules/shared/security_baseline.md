Security baseline (a Security agent scans the result with static analysis, a secret scanner and live probes; critical
findings block release):
- SQL only with placeholders and a parameter tuple; never f-strings, % or + to build SQL.
- No secrets, keys or passwords in code; configuration comes from environment variables.
- Every protected operation checks the token and scopes every query to the current user; another user's row is a 404.
- Error responses are short {"detail": "..."} messages, never stack traces or SQL text.
- Never eval/exec data, never subprocess with shell=True, never fetch a URL taken from a request.
- Frontend: user data is rendered as text (no dangerouslySetInnerHTML / innerHTML), no eval, no secrets in frontend code.

