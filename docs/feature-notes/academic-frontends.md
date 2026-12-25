# Journal + Index frontend mockup

This note describes the fictional static preview.

## Pages

- `/academic/#/`: Research review dashboard, explicitly newest first, with a
  sans-serif page heading, serif paper titles and matched context beside each paper.
- `/academic/#/saved`: Index-style saved library with search, relation filtering,
  publication-date/title sorting, paper details and removal from saved papers.
- `/academic/#/lab-context`: Index-style questions, assumptions and background,
  with search/type filtering and working add/edit forms.

One header, original shark logo/name, and shared navigation tie the pages
 together. White/off-white surfaces, plain rules and system fonts remain.
The revision removes numbered entries, repeated category counts, excess
metadata columns, decorative copy and the old design selector. Body copy is
16–18 px, metadata 14 px, and secondary labels at least 13 px. Phone tables
become readable stacked rows with their actions still visible.

All papers are fictional. Saves, notes and context changes live only in this
browser tab's session; the storage namespace is separate from the old studies.
Paper notes retain their draft when Save paper is clicked. There are no backend
calls, real data edits, paid actions, or authentication changes in this mockup.

## Run

From `frontend/user-platform`, run `npm ci` and `npm run dev`, then open
`http://localhost:5173/academic/`. Or serve its `public` directory with
`python -m http.server 5184 --bind 127.0.0.1` and visit
`http://127.0.0.1:5184/academic/`. Assets carry a revision query to prevent the
earlier study scripts from being reused alongside the new page shell.

## Verification

- Existing frontend suite: 7 tests passed; production build passed.
- All three pages visually inspected at 1360 px and 390 px widths.
- Browser checks: context edits and additions, required-field validation,
  persistence after reload, type filters, saved-paper sorting, paper saves,
  note preservation, Escape dismissal, and keyboard skip-link navigation.
- Phone pages have no horizontal document overflow. Main content remains
  reachable through the skip link without changing the current page.

These are functional mockups for design review. Live data integration, complete
accessibility auditing and cross-browser acceptance remain separate work.

## Annotation pass — 2026-09-06

- Removed the sample topic eyebrow and renamed the landing page/navigation to
  Research review. Its sans-serif heading matches the other primary pages.
- Widened the shared desktop container from 1160 to 1440 px, retaining 48 px
  minimum side gutters and bounded paragraph lengths. Workspace name is bold.
- Kept the date/order summary and added a restrained activity row: example
  papers scanned in 24 hours, example refresh age, and a researcher-save metric
  explicitly marked Tracking planned. These are not live or globally measured
  counts; saving a paper in this preview does not increment the planned metric.
- Replaced generic research questions with per-paper matched-context snapshots.
  Fictional numeric similarity scores meet the example 0.35 cutoff. They are
  not confidence percentages. Snapshots remain unchanged by later context edits;
  this prototype does not recompute embeddings or call the screening pipeline.
- Verified at 1569 px and 372 px. At desktop the main container is 1440 px;
  at phone width no horizontal page overflow occurs. Filtering to Answers shows
  the relevant paper and its single matching question together. Existing
  frontend tests and production build pass.

### Compact ticker refinement

Following the supplied NYT reference, replaced the full-width activity section
with a small three-row ticker beside the date on desktop. Labels and values
are 13 px, values are bold/right-aligned, and thin horizontal rules separate
rows. On phones the same compact table sits below the date, with no horizontal
overflow. The sample-data label and planned researcher-save value remain.
Production build and desktop/phone visual checks passed.

### Ticker/date position swap

Moved the activity ticker before the date in reading order: ticker left and
date right when side by side, ticker above the date on phones. The divider
now sits on the ticker's right edge. Numeric styling remains unchanged pending
clarification of the truncated annotation. Production build passed; browser
checks at 729 px and 372 px confirmed the order and no horizontal overflow.

### Compact review heading

Moved search and relation filtering into the title area, removing the separate
full-width toolbar on Research review. Reduced the gap below navigation and
above the first article; the first title is about 145 px higher at the annotated
desktop width. Kept the article typography and later article spacing intact.
The header rearranges at tablet and phone widths, and the relation selector
retains an explicit accessible name when its visible label is omitted.
Production build passed. Browser checks covered desktop, 1000 px and 372 px
layouts, search results, relation filtering and the associated paper count.

### Publication labels and final header annotations

- Changed the page heading and browser title to Flagged Publications.
- Moved the relation selector to the right edge of the Latest research column
  heading, retaining it on phones and preserving its accessible name.
- Removed the screening-threshold subtitle and reduced the first-row gap.
  Desktop and mobile context headings now read Matched context & relevance score.
- Removed the activity caption and used the requested fictional save count 347.
  All ticker values remain mock data; no tracking or backend integration added.
- Reordered the edition summary to paper count followed by Newest first.
- Enlarged the shark and wordmark; desktop header remains 108 px high.

Production build and diff checks passed. Browser checks confirmed desktop and
372 px layouts without horizontal overflow, the visible mobile filter, filtered
paper results, and intact selectors on Saved papers and Lab context.

### Profile and restrained color accents

Added an outlined profile icon beside the account label. Enlarged the desktop
shark to 78 x 60 px and wordmark to 46 px, moving navigation right while keeping
the header at 108 px. Smaller-screen branding fits within the existing header;
top alignment removes extra inline baseline space on phones.

Activity values use muted green. Relation labels now have gentle highlights:
rose for Contradicts, blue for Extends, sage for Answers and sand for Background.
The same colors apply in the saved-paper index, with text labels retained.
Production build and diff checks passed; desktop and 372 px browser checks
confirmed the colors, profile icon, header sizing and no horizontal overflow.

### Tentative classification wording

Updated display labels to Proposed contradiction, Proposed answer to open
question, and Possible extension of research across cards, filters, saved papers
and assessments. Question is displayed as Open question in matched context and
context forms/filters, preserving the existing stored category values.
Widened selectors and saved-paper relation columns to accommodate the labels.
Brightened activity values to #00852f and increased the account name to 28 px
so its capital height visually matches the profile icon.

Production build and diff checks passed. Browser checks verified the renamed
answer filter, phone layout without overflow, and Open question context options.

Follow-up: reduced the account name from 28 px to 18 px after visual feedback.
Browser verification confirms 18 px text and the unchanged 108 px header.

### Filter counts and account navigation

- Relation options show counts from the current search and library before the
  selected relation is applied. All relations starts at 6; Background at 1.
  Context type options also carry counts. Zero-count options remain visible.
- Restyled the native filter with a restrained background, border, custom
  chevron and focus treatment, preserving keyboard and native select behavior.
- The account name now opens a disclosure menu with Account settings, Instance
  settings, Notifications, Team & access and Log out. Escape and outside clicks
  dismiss it. On narrow screens the profile icon and arrow remain available.
- Added corresponding mock pages. Settings persist only in sessionStorage;
  team membership is fictional and Log out previews a signed-out screen without
  touching authentication. Saved settings do not configure the real scanner.

Validation: all 10 frontend tests passed, including 3 new tests covering search,
library scoping/removals and zero/context counts. Production build passed.
Browser checks covered counted search results, all five menu destinations,
settings persistence after reload, Escape dismissal and mobile overflow/layout.

Follow-up: the filter now sizes to the selected option via field-sizing: content.
Browser checks measured 132 px for All relations and 265 px for the answer label;
the existing maximum width still constrains it on narrow screens.

### Sans-serif type experiment

Switched interface typography, primary headings and Index titles to Segoe UI,
with system sans-serif fallbacks. The baskr wordmark retains Arial and the
journal article typography retains Georgia. Verified desktop and 372 px layouts:
no horizontal overflow, and desktop header remains 108 px. No external font fetch.

Typeface follow-up: trying Trebuchet MS for interface text and headings, retaining
the bold primary heading. Desktop and 372 px checks show no horizontal overflow.

### Source Sans 3 and relevance badges

Replaced Trebuchet with locally served Source Sans 3 variable Latin WOFF2 from
@fontsource-variable/source-sans-3 5.3.0 (npm registry). Its SIL OFL license is
included under public/academic/fonts. The serif paper text and baskr wordmark
retain their established fonts.

Relevance is displayed on a 0–100 scale (0.78 becomes 78), not as a confidence
percentage. Badges use a light-grey background and progressively darker text,
reaching black at 100; displayed values strictly above 80 are bold.
All 12 frontend tests and the build pass, including two score presentation tests.
Browser checks confirmed font loading, regular 78/bold 83, distinct grey shades,
and desktop/372 px layouts without horizontal overflow.

### Grey header and revised badge contrast

Removed the score-weight threshold; all score badges are regular weight.
The grey ramp now spans 35 (#a0a0a0) through 100 (black), making the difference
between lower and higher matches more visible. Updated score tests accordingly.
Flag labels use a solid pastel background, explicit line height, symmetric
padding and flex centering. The activity ticker now orders scanned, Total papers
saved by researchers, then Last refresh. Added a full-width very light grey
masthead background while preserving content alignment.

All 12 frontend tests and the build pass. Browser checks confirm regular score
weights, the new shades, stat order, centered flags and no mobile overflow.

### Paper source link placeholder

Added View paper beside Read assessment and below the metadata in the assessment
panel. All links currently open the same example arXiv paper (1706.03762) in a
new tab, with a placeholder tooltip and noopener/noreferrer. Verified feed
placement and the assessment link destination in the browser.

### Saved views and simplified paper popups

Removed the feed's Read assessment action; paper titles still open the assessment,
and View paper remains the external source link. Popup bars contain only Close,
relation badges retain their colors, and a press and click on the backdrop closes
the popup. Clicks inside and drags starting inside leave it open. The review
heading and header account name now use regular weight.

Saved papers now says Papers worth revisiting. Its default view omits table
headers and places each paper's reason and matched context in a light grey panel.
A session-persisted Condensed view toggle shows only title, authors, relation,
and Remove in a compact table. Filtering, sorting and removal use the same library
state in both views. On narrow screens the compact table scrolls within its region.

All 15 frontend tests and the build pass. Browser checks covered the two desktop
and 372 px layouts, filtering and removal with the sample library restored,
colored popup badges, outside-click dismissal, and regular heading/account weights.

### Saved heading and navy branding

Moved Condensed view beneath the saved subtitle and reduced its spacing. The
subtitle now includes the live saved count, with the number underlined, replacing
the separate count at the right. The shark and wordmark use a muted navy tint.
Verified desktop and 372 px layouts, underline styling, and the view toggle.

### Inline saved count and context backgrounds

Removed the saved subtitle. Saved Papers now includes the live count in
parentheses in dark grey. Research-review context matches use light grey
backgrounds with inset padding. Verified desktop and 372 px layouts.

### Toolbar view option

Removed the masthead's bottom border and moved Condensed view after Sort in the
saved-paper toolbar. The controls wrap on narrow screens. Verified the toggle,
desktop placement, and 372 px layout without page overflow.

### Saved view switch and flag terminology

Replaced the toolbar checkbox with a Detailed / Condensed radio switch opposite
the Saved Papers heading. The choice remains session-persisted with keyboard
focus preserved. Classification filters, accessible labels, and the condensed
table heading now say Flag / All flags. Verified both views, desktop and 372 px
layouts, JavaScript syntax, and all 15 frontend tests.

### Condensed reasons, top context and flag palette

Condensed rows now show title, reason for flag, the highest-scoring context
above the screening cutoff, and Remove. Each full row uses its flag's pastel
background; a screen-reader label preserves the category. The shared palette
also colors flag dropdown options, using progressive base-select styling where
supported. Context-type filters remain neutral. Highest-match selection is
order-independent and handles empty matches. All 16 tests and the build pass.
Verified row content, dropdown colors, filtering, and mobile overflow behavior.

### Neutral condensed rows and selected filter color

Restored neutral condensed rows and replaced Reason for flag with the colored
Flag badge. The most relevant context remains. Dropdown options are neutral;
only the selected flag control gets its flag color, and All flags clears it.
Verified the table, neutral open menu, selected tint, reset, and JavaScript syntax.

### Uniform research items

Removed the first-item lead class and its title-size and spacing overrides.
Every review item now uses the same typography and padding. Verified equal
computed styles for the first two items at desktop and 372 px widths.

### Search in the flag controls row

Moved research-review search from the page heading into the All flags controls
row and removed Latest research. Shared search markup preserves saved/context
search behavior. Removed obsolete heading-search CSS. Verified filtering, one
search input per page, and mobile wrapping without overflow; restored all six papers.

### Relevance column and tighter controls

Added the top matched context's 0-100 relevance score to the condensed table
and Highest relevance sorting for both saved views. Missing matches sort last.
The saved toolbar has a grey background and reduced height. Review controls now
have a smaller gap before the first paper, and activity values match the navy
wordmark. Verified score order 88, 83, 72, 61 and filtered order 83, 61, mobile
overflow, navy color equality, and 10 px first-item top padding. All 16 tests
and the build pass.

### Consolidated saved heading and column bar

Moved saved search into the heading between the title and view controls. Sort
and flag controls follow the view switch, with the redundant visible Flag label
removed but accessible labels retained. The former toolbar is replaced by the
single grey table header at the same position. Controls wrap on small screens;
the detailed view retains them without a duplicate toolbar. Verified search,
filtering, relevance sort, both views, and 372 px layout without overflow.

### Matching saved controls

Added a search underline and reversed the saved controls to Flag, Sort, View.
All three now use matching dropdown styling, including the Detailed/Condensed
view choice. The relevance header stays on one line with more column space.
Verified both views, flag filtering, relevance sorting, equal control heights,
and a 372 px layout without page overflow. All 16 tests pass.

### Saved actions and search styling

Removed the action column from condensed view and placed Remove beside View paper
in detailed view. Redistributed the condensed column widths and removed the
unused detailed action column. Search keeps its heading position and now matches
the dropdown border, background, radius, and desktop height instead of an underline.
Verified four condensed columns without Remove, adjacent detailed actions on
desktop and mobile, working search, and no page overflow at 372 px. Syntax and
diff checks pass.

### Shared activity header and page alignment

Moved the research activity/date summary into the masthead between navigation
and the lab menu, using a compact stack that wraps below navigation on small
screens. The saved heading now reads Saved papers, and its search aligns right
beside the filters. Research and saved headings share top spacing: verified
156 px on desktop and 252.375 px at 372 px width, without page overflow.
All 16 tests and syntax/diff checks pass.

### Restore research summary and saved count

Restored the activity/date summary beside the research title and removed it
from the shared masthead, including the temporary compact header styling.
Restored the dynamic Saved papers count in navy (#203b55). The wordmark now uses
locally hosted Archivo Bold from Google Fonts, with its OFL license included.
Verified the font loads, the navy count reads (4), the summary is in the research
heading only, and both pages fit a 372 px viewport. Syntax/diff checks pass.

### Relocate the summary without restyling

Moved the unchanged research summary between navigation and the lab menu.
Its original fonts, row spacing, colors, divider, and side-by-side date layout
remain. The date hides at widths up to 1450 px; tighter headers wrap the stats
below navigation. Verified the original 320 px stats width and 13 px text at
1294 px, full summary with Georgia date at 1600 px, and no page overflow at
372 or 1120 px. Preserved the research heading position. Syntax/diff checks pass.

### Balanced masthead spacing

Distributed the available header space evenly between the logo, navigation,
research summary, and lab menu instead of leaving the excess gap before stats.
The summary formatting and responsive date behavior are unchanged. Verified
three equal 66.36 px gaps at 1569 px and 49.69 px gaps at 1294 px, with no page
overflow at 372 px. Diff check passes.

### Square account icon

Replaced the visible lab name and chevron with a 44 px square user-icon trigger.
The existing account dropdown and accessible label remain; lab identity is shown
inside the dropdown. Removed obsolete name/chevron styling. Verified opening,
all five menu links, Escape dismissal, and mobile placement without overflow.
Syntax and diff checks pass.

### Group header controls after icon reduction

Rebalanced the header into two groups: logo/navigation on the left and
stats/date/account icon on the right. Uses a 48 px logo-to-navigation gap and
32 px summary-to-icon gap at desktop sizes, with flexible space between groups.
Kept summary formatting and mobile wrapping. Verified fit at 1569, 1294, and
372 px; diff check passes.

### Archivo page headings

Changed the research title to Flagged publications and applied Archivo Regular
to page headings across research, saved papers, lab context, and settings.
Added a locally hosted regular font alongside the existing licensed bold font.
Verified the real 400-weight font loads on all three main tabs and the research
heading fits at 372 px without page overflow. Syntax and diff checks pass.

### Consistent Lab context styling and heading revert

Restored Source Sans 3 page headings while keeping lowercase publications and
the Archivo wordmark. Removed the unused Archivo Regular asset. Lab context
now shares saved-page heading alignment, boxed search/filter controls, a neutral
Add button, grey column header, and compact table spacing. Search and filters
sit in the heading; the former subtitle/toolbar duplication is removed. Notes
and Edit actions remain, with a horizontally scrollable table on small screens.
Verified search, type filtering, Add/Edit dialogs without data changes, heading
fonts on all tabs, and no mobile page overflow. All 16 tests pass.

### Consistent header spacing across tabs

Verified identical masthead geometry across all three tabs. Aligned the saved
and context search positions by reserving the same minimum control-group width,
and aligned the research divider with the library table header. Added a stable
scrollbar gutter so differences in page length do not shift the shared header.
Verified desktop title positions match exactly, saved/context search coordinates
match, and mobile masthead heights and title positions match with no overflow
at 372 px. Diff check passes.

### Research controls in the shared heading

Moved research search and flag selection into the same heading grid used by
Saved papers and Lab context. Replaced the old control row with a grey Publication /
Matched context & relevance score column-name bar using the existing column grid.
Removed obsolete research-control layout rules. Verified identical title/search
positions across all tabs, working search and flag filtering, and mobile fit
without overflow. All 16 tests plus syntax/diff checks pass.

### Research page cleanup

Grouped search and flag filtering at the top right. Rebalanced the publication
and context columns, reduced the gutter, and aligned the grey labels and row
content with shared insets. Standardized row padding and tightened title,
metadata, and summary spacing. Save now sits beside View paper; context cards
start alongside each publication. Mobile cards stack with smaller titles.
Verified Save/Unsave restores the original state, flag filtering, and layouts
at desktop, 1000 px, and 372 px without overflow. All 16 tests pass.
