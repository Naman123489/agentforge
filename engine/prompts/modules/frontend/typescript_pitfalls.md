TypeScript is strict and the build fails on any type error. Avoid these known mistakes:
- Never use useAsync for a form submit or a mutation; use useAction. Never render a value that may be void
  (`{data && ...}` where data is void): use `save.done` for success messages.
- useAsync and useAction return OBJECTS, not arrays: `const login = useAction(...)` then login.run(...),
  login.pending; never `const [run, state] = useAction(...)`. Button takes `loading`, not `pending`.
- Never cast errors (`err as ApiError`, `null as ApiError`): use `errorMessage(e)` / `errorStatus(e)` or
  `e instanceof ApiError`. Type catch variables as unknown.
- Use only props a component declares (Button variant: "primary" | "secondary" | "ghost" | "danger"; Button has
  no href - for navigation use <a className="btn btn-primary" href="#/route">).
- Optional string props take a string or undefined: `error={bad ? "Title is required" : undefined}`, never
  `error={bad && "..."}` (that passes false).
- Field is only an <input>: use TextArea for multi-line text and Select for choices.
- Event handlers use React's types (`import type { FormEvent, MouseEvent } from "react"`), not the DOM's global
  MouseEvent/Event. Every page and component you use in App.tsx must be imported there.
- Values typed unknown cannot be rendered; narrow them (String(x), Array.isArray(x)) first.
- When one form handles create and edit, call the matching operation in each branch with its own request type
  (no union-typed body).
- Imports follow ONE convention:
    pages and components: `export default function RecipesPage()`, imported as `import RecipesPage from "./pages/RecipesPage"`;
    helpers are named: `import { Button, Card } from "../components/ui"`, `import { useAsync, useAction } from "../lib/useAction"`.
  Relative paths depend on the file's folder: from src/App.tsx use "./api/generated", "./lib/...", "./pages/...";
  from src/pages/* and src/components/* use "../api/generated", "../lib/...", "../components/...".
- Use operation and type names exactly as listed in the generated client below.

