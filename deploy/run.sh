#!/usr/bin/env bash
# Serialize all ratings runs on one lock so the hourly incremental never queries
# Goodreads concurrently with the monthly refresh (doubled Cloudflare-block risk).
# -n: don't block; -E 0: if the lock is held, exit 0 (this tick is skipped, not failed,
# so OnFailure/ntfy does NOT fire). uv path is the official-installer location for root.
set -euo pipefail
cd /opt/apps/comics-ratings
exec flock -n -E 0 /run/comics-ratings.lock \
    /root/.local/bin/uv run rate_comics.py "$@"
