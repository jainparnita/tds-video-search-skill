/**
 * TDS Video Timestamp Search API — Cloudflare Worker + D1 (SQLite FTS5 + BM25)
 *
 * Endpoints:
 *   GET /SKILL.md                 — Agent instructions (text/markdown, < 100 KB)
 *   GET /search?q=...&k=5&mode=   — Hybrid / BM25 / keyword search over TDS video segments
 *   GET /context?v=ID&t=SEC       — Neighbor chapters/segments + video metadata for verification
 *   GET /stats                    — Live index statistics (videos, chunks, date range)
 *   GET /health                   — Health check
 */

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

const STOPWORDS = new Set([
  "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
  "from", "get", "how", "i", "in", "is", "it", "me", "my", "of", "on", "or",
  "show", "some", "tell", "that", "the", "their", "they", "this", "to", "use",
  "using", "video", "videos", "was", "we", "what", "when", "where", "which",
  "who", "why", "will", "with", "would", "you", "your", "lecture", "lectures",
  "session", "sessions", "tds", "explain", "explained", "talk", "discuss",
  "discussed", "cover", "covered", "tutorial", "find", "about", "into",
]);

// Domain-specific synonym / concept expansion for IIT Madras TDS
const SYNONYM_GROUPS = [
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
];

const SOURCE_WEIGHT = {
  transcript: 1.35,
  chapter: 1.25,
  faq: 0.90,
  description: 0.85,
};

const SKILL_MD = `---
name: tds-video-timestamp-search
description: Find exact YouTube timestamps in official IIT Madras Tools in Data Science (TDS) lectures, live sessions, and workshops using a hosted hybrid BM25 + FTS5 search server.
---

# TDS Video Timestamp Search Skill

Use the hosted search API at \`__BASE_URL__\` to answer student doubts with exact YouTube links and timestamps. **Do not** download the full dataset, **do not** install extra packages, and **do not** invent timestamps.

## Step-by-step Workflow

1. **Keep the original question verbatim** for the final JSON \`"question"\` field.
2. **Extract 2–6 concise search keywords** from the question (drop filler words like "where", "show", "how to", "video", "TDS", "explain").
   - Also brainstorm **1–2 alternate technical phrasings** if the wording is indirect (e.g., "deploy app to Google Cloud" → \`google cloud deploy\`, \`cloud run flask hosting\`).
3. **Query the search API with \`curl\`** (fast, ~100ms, returns < 4 KB JSON):
   \`\`\`bash
   curl -sG "__BASE_URL__/search" --data-urlencode "q=<keywords>" --data-urlencode "k=5" --data-urlencode "mode=hybrid"
   \`\`\`
   If results look weak, missing, or off-topic, run **one** follow-up search with your alternate phrasing.
4. **Verify top candidate timestamps** (optional, quick check for top 1–2 hits whose \`source_type\` is \`chapter\` or \`transcript\`):
   \`\`\`bash
   curl -s "__BASE_URL__/context?v=<VIDEO_ID>&t=<START_SEC>"
   \`\`\`
   Confirm the snippet, chapter heading, or surrounding context actually discusses the student's topic.
5. **Rank and deduplicate**:
   - Prefer hits where \`source_type\` is \`transcript\` or \`chapter\` and the heading/snippet directly answers the question.
   - Prefer distinct videos (at most **5** unique YouTube video IDs).
   - Best match MUST come first.
   - Copy the exact \`url\` field returned by the API (format: \`https://www.youtube.com/watch?v=VIDEO_ID&t=SECONDSs\`). Never invent or modify a video ID or timestamp.
   - If no result is genuinely relevant, return \`"links": []\`.
6. **Output ONLY valid JSON** with no markdown fences, no commentary, and no extra text:
   \`\`\`json
   {
     "question": "<exact original question>",
     "links": [
       "https://www.youtube.com/watch?v=VIDEO_ID&t=1234s"
     ]
   }
   \`\`\`

## Hard Rules
- Return valid JSON only (no \`\`\` fences, no explanation before or after).
- Preserve \`"question"\` exactly as asked.
- Only \`https://www.youtube.com/watch?v=...&t=...s\` links copied from \`__BASE_URL__\`.
- Maximum 5 distinct videos; every link must include \`&t=<seconds>s\`.
- Never fabricate timestamps, titles, or video IDs.
`;

function jsonResp(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CORS },
  });
}

function fmtTimestamp(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function tokenize(text) {
  return (text || "")
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, " ")
    .split(/\s+/)
    .filter((t) => t.length >= 2 && !STOPWORDS.has(t));
}

function expandTerms(rawQuery, tokens) {
  const lower = rawQuery.toLowerCase();
  const expanded = new Set();
  for (const group of SYNONYM_GROUPS) {
    const matched = group.some((phrase) => {
      if (phrase.includes(" ")) return lower.includes(phrase);
      return tokens.includes(phrase);
    });
    if (matched) {
      for (const phrase of group) {
        for (const t of tokenize(phrase)) {
          if (!tokens.includes(t)) expanded.add(t);
        }
      }
    }
  }
  return [...expanded].slice(0, 14);
}

function ftsQuote(term) {
  const clean = term.replace(/[^a-z0-9]/g, "");
  return clean.length >= 2 ? `"${clean}"*` : "";
}

function buildBigrams(tokens) {
  const out = [];
  for (let i = 0; i + 1 < tokens.length; i++) {
    out.push(`${tokens[i]} ${tokens[i + 1]}`);
  }
  return out;
}

function buildSnippet(text, tokens, maxLen = 220) {
  const s = (text || "").trim();
  if (s.length <= maxLen) return s;
  const low = s.toLowerCase();
  let bestPos = 0;
  for (const t of tokens) {
    const p = low.indexOf(t);
    if (p >= 0) {
      bestPos = Math.max(0, p - 45);
      break;
    }
  }
  let slice = s.slice(bestPos, bestPos + maxLen).trim();
  if (bestPos > 0) slice = "..." + slice;
  if (bestPos + maxLen < s.length) slice = slice + "...";
  return slice;
}

async function runFtsQuery(db, ftsExpr, limit = 60) {
  if (!ftsExpr) return [];
  const sql = `
    SELECT
      c.id,
      c.video_id,
      c.start_sec,
      c.end_sec,
      c.source_type,
      c.heading,
      c.text,
      c.video_title,
      c.repo_topics,
      v.upload_date,
      v.duration,
      v.source_group,
      bm25(chunks_fts, 4.0, 2.5, 1.0, 1.8) AS raw_bm25
    FROM chunks_fts
    JOIN chunks c ON chunks_fts.rowid = c.id
    JOIN videos v ON c.video_id = v.id
    WHERE chunks_fts MATCH ?
    ORDER BY raw_bm25
    LIMIT ?
  `;
  const res = await db.prepare(sql).bind(ftsExpr, limit).all();
  return res.results || [];
}

function scoreRow(row, origTokens, expandedTokens, bigrams, mode) {
  const bm25Pos = Math.max(0.01, -Number(row.raw_bm25 || 0));
  if (mode === "bm25") {
    return bm25Pos;
  }

  const hay = `${row.heading || ""} ${row.video_title || ""} ${row.text || ""} ${row.repo_topics || ""}`.toLowerCase();
  const headHay = (row.heading || "").toLowerCase();
  const titleHay = (row.video_title || "").toLowerCase();

  let origHits = 0;
  let headOrigHits = 0;
  let titleOrigHits = 0;
  for (const t of origTokens) {
    if (hay.includes(t)) origHits++;
    if (headHay.includes(t)) headOrigHits++;
    if (titleHay.includes(t)) titleOrigHits++;
  }
  const origCov = origTokens.length > 0 ? origHits / origTokens.length : 0;

  if (mode === "keyword") {
    let kwScore = origHits * 2.0 + headOrigHits * 1.5 + titleOrigHits * 0.8;
    for (const bg of bigrams) {
      if (hay.includes(bg)) kwScore += 2.5;
      if (headHay.includes(bg)) kwScore += 2.0;
    }
    return kwScore + (headOrigHits > 0 && (row.source_type === "chapter" || row.source_type === "transcript") ? 0.5 : 0);
  }

  // Hybrid mode: BM25 + original coverage + expanded synonym hits + exact bigram bonus + source precision
  let expHits = 0;
  for (const t of expandedTokens) {
    if (hay.includes(t)) expHits++;
  }
  let bgBonus = 0;
  for (const bg of bigrams) {
    if (headHay.includes(bg)) bgBonus += 3.0;
    else if (titleHay.includes(bg)) bgBonus += 2.2;
    else if (hay.includes(bg)) bgBonus += 1.4;
  }

  const base = bm25Pos * (0.7 + 0.7 * origCov) + headOrigHits * 2.2 + titleOrigHits * 0.9 + Math.min(expHits, 4) * 0.35 + bgBonus;
  const srcMult = SOURCE_WEIGHT[row.source_type] || 1.0;
  // Only boost chapter/transcript precision when the chunk itself matches at least one query token!
  const selfMatch = headOrigHits > 0 || origTokens.some((t) => (row.text || "").toLowerCase().includes(t));
  const precMult = selfMatch && (row.source_type === "transcript" || row.source_type === "chapter") ? 1.12 : 0.85;
  return base * srcMult * precMult;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }

    const baseUrl = `${url.protocol}//${url.host}`;

    if (url.pathname === "/SKILL.md" || url.pathname === "/skill.md") {
      const md = SKILL_MD.replaceAll("__BASE_URL__", baseUrl);
      return new Response(md, {
        status: 200,
        headers: {
          "Content-Type": "text/markdown; charset=utf-8",
          "Cache-Control": "public, max-age=300",
          ...CORS,
        },
      });
    }

    if (url.pathname === "/health") {
      return jsonResp({ ok: true, service: "tds-video-timestamp-search" });
    }

    if (url.pathname === "/stats") {
      const metaRows = await env.DB.prepare("SELECT key, value FROM meta").all();
      const meta = Object.fromEntries((metaRows.results || []).map((r) => [r.key, r.value]));
      const bySrc = await env.DB.prepare("SELECT source_type, COUNT(*) AS cnt FROM chunks GROUP BY source_type").all();
      const byGrp = await env.DB.prepare("SELECT source_group, COUNT(*) AS cnt FROM videos GROUP BY source_group").all();
      const dates = await env.DB.prepare(
        "SELECT MIN(upload_date) AS oldest, MAX(upload_date) AS newest FROM videos WHERE length(upload_date) = 8"
      ).first();
      const flags = await env.DB.prepare(
        "SELECT SUM(has_chapters) AS ch, SUM(has_transcript) AS tr, SUM(has_faq) AS fq FROM videos"
      ).first();
      return jsonResp({
        built_at: meta.built_at || "",
        total_videos: Number(meta.video_count || 0),
        total_chunks: Number(meta.chunk_count || 0),
        videos_with_chapters: Number(flags?.ch || 0),
        videos_with_transcripts: Number(flags?.tr || 0),
        videos_with_faq: Number(flags?.fq || 0),
        oldest_upload_date: dates?.oldest || "",
        newest_upload_date: dates?.newest || "",
        chunks_by_source: Object.fromEntries((bySrc.results || []).map((r) => [r.source_type, r.cnt])),
        videos_by_group: Object.fromEntries((byGrp.results || []).map((r) => [r.source_group, r.cnt])),
      });
    }

    if (url.pathname === "/context") {
      const vid = (url.searchParams.get("v") || "").trim();
      const t = parseInt(url.searchParams.get("t") || "0", 10) || 0;
      if (!vid || vid.length !== 11) return jsonResp({ error: "valid 11-char video id required" }, 400);
      const video = await env.DB.prepare(
        "SELECT id, title, url, channel, upload_date, duration, source_group, has_chapters, has_transcript, has_faq, repo_topics FROM videos WHERE id = ?"
      ).bind(vid).first();
      if (!video) return jsonResp({ error: "video not found" }, 404);
      const near = await env.DB.prepare(
        `SELECT start_sec, end_sec, source_type, heading, text
         FROM chunks
         WHERE video_id = ?
         ORDER BY ABS(start_sec - ?) ASC,
                  CASE source_type WHEN 'transcript' THEN 0 WHEN 'chapter' THEN 1 WHEN 'faq' THEN 2 ELSE 3 END
         LIMIT 6`
      ).bind(vid, t).all();
      return jsonResp({
        video: {
          id: video.id,
          title: video.title,
          url: `${video.url}&t=${Math.max(0, t)}s`,
          upload_date: video.upload_date,
          duration: video.duration,
          source_group: video.source_group,
        },
        requested_sec: t,
        nearby: (near.results || []).map((r) => ({
          start_sec: r.start_sec,
          end_sec: r.end_sec,
          timestamp_label: fmtTimestamp(r.start_sec),
          source_type: r.source_type,
          heading: r.heading,
          snippet: (r.text || "").slice(0, 280),
        })),
      });
    }

    if (url.pathname === "/search") {
      const q = (url.searchParams.get("q") || "").trim();
      const k = Math.min(10, Math.max(1, parseInt(url.searchParams.get("k") || "5", 10) || 5));
      const mode = (url.searchParams.get("mode") || "hybrid").toLowerCase();
      if (!q) return jsonResp({ query: "", expanded_terms: [], count: 0, results: [] });

      const origTokens = [...new Set(tokenize(q))];
      if (origTokens.length === 0) {
        return jsonResp({ query: q, expanded_terms: [], count: 0, results: [] });
      }
      const bigrams = buildBigrams(origTokens);
      const expandedTokens = mode === "hybrid" ? expandTerms(q, origTokens) : [];

      const origExpr = origTokens.map(ftsQuote).filter(Boolean).join(" OR ");
      const expExpr = mode === "hybrid" && expandedTokens.length > 0
        ? [...origTokens, ...expandedTokens].map(ftsQuote).filter(Boolean).join(" OR ")
        : "";

      const candidates = new Map();
      try {
        const primaryRows = await runFtsQuery(env.DB, origExpr, mode === "hybrid" ? 120 : 60);
        for (const r of primaryRows) candidates.set(r.id, r);
        // Also pull chapter/transcript heading matches so rare tool names (e.g., "Tabula") never get crowded out
        if (mode === "hybrid" && origTokens.length >= 2) {
          const headExpr = `heading : (${origExpr})`;
          const headRows = await runFtsQuery(env.DB, headExpr, 40);
          for (const r of headRows) {
            if (!candidates.has(r.id)) candidates.set(r.id, r);
          }
        }
        if (expExpr && candidates.size < 25) {
          const expRows = await runFtsQuery(env.DB, expExpr, 50);
          for (const r of expRows) {
            if (!candidates.has(r.id)) candidates.set(r.id, r);
          }
        }
      } catch (err) {
        return jsonResp({ error: "search query failed", detail: String(err) }, 500);
      }

      // Score and deduplicate by video_id keeping best timestamp per distinct video
      const scored = [];
      for (const row of candidates.values()) {
        const s = scoreRow(row, origTokens, expandedTokens, bigrams, mode);
        if (s > 0) scored.push({ row, score: s });
      }
      scored.sort((a, b) => b.score - a.score);

      const seenVideos = new Set();
      const results = [];
      for (const { row, score } of scored) {
        if (seenVideos.has(row.video_id)) continue;
        seenVideos.add(row.video_id);
        const startSec = Math.max(0, Number(row.start_sec || 0));
        results.push({
          video_id: row.video_id,
          title: row.video_title,
          url: `https://www.youtube.com/watch?v=${row.video_id}&t=${startSec}s`,
          start_sec: startSec,
          end_sec: Number(row.end_sec || startSec),
          timestamp_label: fmtTimestamp(startSec),
          source_type: row.source_type,
          source_group: row.source_group,
          upload_date: row.upload_date || "",
          match_title: row.heading || row.video_title,
          snippet: buildSnippet(row.text, origTokens, 200),
          score: Math.round(score * 100) / 100,
        });
        if (results.length >= k) break;
      }

      return jsonResp({
        query: q,
        mode,
        expanded_terms: expandedTokens,
        count: results.length,
        results,
      });
    }

    if (url.pathname === "/") {
      return jsonResp({
        service: "TDS Video Timestamp Search Skill",
        skill_url: `${baseUrl}/SKILL.md`,
        endpoints: {
          search: `${baseUrl}/search?q=docker+github+actions&k=5&mode=hybrid`,
          context: `${baseUrl}/context?v=JXiJVWisKns&t=0`,
          stats: `${baseUrl}/stats`,
          health: `${baseUrl}/health`,
        },
      });
    }

    return jsonResp({ error: "not found" }, 404);
  },
};
