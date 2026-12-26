"""
Build a lightweight static sharded BM25 inverted index for GitHub Pages HTTPS hosting.

Why sharded?
  Instead of downloading the whole dataset (4.7 MB SQLite / 3.2 MB JSON),
  a client fetches ONLY the 2-char prefix shards matching the query's keywords
  (typically 2-4 shards, ~30-90 KB total!), plus 1-2 tiny video context JSONs (<5 KB)
  to verify exact timestamps.

Output layout under docs/:
  docs/index.html               -> minimal landing page linking to SKILL.md
  docs/meta.json                -> corpus stats (N, avgdl, counts, date range)
  docs/docs_meta.json? (NO - too big! Store doc metadata compactly per shard or in docs/chunks/<bucket>.json)
  Actually even cleaner:
    - Each shard docs/shards/<prefix>.json stores:
        { "<term>": [[chunk_id, tf, vid, start_sec, source_code, heading_short, title_short, date], ...] }
      Self-contained postings! ZERO extra lookup fetch needed!
      (For terms appearing in >30 chunks, store top 30 by field-weighted TF.)
    - docs/videos/<vid>.json stores full video metadata + all chapters/context for verification.
"""
import json
import math
import pathlib
import re
import sqlite3
from collections import defaultdict

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "tds_index.sqlite"
DOCS_DIR = ROOT / "docs"
SHARDS_DIR = DOCS_DIR / "shards"
VIDEOS_DIR = DOCS_DIR / "videos"

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "get", "how", "i", "in", "is", "it", "me", "my", "of", "on", "or",
    "show", "some", "tell", "that", "the", "their", "they", "this", "to", "use",
    "using", "video", "videos", "was", "we", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your", "lecture", "lectures",
    "session", "sessions", "tds", "explain", "explained", "talk", "discuss",
    "discussed", "cover", "covered", "tutorial", "find", "about", "into",
}

SOURCE_CODE = {"transcript": "t", "chapter": "c", "faq": "f", "description": "d"}


def stem(tok: str) -> str:
    """Lightweight deterministic suffix stemmer (matches JS/Python search helper)."""
    if len(tok) <= 3:
        return tok
    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if tok.endswith("ing") and len(tok) > 5:
        return tok[:-3]
    if tok.endswith("ed") and len(tok) > 4:
        return tok[:-2]
    if tok.endswith("es") and len(tok) > 4:
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith("ss") and len(tok) > 3:
        return tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    raw = re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower()).split()
    return [t for t in raw if len(t) >= 2 and t not in STOPWORDS]


def main():
    if not DB_PATH.exists():
        raise SystemExit(f"Missing {DB_PATH}; run build_index.py first.")

    SHARDS_DIR.mkdir(parents=True, exist_ok=True)
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    # Clear old shards/videos
    for p in SHARDS_DIR.glob("*.json"):
        p.unlink()
    for p in VIDEOS_DIR.glob("*.json"):
        p.unlink()

    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row

    videos = [dict(r) for r in con.execute("SELECT * FROM videos").fetchall()]
    vid_map = {v["id"]: v for v in videos}
    chunks = [dict(r) for r in con.execute("SELECT * FROM chunks ORDER BY id").fetchall()]
    meta_rows = dict(con.execute("SELECT key, value FROM meta").fetchall())
    con.close()

    # Build inverted index with field-weighted TF
    postings: dict[str, list] = defaultdict(list)
    doc_lens = []
    # Also map each video to its chunks for docs/videos/<vid>.json
    vid_chunks: dict[str, list] = defaultdict(list)

    for c in chunks:
        cid = c["id"]
        vid = c["video_id"]
        src = c["source_type"]
        sc = SOURCE_CODE.get(src, "d")
        heading = (c["heading"] or "").strip()
        title = (c["video_title"] or "").strip()
        text = (c["text"] or "").strip()
        topics = (c["repo_topics"] or "").strip()

        h_toks = tokenize(heading)
        t_toks = tokenize(title)
        b_toks = tokenize(text)
        r_toks = tokenize(topics)

        doc_len = max(1, len(h_toks) + len(t_toks) + len(b_toks))
        doc_lens.append(doc_len)

        # Field-weighted counts keyed by BOTH raw token and stem (if different)
        weights: dict[str, float] = defaultdict(float)
        for tok_list, w in ((h_toks, 3.0), (t_toks, 2.0), (r_toks, 1.5), (b_toks, 1.0)):
            for tok in tok_list:
                weights[tok] += w
                st = stem(tok)
                if st != tok:
                    weights[st] += w * 0.85

        # Compact posting tuple: [vid, start_sec, source_code, score_tf, doc_len, heading_short, title_short]
        h_short = heading[:75]
        t_short = title[:65]
        st_sec = int(c["start_sec"] or 0)

        for term, w_tf in weights.items():
            # Keep only useful alphanumeric terms
            if len(term) < 2 or len(term) > 28:
                continue
            postings[term].append([vid, st_sec, sc, round(w_tf, 2), doc_len, h_short, t_short])

        # Store video verification context (chapters/transcripts + concise FAQ)
        if src in ("transcript", "chapter"):
            vid_chunks[vid].append({"t": st_sec, "e": int(c["end_sec"] or st_sec), "s": sc, "h": heading[:140]})
        elif src == "faq" and len(vid_chunks[vid]) < 30:
            vid_chunks[vid].append({"t": st_sec, "e": int(c["end_sec"] or st_sec), "s": sc, "h": heading[:140]})

    N = len(chunks)
    avgdl = sum(doc_lens) / max(1, N)

    # Sort each term's postings by weighted TF (preferring chapter/transcript slightly) and cap at 25
    src_boost = {"t": 1.3, "c": 1.25, "f": 0.9, "d": 0.85}
    shards: dict[str, dict[str, list]] = defaultdict(dict)
    for term, plist in postings.items():
        df = len(plist)
        # Skip ultra-common noise words (>35% of corpus)
        if df > N * 0.35:
            continue
        idf = math.log((N - df + 0.5) / (df + 0.5) + 1.0)
        plist.sort(
            key=lambda x: (
                ((x[3] * 2.2) / (x[3] + 1.2 * (1 - 0.75 + 0.75 * x[4] / avgdl)))
                * src_boost.get(x[2], 1.0)
                * (1.06 if x[1] > 0 else 1.0)
            ),
            reverse=True,
        )
        # Compact shard key: first 3 chars (keeps every shard tiny, typically 2-40 KB!)
        prefix = term[:3] if len(term) >= 3 else term
        if not re.match(r"^[a-z0-9]{1,3}$", prefix):
            continue
        # Deduplicate keeping best posting per (video_id, start_sec) and cap at 25
        seen = set()
        kept = []
        for p in plist:
            k = (p[0], p[1])
            if k in seen:
                continue
            seen.add(k)
            kept.append(p)
            if len(kept) >= 25:
                break
        shards[prefix][term] = [round(idf, 3), kept]

    # Write shards (minified JSON, prefixed with s_ to avoid Windows reserved names like con.json/aux.json)
    max_shard_kb = 0.0
    total_shard_kb = 0.0
    for prefix, data in sorted(shards.items()):
        p = SHARDS_DIR / f"s_{prefix}.json"
        txt = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        p.write_text(txt, encoding="utf-8")
        kb = len(txt.encode("utf-8")) / 1024
        max_shard_kb = max(max_shard_kb, kb)
        total_shard_kb += kb

    # Write per-video context JSONs
    for v in videos:
        vid = v["id"]
        entries = sorted(vid_chunks.get(vid, []), key=lambda x: x["t"])
        ctx = {
            "id": vid,
            "title": v["title"],
            "url": v["url"],
            "upload_date": v["upload_date"],
            "duration": v["duration"],
            "source_group": v["source_group"],
            "repo_topics": v["repo_topics"][:300],
            "segments": entries[:60],
        }
        (VIDEOS_DIR / f"{vid}.json").write_text(
            json.dumps(ctx, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
        )

    # Write meta.json
    stats = json.loads((ROOT / "data" / "index_stats.json").read_text(encoding="utf-8"))
    meta = {
        "built_at": meta_rows.get("built_at", ""),
        "N": N,
        "avgdl": round(avgdl, 2),
        "total_videos": stats["total_videos"],
        "total_chunks": stats["total_chunks"],
        "videos_with_chapters": stats["videos_with_chapters"],
        "videos_with_transcripts": stats["videos_with_transcripts"],
        "videos_with_faq": stats["videos_with_faq"],
        "oldest_upload_date": stats["oldest_upload_date"],
        "newest_upload_date": stats["newest_upload_date"],
        "shard_count": len(shards),
        "max_shard_kb": round(max_shard_kb, 1),
        "avg_shard_kb": round(total_shard_kb / max(1, len(shards)), 1),
        "total_shards_kb": round(total_shard_kb, 1),
    }
    (DOCS_DIR / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
