#!/usr/bin/env python3
"""X Reply Radar: a candidate pool for posts worth replying to.

Keeps a local pool of candidate posts (collected elsewhere, e.g. by a
read-only browser pass), then does the deterministic bookkeeping:

- add     ingest a JSON list of candidates, dedupe by URL
- select  rank fresh candidates by tier + views + recency, cap per author
- topup   rolling refill: pick N fresh, unexported entries and emit an
          import file for the review workbench; marks them exported
- health  pool health: fresh stock by tier, stale count, gap to target
- stats   totals by tier

Scoring is deliberately simple and transparent: a base score per tier
(own posts > people you know > big accounts > wild), plus a views term
and a freshness term inside a 36h window. Stale posts are never picked
(except your own posts, which stay reply-worthy).

Pool file: ./reply_radar_pool.json by default, override with the
REPLY_RADAR_POOL environment variable.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

POOL_PATH = os.environ.get("REPLY_RADAR_POOL", "reply_radar_pool.json")
TIER_BASE = {"own": 1000, "shuren": 500, "dav": 300, "wild": 100}
STALE_HOURS = 36.0
PER_AUTHOR_CAP = 2


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def parse_ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def load_pool():
    if os.path.exists(POOL_PATH):
        with open(POOL_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"entries": {}, "exported": {}}


def save_pool(pool):
    d = os.path.dirname(os.path.abspath(POOL_PATH))
    os.makedirs(d, exist_ok=True)
    tmp = POOL_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pool, f, ensure_ascii=False, indent=1)
    os.replace(tmp, POOL_PATH)


def cmd_add(args):
    with open(args.file, encoding="utf-8") as f:
        items = json.load(f)
    if isinstance(items, dict):
        items = items.get("entries", [])
    pool = load_pool()
    added, skipped = 0, 0
    for it in items:
        url = (it.get("url") or "").strip()
        if not url or url in pool["entries"]:
            skipped += 1
            continue
        tier = it.get("tier", "wild")
        if tier not in TIER_BASE:
            tier = "wild"
        pool["entries"][url] = {
            "url": url,
            "author": it.get("author", ""),
            "handle": it.get("handle", ""),
            "summary": it.get("summary", ""),
            "posted_at": it.get("posted_at", ""),
            "tier": tier,
            "views": int(it.get("views") or 0),
            "kind": it.get("kind", "reply"),
            "captured_at": now_iso(),
        }
        added += 1
    save_pool(pool)
    print(json.dumps({"added": added, "skipped_dup_or_empty": skipped,
                      "pool_total": len(pool["entries"])}, ensure_ascii=False))


def score(entry, now):
    s = TIER_BASE.get(entry.get("tier", "wild"), 100)
    s += min(entry.get("views", 0) / 100.0, 100.0)
    posted = parse_ts(entry.get("posted_at", ""))
    if posted:
        age_h = (now - posted).total_seconds() / 3600.0
        s += max(0.0, STALE_HOURS - age_h) * 2.0
    return round(s, 1)


def cmd_select(args):
    pool = load_pool()
    now = parse_ts(args.now) if args.now else datetime.now(timezone.utc)
    picked, dropped = [], {"stale": 0, "exported": 0, "author_cap": 0}
    per_author = {}
    ranked = sorted(pool["entries"].values(), key=lambda e: -score(e, now))
    for e in ranked:
        url = e["url"]
        if url in pool["exported"]:
            dropped["exported"] += 1
            continue
        posted = parse_ts(e.get("posted_at", ""))
        if posted and e.get("tier") != "own":
            age_h = (now - posted).total_seconds() / 3600.0
            if age_h > STALE_HOURS:
                dropped["stale"] += 1
                continue
        author = e.get("handle") or e.get("author") or "?"
        if per_author.get(author, 0) >= PER_AUTHOR_CAP:
            dropped["author_cap"] += 1
            continue
        per_author[author] = per_author.get(author, 0) + 1
        e2 = dict(e)
        e2["score"] = score(e, now)
        picked.append(e2)
        if len(picked) >= args.limit:
            break
    for e in picked:
        pool["exported"][e["url"]] = now_iso()
    save_pool(pool)
    print(json.dumps({"picked": picked, "dropped": dropped,
                      "pool_total": len(pool["entries"])},
                     ensure_ascii=False, indent=1))


def is_stale(entry, now):
    """Non-own entries older than STALE_HOURS are stale; entries without a
    posted time are never judged stale (same rule as select)."""
    if entry.get("tier") == "own":
        return False
    posted = parse_ts(entry.get("posted_at", ""))
    if not posted:
        return False
    return (now - posted).total_seconds() / 3600.0 > STALE_HOURS


def pick_fresh(pool, now, limit):
    """Same rules as select: skip exported and stale, cap per author,
    sort by score descending."""
    picked, per_author = [], {}
    ranked = sorted(pool["entries"].values(), key=lambda e: -score(e, now))
    for e in ranked:
        if e["url"] in pool["exported"]:
            continue
        if is_stale(e, now):
            continue
        author = e.get("handle") or e.get("author") or "?"
        if per_author.get(author, 0) >= PER_AUTHOR_CAP:
            continue
        per_author[author] = per_author.get(author, 0) + 1
        e2 = dict(e)
        e2["score"] = score(e, now)
        picked.append(e2)
        if len(picked) >= limit:
            break
    return picked


def cmd_topup(args):
    """Rolling refill: pick N fresh unexported entries, write an import
    JSON for the review workbench, and mark them exported.

    Card ids look like radar-YYYYMMDD-N; the per-day sequence is kept in
    the pool (card_seq) and seeded from the exported count on first use.
    """
    pool = load_pool()
    now = datetime.now(timezone.utc)
    from datetime import timedelta
    date_str = (now + timedelta(hours=8)).strftime("%Y%m%d")  # Asia/Shanghai
    seq_map = pool.setdefault("card_seq", {})
    if date_str not in seq_map:
        seq_map[date_str] = len(pool["exported"])
    picked = pick_fresh(pool, now, args.want)
    batch = args.batch or f"radar-topup {date_str}"
    tasks = []
    for e in picked:
        seq_map[date_str] += 1
        views = e.get("views", 0)
        tasks.append({
            "id": f"radar-{date_str}-{seq_map[date_str]}",
            "type": "reply",
            "author": e.get("author", ""),
            "handle": e.get("handle", ""),
            "summary": e.get("summary", ""),
            "url": e["url"],
            "stats": f"{views} views" if views else "",
            "postedAt": e.get("posted_at", ""),
            "tier": e.get("tier", "wild"),
            "score": e.get("score"),
        })
        pool["exported"][e["url"]] = {"at": now_iso(), "batch": batch}
    save_pool(pool)
    out = {"batch": batch, "tasks": tasks}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"batch": batch, "picked": len(tasks),
                      "out": args.out,
                      "ids": [t["id"] for t in tasks],
                      "pool_total": len(pool["entries"]),
                      "exported_total": len(pool["exported"])},
                     ensure_ascii=False))


POOL_TARGET = 500


def cmd_health(args):
    """Pool health: fresh unexported count by tier, stale count, gap to target."""
    pool = load_pool()
    now = datetime.now(timezone.utc)
    fresh_by_tier, stale = {}, 0
    fresh_total = 0
    for e in pool["entries"].values():
        if e["url"] in pool["exported"]:
            continue
        if is_stale(e, now):
            stale += 1
            continue
        tier = e.get("tier", "wild")
        fresh_by_tier[tier] = fresh_by_tier.get(tier, 0) + 1
        fresh_total += 1
    print(json.dumps({
        "pool_total": len(pool["entries"]),
        "exported_total": len(pool["exported"]),
        "fresh_available_total": fresh_total,
        "fresh_by_tier": fresh_by_tier,
        "stale_unexported": stale,
        "target": POOL_TARGET,
        "gap_to_target": max(0, POOL_TARGET - fresh_total),
    }, ensure_ascii=False))


def cmd_stats(args):
    pool = load_pool()
    by_tier = {}
    for e in pool["entries"].values():
        by_tier[e.get("tier", "wild")] = by_tier.get(e.get("tier", "wild"), 0) + 1
    print(json.dumps({"pool_total": len(pool["entries"]),
                      "exported_total": len(pool["exported"]),
                      "by_tier": by_tier}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("--file", required=True)
    p_add.set_defaults(fn=cmd_add)
    p_sel = sub.add_parser("select")
    p_sel.add_argument("--limit", type=int, default=20)
    p_sel.add_argument("--now", default="")
    p_sel.set_defaults(fn=cmd_select)
    p_st = sub.add_parser("stats")
    p_st.set_defaults(fn=cmd_stats)
    p_top = sub.add_parser("topup")
    p_top.add_argument("--want", type=int, required=True)
    p_top.add_argument("--out", required=True)
    p_top.add_argument("--batch", default="")
    p_top.set_defaults(fn=cmd_topup)
    p_he = sub.add_parser("health")
    p_he.set_defaults(fn=cmd_health)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
