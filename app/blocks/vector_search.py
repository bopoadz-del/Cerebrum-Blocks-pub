"""Vector Search Block - In-memory TF-IDF semantic search (no ChromaDB required)"""

import uuid
from typing import Any, Dict, List

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

# Module-level in-memory store: {collection_name: {"docs": [], "ids": [], "metas": []}}
_STORE: Dict[str, Dict] = {}


def _ensure_collection(name: str):
    if name not in _STORE:
        _STORE[name] = {"docs": [], "ids": [], "metas": []}


def _search_collection(collection: str, query: str, n: int) -> List[Dict]:
    col = _STORE.get(collection, {})
    docs = col.get("docs", [])
    if not docs:
        return []

    corpus = docs + [query]
    # Use char-level n-grams for better recall on short phrases
    vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), max_features=512, sublinear_tf=True)
    try:
        tfidf = vec.fit_transform(corpus).toarray()
    except ValueError:
        return []

    query_vec = tfidf[-1]
    doc_vecs = tfidf[:-1]
    scores = cosine_similarity(query_vec.reshape(1, -1), doc_vecs)[0]

    top_indices = np.argsort(scores)[::-1][:n]
    results = []
    for i in top_indices:
        results.append({
            "id": col["ids"][i],
            "text": docs[i],
            "score": round(float(scores[i]), 4),
            "metadata": col["metas"][i],
        })
    return results


class VectorSearchBlock(UniversalBlock):
    """In-memory semantic search via TF-IDF cosine similarity"""

    name = "vector_search"
    version = "2.0"
    description = "Semantic search over in-memory document collections — no external DB needed"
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
    }

    OPERATIONS = ("search", "add", "list", "create_collection", "list_collections",
                  "count", "delete_collection")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list', 'list_collections', 'count')
    MAX_RESULTS = 20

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
            results = _search_collection(collection, query, n)
            return {
                "status": "success",
                "operation": "search",
                "collection": collection,
                "query": query,
                "results": results,
                "total": len(results),
            }

        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": operation}
