import json
import pathlib
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = pathlib.Path(r"C:\Users\Parnita Jain\tds-video-search")
RESEARCH = ROOT / "_research"

# 1. Merge ALL official TDS video sources (no external third-party videos unless we mark them)
sources_order = ["course_66", "course_17", "live_pl", "channel_videos", "channel_streams"]
catalog = {}

for src in sources_order:
    path = RESEARCH / f"yt_{src}.json"
    if not path.exists():
        continue
    entries = json.loads(path.read_text(encoding="utf-8"))
    for e in entries:
        vid = e.get("id")
        if not vid or len(vid) != 11:
            continue
        rec = catalog.setdefault(vid, {
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": e.get("title") or "",
            "duration": e.get("duration"),
            "sources": [],
            "repo_files": [],
        })
        if not rec["title"] and e.get("title"):
            rec["title"] = e["title"]
        if not rec["duration"] and e.get("duration"):
            rec["duration"] = e["duration"]
        if src not in rec["sources"]:
            rec["sources"].append(src)

# Attach repo file references & FAQ metadata
repo_links = json.loads((RESEARCH / "repo_yt_links.json").read_text(encoding="utf-8"))
for vid, info in repo_links["videos"].items():
    if vid in catalog:
        catalog[vid]["repo_files"] = info["files"]

# Attach live-sessions/playlist.tsv entries too (some older/unlisted live sessions!)
tsv = RESEARCH / "tds-repo" / "live-sessions" / "playlist.tsv"
if tsv.exists():
    for line in tsv.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 2 or len(parts[0]) != 11:
            continue
        vid = parts[0]
        title = parts[1].strip()
        dur = None
        if len(parts) == 3:
            try:
                dur = float(parts[2])
            except ValueError:
                pass
        rec = catalog.setdefault(vid, {
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "duration": dur,
            "sources": [],
            "repo_files": [],
        })
        if "playlist_tsv" not in rec["sources"]:
            rec["sources"].append("playlist_tsv")
        if not rec["title"] and title:
            rec["title"] = title
        if not rec["duration"] and dur:
            rec["duration"] = dur

# Also add curated repo videos from 2025/2026 term docs & topics (mark source="repo_curated")
repo_curated_count = 0
for vid, info in repo_links["videos"].items():
    if vid in catalog:
        continue
    files = info["files"]
    # Skip pure archive external links; include live-sessions/*.md and 2025/2026/topics
    if any(f.startswith(("live-sessions", "2025-", "2026-")) for f in files):
        catalog[vid] = {
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": "",
            "duration": None,
            "sources": ["repo_curated"],
            "repo_files": files,
        }
        repo_curated_count += 1

print(f"Total merged catalog videos: {len(catalog)} (repo_curated added: {repo_curated_count})")

# Probe metadata (title, duration, upload_date, channel, chapters, description) for a 12-video sample first if --sample
import sys
if "--sample" in sys.argv:
    samples = [
        "wxU5evDz3gI", "f0PZ-pphAXE", "IafLrvnamAw", "GY5l_5RpVZM",
        "iE9xBNz1Xco", "g0WRBXuZs8o", "xy8bfmU2d2s", "JXiJVWisKns",
        "iMLGnriiecc", "0x5WK-Haz7Y", "Gf85Cw2hwEU", "3OdReZsvi2w",
    ]
    for vid in samples:
        r = subprocess.run(
            ["yt-dlp", "--dump-single-json", "--no-warnings", "--skip-download",
             f"https://www.youtube.com/watch?v={vid}"],
            capture_output=True, text=True, timeout=30
        )
        if r.returncode == 0:
            d = json.loads(r.stdout)
            ch = d.get("chapters") or []
            print(
                f"{vid} dur={str(d.get('duration')):6s} date={d.get('upload_date')} "
                f"ch={len(ch):2d} man_en={bool([k for k in (d.get('subtitles') or {}) if k.startswith('en')])} "
                f"auto_en={bool([k for k in (d.get('automatic_captions') or {}) if k.startswith('en')])} "
                f"title={d.get('title','')[:55]}"
            )
            if ch:
                print(f"   ch[0]={ch[0]['start_time']}s {ch[0]['title'][:45]}  ...  ch[-1]={ch[-1]['start_time']}s {ch[-1]['title'][:45]}")
        else:
            print(f"{vid} ERR {r.stderr[:120]}")
else:
    data_dir = ROOT / "data"
    data_dir.mkdir(exist_ok=True)
    out_path = data_dir / "catalog.json"
    out_path.write_text(json.dumps(list(catalog.values()), indent=2), encoding="utf-8")
    print(f"Saved catalog to {out_path}")
