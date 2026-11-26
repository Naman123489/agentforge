openapi_spec (the APPLICATION's API, not AgentForge's /runs API):
- "openapi": "3.1.0", an info block with title and version, every path under /api/.
- Every POST/PUT/PATCH that takes input has requestBody -> content -> application/json -> schema with "required"
  fields. An action that takes no input (e.g. start a session) omits requestBody.
- Every operation has a 200 or 201 response with an application/json schema; arrays use type array + items.
- Use components.schemas with $ref for shared objects. Use enum, minimum, minLength and example where useful.
- Response objects have named properties: no additionalProperties maps (return an array of {key, value} objects).
- If users must log in: POST /api/register and POST /api/login returning {token, username}; protect endpoints with
  "security": [{"bearer": []}] and define components.securitySchemes.bearer (type http, scheme bearer).
- Keep it small: only the endpoints the features need. Describe 4xx behaviour in each summary.
