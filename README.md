# TDS Video Timestamp Search Skill

A lightweight, publicly accessible AI agent skill for answering IIT Madras **Tools in Data Science (TDS)** student doubts with exact timestamped YouTube links.

## Live HTTPS Skill URL

```text
https://jainparnita.github.io/tds-video-search-skill/SKILL.md
```

Verify with:
```bash
curl -L https://jainparnita.github.io/tds-video-search-skill/SKILL.md
```

## Coverage (Real Collected Data, Zero Fabrication)

| Metric | Value |
|---|---|
| Official TDS videos indexed | **318** (0 errors, 0 timeouts) |
| Upload date span | **2022-01-05 → 2026-12-21** |
| Course lectures (`PLZ2ps__7DhBZJ2q_hd8ZbDRgOJlB0CZLw`, `PLZ2ps__7DhBZEOxUBCkv61WHOu8m7ObpE`) | 69 |
| Live sessions (`@se-lr5ff`, `PL_h5u1jMeBCl1BquBhgunA4t08XAxsA-C`, `playlist.tsv`) | 222 |
| Channel streams / videos | 27 |
| Total searchable chunks | **4,192** |
| Exact timestamped YouTube chapters | **2,162** across **152** videos |
| Official `live-sessions/*.md` FAQ chunks | **1,712** across **117** live sessions |
| Cleaned video descriptions + tags + repo topics | **318** |
| Sharded BM25 index (`docs/shards/*.json`) | 1,781 shards (avg **4.9 KB** each) |

> **Honest note on YouTube timedtext transcripts:** When collecting from this machine's IP, YouTube's `timedtext` caption endpoint returned `HTTP 429 Too Many Requests` / `IpBlocked` (both `youtube-transcript-api` and `yt-dlp --write-auto-sub`, without downloading video files or attempting to bypass blocks). All 318 videos' official metadata, descriptions, **2,162 exact timestamped YouTube chapters**, and **117 official TDS FAQ markdown files** from `sanand0/tools-in-data-science-public` were collected cleanly and indexed. Running `python scripts/update_videos.py --transcripts` from a non-rate-limited network automatically enriches chunks with verbatim caption segments (45s windows, 10s overlap).

## Architecture

1. **Primary Deployed Backend (GitHub Pages HTTPS CDN — zero auth, zero cold start):**
   - `docs/SKILL.md` — concise, deterministic instructions for small LLMs (e.g., Qwen 4). (2,933 bytes)
   - `docs/search.py` — 11.1 KB stdlib-only Python helper (no pip dependencies).
   - `docs/shards/s_<3-char-prefix>.json` — 1,781 tiny BM25 inverted-index shards (avg 4.9 KB). A live query fetches **~196 KB avg** (capped at 10 shards), never the full dataset.
   - `docs/videos/<video_id>.json` — tiny per-video context JSONs (< 2 KB) for verifying timestamps.
2. **Optional Server-Side Backend (Cloudflare Workers + D1 SQLite FTS5):**
   - `src/index.js`, `schema.sql`, `wrangler.jsonc`, and `scripts/build_index.py` (which outputs `data/d1_seed.sql`, 3.2 MB).
   - Deploy when authenticated with Cloudflare:
     ```bash
     npx wrangler login
     npx wrangler d1 create tds-video-search
     # Put returned database_id into wrangler.jsonc
     npx wrangler d1 execute tds-video-search --remote --file data/d1_seed.sql
     npx wrangler deploy
     ```

## Retrieval Benchmark (24 Real Grounded TDS Questions, 2022–2026)

| Method | Video Hit@1 | Video Hit@5 | Timestamp ≤2.5m @5 | MRR | Avg Latency (local SQLite) |
|---|---:|---:|---:|---:|---:|
| Keyword (exact + bigram) | 18/24 (75.0%) | 22/24 (91.7%) | 20/24 (83.3%) | 0.803 | 5.26 ms |
| BM25 (SQLite FTS5) | 19/24 (79.2%) | 23/24 (95.8%) | 22/24 (91.7%) | 0.854 | 4.56 ms |
| TF-IDF (cosine similarity) | 19/24 (79.2%) | 24/24 (100.0%) | 22/24 (91.7%) | 0.865 | 5.26 ms |
| **Hybrid (BM25 + synonyms + heading + precision)** | **20/24 (83.3%)** | **24/24 (100.0%)** | **23/24 (95.8%)** | **0.917** | **8.98 ms** |

### Live Deployed End-to-End Evaluation (GitHub Pages Shards, Downloaded `search.py`)

- **Valid JSON output:** 24/24 (100.0%)
- **Video Hit@1:** 20/24 (83.3%)
- **Video Hit@5:** 23/24 (95.8%)
- **Timestamp ≤2.5m @5:** 21/24 (87.5%)
- **MRR:** 0.889
- **Avg end-to-end latency:** 4.08 s (limit: 120 s)
- **Avg network transfer per query:** 195.6 KB (limit: 100 MB)

## Files

- `SKILL.md` / `docs/SKILL.md` — deployed skill instructions
- `docs/search.py` — lightweight stdlib-only search & context verification client
- `scripts/build_catalog.py` — merges all official TDS playlists, `@se-lr5ff`, and repo links
- `scripts/collect_transcripts.py` — fetches metadata, exact chapters, and captions (when accessible)
- `scripts/build_index.py` — builds SQLite FTS5 DB + Cloudflare D1 SQL dump + stats
- `scripts/build_static_shards.py` — builds 3-char prefix BM25 shards & per-video context JSONs
- `scripts/update_videos.py` — incremental updater for newly published TDS videos
- `scripts/evaluate.py` — 24-question benchmark across Keyword, BM25, TF-IDF, and Hybrid
- `src/index.js`, `schema.sql`, `wrangler.jsonc` — Cloudflare Workers + D1 API server
- `data/index_stats.json`, `data/eval_results.json` — measured statistics & evaluation report
