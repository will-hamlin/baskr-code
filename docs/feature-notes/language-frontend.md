# Language browsing

Optional language metadata is preserved by the API
adapter and shown quietly on cards and table rows. The shared flagged/saved
table filters known languages and unknown older records, composing with existing
label/search/sort controls. Locale display names have a readable fallback.

Settings lists the source capabilities returned by the backend rather than
assuming six hard-coded adapters. GET/PUT settings now return supported_sources;
older servers still work via the existing fallback list. HAL/SciELO/J-STAGE
appear only when their backend adapter branches are included. Their activation
requirements remain in those feature notes. No sources are enabled by this UI.

The language-metadata branch is required to populate language on real papers;
this branch remains compatible with older responses where the field is absent.
Tests exercise known/unknown filtering and names. CI covers React tests/build
and the complete backend unit/integration suites.
