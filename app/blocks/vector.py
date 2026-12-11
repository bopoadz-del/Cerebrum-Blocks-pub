"""Vector Block - document search: lexical (BM25) offline, hybrid with a model"""

from app.core.lexical_retrieval import (
    DEFAULT_MIN_COVERAGE, LexicalIndex, reciprocal_rank_fusion, valid_fraction,
)
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
import hashlib
import json
import math

import numpy as np


class VectorBlock(UniversalBlock):
    """
    Vector Block - search over indexed documents.

    Backends: ``local`` (this instance's in-process index, the default) and
    ``memory`` (entries kept in the memory block, shared by every caller of
    that memory block).

    A text query is answered by a word-level BM25 retriever built from the
    indexed texts (``app.core.lexical_retrieval``) -- the path that works with
    no network and no model. When the server loaded the sentence-transformers
    model named by ``embedding_model`` at start-up, the cosine ranking of the
    model's embeddings is fused with the BM25 ranking (reciprocal rank
    fusion). Every search says which path served it (``retrieval``). Without a
    model, ``add`` still stores a deterministic hash vector (``embedding:
    hash_fallback``) so the document has a vector, but no search ranks by it:
    hash scores are not similarity. A caller-supplied query ``embedding`` is
    ranked by cosine similarity alone.
    """
    
    name = "vector"
    version = "1.0.0"
    requires = ["config", "memory"]
    layer = 3  # Core infrastructure
    tags = ["ai", "vector", "search", "core"]
    default_config = {
        "backend": "local",
        "embedding_model": "all-MiniLM-L6-v2",
        "collection": "default",
    }
    call_config_keys = ("backend", "collection")
    ACTIONS = ("add", "search", "delete", "get", "count")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('count',)
    BACKENDS = ("local", "memory")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON object with the fields of the selected action (id, text, embedding, metadata, query, top_k, threshold)', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['add', 'search', 'delete', 'get', 'count'], 'default': 'add'}],
        'input_fields': [
            {'name': 'id', 'type': 'string', 'actions': ['add', 'get', 'delete'],
             'required_for': ['get', 'delete'],
             'label': 'Document id; add derives one from the content when it is left out'},
            {'name': 'text', 'type': 'string', 'actions': ['add'],
             'required_unless': ['embedding'],
             'label': "Text to index; embedded by the block unless 'embedding' is given, "
                      'and kept with the vector either way'},
            {'name': 'embedding', 'type': 'array', 'actions': ['add', 'search'],
             'required_unless': ['text', 'query'],
             'label': 'Caller-supplied vector (a list of numbers): stored as-is by add, '
                      'the query vector for search'},
            {'name': 'metadata', 'type': 'json', 'actions': ['add'],
             'label': 'Metadata object stored with the document'},
            {'name': 'query', 'type': 'string', 'actions': ['search'],
             'required_unless': ['embedding'],
             'label': "Query text, embedded by the block; or pass 'embedding'"},
            {'name': 'top_k', 'type': 'number', 'actions': ['search'], 'default': 5,
             'label': 'Most results to return (positive integer)'},
            {'name': 'threshold', 'type': 'number', 'actions': ['search'], 'default': 0.5,
             'label': 'Minimum cosine similarity of a semantic match (a caller embedding, '
                      'or the embedding model when one is loaded)'},
            {'name': 'min_coverage', 'type': 'number', 'actions': ['search'],
             'default': DEFAULT_MIN_COVERAGE,
             'label': "Lexical relevance floor, 0..1: the share of the query's term weight "
                      '(idf) a document must match to be returned; a question the documents '
                      'do not answer returns no results'},
        ],
        'quick_actions': [],
    }
    DEFAULT_ACTION = "add"

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.dimension = int(self.config.get("dimension") or 384)
        self.embedding_model = self.config.get("embedding_model") or "all-MiniLM-L6-v2"
        self.memory_block = None
        
        # local backend: collection -> {id: {"vector", "text", "metadata"}}
        self._index: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._embeddings_func = None

    @property
    def backend(self) -> str:
        return str(self.config.get("backend") or "local")

    @property
    def collection(self) -> str:
        return str(self.config.get("collection") or "default")
    
    async def _legacy_initialize(self):
        """Load the embedding model at server start-up (never offline/CI)."""
        from app.core.vector_store import embeddings_offline

        if embeddings_offline():
            return True
        try:
            from sentence_transformers import SentenceTransformer
            self._embeddings_func = SentenceTransformer(self.embedding_model)
        except Exception:
            self._embeddings_func = None
        return True

    @property
    def embedding_kind(self) -> str:
        if self._embeddings_func is not None:
            return f"model:{self.embedding_model}"
        return "hash_fallback"

    @property
    def retrieval_kind(self) -> str:
        """How a text query is served."""
        if self._embeddings_func is not None:
            return f"hybrid_rrf({self.embedding_kind}+{LexicalIndex.kind})"
        return LexicalIndex.kind
    
    def _embed(self, text: str) -> List[float]:
        """Generate embedding for text"""
        if self._embeddings_func:
            return [float(x) for x in self._embeddings_func.encode(text).tolist()]
        from app.core.vector_store import _hash_embedding

        return _hash_embedding(text, self.dimension)
    
    @staticmethod
    def _cosine_similarity(a: List[float], b: List[float]) -> float:
        """Calculate cosine similarity"""
        a = np.array(a, dtype=float)
        b = np.array(b, dtype=float)
        if a.shape != b.shape:
            return 0.0
        denom = np.linalg.norm(a) * np.linalg.norm(b)
        return float(np.dot(a, b) / denom) if denom else 0.0

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    # -- memory backend -----------------------------------------------------

    def _memory(self):
        if self.memory_block is None:
            self.memory_block = self.resolve_block("memory")
        if self.memory_block is None:
            raise RuntimeError("memory backend selected but no memory block is available")
        return self.memory_block

    async def _mem(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        envelope = await self._memory().execute(payload)
        if not isinstance(envelope, dict) or envelope.get("status") == "error":
            raise RuntimeError(f"memory block error: {envelope}")
        result = envelope.get("result", envelope)
        return result if isinstance(result, dict) else {}

    def _key(self, doc_id: str) -> str:
        return f"vector:{self.collection}:{doc_id}"

    async def _entries(self) -> Dict[str, Dict[str, Any]]:
        """Every entry of the active collection, by id."""
        if self.backend == "local":
            return self._index.get(self.collection, {})
        prefix = self._key("")
        listed = await self._mem({"action": "keys"})
        out: Dict[str, Dict[str, Any]] = {}
        for key in listed.get("keys") or []:
            if isinstance(key, str) and key.startswith(prefix):
                got = await self._mem({"action": "get", "key": key})
                if got.get("hit"):
                    out[key[len(prefix):]] = got.get("value") or {}
        return out

    # -- actions ------------------------------------------------------------
    
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Vector operations"""
        params = params if isinstance(params, dict) else {}
        input_data, problem = self.input_object(
            input_data, 'pass {"text": ...} to add, {"query": ...} to search, {"id": ...} to get or delete')
        if problem:
            return self._refuse(problem)
        action = params.get("action") or input_data.get("action") or self.DEFAULT_ACTION
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}"
            )
        if self.backend not in self.BACKENDS:
            return self._refuse(
                f"Unsupported vector backend {self.backend!r}; supported: "
                + ", ".join(self.BACKENDS)
            )
        try:
            if action == "add":
                return await self._add(input_data)
            if action == "search":
                return await self._search(input_data)
            if action == "count":
                return await self._count()
            doc_id = input_data.get("id")
            if not isinstance(doc_id, str) or not doc_id:
                return self._refuse(f"{action} requires 'id' (a string)")
            if action == "delete":
                return await self._delete(doc_id)
            return await self._get(doc_id)
        except RuntimeError as exc:
            return self._refuse(str(exc))

    @staticmethod
    def _vector(value: Any, label: str) -> List[float]:
        """A caller-supplied embedding: a non-empty list of finite numbers."""
        if not isinstance(value, (list, tuple)) or not value:
            raise ValueError(f"{label} must be a non-empty list of numbers")
        out = []
        for x in value:
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
                raise ValueError(f"{label} must contain only finite numbers")
            out.append(float(x))
        if not any(out):
            raise ValueError(f"{label} must not be all zeros (it has no direction)")
        return out

    async def _collection_dim(self) -> Optional[int]:
        """The dimension of the vectors already in the active collection."""
        for doc in (await self._entries()).values():
            vec = doc.get("vector")
            if isinstance(vec, list) and vec:
                return len(vec)
        return None

    async def _add(self, data: Dict) -> Dict:
        """Add a document: embed its text, or store the caller's embedding."""
        text = data.get("text")
        if text is not None and (not isinstance(text, str) or not text.strip()):
            return self._refuse("text must be a non-empty string")
        raw_embedding = data.get("embedding")
        if raw_embedding is None and text is None:
            return self._refuse(
                "add requires 'text' (a non-empty string) or 'embedding' (a list of numbers)"
            )
        if raw_embedding is not None:
            try:
                vector = self._vector(raw_embedding, "embedding")
            except ValueError as exc:
                return self._refuse(str(exc))
            source = "caller"
        else:
            vector = self._embed(text)
            source = self.embedding_kind
        doc_id = data.get("id")
        if doc_id is None:
            basis = text if text is not None else json.dumps(vector)
            doc_id = f"doc_{hashlib.sha256(basis.encode()).hexdigest()[:12]}"
        if not isinstance(doc_id, str) or not doc_id:
            return self._refuse("id must be a non-empty string")
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict):
            return self._refuse("metadata must be an object")
        existing = await self._collection_dim()
        if existing is not None and existing != len(vector):
            return self._refuse(
                f"dimension mismatch: collection {self.collection!r} holds "
                f"{existing}-dimensional vectors, this one has {len(vector)}"
            )
        entry = {"vector": vector, "text": text, "metadata": metadata, "source": source}
        if self.backend == "local":
            self._index.setdefault(self.collection, {})[doc_id] = entry
        else:
            await self._mem({"action": "set", "key": self._key(doc_id), "value": entry, "ttl": 0})
        return {"added": True, "id": doc_id, "collection": self.collection,
                "backend": self.backend, "vector_dim": len(vector),
                "embedding": source}

    @staticmethod
    def _hit(doc_id: str, doc: Dict[str, Any], score: float, **scores) -> Dict[str, Any]:
        text = doc.get("text") or ""
        return {
            "id": doc_id,
            "score": round(float(score), 6),
            **{k: v for k, v in scores.items() if v is not None},
            "text": text if len(text) <= 200 else text[:200] + "...",
            "metadata": doc.get("metadata", {}),
        }

    async def _search(self, data: Dict) -> Dict:
        """Search by query text (lexical, fused with the model when loaded)
        or by a caller-supplied vector (cosine)."""
        query = data.get("query")
        raw_embedding = data.get("embedding")
        if raw_embedding is None and (not isinstance(query, str) or not query.strip()):
            return self._refuse(
                "search requires 'query' (a non-empty string) or 'embedding' (a list of numbers)"
            )
        top_k = data.get("top_k", 5)
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            return self._refuse("top_k must be a positive integer")
        threshold = data.get("threshold", 0.5)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            return self._refuse("threshold must be a number")
        min_coverage, problem = valid_fraction(
            data.get("min_coverage", DEFAULT_MIN_COVERAGE), "min_coverage")
        if problem:
            return self._refuse(problem)

        if raw_embedding is not None:
            return await self._search_by_vector(raw_embedding, top_k, threshold)
        return await self._search_by_text(query, top_k, threshold, min_coverage)

    async def _search_by_vector(self, raw_embedding: Any, top_k: int, threshold: float) -> Dict:
        try:
            query_vec = self._vector(raw_embedding, "embedding")
        except ValueError as exc:
            return self._refuse(str(exc))
        entries = await self._entries()
        dim = await self._collection_dim()
        if dim is not None and dim != len(query_vec):
            return self._refuse(
                f"dimension mismatch: collection {self.collection!r} holds "
                f"{dim}-dimensional vectors, the query embedding has {len(query_vec)}"
            )
        results = []
        for doc_id, doc in entries.items():
            if doc.get("source") == "hash_fallback":
                continue  # a hash vector carries no meaning to compare with
            score = self._cosine_similarity(query_vec, doc.get("vector") or [])
            if score >= threshold:
                results.append(self._hit(doc_id, doc, score, semantic_score=round(score, 6)))
        results.sort(key=lambda x: x["score"], reverse=True)
        out = {
            "results": results[:top_k],
            "total_found": len(results),
            "collection": self.collection,
            "embedding": "caller",
            "retrieval": "caller_embedding",
        }
        if not results:
            out["empty_reason"] = (
                "the collection is empty" if not entries else
                f"no document vector reaches cosine similarity {threshold} with the query embedding")
        return out

    async def _search_by_text(self, query: str, top_k: int, threshold: float,
                              min_coverage: float) -> Dict:
        entries = await self._entries()
        ids = list(entries)
        texts = [entries[i].get("text") for i in ids]
        has_text = any(isinstance(t, str) and t.strip() for t in texts)
        model = self._embeddings_func is not None
        dim = await self._collection_dim()
        if entries and not has_text:
            # Only caller vectors: the query text has to be embedded to match.
            if not model:
                return self._refuse(
                    f"collection {self.collection!r} holds only caller-supplied "
                    f"{dim}-dimensional vectors with no text, and no embedding model is "
                    "loaded to embed the query text; search with 'embedding'")
            if dim is not None and dim != self.dimension_of_model():
                return self._refuse(
                    f"dimension mismatch: collection {self.collection!r} holds "
                    f"{dim}-dimensional vectors, query text embedded by {self.embedding_kind} "
                    f"has {self.dimension_of_model()}; search with 'embedding'")

        index = LexicalIndex(texts)
        lexical, why_empty = index.search(query, min_coverage)
        lexical_by_id = {ids[h["index"]]: h for h in lexical}

        semantic_by_id: Dict[str, float] = {}
        if model:
            query_vec = self._embed(query)
            for doc_id, doc in entries.items():
                vector = doc.get("vector") or []
                if doc.get("source") == "hash_fallback" or len(vector) != len(query_vec):
                    continue
                score = self._cosine_similarity(query_vec, vector)
                if score >= threshold:
                    semantic_by_id[doc_id] = score

        if model:
            semantic_rank = sorted(semantic_by_id, key=lambda d: -semantic_by_id[d])
            lexical_rank = [ids[h["index"]] for h in lexical]
            fused = reciprocal_rank_fusion([semantic_rank, lexical_rank])
            order = sorted(fused, key=lambda d: (-fused[d], d))
            results = []
            for doc_id in order:
                lex = lexical_by_id.get(doc_id) or {}
                sem = semantic_by_id.get(doc_id)
                results.append(self._hit(
                    doc_id, entries[doc_id], fused[doc_id],
                    semantic_score=round(sem, 6) if sem is not None else None,
                    lexical_score=round(lex["score"], 6) if lex else None,
                    coverage=round(lex["coverage"], 6) if lex else None))
        else:
            results = [
                self._hit(ids[h["index"]], entries[ids[h["index"]]], h["score"],
                          lexical_score=round(h["score"], 6),
                          coverage=round(h["coverage"], 6))
                for h in lexical
            ]

        out = {
            "results": results[:top_k],
            "total_found": len(results),
            "collection": self.collection,
            "query": query,
            "retrieval": self.retrieval_kind,
            "embedding": self.embedding_kind if model else None,
            "min_coverage": min_coverage,
        }
        if not results:
            if not entries:
                out["empty_reason"] = "the collection is empty"
            elif model:
                out["empty_reason"] = (
                    f"{why_empty or 'no lexical match'}; and no document reaches cosine "
                    f"similarity {threshold} with the query")
            else:
                out["empty_reason"] = why_empty
        return out

    def dimension_of_model(self) -> Optional[int]:
        """The loaded model's embedding size (None without a model)."""
        if self._embeddings_func is None:
            return None
        getter = getattr(self._embeddings_func, "get_sentence_embedding_dimension", None)
        size = getter() if callable(getter) else None
        return int(size) if isinstance(size, int) else len(self._embed("dimension probe"))

    async def _delete(self, doc_id: str) -> Dict:
        """Delete document"""
        if self.backend == "local":
            deleted = self._index.get(self.collection, {}).pop(doc_id, None) is not None
        else:
            result = await self._mem({"action": "delete", "key": self._key(doc_id)})
            deleted = bool(result.get("deleted"))
        return {"deleted": deleted, "id": doc_id}
    
    async def _get(self, doc_id: str) -> Dict:
        """Get document by ID"""
        if self.backend == "local":
            doc = self._index.get(self.collection, {}).get(doc_id)
        else:
            got = await self._mem({"action": "get", "key": self._key(doc_id)})
            doc = got.get("value") if got.get("hit") else None
        if doc is None:
            return self._refuse("not_found", id=doc_id)
        vector = doc.get("vector") or []
        return {"id": doc_id, "text": doc.get("text"), "metadata": doc.get("metadata", {}),
                "vector": vector, "vector_dim": len(vector),
                "embedding": doc.get("source") or self.embedding_kind}
    
    async def _count(self) -> Dict:
        """Count documents"""
        return {"count": len(await self._entries()), "collection": self.collection,
                "backend": self.backend}
    
    def health(self) -> Dict[str, Any]:
        """Health check"""
        h = {"name": self.name, "version": self.version}
        h["backend"] = self.backend
        h["collection"] = self.collection
        h["documents"] = len(self._index.get(self.collection, {}))
        h["embedding"] = self.embedding_kind
        h["retrieval"] = self.retrieval_kind
        h["embedding_model"] = self.embedding_model
        return h
