"""
Collect metadata, exact YouTube chapters, descriptions, and (when not rate-limited)
English transcripts for all eligible TDS videos.

Never downloads video or audio files. Stores incremental progress in data/videos_raw.jsonl
so interrupted runs resume cleanly and new videos can be added incrementally.
"""
import argparse
import json
import pathlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CATALOG_PATH = DATA_DIR / "catalog.json"
RAW_DIR = DATA_DIR / "raw_meta"
TRANSCRIPT_DIR = DATA_DIR / "raw_transcripts"


def fetch_video_meta(vid: str, timeout: int = 40) -> dict:
    out_file = RAW_DIR / f"{vid}.json"
    if out_file.exists():
        try:
            existing = json.loads(out_file.read_text(encoding="utf-8"))
            if existing.get("id") == vid and not existing.get("error"):
                return {"id": vid, "status": "cached", "chapters": len(existing.get("chapters") or [])}
        except Exception:
            pass

    cmd = [
        "yt-dlp",
        "--dump-single-json",
        "--no-warnings",
        "--skip-download",
        "--no-playlist",
        f"https://www.youtube.com/watch?v={vid}",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        rec = {"id": vid, "error": "timeout"}
        out_file.write_text(json.dumps(rec), encoding="utf-8")
        return {"id": vid, "status": "timeout", "chapters": 0}

    if r.returncode != 0 or not r.stdout.strip():
        err = (r.stderr or "unknown error").strip()[:300]
        rec = {"id": vid, "error": err}
        out_file.write_text(json.dumps(rec), encoding="utf-8")
        return {"id": vid, "status": "error", "error": err, "chapters": 0}

    try:
        d = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        rec = {"id": vid, "error": f"json_error: {e}"}
        out_file.write_text(json.dumps(rec), encoding="utf-8")
        return {"id": vid, "status": "error", "chapters": 0}

    chapters = []
    for ch in d.get("chapters") or []:
        title = (ch.get("title") or "").strip()
        if title:
            chapters.append({
                "title": title,
                "start_time": float(ch.get("start_time") or 0.0),
                "end_time": float(ch.get("end_time") or (d.get("duration") or 0.0)),
            })

    manual_en = sorted(k for k in (d.get("subtitles") or {}).keys() if k.startswith("en"))
    auto_en = sorted(k for k in (d.get("automatic_captions") or {}).keys() if k.startswith("en"))

    rec = {
        "id": vid,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "title": (d.get("title") or "").strip(),
        "channel": (d.get("channel") or d.get("uploader") or "").strip(),
        "channel_id": (d.get("channel_id") or "").strip(),
        "upload_date": d.get("upload_date") or "",
        "duration": float(d.get("duration") or 0.0),
        "description": (d.get("description") or "").strip(),
        "tags": d.get("tags") or [],
        "categories": d.get("categories") or [],
        "chapters": chapters,
        "has_manual_en": bool(manual_en),
        "manual_en_langs": manual_en,
        "has_auto_en": bool(auto_en),
        "auto_en_langs": auto_en,
        "availability": d.get("availability") or "public",
    }
    out_file.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"id": vid, "status": "ok", "chapters": len(chapters)}


def fetch_transcript_one(vid: str) -> dict:
    """Attempt to fetch English transcript segments via youtube-transcript-api."""
    from youtube_transcript_api import YouTubeTranscriptApi
    out_file = TRANSCRIPT_DIR / f"{vid}.json"
    if out_file.exists():
        return {"id": vid, "status": "cached"}
    api = YouTubeTranscriptApi()
    try:
        fetched = api.fetch(vid, languages=["en", "en-IN", "en-US", "en-GB", "en-orig"])
        segs = [
            {
                "start": round(float(s.start), 2),
                "duration": round(float(s.duration), 2),
                "text": (s.text or "").strip(),
            }
            for s in fetched
            if (s.text or "").strip()
        ]
        out_file.write_text(json.dumps({"id": vid, "source": "youtube-transcript-api", "segments": segs}, ensure_ascii=False), encoding="utf-8")
        return {"id": vid, "status": "ok", "segments": len(segs)}
    except Exception as e:
        return {"id": vid, "status": "error", "error": f"{type(e).__name__}: {str(e)[:120]}"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--only-official", action="store_true", help="Exclude repo_curated external videos")
    parser.add_argument("--transcripts", action="store_true", help="Also attempt youtube-transcript-api captions")
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if args.only_official:
        catalog = [v for v in catalog if any(s != "repo_curated" for s in v.get("sources", []))]
    if args.limit > 0:
        catalog = catalog[:args.limit]

    print(f"Collecting metadata + chapters for {len(catalog)} videos with {args.workers} workers...")
    t0 = time.time()
    stats = {"ok": 0, "cached": 0, "error": 0, "timeout": 0, "with_chapters": 0, "total_chapters": 0}
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_video_meta, v["id"]): v["id"] for v in catalog}
        for f in as_completed(futs):
            res = f.result()
            done += 1
            st = res["status"]
            stats[st] = stats.get(st, 0) + 1
            if res.get("chapters", 0) > 0:
                stats["with_chapters"] += 1
                stats["total_chapters"] += res["chapters"]
            if done % 25 == 0 or done == len(catalog):
                elapsed = time.time() - t0
                print(
                    f"  [{done}/{len(catalog)}] ({elapsed:.1f}s) "
                    f"ok={stats['ok']} cached={stats['cached']} err={stats['error']} "
                    f"to={stats['timeout']} with_ch={stats['with_chapters']} total_ch={stats['total_chapters']}",
                    flush=True,
                )

    print("Metadata collection complete:", stats)

    if args.transcripts:
        print("Attempting caption download via youtube-transcript-api (stops early on IpBlocked/429)...")
        blocked_streak = 0
        tr_ok = 0
        tr_err = 0
        for v in catalog:
            res = fetch_transcript_one(v["id"])
            if res["status"] in ("ok", "cached"):
                tr_ok += 1
                blocked_streak = 0
            else:
                tr_err += 1
                if "IpBlocked" in res.get("error", "") or "429" in res.get("error", "") or "RequestBlocked" in res.get("error", ""):
                    blocked_streak += 1
                    if blocked_streak >= 3:
                        print(f"Stopping transcript fetch after {blocked_streak} consecutive rate-limit/IpBlocked responses: {res['error']}")
                        break
            time.sleep(0.5)
        print(f"Transcript attempt summary: ok={tr_ok}, err={tr_err}")


if __name__ == "__main__":
    main()
