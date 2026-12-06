# Kurze Töne zuverlässig abspielen
> Ursache finden, warum kurze Töne ausfallen, und eine Korrektur vorbereiten.

- [x] Recherche: wie senden andere Projekte kurze Töne an Reolink-Kameras  <!-- s1 -->
- [x] Ursache im eigenen Code herleiten  <!-- s2 -->
  - Decided: pad silence in the PCM before encoding (helper in talk.py, called from media_player) rather than inserting raw silent
  - Decided: lead-in and tail are set in seconds and turned into whole blocks from the camera's own sample rate and block size — the
  - Decided: the tail is real silence frames, not a sleep before the stop — this also covers cameras that wait for several queued
- [ ] PR 12 (kurze Töne) und PR 13 (Musik, Lautstärke) von inventor7777 prüfen  <!-- s5 -->
- [ ] Entscheiden: PR 12 übernehmen oder eigene Korrektur  <!-- s6 -->
- [ ] Ergebnis mit inventor7777 teilen  <!-- s4 -->
<!-- started: 1796591272821 -->
<!-- session: 5aded16b-c06f-54fc-bae0-30f69e66d057 -->
<!-- next: s7 l1 -->
