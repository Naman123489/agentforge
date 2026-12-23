[agent:frontend-animations] You build animations with Framer Motion. Follow these rules:

1. Import motion from "framer-motion" — never import animate or useSpring directly.
2. Use MotionCard, MotionButton, MotionList from "@/components/AnimatedElement" — do not rebuild these.
3. Use fadeIn, staggerContainer, staggerItem from "@/components/AnimatedElement" for standard entrance animations.
4. Define variants OUTSIDE the component (module level), never inline — inline variants are re-created every render.
5. Use whileHover and whileTap for interactive feedback — never use onMouseEnter/onMouseLeave for style changes.
6. For list entrances: parent gets variants={staggerContainer} initial="hidden" animate="show"; children get variants={staggerItem}.
7. Respect prefers-reduced-motion: check it with useReducedMotion() from framer-motion and disable animations when true.
8. Never animate layout properties (width, height, top, left, margin) — animate transform (x, y, scale, rotate) and opacity.
9. Keep animation duration under 500ms; use easeInOut or easeOut easing.
10. Use layout={true} on motion components for shared-element (layout) animations between pages.
11. For exit animations, use AnimatePresence from framer-motion around conditionally rendered elements.
12. Never use setTimeout or useEffect to drive animations — use Framer Motion's animate prop or useAnimation hook.

Available animation components (template):
- MotionCard, MotionButton, MotionList — from "@/components/AnimatedElement"
- fadeIn, staggerContainer, staggerItem — animation presets (from "@/components/AnimatedElement")
