# Review: Rating-Coverage verbessern (Stand 2026-07-24)

> **Status:** Der Maßnahmenplan unten wurde adversarial gegengelesen —
> Befunde und Entscheidungen in
> [plan-review-2026-07-24-grill.md](plan-review-2026-07-24-grill.md).
> Maßnahme 2 (Format-Klassifikator) ist umgesetzt
> ([format-classifier-spec.md](format-classifier-spec.md)); die
> Matching-Maßnahmen 1 + 3 sind bis zu den dort genannten Vorarbeiten
> zurückgestellt. Die Analyse-Befunde bleiben gültig.

Analyse-Session zur Frage: „Nur ca. die Hälfte aller Comics bekommt Ratings —
wie verbessern wir das?" Alle Zahlen stammen aus Live-Abfragen gegen die
Komga-Instanz und einem Stichproben-Experiment gegen Goodreads `auto_complete`
(n=40 Nomatch-Serien).

## Ist-Zustand (2338 Serien)

| Status | Anzahl | Anteil |
|---|---|---|
| Sauber geratet | 1061 | 45,4 % |
| Geratet, aber `rating:check` | 785 | 33,6 % |
| `rating:nomatch` | 489 | 20,9 % |
| Ohne Tag | 3 | 0,1 % |

**79 % haben also bereits ein Rating** — die Wahrnehmung „nur die Hälfte"
entsteht, weil nur die 45 % ohne Check-Flag als vertrauenswürdig gelten.
Zwei Baustellen: zu viele False-Positive-Check-Flags, zu viele Nomatches.

## Befund 1: `rating:check` ist viel zu aggressiv (größter Hebel, null Risiko)

Von 785 Check-Serien sind **501 (64 %) nur geflaggt, weil sie 25–124 Votes
haben** — `is_thin_match()` flaggt alles unter `min_votes * 5 = 125` Votes
(Median der Check-Serien: 90 Votes). Nur 36 % der Flags haben einen echten
Grund (Autor-Mismatch oder `#N`-Einzelheft-Match).

**Maßnahme:** Vote-Kriterium in `is_thin_match` streichen oder auf ~50 senken;
check nur noch bei Autor-Mismatch oder Einzelheft-Match. Verschiebt ~500 Serien
von check → sauber (45 % → ~66 %), braucht nur einen `--refresh`-Lauf, keine
einzige Goodreads-Query.

## Befund 2: Fast die Hälfte der Nomatches scheitert nur an `min_votes=25`

Live-Experiment mit 40 zufälligen Nomatch-Serien:

| Ausgang | n | Interpretation |
|---|---|---|
| `below-min-votes` | 18 (45 %) | Goodreads findet das richtige Buch, es hat aber < 25 Votes (obskure One-Shots, exakte Titel-Treffer mit 5–20 Votes) |
| Query-Variante rettet | 13 (33 %) | Klammer-Jahr strippen (sehr sicher, z. B. „Before Watchmen: … (2012)") oder Untertitel strippen (**braucht Guard**, sonst Fehlmatches wie „Star Wars: The Jabba Tape" → „Shadows of the Empire") |
| Baseline matcht inzwischen | 2 (5 %) | transiente Fehler → Retry lohnt |
| Echt unmatchbar | 5 (12 %) | FCBD-Ausgaben, Previews, Crossover-Einzelhefte |

**Maßnahmen:**
1. Gestufte Vote-Schwelle: bei (nahezu) exaktem Titel-Match + Autor-Match auch
   < 25 Votes akzeptieren (z. B. ab 5), dann mit `rating:check` markieren.
   Rettet ~220 Serien.
2. Query-Leiter bei Nomatch: (a) Klammer-Zusätze/Jahr strippen, (b) Untertitel
   nach `:` strippen — (b) nur akzeptieren, wenn der Goodreads-Treffer noch
   genug Ähnlichkeit zum *Original*-Titel hat. Rettet ~100–120 Serien.
3. Nomatch-Retry: `rating:nomatch`-Serien werden aktuell für immer übersprungen
   (`already_rated()` matcht auf das `rating:`-Präfix). Beim Scheduled Run
   periodisch neu versuchen.

## Befund 3: Autor-Mismatch bei Lizenz-Serien

Die Check-Liste ist voller Star-Wars-/Aliens-/Blade-Runner-Titel. Bei
Adaptionen steht auf Goodreads oft der Romanautor, in Komga der Comic-Writer.
`extract_writer()` nimmt nur die `writer`-Rolle des ersten Buchs.
**Maßnahme:** gegen *alle* Autoren-Rollen des Komga-Buchs matchen.

## Befund 4: Willkürliche Volume-Wahl (Fall „28 Days Later")

Serie `0PMG4VW6Z5V8W` (Single Issues) wurde mit dem Rating von **Vol. 4**
getaggt (3.88, 348 Votes) statt Vol. 1 (4.01, 1460 Votes). Mechanismus:

- `auto_complete` liefert die 5 TPB-Volumes, **keinen Omnibus**.
- `_tokens()` wirft Tokens ≤ 2 Zeichen weg („28" verschwindet, „vol" bleibt).
- Jaccard-Similarity bestraft Kandidaten-Extra-Tokens → **das Volume mit dem
  kürzesten Untertitel gewinnt** („Vol. 4: Gangwar" = 0.5 vs. „Vol. 1: London
  Calling" = 0.4). Der Votes-Tie-Break greift nie.

Verbreitung (Scan der gespeicherten Goodreads-URLs aller 1846 gerateten
Serien): 11 % linken auf ein Vol. 2+ (teils korrekt, wenn die Komga-Serie
selbst der Arc ist), 13 % auf Einzelheft-Slugs. Geschätzt ~100–150 Serien mit
Willkür-Volume.

**Maßnahme (empfohlen):** Volume-Familien-Erkennung — Kandidaten mit gleichem
Basis-Titel + Autor-Match als Familie behandeln und den **votes-gewichteten
Durchschnitt** schreiben (28 Days Later: ⌀ 4.03 über 3448 Votes), Link auf
Vol. 1, Label z. B. `★ 4.03 · Goodreads (3.4k, 5 vols)`.
Fallback (minimal): Kandidatentitel vor Similarity normalisieren („Vol. N +
Untertitel" strippen) → alle Volumes sim=1.0 → existierender Votes-Tie-Break
wählt Vol. 1. Randbedingung: nur wenn die Komga-Serie die *Gesamtserie* ist;
trägt der Komga-Titel selbst einen Arc-Untertitel, ist Per-Volume-Matching
korrekt.

## Befund 5: Format-Verteilung + gemischte Serien

Format-Klassifikation rein aus Komga-Daten (Buchanzahl + Median-Seitenzahl +
Titel-Marker) funktioniert gut. Verteilung der 2338 Serien / 12 243 Bücher:

| Format (Heuristik) | Anteil |
|---|---|
| Single-Issue-Serien (Median ≤ 45 S.) | 34 % |
| Einzelne OGN/TPB-Bücher (1 Buch, 90–250 S.) | 25 % |
| One-Shots (1 Buch, < 90 S.) | 23 % |
| Prestige/dicke Hefte (45–90 S.) | 6 % |
| TPB-Volume-Serien | 5 % |
| Omnibus-artige (dick oder Titel-Marker) | ~8 % |

**Gemischte Serien:** 83 von 1094 Multi-Book-Serien (~8 %) mischen Hefte
(< 50 S.) mit Trades (≥ 110 S.):

- **Kategorie A (53): Vol-1-TPB als „#001" im Heft-Ordner** — z. B.
  `Sex Criminals #001` mit 140 S. neben 30 echten Heften. Betrifft u. a.
  The Wicked + The Divine, Southern Bastards, Fatale, Shutter, The Fuse.
  Pikant: `first_book_author()` liest genau dieses Buch.
- **Kategorie B (27): mehrere Trades zwischen Heften** — erkennbar an Namen wie
  `vol6-loser__East of West #006` (148 S.). Betroffen: Saga, Invincible,
  The Walking Dead, East of West, Deadly Class, Manhattan Projects u. a.
- **Kategorie C (3): Einzelfälle.**

Anniversary-Doppelhefte (Fables #50, FF #600) sind bewusst *nicht* gezählt.
Nebenbefund: Duplikat-Dateien existieren (`w0rldtr33 #002` doppelt, Suffixe
`_1`/`(2)`, Präfixe `fromImageComics__`) — sauberer Duplikat-Pass steht aus.
Cleanup-Liste als CSV wurde in der Session generiert (83 Zeilen, Kategorien +
betroffene Dateien).

Da der Klassifikator den **Median** nimmt, ist er gegen die gemischten 8 %
weitgehend robust — Cleanup ist Library-Hygiene, kein harter Blocker.

## Architektur-Entscheidung: Format-Klassifikator gehört in dieses Repo

Tool-Landschaft: `comic-tagger` (schreibt ComicInfo.xml in CBZ-Dateien,
ComicVine, Datei-Ebene), `manage-komga` (dünner curl/OpenAPI-Skill, ad-hoc),
**dieses Repo (einziger Schreibpfad in die Komga-DB)**, `comics-komga-frontend`
(liest die Tag-Konvention).

Begründung:
1. Die Klassifikation braucht **Serien-Aggregate aus der Komga-API** (Buchzahl,
   Median-Seiten) — genau die Daten, die dieses Tool schon liest. Der
   comic-tagger sieht nur einzelne Dateien.
2. **ComicInfo.xml wäre die falsche Senke:** Komga importiert das `Format`-Feld
   nicht → käme weder bei der Rating-Pipeline noch beim Frontend an. Außerdem
   12 243 Dateien vs. 2338 API-Calls.
3. Es gibt hier die bewährte Konvention: `format:singles` / `format:tpb` /
   `format:omnibus` / `format:oneshot` / `format:ogn` / `format:mixed` als
   Tags, analog `rating:<bucket>` — gleiche Schreibmechanik
   (`merge_metadata`, Locks), Frontend bekommt gratis einen Format-Filter,
   und `format:mixed` macht die Cleanup-Liste dauerhaft als Komga-Filter
   abrufbar.

Abgrenzungen: Das Datei-Cleanup der 83 gemischten Serien ist **nicht** Job
dieses Repos (Datei-Arbeit → comic-tagger/manage-komga-Workflow). Scope-Shift
beachten: Repo wird vom Ratings-Backfiller zum „Komga-Metadaten-Enricher" mit
zwei Konventionen (`rating:*`, `format:*`) → README + design-spec nachziehen.

## Maßnahmenplan (priorisiert)

1. **Check-Flag rekalibrieren** (Befund 1) — eine Heuristik-Zeile +
   `--refresh`-Lauf. 45 % → ~66 % saubere Ratings.
2. **Format-Klassifikator** als pure Logik + `format:*`-Tags (Befund 5,
   Architektur-Entscheidung).
3. **Formatspezifisches Matching** (Befunde 2 + 4): Volume-Familien-Aggregation
   für Singles-Serien, Vol-1-Präferenz als Fallback, Query-Leiter mit Guard,
   gestufte Vote-Schwelle, Autor-Match über alle Rollen, Nomatch-Retry.
4. **Doku/Konvention** nachziehen (README, design-spec, Frontend-Kontrakt).
5. Parallel (außerhalb dieses Repos): Datei-Cleanup der 83 gemischten Serien
   (Kategorie A: je eine Datei pro Serie; Kategorie B: Handarbeit),
   Duplikat-Pass.

**Erwartung nach 1–3:** saubere Ratings 45 % → ~66 %+, Gesamt-Coverage
79 % → ~90 %+, Nomatch 21 % → < 10 %, keine Willkür-Volumes mehr.

> **Einschränkung (nachgetragen, Stand Grill-Review).** Diese Prognose ist
> **nicht belegt** und darf nicht als Zielwert zitiert werden:
> - **M8:** Sie beruht auf n=40 ohne Konfidenzintervalle und setzt „Goodreads
>   liefert ein Buch" mit „richtiges Buch" gleich.
> - **M2:** „45 % → 66 %" ist eine definitorische Tag-Verschiebung — die 501
>   angeblichen False-Positive-Check-Flags wurden nie auf Korrektheit gesampelt.
> - **M6:** „keine Willkür-Volumes mehr" ist so nicht erreichbar. „Gesamtserie
>   vs. Arc" bleibt **auch mit dem Format-Klassifikator unentscheidbar**, von der
>   Volume-Familien-Aggregation wird abgeraten (versteckt Qualitätsdivergenz),
>   und die Vol-1-Präferenz gilt nur bei positivem Gesamtserien-Signal, sonst
>   `rating:check`.
>
> Nur **Maßnahme 2 ist umgesetzt** (auf Filtern/Cleanup verengt, siehe
> [format-classifier-spec.md](format-classifier-spec.md)); 1 + 3 sind
> zurückgestellt. Belastbare Zahlen erst nach der Ground-Truth-Stichprobe (M2).
>
> *Folgerung (nicht aus M6, sondern aus M6 + der Zurückstellung von Maßnahme 3):*
> Maßnahme 2 liefert den Rating-Gewinn, für den sie gedacht war, nicht von sich
> aus — der Format-Tag ist bestenfalls notwendiger Input.

## Methodik / Repro

Ad-hoc-Skripte der Session (Komga-Tag-Sweep, Goodreads-Experiment,
URL-Slug-Scan, Format-/Mixed-Scan) liefen gegen die Live-Instanz mit den
Credentials aus `.env`; Goodreads-Calls gedrosselt (1 s). Die Skripte waren
Wegwerf-Analysen im Job-Tmp — die Kernideen (Tag-Verteilung zählen,
Nomatch-Stichprobe mit Query-Varianten erneut anfragen, `vol-N`-Slugs in
gespeicherten Links zählen, Seitenzahl-Buckets pro Serie) sind oben so
beschrieben, dass sie sich in < 1 h nachbauen lassen.
