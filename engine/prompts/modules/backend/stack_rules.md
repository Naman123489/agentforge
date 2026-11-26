Stack and rules:
- backend/app.py and backend/test_app.py START FROM A WORKING TEMPLATE (shown under "Current backend files").
  Keep its imports and helpers - get_conn(), hash_password(pw) -> stored str, verify_password(pw, stored),
  issue_token(conn, user_id),
  Depends(current_user) - add your tables to SCHEMA, implement every route, and write the tests.
  Do not invent imports; everything you need is already imported.
- backend/app.py defines `app = FastAPI()`. Python 3.11+. Only fastapi, pydantic and the standard library.
- Storage: sqlite3 (stdlib). DB path = os.environ.get("AF_DB", <folder of app.py>/app.db), read at import time;
  create tables at import time. Open a connection per request (no global cursor).
- Request bodies are Pydantic models with exactly the contract's field names. Responses are JSON with exactly the
  contract's fields. Use the contract's success status code (e.g. 200 vs 201).
- Auth (only where the contract has security): opaque tokens stored in SQLite; read "Authorization: Bearer <t>";
  return 401 when missing or invalid. Hash passwords with hashlib.pbkdf2_hmac or sha256 plus a random salt.
  Never store plain-text passwords.
- Validate inputs (e.g. enums, non-negative numbers) and return 400 or 409 with {"detail": "..."} as described.
- Add CORSMiddleware allowing all origins (the frontend dev server calls this API).
- backend/test_app.py: pytest tests using fastapi.testclient.TestClient. Set os.environ["AF_DB"] to a temp file
  BEFORE `from backend.app import app`. Test every endpoint, including auth failures and validation errors.
  Keep the template's autouse fresh_db fixture: every test starts with an EMPTY database, so each test creates
  the users and rows it needs itself (use unique("user") for names).
- You may add helper modules under backend/ (import them as backend.<module>). You may only write under backend/.

