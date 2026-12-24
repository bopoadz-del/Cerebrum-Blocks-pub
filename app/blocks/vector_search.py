"""Vector Search Block - TF-IDF similarity search (no ChromaDB required)

The collections are kept in the block's file (``store_path`` in its config, or DATA_DIR), so the next call and the next
process know them. Without one they live in this process alone and the answer says so."""

import uuid
from typing import Any, Dict, List

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind
from app.core.kept import kept, place
from app.core.one_call import one_call

# Where no file is named: {collection_name: {"docs": [], "ids": [], "metas": []}}, for the life of this process.
_STORE: Dict[str, Dict] = {}


def _search_collection(col: Dict, query: str, n: int) -> List[Dict]:
    docs = col.get("docs", [])
    if not docs:
        return []

    corpus = docs + [query]
    # Use char-level n-grams for better recall on short phrases
    # Every word part counts: with only the most frequent ones a rare word, the one that tells texts apart, is lost.
    vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)
    try:
        tfidf = vec.fit_transform(corpus)  # stays sparse: few parts of all stand in one text
    except ValueError:
        return []

    scores = cosine_similarity(tfidf[len(docs)], tfidf[:len(docs)])[0]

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
    """Similarity search via TF-IDF: texts that share words and word parts, not texts of one meaning"""

    name = "vector_search"
    version = "2.0"
    description = (
        "Similarity search (TF-IDF over word parts) over document collections it keeps in its own file; "
        "no external DB needed"
    )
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
    keeps = ("_collections",)

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._collections: Dict[str, Dict] = {} if place(self) else _STORE

    @staticmethod
    def _refuse(error: str, operation: Any = None) -> Dict:
        out = {"status": "error", "error": error}
        if operation is not None:
            out["operation"] = operation
        return out

    def _documents(self, input_data: Any, said: Dict):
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
            given = said.get(key)
            if given is None:
                continue
            if not isinstance(given, list) or len(given) != len(texts):
                return None, None, None, f"{key} must be a list with one entry per document"
            column[:] = given
        given = [doc_id for doc_id in ids if doc_id is not None]
        if len(set(map(str, given))) != len(given):
            return None, None, None, "two documents of this call have the same id"
        for i, doc_id in enumerate(ids):
            if doc_id is None:
                ids[i] = str(uuid.uuid4())
            elif not isinstance(doc_id, str) or not doc_id:
                return None, None, None, f"document {i}: id must be a non-empty string"
        if any(not isinstance(m, dict) for m in metas):
            return None, None, None, "metadatas must be objects"
        return texts, ids, metas, None

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        # a sister block calls process() itself; within execute() the file is already held
        async with kept(self):
            return self._process(input_data, params)

    def _process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        data = input_data if isinstance(input_data, dict) else {}
        said = one_call(data, params, same=(("operation", "action"), ("n_results", "top_k")))
        store = self._collections
        operation = said.get("operation") or "search"
        if operation not in self.OPERATIONS:
            return self._refuse(
                f"Unknown operation: {operation}. Use: {', '.join(self.OPERATIONS)}", operation
            )
        collection = said.get("collection", "default")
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
        elif isinstance(params.get("query"), str) and query != params["query"]:
            return self._refuse("query is said beside the input and differently in it", operation)
        if query is not None and not isinstance(query, str):
            if operation == "search":
                return self._refuse(f"query must be text (got {type(query).__name__})", operation)
            query = None

        n = said.get("n_results", 5)
        if operation in ("search", "list"):
            if isinstance(n, bool) or not isinstance(n, int) or n < 1:
                return self._refuse("n_results must be a positive integer", operation)

        try:
            if operation == "create_collection":
                name = collection if said.get("collection") or not isinstance(query, str) or not query.strip() else query.strip()
                store.setdefault(name, {"docs": [], "ids": [], "metas": []})
                return {"status": "success", "operation": "create_collection", "collection": name}

            if operation == "list_collections":
                # a product that says its collection beside the input shows no other
                names = [name for name in store if not params.get("collection") or name == collection]
                return {
                    "status": "success",
                    "operation": "list_collections",
                    "collections": names,
                    "count": len(names),
                }

            if operation == "count":
                col = store.get(collection)
                return {
                    "status": "success",
                    "operation": "count",
                    "collection": collection,
                    "count": len(col["docs"]) if col else 0,
                }

            if operation == "add":
                texts, ids, metas, problem = self._documents(input_data, said)
                if problem:
                    return self._refuse(problem, operation)
                col = store.setdefault(collection, {"docs": [], "ids": [], "metas": []})
                replaced = [doc_id for doc_id in ids if doc_id in col["ids"]]
                for doc_id in replaced:
                    at = col["ids"].index(doc_id)
                    for column in col.values():
                        del column[at]
                col["docs"].extend(texts)
                col["ids"].extend(ids)
                col["metas"].extend(metas)
                return {
                    "status": "success",
                    "operation": "add",
                    "collection": collection,
                    "added": len(texts),
                    "replaced": replaced,
                    "ids": ids,
                    "total": len(col["docs"]),
                }

            if operation == "list":
                # The most recently added documents, newest first.
                col = store.get(collection) or {"docs": [], "ids": [], "metas": []}
                newest = list(range(len(col["docs"])))[::-1][:n]
                return {
                    "status": "success",
                    "operation": "list",
                    "collection": collection,
                    "documents": [
                        {"id": col["ids"][i], "text": col["docs"][i], "metadata": col["metas"][i]}
                        for i in newest
                    ],
                    "returned": len(newest),
                    "total": len(col["docs"]),
                }

            if operation == "delete_collection":
                if collection in store:
                    del store[collection]
                    return {"status": "success", "operation": "delete_collection", "collection": collection}
                return self._refuse(f"Collection '{collection}' not found", operation)

            # search
            if not isinstance(query, str) or not query.strip():
                return self._refuse("Query text required for search", operation)
            col = store.get(collection) or {}
            results = _search_collection(col, query, n)
            return {
                "status": "success",
                "operation": "search",
                "collection": collection,
                "query": query,
                "results": results,
                "total": len(results),
                "searched": len(col.get("docs", [])),
            }

        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": operation}
