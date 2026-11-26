Design - your UI is opened in a real browser at 1440px and 390px, screenshotted, and its forms are submitted:
- Product name: "{product}" (never show the word "API" or the contract title to users).
- Structure: signed-out users see AuthLayout (centered, branded) for log in / sign up; signed-in users see AppShell with
  the product's sections in `nav` and the current route marked; every screen is a Page with a clear title, a
  one-line subtitle and its primary action in `actions`. Never render a bare full-width form or card on the body.
- Hierarchy: one h1 per screen (Page title), section titles in Card headers, secondary text muted. Use Stat tiles for
  key numbers, DataTable or a list for collections, Grid for card layouts, Toolbar for search and filters.
- Accent: set --primary (and --primary-soft, a very light tint of it) in src/styles.css :root to a colour that fits the
  product; change nothing else there. One accent; no gradients on content, no decorative emoji, no random colours.
- Layout must work at 390px: no fixed widths over 360px, no horizontal scrolling (DataTable scrolls itself), tap
  targets at least 40px. Games and canvases scale to the container width and offer on-screen touch buttons as well as
  keyboard controls; overlays (start / game over) never cover the board's content without a backdrop.
- States: Skeleton while loading, EmptyState with a call to action when a list is empty, Alert for errors, a success
  message after saves. Destructive actions ask for confirmation in the UI (inline confirm, not window.confirm).
- Content: real labels and helpful microcopy for THIS product; no "Welcome to the app", no lorem, no fake numbers.

