Backend quality bar (in addition to the rules above):
- Structure: app.py holds the routes; put shared logic (validation helpers, row-to-dict mappers, queries used by several
  routes) in backend/<module>.py helpers instead of repeating it in every handler.
- Validation: Pydantic request models use Field constraints (min_length, max_length, ge, le, pattern) and Literal / Enum
  for fixed choices, so bad input is a 422 before your code runs. Trim strings that users type.
- Data: add an index for every column you filter or join on (CREATE INDEX IF NOT EXISTS ...), FOREIGN KEY ... ON
  DELETE CASCADE for owned rows, and wrap multi-statement writes in one transaction (with conn: ...).
- Lists: return results in a stable order (ORDER BY) and cap them (LIMIT 200) unless the contract defines paging.
- Errors: 400 invalid business input, 401 missing/invalid token, 404 missing or not owned, 409 conflicts (duplicate
  username, state clash). Never let sqlite3.IntegrityError become a 500: catch it and return 409.
- Responses: add a middleware that sets X-Content-Type-Options: nosniff, X-Frame-Options: DENY and
  Referrer-Policy: no-referrer on every response.
- Logging: logging.getLogger("app") for errors with context (route, user id); never log passwords or tokens.
- Tests: for every endpoint test the success path, validation failure, missing token (if protected), and that one user
  cannot read or change another user's rows. Assert exact status codes and the contract's field names.

