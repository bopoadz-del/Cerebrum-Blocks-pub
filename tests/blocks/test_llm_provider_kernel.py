"""The kernel's part llm_provider as a product uses it: a copy of its folder, and real requests to small servers in this test."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PART = ROOT / "block_store" / "kits" / "universal_kernel" / "wave2" / "llm_provider"


@pytest.fixture(scope="module")
def llm(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "answers"
    shutil.copytree(PART, here, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    spec = importlib.util.spec_from_file_location("copied_llm", here / "__init__.py", submodule_search_locations=[str(here)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["copied_llm"] = module
    spec.loader.exec_module(module)
    yield module
    for name in [n for n in sys.modules if n.startswith("copied_llm")]:
        del sys.modules[name]


class Asked(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return None

    def do_GET(self):
        self.server.asked.append(("GET", dict(self.headers), None))
        self._say(200, {"seen": "a redirect"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append((self.path, dict(self.headers), body))
        answer = self.server.answers.pop(0) if self.server.answers else body["messages"][0]["content"].upper()
        if isinstance(answer, str):
            answer = (200, {"model": body["model"] + "-0901", "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
        self._say(*answer)

    def _say(self, code, body, **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for name, value in {"Content-Length": str(len(data)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def service():
    running = []

    def start(*answers):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Asked)
        server.daemon_threads, server.answers, server.asked = True, list(answers), []
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        running.append((server, thread))
        server.address = f"http://127.0.0.1:{server.server_port}/v1"
        return server

    yield start
    for server, thread in running:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "KIMI_API_KEY", "KIMI_BASE_URL", "KIMI_MODEL", "MOONSHOT_API_KEY",
                 "MOONSHOT_BASE_URL", *(f"{p}_{x}" for p in ("LLM", "LLM_SECOND") for x in ("BASE_URL", "MODEL", "KEY_NAME", "API_KEY", "LIMIT_FIELD"))):
        monkeypatch.delenv(name, raising=False)


def _set(monkeypatch, prefix, server, model, key):
    for name, value in ((f"{prefix}_BASE_URL", server.address), (f"{prefix}_MODEL", model), (f"{prefix}_KEY_NAME", f"KEY_OF_{prefix}"), (f"KEY_OF_{prefix}", key)):
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("model,question,limit", [("small-1", "What does clause 4 say?", 64), ("large-2", "¿Cuánto falta?", 900)])
def test_the_service_in_the_settings_is_asked(llm, service, monkeypatch, model, question, limit):
    server = service()
    _set(monkeypatch, "LLM", server, model, "key-1")
    out = llm.get_provider().complete(question, max_tokens=limit)
    assert (out.text, out.honesty, out.model, out.finish_reason) == (question.upper(), "live", f"{model}-0901", "stop")
    assert out.usage == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10, "counted_by": "service"}
    path, headers, body = server.asked[0]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer key-1"
    assert body == {"model": model, "messages": [{"role": "user", "content": question}], "max_tokens": limit, "temperature": 0.0}


def test_a_service_without_a_key_and_a_model_with_its_own_ways(llm, service, monkeypatch):
    server = service()
    monkeypatch.setenv("LLM_BASE_URL", server.address + "/")
    monkeypatch.setenv("LLM_MODEL", "local")
    monkeypatch.setenv("LLM_KEY_NAME", "none")
    monkeypatch.setenv("LLM_LIMIT_FIELD", "max_completion_tokens")
    llm.get_provider().complete("Hello", temperature=None, max_tokens=5)
    path, headers, body = server.asked[0]
    assert path == "/v1/chat/completions" and "Authorization" not in headers
    assert body == {"model": "local", "messages": [{"role": "user", "content": "Hello"}], "max_completion_tokens": 5}


def test_with_nothing_set_there_is_no_model_and_it_says_so(llm, service, monkeypatch):
    with pytest.raises(llm.LLMUnavailable, match="no AI model is connected: LLM_BASE_URL and LLM_MODEL not set") as why:
        llm.get_provider()
    assert why.value.status == "unavailable"
    server = service()
    _set(monkeypatch, "LLM", server, "m", "")
    with pytest.raises(llm.LLMUnavailable, match="the key in KEY_OF_LLM"):
        llm.get_provider()
    monkeypatch.setenv("KEY_OF_LLM", "k")
    monkeypatch.setenv("LLM_SECOND_MODEL", "m2")
    with pytest.raises(llm.LLMUnavailable, match="LLM_SECOND_BASE_URL"):
        llm.get_provider()
    for name in ("openai", "kimi"):
        with pytest.raises(llm.LLMUnavailable, match=f"{name.upper()}_API_KEY"):
            llm.get_provider(name)
    assert server.asked == []


@pytest.mark.parametrize("busy", [(429, {"error": {"message": "slow down"}}), (503, b"")])
def test_the_second_service_answers_when_the_first_is_busy(llm, service, monkeypatch, busy):
    first, second = service(busy), service()
    _set(monkeypatch, "LLM", first, "one", "key-1")
    _set(monkeypatch, "LLM_SECOND", second, "two", "key-2")
    provider = llm.get_provider()
    assert provider.complete("Hello").model == "two-0901" and len(first.asked) == 1
    assert second.asked[0][1]["Authorization"] == "Bearer key-2"
    assert provider.complete("Again").model == "one-0901" and len(second.asked) == 1


def test_the_second_service_answers_when_the_first_is_not_there(llm, service):
    gone, second = service(), service()
    gone.shutdown()
    gone.server_close()
    pair = llm.FallbackProvider(llm.OpenAIStyleProvider(gone.address, "one", timeout_s=5), llm.OpenAIStyleProvider(second.address, "two"))
    assert pair.complete("Hello").text == "HELLO"


def test_when_both_are_busy_it_says_what_each_said(llm, service):
    pair = llm.FallbackProvider(*(llm.OpenAIStyleProvider(service((429, {"error": {"message": words}})).address, "m", name=words) for words in ("first", "second")))
    with pytest.raises(llm.LLMServiceError, match=r"first is busy \(429\): first; then second is busy \(429\): second") as why:
        pair.complete("Hello")
    assert why.value.busy is True


def test_a_wrong_key_is_told_and_not_hidden_by_the_second_service(llm, service):
    first, second = service((401, {"error": {"message": "Bad key key-1"}})), service()
    pair = llm.FallbackProvider(llm.OpenAIStyleProvider(first.address, "m", api_key="key-1"), llm.OpenAIStyleProvider(second.address, "m"))
    with pytest.raises(llm.LLMServiceError, match=r"did not accept the key \(401\): Bad key \*\*\*") as why:
        pair.complete("Hello")
    assert why.value.code == 401 and second.asked == []


@pytest.mark.parametrize("reply,words", [
    ({}, "without an answer"), ({"choices": []}, "without an answer"), ({"choices": None}, "without an answer"), ({"choices": [5]}, "without an answer"),
    ({"choices": [{"message": {"content": None}}]}, "without an answer"), ({"choices": [{"message": {"content": "  "}}]}, "without an answer"),
    ({"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}, "allow more"), ({"error": {"message": "overloaded"}}, "overloaded"),
    ({"choices": [{"message": {"content": None, "refusal": "I can't help"}}]}, "declined to answer: I can't help"),
    (b"<html>", "cannot be read"), (b"", "cannot be read"), ([1], "cannot be read"),
])
def test_a_reply_without_an_answer_is_a_plain_error(llm, service, reply, words):
    with pytest.raises(llm.LLMAnswerError, match=words):
        llm.OpenAIStyleProvider(service((200, reply)).address, "m").complete("Hello")


def test_the_key_does_not_follow_a_redirect(llm, service):
    elsewhere = service()

    class Sends(Asked):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self._say(302, b"", Location=elsewhere.address)

    first = service()
    first.RequestHandlerClass = Sends
    with pytest.raises(llm.LLMAnswerError):
        llm.OpenAIStyleProvider(first.address, "m", api_key="key-1").complete("Hello")
    assert "Authorization" not in elsewhere.asked[0][1]


@pytest.mark.parametrize("given", [{"prompt": ""}, {"prompt": "   "}, {"prompt": None}, {"prompt": 5}, {"prompt": ["Hi"]}, {"prompt": "Hi", "max_tokens": 0},
                                   {"prompt": "Hi", "max_tokens": "9"}, {"prompt": "Hi", "temperature": 3}, {"prompt": "Hi", "temperature": True}])
def test_a_question_that_is_none_is_refused_by_every_provider(llm, service, given):
    server = service()
    live = llm.OpenAIStyleProvider(server.address, "m")
    for provider in (live, llm.FallbackProvider(live, live), llm.get_provider("stub")):
        with pytest.raises(llm.LLMInputError):
            provider.complete(**given)
    assert server.asked == []


@pytest.mark.parametrize("address,key", [("ftp://x.invalid", ""), ("x.invalid/v1", ""), ("http://x.invalid/v1", "k"), ("https://u:p@x.invalid", "k"), ("  ", "k"), ("https://x.invalid", " ")])
def test_an_address_or_key_that_cannot_be_used_is_said_before_anything_is_asked(llm, address, key):
    with pytest.raises(llm.LLMUnavailable, match="no AI model is connected"):
        llm.OpenAIStyleProvider(address, "m", "SOME_KEY", api_key=key)


@pytest.mark.parametrize("name,key,given", [("kimi", "MOONSHOT_API_KEY", "KIMI"), ("openai", "OPENAI_API_KEY", "OPENAI")])
def test_a_service_known_by_name_is_the_same_client(llm, service, monkeypatch, name, key, given):
    server = service()
    monkeypatch.setenv(key, "key-3")
    monkeypatch.setenv(f"{given}_BASE_URL", server.address)
    monkeypatch.setenv(f"{given}_MODEL", "chosen")
    out = llm.get_provider(name).complete("Hello")
    assert (out.text, out.provider, server.asked[0][2]["model"], server.asked[0][1]["Authorization"]) == ("HELLO", name, "chosen", "Bearer key-3")


@pytest.mark.parametrize("prompt,asked", [("Context: x\nQuestion: How high is it?\n\nAnswer:", "How high is it?"), ("Name the parts. Now.", "Name the parts")])
def test_the_stand_in_says_what_it_is_and_is_only_had_by_its_name(llm, prompt, asked):
    out = llm.get_provider("stub").complete(prompt)
    assert out.text == f"Stub answer (a stand-in for tests, no model was asked) for: {asked}" and out.honesty == "deterministic_stub"
    for wrong in ("", "gpt", 5):
        with pytest.raises(llm.LLMConfigurationError, match="unknown provider"):
            llm.get_provider(wrong)
