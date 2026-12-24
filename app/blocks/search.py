"""Search Block - the public search engines of the ddgs package, one after the other, or the Serper API

Without a key the query goes to the engines of ``engines`` in their order until
one answers; the answer names those that were asked, and each result the one it
came from. With SERPER_API_KEY set it goes to Serper only.
"""

import asyncio
import os
from typing import Any, Dict, List
from urllib.parse import urlparse

import httpx

from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind
from app.core.one_call import one_call

_TIMEOUT = 20.0
_SERPER_URL = "https://google.serper.dev/search"


async def _search_engines(query: str, num: int, engines: List[str], asked: List[str]) -> list:
    """The results of the first engine that answers. ``asked`` is filled with each one the query was sent to."""
    from ddgs import DDGS
    from ddgs.engines import ENGINES

    loop = asyncio.get_event_loop()

    def _sync_search(engine: str) -> list:
        with DDGS() as ddgs:
            # Named, for by itself ddgs asks several at once and does not say which one a result came from.
            return list(ddgs.text(query, max_results=num, backend=engine))

    raw, why = None, []
    for engine in engines:
        if engine not in ENGINES.get("text", {}):  # ddgs would ask any other one in its place
            why.append(f"{engine}: not in this version of the ddgs package")
            continue
        asked.append(engine)
        try:
            raw = await loop.run_in_executor(None, _sync_search, engine)
            break
        except Exception as exc:  # the next engine is asked; when none answers, each says why
            why.append(f"{engine}: {exc}")
    if raw is None:
        raise RuntimeError("no engine gave a result. " + "; ".join(why))

    results = []
    for item in raw:
        results.append({
            "title": item.get("title", ""),
            "url": item.get("href", ""),
            "snippet": item.get("body", ""),
            "display_url": urlparse(item.get("href", "")).netloc,
            "source": asked[-1],
        })
    return results


async def _search_serper(query: str, num: int, api_key: str) -> list:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.post(
            _SERPER_URL,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "num": num},
        )
        resp.raise_for_status()
        data = resp.json()

    results = []
    for item in data.get("organic", [])[:num]:
        results.append({
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "snippet": item.get("snippet", ""),
            "display_url": urlparse(item.get("link", "")).netloc,
            "position": item.get("position"),
            "source": "serper",
        })
    return results


class SearchBlock(UniversalBlock):
    """Real-time web search — public engines (no API key) or Serper API"""

    name = "search"
    version = "2.0"
    description = (
        "Searches the web. Without a key the query goes to public engines in turn until one answers: DuckDuckGo, Brave, Yahoo, Mojeek, Yandex; the product may "
        "name others or fewer in engines. With SERPER_API_KEY it goes to the Serper API only. The answer names every engine that was asked, and each result its own."
    )
    layer = 3
    tags = ["domain", "search", "web"]
    requires = []

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "Search the web...",
            "multiline": False,
        },
        "output": {
            "type": "list",
            "fields": [{"name": "results", "type": "array", "label": "Results"}],
        },
        "quick_actions": [{"icon": "🔍", "label": "Search", "prompt": "Search for"}],
    }

    MOST = 20
    default_config = {"engines": ["duckduckgo", "brave", "yahoo", "mojeek", "yandex"]}
    #: Whom the query is sent to is the product's to say, beside the input.
    call_config_keys = ("engines",)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        inside = input_data if isinstance(input_data, dict) else {"query": input_data} if isinstance(input_data, str) and input_data.strip() else {}
        said = one_call(inside, params, same=(("query", "text", "input"),))
        query = said.get("query")
        if not isinstance(query, str) or not query.strip():
            return {"status": "error", "error": "Query is required"}
        num = said.get("num_results", 10)
        if isinstance(num, bool) or not isinstance(num, int) or not 1 <= num <= self.MOST:
            return {"status": "error", "error": f"num_results must be a whole number from 1 to {self.MOST}"}

        if inside.get("engines") is not None and params.get("engines") is None:
            return {"status": "error", "error": "engines is said only in the input; it is the product's to say, beside it"}
        engines = self.config.get("engines")
        if not isinstance(engines, (list, tuple)) or not engines or not all(isinstance(e, str) and e.strip() for e in engines):
            return {"status": "error", "error": "engines must be a list of the engines' names"}

        serper_key = os.getenv("SERPER_API_KEY", "")

        # The tests request provider="mock": a deterministic offline result,
        # before any network call. Outside a test run it is refused: a made-up
        # page is no answer to a user.
        if params.get("provider") == "mock":
            if os.getenv("ENV", "").strip().lower() != "test":
                return {"status": "error", "error": "provider 'mock' gives a made-up result and is for test runs (ENV=test) only"}
            return {
                "status": "success",
                "query": query,
                "results": [
                    {
                        "title": "Mock Search Result",
                        "url": "https://example.com/mock",
                        "snippet": "Deterministic offline mock result - no network.",
                        "display_url": "example.com",
                        "source": "mock",
                    }
                ],
                "total": 1,
                "provider": "mock",
            }

        asked: List[str] = ["serper"] if serper_key else []

        try:
            if serper_key:
                results = await _search_serper(query.strip(), num, serper_key)
            else:
                results = await _search_engines(query.strip(), num, [e.strip().lower() for e in engines], asked)

            return {
                "status": "success",
                "query": query,
                "results": results,
                "total": len(results),
                "asked": num,
                "provider": asked[-1],
                "engines_asked": asked,
            }

        except httpx.TimeoutException:
            return {"status": "error", "error": "Search timed out"}
        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e), "provider": asked[-1] if asked else None, "engines_asked": asked}
