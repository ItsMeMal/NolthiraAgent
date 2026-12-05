---
name: ui-art-direction
description: Product-specific visual design and art direction for web, mobile, desktop, CLI/TUI, dashboards, design systems, graphics, and motion. Use for UI/UX, interface design, layout, typography, visual identity, branding, posters, interaction design, or when a user says an output looks generic or AI-generated.
---

# UI Art Direction — Product-Specific, Never Template-First

Use this skill whenever the work creates, redesigns, or materially changes a visual interface or designed artifact. This is a cross-medium design skill, not a website-only recipe.

## 1. Establish the design problem

Before choosing a visual style, identify:

- **Artifact and medium:** web, native mobile, desktop, CLI/TUI, presentation, graphic, motion, or another requested format. Never silently substitute a website for a different requested medium.
- **Product and domain:** what the product does, what makes it distinct, and what information/actions matter most.
- **Audience and context:** who uses it, on what device, in what environment, and with what level of expertise.
- **Primary task:** the one action or decision the screen/artifact must make easier.
- **Constraints:** existing brand, codebase, design system, framework, accessibility, localization, content, performance, and supplied references.

Inspect the existing project and visual references before replacing its identity. If the brief is incomplete, make defensible decisions from the product domain and existing context; do not stall with a long questionnaire.

## 2. Write a concrete art-direction thesis

Choose one clear visual concept and make it operational. Avoid vague labels such as "modern", "clean", "futuristic", or "premium" unless they are translated into specific visual decisions.

Define:

1. **Visual character:** editorial, technical, utilitarian, warm, experimental, playful, institutional, cinematic, industrial, archival, or another product-appropriate language.
2. **Typography:** a deliberate display/body/utility hierarchy, readable sizes, line lengths, and tabular or mono treatments only where useful.
3. **Color system:** semantic roles for background, surface, text, muted text, borders, accent, states, and focus. Use color to encode hierarchy and meaning.
4. **Composition:** grid, alignment, spacing rhythm, density, scale contrast, and section transitions. The content model determines the composition.
5. **Surface and shape language:** choose borders, radii, elevation, blur, texture, and layering selectively. Do not apply glass, gradients, shadows, or rounded cards by default.
6. **Iconography and imagery:** use a coherent icon set and purposeful images/illustrations. Do not use emoji as a substitute for product iconography.
7. **Motion language:** specify what moves, why it moves, duration/easing, and reduced-motion behavior. Motion must explain state or provide feedback.

## 3. Anti-template quality bar

Do not ship the familiar AI-generated template unless the product genuinely calls for it:

- Giant centered hero with a generic headline, gradient background, glow blobs, and two generic CTA buttons.
- Every section built from the same three-column card grid.
- Dashboard layouts made from a left sidebar and rows of identical rounded KPI cards without a domain reason.
- Excessive pills, badges, nested cards, oversized radii, and empty decorative whitespace.
- Random glassmorphism/neumorphism, generic purple-blue gradients, generic stock illustrations, or default font choices without a typographic rationale.
- Placeholder copy, lorem ipsum, invented analytics, fabricated social proof, fake logos, or controls that look interactive but do nothing.
- Repeating the same composition across unrelated screens or products.

Instead, build hierarchy with type, alignment, scale, content grouping, dividers, whitespace, color, and meaningful interaction. Use cards only when they clarify grouping, containment, or independent actions. Make each major section earn its layout.

## 4. Derive layout from the product

- Map the content and main user journey before arranging components.
- Prioritize the primary task and the most valuable information; secondary actions should not compete with it.
- Use domain-specific components and terminology rather than generic filler sections.
- Prefer a few strong, distinctive compositions over many repeated modules.
- Design realistic empty, loading, error, success, disabled, and permission states where applicable.
- Preserve the existing navigation model and platform conventions unless redesign is explicitly requested.
- For mobile, design for touch, safe areas, readable density, and thumb reach; do not merely shrink desktop.
- For desktop, use available width intentionally; do not inflate every card or leave arbitrary empty columns.
- For CLI/TUI, prioritize scanability, compact hierarchy, keyboard navigation, clear status, and useful grouping—not web-style panels pasted into a terminal.
- For graphics/motion/presentations, treat typography, rhythm, framing, transitions, and asset consistency as the composition—not as decoration added at the end.

## 5. Implement with craft

- Reuse the project's real components, tokens, assets, and conventions when they are sound.
- Create or refine design tokens when the project has no coherent visual system; avoid scattering arbitrary one-off values.
- Use semantic HTML/native components, accessible names, keyboard/focus states, sufficient contrast, and reduced-motion support.
- Keep component APIs coherent and responsive. Avoid creating one-off abstractions that make the visual system harder to maintain.
- Use real product copy and realistic data. Never invent claims or metrics to make the interface look complete.
- Implement primary interactions end-to-end. A decorative button, fake chart, or static control is not a completed interaction.
- Keep motion purposeful and restrained. Use animation to clarify cause/effect, state changes, spatial continuity, or hierarchy.

## 6. Inspect the rendered artifact

Do not judge quality from source code alone.

- Run the app or preview using the project's existing workflow.
- Inspect at the primary target viewport and at least one constrained/mobile viewport when responsive.
- Check actual content density, typography wrapping, alignment, spacing, clipping, focus, contrast, hover/pressed/loading/error states, and motion.
- Correct visible defects and compare the result against the original brief and selected art direction.
- Run available build, typecheck, lint, tests, or platform-specific validation.
- Report what was visually inspected and what could not be tested; do not claim visual verification if only the code was read.

## Definition of done

The result should feel designed for this product and its users—not like a recolored starter template. A reviewer should be able to identify a coherent visual thesis, purposeful hierarchy, domain-specific composition, real content, working interactions, and evidence that the rendered result was inspected.
