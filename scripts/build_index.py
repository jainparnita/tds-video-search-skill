"""
Build normalized chunks + SQLite DB (with FTS5 + BM25) + D1 SQL dump from:
1. data/catalog.json (all official TDS playlists, channel videos/streams, repo links)
2. data/raw_meta/<vid>.json (yt-dlp metadata, exact timestamped chapters, descriptions, tags)
3. data/raw_transcripts/<vid>.json (verbatim timestamped transcripts when available)
4. _research/tds-repo/live-sessions/*.md (official FAQ transcripts per live session)
5. _research/tds-repo/{topics,2025-*,2026-*}/*.md (official topic context linking video IDs)

Produces:
- data/tds_index.sqlite  (local SQLite database for offline evaluation & benchmarks)
- data/d1_seed.sql       (batched SQL statements ready for `wrangler d1 execute`)
- data/index_stats.json  (exact counts for reporting & validation)
"""
import datetime
import json
import pathlib
import re
import sqlite3

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RESEARCH = ROOT / "_research"
TDS_REPO = RESEARCH / "tds-repo"
RAW_META = DATA_DIR / "raw_meta"
RAW_TR = DATA_DIR / "raw_transcripts"
SQLITE_OUT = DATA_DIR / "tds_index.sqlite"
D1_SQL_OUT = DATA_DIR / "d1_seed.sql"
STATS_OUT = DATA_DIR / "index_stats.json"


def clean_text(s: str) -> str:
    if not s:
        return ""
    # Strip markdown image/link syntax keeping readable text
    s = re.sub(r"!\[[^\]]*\]\([^\)]*\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^\)]*\)", r"\1", s)
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"[`*_>#]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_iitm_boilerplate(desc: str) -> str:
    """Remove repetitive IITM BS degree marketing footer from YouTube descriptions."""
    if not desc:
        return ""
    # Keep text before boilerplate or cut known boilerplate paragraphs
    lines = []
    skip_markers = [
        "this video is part of the ug degree programs",
        "iit madras offers 4 flexible",
        "bs in data science and applications (launched",
        "bs in electronic systems",
        "bs in aeronautics",
        "bs in chemistry",
        "apply now",
        "visit our website",
        "follow us on",
        "subscribe to",
        "for more information",
        "learn more:",
        "join us on",
        "telegram",
        "instagram",
        "linkedin",
        "twitter",
        "facebook",
    ]
    for line in desc.splitlines():
        low = line.strip().lower()
        if not low:
            continue
        if any(m in low for m in skip_markers):
            continue
        # Skip timestamp-only lines if already captured as chapters
        if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s*[-–|]?\s*", line.strip()):
            continue
        lines.append(line.strip())
    return clean_text(" ".join(lines))


def parse_faq_md(path: pathlib.Path) -> list[tuple[str, str]]:
    """Extract (question, answer) pairs from official live-sessions/*.md FAQ files."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    # Match **Q1: ...** ... **A1:** ...
    pat = re.compile(
        r"\*\*Q\d+:\s*(.+?)\*\*\s*\*\*A\d+:\*\*\s*(.+?)(?=\n\s*\*\*Q\d+:|\Z)",
        re.S,
    )
    pairs = []
    for m in pat.finditer(txt):
        q = clean_text(m.group(1))
        a = clean_text(m.group(2))
        if q and len(q) >= 8:
            pairs.append((q[:240], a[:700]))
    return pairs


def extract_repo_topics() -> dict[str, list[str]]:
    """Map YouTube video IDs -> list of concise official repo topic titles & headings."""
    mapping: dict[str, list[str]] = {}
    if not TDS_REPO.exists():
        return mapping
    yt_re = re.compile(
        r"(?:youtube\.com/(?:watch\?v=|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})"
    )
    for md in sorted(TDS_REPO.rglob("*.md")):
        if ".git" in md.parts or "live-sessions" in md.parts:
            continue
        rel = str(md.relative_to(TDS_REPO)).replace("\\", "/")
        txt = md.read_text(encoding="utf-8", errors="ignore")
        # Extract first H1 heading as page topic
        h1_m = re.search(r"^#\s+(.+)$", txt, re.M)
        page_title = clean_text(h1_m.group(1)) if h1_m else md.stem.replace("-", " ")
        # Track current section heading per line
        cur_heading = page_title
        for line in txt.splitlines():
            hm = re.match(r"^#{1,3}\s+(.+)$", line)
            if hm:
                cur_heading = clean_text(hm.group(1))
            for vid in yt_re.findall(line):
                label = page_title
                if cur_heading and cur_heading.lower() != page_title.lower():
                    label = f"{page_title} — {cur_heading}"
                if rel.startswith(("2025-", "2026-")):
                    term = rel.split("/")[0]
                    label = f"[{term}] {label}"
                lst = mapping.setdefault(vid, [])
                if label not in lst:
                    lst.append(label)
    return mapping


def chunk_transcript(segments: list[dict], window_sec: int = 45, overlap_sec: int = 10) -> list[dict]:
    """Group fine-grained caption segments into overlapping ~45s searchable chunks."""
    if not segments:
        return []
    chunks = []
    i = 0
    n = len(segments)
    while i < n:
        start = float(segments[i]["start"])
        texts = []
        end = start
        j = i
        while j < n:
            seg = segments[j]
            s_start = float(seg["start"])
            s_end = s_start + float(seg.get("duration") or 2.0)
            if texts and (s_end - start) > window_sec:
                break
            texts.append(clean_text(seg["text"]))
            end = max(end, s_end)
            j += 1
        combined = clean_text(" ".join(texts))
        if combined:
            chunks.append({
                "start_sec": int(start),
                "end_sec": max(int(end), int(start) + 1),
                "text": combined[:1200],
            })
        if j >= n:
            break
        # Step forward leaving ~overlap_sec overlap
        target = max(start + 1.0, end - overlap_sec)
        next_i = i + 1
        while next_i < j and float(segments[next_i]["start"]) < target:
            next_i += 1
        i = next_i
    return chunks


def sql_escape(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val).replace("'", "''")
    return f"'{s}'"


def classify_source(sources: list[str], title: str) -> str:
    if "course_66" in sources or "course_17" in sources:
        return "course_lecture"
    if "live_pl" in sources or "playlist_tsv" in sources:
        return "live_session"
    t = title.lower()
    if "session" in t or "workshop" in t or "roe" in t or "project" in t or "office hour" in t:
        return "live_session"
    if "channel_streams" in sources:
        return "stream"
    if "channel_videos" in sources:
        return "channel_video"
    return "repo_curated"


def main():
    catalog = json.loads((DATA_DIR / "catalog.json").read_text(encoding="utf-8"))
    repo_topics_map = extract_repo_topics()

    # Map video_id -> official FAQ markdown file
    faq_files = {}
    ls_dir = TDS_REPO / "live-sessions"
    if ls_dir.exists():
        for p in ls_dir.glob("*-*.md"):
            # Filenames are YYYYMMDD-<11-char-vid>.md
            parts = p.stem.split("-", 1)
            if len(parts) == 2 and len(parts[1]) == 11:
                faq_files[parts[1]] = p

    # Filter to official videos (exclude repo_curated unless raw_meta exists)
    videos_out = []
    chunks_out = []
    source_type_counts = {}
    dates = []
    skipped_no_meta = 0
    videos_with_chapters = 0
    videos_with_transcripts = 0
    videos_with_faq = 0

    for entry in catalog:
        vid = entry["id"]
        sources = entry.get("sources") or []
        meta_path = RAW_META / f"{vid}.json"
        if not meta_path.exists():
            if all(s == "repo_curated" for s in sources):
                continue
            skipped_no_meta += 1
            meta = {}
        else:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("error"):
                # Still keep catalog entry if it has a title or FAQ
                if not entry.get("title") and vid not in faq_files:
                    skipped_no_meta += 1
                    continue
                meta = {}

        title = (meta.get("title") or entry.get("title") or "").strip()
        if not title:
            continue
        url = f"https://www.youtube.com/watch?v={vid}"
        channel = (meta.get("channel") or "").strip()
        upload_date = (meta.get("upload_date") or "").strip()
        duration = float(meta.get("duration") or entry.get("duration") or 0.0)
        source_group = classify_source(sources, title)
        repo_topics_list = repo_topics_map.get(vid, [])
        repo_topics_str = " | ".join(repo_topics_list)[:800]

        if upload_date and len(upload_date) == 8:
            dates.append(upload_date)

        # 1. Verbatim transcript chunks (highest precision!)
        tr_path = RAW_TR / f"{vid}.json"
        has_tr = 0
        if tr_path.exists():
            tr_data = json.loads(tr_path.read_text(encoding="utf-8"))
            tr_chunks = chunk_transcript(tr_data.get("segments") or [])
            if tr_chunks:
                has_tr = 1
                videos_with_transcripts += 1
                for tc in tr_chunks:
                    chunks_out.append({
                        "video_id": vid,
                        "start_sec": tc["start_sec"],
                        "end_sec": tc["end_sec"],
                        "source_type": "transcript",
                        "heading": "",
                        "text": tc["text"],
                        "video_title": title,
                        "repo_topics": repo_topics_str,
                    })
                    source_type_counts["transcript"] = source_type_counts.get("transcript", 0) + 1

        # 2. Exact YouTube Chapters (exact start_time & end_time!)
        chapters = meta.get("chapters") or []
        has_ch = 0
        if chapters:
            clean_chapters = [
                c for c in chapters
                if c.get("title") and "untitled chapter" not in c["title"].lower()
            ]
            if clean_chapters:
                has_ch = 1
                videos_with_chapters += 1
                for idx, ch in enumerate(clean_chapters):
                    ch_title = clean_text(ch["title"])
                    start_s = int(float(ch["start_time"]))
                    end_s = int(float(ch["end_time"]))
                    if end_s <= start_s:
                        end_s = int(duration) if duration > start_s else start_s + 60
                    # Include neighbor chapter titles subtly for transition context
                    ctx_parts = [ch_title]
                    if idx > 0:
                        ctx_parts.append("Previous: " + clean_text(clean_chapters[idx - 1]["title"]))
                    if idx + 1 < len(clean_chapters):
                        ctx_parts.append("Next: " + clean_text(clean_chapters[idx + 1]["title"]))
                    chunks_out.append({
                        "video_id": vid,
                        "start_sec": start_s,
                        "end_sec": end_s,
                        "source_type": "chapter",
                        "heading": ch_title,
                        "text": " | ".join(ctx_parts)[:900],
                        "video_title": title,
                        "repo_topics": repo_topics_str,
                    })
                    source_type_counts["chapter"] = source_type_counts.get("chapter", 0) + 1

        # 3. Official live-sessions/*.md FAQ pairs (rich Q&A text for topic recall!)
        has_faq = 0
        if vid in faq_files:
            pairs = parse_faq_md(faq_files[vid])
            if pairs:
                has_faq = 1
                videos_with_faq += 1
                # Group 2 Q&As per chunk to keep D1 compact while preserving precision
                for i in range(0, len(pairs), 2):
                    batch = pairs[i:i + 2]
                    heading = " / ".join(q for q, _ in batch)[:260]
                    body = " ".join(f"Q: {q} A: {a}" for q, a in batch)[:1100]
                    chunks_out.append({
                        "video_id": vid,
                        "start_sec": 0,
                        "end_sec": int(duration) if duration > 0 else 0,
                        "source_type": "faq",
                        "heading": heading,
                        "text": body,
                        "video_title": title,
                        "repo_topics": repo_topics_str,
                    })
                    source_type_counts["faq"] = source_type_counts.get("faq", 0) + 1

        # 4. Cleaned video description + tags + repo topics (ensures every video is searchable)
        cleaned_desc = strip_iitm_boilerplate(meta.get("description") or "")
        tags_str = clean_text(" ".join(meta.get("tags") or []))
        desc_parts = [p for p in [title, cleaned_desc, f"Tags: {tags_str}" if tags_str else "", repo_topics_str] if p]
        if desc_parts:
            chunks_out.append({
                "video_id": vid,
                "start_sec": 0,
                "end_sec": int(duration) if duration > 0 else 0,
                "source_type": "description",
                "heading": title,
                "text": " | ".join(desc_parts)[:1100],
                "video_title": title,
                "repo_topics": repo_topics_str,
            })
            source_type_counts["description"] = source_type_counts.get("description", 0) + 1

        videos_out.append({
            "id": vid,
            "title": title,
            "url": url,
            "channel": channel,
            "upload_date": upload_date,
            "duration": round(duration, 1),
            "source_group": source_group,
            "has_transcript": has_tr,
            "has_chapters": has_ch,
            "has_faq": has_faq,
            "repo_topics": repo_topics_str,
        })

    # Write local SQLite DB
    if SQLITE_OUT.exists():
        SQLITE_OUT.unlink()
    schema_sql = (ROOT / "schema.sql").read_text(encoding="utf-8")
    con = sqlite3.connect(SQLITE_OUT)
    con.executescript(schema_sql)

    built_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    con.execute("INSERT INTO meta (key, value) VALUES (?, ?)", ("built_at", built_at))
    con.execute("INSERT INTO meta (key, value) VALUES (?, ?)", ("video_count", str(len(videos_out))))
    con.execute("INSERT INTO meta (key, value) VALUES (?, ?)", ("chunk_count", str(len(chunks_out))))

    con.executemany(
        """INSERT INTO videos (id, title, url, channel, upload_date, duration, source_group,
           has_transcript, has_chapters, has_faq, repo_topics)
           VALUES (:id, :title, :url, :channel, :upload_date, :duration, :source_group,
           :has_transcript, :has_chapters, :has_faq, :repo_topics)""",
        videos_out,
    )
    con.executemany(
        """INSERT INTO chunks (video_id, start_sec, end_sec, source_type, heading, text, video_title, repo_topics)
           VALUES (:video_id, :start_sec, :end_sec, :source_type, :heading, :text, :video_title, :repo_topics)""",
        chunks_out,
    )
    con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    con.commit()
    con.close()

    # Write D1 SQL dump (individual INSERTs — safe for wrangler d1 execute)
    lines = [schema_sql.strip(), ""]
    lines.append(f"INSERT INTO meta (key, value) VALUES ('built_at', {sql_escape(built_at)});")
    lines.append(f"INSERT INTO meta (key, value) VALUES ('video_count', {sql_escape(str(len(videos_out)))});")
    lines.append(f"INSERT INTO meta (key, value) VALUES ('chunk_count', {sql_escape(str(len(chunks_out)))});")
    for v in videos_out:
        lines.append(
            "INSERT INTO videos (id, title, url, channel, upload_date, duration, source_group, "
            "has_transcript, has_chapters, has_faq, repo_topics) VALUES ("
            f"{sql_escape(v['id'])}, {sql_escape(v['title'])}, {sql_escape(v['url'])}, "
            f"{sql_escape(v['channel'])}, {sql_escape(v['upload_date'])}, {v['duration']}, "
            f"{sql_escape(v['source_group'])}, {v['has_transcript']}, {v['has_chapters']}, "
            f"{v['has_faq']}, {sql_escape(v['repo_topics'])});"
        )
    for c in chunks_out:
        lines.append(
            "INSERT INTO chunks (video_id, start_sec, end_sec, source_type, heading, text, video_title, repo_topics) VALUES ("
            f"{sql_escape(c['video_id'])}, {c['start_sec']}, {c['end_sec']}, "
            f"{sql_escape(c['source_type'])}, {sql_escape(c['heading'])}, {sql_escape(c['text'])}, "
            f"{sql_escape(c['video_title'])}, {sql_escape(c['repo_topics'])});"
        )
    lines.append("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild');")
    D1_SQL_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Group counts
    group_counts = {}
    for v in videos_out:
        g = v["source_group"]
        group_counts[g] = group_counts.get(g, 0) + 1

    stats = {
        "built_at": built_at,
        "total_videos": len(videos_out),
        "total_chunks": len(chunks_out),
        "videos_with_chapters": videos_with_chapters,
        "videos_with_transcripts": videos_with_transcripts,
        "videos_with_faq": videos_with_faq,
        "skipped_no_meta": skipped_no_meta,
        "oldest_upload_date": min(dates) if dates else "",
        "newest_upload_date": max(dates) if dates else "",
        "source_group_counts": group_counts,
        "chunk_type_counts": source_type_counts,
        "sqlite_size_kb": round(SQLITE_OUT.stat().st_size / 1024, 1),
        "d1_sql_size_kb": round(D1_SQL_OUT.stat().st_size / 1024, 1),
    }
    STATS_OUT.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
