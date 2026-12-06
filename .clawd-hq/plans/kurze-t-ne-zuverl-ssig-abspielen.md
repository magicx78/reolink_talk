# Kurze Töne zuverlässig abspielen
> Ursache finden, warum kurze Töne ausfallen, und eine Korrektur vorbereiten.

- [x] Recherche: wie senden andere Projekte kurze Töne an Reolink-Kameras  <!-- s1 -->
- [x] Ursache im eigenen Code herleiten  <!-- s2 -->
  - Decided: pad silence in the PCM before encoding (helper in talk.py, called from media_player) rather than inserting raw silent
  - Decided: lead-in and tail are set in seconds and turned into whole blocks from the camera's own sample rate and block size — the
  - Decided: the tail is real silence frames, not a sleep before the stop — this also covers cameras that wait for several queued
- [x] PR 12 (kurze Töne) und PR 13 (Musik, Lautstärke) von inventor7777 prüfen  <!-- s5 -->
  - Decided: Conflict resolution for #12+#13: one 0.8 s tail for both clips and music, #12's lead-in stays in media_player for
  - Decided: Recommended merge order is #12 then #13 rebased — #12 is small and independently correct; #13 needs fixes and owner
- [ ] PR 12 mergen und Version 0.4.1 veröffentlichen  <!-- s7 -->
- [x] PR 13 mit Korrekturen übernehmen: Lautstärke wählbar, Absicherung, Konflikt mit PR 12  <!-- s8 -->
- [x] PR-13-Übernahme unabhängig prüfen und als Entwurf hochladen  <!-- s9 -->
  - Decided: Rated the socket leak (finding 1) important rather than pre-existing — commit 96df3e1 adds new ways to hit it and the
- [ ] Ergebnis mit inventor7777 teilen  <!-- s4 -->
<!-- started: 1796591272821 -->
<!-- session: 5aded16b-c06f-54fc-bae0-30f69e66d057 -->
<!-- next: s10 l1 -->
