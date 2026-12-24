"""
Microsoft 365 Integration Module
Handles Teams, Outlook, SharePoint, and OneDrive integration.
"""
import json
import os
import requests
from urllib.parse import quote

# Ported (real) from Cerebrum backend/app/integrations/microsoft_365.py.
# The SQLAlchemy Microsoft365Connection is not ported: connections are kept
# as records with the same field names in this block's own file. Their tokens
# are written there only encrypted, with DATA_ENCRYPTION_KEY; without that key
# they stay in this object's memory, the answer says so, and the product gives
# the token again beside a later call. Unconfigured calls fail closed
# (structured refusal) before any network request.
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict, Any
from uuid import uuid4
from pydantic import BaseModel, Field

from app.core.file_crypto import decrypt_bytes, encrypt_bytes, encryption_enabled
from app.core.kept import place
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


MICROSOFT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
TIMEOUT_SECONDS = 20


def _in_utc(moment: datetime) -> str:
    """A moment as Graph takes it beside "timeZone": "UTC". One without a zone of its own is taken as UTC."""
    return (moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment).isoformat()


def _part(value: Any, name: str) -> str:
    """One part of an address. An id or a file name of a request never leads to another place of the account."""
    text = str(value or "").strip()
    if not text or text in (".", ".."):
        raise ValueError(f"{name} is required")
    return quote(text, safe="")


class Microsoft365Connection(BaseModel):
    """Microsoft 365 connection record.

    Field names and semantics match the donor's SQLAlchemy model; the
    database session is replaced by the block's own file (see the block
    facade below). A missing/invalid credential degrades to a structured
    refusal, never to fabricated Graph data.
    """
    id: str
    tenant_id: Optional[str] = None
    project_id: Optional[str] = None
    organization_id: str = ""
    organization_name: Optional[str] = None
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_expires_at: Optional[datetime] = None
    scopes: List[str] = Field(default_factory=list)
    is_active: bool = True
    connected_by: Optional[str] = None
    connected_at: Optional[datetime] = None
    last_sync_at: Optional[datetime] = None
    settings: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# Pydantic Models

class TeamsMeetingRequest(BaseModel):
    title: str
    start_time: datetime
    end_time: datetime
    description: Optional[str] = None
    attendees: List[str] = []  # Email addresses


class TeamsMeetingResponse(BaseModel):
    id: str
    join_url: Optional[str] = None
    start_time: datetime
    end_time: datetime


class SharePointFolderRequest(BaseModel):
    folder_name: str
    parent_folder_id: Optional[str] = None


class OutlookEventRequest(BaseModel):
    subject: str
    start_time: datetime
    end_time: datetime
    attendees: List[str] = []
    location: Optional[str] = None
    body: Optional[str] = None


class Microsoft365Service:
    """Service for Microsoft 365 integration."""
    
    SCOPES = [
        "https://graph.microsoft.com/Calendars.ReadWrite",
        "https://graph.microsoft.com/Chat.ReadWrite",
        "https://graph.microsoft.com/Files.ReadWrite",
        "https://graph.microsoft.com/Group.ReadWrite.All",
        "https://graph.microsoft.com/Mail.ReadWrite",
        "https://graph.microsoft.com/OnlineMeetings.ReadWrite",
        "https://graph.microsoft.com/Sites.ReadWrite.All",
        "https://graph.microsoft.com/TeamMember.ReadWrite.All",
        "https://graph.microsoft.com/TeamsActivity.Send",
        "https://graph.microsoft.com/User.Read"
    ]
    
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
    
    def _get_headers(self, access_token: str) -> Dict[str, str]:
        """Get authorization headers."""
        return {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json"
        }
    
    def _refresh_token(self, connection: Microsoft365Connection) -> str:
        """Refresh access token."""
        url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
        
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": connection.refresh_token,
            "grant_type": "refresh_token"
        }
        
        response = requests.post(url, data=data, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        
        token_data = response.json()
        
        connection.access_token = token_data["access_token"]
        connection.token_expires_at = datetime.utcnow() + timedelta(seconds=int(token_data["expires_in"]))
        
        if "refresh_token" in token_data:
            connection.refresh_token = token_data["refresh_token"]
        
        return connection.access_token
    
    def _make_request(
        self,
        connection: Microsoft365Connection,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Make authenticated request to Microsoft Graph API."""
        # Check token expiration
        if not _token_usable(connection, datetime.utcnow()):
            access_token = self._refresh_token(connection)
        else:
            access_token = connection.access_token
        
        url = f"{MICROSOFT_GRAPH_BASE_URL}{endpoint}"
        headers = self._get_headers(access_token)
        
        if method == "GET":
            response = requests.get(url, headers=headers, timeout=TIMEOUT_SECONDS)
        elif method == "POST":
            response = requests.post(url, headers=headers, json=data, timeout=TIMEOUT_SECONDS)
        elif method == "PATCH":
            response = requests.patch(url, headers=headers, json=data, timeout=TIMEOUT_SECONDS)
        elif method == "DELETE":
            response = requests.delete(url, headers=headers, timeout=TIMEOUT_SECONDS)
        else:
            raise ValueError(f"Unsupported HTTP method: {method}")
        
        response.raise_for_status()
        return response.json() if response.content else {}
    
    def create_teams_meeting(
        self,
        connection: Microsoft365Connection,
        request: TeamsMeetingRequest
    ) -> TeamsMeetingResponse:
        """Create a Teams meeting."""
        endpoint = "/me/onlineMeetings"
        
        data = {
            "startDateTime": request.start_time.isoformat(),
            "endDateTime": request.end_time.isoformat(),
            "subject": request.title
        }
        
        if request.description:
            data["description"] = request.description
        
        if request.attendees:
            data["participants"] = {
                "attendees": [{"emailAddress": {"address": email}} for email in request.attendees]
            }
        
        result = self._make_request(connection, "POST", endpoint, data)
        
        return TeamsMeetingResponse(
            id=result.get("id"),
            join_url=result.get("joinWebUrl") or result.get("joinUrl"),
            start_time=request.start_time,
            end_time=request.end_time
        )
    
    def send_teams_message(
        self,
        connection: Microsoft365Connection,
        channel_id: str,
        message: str
    ) -> Dict[str, Any]:
        """Send a message to a Teams channel."""
        if not message.strip():
            raise ValueError("message is required")
        endpoint = f"/teams/{connection.settings.get('team_id')}/channels/{_part(channel_id, 'channel_id')}/messages"
        
        data = {
            "body": {
                "contentType": "html",
                "content": message
            }
        }
        
        return self._make_request(connection, "POST", endpoint, data)
    
    def create_sharepoint_folder(
        self,
        connection: Microsoft365Connection,
        request: SharePointFolderRequest
    ) -> Dict[str, Any]:
        """Create a SharePoint folder."""
        site_id = connection.settings.get("site_id")
        drive_id = connection.settings.get("drive_id")
        
        if request.parent_folder_id:
            endpoint = f"/sites/{site_id}/drives/{drive_id}/items/{_part(request.parent_folder_id, 'parent_folder_id')}/children"
        else:
            endpoint = f"/sites/{site_id}/drives/{drive_id}/root/children"
        
        data = {
            "name": request.folder_name,
            "folder": {},
            "@microsoft.graph.conflictBehavior": "rename"
        }
        
        return self._make_request(connection, "POST", endpoint, data)
    
    def upload_sharepoint_file(
        self,
        connection: Microsoft365Connection,
        folder_id: str,
        file_name: str,
        file_content: bytes
    ) -> Dict[str, Any]:
        """Upload a file to SharePoint."""
        site_id = connection.settings.get("site_id")
        drive_id = connection.settings.get("drive_id")
        
        endpoint = f"/sites/{site_id}/drives/{drive_id}/items/{_part(folder_id, 'folder_id')}:/{_part(file_name, 'file_name')}:/content"
        
        access_token = connection.access_token
        if not _token_usable(connection, datetime.utcnow()):
            access_token = self._refresh_token(connection)
        
        url = f"{MICROSOFT_GRAPH_BASE_URL}{endpoint}"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/octet-stream"
        }
        
        response = requests.put(url, headers=headers, data=file_content, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()
    
    def create_outlook_event(
        self,
        connection: Microsoft365Connection,
        request: OutlookEventRequest
    ) -> Dict[str, Any]:
        """Create an Outlook calendar event."""
        endpoint = "/me/events"
        
        data = {
            "subject": request.subject,
            "start": {
                "dateTime": _in_utc(request.start_time),
                "timeZone": "UTC"
            },
            "end": {
                "dateTime": _in_utc(request.end_time),
                "timeZone": "UTC"
            }
        }
        
        if request.attendees:
            data["attendees"] = [{"emailAddress": {"address": email}} for email in request.attendees]
        
        if request.location:
            data["location"] = {"displayName": request.location}
        
        if request.body:
            data["body"] = {"contentType": "HTML", "content": request.body}
        
        return self._make_request(connection, "POST", endpoint, data)
    
    def get_user_profile(
        self,
        connection: Microsoft365Connection
    ) -> Dict[str, Any]:
        """Get connected user's profile."""
        return self._make_request(connection, "GET", "/me")
    
    def get_teams_channels(
        self,
        connection: Microsoft365Connection
    ) -> Dict[str, Any]:
        """The channels of the team, every page of them. ``more`` says that there are some that were not read."""
        endpoint = f"/teams/{connection.settings.get('team_id')}/channels"
        channels: List[Dict[str, Any]] = []
        read = set()
        while endpoint and endpoint not in read:
            read.add(endpoint)
            result = self._make_request(connection, "GET", endpoint)
            channels += result.get("value", [])
            link = str(result.get("@odata.nextLink") or "")
            if not link:
                return {"channels": channels}
            # the token goes to Graph alone
            endpoint = link[len(MICROSOFT_GRAPH_BASE_URL):] if link.startswith(MICROSOFT_GRAPH_BASE_URL + "/") else ""
        return {"channels": channels, "more": "the service has more channels than these: its link to the next page could not be followed"}
    
    def sync_project_to_teams(
        self,
        connection: Microsoft365Connection,
        project_id: str,
        project_name: str
    ) -> Dict[str, Any]:
        """Create Teams channel for a project."""
        if not project_name.strip() or len(project_name) > 50:
            raise ValueError(f"a Teams channel name has 1 to 50 characters; this one has {len(project_name)}")
        team_id = connection.settings.get("team_id")
        endpoint = f"/teams/{team_id}/channels"
        
        data = {
            "displayName": project_name,
            "description": f"Project channel for {project_name}",
            "membershipType": "standard"
        }
        
        return self._make_request(connection, "POST", endpoint, data)
    
    def send_project_notification(
        self,
        connection: Microsoft365Connection,
        channel_id: str,
        notification_type: str,
        data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Send project notification to Teams."""
        # Format message based on notification type
        if notification_type == "task_assigned":
            message = self._notice("New Task Assigned", data, task_title="Task", assignee_name="Assigned to", due_date="Due")
        elif notification_type == "rfi_created":
            message = self._notice("New RFI Submitted", data, rfi_subject="Subject", submitter_name="From")
        elif data.get("message"):
            message = f"<p>{data['message']}</p>"
        else:
            raise ValueError("data.message is required")
        
        return self.send_teams_message(connection, channel_id, message)

    @staticmethod
    def _notice(title: str, data: Dict[str, Any], **lines: str) -> str:
        """The lines that are given. The first is what the notice is about, and is needed."""
        about = next(iter(lines))
        if not data.get(about):
            raise ValueError(f"data.{about} is required")
        return f"<h3>{title}</h3>" + "".join(f"<p><b>{label}:</b> {data[name]}</p>" for name, label in lines.items() if data.get(name))

# ---------------------------------------------------------------------------
# Store block facade (adapter glue over the ported donor service)
# ---------------------------------------------------------------------------


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "microsoft_365", "status": status, "result": result, "error": error, "detail": detail}


def _token_usable(connection: Microsoft365Connection, now: datetime) -> bool:
    if connection.access_token is None:
        return False
    ends = connection.token_expires_at
    if ends is None:
        return True
    if ends.tzinfo is not None:
        ends = ends.astimezone(timezone.utc).replace(tzinfo=None)
    return now < ends


class Microsoft365Block(UniversalBlock):
    """Microsoft 365 Graph integration ported from Cerebrum."""

    name = "microsoft_365"
    version = "1.0.0"
    description = (
        "real: Microsoft 365 Graph integration (Teams meetings/messages, "
        "SharePoint folders/files, Outlook calendar events) ported from "
        "Cerebrum backend/app/integrations/microsoft_365.py. Connections are "
        "kept from call to call; their tokens only encrypted, with "
        "DATA_ENCRYPTION_KEY, and otherwise given again beside each call. "
        "Requests go to graph.microsoft.com only with a usable token. "
        "Unconfigured calls fail closed with a structured refusal."
    )
    layer = 3
    tags = ["microsoft365", "teams", "sharepoint", "outlook", "graph", "connector", "enterprise"]
    requires = []

    default_config = {}
    keeps = ("_connections",)
    CALLS = ("create_teams_meeting", "send_teams_message", "create_sharepoint_folder", "upload_sharepoint_file", "create_outlook_event",
             "get_user_profile", "get_teams_channels", "sync_project_to_teams", "send_project_notification")
    one_call = True

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "create_connection", "organization_id": "tenant-guid", "access_token": "...", "token_expires_at": "2026-12-31T00:00:00", "settings": {"team_id": "t", "site_id": "s", "drive_id": "d"}}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._connections: Dict[str, Dict[str, Any]] = {}
        self._tokens: Dict[str, Dict[str, Any]] = {}  # of this object alone: never written
        self._service = Microsoft365Service(
            os.getenv("MICROSOFT365_CLIENT_ID", ""),
            os.getenv("MICROSOFT365_CLIENT_SECRET", ""),
        )

    @only_what_is_said(keep=("file_content", "is_active"))
    async def process(self, input_data, params=None):
        payload = {**(params or {}), **input_data}
        action = str(payload.get("action", "status")).lower()
        try:
            if action == "status":
                return _envelope("ok", {"service": "microsoft_365", "scopes": Microsoft365Service.SCOPES, "connections": len(self._connections)})
            if action == "create_connection":
                return self._create_connection(payload)
            if action == "get_connection":
                return self._get_connection(payload)
            conn = self._resolve(payload)
            before = conn.access_token if conn else None
            if conn is None:
                return _envelope("error", error="connection not found", detail={"action": action})
            if not conn.is_active:
                return _envelope("refused", error="connection is inactive", detail={"connection_id": conn.id})
            if action in self.CALLS:
                answer = self._call(action, conn, payload)
                if conn.access_token != before:  # refreshed on the way
                    self._save(conn)
                return answer
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["status", "create_connection", "get_connection", "create_teams_meeting", "send_teams_message", "create_sharepoint_folder", "upload_sharepoint_file", "create_outlook_event", "get_user_profile", "get_teams_channels", "sync_project_to_teams", "send_project_notification"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        # the shared base reads and writes what is kept; this block's consumers read its own envelope
        answer = (await super().execute(input_data, params))["result"]
        if "block_id" not in answer:
            return _envelope("error", error=answer["error"])
        if "kept" in answer and isinstance(answer["result"], dict):
            answer["result"] = {**answer["result"], "kept": answer["kept"]}
        return answer

    # -- internals ---------------------------------------------------------

    def _save(self, conn: Microsoft365Connection) -> None:
        said = conn.model_dump(mode="json")
        tokens = {name: said.pop(name) for name in ("access_token", "refresh_token")}
        self._tokens[conn.id] = tokens
        sealed = encryption_enabled() and any(tokens.values())
        self._connections[conn.id] = {**said, "sealed": encrypt_bytes(json.dumps(tokens).encode()).decode() if sealed else None}

    def _shown(self, conn: Microsoft365Connection) -> Dict[str, Any]:
        """The connection without its tokens: whether they are there, and whether a later call will find them."""
        said = conn.model_dump(mode="json", exclude={"access_token", "refresh_token"})
        said.update(has_access_token=bool(conn.access_token), has_refresh_token=bool(conn.refresh_token))
        if (conn.access_token or conn.refresh_token) and place(self) and not self._connections[conn.id].get("sealed"):
            said["tokens_kept"] = "no: DATA_ENCRYPTION_KEY is not set; give access_token beside each later call"
        return said

    def _create_connection(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        conn_id = str(payload.get("connection_id") or payload.get("id") or f"conn-{uuid4().hex[:12]}")
        if conn_id in self._connections:
            return _envelope("error", error="connection id already exists", detail={"connection_id": conn_id})
        try:
            conn = Microsoft365Connection(
                id=conn_id,
                tenant_id=payload.get("tenant_id"),
                project_id=payload.get("project_id"),
                organization_id=str(payload.get("organization_id", "")),
                organization_name=payload.get("organization_name"),
                access_token=payload.get("access_token"),
                refresh_token=payload.get("refresh_token"),
                token_expires_at=payload.get("token_expires_at"),
                scopes=payload.get("scopes") or [],
                connected_by=payload.get("connected_by"),
                is_active=bool(payload.get("is_active", True)),
                settings=payload.get("settings") if isinstance(payload.get("settings"), dict) else {},
            )
        except Exception as exc:
            return _envelope("error", error=f"invalid connection payload: {exc}", detail={"type": type(exc).__name__})
        self._save(conn)
        return _envelope("ok", {"connection": self._shown(conn)})

    def _get_connection(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        conn = self._resolve(payload)
        if conn is None:
            return _envelope("error", error="connection not found", detail={"connection_id": payload.get("connection_id")})
        return _envelope("ok", {"connection": self._shown(conn)})

    def _resolve(self, payload: Dict[str, Any]) -> Optional[Microsoft365Connection]:
        """The connection, unless the call says a tenant, organization or project that is not its own."""
        said = self._connections.get(str(payload.get("connection_id", "")))
        if said is None or any(payload.get(name) and str(payload[name]) != str(said.get(name)) for name in ("tenant_id", "organization_id", "project_id")
                               if not (name == "project_id" and payload.get("action") == "sync_project_to_teams")):
            return None
        sealed = said.get("sealed")
        tokens = json.loads(decrypt_bytes(sealed.encode())) if sealed else self._tokens.get(said["id"], {})
        given = {name: payload[name] for name in ("access_token", "token_expires_at") if payload.get(name)}
        if "access_token" in given and "token_expires_at" not in given:
            given["token_expires_at"] = None
        return Microsoft365Connection(**{**{k: v for k, v in said.items() if k != "sealed"}, **tokens, **given})

    def _call(self, action: str, conn: Microsoft365Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Fail-closed credential gate: refuse before any network request when
        # there is no usable token, and refuse a refresh when the client
        # credentials needed for it are not configured.
        now = datetime.utcnow()
        if not _token_usable(conn, now):
            if not conn.refresh_token:
                return _envelope("refused", error="no usable access token and no refresh token", detail={"connection_id": conn.id, "action": action})
            if not (self._service.client_id and self._service.client_secret):
                return _envelope("refused", error="access token expired and OAuth client credentials are not configured (MICROSOFT365_CLIENT_ID/MICROSOFT365_CLIENT_SECRET)", detail={"connection_id": conn.id, "action": action})
        if action == "create_teams_meeting":
            req = TeamsMeetingRequest(**payload.get("meeting", {}))
            resp = self._service.create_teams_meeting(conn, req)
            return _envelope("ok", {"meeting": resp.model_dump(mode="json")})
        if action == "send_teams_message":
            if not conn.settings.get("team_id"):
                return _envelope("refused", error="connection settings must carry team_id for Teams messages", detail={"connection_id": conn.id})
            result = self._service.send_teams_message(conn, str(payload.get("channel_id", "")), str(payload.get("message", "")))
            return _envelope("ok", {"sent": result})
        if action == "create_sharepoint_folder":
            if not (conn.settings.get("site_id") and conn.settings.get("drive_id")):
                return _envelope("refused", error="connection settings must carry site_id and drive_id for SharePoint", detail={"connection_id": conn.id})
            req = SharePointFolderRequest(**payload.get("folder", {}))
            result = self._service.create_sharepoint_folder(conn, req)
            return _envelope("ok", {"folder": result})
        if action == "upload_sharepoint_file":
            if not (conn.settings.get("site_id") and conn.settings.get("drive_id")):
                return _envelope("refused", error="connection settings must carry site_id and drive_id for SharePoint", detail={"connection_id": conn.id})
            content = payload.get("file_content")
            if isinstance(content, str):
                content = content.encode("utf-8")
            if not isinstance(content, bytes):
                return _envelope("error", error="upload_sharepoint_file requires file_content bytes (or a str)")
            result = self._service.upload_sharepoint_file(conn, str(payload.get("folder_id", "")), str(payload.get("file_name", "")), content)
            return _envelope("ok", {"uploaded": result})
        if action == "create_outlook_event":
            req = OutlookEventRequest(**payload.get("event", {}))
            result = self._service.create_outlook_event(conn, req)
            return _envelope("ok", {"event": result})
        if action == "get_user_profile":
            return _envelope("ok", {"profile": self._service.get_user_profile(conn)})
        if action == "get_teams_channels":
            if not conn.settings.get("team_id"):
                return _envelope("refused", error="connection settings must carry team_id for Teams channels", detail={"connection_id": conn.id})
            return _envelope("ok", self._service.get_teams_channels(conn))
        if action == "sync_project_to_teams":
            if not conn.settings.get("team_id"):
                return _envelope("refused", error="connection settings must carry team_id for Teams sync", detail={"connection_id": conn.id})
            result = self._service.sync_project_to_teams(conn, str(payload.get("project_id", "")), str(payload.get("project_name", "")))
            return _envelope("ok", {"synced": result})
        if action == "send_project_notification":
            if not conn.settings.get("team_id"):
                return _envelope("refused", error="connection settings must carry team_id for Teams notifications", detail={"connection_id": conn.id})
            result = self._service.send_project_notification(conn, str(payload.get("channel_id", "")), str(payload.get("notification_type", "")), payload.get("data") if isinstance(payload.get("data"), dict) else {})
            return _envelope("ok", {"notification": result})
        return _envelope("error", error=f"unhandled action: {action}")
