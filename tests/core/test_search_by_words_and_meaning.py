"""Two searches, one by vector and one by words, each inside the customer's project, joined by the sum of 1/(60 + rank).

The model here is a toy whose vectors are written out, so every order and figure below is worked out by hand. The same tests
run on the plain file and, where DATABASE_URL names a PostgreSQL with pgvector, there too.
"""

from __future__ import annotations

import asyncio
import math
import os
import uuid
import zlib
from pathlib import Path

import pytest

from app.blocks.chat import ChatBlock
from app.blocks.knowledge import KnowledgeBlock
from app.core import vector_store
from app.core.passage_words import asked_words, language_of, words_of
from app.core.rag import retriever

#: What a text is about, as the toy model sees it: (keeping concrete wet, steel, money).
AXES = {"curing": 0, "wet": 0, "moist": 0, "rebar": 1, "steel": 1, "price": 2, "invoice": 2}
SPEC = [
    "8.4.1 Keep the slab moist for seven days after it is placed.",
    "8.4.2 Fly ash may not pass 25 percent of the binder.",
    "Rebar is delivered in bundles, steel grade B500.",
    "Part MAT-0117 fits the pump of station 3.",
    "The invoice is due in 30 days.",
]


class Toy:
    def encode(self, text, convert_to_numpy=True):
        vector = [0.0] * vector_store.VECTOR_DIMENSION
        for word, axis in AXES.items():
            vector[axis] += word in text.lower()
        if not any(vector):  # about nothing it knows: near nothing but itself
            vector[3 + zlib.crc32(text.encode()) % 300] = 1.0
        return vector


STORES = ["file"] + (["postgres"] if os.getenv("DATABASE_URL") else [])


@pytest.fixture(params=STORES)
def store(request, monkeypatch, tmp_path):
    """run(coroutine function) in a loop of its own, with the store open."""
    monkeypatch.setattr(vector_store, "_pool", None)
    monkeypatch.setattr(vector_store, "_embedding_model", Toy())
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    if request.param == "file":
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("VECTOR_STORE_FILE", str(tmp_path / "passages.db"))

    def run(work):
        async def opened():
            if request.param == "postgres":
                assert await vector_store.init_pool(), "DATABASE_URL is set but does not answer"
            try:
                return await work()
            finally:
                await vector_store.close_pool()
        return asyncio.run(opened())

    return run


async def _project(texts, tenant=None, language=None):
    tenant = tenant or f"t-{uuid.uuid4().hex}"
    project = await vector_store.ensure_project(tenant, name="p")
    document = await vector_store.create_document(project["id"], "Specification", "spec.pdf", {})
    assert await vector_store.add_chunks(document["id"], [{"content": t, "metadata": {"page": i + 1}} for i, t in enumerate(texts)], language) == len(texts)
    return tenant, str(project["id"])


def _texts(rows):
    return [row["content"][:5] for row in rows]


def test_the_code_the_vectors_miss_is_found_and_the_two_orders_are_joined(store):
    async def work():
        _, project = await _project(SPEC)
        return (await vector_store.search_vectors(project, "curing in 8.4.2"), await vector_store.search_words(project, "curing in 8.4.2"),
                await vector_store.hybrid_search(project, "curing in 8.4.2"))

    meaning, words, both = store(work)
    assert _texts(meaning) == ["8.4.1"]  # the clause asked for is not near for the vectors
    assert _texts(words) == ["8.4.2"] and words[0]["words_found"] == ["8.4.2"]
    assert words[0]["score"] == pytest.approx(math.log(4))  # in 1 of 5 passages: ln(1 + (5 - 1 + 0.5) / (1 + 0.5))
    # each first in its own search and absent from the other: 1/61 = 0.016393
    assert {(row["content"][:5], row["score"], tuple(row["found_by"])) for row in both} == {("8.4.1", 0.016393, ("meaning",)), ("8.4.2", 0.016393, ("words",))}
    assert both.how == {"searched_by": ["meaning", "words"], "words_in_no_passage": ["curing"]}
    hit = next(row for row in both if row["found_by"] == ["words"])
    assert (hit["title"], hit["source_path"], hit["metadata"], hit["chunk_index"], hit["similarity"]) == ("Specification", "spec.pdf", {"page": 2}, 1, None)


def test_a_passage_both_searches_find_stands_first(store):
    async def work():
        _, project = await _project(SPEC)
        return await vector_store.hybrid_search(project, "steel bundles price")

    rows = store(work)
    # steel and price, the question's vector is (0,1,1): the rebar passage (0,2,0) and the invoice (0,0,1) are both at 1/sqrt(2)
    assert _texts(rows)[0] == "Rebar"
    assert rows[0]["similarity"] == pytest.approx(1 / math.sqrt(2), abs=1e-6)
    assert rows[0]["found_by"] == ["meaning", "words"] and rows[0]["words_found"] == ["steel", "bundles"]
    assert rows[0]["score"] in (round(2 / 61, 6), round(1 / 61 + 1 / 62, 6))  # first by words; first or second of two alike by meaning


def test_the_exact_code_is_not_outvoted_by_what_both_searches_find(store):
    async def work():
        _, project = await _project([f"Curing note {n}: keep the wet curing going, section {n}." for n in range(40)] + ["ZX-9001"])
        return await vector_store.hybrid_search(project, "curing note for ZX-9001", top_k=3)

    rows = store(work)
    assert len(rows) == 3 and "ZX-9001" in [row["content"] for row in rows]


def test_a_part_number_is_found_however_it_is_written(store):
    async def work():
        _, project = await _project(SPEC)
        return [_texts(await vector_store.hybrid_search(project, q)) for q in ("MAT-0117", "mat0117", "No.MAT–0117", "MAT-0118")]

    found = store(work)
    assert found[:3] == [["Part "]] * 3 and found[3] == []


def test_nothing_near_enough_is_nothing_found(store):
    async def work():
        _, project = await _project(SPEC)
        return await vector_store.hybrid_search(project, "What is the capital of France?")

    rows = store(work)
    assert rows == [] and rows.how["words_in_no_passage"] == ["capital", "france"]
    assert rows.how["search_note"].startswith("Nothing found: no passage holds a word of the question, and none comes near its meaning")


def test_without_a_model_only_words_are_searched_and_the_answer_says_so(store, monkeypatch):
    monkeypatch.setattr(vector_store, "get_embedding_model", lambda: None)

    async def work():
        _, project = await _project(SPEC)
        return await vector_store.hybrid_search(project, "is the slab placed in 8.4.2?"), await vector_store.search_vectors(project, SPEC[0], threshold=-1)

    rows, by_vector = store(work)
    assert _texts(rows) == ["8.4.1", "8.4.2"]  # slab and placed; then the clause
    assert by_vector == []  # the very same text: a hash would have given 1.0
    assert rows.how["searched_by"] == ["words"] and rows.how["search_note"] == vector_store.ONLY_WORDS


def test_vectors_of_another_model_are_not_compared(store, monkeypatch):
    async def work():
        _, project = await _project(SPEC)
        monkeypatch.setenv("EMBEDDING_MODEL", "another-model")
        return await vector_store.hybrid_search(project, "wet rebar")

    rows = store(work)
    assert [row["found_by"] for row in rows] == [["words"]] and "5 passages of this project were searched by words only" in rows.how["search_note"]


def test_a_customer_sees_only_his_own(store):
    async def work():
        ours, project = await _project(SPEC)
        theirs, other = await _project(["8.4.2 Secret of the other customer, curing."])
        return [_texts(await vector_store.hybrid_search(p, "8.4.2 curing", tenant_id=t)) for p, t in ((project, ours), (project, theirs), (other, theirs))]

    mine, crossed, his = store(work)
    assert sorted(mine) == ["8.4.1", "8.4.2"] and crossed == [] and his == ["8.4.2"]


def test_words_in_their_own_language(store):
    async def work():
        out = []
        for texts, question in (
            (["يجب أن تبقى الخرسانة المسلحة رطبة لمدة سبعة أيام في الموقع", "الدفعة الأولى عند توقيع العقد"], "خرسانة"),
            (["Die Prüfungen werden von dem Prüfer und der Leitung bestätigt", "Die Rechnung ist in dreißig Tagen zu zahlen"], "Prüfung"),
            (["混凝土养护不少于七天", "发票应在三十天内支付"], "养护"),
            (["Испытания бетона проводятся на объекте и в лаборатории", "Счёт оплачивается в срок до конца месяца"], "испытание"),
        ):
            _, project = await _project(texts)
            out.append([row["content"] for row in await vector_store.search_words(project, question)] == [texts[0]])
        return out

    assert store(work) == [True, True, True, True]


def test_the_language_can_be_stated_and_a_wrong_one_is_refused(store):
    async def work():
        _, project = await _project(["Curing"], language="english")
        found = await vector_store.search_words(project, "cured")
        with pytest.raises(ValueError, match="not known here"):
            await _project(["x"], language="klingon")
        return found

    assert _texts(store(work)) == ["Curin"]


def test_a_store_of_before_gets_its_words_and_a_hash_goes(store):
    async def work():
        if vector_store._pool is None:
            pytest.skip("only PostgreSQL has stores of before")
        _, project = await _project(SPEC)
        async with vector_store._pool.acquire() as conn:  # as it was kept until today: no words, no model named, one hash
            await conn.execute("UPDATE chunks SET words = NULL, language = NULL, embedding_model = NULL WHERE project_id = $1", project)
            await conn.execute("UPDATE chunks SET embedding = $2::vector WHERE project_id = $1 AND chunk_index = 4", project, vector_store._hash_embedding(SPEC[4]))
        rows = await vector_store.hybrid_search(project, "curing in 8.4.2")
        async with vector_store._pool.acquire() as conn:
            kept = await conn.fetch("SELECT embedding_model, embedding IS NULL AS none, language FROM chunks WHERE project_id = $1 ORDER BY chunk_index", project)
        return rows, [tuple(r) for r in kept]

    rows, kept = store(work)
    assert sorted(_texts(rows)) == ["8.4.1", "8.4.2"]
    assert kept == [(vector_store.embedding_model_name(), False, "english")] * 4 + [(None, True, "english")]


# -- those who ask the store ---------------------------------------------------------------------------------------------------

def test_the_retriever_keeps_the_order_and_says_how(store):
    async def work():
        tenant, project = await _project(SPEC)
        one = await retriever.retrieve("curing in 8.4.2", project, tenant_id=tenant)
        two = await retriever.retrieve_for("MAT-0117", project, k=2, model_queries=["wet", "MAT-0117"], tenant_id=tenant)
        return one, two

    one, two = store(work)
    assert {c.chunk_index for c in one} == {0, 1} and one.how["searched_by"] == ["meaning", "words"]
    assert [(c.chunk_index, c.found_by, c.source_path) for c in two] == [(0, ["model[0]"], "spec.pdf"), (3, ["operator"], "spec.pdf")]


def test_knowledge_gives_the_passages_and_says_what_was_searched(store, monkeypatch):
    async def work():
        tenant, project = await _project(SPEC)
        block = KnowledgeBlock()
        beside = {"tenant_id": tenant, "project_id": project}
        found = await block.process({"query": "fly ash in 8.4.2"}, {"action": "search", **beside})
        none = await block.process({"question": "What is the capital of France?"}, {"action": "ask", **beside})
        crossed = await block.process({"query": "8.4.2"}, {"action": "search", "project_id": project, "tenant_id": "another"})
        no_model = await block.process({"question": "fly ash in 8.4.2"}, {"action": "ask", **beside})
        seen = {}

        async def answer(messages, provider="kimi"):
            seen["asked"] = messages[-1]["content"]
            return {"content": "At most 25 percent [Source 1]."}

        monkeypatch.setattr(block, "_llm_chat", answer)
        monkeypatch.setenv("KIMI_API_KEY", "x")
        answered = await block.process({"question": "fly ash in 8.4.2"}, {"action": "ask", **beside})
        return found, none, crossed, no_model, answered, seen["asked"]

    found, none, crossed, no_model, answered, asked = store(work)
    assert _texts(found["results"]) == ["8.4.2"] and found["searched_by"] == ["meaning", "words"]
    assert none["nothing_found"] is True and none["sources"] == [] and "Nothing found" in none["search_note"]
    assert crossed["results"] == [] and crossed["nothing_found"] is True
    assert no_model["answered_by_a_model"] is False and SPEC[1] in no_model["answer"] and no_model["sources"][0]["text"] == SPEC[1]
    assert answered["answer"].startswith("At most 25") and answered["sources"][0]["source_path"] == "spec.pdf"
    assert SPEC[1] in asked


def test_chat_is_told_what_was_found_and_how(store, monkeypatch):
    sent = []

    async def cloud(self, message, *args, **named):
        sent.append(message)
        return {"status": "success", "text": "ok"}

    monkeypatch.setenv("KIMI_API_KEY", "x")
    monkeypatch.setattr(ChatBlock, "_call_cloud", cloud)

    async def work():
        tenant, project = await _project(SPEC)
        rag = {"use_rag": True, "project_id": project, "tenant_id": tenant}
        hit = await ChatBlock().process({"text": "What does 8.4.2 say?"}, rag)
        none = await ChatBlock().process({"text": "Who won the zebra race?"}, rag)
        crossed = await ChatBlock().process({"text": "What does 8.4.2 say?"}, {**rag, "tenant_id": "another"})
        monkeypatch.setattr(vector_store, "get_embedding_model", lambda: None)
        words = await ChatBlock().process({"text": "What does 8.4.2 say?"}, rag)
        return hit, none, crossed, words

    hit, none, crossed, words = store(work)
    assert hit["context_passages"] == 1 and hit["searched_by"] == ["meaning", "words"] and SPEC[1] in sent[0]
    assert none["context_passages"] == 0 and "Nothing found" in none["search_note"] and "Nothing found" in sent[1]
    assert crossed["context_passages"] == 0 and SPEC[1] not in sent[2]
    assert words["searched_by"] == ["words"] and vector_store.ONLY_WORDS in words["search_note"] and vector_store.ONLY_WORDS in sent[3]


# -- without any store, and the words alone --------------------------------------------------------------------------------------

def test_no_store_is_not_an_empty_one(monkeypatch):
    monkeypatch.setattr(vector_store, "_pool", None)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("VECTOR_STORE_FILE", raising=False)
    rows = asyncio.run(vector_store.hybrid_search("p", "anything"))
    assert rows == [] and rows.how["searched_by"] == [] and "no document store" in rows.how["unavailable"]


def test_a_database_that_is_down_is_not_replaced_by_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(vector_store, "_pool", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.setenv("VECTOR_STORE_FILE", str(tmp_path / "p.db"))
    assert vector_store._pool_unavailable() is True and not Path(tmp_path / "p.db").exists()


def test_a_figure_is_not_found_by_a_part_of_it():
    assert "200" not in words_of("The sum is 1,200 euro") and "1200" in words_of("The sum is 1,200 euro")
    assert asked_words("1200")[0].forms == ("1200",)


def test_the_languages_are_told_by_their_small_words():
    assert language_of("The report is with the client and it will be read") == "english"
    assert language_of("Le rapport est dans la main du client et il sera lu") == "french"
    assert language_of("MAT-0117 M20 x 80") is None


# -- collections of the vector_search block, which has no vectors of a model ------------------------------------------------------

def test_a_collection_is_searched_by_words_and_says_so(monkeypatch, tmp_path):
    from app.blocks.vector_search import VectorSearchBlock
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)

    async def work():
        await VectorSearchBlock().execute(SPEC, {"operation": "add", "collection": "spec"})
        block = KnowledgeBlock()
        return [await block.process({"query": q}, {"action": "search", "collections": ["spec"]}) for q in ("clause 8.4.2", "zebra")]

    code, none = asyncio.run(work())
    assert code["results"][0]["text"] == SPEC[1] and code["results"][0]["words_found"] == ["8.4.2"]
    assert code["searched_by"] == ["words"]
    assert none["results"] == [] and none["nothing_found"] is True
