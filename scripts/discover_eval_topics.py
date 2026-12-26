"""
Build 24 real TDS student questions grounded in our ACTUAL indexed videos/chapters
(spanning old 2022 lectures, 2024 live sessions, 2025 live sessions, and 2026 workshops)
and benchmark 4 retrieval strategies:
  1. keyword  (exact token + bigram overlap)
  2. bm25     (SQLite FTS5 native BM25)
  3. tfidf    (manual TF-IDF cosine similarity over all chunks)
  4. hybrid   (BM25 + TDS synonym expansion + coverage + bigram + source precision)

First inspects real chapter titles/videos to create an honest, grounded test set
(no fabricated ground truth!).
"""
import json
import math
import pathlib
import re
import sqlite3
import time
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "tds_index.sqlite"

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

SOURCE_WEIGHT = {"transcript": 1.35, "chapter": 1.25, "faq": 0.90, "description": 0.85}


def tokenize(text):
    return [t for t in re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower()).split() if len(t) >= 2 and t not in STOPWORDS]


def expand_terms(q, tokens):
    low = q.lower()
    out = set()
    for g in SYNONYM_GROUPS:
        if any((p in low) if " " in p else (p in tokens) for p in g):
            for p in g:
                for t in tokenize(p):
                    if t not in tokens:
                        out.add(t)
    return list(out)[:14]


def inspect_topics(con):
    queries = [
        "docker", "github actions", "google cloud", "cloud run", "fastapi", "ollama",
        "ngrok", "google auth", "oauth", "openrefine", "nominatim", "bbc weather",
        "beautifulsoup", "parquet", "duckdb", "sqlite", "tabula", "embedding",
        "streamlit", "heroku", "hugging face", "excel", "forecast", "kumu",
        "rawgraphs", "cors", "pydantic", "pytest", "playwright", "git", "bash",
        "dotenv", "mock roe", "json", "xml", "cookies", "prompt", "vercel",
    ]
    print("=== Grounded chapter/video discovery ===")
    for kw in queries:
        rows = con.execute(
            """SELECT c.video_id, c.start_sec, c.source_type, c.heading, v.title, v.upload_date
               FROM chunks c JOIN videos v ON c.video_id = v.id
               WHERE c.source_type = 'chapter' AND lower(c.heading) LIKE ?
               ORDER BY v.upload_date DESC LIMIT 2""",
            (f"%{kw}%",),
        ).fetchall()
        if not rows:
            rows = con.execute(
                """SELECT v.id, 0, 'video', v.title, v.title, v.upload_date
                   FROM videos v WHERE lower(v.title) LIKE ?
                   ORDER BY v.upload_date DESC LIMIT 2""",
                (f"%{kw}%",),
            ).fetchall()
        if rows:
            vid, st, src, head, title, dt = rows[0]
            print(f"  {kw:16s} -> {vid} @{st:5d}s [{dt}] {src:7s} | {head[:50]}  ({title[:40]})")
        else:
            print(f"  {kw:16s} -> NONE")


def main():
    con = sqlite3.connect(DB_PATH)
    inspect_topics(con)


if __name__ == "__main__":
    main()
