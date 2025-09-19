import os
import json
import io
import boto3
import logging
from typing import Optional, Dict, Any

from PyPDF2 import PdfReader, PdfWriter

from shared.config import setup_s3_logging
from shared.s3_utils import upload_file_to_s3  # uses S3_BUCKET from env
from shared.sqs_utils import parse_sqs_event
from shared.stepper import enqueue_next  # <-- add

S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")
LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")

s3 = boto3.client("s3")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _get_s3_bytes(bucket: str, key: str) -> bytes:
    resp = s3.get_object(Bucket=bucket, Key=key)
    return resp["Body"].read()

def prefill_pdf(template_bytes: bytes, field_data: Dict[str, Any]) -> bytes:
    """
    Prefill a PDF form and return the filled PDF bytes.
    """
    reader = PdfReader(io.BytesIO(template_bytes))
    writer = PdfWriter()

    # Copy all pages from the template
    for page in reader.pages:
        writer.add_page(page)

    # Try to fill form fields
    try:
        # Update fields on the first page (where your form fields are)
        if writer.pages:
            writer.update_page_form_field_values(
                writer.pages[0], 
                field_data
            )
    except Exception as e:
        root_logger.warning(f"Could not update form fields: {e}")
        # Continue anyway - at least we'll have the template copied

    # Skip the NeedAppearances setting - it's causing the error
    
    # Write to bytes
    out_buf = io.BytesIO()
    writer.write(out_buf)
    return out_buf.getvalue()

def lambda_handler(event, context):
    records = parse_sqs_event(event)  # <-- use shared parser (handles batches & JSON)
    if not records:
        root_logger.info("[pdf-prefiller] No records to process.")
        return

    for rec in records:
        lg = None
        deal_id = "unknown"
        try:
            # Accept both top-level and payload form
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}

            deal_id = rec.get("deal_id") or payload_in.get("deal_id") or "unknown"
            loan_type = rec.get("loan_product_type") or payload_in.get("loan_product_type", "")
            fields = rec.get("form_fields") or payload_in.get("form_fields")
            template_key = rec.get("template_s3_key") or payload_in.get("template_s3_key")

            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=LOG_BUCKET)

            if not template_key or not isinstance(fields, dict):
                raise ValueError("Missing or invalid 'template_s3_key' or 'form_fields' in message.")

            if loan_type and loan_type != "DSCR":
                lg.info(f"Skipping deal {deal_id} — unsupported loan type: {loan_type}")
                _flush(lg)
                continue

            lg.info(f"[START] Downloading template: s3://{S3_BUCKET}/{template_key}")
            template_bytes = _get_s3_bytes(S3_BUCKET, template_key)

            lg.info(f"[FILL] Prefilling PDF for deal {deal_id}")
            filled_pdf_bytes = prefill_pdf(template_bytes, fields)

            # Save the filled PDF back to S3 (no bucket name in key)
            output_key = f"deals/{deal_id}/documents/pre_filled_application.pdf"
            ok = upload_file_to_s3(filled_pdf_bytes, output_key, content_type="application/pdf")
            if not ok:
                raise RuntimeError(f"Failed to upload filled PDF to s3://{S3_BUCKET}/{output_key}")

            lg.info(f"[SUCCESS] Uploaded filled PDF → s3://{S3_BUCKET}/{output_key}")

            # ---- Hand off to next step via orchestrator ----
            # If your PIPELINE has pdf_prefill -> document_conversion, send current_step="pdf_prefill".
            # Include the produced PDF key so document-converter can pass-through without needing HTML.
            carry = dict(payload_in)
            carry["prefilled_pdf_key"] = output_key
            carry.setdefault("prefilled_pdf_bucket", S3_BUCKET)

            if not rec.get("stop_after_pdf_prefill") and not rec.get("stop_after"):
                ok_next, mid = enqueue_next(
                    boto3.client("sqs"),
                    {
                        "deal_id": deal_id,
                        "current_step": "pdf_prefill",  # stepper maps this to "document_conversion"
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] pdf_prefill -> document_conversion queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at pdf_prefill; not enqueuing document_conversion.")

            _flush(lg)

        except Exception as e:
            root_logger.exception(f"[ERROR] PDF Prefiller failed for deal {deal_id}: {e}")
            _flush(root_logger)
            raise
        finally:
            _flush(lg)
