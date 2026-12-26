-- Cloudflare D1 (SQLite) schema for TDS Video Timestamp Search

DROP TABLE IF EXISTS chunks_fts;
DROP TABLE IF EXISTS chunks;
DROP TABLE IF EXISTS videos;
DROP TABLE IF EXISTS meta;

CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE videos (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  url TEXT NOT NULL,
  channel TEXT DEFAULT '',
  upload_date TEXT DEFAULT '',
  duration REAL DEFAULT 0,
  source_group TEXT DEFAULT 'other',
  has_transcript INTEGER DEFAULT 0,
  has_chapters INTEGER DEFAULT 0,
  has_faq INTEGER DEFAULT 0,
  repo_topics TEXT DEFAULT ''
);

CREATE TABLE chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id TEXT NOT NULL,
  start_sec INTEGER NOT NULL,
  end_sec INTEGER NOT NULL,
  source_type TEXT NOT NULL,
  heading TEXT DEFAULT '',
  text TEXT NOT NULL,
  video_title TEXT DEFAULT '',
  repo_topics TEXT DEFAULT '',
  FOREIGN KEY (video_id) REFERENCES videos(id)
);

CREATE INDEX idx_chunks_video ON chunks(video_id);
CREATE INDEX idx_chunks_video_start ON chunks(video_id, start_sec);
CREATE INDEX idx_chunks_source ON chunks(source_type);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
  heading,
  video_title,
  text,
  repo_topics,
  content='chunks',
  content_rowid='id',
  tokenize='porter unicode61 remove_diacritics 2'
);
