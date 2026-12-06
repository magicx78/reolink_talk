# Notes for Claude sessions in this repository

Home Assistant custom integration (HACS) for two-way talk on Reolink cameras.
The owner writes German; code, README, changelog and GitHub comments are English.

## Design: IoT OWL

All of the owner's projects share the "IoT OWL" look. The reference is
`magicx78/ha-openwrt-router`; the brand source is `magicx78/owl-brand`.

- Dark only. Background `#02010a` / `#060412`, acid green `#aaff00` (main
  accent), teal `#00ffaa` (info), yellow `#ffc400` (warning), pink `#ff0088`
  (errors, small accents), text `#d8f0c0`, muted `#697d5d`.
- Fonts: Syncopate 700 for headings, Barlow 400-600 for body, JetBrains Mono
  for small labels. Do not add font files to this repository.
- Text contrast at least 4.5:1.
- README pattern: centred banner, bold tagline with one subline, four badges
  with dark labels (RELEASE and HACS green, TESTS teal, COMMUNITY pink), a
  centred link row, an "Important" callout, numbered headings such as
  "`01 /` At a glance", two-column emoji tables, a Links table, and the
  sign-off "OPEN SOURCE · VIBE CODING · COMMUNITY".
- Banner: 1200x340 (shipped at 2x), faint green grid, green glow on the right,
  mono kicker line, two-line title (white, then green), thin line art.
- No owl mark. Icons are product-specific line art in the brand colours.
- Sources are the SVGs in `brand/` and `docs/`; PNGs are rendered with
  `node brand/render.js <fonts-dir>`.

## Open points (as of 2026-12-06)

Remove an item here when it is done.

- v0.4.1 is released (short-clip fix from PR 12). The owner has not yet
  confirmed it on their own camera: a normal announcement and a very short
  sound.
- PR 15 (music streaming and camera volume, taken over from PR 13 by
  inventor7777) is a draft. It must be tested on a real camera before it is
  merged or released. Its description has the checklist. The fixes from the
  second review round were not reviewed independently again.
- PR 13 stays open until PR 15 is merged; then close it with thanks.
- Unanswered hardware question: with the option "use the camera's general
  speaker volume" switched on, does siren or alarm loudness change too?
- No camera is available to Claude sessions. Say so in every report; never
  claim audio was tested.

## How releases work

Merging to `main` publishes a release only when the version in
`custom_components/reolink_talk/manifest.json` has no tag yet. Changing the
version is the owner's decision. Home Assistant re-reads a custom repository
only every 48 hours, so a new release may need "update information" there.
