import os
import json
import base64
import logging
from time import sleep
from typing import Optional, Dict, Any, List

import requests

from shared.config import get_secret, GRAPH_SECRET_NAME

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
TOKEN_TIMEOUT = 12
API_TIMEOUT = 15

logger = logging.getLogger(__name__)

# -----------------------------
# Secrets & token helpers
# -----------------------------
def _load_graph_creds() -> Dict[str, Any]:
    """
    Reads Graph app credentials from Secrets Manager via GRAPH_SECRET_NAME.
    Expected fields: tenant_id, client_id, client_secret, (optional) user_email.
    """
    secret_name = GRAPH_SECRET_NAME
    if not secret_name:
        raise RuntimeError("[graph_api] GRAPH_SECRET_NAME not set in env")

    s = get_secret(secret_name) or {}
    missing = [k for k in ("tenant_id", "client_id", "client_secret") if not s.get(k)]
    if missing:
        raise RuntimeError(f"[graph_api] Missing fields in secret '{secret_name}': {missing}")
    return s


def _get_access_token_client_credentials(creds: Dict[str, Any]) -> str:
    """
    Client credentials flow (application permissions).
    """
    token_url = f"https://login.microsoftonline.com/{creds['tenant_id']}/oauth2/v2.0/token"
    data = {
        "grant_type": "client_credentials",
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "scope": "https://graph.microsoft.com/.default",
    }
    resp = requests.post(token_url, data=data, timeout=TOKEN_TIMEOUT)
    resp.raise_for_status()
    tok = resp.json().get("access_token")
    if not tok:
        raise RuntimeError("[graph_api] Token endpoint did not return access_token")
    return tok


def get_access_token() -> Optional[str]:
    """
    Returns a Microsoft Graph access token.
    Priority:
      1) Use raw env var EMAIL_ARCHIVE_GRAPH_API_ACCESS_TOKEN if set (your request).
      2) Otherwise mint a token via client credentials using GRAPH_SECRET_NAME.
    """
    raw = os.getenv("EMAIL_ARCHIVE_GRAPH_API_ACCESS_TOKEN")
    if raw:
        return raw

    try:
        creds = _load_graph_creds()
        return _get_access_token_client_credentials(creds)
    except Exception as e:
        logger.exception(f"[graph_api] Failed to acquire access token: {e}")
        return None


def _auth_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

# -----------------------------
# Request wrapper with simple retry/backoff
# -----------------------------
def _request_with_refresh(method: str, url: str, *, json_body: Any = None, timeout: int = API_TIMEOUT) -> requests.Response:
    """
    Executes a Graph API request. If an env-provided token 401s, it retries once
    with a fresh client-credentials token.
    """
    token = get_access_token()
    if not token:
        raise RuntimeError("[graph_api] No access token available")

    headers = _auth_headers(token)
    try:
        resp = requests.request(method, url, headers=headers, json=json_body, timeout=timeout)
        if resp.status_code == 401 and os.getenv("EMAIL_ARCHIVE_GRAPH_API_ACCESS_TOKEN"):
            # Env token likely expired; try again with minted token
            creds = _load_graph_creds()
            fresh = _get_access_token_client_credentials(creds)
            headers = _auth_headers(fresh)
            resp = requests.request(method, url, headers=headers, json=json_body, timeout=timeout)
        resp.raise_for_status()
        return resp
    except requests.exceptions.Timeout:
        logger.error(f"[graph_api] Timeout calling {url}")
        raise
    except requests.exceptions.RequestException:
        logger.exception(f"[graph_api] Request failed: {url}")
        raise

# -----------------------------
# Attachments helper
# -----------------------------
def _to_graph_attachments(attachments: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """
    Convert [{'filename': str, 'content': bytes|str, 'contentType': '...'?}, ...]
    into Graph fileAttachment objects.
    """
    graph_atts: List[Dict[str, Any]] = []
    if not attachments:
        return graph_atts

    for att in attachments:
        filename = att.get("filename") or "attachment"
        content = att.get("content")
        ctype = att.get("contentType") or "application/octet-stream"

        if content is None:
            continue

        if isinstance(content, str):
            content_bytes = content.encode("utf-8")
        else:
            content_bytes = content

        graph_atts.append({
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": filename,
            "contentType": ctype,
            "contentBytes": base64.b64encode(content_bytes).decode("ascii"),
        })
    return graph_atts

# -----------------------------
# API functions
# -----------------------------
def create_outlook_folder(user_email: str, folder_name: str) -> Optional[str]:
    """
    Creates a new mail folder in the user's mailbox.
    Requires app permissions (Mail.ReadWrite) with admin consent.
    """
    try:
        url = f"{GRAPH_API_BASE}/users/{user_email}/mailFolders"
        payload = {"displayName": folder_name}
        resp = _request_with_refresh("POST", url, json_body=payload)
        folder_id = resp.json().get("id")
        logger.info(f"[graph_api] Created Outlook folder: {folder_id}")
        return folder_id
    except Exception as e:
        logger.error(f"[graph_api] Failed to create folder for {user_email}: {e}")
        return None


def create_draft_email(
    user_email: str,
    subject: str,
    html_body: str,
    to_recipients: List[str],
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """
    Creates a draft message in the user's mailbox. Does NOT send.
    """
    try:
        url = f"{GRAPH_API_BASE}/users/{user_email}/messages"
        payload: Dict[str, Any] = {
            "subject": subject,
            "body": {"contentType": "HTML", "content": html_body},
            "toRecipients": [{"emailAddress": {"address": addr}} for addr in to_recipients],
        }
        atts = _to_graph_attachments(attachments)
        if atts:
            payload["attachments"] = atts

        resp = _request_with_refresh("POST", url, json_body=payload)
        msg_id = resp.json().get("id")
        logger.info(f"[graph_api] Created draft email: {msg_id}")
        return msg_id
    except Exception as e:
        logger.error(f"[graph_api] Failed to create draft for {user_email}: {e}")
        return None


def create_outlook_folder_and_draft(
    user_email: str,                 # <-- mailbox where the draft will live
    deal_id: str,
    recipient_email: str,
    recipient_name: str,
    subject: str,
    body: str,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Optional[str]]:
    """
    Convenience wrapper:
      - (Optionally) create a folder in the SENDER'S mailbox (user_email)
      - Create a draft addressed to recipient_email in that same mailbox
    Returns dict with IDs (folder/message) if successful.
    """
    # If you want a dedicated folder per deal, uncomment the next two lines:
    # folder_name = f"Deal {deal_id} - {recipient_name or recipient_email}"
    # folder_id = create_outlook_folder(user_email, folder_name)
    folder_id = None  # keeping folder creation disabled by default

    msg_id = create_draft_email(
        user_email=user_email,        # <-- FIXED (was recipient_email)
        subject=subject,
        html_body=body,
        to_recipients=[recipient_email],
        attachments=attachments or [],
    )

    return {
        "folder_id": folder_id,
        "message_id": msg_id,
    }