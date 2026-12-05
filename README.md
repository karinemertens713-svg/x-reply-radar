# X Reply Radar

A small, dependency-free Python tool that manages a **candidate pool of X posts worth replying to** — the bookkeeping layer of a reply workflow for growing an X account.

Collecting posts is the easy part. The annoying part is everything after: *Have I already replied to this one? Is this post still fresh enough to matter? Am I replying to the same three people all day?* This script answers those questions deterministically, so a human (or an AI assistant) only ever works on a clean, ranked shortlist.

## What it does

- **Dedupes by URL** — a post enters the pool once, ever. Exported (already handled) posts never come back.
- **Freshness filter** — posts older than 36 hours are stale and never picked. Your own posts are exempt: comments under your own posts stay reply-worthy.
- **Tiered scoring** — candidates are ranked by tier (`own` comments under your posts > `shuren` people you know > `dav` big accounts > `wild`), plus a views term and a recency term. Simple, transparent, no black box.
- **Per-author cap** — at most 2 picks per author per batch, so one loud account can't flood your reply list.
- **Rolling refill (`topup`)** — picks the next N fresh candidates and emits an import file for a review workbench, marking them exported so the pool keeps flowing.
- **Pool health (`health`)** — fresh stock by tier, stale count, and the gap to your target pool size.

## Usage

```bash
# ingest candidates (JSON list, see examples/candidates.example.json)
python3 reply_radar.py add --file candidates.json

# pool overview
python3 reply_radar.py stats
python3 reply_radar.py health

# ranked shortlist (marks picks as exported)
python3 reply_radar.py select --limit 20

# rolling refill for a review workbench
python3 reply_radar.py topup --want 8 --out import.json
```

The pool lives in `./reply_radar_pool.json` by default; set `REPLY_RADAR_POOL` to change the path. Pure standard library, Python 3.9+.

## Candidate format

```json
[
  {
    "url": "https://x.com/someone/status/1234567890",
    "author": "Display Name",
    "handle": "@someone",
    "summary": "One-line summary of what the post says",
    "posted_at": "2026-12-05T14:20:00+08:00",
    "tier": "wild",
    "views": 1234
  }
]
```

## Why

Built for a real daily workflow: an X account growing from zero, where replies are the main discovery channel but replying at random burns the account's reach. The radar keeps the queue fresh, deduped and ranked — the human still writes every reply.

## License

MIT
