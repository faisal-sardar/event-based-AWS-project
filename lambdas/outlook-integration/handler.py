import os
import json
import logging
import base64
from typing import Optional, List, Dict, Any

import boto3

from shared.config import setup_s3_logging, get_secret
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import download_file_from_s3
from shared.graph_api import create_outlook_folder, create_draft_email
from shared.db_utils import upsert_pipeline_status, mark_pipeline_error

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")
GRAPH_CREDS_SECRET = os.environ.get("EMAIL_ARCHIVE_API_SECRET_NAME", "email-archive/graph-api")

s3 = boto3.client("s3")
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()


def _read_bytes(bucket: str, key: str) -> bytes:
    resp = s3.get_object(Bucket=bucket, Key=key)
    return resp["Body"].read()


def _file_attachment(name: str, content: bytes) -> Dict[str, Any]:
    # Graph 'fileAttachment' payload
    return {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": name,
        "contentBytes": base64.b64encode(content).decode("utf-8"),
    }


def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[outlook-integration] No records to process.")
        return

    # mailbox user (sender) from Secrets Manager or env
    graph_secret = get_secret(GRAPH_CREDS_SECRET)
    user_email = graph_secret.get("user_email") or os.getenv("OUTLOOK_USER_EMAIL")
    if not user_email:
        raise RuntimeError(
            "Missing mailbox user email. Set 'user_email' in secret "
            f"'{GRAPH_CREDS_SECRET}' or provide OUTLOOK_USER_EMAIL env var."
        )

    for rec in records:
        lg: Optional[logging.Logger] = None
        try:
            # ---- accept top-level or payload fields ----
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}

            deal_id = rec.get("deal_id") or payload_in.get("deal_id")
            recipient_email = (
                rec.get("recipient_email")
                or payload_in.get("recipient_email")
                or os.getenv("DEFAULT_RECIPIENT_EMAIL")  # optional env fallback
            )
            recipient_name = rec.get("recipient_name", "") or payload_in.get("recipient_name", "")

            email_subject = (
                rec.get("email_subject")
                or payload_in.get("email_subject")
                or (f"Deal {deal_id}" if deal_id else "Deal update")
            )

            # Either raw HTML body or an S3 key
            body_html = rec.get("body_html") or payload_in.get("body_html")
            body_summary_key = (
                rec.get("body_summary_key")
                or payload_in.get("body_summary_key")
                or payload_in.get("email_body_key")  # alt name
            )

            # Attachment keys (relative to S3_BUCKET)
            attachment_keys: List[str] = (
                rec.get("attachments")
                or payload_in.get("attachments")
                or []
            )

            if not deal_id or not recipient_email or (not body_html and not body_summary_key):
                raise ValueError(
                    "Missing 'deal_id', 'recipient_email', and either 'body_html' or 'body_summary_key'."
                )

            # per-deal logging
            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=LOG_BUCKET)
            lg.info(f"[START] Creating Outlook draft for recipient={recipient_email} (deal={deal_id})")

            # 1) (Optional) create/find a folder for organization
            folder_name = f"Deal {deal_id}"
            folder_id = create_outlook_folder(user_email, folder_name)
            if folder_id:
                lg.info(f"[GRAPH] Folder ready: {folder_id}")
            else:
                lg.warning("[GRAPH] Folder creation skipped or failed; proceeding to draft creation.")

            # 2) Load/resolve HTML body
            if body_html:
                email_body = body_html
                lg.info("[BODY] Using raw HTML body from message.")
            else:
                email_body = download_file_from_s3(body_summary_key)
                if email_body is None:
                    raise FileNotFoundError(f"Could not read email body from s3://{S3_BUCKET}/{body_summary_key}")
                lg.info(f"[S3] Loaded body: s3://{S3_BUCKET}/{body_summary_key}")

            # 3) Prepare attachments (binary → base64) for Graph
            attachments: List[Dict[str, Any]] = []
            for key in attachment_keys:
                try:
                    content = _read_bytes(S3_BUCKET, key)
                    filename = os.path.basename(key)
                    attachments.append(_file_attachment(filename, content))
                    lg.info(f"[ATTACH] Prepared: {filename}")
                except Exception as e:
                    lg.error(f"[ATTACH] Failed to load {key}: {e}")

            # 4) Create draft in mailbox 'user_email'
            to_list = [recipient_email] if not recipient_name else [f"{recipient_name} <{recipient_email}>"]
            message_id = create_draft_email(
                user_email=user_email,
                subject=email_subject,
                html_body=email_body,
                to_recipients=to_list,
                attachments=attachments if attachments else None,
            )
            if not message_id:
                raise RuntimeError("Graph draft creation returned no message id")

            lg.info(f"[GRAPH] Draft created (message_id={message_id}) for mailbox {user_email}")
            upsert_pipeline_status(deal_id, "completed", current_step="email_draft")


        
        
        except Exception as e:
            root_logger.exception(f"[ERROR] outlook-integration failed: {e}")
            # ➜ ADD: record pipeline error (safe even if deal_id not set yet)
            try:
                if 'deal_id' in locals() and deal_id:
                    mark_pipeline_error(deal_id, e, current_step="email_draft")
            except Exception:
                pass
            _flush(root_logger)
            raise
        finally:
            _flush(lg)
