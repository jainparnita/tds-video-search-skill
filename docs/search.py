#!/usr/bin/env python3
"""
Lightweight stdlib-only hybrid BM25 search client for the sharded TDS Video index.
Fetches ONLY the 3-char prefix shards matching query terms (typically 15-80 KB total).
Never downloads the full dataset.

Usage:
  python3 search.py "docker fastapi" --k 5
  python3 search.py --context L3JAqlep7E8 --t 703
"""
import argparse
import json
import math
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict

BASE_URL = "https://jainparnita.github.io/tds-video-search-skill"
UA = {"User-Agent": "tds-video-search-skill/1.0"}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "get", "how", "i", "in", "is", "it", "me", "my", "of", "on", "or",
    "show", "some", "tell", "that", "the", "their", "they", "this", "to", "use",
    "using", "video", "videos", "was", "we", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your", "lecture", "lectures",
    "session", "sessions", "tds", "explain", "explained", "talk", "discuss",
    "discussed", "cover", "covered", "tutorial", "find", "about", "into",
}

SYNONYM_GROUPS = [
    ["gcp", "google cloud", "google cloud platform", "cloud run", "app engine", "cloud deployment", "flask", "hosting"],
    ["deploy", "deployment", "hosting", "host", "publish", "production", "render", "vercel", "heroku", "netlify", "huggingface", "hugging face", "cloud run", "railway", "cloudflare", "github pages", "ngrok"],
    ["llm", "large language model", "openai", "gpt", "gemini", "ollama", "llama", "local llm", "ai proxy", "openrouter", "anthropic", "claude"],
    ["scrape", "scraping", "web scraping", "scraper", "beautifulsoup", "bs4", "selenium", "playwright", "crawl", "html", "css selector", "xpath", "urllib", "requests", "cookies"],
    ["regex", "regular expression", "regexp", "pattern matching"],
    ["embedding", "embeddings", "vector", "vector embedding", "semantic search", "cosine similarity", "similarity", "rag", "chroma", "chromadb", "faiss"],
    ["docker", "container", "dockerfile", "containerize", "docker compose", "podman", "image"],
    ["github actions", "ci", "cd", "cicd", "workflow", "yaml", "automation", "cron", "action"],
    ["fastapi", "api", "uvicorn", "endpoint", "pydantic", "rest api", "backend", "server"],
    ["excel", "spreadsheet", "google sheets", "sheets", "formula", "pivot", "forecast", "ets", "slope", "regression", "lookup"],
    ["sql", "sqlite", "duckdb", "postgres", "postgresql", "database", "query", "parquet", "sql join"],
    ["git", "github", "commit", "branch", "push", "pull request", "repo", "repository", "version control", "codespaces"],
    ["pdf", "tabula", "pdfplumber", "ocr", "tesseract", "markdown", "extract pdf", "scrape pdf"],
    ["auth", "authentication", "oauth", "google auth", "google oauth", "jwt", "token", "api key", "cookie", "env", "dotenv", "environment variable", "secret"],
    ["viz", "visualization", "visualise", "visualize", "chart", "graph", "plot", "dashboard", "matplotlib", "seaborn", "plotly", "rawgraphs", "tableau", "powerpoint", "google charts", "data studio", "looker", "kumu", "flourish"],
    ["geo", "geospatial", "map", "maps", "latitude", "longitude", "nominatim", "openstreetmap", "geojson", "shapefile", "haversine", "distance"],
    ["pandas", "dataframe", "csv", "parquet", "data cleaning", "openrefine", "open refine", "wrangling", "transform"],
    ["json", "jq", "xml", "parsing", "parse", "nested json"],
    ["bash", "linux", "shell", "cli", "command line", "terminal", "curl", "grep", "awk", "sed", "jq", "wsl"],
    ["uv", "pip", "venv", "virtual environment", "pyproject", "pypi", "python package"],
    ["roe", "remote online exam", "mock roe", "mock", "survival"],
    ["prompt", "prompt engineering", "system prompt", "few shot", "structured output", "json schema", "function calling", "tool calling"],
    ["mcp", "model context protocol", "agent", "agents", "swarm", "codex", "cursor", "copilot"],
    ["cors", "cross origin", "middleware", "headers", "http"],
    ["streamlit", "gradio", "web app", "frontend"],
    ["network", "networkx", "graph analysis", "centrality", "pagerank"],
    ["audio", "transcript", "whisper", "subtitle", "subtitles", "speech", "yt-dlp", "ffmpeg"],
    ["image", "pil", "pillow", "vision", "multimodal", "ocr", "compress", "webp", "resize"],
    ["logging", "testing", "pytest", "debug", "debugging", "unit test"],
    ["cloudflare", "worker", "workers", "wrangler", "d1", "durable object", "kv", "pages"],
]

SOURCE_NAME = {"t": "transcript", "c": "chapter", "f": "faq", "d": "description"}
SOURCE_WEIGHT = {"t": 1.35, "c": 1.25, "f": 0.90, "d": 0.85}


def stem(tok):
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


def tokenize(text):
    raw = re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower()).split()
    return [t for t in raw if len(t) >= 2 and t not in STOPWORDS]


def expand_terms(q, tokens):
    low = q.lower()
    exp = set()
    for g in SYNONYM_GROUPS:
        if any((p in low) if " " in p else (p in tokens) for p in g):
            for p in g:
                for t in tokenize(p):
                    if t not in tokens:
                        exp.add(t)
    return list(exp)[:8]


def fetch_json(url, timeout=12):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")), len(raw)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
        return None, 0


def fmt_ts(sec):
    s = max(0, int(sec))
    h, r = divmod(s, 3600)
    m, r = divmod(r, 60)
    return f"{h}:{m:02d}:{r:02d}" if h else f"{m}:{r:02d}"


def search(query, base_url=BASE_URL, k=5):
    meta, bytes_used = fetch_json(f"{base_url}/meta.json")
    avgdl = (meta or {}).get("avgdl", 60.0)
    orig = list(dict.fromkeys(tokenize(query)))
    if not orig:
        return {"query": query, "count": 0, "bytes_fetched": bytes_used, "results": []}

    exp = expand_terms(query, orig)
    all_terms = [(t, 1.0) for t in orig] + [(t, 0.35) for t in exp]

    # Collect unique 3-char shard prefixes (cap at 10 shards so transfer stays tiny!)
    prefixes = []
    seen_p = set()
    for t, _ in all_terms:
        for cand in (t, stem(t)):
            p = cand[:3] if len(cand) >= 3 else cand
            if re.match(r"^[a-z0-9]{1,3}$", p) and p not in seen_p:
                seen_p.add(p)
                prefixes.append(p)
        if len(prefixes) >= 10:
            break

    shard_cache = {}
    for p in prefixes:
        data, b = fetch_json(f"{base_url}/shards/s_{p}.json")
        bytes_used += b
        if data:
            shard_cache[p] = data

    # Score candidate chunks with BM25 + field coverage + bigram + source precision
    bigrams = [f"{orig[i]} {orig[i+1]}" for i in range(len(orig) - 1)]
    scores = defaultdict(float)
    meta_map = {}
    matched_orig = defaultdict(set)

    for term, weight in all_terms:
        forms = list(dict.fromkeys([term, stem(term)]))
        seen_chunk_for_term = set()
        for form in forms:
            p = form[:3] if len(form) >= 3 else form
            entry = (shard_cache.get(p) or {}).get(form)
            if not entry:
                continue
            idf, plist = entry
            for vid, st_sec, sc, w_tf, dl, h_short, t_short in plist:
                ck = (vid, st_sec)
                if ck in seen_chunk_for_term:
                    continue
                seen_chunk_for_term.add(ck)
                bm25 = idf * (w_tf * 2.2) / (w_tf + 1.2 * (1 - 0.75 + 0.75 * dl / avgdl))
                scores[ck] += weight * bm25
                if ck not in meta_map:
                    meta_map[ck] = (vid, st_sec, sc, h_short, t_short)
                if weight == 1.0:
                    matched_orig[ck].add(term)

    ranked = []
    for ck, base_s in scores.items():
        vid, st_sec, sc, h_short, t_short = meta_map[ck]
        hhay = h_short.lower()
        thay = t_short.lower()
        cov = len(matched_orig[ck]) / len(orig)
        head_hits = sum(1 for t in orig if t in hhay or stem(t) in hhay)
        title_hits = sum(1 for t in orig if t in thay or stem(t) in thay)
        bg_bonus = sum(3.0 if b in hhay else (2.0 if b in thay else 0.0) for b in bigrams)
        total = (base_s * (0.7 + 0.7 * cov) + head_hits * 2.2 + title_hits * 0.9 + bg_bonus) * SOURCE_WEIGHT.get(sc, 1.0)
        if head_hits > 0 and sc in ("t", "c"):
            total *= 1.12
        elif sc == "d":
            total *= 0.90
        ranked.append((total, vid, st_sec, sc, h_short, t_short))

    ranked.sort(key=lambda x: x[0], reverse=True)
    seen_vids = set()
    results = []
    for total, vid, st_sec, sc, h_short, t_short in ranked:
        if vid in seen_vids:
            continue
        seen_vids.add(vid)
        results.append({
            "video_id": vid,
            "title": t_short,
            "url": f"https://www.youtube.com/watch?v={vid}&t={st_sec}s",
            "start_sec": st_sec,
            "timestamp_label": fmt_ts(st_sec),
            "source_type": SOURCE_NAME.get(sc, "description"),
            "match_title": h_short or t_short,
            "score": round(total, 2),
        })
        if len(results) >= k:
            break

    return {
        "query": query,
        "expanded_terms": exp,
        "shards_fetched": len(prefixes),
        "bytes_fetched": bytes_used,
        "count": len(results),
        "results": results,
    }


def context(vid, t=0, base_url=BASE_URL):
    data, b = fetch_json(f"{base_url}/videos/{vid}.json")
    if not data:
        return {"error": "video not found", "video_id": vid}
    segs = sorted(data.get("segments") or [], key=lambda s: abs(s["t"] - t))[:6]
    return {
        "video_id": vid,
        "title": data["title"],
        "url": f"https://www.youtube.com/watch?v={vid}&t={max(0, t)}s",
        "upload_date": data.get("upload_date", ""),
        "duration": data.get("duration", 0),
        "bytes_fetched": b,
        "nearby": [
            {"start_sec": s["t"], "timestamp_label": fmt_ts(s["t"]), "source_type": SOURCE_NAME.get(s["s"], "chapter"), "heading": s["h"]}
            for s in segs
        ],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="?", default="")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--context", dest="ctx_vid", default="")
    ap.add_argument("--t", type=int, default=0)
    ap.add_argument("--base-url", default=BASE_URL)
    args = ap.parse_args()

    if args.ctx_vid:
        print(json.dumps(context(args.ctx_vid, args.t, args.base_url), ensure_ascii=False))
    elif args.query:
        print(json.dumps(search(args.query, args.base_url, args.k), ensure_ascii=False))
    else:
        ap.error("Provide a query or --context VIDEO_ID")


if __name__ == "__main__":
    main()
