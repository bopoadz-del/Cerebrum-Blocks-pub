-- Vector ingestion schema — pgvector-backed document store.
--
-- Activated when DATABASE_URL is set. app/core/vector_store.py mirrors this
-- schema. Without an embedding model the vector stays empty and only words
-- are searched; without PostgreSQL VECTOR_STORE_FILE can name one SQLite file.
--
-- Idempotent: safe to re-run.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS projects (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    name TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (tenant_id, name)
);

CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT,
    source_path TEXT,
    doc_metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ingestion_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',
    stage TEXT,
    error_message TEXT,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    chunk_count INT DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    embedding vector(384),
    embedding_model TEXT,
    chunk_index INT NOT NULL,
    chunk_metadata JSONB DEFAULT '{}'::jsonb,
    words TEXT[],
    language TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- A store made before the search by words; app/core/vector_store.py does the same when it connects.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS words TEXT[], ADD COLUMN IF NOT EXISTS language TEXT,
    ADD COLUMN IF NOT EXISTS embedding_model TEXT, ALTER COLUMN embedding DROP NOT NULL;

CREATE INDEX IF NOT EXISTS idx_chunks_words ON chunks USING gin (words);
CREATE INDEX IF NOT EXISTS idx_chunks_project_id ON chunks (project_id);
CREATE INDEX IF NOT EXISTS idx_chunks_document_id ON chunks (document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON chunks USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);
