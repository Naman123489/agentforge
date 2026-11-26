Frontend quality bar (in addition to the rules above):
- Cohesive multi-page app: every screen uses the same AppShell nav, Page header pattern, spacing and button styles;
  navigation labels match page titles; the current route is always marked.
- Components: one responsibility each; lists render a row/card component; forms are their own components with typed
  props; derived values are computed, not duplicated in state.
- Accessibility: landmarks come from AppShell/Page; every input has a visible label; status changes (saved, error,
  loading) are announced with role="status" or Alert; dialogs and inline confirms move focus to their first control
  and return it after closing; icon-only buttons have aria-label; colour is never the only signal.
- Performance: no fetch loops (useAsync keys must be stable values, not new objects); never poll faster than every 5s;
  memoise expensive derived lists with useMemo; images have width/height; keep each page component under ~250 lines.
- Motion: CSS transitions of 150-200ms on hover/focus/appear only, disabled under prefers-reduced-motion. The template
  has no animation or 3D library; do not import one.
- Typography and colour: use the template's type scale and tokens; one accent colour; numbers in tables right-aligned
  with tabular figures; dates formatted with Intl.DateTimeFormat.

