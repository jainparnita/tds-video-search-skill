"""
Phase 5 & 6 Retrieval Benchmark + 24-Question TDS Evaluation Set.

Compares 4 retrieval strategies on the REAL 318-video / 4,192-chunk SQLite index:
  1. keyword  - exact token + bigram overlap
  2. bm25     - SQLite FTS5 native BM25
  3. tfidf    - full-corpus TF-IDF cosine similarity
  4. hybrid   - BM25 + TDS synonym expansion + coverage + bigram + source precision

Measures:
  - Video Hit@1 (exact expected video ID at rank 1)
  - Video Hit@5 (exact expected video ID in top 5)
  - Timestamp Hit@5 (within 150s / 2.5 min of grounded chapter timestamp)
  - MRR (Mean Reciprocal Rank)
  - Avg query latency (ms)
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
OUT_PATH = ROOT / "data" / "eval_results.json"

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

# 24 real TDS questions grounded in actual indexed chapters & videos (2022-2026)
# Each entry has: question, expected_vid, expected_sec (or None if video-level), era
EVAL_QUESTIONS = [
    {"q": "Where do they introduce Docker containers in the TDS workshop?", "vid": "L3JAqlep7E8", "sec": 0, "era": "2026"},
    {"q": "How do I set up a FastAPI app inside the Docker workshop?", "vid": "L3JAqlep7E8", "sec": 703, "era": "2026"},
    {"q": "Where is GitHub Actions automation explained in the bootcamp?", "vid": "VnA_GGHPRJY", "sec": 6870, "era": "2026"},
    {"q": "Which session compares Bash vs Python vs Excel for choosing the right tool?", "vid": "VnA_GGHPRJY", "sec": 4230, "era": "2026"},
    {"q": "Where do they show local development tunneling with ngrok?", "vid": "4ojO3e2PmP8", "sec": 6950, "era": "2025"},
    {"q": "Where do they troubleshoot Google Authentication issues?", "vid": "qqgBvapfrCc", "sec": 565, "era": "2025"},
    {"q": "Where do they explain Nominatim OpenStreetMap API basics?", "vid": "RFIsZSZhqGs", "sec": 1875, "era": "2025"},
    {"q": "Which session demonstrates BBC Weather API calls?", "vid": "RFIsZSZhqGs", "sec": 67, "era": "2025"},
    {"q": "How do I parse HTML with BeautifulSoup in TDS live sessions?", "vid": "zRkptcPKAow", "sec": 370, "era": "2026"},
    {"q": "Where do they introduce Playwright for dynamic web scraping?", "vid": "zRkptcPKAow", "sec": 3020, "era": "2026"},
    {"q": "Which Mock ROE session walks through writing a DuckDB query?", "vid": "bS-ZFSTHoqI", "sec": 5130, "era": "2025"},
    {"q": "Where do they show Tabula and Excel for PDF table extraction?", "vid": "afaqw038F4Q", "sec": 7305, "era": "2025"},
    {"q": "Where do they explain vector embeddings and semantic search?", "vid": "wkKraaOnxQ8", "sec": 466, "era": "2026"},
    {"q": "Where do they use Pydantic models for structured outputs?", "vid": "wkKraaOnxQ8", "sec": 3300, "era": "2026"},
    {"q": "Where do they demonstrate Vercel deployment setup for a backend?", "vid": "wkKraaOnxQ8", "sec": 5700, "era": "2026"},
    {"q": "Where is a Streamlit web app demo shown in the original lectures?", "vid": "w8WW_DZIEbk", "sec": 403, "era": "2022"},
    {"q": "Which session shows how to submit a Hugging Face repo URL for Project 1?", "vid": "oIRt0G84Wkw", "sec": 4680, "era": "2025"},
    {"q": "Where do they teach the FORECAST method in Excel?", "vid": "kY27w7bXyac", "sec": 2950, "era": "2025"},
    {"q": "Which 2022 lecture introduces Kumu for network visualization?", "vid": "OndB17bigkc", "sec": 0, "era": "2022"},
    {"q": "Where do they explain web architecture and CORS?", "vid": "ioUItsucm5E", "sec": 243, "era": "2026"},
    {"q": "Where do they cover meta prompting and XML tags?", "vid": "qFmCZCFhlyA", "sec": 551, "era": "2026"},
    {"q": "Where do they explain cookies and referrer tracking in DevTools?", "vid": "l2WJgloOfmg", "sec": 1346, "era": "2026"},
    {"q": "Where is cleaning data with OpenRefine covered?", "vid": "zxEtfHseE84", "sec": 0, "era": "2022"},
    {"q": "Which lecture covers image auto classification with Google Cloud Vision?", "vid": "z4MUpn4FRTw", "sec": 0, "era": "2022"},
]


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


def fts_quote(term):
    c = re.sub(r"[^a-z0-9]", "", term)
    return f'"{c}"*' if len(c) >= 2 else ""


def bigrams(tokens):
    return [f"{tokens[i]} {tokens[i+1]}" for i in range(len(tokens) - 1)]


def run_fts(con, expr, limit=70):
    if not expr:
        return []
    sql = """
      SELECT c.id, c.video_id, c.start_sec, c.end_sec, c.source_type, c.heading,
             c.text, c.video_title, c.repo_topics,
             bm25(chunks_fts, 4.0, 2.5, 1.0, 1.8) AS raw_bm25
      FROM chunks_fts
      JOIN chunks c ON chunks_fts.rowid = c.id
      WHERE chunks_fts MATCH ?
      ORDER BY raw_bm25
      LIMIT ?
    """
    return [dict(r) for r in con.execute(sql, (expr, limit)).fetchall()]


def search_fts_mode(con, q, mode, k=5):
    orig = list(dict.fromkeys(tokenize(q)))
    bgs = bigrams(orig)
    exp = expand_terms(q, orig) if mode == "hybrid" else []
    orig_expr = " OR ".join(fts_quote(t) for t in orig if fts_quote(t))
    cands = {r["id"]: r for r in run_fts(con, orig_expr, 120 if mode == "hybrid" else 70)}
    if mode == "hybrid" and len(orig) >= 2:
        for r in run_fts(con, f"heading : ({orig_expr})", 40):
            cands.setdefault(r["id"], r)
    if mode == "hybrid" and exp and len(cands) < 25:
        exp_expr = " OR ".join(fts_quote(t) for t in orig + exp if fts_quote(t))
        for r in run_fts(con, exp_expr, 50):
            cands.setdefault(r["id"], r)

    scored = []
    for row in cands.values():
        bm = max(0.01, -float(row["raw_bm25"] or 0))
        if mode == "bm25":
            s = bm
        else:
            hay = f"{row['heading']} {row['video_title']} {row['text']} {row['repo_topics']}".lower()
            hhay = (row["heading"] or "").lower()
            thay = (row["video_title"] or "").lower()
            oh = sum(1 for t in orig if t in hay)
            hh = sum(1 for t in orig if t in hhay)
            th = sum(1 for t in orig if t in thay)
            cov = oh / len(orig) if orig else 0
            if mode == "keyword":
                s = oh * 2.0 + hh * 1.5 + th * 0.8 + sum(2.5 for b in bgs if b in hay) + sum(2.0 for b in bgs if b in hhay)
            else:
                eh = sum(1 for t in exp if t in hay)
                bgb = sum(3.0 if b in hhay else (2.2 if b in thay else (1.4 if b in hay else 0.0)) for b in bgs)
                base = bm * (0.7 + 0.7 * cov) + hh * 2.2 + th * 0.9 + min(eh, 4) * 0.35 + bgb
                self_match = hh > 0 or any(t in (row["text"] or "").lower() for t in orig)
                prec_mult = 1.12 if self_match and row["source_type"] in ("transcript", "chapter") else 0.85
                s = base * SOURCE_WEIGHT.get(row["source_type"], 1.0) * prec_mult
        if s > 0:
            scored.append((s, row))
    scored.sort(key=lambda x: x[0], reverse=True)
    seen, out = set(), []
    for s, r in scored:
        if r["video_id"] in seen:
            continue
        seen.add(r["video_id"])
        out.append({"video_id": r["video_id"], "start_sec": r["start_sec"], "source_type": r["source_type"], "heading": r["heading"], "score": round(s, 2)})
        if len(out) >= k:
            break
    return out


class TfidfIndex:
    def __init__(self, con):
        rows = con.execute("SELECT id, video_id, start_sec, source_type, heading, video_title, text FROM chunks").fetchall()
        self.meta = []
        df = Counter()
        self.vecs = []
        N = len(rows)
        tok_lists = []
        for r in rows:
            toks = tokenize(f"{r[4]} {r[4]} {r[5]} {r[6]}")
            tok_lists.append(toks)
            self.meta.append({"video_id": r[1], "start_sec": r[2], "source_type": r[3], "heading": r[4]})
            for t in set(toks):
                df[t] += 1
        self.idf = {t: math.log((N + 1) / (c + 1)) + 1.0 for t, c in df.items()}
        for toks in tok_lists:
            tf = Counter(toks)
            v = {t: (1 + math.log(c)) * self.idf[t] for t, c in tf.items()}
            norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
            self.vecs.append((v, norm))

    def search(self, q, k=5):
        toks = tokenize(q)
        tf = Counter(toks)
        qv = {t: (1 + math.log(c)) * self.idf.get(t, 0) for t, c in tf.items() if t in self.idf}
        qn = math.sqrt(sum(x * x for x in qv.values())) or 1.0
        scored = []
        for idx, (dv, dn) in enumerate(self.vecs):
            dot = sum(w * dv[t] for t, w in qv.items() if t in dv)
            if dot > 0:
                scored.append((dot / (qn * dn), idx))
        scored.sort(key=lambda x: x[0], reverse=True)
        seen, out = set(), []
        for s, idx in scored:
            m = self.meta[idx]
            if m["video_id"] in seen:
                continue
            seen.add(m["video_id"])
            out.append({**m, "score": round(s, 4)})
            if len(out) >= k:
                break
        return out


def evaluate_mode(name, fn):
    hit1 = hit5 = ts_hit5 = 0
    mrr = 0.0
    t_total = 0.0
    per_q = []
    for item in EVAL_QUESTIONS:
        t0 = time.perf_counter()
        res = fn(item["q"])
        dt_ms = (time.perf_counter() - t0) * 1000
        t_total += dt_ms
        rank = next((i + 1 for i, r in enumerate(res) if r["video_id"] == item["vid"]), 0)
        ts_ok = False
        if rank > 0:
            hit5 += 1
            mrr += 1.0 / rank
            if rank == 1:
                hit1 += 1
            matched = res[rank - 1]
            if abs(matched["start_sec"] - item["sec"]) <= 150:
                ts_hit5 += 1
                ts_ok = True
        per_q.append({
            "q": item["q"],
            "expected_vid": item["vid"],
            "expected_sec": item["sec"],
            "era": item["era"],
            "rank": rank,
            "top_url": f"https://www.youtube.com/watch?v={res[0]['video_id']}&t={res[0]['start_sec']}s" if res else "",
            "matched_sec": res[rank - 1]["start_sec"] if rank > 0 else None,
            "ts_within_150s": ts_ok,
            "latency_ms": round(dt_ms, 2),
        })
    n = len(EVAL_QUESTIONS)
    return {
        "mode": name,
        "questions": n,
        "hit_at_1": hit1,
        "hit_at_1_pct": round(100 * hit1 / n, 1),
        "hit_at_5": hit5,
        "hit_at_5_pct": round(100 * hit5 / n, 1),
        "ts_hit_150s_at_5": ts_hit5,
        "ts_hit_150s_pct": round(100 * ts_hit5 / n, 1),
        "mrr": round(mrr / n, 3),
        "avg_latency_ms": round(t_total / n, 2),
        "details": per_q,
    }


def main():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    print("Building TF-IDF matrix for comparison...")
    tfidf = TfidfIndex(con)

    results = []
    for mode in ("keyword", "bm25", "hybrid"):
        r = evaluate_mode(mode, lambda q, m=mode: search_fts_mode(con, q, m, k=5))
        results.append(r)
        print(f"{mode:8s} | Hit@1={r['hit_at_1']:2d}/24 ({r['hit_at_1_pct']:5.1f}%) | Hit@5={r['hit_at_5']:2d}/24 ({r['hit_at_5_pct']:5.1f}%) | TS<=2.5m@5={r['ts_hit_150s_at_5']:2d}/24 ({r['ts_hit_150s_pct']:5.1f}%) | MRR={r['mrr']:.3f} | {r['avg_latency_ms']:.2f}ms")

    r_tf = evaluate_mode("tfidf", lambda q: tfidf.search(q, k=5))
    results.append(r_tf)
    print(f"{'tfidf':8s} | Hit@1={r_tf['hit_at_1']:2d}/24 ({r_tf['hit_at_1_pct']:5.1f}%) | Hit@5={r_tf['hit_at_5']:2d}/24 ({r_tf['hit_at_5_pct']:5.1f}%) | TS<=2.5m@5={r_tf['ts_hit_150s_at_5']:2d}/24 ({r_tf['ts_hit_150s_pct']:5.1f}%) | MRR={r_tf['mrr']:.3f} | {r_tf['avg_latency_ms']:.2f}ms")

    OUT_PATH.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved full evaluation report to {OUT_PATH}")
    # Print any hybrid misses
    hyb = next(r for r in results if r["mode"] == "hybrid")
    misses = [d for d in hyb["details"] if not d["ts_within_150s"]]
    if misses:
        print(f"\nHybrid timestamp misses ({len(misses)}):")
        for m in misses:
            print(f"  rank={m['rank']} exp={m['expected_vid']}@{m['expected_sec']}s got={m['matched_sec']}s | {m['q']}")


if __name__ == "__main__":
    main()
