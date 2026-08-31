#!/usr/bin/env python3
"""One-shot live experiment for the min-votes floor decision. READ-ONLY:
never writes to Komga — only GETs Komga (local) and Goodreads autocomplete.

Collects the RAW autocomplete candidate lists for a 228-series sample
(108 strong suspects from rating-suspects.csv + 120 control series), then
simulates pick_best under min_votes in {0, 10, 25} x {current, garbage-guard}
offline. Raw candidates are persisted, so floor variants / guard thresholds
can be re-cut later without re-querying Goodreads.

Rate limiting: jittered sleep before every request + exponential backoff on
Cloudflare block responses (202/429/403/non-JSON), aborting after repeated
consecutive blocks instead of hammering.

Usage:
    python3 experiment_floor.py [--sleep 1.0] [--limit 3]
Outputs (default /tmp/ratings_experiment/):
    candidates.json  raw per-series candidate lists + query metadata
    results.json     per-series pick under every variant
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from komga_ratings import (  # noqa: E402
    author_matches,
    is_thin_match,
    norm_title,
    rating_bucket_tag,
    title_similarity,
)

GR_AUTOCOMPLETE = "https://www.goodreads.com/book/auto_complete"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Provisional garbage-guard floor for the 'fixed' variant; final value is
# decided from this experiment's data.
SIM_FLOOR = 0.2
FLOORS = [0, 10, 25]

BLOCK_STATUSES = {202, 403, 429, 503}


def load_env() -> tuple[str, str]:
    env: dict[str, str] = {}
    for p in (os.path.expanduser("~/.claude/.env"),
              os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
        if os.path.exists(p):
            for line in open(p):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip())
    base = env.get("KOMGA_BASE_URL") or env.get("KOMGA_URL")
    if not base or not env.get("KOMGA_API_KEY"):
        sys.exit("Missing KOMGA_BASE_URL/KOMGA_URL + KOMGA_API_KEY")
    return base.rstrip("/"), env["KOMGA_API_KEY"]


def _autocomplete_url(q: str) -> str:
    return GR_AUTOCOMPLETE + "?" + urllib.parse.urlencode(
        {"format": "json", "q": q})


def goodreads_candidates(q: str, sleep_s: float, rng: random.Random):
    """One autocomplete query with jitter + backoff. Returns (candidates, status)
    where status is 'ok' | 'empty' | 'blocked'. Never raises; 'blocked' means
    the caller should stop trusting the pipe."""
    for attempt in range(4):
        time.sleep(sleep_s * (1.0 + rng.random() * 0.3))
        req = urllib.request.Request(
            _autocomplete_url(q), headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=20.0) as r:
                status, body = r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status, body = exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError) as exc:
            print(f"    ! transport: {exc!r}", flush=True)
            time.sleep(15.0)
            continue
        if status == 200:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if isinstance(data, list):
                return data, ("ok" if data else "empty")
            status = 202  # 200 with non-JSON body == Cloudflare interstitial
        if status in BLOCK_STATUSES or status >= 400:
            wait = 30 * (2 ** attempt)
            print(f"    ! block {status}, backoff {wait}s (q={q!r})", flush=True)
            time.sleep(wait)
    return None, "blocked"


def gr_title(c: dict) -> str:
    return c.get("bookTitleBare") or c.get("title") or ""


def pick_current(cands, title, author, min_votes):
    """Verbatim replica of the shipped pick_best(). Returns (best|None, conf, sim)."""
    eligible = [c for c in cands if int(c.get("ratingsCount") or 0) >= min_votes]
    if not eligible:
        return None, "low", 0.0
    author_hits = [c for c in eligible
                   if author_matches(author, (c.get("author") or {}).get("name", ""))]
    pool = author_hits or eligible
    conf = "high" if author_hits else "low"
    best = max(pool, key=lambda c: (
        title_similarity(title, gr_title(c)), int(c.get("ratingsCount") or 0)))
    return best, conf, title_similarity(title, gr_title(best))


def pick_guarded(cands, title, author, min_votes, sim_floor=SIM_FLOOR):
    """Candidate fix 1: current selection + garbage guard (no write when the
    winner's title similarity is below the floor)."""
    best, conf, sim = pick_current(cands, title, author, min_votes)
    if best is None:
        return None, conf, sim
    if sim < sim_floor:
        return None, "low", sim
    return best, conf, sim


def pick_v2(cands, title, author, min_votes, sim_floor=SIM_FLOOR):
    """Candidate fix 2: similarity-first. Pick max (sim, votes) over ALL
    eligible candidates — author match is a post-hoc confidence signal on the
    pick, never a pool filter. Garbage guard as in pick_guarded. This kills
    the author-token-precedence hole (a 0-vote duplicate sharing one author
    token beating a 693-vote exact-title hit)."""
    eligible = [c for c in cands if int(c.get("ratingsCount") or 0) >= min_votes]
    if not eligible:
        return None, "low", 0.0
    best = max(eligible, key=lambda c: (
        title_similarity(title, gr_title(c)), int(c.get("ratingsCount") or 0)))
    sim = title_similarity(title, gr_title(best))
    if sim < sim_floor:
        return None, "low", sim
    conf = "high" if author_matches(
        author, (best.get("author") or {}).get("name", "")) else "low"
    return best, conf, sim


PICKERS = {"current": pick_current, "guarded": pick_guarded, "v2": pick_v2}


def simulate(cands, title, author):
    out = {}
    for floor in FLOORS:
        for name, fn in PICKERS.items():
            best, conf, sim = fn(cands, title, author, floor)
            key = f"mv{floor}:{name}"
            if best is None:
                out[key] = {"action": "nomatch", "sim": round(sim, 3)}
            else:
                votes = int(best.get("ratingsCount") or 0)
                avg_str = str(best.get("avgRating") or "0")
                try:
                    avg = float(avg_str)
                except ValueError:
                    avg = 0.0
                out[key] = {
                    "action": "write",
                    "book_id": str(best.get("bookId") or ""),
                    "gr_title": gr_title(best),
                    "gr_author": (best.get("author") or {}).get("name", ""),
                    "votes": votes,
                    "avg": avg_str,
                    "bucket": rating_bucket_tag(avg),
                    "sim": round(sim, 3),
                    "confidence": conf,
                    "thin": is_thin_match(gr_title(best), votes, floor or 25),
                }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sleep", type=float, default=1.0)
    ap.add_argument("--sample", default="/tmp/ratings_experiment/sample.json")
    ap.add_argument("--outdir", default="/tmp/ratings_experiment")
    ap.add_argument("--limit", type=int, default=None, help="smoke-test size")
    ap.add_argument("--resim", action="store_true",
                    help="no Goodreads calls: re-simulate variants from an "
                         "existing candidates.json")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    cand_path = os.path.join(args.outdir, "candidates.json")
    res_path = os.path.join(args.outdir, "results.json")

    if args.resim:
        candidates = json.load(open(cand_path))
        results = {sid: {"name": d["name"], "group": d["group"],
                         **simulate(d["candidates"], norm_title(d["name"]), d["author"])}
                   for sid, d in candidates.items()}
        json.dump(results, open(res_path, "w"), ensure_ascii=False)
        print(f"re-simulated {len(results)} series -> {res_path}")
        return

    sample = json.load(open(args.sample))
    if args.limit:
        sample = sample[:args.limit]

    candidates: dict = {}
    results: dict = {}
    if os.path.exists(cand_path):  # resume support
        candidates = json.load(open(cand_path))
        results = json.load(open(res_path)) if os.path.exists(res_path) else {}
        print(f"resuming: {len(candidates)} series already collected", flush=True)

    rng = random.Random(20260831)
    consecutive_blocks = 0
    done = 0
    try:
        for s in sample:
            if s["id"] in candidates:
                continue
            done += 1
            title, author = norm_title(s["name"]), s["author"]
            q = f"{title} {author}".strip()
            cands, status = goodreads_candidates(q, args.sleep, rng)
            queries = 1
            if status == "empty" and author:
                cands, status = goodreads_candidates(title, args.sleep, rng)
                queries += 1
            if status == "blocked":
                consecutive_blocks += 1
                cands = []
                if consecutive_blocks >= 3:
                    print("!! 3 consecutive blocked series — aborting to stay polite", flush=True)
                    break
            else:
                consecutive_blocks = 0
            candidates[s["id"]] = {"group": s["group"], "name": s["name"],
                                   "author": author, "queries": queries,
                                   "status": status, "candidates": cands}
            results[s["id"]] = {"name": s["name"], "group": s["group"],
                                "check": s["check"], **simulate(cands, title, author)}
            # persist after every series: kill-safe, no re-querying on resume
            json.dump(candidates, open(cand_path, "w"), ensure_ascii=False)
            json.dump(results, open(res_path, "w"), ensure_ascii=False)
            print(f"[{done}] {s['name'][:44]:46} cands={len(cands):3} {status}", flush=True)
    except KeyboardInterrupt:
        pass

    print(f"\ncollected {len(candidates)}/{len(sample)} series -> {cand_path}", flush=True)


if __name__ == "__main__":
    main()
