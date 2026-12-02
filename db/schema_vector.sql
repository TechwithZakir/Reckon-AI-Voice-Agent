-- Optional: semantic search. Needs the pgvector extension installed on the server (it is not part of a stock Windows PostgreSQL).
-- Run after db/schema.sql. The dimension is left open until the embedding model is chosen in Phase 3; when it is,
-- ALTER the column to vector(<n>) and add an HNSW index.
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE kb_chunks ADD COLUMN IF NOT EXISTS embedding vector;
