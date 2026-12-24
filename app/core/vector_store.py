"""Passages of documents, found by meaning and by words.

``hybrid_search`` runs two searches apart, each over the whole project and only over it: by vector, which finds the same
said in other words, and by words, which finds the clause, code or part number the vectors miss. Their orders are joined by
the sum of 1/(k + rank). Its answer is a list of passages whose ``how`` says what was searched and what was not: where no
embedding model is there only words are searched, and a hash is never taken for a meaning.

The passages are in PostgreSQL with pgvector (``DATABASE_URL``), or in one SQLite file (``VECTOR_STORE_FILE``) where no
database is set. With neither, or with a database that does not answer, all public functions return empty lists / ``None``
and log a warning so the rest of the application can still boot and serve traffic; ``_pool_unavailable`` tells.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
from typing import Any

from app.core.passage_file import PassageFile
from app.core.passage_words import Passages, asked_words, by_words, join_by_rank, language_named, language_of, words_of

try:
    import asyncpg
    from asyncpg import Pool

    DRIVER_AVAILABLE = True
except ImportError:  # the driver is optional; see the module docstring
    # The docstring above promises this module fails SOFT so the rest of the
    # application can still boot -- and a hard `import asyncpg` broke that promise at
    # this line, before any of the fail-soft branches could run. Every file that
    # imports this one was uncollectable without the driver, including the retrieval
    # recall probes, which is the instrument that would notice.
    asyncpg = None  # type: ignore[assignment]
    Pool = Any  # type: ignore[assignment,misc]
    DRIVER_AVAILABLE = False

logger = logging.getLogger(__name__)

_pool: Pool | None = None
_embedding_model: Any | None = None
#: When a model that could not be loaded is tried again (time.monotonic), so that not every passage waits for it.
_model_again_at = 0.0
_MODEL_AGAIN_SECONDS = 300.0

VECTOR_DIMENSION = int(os.getenv("VECTOR_DIMENSION", "384"))


def get_database_url() -> str | None:
    """Read ``DATABASE_URL`` from the environment."""
    return os.getenv("DATABASE_URL")


def _file() -> PassageFile | None:
    """The file that holds the passages where the product has no database."""
    path = os.getenv("VECTOR_STORE_FILE")
    return PassageFile(path) if path and _pool is None and not get_database_url() else None


async def _register_vector_codec(conn: asyncpg.Connection) -> None:
    """Register a text codec for the pgvector ``vector`` type.

    asyncpg does not ship with native vector support, so we pass vectors as
    bracketed float lists (``[...]``) in text format.
    """
    await conn.set_type_codec(
        "vector",
        encoder=lambda v: "[" + ",".join(str(x) for x in v) + "]",
        decoder=lambda s: [float(x) for x in s.strip("[]").split(",") if x],
        schema="public",
        format="text",
    )


async def init_pool() -> Pool | None:
    """Create the asyncpg connection pool with a small retry loop.

    Returns the existing pool if already initialized. Returns ``None`` when
    ``DATABASE_URL`` is missing or Postgres cannot be reached.
    """
    global _pool
    if _pool is not None:
        return _pool

    dsn = get_database_url()
    if not dsn:
        # Intentional configuration, not a fault: the store service runs
        # without RAG demo flows and never sets DATABASE_URL.
        logger.info(
            "DATABASE_URL not set — vector store disabled; expected when "
            "running without the RAG demo flows"
        )
        return None

    last_exc: Exception | None = None
    for attempt in range(1, 4):
        try:
            # Ensure the extension exists before registering the vector codec;
            # asyncpg cannot set a type codec for a type that is not yet present
            # in the target database.
            setup_conn = await asyncpg.connect(dsn)
            try:
                await setup_conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            finally:
                await setup_conn.close()

            _pool = await asyncpg.create_pool(
                dsn,
                min_size=2,
                max_size=10,
                init=_register_vector_codec,
            )
            async with _pool.acquire() as conn:
                await _new_columns(conn)
            logger.info("Vector store Postgres pool initialized")
            return _pool
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "Failed to initialize vector store pool (attempt %s/3): %s",
                attempt,
                exc,
            )
            await asyncio.sleep(1)

    logger.error(
        "Could not initialize vector store Postgres pool after 3 attempts: %s",
        last_exc,
    )
    _pool = None
    return None


async def _new_columns(conn: asyncpg.Connection) -> None:
    """A store of before today gets the columns of the search by words, as migrations/002_vector_ingestion.sql makes them."""
    there = await conn.fetchval(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'chunks' "
        "AND column_name IN ('content', 'words', 'language', 'embedding_model')")
    if there in (0, 4):  # no such table yet, or all there
        return
    await conn.execute(
        """
        ALTER TABLE chunks ADD COLUMN IF NOT EXISTS words TEXT[], ADD COLUMN IF NOT EXISTS language TEXT,
            ADD COLUMN IF NOT EXISTS embedding_model TEXT, ALTER COLUMN embedding DROP NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_chunks_words ON chunks USING gin (words);
        """)


async def close_pool() -> None:
    """Close the asyncpg pool if it was opened."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("Vector store Postgres pool closed")


def embeddings_offline() -> bool:
    """Deterministic no-download mode (CI / airgapped deployments).

    When CEREBRUM_EMBEDDINGS_OFFLINE=1 every embedding site must skip
    model downloads and use its deterministic fallback. The universal
    kernel test suite explicitly expects the hash fallback to be
    surfaced with the honesty label, so this mode is a documented
    contract, not a silent degradation.
    """
    return os.getenv("CEREBRUM_EMBEDDINGS_OFFLINE", "") == "1"


def embedding_model_name() -> str:
    return os.getenv("EMBEDDING_MODEL") or "all-MiniLM-L6-v2"


def get_embedding_model() -> Any | None:
    """Lazy-load the sentence-transformers embedding model."""
    global _embedding_model, _model_again_at
    if _embedding_model is not None:
        return _embedding_model

    model_name = embedding_model_name()
    if embeddings_offline():
        logger.info(
            "CEREBRUM_EMBEDDINGS_OFFLINE=1: skipping model download; "
            "there is no search by meaning"
        )
        return None
    if time.monotonic() < _model_again_at:
        return None
    try:
        from sentence_transformers import SentenceTransformer

        _embedding_model = SentenceTransformer(model_name)
        logger.info("Loaded embedding model: %s", model_name)
        return _embedding_model
    except Exception as exc:
        logger.warning("Could not load embedding model %s: %s", model_name, exc)
        _model_again_at = time.monotonic() + _MODEL_AGAIN_SECONDS
        return None


def _json_meta(value: Any) -> dict:
    """Decode a json/jsonb value from asyncpg (str) into a dict."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value) if isinstance(value, str) else dict(value)
    except Exception as exc:  # noqa: BLE001 — logged, not swallowed
        # This used to return {} in silence, and the metadata it drops carries
        # `chunk_index`. The retriever then falls back to the enumeration index, so a
        # chunk whose metadata failed to parse is reported under a DIFFERENT chunk
        # number as fact. Say which chunk and why, or the citation is wrong and
        # nothing shows it.
        logger.warning(
            "chunk metadata did not decode (%s: %s); the chunk keeps its content but "
            "loses chunk_index, so any citation of it will carry a substituted index",
            type(exc).__name__, exc)
        return {}


def _hash_embedding(text: str, dim: int = VECTOR_DIMENSION) -> list[float]:
    """Deterministic, normalized vector based on SHA-256. It has no meaning: two texts that say the same get two that have
    nothing in common. The search here never uses it; the vector block does and says so."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    vec: list[float] = []
    for i in range(dim):
        byte = digest[i % len(digest)]
        # Map byte to [-1, 1]
        value = (byte / 127.5) - 1.0
        vec.append(value)
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def embed_text(text: str) -> list[float] | None:
    """The vector of ``text`` by the configured sentence-transformers model, or None: without a model there is no meaning to
    compare, and nothing is put in its place."""
    model = get_embedding_model()
    if model is None:
        return None
    try:
        return [float(x) for x in model.encode(str(text), convert_to_numpy=True)]
    except Exception as exc:
        logger.warning("Embedding model failed for text: %s", exc)
        return None


def _pool_unavailable() -> bool:
    if _file() is not None:
        return False
    if not DRIVER_AVAILABLE:
        # Said once per call rather than swallowed: "no results" because the driver
        # is absent is a different fact from "no results" because nothing matched,
        # and a caller that cannot tell them apart will report an empty corpus.
        logger.warning(
            "Vector store driver (asyncpg) is not installed; returning empty result. "
            "This is NOT an empty corpus")
        return True
    if _pool is None:
        logger.warning("Vector store pool is not initialized; returning empty result")
        return True
    return False


async def ensure_project(
    tenant_id: str,
    project_id: str | None = None,
    name: str = "default",
) -> dict | None:
    """Insert a project for ``(tenant_id, name)`` if absent and return it."""
    if file := _file():
        return file.ensure_project(tenant_id, project_id, name)
    if _pool_unavailable():
        return None

    async with _pool.acquire() as conn:
        if project_id:
            row = await conn.fetchrow(
                """
                INSERT INTO projects (id, tenant_id, name)
                VALUES ($1, $2, $3)
                ON CONFLICT (tenant_id, name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id, tenant_id, name, created_at
                """,
                project_id,
                tenant_id,
                name,
            )
        else:
            row = await conn.fetchrow(
                """
                INSERT INTO projects (tenant_id, name)
                VALUES ($1, $2)
                ON CONFLICT (tenant_id, name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id, tenant_id, name, created_at
                """,
                tenant_id,
                name,
            )
        return dict(row) if row else None


async def create_document(
    project_id: str,
    title: str,
    source_path: str,
    doc_metadata: dict,
) -> dict | None:
    """Insert a document and return its row."""
    if file := _file():
        row = file.create_document(project_id, title, source_path, doc_metadata)
        return {**row, "doc_metadata": _json_meta(row["doc_metadata"])} if row else None
    if _pool_unavailable():
        return None

    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO documents (project_id, title, source_path, doc_metadata)
            VALUES ($1, $2, $3, $4::jsonb)
            RETURNING id, project_id, title, source_path, doc_metadata, created_at
            """,
            project_id,
            title,
            source_path,
            json.dumps(doc_metadata or {}),
        )
        if not row:
            return None
        result = dict(row)
        result["doc_metadata"] = _json_meta(result.get("doc_metadata"))
        return result


async def create_ingestion_job(document_id: str) -> dict | None:
    """Create a pending ingestion job for ``document_id``."""
    if file := _file():
        return file.create_job(document_id)
    if _pool_unavailable():
        return None

    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO ingestion_jobs (document_id, status)
            VALUES ($1, 'pending')
            RETURNING id, document_id, status, stage, error_message, started_at, finished_at, chunk_count
            """,
            document_id,
        )
        return dict(row) if row else None


async def get_ingestion_job(job_id: str) -> dict | None:
    """Return a single ingestion job row by ``job_id``."""
    if file := _file():
        return file.job(job_id)
    if _pool_unavailable():
        return None

    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, document_id, status, stage, error_message, started_at, finished_at, chunk_count
            FROM ingestion_jobs
            WHERE id = $1
            """,
            job_id,
        )
        return dict(row) if row else None


async def update_job_status(
    job_id: str,
    status: str,
    stage: str | None = None,
    error_message: str | None = None,
    chunk_count: int | None = None,
) -> dict | None:
    """Update an ingestion job, setting ``finished_at`` on terminal statuses."""
    if file := _file():
        return file.update_job(job_id, status, stage=stage, error_message=error_message, chunk_count=chunk_count)
    if _pool_unavailable():
        return None

    sets = ["status = $1"]
    params: list[Any] = [status]

    if stage is not None:
        sets.append(f"stage = ${len(params) + 1}")
        params.append(stage)
    if error_message is not None:
        sets.append(f"error_message = ${len(params) + 1}")
        params.append(error_message)
    if chunk_count is not None:
        sets.append(f"chunk_count = ${len(params) + 1}")
        params.append(chunk_count)

    if status == "processing":
        sets.append("started_at = COALESCE(started_at, NOW())")
    if status in ("completed", "failed"):
        sets.append("finished_at = NOW()")

    params.append(job_id)
    query = f"""
        UPDATE ingestion_jobs
        SET {', '.join(sets)}
        WHERE id = ${len(params)}
        RETURNING id, document_id, status, stage, error_message, started_at, finished_at, chunk_count
    """

    async with _pool.acquire() as conn:
        row = await conn.fetchrow(query, *params)
        return dict(row) if row else None


async def add_chunks(document_id: str, chunks: list[dict], language: str | None = None) -> int:
    """Insert ``chunks`` for ``document_id``, each with its words and, where a model is there, its vector and the model's name.

    Each chunk dict must contain ``content`` and may contain ``metadata``. ``language`` is the document's, by its English name;
    not given, the text's own small words tell it. Returns the number of rows inserted. A store that refuses them raises.
    """
    if _pool_unavailable():
        return 0
    if not chunks:
        return 0
    language = language_named(language) or language_of("\n".join(str(chunk.get("content", "")) for chunk in chunks))
    file = _file()
    if file is not None:
        document = file.document(document_id)
        if document is None:
            logger.warning("Document %s not found; no chunks inserted", document_id)
            return 0
        return file.add(_records(document_id, document["project_id"], chunks, language))

    async with _pool.acquire() as conn:
        document = await conn.fetchrow("SELECT project_id FROM documents WHERE id = $1", document_id)
        if document is None:
            logger.warning("Document %s not found; no chunks inserted", document_id)
            return 0
        records = _records(document_id, document["project_id"], chunks, language)
        await conn.executemany(
            """
            INSERT INTO chunks (document_id, project_id, content, embedding, chunk_index, chunk_metadata, words, language, embedding_model)
            VALUES ($1, $2, $3, $4::vector, $5, $6::jsonb, $7, $8, $9)
            """,
            [(r["document_id"], r["project_id"], r["content"], r["embedding"], r["chunk_index"], json.dumps(r["metadata"]), r["words"], r["language"],
              r["embedding_model"]) for r in records],
        )
    return len(records)


def _records(document_id: Any, project_id: Any, chunks: list[dict], language: str | None) -> list[dict]:
    records = []
    for index, chunk in enumerate(chunks):
        content = chunk.get("content", "")
        embedding = embed_text(content)
        records.append({
            "document_id": document_id, "project_id": project_id, "content": content, "embedding": embedding, "chunk_index": index,
            "metadata": chunk.get("metadata") or chunk.get("chunk_metadata") or {}, "words": words_of(content, language), "language": language,
            "embedding_model": embedding_model_name() if embedding else None,
        })
    return records


async def _read_old_passages(conn: asyncpg.Connection, project_id: str) -> None:
    """Passages stored before the search by words get their words, once. What their vectors are was not written down then: one
    that is the hash of its text goes; the others are today's model's where a passage of the same document, embedded again,
    gives the same vector. Where it does not, they stay unnamed and are not compared with a question of another model."""
    async with conn.transaction():
        rows = await conn.fetch(
            "SELECT id, document_id, content, embedding, embedding_model FROM chunks WHERE project_id = $1 AND words IS NULL ORDER BY document_id FOR UPDATE",
            project_id)
        documents: dict[Any, list] = {}
        for row in rows:
            documents.setdefault(row["document_id"], []).append(row)
        for passages in documents.values():
            language = language_of("\n".join(row["content"] for row in passages))
            hashed = {row["id"] for row in passages if row["embedding"] and _cosine(row["embedding"], _hash_embedding(row["content"], len(row["embedding"]))) > 0.999}
            unnamed = [row for row in passages if row["embedding"] and row["id"] not in hashed and not row["embedding_model"]]
            again = embed_text(unnamed[0]["content"]) if unnamed else None
            ours = {row["id"] for row in unnamed} if again and _cosine(again, unnamed[0]["embedding"]) > 0.999 else set()
            await conn.executemany(
                "UPDATE chunks SET words = $2, language = $3, embedding_model = $4, embedding = CASE WHEN $5 THEN NULL ELSE embedding END WHERE id = $1",
                [(row["id"], words_of(row["content"], language), language, embedding_model_name() if row["id"] in ours else row["embedding_model"], row["id"] in hashed)
                 for row in passages])


def _cosine(one: list[float], other: list[float]) -> float:
    if len(one) != len(other):
        return 0.0
    length = math.sqrt(math.fsum(x * x for x in one) * math.fsum(x * x for x in other))
    return math.fsum(x * y for x, y in zip(one, other)) / length if length else 0.0


#: One similarity threshold, in one place. It was 0.5 here, 0.3 in
#: ``hybrid_search`` and 0.3 hard-coded again in ``rag/retriever.py`` — three
#: numbers for one concept, and the odd one out was the default nobody passed, so a
#: caller that forgot the argument silently got a stricter cut than every caller
#: that remembered.
DEFAULT_SIMILARITY_THRESHOLD = 0.3


async def search_vectors(
    project_id: str,
    query_text: str,
    top_k: int = 5,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    tenant_id: str | None = None,
) -> list[dict]:
    """Search the passages of one project by meaning (cosine similarity).

    Returns up to ``top_k`` results with ``score >= threshold``. Each result
    contains ``chunk_id``, ``document_id``, ``content``, ``score``,
    ``metadata``, ``title`` and ``source_path``. Only vectors of today's model
    are compared; ``how`` of the answer names it, None where there is none, and
    counts the passages that were not compared.

    THE THRESHOLD IS APPLIED IN SQL, BEFORE THE LIMIT. It used to be applied in
    Python afterwards, which made raising the threshold SHRINK the result set
    instead of reaching deeper: a caller asking for 5 above 0.5 got however many of
    the nearest 5 happened to clear the bar — sometimes none — while chunks that
    cleared it sat unfetched at rank 6. A narrowing pipe of exactly the kind that
    turns a present clause into an honest-looking refusal.

    THE PROJECT COMES FIRST for the same reason: ordered through the index of all
    vectors, the nearest passages were those of every customer, and the project's
    own were what was left of them.
    """
    if _pool_unavailable():
        return Passages()

    embedding = embed_text(query_text)
    if embedding is None:
        return Passages(how={"model": None, "not_compared": 0})
    model = embedding_model_name()
    if file := _file():
        here = file.passages(project_id, tenant_id)
        rows = [{**row, "score": _cosine(embedding, row["embedding"])} for row in here if row["embedding_model"] == model]
        rows = sorted((row for row in rows if row["score"] >= threshold), key=lambda row: (-row["score"], row["id"]))[:top_k]
        return Passages(map(_passage, rows), {"model": model, "not_compared": sum(row["embedding_model"] != model for row in here)})

    async with _pool.acquire() as conn:
        await _read_old_passages(conn, project_id)
        rows = await conn.fetch(
            f"""
            WITH here AS MATERIALIZED ({_HERE.format(project="$2", tenant="$5")} AND c.embedding_model = $6),
            scored AS (
                SELECT here.*, 1 - (embedding <=> $1::vector) AS score,
                       embedding <=> $1::vector AS distance
                FROM here
            )
            SELECT id, document_id, content, chunk_metadata, chunk_index, title, source_path, score FROM scored
            WHERE score >= $4
            ORDER BY distance
            LIMIT $3
            """,
            embedding,
            project_id,
            top_k,
            float(threshold),
            tenant_id,
            model,
        )
        other = await conn.fetchval(f"SELECT count(*) FROM ({_HERE.format(project='$1', tenant='$2')} AND c.embedding_model IS DISTINCT FROM $3) x",
                                    project_id, tenant_id, model)
    return Passages(map(_passage, rows), {"model": model, "not_compared": other})


#: The passages of one project, and of this customer where one is named: every search starts here.
_HERE = """
    SELECT c.*, d.title, d.source_path
    FROM chunks c JOIN documents d ON d.id = c.document_id JOIN projects p ON p.id = c.project_id
    WHERE c.project_id = {project} AND ({tenant}::text IS NULL OR p.tenant_id = {tenant})"""


def _passage(row: Any) -> dict:
    return {
        "chunk_id": str(row["id"]),
        "document_id": str(row["document_id"]),
        "content": row["content"],
        "score": float(row["score"]),
        "metadata": _json_meta(row["chunk_metadata"]),
        "chunk_index": row["chunk_index"],
        "title": row["title"],
        "source_path": row["source_path"],
    }


async def search_words(project_id: str, query_text: str, top_k: int = 5, tenant_id: str | None = None) -> list[dict]:
    """Search the passages of one project by the words of the question, in the languages of its texts (``passage_words``).

    A passage counts when it holds a word of the question; those that hold more of it, and rarer ones, stand first. Each result
    is that of ``search_vectors`` and names its ``words_found``. ``how`` names the words that stand in no passage."""
    if _pool_unavailable():
        return Passages()
    if file := _file():
        here = {row["id"]: row for row in file.passages(project_id, tenant_id)}
        asked = asked_words(query_text, {row["language"] for row in here.values() if row["language"]})
        ranked, holding = by_words(asked, [(key, row["words"]) for key, row in here.items()])
        found = [({**here[key], "score": score}, at) for key, score, at in ranked[:top_k]]
    else:
        async with _pool.acquire() as conn:
            await _read_old_passages(conn, project_id)
            here_sql = _HERE.format(project="$1", tenant="$2")
            about = await conn.fetchrow(f"SELECT count(*) AS n, array_agg(DISTINCT language) FILTER (WHERE language IS NOT NULL) AS languages FROM ({here_sql}) x",
                                        project_id, tenant_id)
            asked = asked_words(query_text, about["languages"] or ())
            forms = [(at, form) for at, one in enumerate(asked) for form in one.forms]
            # one passage once for each word it holds; the weight is that of passage_words.weight
            rows = await conn.fetch(
                f"""
                WITH held AS MATERIALIZED (
                    SELECT DISTINCT x.id, a.at FROM unnest($3::int[], $4::text[]) AS a(at, word)
                    CROSS JOIN LATERAL ({here_sql} AND c.words @> ARRAY[a.word]) x),
                counted AS (SELECT at, count(*) AS n FROM held GROUP BY at),
                ranked AS (
                    SELECT held.id, sum(ln(1 + ($5 - n + 0.5) / (n + 0.5))) AS score, array_agg(at ORDER BY at) AS held_at
                    FROM held JOIN counted USING (at) GROUP BY held.id)
                SELECT c.id, c.document_id, c.content, c.chunk_metadata, c.chunk_index, d.title, d.source_path, ranked.score, ranked.held_at,
                       (SELECT array_agg(at) FROM counted) AS somewhere
                FROM ranked JOIN chunks c ON c.id = ranked.id JOIN documents d ON d.id = c.document_id
                ORDER BY round(ranked.score::numeric, 9) DESC, cardinality(c.words), c.id::text LIMIT $6""",
                project_id, tenant_id, [at for at, _ in forms], [form for _, form in forms], float(about["n"]), top_k)
            holding = [bool(rows) and at in rows[0]["somewhere"] for at in range(len(asked))]
            found = [(row, row["held_at"]) for row in rows]
    return Passages(
        ({**_passage(row), "words_found": [asked[i].word for i in at], "codes_found": [asked[i].word for i in at if asked[i].code]} for row, at in found),
        {"in_no_passage": [one.word for one, n in zip(asked, holding) if not n]},
    )


#: The candidate pool a reranker sees, as a multiple of the answers wanted. The
#: reranker can only promote what the first stage fetched, so this multiple IS the
#: recall ceiling — and it was a bare ``max(top_k * 4, 20)``.
#:
#: A fixed multiple is the defect that made a present clause reachable 1 turn in 6 on
#: a sibling platform. It held while the corpus was many small files. It broke
#: silently when the corpus became nine very large specification PDFs: with hundreds
#: of chunks per document, twenty candidates by pure vector distance are all
#: neighbours from the same few pages, and the asked-for clause loses before the
#: keyword stage is ever consulted.
#:
#: So the pool is derived from how chunky the corpus ACTUALLY is, not assumed. Pass
#: ``chunks_per_doc_p95`` from ``corpus_shape()``; the fallback is deliberately
#: generous rather than tuned for a demo.
CANDIDATE_POOL_MULTIPLE = 4
CANDIDATE_POOL_FLOOR = 20
FALLBACK_CHUNKS_PER_DOC_P95 = 10


def candidate_pool_size(top_k: int, chunks_per_doc_p95: int | None = None) -> int:
    """How many candidates a reranker must see to have a chance of finding it.

    Scaled by the p95 chunks-per-document of the real corpus: a corpus whose typical
    document is 300 chunks needs a far deeper pool than one whose documents are 3,
    for the same ``top_k``, because the near neighbours of any query are drawn from a
    single document's worth of pages.
    """
    p95 = int(chunks_per_doc_p95 or FALLBACK_CHUNKS_PER_DOC_P95)
    p95 = max(p95, 1)
    scaled = top_k * CANDIDATE_POOL_MULTIPLE * max(p95 // FALLBACK_CHUNKS_PER_DOC_P95, 1)
    return max(scaled, CANDIDATE_POOL_FLOOR)


async def corpus_shape(project_id: str) -> dict:
    """What this corpus actually looks like: documents, chunks, and the p95
    chunks-per-document that ``candidate_pool_size`` needs.

    Measured rather than assumed, because the assumption is what broke. Returns
    zeroes when there is no pool, and a caller that gets zeroes must use the
    fallback rather than treating an unmeasured corpus as a small one.
    """
    if _pool_unavailable():
        return {"documents": 0, "chunks": 0, "chunks_per_doc_p95": 0, "measured": False}
    if file := _file():
        counts: dict[str, int] = {}
        for row in file.passages(project_id):
            counts[row["document_id"]] = counts.get(row["document_id"], 0) + 1
        sizes = sorted(counts.values())
        p95 = sizes[math.ceil(0.95 * len(sizes)) - 1] if sizes else 0
        return {"documents": len(sizes), "chunks": sum(sizes), "chunks_per_doc_p95": p95, "measured": True}
    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT count(*) AS documents,
                   coalesce(sum(n), 0) AS chunks,
                   coalesce(
                       percentile_disc(0.95) WITHIN GROUP (ORDER BY n), 0
                   ) AS p95
            FROM (
                SELECT document_id, count(*) AS n
                FROM chunks
                WHERE project_id = $1
                GROUP BY document_id
            ) per_doc
            """,
            project_id,
        )
    return {
        "documents": int(row["documents"]),
        "chunks": int(row["chunks"]),
        "chunks_per_doc_p95": int(row["p95"]),
        "measured": True,
    }


def how_told(how: dict) -> str:
    """What was searched and what was not, in words, for the model that reads the passages."""
    if not how:
        return ""
    if how.get("unavailable"):
        return f"Nothing was searched: {how['unavailable']}."
    missing = how.get("words_in_no_passage")
    said = [f"The documents were searched by {' and by '.join(how.get('searched_by') or ['nothing'])}.", how.get("search_note", ""),
            f"In no passage: {', '.join(missing)}." if missing else ""]
    return " ".join(filter(None, said))


ONLY_WORDS = "Only words were searched: no embedding model is loaded, so a passage that says the same in other words is not found."


async def hybrid_search(
    project_id: str,
    query_text: str,
    top_k: int = 5,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    chunks_per_doc_p95: int | None = None,
    tenant_id: str | None = None,
) -> list[dict]:
    """Search one project by meaning and by words, apart, and join the two orders by the sum of 1/(k + rank).

    Each result is that of ``search_vectors`` with ``score`` the joined sum (an order, no likeness), ``similarity`` the cosine
    where the search by meaning found it, ``words_found`` where the one by words did, and ``found_by``. ``threshold`` is the
    least similarity; a passage found by its words needs none. ``how`` of the answer says what was searched.

    The candidate pool of each search is derived from the corpus shape — see ``candidate_pool_size``. Joining cannot promote
    what neither search fetched, so that number is the recall ceiling and it is not a constant.
    """
    if chunks_per_doc_p95 is None:
        chunks_per_doc_p95 = (await corpus_shape(project_id))["chunks_per_doc_p95"]
    pool = candidate_pool_size(top_k, chunks_per_doc_p95)
    customer = {"tenant_id": tenant_id} if tenant_id is not None else {}
    meaning = await search_vectors(project_id, query_text, top_k=pool, threshold=threshold, **customer)
    words = await search_words(project_id, query_text, top_k=pool, **customer)
    if not meaning and not words and _pool_unavailable():
        return Passages(how={"searched_by": [], "unavailable": "the project's documents could not be searched: no document store is reachable"})
    rows = join_by_rank({"meaning": [{**row, "similarity": row["score"]} for row in meaning], "words": words}, top_k)
    compared = getattr(meaning, "how", {})
    how: dict[str, Any] = {"searched_by": ["words"] if compared.get("model") is None and not meaning else ["meaning", "words"]}
    notes = [] if "meaning" in how["searched_by"] else [ONLY_WORDS]
    if compared.get("not_compared"):
        notes.append(f"{compared['not_compared']} passages of this project were searched by words only: their vectors are not of the model in use.")
    if missing := getattr(words, "how", {}).get("in_no_passage"):
        how["words_in_no_passage"] = missing
    if not rows:
        notes.append("Nothing found: no passage holds a word of the question" + (f", and none comes near its meaning (similarity {threshold} or more)." if len(how["searched_by"]) > 1 else "."))
    if notes:
        how["search_note"] = " ".join(notes)
    return Passages(({"similarity": None, "words_found": [], **row} for row in rows), how)
