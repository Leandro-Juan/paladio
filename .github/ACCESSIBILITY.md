# Accessibility Statement

Paladio aims to be usable by everyone, regardless of assistive technology, input device, visual preference, or language. Accessibility barriers are treated as bugs.

## Standard and current status

Paladio targets **WCAG 2.2 Level AA** across its web interface (`frontend/`) and documentation portal.

Because Paladio is an open-source project maintained by one person, it has not undergone a formal third-party accessibility audit. Conformance is **partially conformant** and improved continuously as issues are reported and components are updated.

## What Paladio currently supports

- **Color contrast and themes:** Three themes (`light`, `dark`, and `silent-waters`) defined through CSS custom properties in `frontend/src/app/globals.css`, targeting at least **4.5:1** contrast for normal text and **3:1** for large text, UI boundaries, and focus indicators, with dedicated `--color-text-on-accent` foreground tokens on dark and accent surfaces.
- **Typography and readable figures:** Two typography modes (`inter` and `classic`) with `font-variant-numeric: tabular-nums` on prices, dates, times, coordinates, and counters.
- **Keyboard navigation and focus visibility:** Global `:focus-visible` outlines (`2px` `--color-focus-ring`, `2px` offset) across interactive controls, `Escape` dismissal with automatic focus return on dialogs and popovers (`useEscapeAndFocusReturn`), and keyboard support in navigation (`Sidebar` / `FloatingDock`), help search, and pickers.
- **Reduced motion:** Respects `prefers-reduced-motion: reduce` across CSS transitions, smooth scrolling, view transitions, toast animations, and animated overlay mounts (`useAnimatedMount`).
- **Semantic markup and screen reader cues:** Navigation and section landmarks, modal dialogs with `role="dialog"` and `aria-modal="true"`, localized `aria-label`, `aria-pressed`, and `aria-current` attributes, `aria-live="polite"` status regions (toasts, loaders, calibration prompts), and tooltip-to-`aria-label` propagation.
- **Internationalization and RTL layout:** 11 locales (`ar`, `de`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `pl`, `pt`, `zh-CN`) with dynamic `<html lang>` updates and automatic right-to-left (`<html dir="rtl">`) layout mirroring for Arabic.
- **Non-visual interfaces:** The REST API and FastMCP server (`/mcp` HTTP and `stdio`, 82 tools) allow inspecting and managing trips, budgets, transit, and wallet entries through text-based or assistive clients without relying on the interactive map.

## Known limitations

- **Interactive maps and spatial controls:** Leaflet and MapLibre GL map canvases (`TripMapView`, `VaultMap`) and pointer-driven spatial radius controls remain difficult to use with keyboard-only navigation or screen readers. Itinerary lists, transit legs, and MCP/API views offer text alternatives where available.
- **Drag-and-drop editing:** Some itinerary reordering and map drag interactions do not yet have complete keyboard-only equivalents.
- **Focus trapping and skip links:** Modals support `Escape` dismissal and focus return, but strict focus trapping across all dialogs and a global "Skip to main content" link are still areas for improvement.
- **User-supplied and third-party media:** Uploaded PDFs, boarding pass images, `.pkpass` barcodes, and external POI descriptions or photos depend on the accessibility of their source content.
- **Automated testing coverage:** Playwright tests verify selected ARIA states and interactive flows, but automated `axe-core` and contrast audits are not yet enforced on every route in CI.

## Reporting an accessibility issue

If you encounter a barrier in Paladio or its documentation, please report it:

1. **Preferred:** open a [GitHub Issue](https://github.com/Leandro-Juan/paladio/issues/new?template=bug_report.yml) using the Bug Report template (select **Frontend UI, Map & PWA** or **Documentation**, and include `[A11Y]` or mention accessibility in the title).
2. **Alternative / private:** email [l.juanalba@proton.me](mailto:l.juanalba@proton.me) with the subject `[ACCESSIBILITY] Paladio` if you prefer not to post publicly or if GitHub's issue form is itself a barrier.

Please include:

- The affected page, component, or workflow (and Paladio version or commit).
- Browser, operating system, theme, locale, and any assistive technology used (screen reader, keyboard-only navigation, zoom level, reduced motion).
- Steps to reproduce, what happened, and what you expected.

Paladio is maintained by one person, so triage is best effort: expect an acknowledgement within **5 days**. High-impact barriers (keyboard traps, unreadable contrast, broken forms or dialogs) are prioritized for upcoming releases.

## Guidelines for contributors

When changing UI components or styles in `frontend/`:

- Use live CSS tokens from `frontend/src/app/globals.css` across all three themes (`light`, `dark`, `silent-waters`). Keep text contrast **>= 4.5:1** and large text, UI borders, and focus rings **>= 3:1**. Never place dark text on `--color-accent-primary`, `--color-hero-bg`, or dark surfaces, and never rely on color alone to convey meaning.
- Keep visible `:focus-visible` indicators, full keyboard paths (`Escape` to close overlays and return focus, non-pointer alternatives where feasible), and hit targets of at least **40x40 px** (**44 px** on touch).
- Honor `prefers-reduced-motion: reduce` for all new transitions and animations.
- Use semantic HTML and localized ARIA labels through `useTranslation()` (`t(...)`) across all 11 locales in `frontend/public/locales/`, preserving Arabic RTL layout (`<html dir="rtl">`).

See [CONTRIBUTING.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/CONTRIBUTING.md) and the [Developer Guide](https://github.com/Leandro-Juan/paladio/blob/main/docs/contributing/developer-guide.md) for development setup and verification commands.
