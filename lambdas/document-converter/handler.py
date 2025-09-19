import os
import json
import logging
import tempfile
from typing import Optional, Dict, Any

import boto3
from shared.stepper import enqueue_next
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import put_bytes, key_for

# pdfkit (wkhtmltopdf)
try:
    import pdfkit  # needs the wkhtmltopdf binary on PATH or configured path
except Exception:
    pdfkit = None

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")
WKHTMLTOPDF_PATH = os.environ.get("WKHTMLTOPDF_PATH", "/opt/bin/wkhtmltopdf")  # typical Lambda layer path

# SQS client for enqueue_next
sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _pdfkit_config():
    """
    Return a pdfkit configuration that points to wkhtmltopdf if present.
    If the binary is not present, return None and let pdfkit use PATH.
    """
    if not pdfkit:
        return None
    try:
        if os.path.exists(WKHTMLTOPDF_PATH):
            return pdfkit.configuration(wkhtmltopdf=WKHTMLTOPDF_PATH)
    except Exception:
        pass
    return None

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[document-converter] No records to process")
        return

    for rec in records:
        # Allow both shapes:
        # 1) {"deal_id": "...", "html_content": "...", "file_name": "..."}
        # 2) {"deal_id": "...", "payload": {"html_content": "...", "file_name": "..."}}
        payload: Dict[str, Any] = rec.get("payload", {}) or {}

        deal_id      = rec.get("deal_id") or payload.get("deal_id")
        html_content = rec.get("html_content") or payload.get("html_content")
        file_name    = rec.get("file_name") or payload.get("file_name") or "converted.pdf"
        dest_key     = rec.get("s3_key") or payload.get("s3_key") or key_for(deal_id, "documents", file_name)

        # create per-deal logger BEFORE pass-through so we can log
        lg = setup_s3_logging(context.function_name, deal_id or "unknown", log_bucket=LOG_BUCKET)


        # --- PASS-THROUGH: already have a PDF from an upstream step ---
        prefilled_key = payload.get("converted_pdf_key") or payload.get("prefilled_pdf_key")
        if not html_content and prefilled_key:
            lg.info(f"[PASS] Using existing PDF at s3://{S3_BUCKET}/{prefilled_key}; skipping render.")
            out_payload = dict(payload)
            out_payload["converted_pdf_key"] = prefilled_key
            out_payload.setdefault("converted_pdf_bucket", S3_BUCKET)

            if not rec.get("stop_after_document_conversion") and not rec.get("stop_after"):
                ok_next, mid = enqueue_next(
                    sqs,
                    {"deal_id": deal_id, "current_step": "document_conversion", "payload": out_payload},
                )
                lg.info(f"[SQS] document_conversion (pass) -> action_item queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at document_conversion (pass-through); not enqueuing action_item.")
            _flush(lg)
            continue

        # Normal path (we must have HTML to render)
        if not deal_id or not html_content:
            raise ValueError(f"Missing 'deal_id' or 'html_content' in message: {rec}")

        # Only require pdfkit when we actually render
        if not pdfkit:
            lg.error("pdfkit is not installed. Add 'pdfkit' and the wkhtmltopdf binary (e.g., via a Lambda layer).")
            raise RuntimeError("pdfkit not available")

        cfg = _pdfkit_config()
        options = {
            # "page-size": "Letter",
            # "margin-top": "10mm",
            # "margin-bottom": "10mm",
            # "margin-left": "10mm",
            # "margin-right": "10mm",
            "quiet": ""  # suppress stdout noise
        }

        lg.info(f"[START] Converting HTML → PDF for deal {deal_id} → s3://{S3_BUCKET}/{dest_key}")

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_pdf:
                tmp_path = tmp_pdf.name

            # Render HTML to a temporary PDF file
            pdfkit.from_string(html_content, tmp_path, configuration=cfg, options=options)

            # Read and upload
            with open(tmp_path, "rb") as f:
                pdf_bytes = f.read()

            ok = put_bytes(S3_BUCKET, dest_key, pdf_bytes, content_type="application/pdf")
            if not ok:
                raise RuntimeError(f"Failed to upload PDF to s3://{S3_BUCKET}/{dest_key}")

            lg.info(f"[SUCCESS] Uploaded PDF to s3://{S3_BUCKET}/{dest_key}")

            # ---- Hand off to next step (action_item) via the orchestrator ----
            out_payload = dict(payload)  # shallow copy to avoid mutating input
            out_payload["converted_pdf_key"] = dest_key
            out_payload.setdefault("converted_pdf_bucket", S3_BUCKET)

            if not rec.get("stop_after_document_conversion") and not rec.get("stop_after"):
                ok_next, mid = enqueue_next(
                    sqs,
                    {"deal_id": deal_id, "current_step": "document_conversion", "payload": out_payload},
                )
                lg.info(f"[SQS] document_conversion -> action_item queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at document_conversion; not enqueuing action_item.")

        except Exception as e:
            lg.exception(f"[ERROR] Document conversion failed: {e}")
            _flush(lg)
            raise
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

        _flush(lg)

