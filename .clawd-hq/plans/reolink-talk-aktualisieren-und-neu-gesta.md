# reolink_talk aktualisieren und neu gestalten
> Projekt auf aktuellen Stand bringen und das Design von ha-openwrt-router übernehmen.

- [x] Design aus ha-openwrt-router übernehmen: README, info.md, Banner, Icon, Logo  <!-- s1 -->
  - Decided: The SVGs are the sources and the PNGs are the shipped files, rendered by brand/render.js with Playwright using the
  - Decided: The product icon is a camera with voice waves in IoT OWL line style, with no owl mark — the reference has no owl mark
  - Decided: The banner uses the reference format (1200×340, shipped at 2x as 2400×680) — so both projects' banners match.
  - Decided: Icons and logos live in both custom_components/reolink_talk/brand/ and the component root — this mirrors the reference
- [x] Technik aktualisieren: HA- und reolink-aio-Stand, Tests, Workflows, Changelog  <!-- s2 -->
  - Decided: Two test tracks, the lightweight job on the newest reolink-aio (0.23.2) and the Home Assistant job on what the newest
  - Decided: ruff pinned exactly (0.17.6) — a new ruff release can no longer break lint in CI unannounced
  - Decided: English text and `actions/github-script` v9 in the new workflows — the repo's existing CI is English, and v9 is the
- [x] Offene PRs 8 und 9 prüfen und Empfehlung geben  <!-- s3 -->
  - Decided: reviewed against origin/main v0.3.3 (b516088), not against the local working copy — two other specialists are editing
  - Decided: gave the verdict "merge after fixes" on #8 for its undocumented breaking change and session handling, not "do not
- [ ] Ergebnis gegenprüfen, hochladen und Entwurfs-PR öffnen  <!-- s4 -->
<!-- started: 1796537936990 -->
<!-- session: 5aded16b-c06f-54fc-bae0-30f69e66d057 -->
<!-- next: s5 l1 -->
