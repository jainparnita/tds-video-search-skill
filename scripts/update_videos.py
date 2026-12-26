"""
Incremental updater for the TDS Video Timestamp Search index.

Steps:
1. Pull latest official `sanand0/tools-in-data-science-public` commits (if cloned).
2. Re-list all official YouTube playlists and @se-lr5ff channel videos/streams via yt-dlp.
3. Add only NEW video IDs to data/catalog.json.
4. Fetch metadata + chapters (+ optional transcripts when not rate-limited) ONLY for new/missing videos.
5. Rebuild data/tds_index.sqlite and data/d1_seed.sql.
6. Optionally push updated D1 SQL to Cloudflare with `--deploy-d1`.

Usage:
  python scripts/update_videos.py
  python scripts/update_videos.py --transcripts --deploy-d1
"""
import argparse
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RESEARCH = ROOT / "_research"
TDS_REPO = RESEARCH / "tds-repo"

PLAYLIST_SOURCES = {
    "channel_videos": "https://www.youtube.com/@se-lr5ff/videos",
    "channel_streams": "https://www.youtube.com/@se-lr5ff/streams",
    "course_66": "https://www.youtube.com/playlist?list=PLZ2ps__7DhBZJ2q_hd8ZbDRgOJlB0CZLw",
    "live_pl": "https://www.youtube.com/playlist?list=PL_h5u1jMeBCl1BquBhgunA4t08XAxsA-C",
    "course_17": "https://www.youtube.com/playlist?list=PLZ2ps__7DhBZEOxUBCkv61WHOu8m7ObpE",
}


def run_cmd(cmd, cwd=None, timeout=180):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transcripts", action="store_true", help="Attempt caption download for new/missing videos")
    parser.add_argument("--deploy-d1", action="store_true", help="Upload rebuilt d1_seed.sql to Cloudflare D1")
    parser.add_argument("--d1-name", default="tds-video-search", help="D1 database name")
    args = parser.parse_args()

    # 1. Update TDS repo snapshot if present
    if (TDS_REPO / ".git").exists():
        print("[1/5] Pulling latest sanand0/tools-in-data-science-public...")
        r = run_cmd(["git", "pull", "--ff-only"], cwd=TDS_REPO, timeout=60)
        print(" ", r.stdout.strip() or r.stderr.strip())
    else:
        print("[1/5] Cloning sanand0/tools-in-data-science-public...")
        RESEARCH.mkdir(parents=True, exist_ok=True)
        run_cmd(["git", "clone", "--depth", "1", "https://github.com/sanand0/tools-in-data-science-public.git", str(TDS_REPO)], timeout=120)

    # 2. Refresh official YouTube playlists & channel tabs
    print("[2/5] Listing official YouTube playlists & @se-lr5ff channel...")
    RESEARCH.mkdir(parents=True, exist_ok=True)
    for name, url in PLAYLIST_SOURCES.items():
        r = run_cmd(["yt-dlp", "--flat-playlist", "--dump-single-json", "--no-warnings", url], timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            d = json.loads(r.stdout)
            entries = d.get("entries") or []
            (RESEARCH / f"yt_{name}.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
            print(f"  {name}: {len(entries)} entries")
        else:
            print(f"  {name}: FAILED ({r.stderr[:120]})")

    # 3. Rebuild merged catalog (keeps track of newly discovered IDs)
    print("[3/5] Merging catalog...")
    prev_ids = set()
    cat_path = DATA_DIR / "catalog.json"
    if cat_path.exists():
        prev_ids = {v["id"] for v in json.loads(cat_path.read_text(encoding="utf-8"))}
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_catalog.py")], check=True)
    cur_ids = {v["id"] for v in json.loads(cat_path.read_text(encoding="utf-8"))}
    print(f"  New video IDs discovered: {len(cur_ids - prev_ids)}")

    # 4. Collect metadata/chapters (+ optional transcripts) ONLY for uncached videos
    print("[4/5] Fetching metadata/chapters for new/uncached videos...")
    collect_cmd = [sys.executable, str(ROOT / "scripts" / "collect_transcripts.py"), "--only-official", "--workers", "6"]
    if args.transcripts:
        collect_cmd.append("--transcripts")
    subprocess.run(collect_cmd, check=True)

    # 5. Rebuild SQLite FTS5 & D1 SQL dump
    print("[5/5] Rebuilding SQLite + D1 index...")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_index.py")], check=True)

    if args.deploy_d1:
        print(f"Deploying d1_seed.sql to Cloudflare D1 ({args.d1_name})...")
        subprocess.run(
            ["npx", "wrangler", "d1", "execute", args.d1_name, "--remote", "--file", str(DATA_DIR / "d1_seed.sql")],
            cwd=ROOT,
            check=True,
            shell=(sys.platform == "win32"),
        )
        print("D1 update complete!")


if __name__ == "__main__":
    main()
