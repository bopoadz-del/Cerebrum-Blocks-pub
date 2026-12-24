"""Knowledge + vector_search contract.

knowledge retrieves through the vector_search block resolved standalone and
reads its answer shape correctly; a retrieval that did not happen is an
error, never "I don't have any relevant information"; the question is taken
from the question/query/text field, never str(dict); malformed input and
unwired providers are refused. vector_search accepts the document objects it
documents, keeps ids/metadata aligned, and lists a collection's documents.
"""

import sys
import uuid

import pytest

from app.blocks.knowledge import KnowledgeBlock
from app.blocks.vector_search import VectorSearchBlock


@pytest.fixture
def standalone(monkeypatch):
    """The Store container: no API server module, no LLM key."""
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)


@pytest.fixture
def collection():
    return f"kc_{uuid.uuid4().hex[:10]}"


async def _seed(collection, docs):
    env = await VectorSearchBlock().execute(docs, {"operation": "add", "collection": collection})
    assert env["status"] == "success", env
    return env["result"]


DOCS = [
    {"text": "Concrete must be moist-cured for seven days after placement.", "metadata": {"page": 4}},
    {"text": "Steel reinforcement cover is 40 mm for exposed faces.", "metadata": {"page": 9}},
]


@pytest.mark.asyncio
async def test_search_reads_vector_search_results(standalone, collection):
    await _seed(collection, DOCS)
    env = await KnowledgeBlock().execute(
        {"query": "how long is concrete cured"}, {"action": "search", "collections": [collection]}
    )
    assert env["status"] == "success", env
    results = env["result"]["results"]
    assert results and results[0]["text"].startswith("Concrete must be moist-cured")
    assert results[0]["metadata"] == {"page": 4}
    assert results[0]["collection"] == collection


@pytest.mark.asyncio
async def test_ask_with_sources_but_no_llm_key_is_refused(standalone, collection):
    await _seed(collection, DOCS)
    env = await KnowledgeBlock().execute(
        "how long is concrete cured?", {"action": "ask", "collections": [collection]}
    )
    assert env["status"] == "error"
    assert "KIMI_API_KEY" in env["result"]["error"]


@pytest.mark.asyncio
async def test_ask_synthesises_from_retrieved_sources(standalone, collection, monkeypatch):
    await _seed(collection, DOCS)
    block = KnowledgeBlock()
    seen = {}

    async def fake_llm(messages, provider="kimi"):
        seen["prompt"] = messages[-1]["content"]
        return {"content": "Seven days of moist curing [Source 1]."}

    monkeypatch.setattr(block, "_llm_chat", fake_llm)
    env = await block.execute({"question": "how long is concrete cured?"},
                              {"action": "ask", "collections": [collection]})
    assert env["status"] == "success", env
    inner = env["result"]
    assert "moist-cured for seven days" in seen["prompt"]
    assert inner["answer"].startswith("Seven days")
    assert inner["sources"] and inner["sources"][0]["collection"] == collection


@pytest.mark.asyncio
async def test_empty_collection_is_an_honest_no_information_answer(standalone, collection):
    env = await KnowledgeBlock().execute("anything?", {"action": "ask", "collections": [collection]})
    assert env["status"] == "success", env
    assert env["result"]["sources"] == []


@pytest.mark.asyncio
async def test_retrieval_that_could_not_run_is_an_error(standalone, collection, monkeypatch):
    block = KnowledgeBlock(None, {"vector_db_url": ""})
    monkeypatch.setattr(block, "resolve_block", lambda name: None)
    for action in ("ask", "search", "summarize"):
        env = await block.execute({"question": "anything?", "collection": collection},
                                  {"action": action, "collections": [collection]})
        assert env["status"] == "error", (action, env)


@pytest.mark.asyncio
async def test_project_path_without_a_vector_store_is_an_error(standalone):
    env = await KnowledgeBlock().execute("anything?", {"action": "ask", "project_id": "proj-1"})
    assert env["status"] == "error"
    assert "unavailable" in env["result"]["error"]


@pytest.mark.asyncio
async def test_summarize_lists_the_collection_and_uses_the_llm(standalone, collection, monkeypatch):
    await _seed(collection, DOCS)
    block = KnowledgeBlock()
    seen = {}

    async def fake_llm(messages, provider="kimi"):
        seen["docs"] = messages[-1]["content"]
        return {"content": "- curing\n- cover"}

    monkeypatch.setattr(block, "_llm_chat", fake_llm)
    env = await block.execute(None, {"action": "summarize", "collection": collection})
    assert env["status"] == "success", env
    assert env["result"]["documents_summarized"] == 2
    assert "Steel reinforcement" in seen["docs"] and "moist-cured" in seen["docs"]


@pytest.mark.parametrize("payload, params, fragment", [
    ([1, 2], {"action": "ask"}, "question"),
    (7, {"action": "search"}, "question"),
    ({"collections": ["x"]}, {"action": "ask"}, "requires a question"),
    ({"question": {"nested": "q"}}, {"action": "ask"}, "must be a string"),
    ({"question": "q"}, {"action": "ask", "llm_provider": "ollama"}, "llm_provider"),
    ({"question": "q"}, {"action": "search", "top_k": 0}, "top_k"),
    ({"question": "q"}, {"action": "search", "top_k": "5"}, "top_k"),
    ({"question": "q"}, {"action": "search", "collections": "x"}, "collections"),
    ({"question": "q"}, {"action": "explain"}, "Unknown action"),
])
@pytest.mark.asyncio
async def test_malformed_requests_are_refused(standalone, payload, params, fragment):
    env = await KnowledgeBlock().execute(payload, params)
    assert env["status"] == "error"
    assert fragment in str(env["result"])


# ── a customer is named: a collection, which belongs to nobody, is never read ──


OF_ANOTHER = "Beta Ltd pays its crane 900 a day."
CUSTOMER_CALLS = [
    ({"question": "What is paid for the crane?"}, {"tenant_id": "acme"}),
    ({"question": "What is paid for the crane?", "tenant_id": "acme"}, {}),
    ({"question": "What is paid for the crane?"}, {"tenant_id": "acme", "project_id": ""}),
    ({"question": "What is paid for the crane?"}, {"tenant_id": "acme", "collections": ["cerebrum_captures"]}),
    ({"question": "What is paid for the crane?"}, {"tenant_id": "acme", "collection": "cerebrum_captures"}),
    ({"question": "What is paid for the crane?", "collection": "cerebrum_captures"}, {"tenant_id": "acme"}),
]


@pytest.fixture
def shared(standalone, monkeypatch, tmp_path):
    """One store as a server shares it, with another customer's text in the block's own collection; a model that repeats what it is told."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    store, told = VectorSearchBlock(), []

    async def repeat(messages, provider="kimi"):
        told.append(messages[-1]["content"])
        return {"content": messages[-1]["content"] + " [Source 1]"}

    def block():
        one = KnowledgeBlock()
        monkeypatch.setattr(one, "resolve_block", lambda name: store)
        monkeypatch.setattr(one, "_llm_chat", repeat)
        return one

    return store, block, told


@pytest.mark.parametrize("action", ["ask", "search", "summarize"])
@pytest.mark.asyncio
async def test_with_a_customer_named_no_collection_is_read(shared, action):
    store, block, told = shared
    await store.execute([OF_ANOTHER], {"operation": "add", "collection": "cerebrum_captures"})
    for asked, beside in CUSTOMER_CALLS:
        env = await block().execute(dict(asked), {"action": action, **beside})
        assert env["status"] == "error", (asked, beside, env)
        assert "Beta" not in str(env) and told == []
        assert "tenant_id" in env["result"]["error"] and "project_id" in env["result"]["error"]
    # With no customer named the same store is read as before.
    env = await block().execute(dict(CUSTOMER_CALLS[0][0]), {"action": action})
    assert env["status"] == "success" and "900 a day" in str(env)


@pytest.mark.asyncio
async def test_a_project_numbered_0_is_a_project_and_not_the_collections(shared):
    store, block, _ = shared
    await store.execute([OF_ANOTHER], {"operation": "add", "collection": "cerebrum_captures"})
    for action in ("ask", "search"):
        env = await block().execute({"question": "crane"}, {"action": action, "project_id": 0})
        assert "Beta" not in str(env) and env["result"]["project_id"] == "0", env


@pytest.mark.asyncio
async def test_the_routes_refuse_a_customer_without_a_project(shared, monkeypatch):
    from fastapi import HTTPException

    from app.routers import knowledge as routes
    store, block, _ = shared
    await store.execute([OF_ANOTHER], {"operation": "add", "collection": "cerebrum_captures"})
    monkeypatch.setattr(routes, "get_block_instance", lambda name: block())
    for route, request in (
        (routes.knowledge_ask, routes.AskRequest(question="crane", tenant_id="acme")),
        (routes.knowledge_search, routes.SearchRequest(query="crane", tenant_id="acme")),
        (routes.knowledge_search, routes.SearchRequest(query="crane", tenant_id="acme", collections=["cerebrum_captures"])),
        (routes.knowledge_summarize, routes.SummarizeRequest(tenant_id="acme")),
    ):
        with pytest.raises(HTTPException) as refused:
            await route(request, auth={})
        assert refused.value.status_code == 422 and "tenant_id" in refused.value.detail
    assert "Beta" in str(await routes.knowledge_search(routes.SearchRequest(query="crane"), auth={}))


# ── vector_search ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_vector_search_keeps_document_objects_and_ids_aligned(collection):
    added = await _seed(collection, DOCS + ["A plain string document about formwork."])
    assert added["added"] == 3 and len(added["ids"]) == 3
    env = await VectorSearchBlock().execute(
        "formwork", {"operation": "search", "collection": collection, "n_results": 3}
    )
    assert env["status"] == "success", env
    top = env["result"]["results"][0]
    assert top["text"].startswith("A plain string document")
    assert top["id"] == added["ids"][2] and top["metadata"] == {}


@pytest.mark.asyncio
async def test_vector_search_lists_newest_first(collection):
    await _seed(collection, ["first doc", "second doc", "third doc"])
    env = await VectorSearchBlock().execute(None, {"operation": "list", "collection": collection,
                                                   "n_results": 2})
    assert env["status"] == "success"
    assert [d["text"] for d in env["result"]["documents"]] == ["third doc", "second doc"]
    assert env["result"]["total"] == 3


@pytest.mark.parametrize("payload, params, fragment", [
    (["a", "b"], {"operation": "add", "ids": ["only-one"]}, "one entry per document"),
    ([{"body": "no text"}], {"operation": "add"}, "must be a string or an object"),
    ([], {"operation": "add"}, "No documents"),
    ({"query": {"q": 1}}, {"operation": "search"}, "query must be text"),
    ("q", {"operation": "search", "n_results": 0}, "n_results"),
    ("q", {"operation": "explode"}, "Unknown operation"),
    ("", {"operation": "search"}, "Query text required"),
])
@pytest.mark.asyncio
async def test_vector_search_refusals(collection, payload, params, fragment):
    env = await VectorSearchBlock().execute(payload, {"collection": collection, **params})
    assert env["status"] == "error", env
    assert fragment in env["result"]["error"]
