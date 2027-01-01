"""Tests for Web Block. The page is served by a stand-in of the site: nothing resolves or dials out."""

import socket

import httpx
import pytest
from app.blocks import WebBlock

_PAGE = "<html><head><title>A page</title></head><body><p>Words of the page.</p><a href='/next'>next</a></body></html>"


@pytest.fixture(autouse=True)
def _the_site(monkeypatch):
    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    async def get(self, url, **kwargs):
        return httpx.Response(200, headers={"content-type": "text/html"}, text=_PAGE, request=httpx.Request("GET", url))

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)


@pytest.fixture
def web_block():
    return WebBlock()


@pytest.mark.asyncio
async def test_web_block_execute_structure(web_block):
    """Test that Web block returns standardized JSON structure."""
    result = await web_block.execute(
        "https://example.com",
        {"operation": "fetch"}
    )
    assert result["result"]["title"] == "A page"
    
    # Assert standardized keys
    assert "block" in result
    assert result["block"] == "web"
    assert "request_id" in result
    assert "status" in result
    assert "result" in result
    assert "confidence" in result
    assert "metadata" in result
    assert "source_id" in result
    assert "processing_time_ms" in result


@pytest.mark.asyncio
async def test_web_block_metadata(web_block):
    """Test Web block metadata."""
    assert web_block.name == "web"
    assert web_block.config.version == "2.0"
    assert "content" in web_block.config.supported_outputs
    assert "data" in web_block.config.supported_outputs
    assert web_block.config.requires_api_key == False


@pytest.mark.asyncio
async def test_web_block_scrape(web_block):
    """Test Web block scrape operation."""
    result = await web_block.execute(
        "https://example.com",
        {"operation": "scrape"}
    )
    
    assert result["block"] == "web"
    assert "result" in result


@pytest.mark.asyncio
async def test_web_block_api_request(web_block):
    """Test Web block API request operation."""
    result = await web_block.execute(
        "https://api.example.com/data",
        {"operation": "api", "method": "GET"}
    )
    
    assert result["block"] == "web"
    assert "result" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["mock", "offline"])
@pytest.mark.parametrize("url", ["https://example.com", "https://docs.example.org/a"])
async def test_no_provider_stands_in_for_the_page(web_block, provider, url):
    out = await web_block.process(url, {"operation": "fetch", "provider": provider})
    assert out["status"] == "error" and out["error"].startswith(f"unknown provider: {provider}"), out
    assert "content" not in out and "text" not in out
