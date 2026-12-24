"""Google Drive block: list, search, walk a folder tree, download. Read only.

The whole code is the block's own folder, ``block_registry/google_drive/kgdrive``, which is what a product copies. This
class gives it the Store's way of being called; ``save`` is for the product's own code.
"""

from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.google_drive.kgdrive import DriveReader, signin
from block_registry.google_drive.kgdrive.drive import SAME, TAKES

_auth_mode = signin.auth_mode
_get_access_token = signin.get_access_token
_load_service_account = signin.load_service_account
_service_account_jwt = signin.service_account_jwt


class GoogleDriveBlock(DriveReader, UniversalBlock):
    """Google Drive: list, read, download files via OAuth 2.0"""

    name = "google_drive"
    version = "2.0"
    description = "Reads Google Drive: list, search, walk a folder tree, download — set GOOGLE_SERVICE_ACCOUNT_JSON, or GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET + GOOGLE_REFRESH_TOKEN, or GOOGLE_ACCESS_TOKEN"
    layer = 4
    tags = ["integration", "storage", "cloud", "google"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    ui_schema = {
        "input": {
            "type": "text",
            "accept": ["*/*"],
            "placeholder": "File ID, folder name, or search query...",
            "multiline": False,
        },
        "output": {
            "type": "list",
            "fields": [{"name": "files", "type": "array", "label": "Files"}],
        },
        "quick_actions": [
            {"icon": "️", "label": "Browse Drive", "prompt": "List files from Google Drive"},
            {"icon": "", "label": "Auth", "prompt": "Authenticate with Google Drive"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        return await DriveReader.process(self, input_data, params)
