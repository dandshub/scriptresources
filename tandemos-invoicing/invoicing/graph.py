"""Minimal Microsoft Graph mail client (app-only, client credentials).

Invoices go out as draft-then-send rather than sendMail, because sendMail gives
nothing back to check: after a timeout you cannot tell whether it was sent.
A draft with an immutable id can be looked up afterwards.
"""
import base64
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .email_html import LOGO, LOGO_CID, wrap

LOGIN_URL = "https://login.microsoftonline.com"
GRAPH_URL = "https://graph.microsoft.com/v1.0"


class GraphError(Exception):
    """status is None when no answer arrived, so the outcome is unknown."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Mailer:
    def __init__(self, graph_cfg, secret, login_url=LOGIN_URL, graph_url=GRAPH_URL):
        self.cfg, self.secret = graph_cfg, secret
        self.login_url = login_url
        self.user_url = f"{graph_url}/users/{urllib.parse.quote(graph_cfg.sender)}"
        self._token = None

    @staticmethod
    def _http(req):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(text)
                detail = err.get("error_description") or "{code}: {message}".format(**err["error"])
            except (ValueError, KeyError, TypeError, AttributeError):
                detail = text[:300]
            raise GraphError(f"HTTP {e.code}: {detail}", e.code) from None
        except (OSError, http.client.HTTPException) as e:  # timeouts, dropped connections
            raise GraphError(f"no response from {req.host}: {e}") from None
        return json.loads(body) if body else {}

    def token(self):
        if not self._token:
            data = urllib.parse.urlencode({
                "client_id": self.cfg.client_id, "client_secret": self.secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            }).encode()
            url = f"{self.login_url}/{urllib.parse.quote(self.cfg.tenant_id)}/oauth2/v2.0/token"
            self._token = self._http(urllib.request.Request(url, data))["access_token"]
        return self._token

    def _call(self, method, path, payload=None):
        data = b"" if payload is None and method == "POST" else (
            json.dumps(payload).encode() if payload is not None else None)
        return self._http(urllib.request.Request(self.user_url + path, data, {
            "Authorization": f"Bearer {self.token()}",
            "Content-Type": "application/json",
            "Prefer": 'IdType="ImmutableId"',
        }, method=method))

    def create_draft(self, subject, body, to, cc=(), bcc=(), pdf=None, filename=None):
        def people(addresses):
            return [{"emailAddress": {"address": a}} for a in addresses]

        message = {
            "subject": subject, "body": {"contentType": "HTML", "content": wrap(body)},
            "toRecipients": people(to), "ccRecipients": people(cc), "bccRecipients": people(bcc),
        }
        def attach(name, content_type, data, **extra):
            return {"@odata.type": "#microsoft.graph.fileAttachment", "name": name,
                    "contentType": content_type,
                    "contentBytes": base64.b64encode(data).decode(), **extra}

        message["attachments"] = [
            attach("tandemos-logo.png", "image/png", LOGO, isInline=True, contentId=LOGO_CID)]
        if pdf:
            message["attachments"].insert(0, attach(filename, "application/pdf", pdf))
        return self._call("POST", "/messages", message)["id"]

    def is_draft(self, message_id) -> bool:
        path = f"/messages/{urllib.parse.quote(message_id, safe='')}?$select=isDraft"
        return self._call("GET", path)["isDraft"]

    def send_draft(self, message_id):
        self._call("POST", f"/messages/{urllib.parse.quote(message_id, safe='')}/send")

    def delete_draft(self, message_id):
        self._call("DELETE", f"/messages/{urllib.parse.quote(message_id, safe='')}")
