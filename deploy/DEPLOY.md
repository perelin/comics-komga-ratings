# Deploy — scheduled ratings on CT 101 (pve-htz-docker)

Runs `rate_comics.py` as two systemd timers on CT 101 (root). Hourly incremental,
monthly `--refresh`. ntfy alerts only on written/error. See
`docs/superpowers/specs/2026-06-05-ratings-automation-design.md`.

## First-time deploy

> Order matters: the `.env` (step 3) must exist BEFORE the timers are enabled
> (step 6). The units use a required `EnvironmentFile=`, so enabling a timer
> without `.env` would fail-loud on every tick.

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
- **1st-of-month co-fire:** `OnCalendar=hourly` and `OnCalendar=monthly` both fire
  at 00:00 on the 1st. The flock makes the loser exit 0 (skipped) — no data loss,
  the next hourly tick picks up once the refresh releases the lock. If a refresh
  ever runs >60 min, intervening hourly ticks flock-skip; new series still get
  rated by the refresh itself, so correctness is unaffected (only latency).
- `TimeoutStartSec`: incremental has a 30-min watchdog (1800s), refresh 60-min
  (3600s) — generous enough to never fire on a normal run, but they still catch a
  genuine hang.
- `OnFailure=` fires an ntfy alert only on a hard crash (non-zero exit); the
  tool's own `--ntfy` handles the normal "n series rated" alert.
- `Persistent=true`: a tick missed while CT 101 was down runs at next boot.
