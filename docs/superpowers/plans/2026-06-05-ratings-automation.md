# Scheduled Ratings Automation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the Goodreads backfill on CT 101 as systemd timers — hourly incremental, monthly `--refresh` — with a `rating:nomatch` marker so hourly stays cheap and ntfy alerts only on change/error.

**Architecture:** Two pure-logic additions in `komga_ratings.py` (`should_notify`, `build_nomatch_tags`), wired into `rate_comics.py`'s no-match branch and `main()`. Deploy artifacts (wrapper + 5 systemd units) live in `deploy/` and ship to `/opt/apps/comics-ratings` on CT 101 via scp. A shared `flock` serializes the two timers so they never hit Goodreads concurrently.

**Tech Stack:** Python 3.11+ (PEP 723 single-file uv script), `httpx`, pytest, systemd timers, ntfy.

Work happens in repo `comics-komga-ratings` on branch `ratings-automation` (already created; spec committed there).

**Test runner (this repo):** `uv run --with pytest pytest test_komga_ratings.py -q`

---

## File structure

- Modify: `komga_ratings.py` — add `NOMATCH_TAG`, `build_nomatch_tags()`, `should_notify()` (pure, stdlib only).
- Modify: `rate_comics.py` — write the nomatch marker in the no-match branch; add `--ntfy`/`NTFY_URL` + `notify_ntfy()` + end-of-run alert.
- Modify: `test_komga_ratings.py` — unit tests for the two new pure functions.
- Create: `deploy/run.sh` — flock wrapper invoking uv.
- Create: `deploy/comics-ratings-incremental.service`, `deploy/comics-ratings-incremental.timer`
- Create: `deploy/comics-ratings-refresh.service`, `deploy/comics-ratings-refresh.timer`
- Create: `deploy/comics-ratings-notify-failure@.service`
- Create: `deploy/DEPLOY.md` — ship + install + bootstrap runbook.
- Modify: `HANDOVER.md` — note the automation + remove "periodic refresh not scheduled" from backlog.

---

## Task 1: `should_notify()` pure helper

**Files:**
- Modify: `komga_ratings.py`
- Test: `test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Append to `test_komga_ratings.py`:

```python
from komga_ratings import should_notify


def test_should_notify_on_written():
    assert should_notify({"written": 3, "marked:nomatch": 10}) is True


def test_should_notify_on_error():
    assert should_notify({"written": 0, "error": 1}) is True


def test_should_notify_silent_when_only_nomatch_or_skips():
    assert should_notify({"marked:nomatch": 12, "skipped:already-rated": 1900}) is False


def test_should_notify_empty():
    assert should_notify({}) is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --with pytest pytest test_komga_ratings.py -q -k should_notify`
Expected: FAIL — `ImportError: cannot import name 'should_notify'`.

- [ ] **Step 3: Implement `should_notify`**

Add to `komga_ratings.py` (after `build_goodreads_link`):

```python
def should_notify(counts: dict) -> bool:
    """True when a run did something worth an alert: it wrote a rating or errored.
    A run that only marked no-matches or skipped already-rated series is silent."""
    return counts.get("written", 0) > 0 or counts.get("error", 0) > 0
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --with pytest pytest test_komga_ratings.py -q -k should_notify`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add komga_ratings.py test_komga_ratings.py
git commit -m "feat(ratings): should_notify — alert only on written/error"
```

---

## Task 2: `NOMATCH_TAG` + `build_nomatch_tags()` pure helper

**Files:**
- Modify: `komga_ratings.py`
- Test: `test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Append to `test_komga_ratings.py`:

```python
from komga_ratings import NOMATCH_TAG, build_nomatch_tags


def test_nomatch_tag_value():
    assert NOMATCH_TAG == "rating:nomatch"


def test_build_nomatch_adds_marker_preserving_others():
    assert build_nomatch_tags(["genre:horror"]) == ["genre:horror", "rating:nomatch"]


def test_build_nomatch_is_idempotent():
    assert build_nomatch_tags(["rating:nomatch"]) == ["rating:nomatch"]


def test_build_nomatch_strips_stale_rating_tag():
    # a series that lost its Goodreads match on a refresh: old rating:* is replaced
    assert build_nomatch_tags(["genre:horror", "rating:4.15"]) == ["genre:horror", "rating:nomatch"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --with pytest pytest test_komga_ratings.py -q -k nomatch`
Expected: FAIL — `ImportError: cannot import name 'NOMATCH_TAG'`.

- [ ] **Step 3: Implement the marker + helper**

In `komga_ratings.py`, add the constant next to `CHECK_TAG` (line 6):

```python
NOMATCH_TAG = "rating:nomatch"
```

Add the helper (after `merge_metadata`):

```python
def build_nomatch_tags(existing_tags) -> list[str]:
    """Tags for a series Goodreads could not match: existing tags + rating:nomatch,
    with any prior rating:* stripped (idempotent). Reuses merge_metadata so the
    rating:* replacement rule stays in one place."""
    tags, _ = merge_metadata(existing_tags, [], [NOMATCH_TAG], None)
    return tags
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --with pytest pytest test_komga_ratings.py -q -k nomatch`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add komga_ratings.py test_komga_ratings.py
git commit -m "feat(ratings): rating:nomatch marker + build_nomatch_tags helper"
```

---

## Task 3: Wire the nomatch marker into `process_series`

**Files:**
- Modify: `rate_comics.py:31-39` (imports), `rate_comics.py:134-136` (no-match branch)

This is I/O wiring; the decision is unit-tested in Task 2. Verify by dry-run (no write) and a live `--limit` run (writes the marker).

- [ ] **Step 1: Import the new symbols**

In `rate_comics.py`, extend the `from komga_ratings import (...)` block to include `NOMATCH_TAG` and `build_nomatch_tags`:

```python
from komga_ratings import (
    NOMATCH_TAG,
    RATING_TAG_PREFIX,
    build_goodreads_link,
    build_nomatch_tags,
    build_rating_tags,
    extract_writer,
    is_thin_match,
    merge_metadata,
    pick_best,
)
```

- [ ] **Step 2: Write the marker in the no-match branch**

Replace the no-match branch (currently `rate_comics.py:134-136`):

```python
    if best is None:
        row["action"] = "skipped:no-match"
        return row
```

with:

```python
    if best is None:
        if dry_run:
            row["action"] = "skipped:no-match"
        else:
            tags, links = merge_metadata(md.get("tags", []), md.get("links", []),
                                         [NOMATCH_TAG], None)
            patch_metadata(client, base, key, sid, tags, links)
            row["bucket_tags"] = NOMATCH_TAG
            row["action"] = "marked:nomatch"
        return row
```

> Note: `build_nomatch_tags` is the unit-tested seam for "which tags"; here we
> inline the same `merge_metadata` call because we also need the merged `links`
> array for the PATCH (PATCH replaces fields). The two stay equivalent — if you
> change one, change the other.

- [ ] **Step 3: Dry-run sanity — no marker is written**

Run: `cd /Users/perelin/code/comics-komga-ratings && uv run rate_comics.py --dry-run --limit 5`
Expected: runs clean; any unmatched series shows `-> skipped:no-match` (NOT `marked:nomatch`); summary prints; no PATCH issued.

- [ ] **Step 4: Live sanity on a tiny slice — marker is written + skipped next time**

```bash
cd /Users/perelin/code/comics-komga-ratings
uv run rate_comics.py --limit 5          # may write rating:* and/or marked:nomatch
uv run rate_comics.py --limit 5          # second run: those 5 now skipped:already-rated
```
Expected: in the second run the same 5 series report `skipped:already-rated` (the `rating:nomatch` tag makes `already_rated()` true). Confirms the hourly run will not re-query no-matches.

- [ ] **Step 5: Run the full test suite**

Run: `uv run --with pytest pytest test_komga_ratings.py -q`
Expected: all tests pass (21 original + 8 new = 29).

- [ ] **Step 6: Commit**

```bash
git add rate_comics.py
git commit -m "feat(ratings): mark no-match series rating:nomatch on write runs"
```

---

## Task 4: ntfy notification in `main()`

**Files:**
- Modify: `rate_comics.py` — add `notify_ntfy()`, `--ntfy` arg + `NTFY_URL` fallback, end-of-run alert.

- [ ] **Step 1: Add the `notify_ntfy` I/O helper**

In `rate_comics.py`, add after `patch_metadata` (around line 110):

```python
def notify_ntfy(url: str, title: str, body: str) -> None:
    """POST a one-line alert to an ntfy topic. Best-effort: never raises."""
    try:
        httpx.post(url, content=body.encode("utf-8"),
                   headers={"Title": title, "Tags": "books", "Priority": "default"},
                   timeout=15.0)
    except httpx.HTTPError as exc:
        print(f"    ! ntfy notify failed: {exc!r}")
```

- [ ] **Step 2: Add the `--ntfy` argument**

In `main()`'s argparse block (after the `--audit` arg, ~line 178):

```python
    ap.add_argument("--ntfy", default=os.environ.get("NTFY_URL"),
                    help="ntfy topic URL; alert posted only when something was written or errored "
                         "(default: NTFY_URL env / .env)")
```

> `load_env()` runs before argparse reads defaults? No — argparse defaults are
> evaluated at `add_argument` call time, which is before `load_env()`. So move
> the `--ntfy` default to read the env *after* load_env. Implement as below in
> Step 3 instead of relying on the default= above.

Replace the arg with a plain optional (no env default):

```python
    ap.add_argument("--ntfy", default=None,
                    help="ntfy topic URL; alert posted only when something was written or errored "
                         "(default: NTFY_URL from .env)")
```

- [ ] **Step 3: Resolve the URL after env load and alert at end of run**

`load_env()` is called at `rate_comics.py:181` (`base, key = load_env()`), which
populates `os.environ` from `.env`. Right after it, resolve the ntfy URL:

```python
    base, key = load_env()
    ntfy_url = args.ntfy or os.environ.get("NTFY_URL")
```

Then import `should_notify` at the top with the others:

```python
from komga_ratings import (
    NOMATCH_TAG,
    RATING_TAG_PREFIX,
    build_goodreads_link,
    build_nomatch_tags,
    build_rating_tags,
    extract_writer,
    is_thin_match,
    merge_metadata,
    pick_best,
    should_notify,
)
```

Finally, after the summary print loop (end of `main()`, after `rate_comics.py:214`):

```python
    if ntfy_url and should_notify(counts):
        kind = "refresh" if args.refresh else "incremental"
        summary = ", ".join(f"{k}={v}" for k, v in counts.items() if v)
        notify_ntfy(ntfy_url,
                    f"comics-ratings {kind}: {counts.get('written', 0)} rated"
                    + (f", {counts['error']} errors" if counts.get("error") else ""),
                    summary)
```

- [ ] **Step 4: Verify the silent path (no env, nothing written)**

Run: `cd /Users/perelin/code/comics-komga-ratings && uv run rate_comics.py --dry-run --limit 3`
Expected: no ntfy attempt (dry-run writes nothing → `written=0` → `should_notify` false), no crash.

- [ ] **Step 5: Verify an alert fires when forced**

Use a throwaway ntfy topic to confirm the POST path end-to-end:

```bash
cd /Users/perelin/code/comics-komga-ratings
NTFY_URL="https://ntfy.sh/p2lab-ratings-smoketest-$(whoami)" uv run rate_comics.py --limit 5
```
Expected: if any of the 5 were `written`, a notification appears on that topic (subscribe in the ntfy app/web first); if all 5 were `marked:nomatch`/`already-rated`, no alert (correct — silent). Note in output whether `should_notify` fired.

- [ ] **Step 6: Run the full test suite**

Run: `uv run --with pytest pytest test_komga_ratings.py -q`
Expected: 29 passed.

- [ ] **Step 7: Commit**

```bash
git add rate_comics.py
git commit -m "feat(ratings): opt-in ntfy alert on written/error runs"
```

---

## Task 5: Deploy artifacts (wrapper + systemd units)

**Files (all created under `deploy/`):**

- [ ] **Step 1: Create the flock wrapper**

Create `deploy/run.sh`:

```bash
#!/usr/bin/env bash
# Serialize all ratings runs on one lock so the hourly incremental never queries
# Goodreads concurrently with the monthly refresh (doubled Cloudflare-block risk).
# -n: don't block; -E 0: if the lock is held, exit 0 (this tick is skipped, not failed,
# so OnFailure/ntfy does NOT fire). uv path is the official-installer location for root.
set -euo pipefail
cd /opt/apps/comics-ratings
exec flock -n -E 0 /run/comics-ratings.lock \
    /root/.local/bin/uv run rate_comics.py "$@"
```

- [ ] **Step 2: Create the incremental service + timer**

Create `deploy/comics-ratings-incremental.service`:

```ini
[Unit]
Description=Comics ratings — incremental (rate new/unrated series)
After=network-online.target
Wants=network-online.target
OnFailure=comics-ratings-notify-failure@%n.service

[Service]
Type=oneshot
EnvironmentFile=/opt/apps/comics-ratings/.env
ExecStart=/opt/apps/comics-ratings/deploy/run.sh --audit /opt/apps/comics-ratings/logs/incremental-audit.csv
```

Create `deploy/comics-ratings-incremental.timer`:

```ini
[Unit]
Description=Hourly comics ratings incremental run

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
```

- [ ] **Step 3: Create the refresh service + timer**

Create `deploy/comics-ratings-refresh.service`:

```ini
[Unit]
Description=Comics ratings — monthly full refresh (re-rate all, retry no-matches)
After=network-online.target
Wants=network-online.target
OnFailure=comics-ratings-notify-failure@%n.service

[Service]
Type=oneshot
EnvironmentFile=/opt/apps/comics-ratings/.env
ExecStart=/opt/apps/comics-ratings/deploy/run.sh --refresh --audit /opt/apps/comics-ratings/logs/refresh-audit.csv
TimeoutStartSec=3600
```

Create `deploy/comics-ratings-refresh.timer`:

```ini
[Unit]
Description=Monthly comics ratings full refresh

[Timer]
OnCalendar=monthly
Persistent=true

[Install]
WantedBy=timers.target
```

- [ ] **Step 4: Create the failure-notifier template unit**

Create `deploy/comics-ratings-notify-failure@.service`:

```ini
[Unit]
Description=ntfy alert when %i failed

[Service]
Type=oneshot
EnvironmentFile=/opt/apps/comics-ratings/.env
ExecStart=/usr/bin/curl -s -H "Title: comics-ratings FAILED" -H "Priority: high" -H "Tags: warning" -d "%i crashed — check: journalctl -u %i" ${NTFY_URL}
```

- [ ] **Step 5: Commit the artifacts**

```bash
chmod +x deploy/run.sh
git add deploy/run.sh deploy/comics-ratings-*.service deploy/comics-ratings-*.timer
git commit -m "feat(deploy): systemd units + flock wrapper for scheduled ratings"
```

---

## Task 6: Deploy runbook + ship to CT 101 + bootstrap

**Files:**
- Create: `deploy/DEPLOY.md`

- [ ] **Step 1: Write `deploy/DEPLOY.md`**

Create `deploy/DEPLOY.md`:

````markdown
# Deploy — scheduled ratings on CT 101 (pve-htz-docker)

Runs `rate_comics.py` as two systemd timers on CT 101 (root). Hourly incremental,
monthly `--refresh`. ntfy alerts only on written/error. See
`docs/superpowers/specs/2026-06-05-ratings-automation-design.md`.

## First-time deploy

```bash
# 1. Ship the repo (CT 101 has no rsync → scp). From your Mac:
ssh pve-htz-docker 'mkdir -p /opt/apps/comics-ratings/logs'
scp komga_ratings.py rate_comics.py pve-htz-docker:/opt/apps/comics-ratings/
scp -r deploy pve-htz-docker:/opt/apps/comics-ratings/

# 2. Install uv on CT 101 (lands in /root/.local/bin/uv)
ssh pve-htz-docker 'curl -LsSf https://astral.sh/uv/install.sh | sh && /root/.local/bin/uv --version'

# 3. Secrets → .env (mode 600), from pass on your Mac
ssh pve-htz-docker "umask 077; cat > /opt/apps/comics-ratings/.env" <<EOF
KOMGA_BASE_URL=https://komga.p2lab.com
KOMGA_API_KEY=$(pass show services/komga/api-key)
NTFY_URL=https://ntfy.sh/$(pass show services/monitoring/ntfy-topic)
EOF

# 4. Make the wrapper executable on the host
ssh pve-htz-docker 'chmod +x /opt/apps/comics-ratings/deploy/run.sh'

# 5. Bootstrap: one manual run seeds rating:nomatch on the ~375 existing no-matches
#    (one-time ~6 min Goodreads cost; afterwards hourly runs are cheap)
ssh pve-htz-docker 'cd /opt/apps/comics-ratings && set -a && . ./.env && set +a && /root/.local/bin/uv run rate_comics.py --audit logs/bootstrap-audit.csv'

# 6. Install + enable the systemd units
ssh pve-htz-docker 'cp /opt/apps/comics-ratings/deploy/comics-ratings-*.service /opt/apps/comics-ratings/deploy/comics-ratings-*.timer /etc/systemd/system/ \
  && systemctl daemon-reload \
  && systemctl enable --now comics-ratings-incremental.timer comics-ratings-refresh.timer'

# 7. Verify
ssh pve-htz-docker "systemctl list-timers 'comics-ratings-*' --all"
```

## Update (after code changes)

```bash
scp komga_ratings.py rate_comics.py pve-htz-docker:/opt/apps/comics-ratings/
scp -r deploy pve-htz-docker:/opt/apps/comics-ratings/
# If a .service/.timer changed:
ssh pve-htz-docker 'cp /opt/apps/comics-ratings/deploy/comics-ratings-*.service /opt/apps/comics-ratings/deploy/comics-ratings-*.timer /etc/systemd/system/ && systemctl daemon-reload'
```

## Operate

```bash
# Run incremental now (watch live):
ssh pve-htz-docker 'systemctl start comics-ratings-incremental.service'
ssh pve-htz-docker 'journalctl -fu comics-ratings-incremental'

# Force a full refresh now:
ssh pve-htz-docker 'systemctl start comics-ratings-refresh.service'

# Last run status / audit:
ssh pve-htz-docker 'systemctl status comics-ratings-incremental.service'
ssh pve-htz-docker 'cat /opt/apps/comics-ratings/logs/incremental-audit.csv'
```

## Notes
- `flock -n -E 0`: if the monthly refresh is running, an hourly tick exits 0
  (skipped, not failed) so it does NOT fire a false ntfy alert.
- `OnFailure=` fires an ntfy alert only on a hard crash (non-zero exit); the
  tool's own `--ntfy` handles the normal "n series rated" alert.
- `Persistent=true`: a tick missed while CT 101 was down runs at next boot.
````

- [ ] **Step 2: Execute the deploy**

Run the "First-time deploy" steps 1-7 from `deploy/DEPLOY.md`. After step 5
(bootstrap), confirm the audit CSV shows `marked:nomatch` rows and a summary.

Expected after step 7: `systemctl list-timers` lists both
`comics-ratings-incremental.timer` (next: top of the hour) and
`comics-ratings-refresh.timer` (next: 1st of month).

- [ ] **Step 3: Verify a real timer-driven run**

```bash
ssh pve-htz-docker 'systemctl start comics-ratings-incremental.service'
ssh pve-htz-docker 'systemctl status comics-ratings-incremental.service --no-pager'
```
Expected: `Active: inactive (dead)` with `status=0/SUCCESS` (oneshot finished
clean). If any genuinely-new series were rated, an ntfy alert arrives on the
`p2lab-alerts-…` topic; if nothing new, no alert (correct).

- [ ] **Step 4: Commit the runbook**

```bash
git add deploy/DEPLOY.md
git commit -m "docs(deploy): runbook for scheduled ratings on CT 101"
```

---

## Task 7: Update HANDOVER + memory

**Files:**
- Modify: `HANDOVER.md`

- [ ] **Step 1: Update HANDOVER backlog**

In `HANDOVER.md`, under "Suggested next steps / backlog", replace item 3
("Periodic refresh … Not scheduled yet.") with:

```markdown
3. **Periodic refresh — DONE / automated.** CT 101 runs `rate_comics.py` via
   systemd timers: hourly incremental + monthly `--refresh`. New series carry a
   `rating:nomatch` marker when Goodreads has no match, so hourly runs only query
   Goodreads for genuinely new series. ntfy alerts on written/error. See
   `deploy/DEPLOY.md` and `docs/superpowers/specs/2026-06-05-ratings-automation-design.md`.
```

Also add `rating:nomatch` to the tag-convention description near the top (the
`rating:check` mention) so the marker is documented as part of the contract.

- [ ] **Step 2: Commit**

```bash
git add HANDOVER.md
git commit -m "docs: HANDOVER — ratings refresh is now automated (CT 101 timers)"
```

- [ ] **Step 3: Update the memory note**

Update `~/.claude/projects/-Users-perelin-code/memory/comics-komga-ratings.md`:
change "periodic refresh (not scheduled)" to note it is now automated on CT 101,
and add `rating:nomatch` as part of the tag vocabulary.

---

## Self-review notes (filled during writing)

- **Spec coverage:** §2a nomatch → Tasks 2+3; §2b notify → Tasks 1+4; §2c tests →
  Tasks 1,2 (+ suite checks in 3,4); §3 deploy → Tasks 5,6; §4 scheduling → Task 5;
  §5 observability → Tasks 4,5,6 (ntfy + journald + audit); §6 bootstrap → Task 6 step 5;
  §8 verification → Tasks 3,4,6. All covered.
- **Argparse-default gotcha:** `--ntfy` must NOT default to `os.environ.get(...)`
  at `add_argument` time (that runs before `load_env`). Resolved by reading the env
  after `load_env()` (Task 4 Steps 2-3). Flagged inline.
- **Marker equivalence:** `build_nomatch_tags` (unit-tested) and the inline
  `merge_metadata` call in `process_series` use the same merge rule; the inline
  form is used because the PATCH also needs the merged `links`. Noted in Task 3.
