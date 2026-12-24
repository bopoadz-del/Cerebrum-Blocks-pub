"""RAG Knowledge Block v2 — Ask questions across all stored captures and swarm runs.

Retrieval-Augmented Generation:
  Question → Vector search → Top-k chunks → LLM synthesis → Cited answer
"""

import os
import json
from typing import Any, Dict, List, Optional

from app.core.one_call import one_call as agree
from app.core.universal_base import UniversalBlock, result_is_refusal
from app.core.typed_block import TypedBlock, Schema, ContentType
from app.core import vector_store
from app.core.answer_contract import (
    SOURCE_CLASS_KEY,
    AnswerContractViolation,
    coverage_line,
    emit_chunk,
    forbid_does_not_exist_claim,
    render_source_class,
    source_class_of,
)
from app.core.http_errors import UNAVAILABLE

import logging

logger = logging.getLogger(__name__)


class KnowledgeBlock(TypedBlock):
    """Knowledge retrieval and synthesis engine."""

    name = "knowledge"
    version = "2.0.0"
    description = (
        "Ask questions across stored captures and swarm runs using RAG. The collection or project named beside the "
        "input is the only one read; without one the block's default collections are read"
    )
    layer = 3
    tags = ["knowledge", "rag", "retrieval", "qa", "memory", "ai"]
    requires = ["vector_search"]

    input_schema = Schema(
        content_type=ContentType.TEXT,
        required_fields=[],
        optional_fields=["question", "query", "text", "collections", "collection", "top_k",
                         "llm_provider", "n_docs", "project_id", "corpus_total", "documents_indexed"],
        format_hints={}
    )

    # Only "status" is guaranteed by every action (ask/search/summarize);
    # "answer" is produced by ask only, so the contract matches reality.
    output_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["status"],
        optional_fields=["answer", "sources", "confidence", "query", "chunks_retrieved", "results",
                         "summary", "total_found", "project_id", "collection", "documents_summarized",
                         "grounded", "coverage_line", "source_class_rendered", "error"],
        format_hints={}
    )

    accepted_input_types = ["Text", "Question", "JSON"]
    produced_output_types = ["JSON", "Answer", "SearchResults"]

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        if isinstance(input_data, str):
            input_data = {"question": input_data}
        return await super().execute(input_data, params)

    default_config = {
        "llm_provider": "kimi",
        # Optional HTTP vector DB, used only when the vector_search block
        # cannot be resolved. Operator configuration, never caller-settable.
        "vector_db_url": os.getenv("VECTOR_DB_URL", ""),
        "default_top_k": 5,
        "default_collections": ["cerebrum_captures", "cerebrum_swarm"],
    }

    ACTIONS = ("ask", "search", "summarize")
    # Kimi (Moonshot) is the only LLM provider wired (app.core.llm_config).
    PROVIDERS = ("kimi", "moonshot")
    QUERY_FIELDS = ("question", "query", "text")
    SCOPES = ("collections", "collection", "project_id")
    MAX_TOP_K = 50

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "Ask a question about your knowledge base...",
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "answer", "type": "text", "label": "Answer"},
                {"name": "sources", "type": "json", "label": "Sources"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": ["ask", "search", "summarize"],
                "default": "ask",
            },
            {"name": "top_k", "type": "number", "label": "Top K", "default": 5},
        ],
        "quick_actions": [
            {"icon": "❓", "label": "Ask Question", "prompt": "Ask about your data"},
            {"icon": "🔍", "label": "Search Only", "prompt": "Search knowledge base"},
            {"icon": "📝", "label": "Summarize", "prompt": "Summarize recent captures"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        if isinstance(input_data, str):
            input_data = {"question": input_data}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error",
                    "error": f"knowledge input must be a question or an object, got {type(input_data).__name__}"}
        # Which documents may be read is one decision under three names: where
        # the product makes it, the request neither adds another nor widens it.
        beside = {k: v for k, v in params.items() if k != "input"}
        if any(beside.get(name) for name in self.SCOPES):
            other = [name for name in self.SCOPES if (input_data or {}).get(name) and not beside.get(name)]
            if other:
                return {"status": "error", "error": f"what may be read is said beside the input; the request cannot name {other[0]}"}
        # Options may arrive in params or in the input object; None is absent.
        input_data = opts = agree(input_data, beside, same=[self.QUERY_FIELDS])
        action = opts.get("action") or "ask"
        if action == "summarize" and opts.get("project_id") and not opts.get("collection"):
            return {"status": "error", "error": "summarize reads a collection, not a project; name one in 'collection'"}
        if action == "summarize" and beside.get("collections") and not beside.get("collection"):
            held = beside["collections"]
            if not isinstance(held, list) or len(held) != 1:
                return {"status": "error", "error": "summarize reads one collection: name it in 'collection' beside the input"}
            opts["collection"] = held[0]
        elif action != "summarize" and opts.get("collection") and not opts.get("collections"):
            opts["collections"] = [opts["collection"]]
        if action not in self.ACTIONS:
            return {"status": "error", "error": f"Unknown action: {action}",
                    "valid_actions": list(self.ACTIONS)}
        problem = self._check_options(opts, action)
        if problem:
            return {"status": "error", "error": problem}

        if action == "ask":
            return await self._ask(input_data or {}, opts)
        elif action == "search":
            return await self._search_only(input_data or {}, opts)
        return await self._summarize_collection(opts)

    def _check_options(self, opts: Dict, action: str) -> Optional[str]:
        for key in ("top_k", "n_docs"):
            if key in opts:
                value = opts[key]
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= self.MAX_TOP_K:
                    return f"{key} must be an integer between 1 and {self.MAX_TOP_K}"
        if "collections" in opts:
            cols = opts["collections"]
            if not isinstance(cols, list) or not cols or not all(isinstance(c, str) and c.strip() for c in cols):
                return "collections must be a non-empty list of collection names"
        if "collection" in opts and (not isinstance(opts["collection"], str) or not opts["collection"].strip()):
            return "collection must be a non-empty string"
        if "project_id" in opts and (not isinstance(opts["project_id"], (str, int))
                                     or isinstance(opts["project_id"], bool)
                                     or not str(opts["project_id"]).strip()):
            return "project_id must be a non-empty string"
        provider = opts.get("llm_provider")
        if provider is not None and (not isinstance(provider, str) or provider.strip().lower() not in self.PROVIDERS):
            return f"llm_provider must be one of {', '.join(self.PROVIDERS)} (the only provider wired)"
        return None

    def _query_of(self, data: Any) -> Any:
        """(query, None) or (None, problem): the question text, never str(dict)."""
        if isinstance(data, str):
            data = {"question": data}
        if not isinstance(data, dict):
            return None, f"knowledge requires a question (got {type(data).__name__})"
        for field in self.QUERY_FIELDS:
            value = data.get(field)
            if value is None:
                continue
            if not isinstance(value, str):
                return None, f"'{field}' must be a string (got {type(value).__name__})"
            if value.strip():
                return value.strip(), None
        if set(data) & {"items", "data"} and not set(data) & set(self.QUERY_FIELDS):
            raw = data.get("items", data.get("data"))
            return None, f"knowledge requires a question as text (got {type(raw).__name__})"
        return None, "knowledge requires a question in 'question', 'query' or 'text'"

    # ── Core RAG: Ask ──────────────────────────────────────────────────────────

    async def _ask(self, question: Any, params: Dict) -> Dict:
        query, problem = self._query_of(question)
        if problem:
            return {"status": "error", "error": problem}
        top_k = params.get("top_k") or self.config.get("default_top_k", 5)
        llm_provider = params.get("llm_provider") or self.config.get("llm_provider", "kimi")

        # Prefer the pgvector-backed project corpus when a project_id is given.
        project_id = params.get("project_id")
        if project_id:
            return await self._ask_pgvector(
                query, str(project_id), top_k, llm_provider, params
            )

        # Legacy collection path (vector_search dependency / HTTP vector DB)
        collections = params.get("collections") or self.config.get("default_collections", ["cerebrum_captures"])
        all_chunks, failure, unread = await self._retrieve(query, collections, top_k)
        if failure:
            # Retrieval did not happen: that is not "nothing relevant".
            return {"status": "error", "error": failure, "error_kind": UNAVAILABLE}

        if not all_chunks:
            return {
                "status": "success",
                "answer": "I don't have any relevant information in my knowledge base.",
                "sources": [],
                "confidence": 0.0,
                **unread,
            }

        # 2. Deduplicate and rank
        all_chunks.sort(key=lambda x: x.get("score", 0), reverse=True)
        top_chunks = all_chunks[:top_k]

        # 3. Build context for LLM
        context_parts = []
        source_map = {}
        for idx, chunk in enumerate(top_chunks):
            doc_id = chunk.get("id", f"chunk_{idx}")
            text = chunk.get("text", chunk.get("document", ""))
            meta = chunk.get("metadata", {}) if isinstance(chunk.get("metadata"), dict) else {}
            classified = source_class_of(chunk) or source_class_of(meta)
            class_line = ""
            if classified:
                try:
                    emitted = emit_chunk({**chunk, "metadata": {**meta, SOURCE_CLASS_KEY: classified}})
                    meta = emitted.get("metadata", meta)
                    class_line = render_source_class(emitted)
                except AnswerContractViolation:
                    class_line = ""
            label = f"[Source {idx+1}]"
            if class_line:
                label = f"{label} {class_line}"
            context_parts.append(f"{label} {text}")
            source_entry = {
                "id": doc_id,
                "collection": chunk.get("collection", "unknown"),
                "score": chunk.get("score", 0),
                "metadata": meta,
            }
            if classified:
                source_entry[SOURCE_CLASS_KEY] = classified
                source_entry["source_class_line"] = class_line
            source_map[f"Source {idx+1}"] = source_entry

        context = "\n\n".join(context_parts)

        # 4. Synthesize with LLM
        system_prompt = (
            "You are a knowledge synthesis engine. Answer the user's question "
            "using ONLY the provided sources. Cite sources as [Source N]. "
            "If the sources don't contain the answer, say so. Be concise."
        )
        user_prompt = f"""Question: {query}

Sources:
{context}

Answer the question and cite sources.
"""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        answer_data = await self._llm_chat(messages, llm_provider)
        if answer_data.get("status") == "error":
            return {
                "status": "error",
                "error": answer_data.get("error", "LLM synthesis failed"),
                "sources": [],
                "confidence": 0.0,
            }
        answer_text = answer_data.get("content", "")
        answer_text = self._honest_answer(answer_text, params)

        # 5. Extract cited sources from answer
        cited_sources = self._extract_citations(answer_text, source_map)

        payload = {
            "status": "success",
            "answer": answer_text,
            "sources": cited_sources,
            "confidence": self._compute_confidence(top_chunks),
            "query": query,
            "chunks_retrieved": len(top_chunks),
            **unread,
        }
        payload.update(self._coverage_fields(params, retrieved=len(top_chunks)))
        return payload

    async def _ask_pgvector(
        self,
        query: str,
        project_id: str,
        top_k: int,
        llm_provider: str,
        params: Dict,
    ) -> Dict:
        """RAG path backed by the pgvector store.

        When no LLM API key is configured, returns an honest grounded answer
        built directly from the highest-scoring retrieved chunk.
        """
        if vector_store._pool_unavailable():
            return {
                "status": "error",
                "error": "project knowledge store unavailable (pgvector pool not initialised; set DATABASE_URL)",
                "error_kind": UNAVAILABLE,
                "project_id": project_id,
            }
        results = await vector_store.search_vectors(
            project_id, query, top_k=top_k, threshold=0.3
        )
        if not results:
            return {
                "status": "success",
                "answer": "I don't have any relevant information in my knowledge base.",
                "sources": [],
                "confidence": 0.0,
                "project_id": project_id,
            }

        top = results[0]
        sources = [self._classified_source(r) for r in results]

        # Avoid cloud LLM dependency in local/no-key mode. Only emit a raw
        # chunk as the answer when the retrieval score is high enough that the
        # chunk is plausibly on-topic; otherwise answer honestly that we have
        # no relevant information.
        if not self._provider_has_key(llm_provider):
            grounded_confidence_threshold = 0.6
            if top["score"] < grounded_confidence_threshold:
                return {
                    "status": "success",
                    "answer": "I don't have any relevant information in my knowledge base.",
                    "sources": [],
                    "confidence": top["score"],
                    "query": query,
                    "chunks_retrieved": len(results),
                    "project_id": project_id,
                    "grounded": True,
                }
            return {
                "status": "success",
                "answer": top["content"],
                "sources": sources,
                "confidence": top["score"],
                "query": query,
                "chunks_retrieved": len(results),
                "project_id": project_id,
                "grounded": True,
            }

        context = "\n\n".join(
            self._source_context_line(i + 1, r) for i, r in enumerate(results)
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a knowledge synthesis engine. Answer using ONLY the "
                    "provided sources. Cite sources as [Source N]. If the sources "
                    "don't contain the answer, say so. Be concise."
                ),
            },
            {
                "role": "user",
                "content": f"Question: {query}\n\nSources:\n{context}\n\nAnswer the question and cite sources.",
            },
        ]
        answer_data = await self._llm_chat(messages, llm_provider)
        if answer_data.get("status") == "error":
            return {
                "status": "error",
                "error": answer_data.get("error", "LLM synthesis failed"),
                "sources": [],
                "confidence": 0.0,
                "project_id": project_id,
            }
        payload = {
            "status": "success",
            "answer": self._honest_answer(answer_data.get("content", ""), params),
            "sources": sources,
            "confidence": top["score"],
            "query": query,
            "chunks_retrieved": len(results),
            "project_id": project_id,
        }
        payload.update(self._coverage_fields(params, retrieved=len(results)))
        return payload

    # ── Search Only ────────────────────────────────────────────────────────────

    async def _search_only(self, query: Any, params: Dict) -> Dict:
        query_str, problem = self._query_of(query)
        if problem:
            return {"status": "error", "error": problem}
        top_k = params.get("top_k") or self.config.get("default_top_k", 5)
        project_id = params.get("project_id")

        if project_id:
            project_id = str(project_id)
            if vector_store._pool_unavailable():
                return {
                    "status": "error",
                    "error": "project knowledge store unavailable (pgvector pool not initialised; set DATABASE_URL)",
                    "error_kind": UNAVAILABLE,
                    "project_id": project_id,
                }
            results = await vector_store.search_vectors(
                project_id, query_str, top_k=top_k, threshold=0.3
            )
            return {
                "status": "success",
                "query": query_str,
                "project_id": project_id,
                "results": results[:top_k],
                "total_found": len(results),
            }

        collections = params.get("collections") or self.config.get("default_collections", ["cerebrum_captures"])
        all_results, failure, unread = await self._retrieve(query_str, collections, top_k)
        if failure:
            return {"status": "error", "error": failure, "error_kind": UNAVAILABLE}
        all_results.sort(key=lambda x: x.get("score", 0), reverse=True)
        return {
            "status": "success",
            "query": query_str,
            "results": all_results[:top_k],
            "total_found": len(all_results),
            **unread,
        }

    # ── Summarize Collection ───────────────────────────────────────────────────

    async def _summarize_collection(self, params: Dict) -> Dict:
        collection = params.get("collection") or "cerebrum_captures"
        n_docs = params.get("n_docs") or 10
        llm_provider = params.get("llm_provider") or self.config.get("llm_provider", "kimi")

        docs, failure = await self._list_collection_docs(collection, n_docs)
        if failure:
            return {"status": "error", "error": failure, "error_kind": UNAVAILABLE,
                    "collection": collection}
        if not docs:
            return {"status": "success", "summary": "No documents in collection.", "documents_summarized": 0}

        cut = sum(1 for d in docs if len(d.get("text", "")) > 1000)
        combined = "\n\n---\n\n".join([d.get("text", "")[:1000] for d in docs])
        messages = [
            {"role": "system", "content": "Summarize the following documents into 3-5 bullet points."},
            {"role": "user", "content": combined},
        ]

        result = await self._llm_chat(messages, llm_provider)
        if result.get("status") == "error":
            return {
                "status": "error",
                "error": result.get("error", "LLM summarization failed"),
                "documents_summarized": len(docs),
                "collection": collection,
            }
        summary = result.get("content", "")

        return {
            "status": "success",
            "summary": summary,
            "documents_summarized": len(docs),
            "only_first_1000_characters_of": cut,
            "newest_documents_only": len(docs) >= n_docs,
            "collection": collection,
        }

    # ── Vector Search ──────────────────────────────────────────────────────────

    async def _retrieve(self, query: str, collections: List[str], top_k: int):
        """Search every collection. Returns (chunks, failure, unread): failure is
        set only when no collection could be searched at all; unread names those
        that could not, for the answer."""
        chunks: List[Dict] = []
        failures: List[str] = []
        for collection in collections:
            results, failure = await self._search_vectors(query, collection, top_k)
            if failure:
                failures.append(f"{collection}: {failure}")
                continue
            for r in results:
                r["collection"] = collection
            chunks.extend(results)
        if failures and len(failures) == len(collections):
            return [], "retrieval failed: " + "; ".join(failures), {}
        return chunks, None, {"not_searched": failures} if failures else {}

    def _vector_block(self):
        try:
            return self.resolve_block("vector_search")
        except Exception as e:  # restricted / tier-gated resolution
            logger.warning("knowledge: vector_search block not resolvable: %s: %s",
                           type(e).__name__, e)
            return None

    async def _search_vectors(self, query: str, collection: str, n_results: int):
        """(results, None) or ([], failure) for one collection."""
        vector_block = self._vector_block()
        if vector_block is not None:
            result = await vector_block.process(
                {"query": query},
                {"operation": "search", "collection": collection, "n_results": n_results},
            )
            if not isinstance(result, dict) or result_is_refusal(result):
                error = result.get("error") if isinstance(result, dict) else None
                return [], f"vector_search refused: {error or 'no result'}"
            results = result.get("results")
            if not isinstance(results, list):
                return [], "vector_search returned no results list"
            return [dict(r) for r in results if isinstance(r, dict)], None

        # No vector_search block here: the operator's HTTP vector DB, if any.
        db_url = self.config.get("vector_db_url", "")
        if not db_url:
            return [], "no retrieval backend (vector_search block unavailable and VECTOR_DB_URL not set)"
        import httpx
        payload = {"collection": collection, "query": query, "n_results": n_results}
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(f"{db_url.rstrip('/')}/api/v1/collections/query", json=payload)
        except httpx.HTTPError as e:
            return [], f"vector DB unreachable: {type(e).__name__}"
        if resp.status_code != 200:
            return [], f"vector DB answered HTTP {resp.status_code}"
        try:
            results = resp.json().get("results", [])
        except ValueError:
            return [], "vector DB answered non-JSON"
        if not isinstance(results, list):
            return [], "vector DB returned no results list"
        return [r for r in results if isinstance(r, dict)], None

    async def _list_collection_docs(self, collection: str, n: int):
        """(most recent documents, None) or ([], failure)."""
        vector_block = self._vector_block()
        if vector_block is None:
            return [], "no document store (vector_search block unavailable)"
        result = await vector_block.process(
            None, {"operation": "list", "collection": collection, "n_results": n}
        )
        if not isinstance(result, dict) or result_is_refusal(result):
            error = result.get("error") if isinstance(result, dict) else None
            return [], f"vector_search refused: {error or 'no result'}"
        docs = result.get("documents")
        if not isinstance(docs, list):
            return [], "vector_search returned no documents list"
        return docs, None

    # ── LLM Routing ────────────────────────────────────────────────────────────

    async def _llm_chat(self, messages: List[Dict], provider: str = "kimi") -> Dict:
        import httpx
        from app.core.llm_config import _llm_config

        cfg = _llm_config()  # Kimi (Moonshot), OpenAI-compatible — the only provider
        api_key = os.getenv(cfg["env_key"], "") if cfg["env_key"] else ""
        if not api_key:
            return {"status": "error", "error": "Kimi API key not configured (set KIMI_API_KEY)", "error_kind": UNAVAILABLE}
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": cfg["default_model"],
            "messages": messages,
            "temperature": 0.3,
        }
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.post(cfg["url"], headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") == "length":
                return {"status": "error", "error": f"the model's answer was cut at its length limit after {len(content or '')} characters; it is not the whole answer"}
            if not isinstance(content, str) or not content.strip():
                return {"status": "error", "error": "the model answered nothing"}
            return {"content": content}
        except httpx.HTTPStatusError as e:
            return {"status": "error", "error": f"LLM provider answered HTTP {e.response.status_code}"}
        except httpx.HTTPError as e:
            return {"status": "error", "error": f"LLM provider unreachable: {type(e).__name__}",
                    "error_kind": UNAVAILABLE}
        except (KeyError, IndexError, TypeError, ValueError):
            return {"status": "error", "error": "LLM provider returned an unexpected response"}

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _classified_source(self, result: Dict) -> Dict:
        """A retrieved row with ``source_class`` lifted onto the citation."""
        meta = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        classified = source_class_of(result) or source_class_of(meta)
        source = {
            "chunk_id": result.get("chunk_id") or result.get("id"),
            "document_id": result.get("document_id"),
            "score": result.get("score"),
            "metadata": meta,
        }
        if classified:
            try:
                emitted = emit_chunk({**result, "metadata": {**meta, SOURCE_CLASS_KEY: classified}})
                source[SOURCE_CLASS_KEY] = emitted[SOURCE_CLASS_KEY]
                source["source_class_line"] = render_source_class(emitted)
                source["metadata"] = emitted.get("metadata", meta)
            except AnswerContractViolation:
                pass
        return source

    def _source_context_line(self, index: int, result: Dict) -> str:
        classified = source_class_of(result) or source_class_of(result.get("metadata") or {})
        prefix = f"[Source {index}]"
        if classified:
            prefix = f"{prefix} source_class: {classified}"
        return f"{prefix} {result.get('content', '')}"

    def _coverage_fields(self, params: Dict, retrieved: int) -> Dict:
        """K3: emit ``N of M indexed`` when the caller knows the corpus size."""
        total = params.get("corpus_total")
        if total is None and isinstance(params.get("input"), dict):
            total = params["input"].get("corpus_total")
        if total is None:
            return {
                "coverage_line": None,
                "source_class_rendered": True,
            }
        try:
            total_int = int(total)
            indexed = params.get("documents_indexed")
            indexed_int = int(indexed) if indexed is not None else retrieved
            return {
                "coverage_line": coverage_line(indexed_int, total_int),
                "source_class_rendered": True,
            }
        except (AnswerContractViolation, TypeError, ValueError):
            return {
                "coverage_line": None,
                "source_class_rendered": True,
            }

    def _honest_answer(self, answer_text: str, params: Dict) -> str:
        """K3: a does-not-exist claim is refused below 100% coverage."""
        total = params.get("corpus_total")
        indexed = params.get("documents_indexed")
        try:
            indexed_int = int(indexed) if indexed is not None else 0
            total_int = int(total) if total is not None else None
            return forbid_does_not_exist_claim(answer_text, indexed_int, total_int)
        except AnswerContractViolation:
            return (
                "I could not confirm this in the indexed sources "
                "(coverage is below 100%; a does-not-exist claim is prohibited)."
            )
        except (TypeError, ValueError):
            try:
                return forbid_does_not_exist_claim(answer_text, 0, None)
            except AnswerContractViolation:
                return (
                    "I could not confirm this in the indexed sources "
                    "(coverage is below 100%; a does-not-exist claim is prohibited)."
                )

    def _provider_has_key(self, provider: str = "kimi") -> bool:
        """Return True when Kimi (the only provider) has an API key available."""
        return bool(os.getenv("KIMI_API_KEY", "") or os.getenv("MOONSHOT_API_KEY", ""))

    def _extract_citations(self, answer: str, source_map: Dict) -> List[Dict]:
        """Extract which sources were actually cited in the answer."""
        cited = []
        for label, meta in source_map.items():
            if label in answer:
                cited.append(meta)
        return cited

    def _compute_confidence(self, chunks: List[Dict]) -> float:
        if not chunks:
            return 0.0
        scores = [c.get("score", 0) for c in chunks if c.get("score") is not None]
        if not scores:
            return 0.5
        avg = sum(scores) / len(scores)
        return round(min(avg, 1.0), 2)
