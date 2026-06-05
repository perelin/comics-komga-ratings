# Design — Automated, scheduled ratings backfill on CT 101

**Date:** 2026-06-05
**Repo:** `comics-komga-ratings` (tool + deploy). Consumer `comics-komga-frontend`
is unaffected except for one optional cosmetic note (§7).
**Status:** approved in brainstorming, pending spec review → implementation plan.

## 1. Goal & scope

Run the existing Goodreads backfill (`rate_comics.py`) as a scheduled service on
**CT 101 (`pve-htz-docker`)** so newly imported Komga series get rated without
manual intervention:

- **Hourly** incremental run — rate only not-yet-rated series.
- **Monthly** full `--refresh` — re-rate everything to catch rating drift and
  retry previous no-matches (Goodreads data improves over time).
- **ntfy** alerts only on real change or error.

This is **not** a rating-algorithm change. The matching logic stays as-is. The
work is: a small marker tag, an opt-in notification, and packaging/scheduling.

### Why CT 101
It runs 24/7, already holds `KOMGA_API_KEY` (frontend deploy uses
`/opt/apps/comics/.env`), and reaches `komga.p2lab.com` directly — no new secret
path, survives reboots.

### Why "hourly incremental" needs a marker (the core problem)
`rate_comics.py` without `--refresh` processes every series lacking a `rating:*`
tag. Today the ~375 series that never matched (`skipped:no-match`) carry **no
tag**, so an incremental run re-queries all ~375 against Goodreads **every run**.
At hourly cadence that is ~375 × 1 s ≈ 6 min of Goodreads traffic, 24×/day — and
Goodreads' only working endpoint (`auto_complete`) sits behind Cloudflare, so
that sustained load risks the documented HTTP-202 block. A `rating:nomatch`
marker makes no-matches "already attempted", so hourly runs only hit Goodreads
for genuinely new series.

## 2. Tool change (`comics-komga-ratings`)

### 2a. `rating:nomatch` marker
- Add `NOMATCH_TAG = "rating:nomatch"` in `komga_ratings.py`.
- In `process_series`, the `best is None` branch currently returns before any
  write (`rate_comics.py:134-136`). Change: when **not** `--dry-run`, build
  `tags, links = merge_metadata(md.get("tags", []), md.get("links", []),
  [NOMATCH_TAG], None)` and `patch_metadata(...)` (writes `tagsLock=true`).
  - Audit `action`: **`marked:nomatch`** on a real write; stays
    `skipped:no-match` under `--dry-run` (no write happened).

**Why this is nearly free:**
- `already_rated()` (`rate_comics.py:112-114`) tests `t.startswith("rating:")`,
  not a digit — so a `rating:nomatch` tag already makes the series skip in the
  incremental run, with **no change to `already_rated`**.
- `merge_metadata` strips every `rating:*` tag (incl. `nomatch`) before
  re-adding, so `--refresh` re-queries nomatch series and either upgrades them to
  a real rating or rewrites `rating:nomatch`. Idempotent; no duplicate tags.

### 2b. ntfy notification
- Pure helper `should_notify(counts) -> bool` in `komga_ratings.py`:
  `counts.get("written", 0) > 0 or counts.get("error", 0) > 0`. Unit-testable.
  `marked:nomatch` deliberately does **not** trigger an alert.
- I/O helper `notify_ntfy(url, title, body)` in `rate_comics.py` (uses the
  already-present `httpx`; POST `text/plain` body, `Title:`/`Tags:`/`Priority:`
  headers — matching the house ntfy pattern).
- New optional `--ntfy URL`; if omitted, fall back to `NTFY_URL` from the
  environment (`.env` via the existing `load_env`).
- At end of `main()`: if a URL is set **and** `should_notify(counts)`, POST a
  one-line summary (written / marked:nomatch / error counts + run kind).

### 2c. Tests
- New unit tests: `should_notify` truth table; nomatch-marker merge produces
  exactly `[...existing..., "rating:nomatch"]` and is idempotent on re-run.
- Existing 21 tests stay green.

## 3. Deployment on CT 101

- Ship repo to `/opt/apps/comics-ratings` via `scp` (CT 101 has no rsync — same
  constraint as the frontend deploy).
- Install `uv` once: `curl -LsSf https://astral.sh/uv/install.sh | sh`.
- `.env` (mode 600), written from `pass`:
  - `KOMGA_BASE_URL=https://komga.p2lab.com`
  - `KOMGA_API_KEY=$(pass show services/komga/api-key)`
  - `NTFY_URL=https://ntfy.sh/$(pass show services/monitoring/ntfy-topic)`
- Audit CSV → `/opt/apps/comics-ratings/logs/<kind>-audit.csv`, **overwritten per
  run** (no history retained — confirmed in brainstorming). journald is the run
  history.

## 4. Scheduling (systemd)

Two oneshot services + timers, both `EnvironmentFile=/opt/apps/comics-ratings/.env`:

| Unit | ExecStart | Timer | Notes |
|---|---|---|---|
| `comics-ratings-incremental.service` | `uv run rate_comics.py --audit logs/incremental-audit.csv` | hourly, `Persistent=true` | catches up a missed tick after reboot |
| `comics-ratings-refresh.service` | `uv run rate_comics.py --refresh --audit logs/refresh-audit.csv` | monthly, `Persistent=true` | ~30-40 min |

- **Serialization:** both wrap the run in a shared `flock` (or `Conflicts=`) so an
  hourly tick never runs Goodreads queries concurrently with the monthly refresh
  (doubled Cloudflare-block risk). The incremental run yields if refresh holds the
  lock.
- **Crash alert:** `OnFailure=comics-ratings-notify-failure@%n.service` on both —
  a oneshot that `curl`s an ntfy alert when the script crashes *before* it can
  notify itself (covers the case the in-tool notify can't).

## 5. Observability

- **ntfy** (`p2lab-alerts-…`): silent on "0 new series"; alert when `written>0` or
  `error>0` (from the tool), or on hard crash (from `OnFailure`). `marked:nomatch`
  alone is silent.
- **journald:** `journalctl -u comics-ratings-incremental` for run history.
- **Audit CSV:** per-run detail, overwritten.

## 6. Bootstrap

After deploy, one manual `uv run rate_comics.py` seeds `rating:nomatch` on the
~375 existing no-matches (one-time ~6 min Goodreads cost). From then on hourly
runs only touch genuinely new series.

## 7. Known limitations (out of scope)

- A Cloudflare block on `auto_complete` can surface as mass *no-match* rather than
  `error` (an empty candidate list, not an HTTP error). It is therefore nearly
  invisible in the cheap hourly run and shows mainly as mass no-match on the
  monthly refresh. A "refresh produced > X% no-match" threshold alert would be the
  later hardening — not built now.
- `--unrate` cleanup: still not built.
- Frontend: `rating:nomatch` (like `rating:check`) renders no star (`RATING_RE`
  requires digits) so nothing breaks, but it will appear in tag facets. Optionally
  suppress `rating:nomatch`/`rating:check` from user-facing tag lists — separate,
  not part of this work.

## 8. Verification

1. `uv run --with pytest pytest test_komga_ratings.py -v` — new + existing tests green.
2. `uv run rate_comics.py --dry-run --limit 5` — read-only sanity, no writes.
3. After deploy: `systemctl list-timers 'comics-ratings-*'` shows both scheduled.
4. `systemctl start comics-ratings-incremental.service` once and watch
   `journalctl -fu comics-ratings-incremental` + confirm an ntfy alert iff
   something was written.
