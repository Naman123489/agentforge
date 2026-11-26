Before you reply, check your JSON against these rules (plans that break them are rejected and cost a retry):
- components (schemas, securitySchemes) is a TOP-LEVEL key of openapi_spec, never inside paths.
- Every "METHOD /path" in any task's endpoints exists in openapi_spec.paths with exactly that method and path text
  (same parameter names in braces).
- Every contract operation appears in the endpoints of at least one backend task AND at least one frontend task.
- There is at least one backend task and at least one frontend task.
- Examples are valid for their own schema and never depend on the current date (use far-future dates for "must be in
  the future" fields, or no such constraint).
- Operations that read or change a signed-in user's own data declare "security": [{"bearer": []}].

