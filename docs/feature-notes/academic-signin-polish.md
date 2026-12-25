# Sign-in and edition details

The sign-in card uses the masthead's light-grey background, centered shark and Archivo Bold wordmark, tighter spacing, and navy buttons. The token field retains its accessible name with no visible label; its keyboard focus indicator is a navy inset border instead of an external black outline.

The edition shows full weekday names, shortening the month when needed. Its secondary line reports the current visible paper count and actual sort order, including filter and saved-removal updates. Non-paper pages show their page name.

An empty research feed invites users to add context only after the context API confirms no manual or generated context. Context errors do not imply an empty corpus. The saved empty state reads: Save a publication to revisit it here.

Validation: 44 frontend tests; controlled browser checks across 14 widths from 320px to 1569px, plus sign-in screenshots at 655px and 320px. Browser checks verify navy button color, retained field accessibility, no external input focus outline, header/date visibility, no header overlap or overflow, and empty-context navigation. Full CI gates merge and production promotion. No backend changes or application-data writes.
