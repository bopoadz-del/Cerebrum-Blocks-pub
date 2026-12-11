"""Retrieval quality of the vector blocks on an invented astronomy corpus.

The rule under test: a retrieval block returns the right source document for
a question about that document -- under that document's own id, with its own
metadata -- and returns nothing when the indexed documents do not answer the
question. The questions are paraphrases: they do not repeat the documents'
wording. No embedding model is loaded here (as in a --network none sandbox),
so the lexical (BM25) path serves every text query and must say so.
"""

import asyncio

import numpy as np
import pytest

from app.blocks.vector import VectorBlock
from app.blocks.vector_search import VectorSearchBlock
from app.core.lexical_retrieval import (
    DEFAULT_MIN_COVERAGE, LexicalIndex, porter_stem, reciprocal_rank_fusion, tokenize,
)

#: (id, text, metadata) -- an invented corpus, not taken from any product.
DOCS = [
    ('ast-001', 'Mercury is the smallest planet and the closest to the Sun. It has almost no atmosphere, so surface temperatures swing from about 430 degrees Celsius in daylight to minus 180 at night. A year on Mercury lasts 88 Earth days.', {'topic': 'planets', 'body': 'Mercury'}),
    ('ast-002', 'Venus is wrapped in a thick carbon dioxide atmosphere with clouds of sulfuric acid. The runaway greenhouse effect makes it the hottest planet, hotter than Mercury, at around 465 degrees Celsius. Venus rotates backwards, so the Sun rises in the west.', {'topic': 'planets', 'body': 'Venus'}),
    ('ast-003', 'Mars appears red because its soil is rich in iron oxide, the same compound as rust. The planet has the tallest volcano in the solar system, Olympus Mons, and two small moons named Phobos and Deimos.', {'topic': 'planets', 'body': 'Mars'}),
    ('ast-004', 'Jupiter is a gas giant more than eleven times wider than Earth. Its Great Red Spot is a storm larger than our planet that has raged for centuries. Jupiter has dozens of moons, including the four Galilean moons discovered in 1610.', {'topic': 'planets', 'body': 'Jupiter'}),
    ('ast-005', "Saturn's rings are made mostly of water ice particles, ranging from tiny grains to chunks as big as houses. The rings are extremely wide but on average only about ten metres thick. Saturn is less dense than water.", {'topic': 'planets', 'body': 'Saturn'}),
    ('ast-006', 'A solar eclipse happens when the Moon passes between the Sun and Earth and blocks the sunlight. A total eclipse is only visible from a narrow path on the ground, and totality lasts at most about seven and a half minutes.', {'topic': 'events', 'body': 'Moon'}),
    ('ast-007', "A lunar eclipse occurs when Earth's shadow falls on the Moon. During totality the Moon often turns a coppery red, because sunlight bent through Earth's atmosphere still reaches it. Lunar eclipses can be seen from anywhere on the night side of Earth.", {'topic': 'events', 'body': 'Moon'}),
    ('ast-008', 'Meteor showers are produced when Earth crosses the trail of debris left by a comet. The Perseids peak every August and the Geminids every December, when observers can count up to a hundred meteors per hour under dark skies.', {'topic': 'events', 'body': 'comet debris'}),
    ('ast-009', 'Comets are icy bodies from the outer solar system. As a comet approaches the Sun its ice vaporises, forming a glowing coma and a tail that always points away from the Sun, pushed by the solar wind and radiation pressure.', {'topic': 'small bodies', 'body': 'comet'}),
    ('ast-010', 'The asteroid belt lies between the orbits of Mars and Jupiter. It contains millions of rocky objects, but their combined mass is less than that of our Moon. Ceres, the largest object in the belt, is classified as a dwarf planet.', {'topic': 'small bodies', 'body': 'asteroid belt'}),
    ('ast-011', 'A black hole is a region where gravity is so strong that nothing, not even light, can escape once it crosses the event horizon. Stellar black holes form when very massive stars collapse at the end of their lives.', {'topic': 'stars', 'body': 'black hole'}),
    ('ast-012', 'A neutron star is the collapsed core left after a supernova. It packs more mass than the Sun into a sphere about twenty kilometres across, and a teaspoon of its material would weigh about a billion tonnes. Rapidly spinning neutron stars seen as flashing beacons are called pulsars.', {'topic': 'stars', 'body': 'neutron star'}),
    ('ast-013', 'Stars shine by nuclear fusion in their cores, where hydrogen nuclei fuse into helium and release energy. The Sun converts about four million tonnes of matter into energy every second and will keep fusing hydrogen for roughly another five billion years.', {'topic': 'stars', 'body': 'Sun'}),
    ('ast-014', 'A light-year is the distance light travels in one year, about 9.46 trillion kilometres. The nearest star system to the Sun, Alpha Centauri, is a little over four light-years away.', {'topic': 'measurement', 'body': 'light-year'}),
    ('ast-015', 'Galaxies are vast systems of stars, gas and dark matter. The Milky Way is a barred spiral galaxy about 100,000 light-years across, and our Solar System sits in one of its outer arms, roughly 26,000 light-years from the centre.', {'topic': 'galaxies', 'body': 'Milky Way'}),
    ('ast-016', 'The Andromeda galaxy is the nearest large galaxy to the Milky Way, about 2.5 million light-years away. It is approaching us and is expected to merge with our galaxy in about four to five billion years.', {'topic': 'galaxies', 'body': 'Andromeda'}),
    ('ast-017', 'Refracting telescopes gather light with a lens, while reflecting telescopes use a curved mirror. Large research telescopes are reflectors because big mirrors can be supported from behind, whereas big lenses sag under their own weight.', {'topic': 'instruments', 'body': 'telescope'}),
    ('ast-018', 'The Hubble Space Telescope orbits about 540 kilometres above Earth, above the blurring of the atmosphere. Launched in 1990, it measured the expansion rate of the universe and photographed galaxies billions of light-years away.', {'topic': 'instruments', 'body': 'Hubble'}),
    ('ast-019', 'The Moon always shows the same face to Earth because it is tidally locked: it rotates once on its axis in the same time it takes to orbit Earth, about 27 days. Its phases come from how much of the sunlit half we can see.', {'topic': 'moons', 'body': 'Moon'}),
    ('ast-020', "Ocean tides are caused mainly by the Moon's gravity pulling on Earth's oceans, with a smaller contribution from the Sun. When the Sun and Moon line up at new and full moon, their pulls add up and produce higher spring tides.", {'topic': 'moons', 'body': 'tides'}),
]

#: (paraphrased question, id of the document that answers it)
RELEVANT = [
    ('Which planet is the hottest, and why is it hotter than the one nearest the Sun?', 'ast-002'),
    ('Why does the red planet look red?', 'ast-003'),
    ('How big is the giant storm on the largest planet?', 'ast-004'),
    ('What are the rings around Saturn composed of?', 'ast-005'),
    ('How long can totality last when the Sun is blocked out?', 'ast-006'),
    ('Why does the Moon turn red during an eclipse?', 'ast-007'),
    ('When do the Perseids peak each year?', 'ast-008'),
    ("Which direction does a comet's tail point?", 'ast-009'),
    ('Where is the asteroid belt located?', 'ast-010'),
    ('Can light escape from a black hole?', 'ast-011'),
    ('What is a pulsar?', 'ast-012'),
    ('How do stars produce their energy?', 'ast-013'),
    ('How far is Alpha Centauri from us?', 'ast-014'),
    ('How wide is our galaxy in light-years?', 'ast-015'),
    ('Will Andromeda collide with the Milky Way?', 'ast-016'),
    ('Why do big observatories use mirrors instead of lenses?', 'ast-017'),
    ('When was Hubble launched and how high does it orbit?', 'ast-018'),
    ('Why do we only ever see one side of the Moon?', 'ast-019'),
    ('What causes spring tides?', 'ast-020'),
    ('How long is a year on the innermost planet?', 'ast-001'),
    ('What are the names of the moons of Mars?', 'ast-003'),
    ('How heavy would a spoonful of neutron star matter be?', 'ast-012'),
    ('How many shooting stars can you see per hour in the Geminids?', 'ast-008'),
    ('Is Ceres a planet?', 'ast-010'),
    ('How much longer will the Sun keep burning hydrogen?', 'ast-013'),
]

#: Questions no document in DOCS answers.
UNRELATED = [
    'How do I make sourdough bread rise faster?',
    'What is the capital city of Portugal?',
    "How often should I change my car's engine oil?",
    'Which programming language is best for web development?',
    'What are the symptoms of vitamin D deficiency?',
    'How do I file a tax return as a freelancer?',
    'Who won the football World Cup in 2014?',
    'What is the best fertiliser for tomato plants?',
    'How do I reset a forgotten router password?',
    'What is the plot of Pride and Prejudice?',
    'How many calories are in a banana?',
    'What is the minimum wage in Germany?',
]

#: The share of RELEVANT whose top hit must be the answering document.
MIN_HIT_RATE = 0.8

META = {doc_id: meta for doc_id, _, meta in DOCS}


def _run(coro):
    return asyncio.run(coro)


def _vector_block(collection="astro", backend="local"):
    block = VectorBlock()
    for doc_id, text, meta in DOCS:
        env = _run(block.execute({"id": doc_id, "text": text, "metadata": meta},
                                 {"action": "add", "collection": collection, "backend": backend}))
        assert env["status"] == "success", env
    return block


def _vector_search_block(collection):
    block = VectorSearchBlock()
    _run(block.execute(None, {"operation": "delete_collection", "collection": collection}))
    env = _run(block.execute(
        {"documents": [{"id": d, "text": t, "metadata": m} for d, t, m in DOCS]},
        {"operation": "add", "collection": collection}))
    assert env["status"] == "success", env
    return block


def _search_vector(block, query, collection="astro", **extra):
    env = _run(block.execute({"query": query, **extra},
                             {"action": "search", "collection": collection}))
    assert env["status"] == "success", env
    return env["result"]


def _search_vs(block, query, collection, **extra):
    env = _run(block.execute({"query": query, **extra},
                             {"operation": "search", "collection": collection}))
    assert env["status"] == "success", env
    return env["result"]


SEARCHERS = {
    "vector": (lambda: _vector_block(), lambda b, q, **kw: _search_vector(b, q, **kw)),
    "vector_search": (lambda: _vector_search_block("astro_quality"),
                      lambda b, q, **kw: _search_vs(b, q, "astro_quality", **kw)),
}


# -- the quality rule ---------------------------------------------------------

@pytest.mark.parametrize("name", sorted(SEARCHERS))
def test_paraphrased_questions_find_the_answering_document(name, capsys):
    build, search = SEARCHERS[name]
    block = build()
    hits, misses = 0, []
    for question, expected in RELEVANT:
        result = search(block, question)
        assert result["retrieval"] == LexicalIndex.kind
        top = result["results"][0]["id"] if result["results"] else None
        if top == expected:
            hits += 1
        else:
            misses.append((question, expected, top))
    rate = hits / len(RELEVANT)
    with capsys.disabled():
        print(f"\n[{name}] paraphrase hit rate {hits}/{len(RELEVANT)} = {rate:.0%}; "
              f"misses: {misses}")
    assert rate >= MIN_HIT_RATE, misses


@pytest.mark.parametrize("name", sorted(SEARCHERS))
def test_questions_the_documents_do_not_answer_return_nothing(name, capsys):
    build, search = SEARCHERS[name]
    block = build()
    answered = []
    for question in UNRELATED:
        result = search(block, question)
        if result["results"]:
            answered.append((question, [r["id"] for r in result["results"]]))
        else:
            assert result["empty_reason"], result
    with capsys.disabled():
        print(f"\n[{name}] unrelated questions answered {len(answered)}/{len(UNRELATED)}"
              f" (false-positive rate {len(answered) / len(UNRELATED):.0%})")
    assert answered == []


@pytest.mark.parametrize("name", sorted(SEARCHERS))
def test_every_hit_carries_its_own_document_id_and_metadata(name):
    build, search = SEARCHERS[name]
    block = build()
    for question, _ in RELEVANT:
        for hit in search(block, question)["results"]:
            assert hit["id"] in META
            assert hit["metadata"] == META[hit["id"]]
            text = next(t for d, t, _ in DOCS if d == hit["id"])
            assert text.startswith(hit["text"].rstrip("."))


@pytest.mark.parametrize("name", sorted(SEARCHERS))
def test_the_relevance_floor_is_an_overridable_parameter(name):
    build, search = SEARCHERS[name]
    block = build()
    weak = "How often does the oil need changing in a car?"
    default = search(block, weak)
    assert default["results"] == [] and default["min_coverage"] == DEFAULT_MIN_COVERAGE
    loose = search(block, weak, min_coverage=0.0)
    assert loose["results"] and loose["min_coverage"] == 0.0
    assert all(0 < h["coverage"] < DEFAULT_MIN_COVERAGE for h in loose["results"])
    strict = search(block, "What is a pulsar?", min_coverage=1.0)
    assert [h["id"] for h in strict["results"]] == ["ast-012"]


def test_an_invalid_floor_is_refused():
    vb = _vector_block()
    env = _run(vb.execute({"query": "pulsar", "min_coverage": 2},
                          {"action": "search", "collection": "astro"}))
    assert env["status"] == "error" and "min_coverage" in env["result"]["error"]
    vs = _vector_search_block("astro_floor")
    env = _run(vs.execute({"query": "pulsar"}, {"operation": "search",
                                                "collection": "astro_floor",
                                                "min_coverage": "high"}))
    assert env["status"] == "error" and "min_coverage" in env["result"]["error"]


def test_vector_lexical_path_is_reported_and_hash_scores_are_not():
    block = _vector_block()
    result = _search_vector(block, "Why does the red planet look red?")
    assert result["retrieval"] == "lexical_bm25"
    assert result["embedding"] is None
    assert "semantic_score" not in result["results"][0]
    assert block.health()["retrieval"] == "lexical_bm25"
    # add still labels its stored vector honestly
    added = _run(block.execute({"text": "Pluto has a heart-shaped nitrogen glacier."},
                               {"action": "add", "collection": "astro"}))
    assert added["result"]["embedding"] == "hash_fallback"


def test_vector_memory_backend_finds_paraphrases_too(monkeypatch):
    import sys
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    block = _vector_block(collection="astro_mem", backend="memory")
    env = _run(block.execute({"query": "What causes spring tides?"},
                             {"action": "search", "collection": "astro_mem",
                              "backend": "memory"}))
    assert env["status"] == "success", env
    top = env["result"]["results"][0]
    assert top["id"] == "ast-020" and top["metadata"] == META["ast-020"]


def test_vector_text_query_against_vectors_without_text_is_refused_without_a_model():
    block = VectorBlock()
    _run(block.execute({"id": "v", "embedding": [0.1, 0.9]}, {"action": "add"}))
    env = _run(block.execute({"query": "anything"}, {"action": "search"}))
    assert env["status"] == "error" and "embedding" in env["result"]["error"]


def test_empty_collection_says_so():
    vs = VectorSearchBlock()
    result = _search_vs(vs, "What is a pulsar?", "astro_nothing_here")
    assert result["results"] == [] and "no documents" in result["empty_reason"]
    vb = VectorBlock()
    result = _search_vector(vb, "What is a pulsar?", collection="nothing")
    assert result["results"] == [] and "empty" in result["empty_reason"]


# -- fusion when an embedding model is loaded ---------------------------------

class _TableModel:
    """A stand-in embedding model: known texts map to fixed directions, any
    other text to a direction orthogonal to all of them."""

    def __init__(self, table, dim):
        self.table = table
        self.dim = dim

    def get_sentence_embedding_dimension(self):
        return self.dim

    def encode(self, text):
        if isinstance(text, list):
            return [self.encode(t) for t in text]
        vec = np.zeros(self.dim)
        vec[self.table.get(text, self.dim - 1)] = 1.0
        return vec


def _table_model():
    table = {text: i for i, (_, text, _) in enumerate(DOCS)}
    # A question with no word in common with ast-009 that the "model" maps to it.
    table["Which way do the glowing streamers of icy visitors face?"] = table[DOCS[8][1]]
    return _TableModel(table, len(DOCS) + 1)


def test_vector_fuses_semantic_and_lexical_when_a_model_is_loaded():
    block = VectorBlock()
    block._embeddings_func = _table_model()
    for doc_id, text, meta in DOCS:
        _run(block.execute({"id": doc_id, "text": text, "metadata": meta},
                           {"action": "add", "collection": "hybrid"}))
    semantic_only = _search_vector(
        block, "Which way do the glowing streamers of icy visitors face?", collection="hybrid")
    assert semantic_only["retrieval"].startswith("hybrid_rrf(model:")
    top = semantic_only["results"][0]
    assert top["id"] == "ast-009" and top["metadata"] == META["ast-009"]
    assert top["semantic_score"] == pytest.approx(1.0)
    lexical_only = _search_vector(block, "What is a pulsar?", collection="hybrid")
    assert lexical_only["results"][0]["id"] == "ast-012"
    assert "semantic_score" not in lexical_only["results"][0]
    none = _search_vector(block, "What is the minimum wage in Germany?", collection="hybrid")
    assert none["results"] == [] and none["empty_reason"]


def test_vector_search_fuses_semantic_and_lexical_when_a_model_is_loaded():
    block = _vector_search_block("astro_hybrid")
    block._embedder, block._embedder_name = _table_model(), "table"
    result = _search_vs(block, "Which way do the glowing streamers of icy visitors face?",
                        "astro_hybrid")
    assert result["retrieval"] == "hybrid_rrf(model:table+lexical_bm25)"
    assert result["results"][0]["id"] == "ast-009"
    assert result["results"][0]["metadata"] == META["ast-009"]
    both = _search_vs(block, DOCS[11][1], "astro_hybrid")
    assert both["results"][0]["id"] == "ast-012"
    assert both["results"][0]["score"] == pytest.approx(1.0)
    none = _search_vs(block, "What is the minimum wage in Germany?", "astro_hybrid")
    assert none["results"] == [] and none["empty_reason"]


# -- the shared lexical module ------------------------------------------------

@pytest.mark.parametrize("word,stem", [
    ("caresses", "caress"), ("ponies", "poni"), ("cats", "cat"), ("agreed", "agre"),
    ("plastered", "plaster"), ("motoring", "motor"), ("hopping", "hop"),
    ("relational", "relat"), ("conditional", "condit"), ("digitizer", "digit"),
    ("hopefulness", "hope"), ("sensibiliti", "sensibl"), ("formalize", "formal"),
    ("adjustment", "adjust"), ("adoption", "adopt"), ("generalizations", "gener"),
    ("controll", "control"), ("roll", "roll"),
])
def test_porter_stemmer_reference_cases(word, stem):
    assert porter_stem(word) == stem


def test_tokenize_lowercases_drops_stop_words_and_stems():
    assert tokenize("Why are the Telescopes' MIRRORS curved?") == ["telescop", "mirror", "curv"]
    assert tokenize("the of and to") == []
    assert tokenize("Launched in 1990") == ["launch", "1990"]


def test_reciprocal_rank_fusion_rewards_agreement():
    fused = reciprocal_rank_fusion([["a", "b"], ["a", "c"]])
    assert fused["a"] == pytest.approx(1.0)
    assert fused["a"] > fused["b"] and fused["a"] > fused["c"]
