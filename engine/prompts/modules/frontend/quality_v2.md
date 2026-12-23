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
- **3D quality:**
  - Every <ThreeCanvas> must include at least one light (AmbientLight or PointLight) or geometry will render black.
  - Use OrbitControls only on interactive 3D scenes; decorative scenes should not include controls.
  - Keep triangle counts low: prefer Box/Sphere from "@/lib/useThreeScene" over imported GLTF models unless required.
  - Canvas must have explicit height (e.g. style={{ height: "400px" }}) — an unbounded canvas collapses to zero height.
  - Do not place <Canvas> inside a flex item without a defined height; it will not render.
- **Animation quality:**
  - Use Framer Motion variants defined outside components (not inline) to avoid re-creating on every render.
  - Use staggerContainer/staggerItem for list entrances, not manual index-based delays.
  - Respect prefers-reduced-motion: wrap motion variants in a check or use ReducedMotion from framer-motion.
  - Never animate layout properties (width, height, top, left); use transform (x, y, scale) and opacity.
