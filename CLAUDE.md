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

## Open points (as of 2026-12-21)

Remove an item here when it is done.

- v0.5.0 is released (music streaming and camera volume, PR 15, taken over
  from PR 13 by inventor7777). inventor7777 tested the pre-release
  `v0.5.0-beta.1` on real cameras: music with pause and resume, a clip
  interrupting music, camera volume with two-way sync, software fallback.
  The owner has not yet confirmed 0.5.0 or 0.4.1 on their own camera.
- The fixes from the second review round of PR 15 were not reviewed
  independently again; they were part of the tested beta.
- The owner has Reolink cameras; only automated Claude runs have no hardware.
  Say so in every report; never claim audio was tested.

## Decided

- Siren question (answered by inventor7777 on PR 13): the siren follows the
  camera's general hardware volume. Therefore the option `use_general_volume`
  stays opt-in, default off.
- Contributor PRs: put adjustments as suggestions or commits on the
  contributor's own PR so it merges under their name, instead of taking the
  work over into a combined PR (promised to inventor7777 on PR 13).
- Pre-releases for testing: Claude cloud sessions cannot create GitHub
  releases (the API returns 403) and must not work around that via workflows.
  The owner publishes pre-releases by hand in the GitHub UI with "Set as a
  pre-release". HACS/Marketplace cannot install branches, only releases.
  Before merging such a branch to `main`, set the manifest version to a plain
  version, otherwise the release workflow publishes the beta number.
- `requirements-test-ha.txt` pins the Bluetooth packages from Home
  Assistant's `package_constraints.txt`; update them together with the
  harness version.

## How releases work

Merging to `main` publishes a release only when the version in
`custom_components/reolink_talk/manifest.json` has no tag yet. Changing the
version is the owner's decision. Home Assistant re-reads a custom repository
only every 48 hours, so a new release may need "update information" there.
