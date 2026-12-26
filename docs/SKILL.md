---
name: tds-video-timestamp-search
description: Find exact YouTube timestamps in official IIT Madras Tools in Data Science (TDS) lectures, live sessions, and workshops (2022–2026) using a lightweight sharded BM25 index.
---

# TDS Video Timestamp Search Skill

Answer student doubts about IIT Madras **Tools in Data Science (TDS)** lectures, live sessions, and workshops with exact timestamped YouTube links.

- Index base URL: `https://jainparnita.github.io/tds-video-search-skill`
- Coverage: **318 official TDS videos** (2022-01 to 2026-12), **4,192 searchable chunks** (exact YouTube chapters, official live-session FAQs, and cleaned descriptions).
- Footprint: Fetches only **~196 KB avg per question** (tiny 3-char prefix BM25 shards, capped at 10 shards). **Never** download the whole repo or index.

## Steps

1. **Preserve the original question** verbatim for the JSON `"question"` field.
2. **Extract 2–6 concise topic keywords** (remove filler like "where", "show", "how to", "video", "TDS", "explain").
   - Think of **1 alternate phrasing** if wording is indirect (e.g., "deploy app to Google Cloud" → `google cloud deploy`, `cloud run flask hosting`, `vercel deployment`).
3. **Download the 11 KB stdlib-only search helper once** (no pip install needed):
   ```bash
   curl -sL "https://jainparnita.github.io/tds-video-search-skill/search.py" -o /tmp/tds_search.py
   ```
4. **Search using the helper**:
   ```bash
   python3 /tmp/tds_search.py "<keywords>" --k 5
   ```
   (On systems with only `python`, use `python` instead of `python3`.)
   If fewer than 2 relevant results appear, run **one** follow-up search with your alternate phrasing.
5. **Verify the top 1–2 timestamps** (optional, ~2 KB each):
   ```bash
   python3 /tmp/tds_search.py --context <VIDEO_ID> --t <START_SEC>
   ```
   Confirm the chapter heading or nearby segments actually discuss the student's topic. If a nearby chapter in the same video matches the topic even better, use that exact `start_sec`.
6. **Rank & deduplicate**:
   - Prefer `source_type` = `transcript` or `chapter` whose `match_title` directly fits the doubt.
   - Return **at most 5 distinct YouTube videos**, best match first.
   - Copy exact URLs in the format `https://www.youtube.com/watch?v=VIDEO_ID&t=SECONDSs`. Never invent video IDs or timestamps.
   - If no reliable match exists, return `"links": []`.
7. **Output ONLY valid JSON** (no markdown fences, no commentary):
   ```json
   {
     "question": "<exact original question>",
     "links": [
       "https://www.youtube.com/watch?v=VIDEO_ID&t=1234s"
     ]
   }
   ```

## Hard Rules
- Valid JSON only (no ```` ``` ```` fences, no extra prose).
- Preserve `"question"` verbatim.
- Only `https://www.youtube.com/watch?v=...&t=...s` links returned by the tool.
- Max 5 distinct videos; every link must include `&t=<seconds>s`.
- Do not fabricate timestamps or video IDs.
- Do not clone the repository or download all shards.
