"""One client for any service that answers questions the way OpenAI's ``/chat/completions`` does.

Which service is asked is a setting: its address, the name of the variable that holds its key, and its model. A second
service is asked when the first is busy, cannot be reached, or sends back something that is no answer. With nothing set
there is no provider, and ``get_provider()`` says so: it never falls back to made-up answers, and no model is chosen for
you. Only the standard library is used.

    LLM_BASE_URL=https://.../v1   LLM_MODEL=...   LLM_KEY_NAME=MY_KEY   MY_KEY=...      (LLM_KEY_NAME=none: it needs no key)
    LLM_SECOND_BASE_URL, LLM_SECOND_MODEL, LLM_SECOND_KEY_NAME                          (optional: asked when the first cannot answer)

    provider = get_provider()
    provider.complete("What does clause 4 say?").text
"""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

#: Answers that say "not now": another service, or a later try, may do better.
BUSY = (408, 425, 429, 500, 502, 503, 504, 529)
#: LLM_KEY_NAME for a service that takes no key, such as one on the product's own machine.
NO_KEY = "none"


class LLMConfigurationError(Exception):
    """No answer can be had from a provider. The subclasses say why."""


class LLMUnavailable(LLMConfigurationError):
    """Nothing is set, or a setting is missing or wrong. ``status`` is what a product tells its user."""

    status = "unavailable"


class LLMServiceError(LLMConfigurationError):
    """The service could not be reached, refused, or gave no answer. ``busy``: another one may answer now, or this one later."""

    def __init__(self, reason: str, code: int | None = None, busy: bool = False) -> None:
        super().__init__(reason)
        self.code = code
        self.busy = busy


class LLMAnswerError(LLMServiceError):
    """The service replied, and there is no answer in the reply. ``busy`` when that is the service's fault, such as a page
    in place of an answer; not when it declined, or when max_tokens was too small: asking elsewhere would hide that."""


class LLMInputError(ValueError):
    """The question cannot be asked: it is empty, or a limit is out of range."""


@dataclass
class Completion:
    """An answer. ``honesty`` is "live" when a model gave it."""

    text: str
    model: str
    usage: dict[str, Any]
    honesty: str
    provider: str = ""
    finish_reason: str = ""  # the service's word; "length" says that the answer was cut at max_tokens
    instead_of: str = ""  # why the service that is asked first did not answer; "" when it did


def _check(prompt: Any, temperature: Any, max_tokens: Any) -> None:
    if not isinstance(prompt, str) or not prompt.strip():
        raise LLMInputError("the question is empty")
    if temperature is not None and (isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2):
        raise LLMInputError(f"temperature is a number from 0 to 2, not {temperature!r}")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise LLMInputError(f"max_tokens is a whole number from 1, not {max_tokens!r}")


class LLMProvider(ABC):
    """What a product or another part of the kernel asks."""

    model_name: str = "unknown"

    @abstractmethod
    def complete(self, prompt: str, temperature: float | None = 0.0, max_tokens: int = 256) -> Completion:
        raise NotImplementedError

    def _approximate_tokens(self, text: str) -> int:
        """Rough token count: ~4 characters per token on average."""
        return max(1, len(text) // 4)


class OpenAIStyleProvider(LLMProvider):
    """Any service with OpenAI's ``/chat/completions``. ``key_name`` is the variable that holds its key.

    ``limit_field`` is what the service calls the limit of an answer: some models want ``max_completion_tokens``.
    """

    def __init__(self, base_url: str, model: str, key_name: str = NO_KEY, *, api_key: str | None = None, name: str = "",
                 timeout_s: float = 60.0, limit_field: str = "max_tokens") -> None:
        missing = [what for what, given in (("the service's address", base_url), ("the model", model)) if not str(given or "").strip()]
        # a key read from a file often ends in a new line
        key = str(api_key or ("" if key_name == NO_KEY else os.getenv(key_name) or "")).strip()
        if key_name != NO_KEY and not key:
            missing.append(f"the key in {key_name}")
        if missing:
            raise LLMUnavailable(f"no AI model is connected: {', '.join(missing)} is not set")
        if not (key.isascii() and key.isprintable()):  # refused here: the standard library would show the key in its error
            raise LLMUnavailable(f"no AI model is connected: the key in {key_name} holds a character that no key has")
        base_url = str(base_url).strip()
        try:
            parts = urlsplit(base_url)
            _ = parts.port
        except ValueError:
            raise LLMUnavailable("no AI model is connected: the service's address cannot be read") from None
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            raise LLMUnavailable("no AI model is connected: the service's address has to begin with https:// or http://, with no user in it")
        if key and parts.scheme == "http" and not local:
            raise LLMUnavailable("no AI model is connected: a key is sent over https only")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model_name, self.name = str(model).strip(), name or str(parts.hostname)
        self.timeout_s, self.limit_field = timeout_s, limit_field
        self.api_key = key

    def complete(self, prompt: str, temperature: float | None = 0.0, max_tokens: int = 256) -> Completion:
        """Ask once. ``temperature=None`` leaves it to the model: some take no other than their own."""
        _check(prompt, temperature, max_tokens)
        body: dict[str, Any] = {"model": self.model_name, "messages": [{"role": "user", "content": prompt}], self.limit_field: max_tokens}
        if temperature is not None:
            body["temperature"] = temperature
        return self._read(self._ask(body), prompt)

    def _ask(self, body: dict[str, Any]) -> str:
        request = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json"})
        if self.api_key:  # kept out of a redirect, which could lead to another host
            request.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            said = self._said(exc)
            words = "is busy" if exc.code in BUSY else "did not accept the key" if exc.code in (401, 403) else "refused the question"
            raise LLMServiceError(f"{self.name} {words} ({exc.code}){said}", exc.code, exc.code in BUSY) from None
        except (OSError, http.client.HTTPException) as exc:  # URLError and a timeout are OSErrors
            raise LLMServiceError(f"{self.name} did not answer: {getattr(exc, 'reason', None) or type(exc).__name__}", busy=True) from None

    def _said(self, exc: urllib.error.HTTPError) -> str:
        try:
            return self._words(json.loads(exc.read().decode("utf-8", errors="replace"))["error"])
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, RecursionError):  # cut short: the code alone says enough
            return ""

    def _words(self, error: Any) -> str:
        words = str(error.get("message") or "" if isinstance(error, dict) else error)
        return ": " + (words.replace(self.api_key, "***") if self.api_key else words)[:300] if words else ""  # hidden before it is cut

    def _read(self, text: str, prompt: str) -> Completion:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise LLMAnswerError(f"{self.name} gave a reply that cannot be read", busy=True)
        if data.get("error"):  # some services put a refusal in a reply that says 200
            code = data["error"].get("code") if isinstance(data["error"], dict) else None
            code = code if type(code) is int else None
            raise LLMAnswerError(f"{self.name} gave no answer{self._words(data['error'])}", code, busy=code is None or code in BUSY)
        choices = data.get("choices")
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        answer, finish = message.get("content"), str(first.get("finish_reason") or "")
        if not isinstance(answer, str) or not answer.strip():
            if message.get("refusal"):
                raise LLMAnswerError(f"{self.name} declined to answer{self._words(message['refusal'])}")
            why = " before max_tokens was used up; allow more" if finish == "length" else ""
            raise LLMAnswerError(f"{self.name} replied without an answer{why}", busy=not why)
        usage = {k: v for k, v in data["usage"].items() if type(v) is int} if isinstance(data.get("usage"), dict) else {}
        asked = usage.get("prompt_tokens", self._approximate_tokens(prompt))
        given = usage.get("completion_tokens", self._approximate_tokens(answer))
        return Completion(text=answer, model=str(data.get("model") or self.model_name), provider=self.name, finish_reason=finish, honesty="live",
                          usage={"prompt_tokens": asked, "completion_tokens": given, "total_tokens": usage.get("total_tokens", asked + given),
                                 "counted_by": "service" if {"prompt_tokens", "completion_tokens"} <= set(usage) else "estimate"})


class FallbackProvider(LLMProvider):
    """Asks the first provider, and the next one only when that one is busy, cannot be reached, or sends something that is
    no answer. The answer's ``instead_of`` then says why.

    A refused key or question is told at once: another provider would hide a fault that has to be put right.
    """

    def __init__(self, *providers: LLMProvider) -> None:
        if not providers:
            raise LLMUnavailable("no AI model is connected: no provider is given")
        self.providers = providers
        self.model_name = providers[0].model_name

    def complete(self, prompt: str, temperature: float | None = 0.0, max_tokens: int = 256) -> Completion:
        _check(prompt, temperature, max_tokens)
        reasons: list[str] = []
        for provider in self.providers:
            try:
                answer = provider.complete(prompt, temperature=temperature, max_tokens=max_tokens)
                return replace(answer, instead_of="; then ".join(reasons)) if reasons else answer
            except LLMServiceError as exc:
                if not exc.busy and not reasons:
                    raise
                reasons.append(str(exc))
                if not exc.busy:
                    raise LLMServiceError("; then ".join(reasons), exc.code) from None
        raise LLMServiceError("; then ".join(reasons), busy=True)


class DeterministicStubProvider(LLMProvider):
    """A stand-in for tests. No model is asked, every answer says so, and it is only had by its name."""

    model_name = "deterministic-stub-v1"
    SAYS = "Stub answer (a stand-in for tests, no model was asked) for: "

    def complete(self, prompt: str, temperature: float | None = 0.0, max_tokens: int = 256) -> Completion:
        _check(prompt, temperature, max_tokens)
        if "question:" in prompt.lower():
            asked = re.split("question:", prompt, flags=re.IGNORECASE)[-1].strip().split("\n")[0]
        elif "?" in prompt:
            asked = prompt.split("?")[0].strip() + "?"
        else:
            asked = re.split(r"[.\n]", prompt.strip())[0].strip()
        text = self.SAYS + asked
        if len(text) > max_tokens * 4:
            text = text[: max_tokens * 4].rsplit(" ", 1)[0] + "..."
        used = self._approximate_tokens(prompt), self._approximate_tokens(text)
        return Completion(text=text, model=self.model_name, provider="stand-in for tests", honesty="deterministic_stub",
                          usage={"prompt_tokens": used[0], "completion_tokens": used[1], "total_tokens": sum(used), "cost_usd": 0.0})


def _first_set(names: list[str], usual: str) -> str:
    return next((value for name in names if (value := (os.getenv(name) or "").strip())), usual)


def _model(given: str | None, variable: str) -> str:
    """Never one built in: services retire models, and each has its own price and quality."""
    model = str(given or os.getenv(variable) or "").strip()
    if not model:
        raise LLMUnavailable(f"no AI model is connected: {variable} is not set, the name of the model to ask")
    return model


class OpenAIProvider(OpenAIStyleProvider):
    """OpenAI, by its key and OPENAI_MODEL: which model is the product's to say. OPENAI_BASE_URL changes the address."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None, model: str | None = None) -> None:
        super().__init__(base_url or _first_set(["OPENAI_BASE_URL"], "https://api.openai.com/v1"), _model(model, "OPENAI_MODEL"),
                         "OPENAI_API_KEY", api_key=api_key, name="openai")


class KimiProvider(OpenAIStyleProvider):
    """Kimi (Moonshot), by its key and KIMI_MODEL: which model is the product's to say. KIMI_BASE_URL changes the address."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None, model: str | None = None) -> None:
        super().__init__(base_url or _first_set(["KIMI_BASE_URL", "MOONSHOT_BASE_URL"], "https://api.moonshot.ai/v1"),
                         _model(model, "KIMI_MODEL"), "KIMI_API_KEY", api_key=api_key or _first_set(["KIMI_API_KEY", "MOONSHOT_API_KEY"], ""), name="kimi")


_BY_NAME = {"stub": DeterministicStubProvider, "openai": OpenAIProvider, "kimi": KimiProvider, "moonshot": KimiProvider}


def _from_settings(prefix: str) -> OpenAIStyleProvider:
    given = {part: (os.getenv(f"{prefix}_{part}") or "").strip() for part in ("BASE_URL", "MODEL", "KEY_NAME", "LIMIT_FIELD")}
    if lacking := [f"{prefix}_{part}" for part in ("BASE_URL", "MODEL") if not given[part]]:
        raise LLMUnavailable(f"no AI model is connected: {' and '.join(lacking)} not set")
    return OpenAIStyleProvider(given["BASE_URL"], given["MODEL"], given["KEY_NAME"] or f"{prefix}_API_KEY",
                               limit_field=given["LIMIT_FIELD"] or "max_tokens")


def get_provider(provider_id: str | None = None, api_key: str | None = None, model: str | None = None) -> LLMProvider:
    """The provider the settings name, with its second one when that is set. Or one by its name: "openai", "kimi", or
    "stub", the stand-in for tests; ``api_key`` and ``model`` are for these. ``LLMUnavailable`` says what is missing."""
    if provider_id is None:
        first = _from_settings("LLM")
        second = any((os.getenv(f"LLM_SECOND_{part}") or "").strip() for part in ("BASE_URL", "MODEL", "KEY_NAME"))
        return FallbackProvider(first, _from_settings("LLM_SECOND")) if second else first
    made = _BY_NAME.get(provider_id) if isinstance(provider_id, str) else None
    if made is None:
        raise LLMConfigurationError(f"unknown provider_id: {provider_id!r}")
    return made() if made is DeterministicStubProvider else made(api_key=api_key, model=model)
