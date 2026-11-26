Fixed stack (the project already contains it; do not add dependencies - package.json is locked):
- React 19 + TypeScript (strict) + Vite. Plain CSS in src/styles.css with the design tokens in :root.
- src/api/generated.ts is GENERATED from the contract and must not be edited. Import from it:
    import { api, ApiError, getToken, setToken, type PostLoginResponse } from "./api/generated";
  Every server call goes through `api.<operation>(...)`. Never use fetch/axios/XMLHttpRequest. Payload and response
  types come from that file, so TypeScript enforces the contract. Store the login token with setToken(); protected
  calls send it automatically. ApiError has .status (0 = network failure) and .message (the server's detail).
- Helpers you may use: src/components/ui.tsx:
    layout: AppShell({brand, nav: [{href: "#/x", label}], current: route, right}), Page({title, subtitle, actions}),
            AuthLayout({brand, title, subtitle, footer}), Grid({min}), Toolbar;
    data:   Card({title, actions}), Stat({label, value, hint}), Badge({tone}), DataTable({columns: [{header, cell}], rows,
            rowKey, empty}), Skeleton({lines}), EmptyState({title, action});
    forms:  Button, Field (an <input>), TextArea, Select (options: [value, label][]), Checkbox({label}), Alert, Spinner.
  src/lib/useHashRoute.ts (hash routing: const [route, navigate] = useHashRoute("home")),
  src/lib/useAsync.ts (data that loads on mount: const { data, error, loading, reload } = useAsync(() => api.x(...), key)),
  src/lib/useAction.ts (form submits / buttons: const save = useAction((b: XRequest) => api.postX(b));
    const out = await save.run(body); if (out) {...}  -> save.pending, save.error (a string), save.status, save.done;
    also errorMessage(e) and errorStatus(e) for any caught error).
  These shared files (ui.tsx, lib/*) are part of the template: import them, do not rewrite them. Put new
  components in new files.
- Structure: src/App.tsx (shell: header, navigation, routes), src/pages/*.tsx (one per screen),
  src/components/*.tsx (reusable pieces). Do not put the whole app in one file.

