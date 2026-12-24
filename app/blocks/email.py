"""Email Block - SendGrid, AWS SES or SMTP, set up by the product.

The provider, its key and the sender come from the block's config or from the environment, never from a request.
"""
import asyncio
import base64
import os
import re
from typing import Any, Dict, List, Optional

from app.core.http_errors import UNAVAILABLE, error_kind
from app.core.universal_base import UniversalBlock

#: setting -> the environment variable that holds it when the config does not
_SETTINGS = {
    "provider": "EMAIL_PROVIDER",
    "sendgrid_key": "SENDGRID_API_KEY",
    "from_email": "DEFAULT_FROM_EMAIL",
    "smtp_host": "SMTP_HOST",
    "smtp_port": "SMTP_PORT",
    "smtp_user": "SMTP_USER",
    "smtp_pass": "SMTP_PASS",
    "ses_region": "AWS_REGION",
}
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


class EmailBlock(UniversalBlock):
    """Email sending - SendGrid, AWS SES, SMTP"""
    name = "email"
    version = "1.0.0"
    description = (
        "Sends one email through SendGrid, AWS SES or SMTP. The product sets the provider, its key and the sender in the "
        "environment (EMAIL_PROVIDER, SENDGRID_API_KEY, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, AWS_REGION, "
        "DEFAULT_FROM_EMAIL); a request cannot. A recipient said beside the input holds over the request. 'sent' means "
        "the provider took the message, not that it arrived"
    )
    requires = []
    one_call = True
    layer = 5  # Integration layer
    tags = ["email", "notification", "integration"]
    default_config = {}

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Recipient, subject, body, template data', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['send', 'send_template', 'validate_address'], 'default': 'send'}],
        'quick_actions': [],
    }

    TEMPLATES = {
        "welcome": "Welcome {name}! Your API key is {api_key}",
        "alert": "Alert: {message}",
        "report": "Daily report for {date}: {summary}",
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        given = {name: (config or {}).get(name) or os.getenv(env) for name, env in _SETTINGS.items()}
        self.api_key = given["sendgrid_key"]
        self.smtp_host = given["smtp_host"]
        self.smtp_port = int(given["smtp_port"] or 587)
        self.smtp_user = given["smtp_user"]
        self.smtp_pass = given["smtp_pass"]
        self.ses_region = given["ses_region"]
        self.from_email = given["from_email"]
        self.provider = given["provider"] or ("sendgrid" if self.api_key else "smtp" if self.smtp_host else None)

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        data, problem = self.input_object(input_data)
        if problem:
            return {"error": problem}
        action = (params or {}).get("action") or data.get("action")
        if action == "send":
            return await self._send_email(data)
        elif action == "send_template":
            return await self._send_template(data)
        elif action == "validate_address":
            return await self._validate_address(data)
        return {"error": f"Unknown action: {action}. It takes send, send_template, validate_address"}

    def _not_set_up(self) -> Optional[str]:
        missing = {
            None: "EMAIL_PROVIDER, or SENDGRID_API_KEY, or SMTP_HOST",
            "sendgrid": None if self.api_key else "SENDGRID_API_KEY",
            "smtp": None if self.smtp_host else "SMTP_HOST",
            "ses": None if self.ses_region else "AWS_REGION",
        }
        if self.provider not in missing:
            return f"Unknown provider: {self.provider}. It takes sendgrid, ses, smtp"
        lacks = missing[self.provider] or (None if self.from_email else "DEFAULT_FROM_EMAIL")
        return f"email is not set up: the product sets {lacks}" if lacks else None

    async def _send_email(self, data: Dict) -> Dict:
        """Send email"""
        to, subject, body, html = (data.get(n) for n in ("to", "subject", "body", "html"))
        attachments = data.get("attachments") or []
        if not isinstance(to, str) or not _ADDRESS.fullmatch(to.strip()):
            return {"error": "'to' must be one email address"}
        if not isinstance(subject, str) or not subject.strip() or "\n" in subject or "\r" in subject:
            return {"error": "'subject' must be one line of text"}
        if not any(isinstance(t, str) and t.strip() for t in (body, html)):
            return {"error": "'body' or 'html' is required: an empty message is not sent"}
        if not isinstance(attachments, list) or not all(
                isinstance(a, dict) and a.get("filename") and isinstance(a.get("content"), (str, bytes)) for a in attachments):
            return {"error": "each attachment needs 'filename' and 'content' (text, or bytes)"}
        if problem := self._not_set_up():
            return {"error": problem, "error_kind": UNAVAILABLE}
        files = [{**a, "content": a["content"].encode("utf-8") if isinstance(a["content"], str) else a["content"]} for a in attachments]
        send = {"sendgrid": self._send_sendgrid, "ses": self._send_ses, "smtp": self._send_smtp}[self.provider]
        try:
            return await send(to.strip(), subject, body, html, files)
        except ImportError as e:
            return {"error": f"{e.name} is not installed", "error_kind": UNAVAILABLE}
        except Exception as e:  # noqa: BLE001 - whatever the provider's library raises
            return {"error": f"{self.provider} did not take the message: {type(e).__name__}: {e}", "error_kind": error_kind(e)}

    async def _send_sendgrid(self, to: str, subject: str, body: str, html: str, attachments: List[Dict]) -> Dict:
        """Send via SendGrid"""
        import httpx

        content = [{"type": "text/plain", "value": body}] if body else []
        content += [{"type": "text/html", "value": html}] if html else []
        payload = {
            "personalizations": [{"to": [{"email": to}]}],
            "from": {"email": self.from_email},
            "subject": subject,
            "content": content,
        }
        if attachments:
            payload["attachments"] = [{"filename": a["filename"], "content": base64.b64encode(a["content"]).decode(),
                                       "type": a.get("type", "application/octet-stream")} for a in attachments]
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.sendgrid.com/v3/mail/send",
                headers={"Authorization": f"Bearer {self.api_key.strip()}"},
                json=payload,
            )
        if resp.status_code in (200, 202):
            return {"sent": True, "provider": "sendgrid", "to": to}
        return {"error": f"SendGrid error: {resp.text[:500]}", "http_status": resp.status_code}

    def _message(self, to: str, subject: str, body: str, html: str, attachments: List[Dict]):
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.from_email, to, subject
        if body:
            msg.set_content(body)
            if html:
                msg.add_alternative(html, subtype="html")
        else:
            msg.set_content(html, subtype="html")
        for a in attachments:
            kind, _, sub = str(a.get("type") or "application/octet-stream").partition("/")
            msg.add_attachment(a["content"], maintype=kind, subtype=sub or "octet-stream", filename=str(a["filename"]))
        return msg

    async def _send_ses(self, to: str, subject: str, body: str, html: str, attachments: List[Dict]) -> Dict:
        """Send via AWS SES"""
        import boto3

        client = boto3.client("ses", region_name=self.ses_region)
        raw = self._message(to, subject, body, html, attachments).as_bytes()
        response = await asyncio.to_thread(client.send_raw_email, Source=self.from_email, Destinations=[to], RawMessage={"Data": raw})
        return {"sent": True, "provider": "ses", "to": to, "message_id": response["MessageId"]}

    async def _send_smtp(self, to: str, subject: str, body: str, html: str, attachments: List[Dict]) -> Dict:
        """Send via SMTP, over TLS"""
        import smtplib
        import ssl

        def send() -> None:
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30) as server:
                server.starttls(context=ssl.create_default_context())
                if self.smtp_user:
                    server.login(self.smtp_user, self.smtp_pass or "")
                server.send_message(self._message(to, subject, body, html, attachments))

        await asyncio.to_thread(send)
        return {"sent": True, "provider": "smtp", "to": to}

    async def _send_template(self, data: Dict) -> Dict:
        """Send using template"""
        template = self.TEMPLATES.get(data.get("template_id"))
        if template is None:
            return {"error": f"Unknown template_id. It takes {', '.join(self.TEMPLATES)}"}
        variables = data.get("variables") or {}
        needed = re.findall(r"{(\w+)}", template)
        lacking = [n for n in needed if not isinstance(variables, dict) or variables.get(n) is None]
        if lacking:
            return {"error": f"the template needs {', '.join(lacking)} in 'variables'"}
        if not data.get("subject"):
            return {"error": "'subject' is required"}
        return await self._send_email({**data, "body": template.format(**{n: variables[n] for n in needed}), "html": None})

    async def _validate_address(self, data: Dict) -> Dict:
        """Validate email address format"""
        email = data.get("email")
        if not isinstance(email, str) or not email.strip():
            return {"error": "a non-empty 'email' string is required", "valid": False, "email": email}

        is_valid = _ADDRESS.fullmatch(email.strip()) is not None

        return {
            "email": email,
            "valid": is_valid,
            "normalized": email.lower().strip() if is_valid else None
        }
    
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["provider"] = self.provider
        h["configured"] = self._not_set_up() is None
        return h
