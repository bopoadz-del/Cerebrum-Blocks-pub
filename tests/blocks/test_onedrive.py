"""Tests for OneDrive Block."""

import pytest
from unittest.mock import patch
from app.blocks.onedrive import OneDriveBlock


@pytest.fixture
def onedrive_block():
    return OneDriveBlock()


@pytest.mark.asyncio
async def test_onedrive_block_execute_structure(onedrive_block):
    """Test that OneDrive block returns standardized JSON structure."""
    # No sign-in: the answer keeps its shape and no request is made.
    with patch("app.blocks.onedrive.os.getenv", side_effect=lambda _name, default=None: default):
        result = await onedrive_block.execute(
            None,
            {"operation": "list"}
        )
    
    # Assert standardized keys
    assert "block" in result
    assert result["block"] == "onedrive"
    assert "request_id" in result
    assert "status" in result
    assert "result" in result
    assert "confidence" in result
    assert "metadata" in result
    assert "source_id" in result
    assert "processing_time_ms" in result


@pytest.mark.asyncio
async def test_onedrive_block_metadata(onedrive_block):
    """Test OneDrive block metadata."""
    assert onedrive_block.name == "onedrive"
    assert onedrive_block.config.version == "2.0"
    assert "file_id" in onedrive_block.config.supported_outputs
    assert "metadata" in onedrive_block.config.supported_outputs
    assert onedrive_block.config.requires_api_key == True


@pytest.mark.asyncio
async def test_onedrive_block_without_sign_in(onedrive_block):
    """Not signed in is an error with the way to sign in, never an empty list of files answered as success."""
    with patch("app.blocks.onedrive.os.getenv", side_effect=lambda _name, default=None: default):
        result = await onedrive_block.execute(
            None,
            {"operation": "list"}
        )
    
    assert result["block"] == "onedrive"
    assert result["status"] == "error"
    assert "No OneDrive credentials configured" in result["result"]["error"]
