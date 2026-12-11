"""LLM provider configuration — provider-agnostic, read from the environment only.

The platform names no LLM vendor. An operator points it at any endpoint that
speaks one of the supported protocol families:

``LLM_PROVIDER``
    The protocol family: ``openai_compatible`` (``POST {base}/chat/completions``,
    bearer auth) or ``anthropic`` (``POST {base}/v1/messages``, ``x-api-key``).
``LLM_BASE_URL``
    The endpoint's API base, e.g. ``https://llm.example.internal/v1``.
``LLM_MODEL``
    The model identifier the endpoint serves.
``LLM_API_KEY``
    The credential. Required for ``anthropic``; optional for
    ``openai_compatible`` (a self-hosted endpoint may need none, in which case
    no ``Authorization`` header is sent).
``LLM_TIMEOUT_S`` (optional)
    Per-request timeout in seconds (default 60).
``LLM_VISION_MODEL`` (optional)
    The model used for image requests; defaults to ``LLM_MODEL``.

Nothing has a default vendor, URL or model. When the configuration is
incomplete, :func:`llm_settings` raises :class:`LLMNotConfigured` — a typed
``unavailable`` failure — naming exactly which variables are missing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional

from app.core.http_errors import BlockUnavailable

OPENAI_COMPATIBLE = "openai_compatible"
ANTHROPIC = "anthropic"
#: The protocol families the shared client speaks.
PROTOCOL_FAMILIES = (OPENAI_COMPATIBLE, ANTHROPIC)

ENV_PROVIDER = "LLM_PROVIDER"
ENV_BASE_URL = "LLM_BASE_URL"
ENV_MODEL = "LLM_MODEL"
ENV_API_KEY = "LLM_API_KEY"
ENV_TIMEOUT = "LLM_TIMEOUT_S"
ENV_VISION_MODEL = "LLM_VISION_MODEL"
#: Every variable the configuration reads (for tests and manifests).
ENV_VARS = (ENV_PROVIDER, ENV_BASE_URL, ENV_MODEL, ENV_API_KEY, ENV_TIMEOUT, ENV_VISION_MODEL)

DEFAULT_TIMEOUT_S = 60.0


class LLMNotConfigured(BlockUnavailable):
    """No usable LLM provider is configured (a missing or invalid setting)."""

    def __init__(self, message: str, missing: Optional[List[str]] = None):
        super().__init__(message)
        self.missing = list(missing or [])


@dataclass(frozen=True)
class LLMSettings:
    """A complete, validated provider configuration."""

    provider: str
    base_url: str
    model: str
    api_key: str = field(repr=False, default="")
    timeout_s: float = DEFAULT_TIMEOUT_S
    vision_model: str = ""

    @property
    def endpoint(self) -> str:
        """The request URL for this protocol family."""
        base = self.base_url.rstrip("/")
        if self.provider == ANTHROPIC:
            if base.endswith("/messages"):
                return base
            if base.endswith("/v1"):
                return base + "/messages"
            return base + "/v1/messages"
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def describe(self, model: Optional[str] = None) -> Dict[str, str]:
        """What a block reports as its provider: family + model, never the key."""
        return {"provider": self.provider, "model": model or self.model}


def _env(env: Mapping[str, str], name: str) -> str:
    return (env.get(name) or "").strip()


def llm_settings(env: Optional[Mapping[str, str]] = None) -> LLMSettings:
    """The configured provider, or :class:`LLMNotConfigured` when incomplete."""
    env = os.environ if env is None else env
    # Literal names (not the constants) so the contract scanner
    # (scripts/sync_block_contract.py) records each read on the blocks' manifests.
    provider = _env(env, "LLM_PROVIDER").lower()
    base_url = _env(env, "LLM_BASE_URL")
    model = _env(env, "LLM_MODEL")
    api_key = _env(env, "LLM_API_KEY")

    missing = [name for name, value in ((ENV_PROVIDER, provider), (ENV_BASE_URL, base_url),
                                        (ENV_MODEL, model)) if not value]
    if provider == ANTHROPIC and not api_key:
        missing.append(ENV_API_KEY)
    if missing:
        raise LLMNotConfigured(
            "no LLM provider configured: set " + ", ".join(missing)
            + f" ({ENV_PROVIDER} is one of: {', '.join(PROTOCOL_FAMILIES)})",
            missing=missing,
        )
    if provider not in PROTOCOL_FAMILIES:
        raise LLMNotConfigured(
            f"no LLM provider configured: {ENV_PROVIDER}={provider!r} is not a supported "
            f"protocol family (one of: {', '.join(PROTOCOL_FAMILIES)})",
            missing=[ENV_PROVIDER],
        )
    if not base_url.lower().startswith(("http://", "https://")):
        raise LLMNotConfigured(
            f"no LLM provider configured: {ENV_BASE_URL} must be an http(s) URL",
            missing=[ENV_BASE_URL])

    raw_timeout = _env(env, "LLM_TIMEOUT_S")
    timeout_s = DEFAULT_TIMEOUT_S
    if raw_timeout:
        try:
            timeout_s = float(raw_timeout)
        except ValueError:
            raise LLMNotConfigured(
                f"no LLM provider configured: {ENV_TIMEOUT} must be a number of seconds",
                missing=[ENV_TIMEOUT]) from None
        if timeout_s <= 0:
            raise LLMNotConfigured(
                f"no LLM provider configured: {ENV_TIMEOUT} must be positive",
                missing=[ENV_TIMEOUT])

    return LLMSettings(
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_s=timeout_s,
        vision_model=_env(env, "LLM_VISION_MODEL") or model,
    )


def llm_configured(env: Optional[Mapping[str, str]] = None) -> bool:
    """True when :func:`llm_settings` would succeed."""
    return llm_status(env)["configured"] is True


def llm_status(env: Optional[Mapping[str, str]] = None) -> Dict[str, object]:
    """Health view: whether a provider is configured, and which (no secrets)."""
    try:
        settings = llm_settings(env)
    except LLMNotConfigured as exc:
        return {"configured": False, "error": str(exc), "missing": exc.missing}
    return {"configured": True, **settings.describe()}
