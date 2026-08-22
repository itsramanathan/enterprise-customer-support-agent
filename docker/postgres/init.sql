-- Enables pgvector so the knowledge-engine port can store embeddings once
-- the real adapter lands (Phase 2). Runs once, only against a fresh volume,
-- via the official postgres image's /docker-entrypoint-initdb.d convention.
CREATE EXTENSION IF NOT EXISTS vector;
