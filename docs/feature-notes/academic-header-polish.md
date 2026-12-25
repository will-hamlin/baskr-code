# Academic header and empty-state polish

The research-review column bar stays visible while loading, when no papers exist, and when filters match nothing. Saved views retain their existing layouts.

Refresh age is shown as just now, 12m ago, 2h ago, or 1d ago. It updates every 30 seconds without a network request, retains the exact timestamp in a tooltip, and clears the timer on unmount. Missing timestamps remain unavailable.

The masthead uses a compact date at narrower desktop widths, places navigation on a second row when needed, and keeps date and activity visible on mobile. No backend, data, or deployment configuration changes.

Validation: 40 frontend tests, including relative-time boundaries, timer cleanup, and the empty feed divider. Browser fixture checks cover 11 widths from 320px to 1569px, including the reported 1294px width; date and stats visibility, header overlap, page overflow, and existing paper/context/account actions are checked. Screenshots reviewed for empty desktop, populated tablet, and mobile layouts. CI runs the complete backend and frontend suites before the dev merge and production promotion.
