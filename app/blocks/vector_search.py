"""Vector Search Block - in-memory document search (no external DB required).

A query is ranked by a word-level BM25 retriever built from the collection's
own texts (``app.core.lexical_retrieval``): it needs no network and no model.
When the server loaded the shared sentence-transformers model at start-up,
the model's cosine ranking is fused with the BM25 ranking (reciprocal rank
fusion). Each retriever keeps only documents above its relevance floor
(``min_coverage`` for BM25, ``min_similarity`` for the model), so a question
the collection does not answer returns no results and says why
(``empty_reason``). Every hit carries the document's own id and metadata.
"""

import uuid
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from app.core.lexical_retrieval import (
    DEFAULT_MIN_COVERAGE, LexicalIndex, reciprocal_rank_fusion, valid_fraction,
)
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

# Module-level in-memory store:
# {collection_name: {"docs": [], "ids": [], "metas": [], "vecs": [], "lexical": index|None}}
_STORE: Dict[str, Dict] = {}

#: Default cosine floor for a semantic (model) match.
DEFAULT_MIN_SIMILARITY = 0.5


def _ensure_collection(name: str):
    if name not in _STORE:
        _STORE[name] = {"docs": [], "ids": [], "metas": [], "vecs": [], "lexical": None}


def _lexical_index(col: Dict) -> LexicalIndex:
    """The collection's BM25 index, rebuilt after documents were added."""
    index = col.get("lexical")
    if index is None or index.size != len(col["docs"]):
        index = LexicalIndex(col["docs"])
        col["lexical"] = index
    return index


def _semantic_scores(col: Dict, query: str, embedder, floor: float) -> Dict[int, float]:
    """{position: cosine} of the documents at or above ``floor``."""
    vecs = col.setdefault("vecs", [])
    missing = list(range(len(vecs), len(col["docs"])))
    if missing:
        encoded = embedder.encode([col["docs"][i] for i in missing])
        vecs.extend(np.asarray(v, dtype=float) for v in encoded)
    q = np.asarray(embedder.encode(query), dtype=float)
    qn = np.linalg.norm(q)
    out = {}
    for i, v in enumerate(vecs):
        denom = qn * np.linalg.norm(v)
        score = float(np.dot(q, v) / denom) if denom and v.shape == q.shape else 0.0
        if score >= floor:
            out[i] = score
    return out


def _search_collection(collection: str, query: str, n: int,
                       min_coverage: float = DEFAULT_MIN_COVERAGE,
                       embedder=None, model_name: Optional[str] = None,
                       min_similarity: float = DEFAULT_MIN_SIMILARITY
                       ) -> Tuple[List[Dict], Dict[str, Any]]:
    """(hits, facts about the search: retrieval path, floors, why empty)."""
    col = _STORE.get(collection)
    facts: Dict[str, Any] = {
        "retrieval": (f"hybrid_rrf(model:{model_name}+{LexicalIndex.kind})"
                      if embedder is not None else LexicalIndex.kind),
        "min_coverage": min_coverage,
    }
    if embedder is not None:
        facts["min_similarity"] = min_similarity
    if not col or not col["docs"]:
        facts["empty_reason"] = f"collection {collection!r} holds no documents"
        return [], facts

    lexical, why_empty = _lexical_index(col).search(query, min_coverage)
    by_pos = {h["index"]: h for h in lexical}

    if embedder is None:
        scored = [(h["index"], h["score"]) for h in lexical]
        semantic: Dict[int, float] = {}
    else:
        semantic = _semantic_scores(col, query, embedder, min_similarity)
        fused = reciprocal_rank_fusion([
            sorted(semantic, key=lambda i: -semantic[i]),
            [h["index"] for h in lexical],
        ])
        scored = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))

    results = []
    for i, score in scored[:n]:
        hit = {
            "id": col["ids"][i],
            "text": col["docs"][i],
            "score": round(float(score), 4),
            "metadata": col["metas"][i],
        }
        if i in by_pos:
            hit["lexical_score"] = round(by_pos[i]["score"], 4)
            hit["coverage"] = round(by_pos[i]["coverage"], 4)
        if i in semantic:
            hit["semantic_score"] = round(semantic[i], 4)
        results.append(hit)
    if not results:
        facts["empty_reason"] = (
            why_empty if embedder is None else
            f"{why_empty}; and no document reaches cosine similarity {min_similarity}")
    return results, facts


class VectorSearchBlock(UniversalBlock):
    """In-memory document search: BM25 offline, fused with the embedding
    model when the server loaded one."""

    name = "vector_search"
    version = "2.0"
    description = ("Search over in-memory document collections — word-level BM25 offline, "
                   "fused with an embedding model when one is loaded; no external DB needed")
    layer = 2
    tags = ["ai", "core", "vector", "search"]
    requires = []

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "Search knowledge base...",
            "multiline": False,
        },
        "output": {
            "type": "list",
            "fields": [{"name": "results", "type": "array", "label": "Matches"}],
        },
        "quick_actions": [
            {"icon": "🔍", "label": "Search Docs", "prompt": "Search for similar documents about"}
        ],
        "input_fields": [
            {"name": "min_coverage", "type": "number", "actions": ["search"],
             "default": DEFAULT_MIN_COVERAGE,
             "label": "Lexical relevance floor, 0..1: the share of the query's term weight "
                      "(idf) a document must match to be returned; a question the "
                      "collection does not answer returns no results"},
            {"name": "min_similarity", "type": "number", "actions": ["search"],
             "default": DEFAULT_MIN_SIMILARITY,
             "label": "Cosine floor of a semantic match, used only when an embedding "
                      "model is loaded"},
        ],
    }

    OPERATIONS = ("search", "add", "list", "create_collection", "list_collections",
                  "count", "delete_collection")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list', 'list_collections', 'count')
    MAX_RESULTS = 20

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The shared sentence-transformers model, set at server start-up
        # (never offline / in CI); None means BM25 alone.
        self._embedder = None
        self._embedder_name: Optional[str] = None

    async def _legacy_initialize(self):
        """Use the shared embedding model when the server can load it."""
        import os

        from app.core.vector_store import embeddings_offline, get_embedding_model

        if embeddings_offline():
            return True
        try:
            self._embedder = get_embedding_model()
            self._embedder_name = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
        except Exception:
            self._embedder = None
        return True

    @property
    def retrieval_kind(self) -> str:
        if self._embedder is not None:
            return f"hybrid_rrf(model:{self._embedder_name}+{LexicalIndex.kind})"
        return LexicalIndex.kind

    @staticmethod
    def _refuse(error: str, operation: Any = None) -> Dict:
        out = {"status": "error", "error": error}
        if operation is not None:
            out["operation"] = operation
        return out

    def _documents(self, input_data: Any, params: Dict):
        """(texts, ids, metadatas, None) or (None, None, None, problem).

        Documents are strings or objects with a "text" (and optional "id" /
        "metadata"); ids/metadatas params, when given, align one per document.
        """
        if isinstance(input_data, dict):
            # InputAdapter wraps lists as {"items": [...]}
            raw = None
            for key in ("documents", "items", "texts"):
                if input_data.get(key) is not None:
                    raw = input_data[key]
                    break
            if raw is None and input_data.get("text") is not None:
                raw = [input_data]
        else:
            raw = input_data
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list) or not raw:
            return None, None, None, "No documents provided. Pass list or {documents: [...]}"
        texts, ids, metas = [], [], []
        for i, doc in enumerate(raw):
            if isinstance(doc, str):
                text, doc_id, meta = doc, None, {}
            elif isinstance(doc, dict) and isinstance(doc.get("text"), str):
                text, doc_id, meta = doc["text"], doc.get("id"), doc.get("metadata") or {}
            else:
                return None, None, None, (
                    f"document {i} must be a string or an object with a 'text' string"
                )
            if not text.strip():
                return None, None, None, f"document {i} is empty"
            if not isinstance(meta, dict):
                return None, None, None, f"document {i}: metadata must be an object"
            texts.append(text)
            ids.append(doc_id)
            metas.append(meta)
        for key, column in (("ids", ids), ("metadatas", metas)):
            given = params.get(key)
            if given is None:
                continue
            if not isinstance(given, list) or len(given) != len(texts):
                return None, None, None, f"{key} must be a list with one entry per document"
            column[:] = given
        for i, doc_id in enumerate(ids):
            if doc_id is None:
                ids[i] = str(uuid.uuid4())
            elif not isinstance(doc_id, str) or not doc_id:
                return None, None, None, f"document {i}: id must be a non-empty string"
        if any(not isinstance(m, dict) for m in metas):
            return None, None, None, "metadatas must be objects"
        return texts, ids, metas, None

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        data = input_data if isinstance(input_data, dict) else {}
        operation = params.get("operation") or params.get("action") or data.get("operation") or "search"
        if operation not in self.OPERATIONS:
            return self._refuse(
                f"Unknown operation: {operation}. Use: {', '.join(self.OPERATIONS)}", operation
            )
        collection = params.get("collection", data.get("collection", "default"))
        if not isinstance(collection, str) or not collection.strip():
            return self._refuse("collection must be a non-empty string", operation)

        query: Any = None
        if isinstance(input_data, str):
            query = input_data
        elif isinstance(input_data, dict):
            for key in ("query", "text", "input"):
                if input_data.get(key) is not None:
                    query = input_data[key]
                    break
        if query is None:
            query = params.get("query")
        if query is not None and not isinstance(query, str):
            if operation == "search":
                return self._refuse(f"query must be text (got {type(query).__name__})", operation)
            query = None

        n = params.get("n_results", params.get("top_k", data.get("n_results", 5)))
        if operation in ("search", "list"):
            if isinstance(n, bool) or not isinstance(n, int) or n < 1:
                return self._refuse("n_results must be a positive integer", operation)
            n = min(n, self.MAX_RESULTS)

        try:
            if operation == "create_collection":
                name = query.strip() if isinstance(query, str) and query.strip() else collection
                _ensure_collection(name)
                return {"status": "success", "operation": "create_collection", "collection": name}

            if operation == "list_collections":
                return {
                    "status": "success",
                    "operation": "list_collections",
                    "collections": list(_STORE.keys()),
                    "count": len(_STORE),
                }

            if operation == "count":
                col = _STORE.get(collection)
                return {
                    "status": "success",
                    "operation": "count",
                    "collection": collection,
                    "count": len(col["docs"]) if col else 0,
                }

            if operation == "add":
                texts, ids, metas, problem = self._documents(input_data, params)
                if problem:
                    return self._refuse(problem, operation)
                _ensure_collection(collection)
                col = _STORE[collection]
                col["docs"].extend(texts)
                col["ids"].extend(ids)
                col["metas"].extend(metas)
                return {
                    "status": "success",
                    "operation": "add",
                    "collection": collection,
                    "added": len(texts),
                    "ids": ids,
                    "total": len(col["docs"]),
                }

            if operation == "list":
                # The most recently added documents, newest first.
                col = _STORE.get(collection) or {"docs": [], "ids": [], "metas": []}
                newest = list(range(len(col["docs"])))[::-1][:n]
                return {
                    "status": "success",
                    "operation": "list",
                    "collection": collection,
                    "documents": [
                        {"id": col["ids"][i], "text": col["docs"][i], "metadata": col["metas"][i]}
                        for i in newest
                    ],
                    "total": len(col["docs"]),
                }

            if operation == "delete_collection":
                if collection in _STORE:
                    del _STORE[collection]
                    return {"status": "success", "operation": "delete_collection", "collection": collection}
                return self._refuse(f"Collection '{collection}' not found", operation)

            # search
            if not isinstance(query, str) or not query.strip():
                return self._refuse("Query text required for search", operation)
            floors = {}
            for key, default in (("min_coverage", DEFAULT_MIN_COVERAGE),
                                 ("min_similarity", DEFAULT_MIN_SIMILARITY)):
                floors[key], problem = valid_fraction(
                    params.get(key, data.get(key, default)), key)
                if problem:
                    return self._refuse(problem, operation)
            results, facts = _search_collection(
                collection, query, n, floors["min_coverage"], self._embedder,
                self._embedder_name, floors["min_similarity"])
            return {
                "status": "success",
                "operation": "search",
                "collection": collection,
                "query": query,
                "results": results,
                "total": len(results),
                **facts,
            }

        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": operation}
