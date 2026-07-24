# Adversarial Plan Review („Grill-Session") — 2026-07-24

Drei unabhängige adversariale Reviews des Maßnahmenplans aus
[review-2026-07-24-rating-coverage.md](review-2026-07-24-rating-coverage.md)
(Lenses: Format-Heuristik, Goodreads-Matching, Architektur/Betrieb).
Extern via `codex`/`opencode` war auf dieser Maschine nicht verfügbar;
stattdessen drei isolierte Claude-Subagents mit Widerlegungs-Auftrag.

Dieses Dokument hält die konsolidierten Befunde und die daraus getroffenen
Entscheidungen fest. Kurzform; die Belege (Code-Zeilen, Traces) stecken in den
Einzel-Reviews der Session.

## Konsolidierte Kernbefunde

### Format-Klassifikator (Maßnahme 2) — umgesetzt, mit Korrekturen

| # | Befund | Konsequenz |
|---|---|---|
| F1 | Naive Wiederverwendung von `merge_metadata` für Format-Writes **löscht alle `rating:*`-Tags und den Goodreads-Link** (strippt `rating:*`, `new_link=None` droppt den Link). | Eigener prefix-gescopter Merge `merge_format_tags()`; Format-PATCH ohne `links`-Feld; Cross-Preservation-Tests in beide Richtungen. |
| F2 | `already_rated()`-Gate überspringt ~79 % der Serien — in der Rating-Pipeline erreicht ein Format-Tag fast nie eine Serie. | Eigenes Skript `classify_formats.py` mit eigenem Gate (`format:*` vorhanden → skip, außer `--refresh`). |
| F3 | „2338 API-Calls" ignoriert den Books-Endpoint: Seitenzahlen liegen **pro Buch** (`media.pagesCount`), nicht am Series-DTO. | Kosten korrekt beziffert (~2 400 lokale Calls, paginiert); unkritisch, da kein externes API. |
| F4 | `format:mixed` ist per **Median nicht produzierbar** (Kategorie A: Median bleibt Floppy-Niveau) und ist ein Data-Quality-Flag, kein Format. | `mixed` = Spread-basiertes Zusatz-Flag (Buch < 50 S. UND Buch ≥ 110 S.), nie primäres Format. |
| F5 | Drei widersprüchliche Threshold-Sets im Plan (≤45 / <50 / 90–250), Überlappung Oneshot/Prestige, `prestige` ohne Tag, `ogn`/`tpb` bei Einzelbüchern unentscheidbar. | Eine kanonische Tabelle (90/400-Grenzen, halboffen); prestige → `singles`; `ogn` vs `tpb` per Volume-Titel-Marker. |
| F6 | `pagesCount` 0/fehlend (Cover-Stubs, unanalysiert) würde Serien fälschlich in `singles`/`oneshot` drücken. | Guard: Seiten < 4 verworfen; < 50 % nutzbare Seiten → gar kein Tag (`skipped:no-data`). |
| F7 | Tag-Churn bei laufenden Serien (Median wandert über Grenzen). | Inkrementelles Gate begrenzt Churn auf explizite `--refresh`-Läufe; Audit-CSV protokolliert. |
| F8 | „Frontend bekommt gratis einen Format-Filter" ist **widerlegt** — `comics-komga-frontend` parst hart nur `rating:` (`mapping.ts`, `filters.ts`). | Als Follow-up im Frontend-Repo vermerkt; native Komga-Tag-Filter funktionieren sofort. |

### Rating-Matching (Maßnahmen 1 + 3) — **zurückgestellt**

Die drei Matching-Lockerungen schwächen jeweils ein Sicherheitsnetz und
**kumulieren**: Vote-Floor streichen (Befund 1) + Alle-Rollen-Autor-Match
(Befund 3) + gestufte Vote-Schwelle (Befund 2) lassen einem falschen
High-Confidence-Match keinen Backstop mehr.

| # | Befund | Erforderliche Vorarbeit |
|---|---|---|
| M1 | „Keine einzige Goodreads-Query" für die Check-Rekalibrierung ist **unerreichbar**: exakte Votes/`gr_title` sind nirgends persistiert (Link-Label lossy, Audit-CSV wird überschrieben). Realer Preis: voller `--refresh` (~1846 Queries, ~31 min, Cloudflare-Risiko). | Maßnahme neu bepreisen; ggf. exakte Votes künftig persistieren (Sidecar/Audit-Archiv). |
| M2 | Die 501 „False-Positive"-Check-Flags wurden **nie auf Korrektheit gesampelt** (anders als die Nomatches, n=40). „45 % → 66 %" ist eine definitorische Tag-Verschiebung, kein belegter Korrektheitsgewinn. | Ground-Truth-Stichprobe (~40 der 501) VOR jeder Lockerung; eher Floor senken (~50) als streichen. |
| M3 | Query-Leiter-Guard versagt an den planeigenen Beispielen: Franchise-Präfixe („Star Wars: …") und Reboot-Jahre („Teen Titans (2016)") teilen genau die Tokens, die eine Jaccard-Guard passieren lässt → populärstes falsches Buch gewinnt. | Guard über die *unterscheidenden* Tokens definieren; Jahr nie strippen, wenn es der einzige Diskriminator ist. |
| M4 | Befund 1 und 2 sind über `is_thin_match` gekoppelt: „streichen" entzieht der gestuften Vote-Schwelle ihr versprochenes `rating:check`-Netz. | Gemeinsam entscheiden; ggf. dediziertes `rating:lowvotes`-Flag. |
| M5 | Alle-Rollen-Autor-Match multipliziert den Token-Pool ×5–6 bei Ein-Token-Overlap (`author_matches` matcht „grant", „chris" …) → spurious high confidence. | Erst `author_matches` härten (Nachname/Zwei-Token), dann Rollen erweitern. |
| M6 | Volume-Familien-Aggregation: Familiengrenze aus ~5 `auto_complete`-Treffern unzuverlässig; „Gesamtserie vs. Arc" auch mit Klassifikator unentscheidbar; gewichteter Schnitt versteckt Qualitätsdivergenz. | Nicht aggregieren; Vol-1-Präferenz nur bei positivem Gesamtserien-Signal, sonst `rating:check`. |
| M7 | Nomatch-Retry ohne Backoff: 489 Serien × Query-Leiter ≈ 24+ min nächtliches Hämmern auf ~88 % bekannte Re-Fails → Cloudflare-Block-Risiko für die ganze Pipeline. | Last-Attempt-Persistenz + Backoff (retry-after-N-days), Ladder-Cap. |
| M8 | Prognosen („→ 66 %", „→ 90 %+") beruhen auf n=40 ohne Konfidenzintervalle und setzen „Goodreads liefert ein Buch" mit „richtiges Buch" gleich. | CIs angeben; Rescue-Sample auf Korrektheit validieren, bevor Zahlen versprochen werden. |

## Entscheidungen

1. **Umgesetzt:** Format-Klassifikator als eigener Pass
   (`komga_formats.py` + `classify_formats.py`), Spec in
   [format-classifier-spec.md](format-classifier-spec.md).
2. **Zurückgestellt:** alle Matching-Änderungen (Maßnahmen 1 + 3), bis die
   Vorarbeiten oben erledigt sind — insbesondere die Ground-Truth-Stichprobe
   der Check-Flags. Die Analyse-Befunde 1–4 des Review-Dokuments bleiben
   gültig und wertvoll; nur ihre Maßnahmen waren unterspezifiziert.
3. **Follow-up extern:** `format:*`-Support im Frontend; Datei-Cleanup der 83
   gemischten Serien (jetzt via `format:mixed` dauerhaft filterbar).
