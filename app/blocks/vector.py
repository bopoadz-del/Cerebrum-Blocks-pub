"""Vector Block - Semantic search with embeddings"""

from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
import hashlib
import numpy as np


class VectorBlock(UniversalBlock):
    """
    Vector Block - similarity search over embedded documents.

    Backends: ``local`` (this instance's in-process index, the default) and
    ``memory`` (entries kept in the memory block, shared by every caller of
    that memory block). Embeddings come from the sentence-transformers model
    named by ``embedding_model`` when the server loaded it at start-up;
    otherwise a deterministic hash embedding is used, and every result says
    which (``embedding``) -- hash scores are not semantic similarity.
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
    BACKENDS = ("local", "memory")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Vector id, embedding, or query', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['add', 'search', 'delete', 'get', 'count'], 'default': 'add'}],
        'quick_actions': [],
    }
    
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
        if input_data is None:
            input_data = {}
        elif isinstance(input_data, str):
            input_data = {"text": input_data, "query": input_data}
        if not isinstance(input_data, dict):
            return self._refuse(f"input must be an object (got {type(input_data).__name__})")
        action = params.get("action") or input_data.get("action")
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
    
    async def _add(self, data: Dict) -> Dict:
        """Add document to vector store"""
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._refuse("add requires 'text' (a non-empty string)")
        doc_id = data.get("id") or f"doc_{hashlib.sha256(text.encode()).hexdigest()[:12]}"
        if not isinstance(doc_id, str):
            return self._refuse("id must be a string")
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict):
            return self._refuse("metadata must be an object")
        entry = {"vector": self._embed(text), "text": text, "metadata": metadata}
        if self.backend == "local":
            self._index.setdefault(self.collection, {})[doc_id] = entry
        else:
            await self._mem({"action": "set", "key": self._key(doc_id), "value": entry, "ttl": 0})
        return {"added": True, "id": doc_id, "collection": self.collection,
                "backend": self.backend, "vector_dim": len(entry["vector"]),
                "embedding": self.embedding_kind}
    
    async def _search(self, data: Dict) -> Dict:
        """Similarity search"""
        query = data.get("query")
        if not isinstance(query, str) or not query.strip():
            return self._refuse("search requires 'query' (a non-empty string)")
        top_k = data.get("top_k", 5)
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            return self._refuse("top_k must be a positive integer")
        threshold = data.get("threshold", 0.5)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            return self._refuse("threshold must be a number")

        query_vec = self._embed(query)
        results = []
        for doc_id, doc in (await self._entries()).items():
            score = self._cosine_similarity(query_vec, doc.get("vector") or [])
            if score >= threshold:
                text = doc.get("text", "")
                results.append({
                    "id": doc_id,
                    "score": score,
                    "text": text if len(text) <= 200 else text[:200] + "...",
                    "metadata": doc.get("metadata", {}),
                })
        results.sort(key=lambda x: x["score"], reverse=True)
        return {
            "query": query,
            "results": results[:top_k],
            "total_found": len(results),
            "collection": self.collection,
            "embedding": self.embedding_kind,
        }
    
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
        return {"id": doc_id, "text": doc.get("text"), "metadata": doc.get("metadata", {})}
    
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
        h["embedding_model"] = self.embedding_model
        return h
