import os
import json
import logging
from typing import Optional, Tuple, Dict, Any

import boto3
from shared.stepper import enqueue_next  # <-- added

from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import get_text, put_text, key_for
from shared.llm_utils import query_model

# Optional: markdown → HTML (uses the "markdown" package if present)
try:
    import markdown  # pip: markdown
except Exception:
    markdown = None

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")

# SQS client for enqueue_next
sqs = boto3.client("sqs")  # <-- added

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def convert_markdown_to_html(md: str) -> str:
    """Convert markdown to HTML. Falls back to a tiny wrapper if 'markdown' isn't installed."""
    if markdown:
        return markdown.markdown(md, extensions=["extra", "tables", "sane_lists"])
    # minimal fallback
    return f"<html><body><pre>{md}</pre></body></html>"

def _split_s3_ref(ref: str) -> Tuple[str, str]:
    """
    Accepts 's3://bucket/key', 'bucket/key', or just 'key'.
    Returns (bucket, key). If no bucket in ref, default to S3_BUCKET.
    """
    if ref.startswith("s3://"):
        ref = ref[5:]
    parts = ref.split("/", 1)
    if len(parts) == 2 and parts[0] and parts[1] and not parts[0].startswith("deals"):
        return parts[0], parts[1]
    return S3_BUCKET, ref  # assume key-only

def _find_form_data(bucket: str, deal_id: str, lg: logging.Logger) -> Optional[str]:
    """
    Find form data in the new S3 structure.
    Looks for intake_form_{deal_id}.json in analysis/application folder.
    """
    # Primary location - new structure
    primary_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
    
    # Fallback locations for backward compatibility
    fallback_keys = [
        f"deals/{deal_id}/forms/submission.json",
        f"deals/{deal_id}/forms/loan_request.json", 
        f"deals/{deal_id}/forms/data.json",
        f"deals/{deal_id}/forms/form.json"
    ]
    
    # Try primary location first
    lg.info(f"[START] Reading form submission from s3://{bucket}/{primary_key}")
    form_data = get_text(bucket, primary_key)
    if form_data:
        lg.info(f"[S3] Found form data at primary location: {primary_key}")
        return form_data
    
    # Try fallback locations
    for key in fallback_keys:
        lg.info(f"Trying alternative key: s3://{bucket}/{key}")
        form_data = get_text(bucket, key)
        if form_data:
            lg.info(f"[S3] Found form data at fallback location: {key}")
            return form_data
    
    # No form data found anywhere
    lg.error(f"[ERROR] Could not find form data for deal {deal_id}")
    lg.error(f"Tried primary: {primary_key}")
    for key in fallback_keys:
        lg.error(f"Tried fallback: {key}")
    
    return None

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[loan-request-summarizer] No records to process.")
        return

    for rec in records:
        lg = None
        try:
            # Allow deal_id from multiple sources
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}
            deal_id = rec.get("deal_id") or payload_in.get("deal_id")
            
            if not deal_id:
                raise ValueError("Missing 'deal_id' in message.")

            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=LOG_BUCKET)

            # Find form data in new S3 structure
            form_data_json = _find_form_data(S3_BUCKET, deal_id, lg)
            if not form_data_json:
                raise FileNotFoundError(f"Could not find form data for deal {deal_id}")

            try:
                form_data = json.loads(form_data_json)
            except Exception as e:
                lg.warning(f"Form data is not valid JSON, treating as raw text: {e}")
                # if the file is already JSON string content, pass it through
                form_data = {"raw": form_data_json}

            lg.info("Sending form data to LLM for summarization")
            prompt = (
                "Given the following loan request form submission, summarize the key points in markdown format. "
                "Highlight the loan amount, borrower type, intended property use, loan product, and any special notes.\n\n"
                "Form submission JSON:\n"
                "----------------------\n"
                f"{json.dumps(form_data, indent=2, ensure_ascii=False)}\n"
            )

            summary_md = query_model(prompt)  # returns markdown-ish text
            if not summary_md:
                raise RuntimeError("LLM returned no summary text")

            summary_html = convert_markdown_to_html(summary_md)

            # Output location - save to analysis folder for consistency
            base_prefix = f"deals/{deal_id}/analysis"
            md_key = f"{base_prefix}/loan_request_summary.md"
            html_key = f"{base_prefix}/loan_request_summary.html"

            ok_md = put_text(S3_BUCKET, md_key, summary_md, content_type="text/markdown; charset=utf-8")
            ok_html = put_text(S3_BUCKET, html_key, summary_html, content_type="text/html; charset=utf-8")

            if not (ok_md and ok_html):
                raise RuntimeError("Failed to upload one or more summary artifacts to S3")

            lg.info(f"[S3] Saved: s3://{S3_BUCKET}/{md_key}")
            lg.info(f"[S3] Saved: s3://{S3_BUCKET}/{html_key}")

            # ---- enqueue next step (eligibility_analysis) via orchestrator ----
            carry_payload = dict(payload_in)  # keep any upstream fields
            carry_payload.update({
                "loan_request_summary_md_key": md_key,
                "loan_request_summary_html_key": html_key,
                "loan_request_summary_bucket": S3_BUCKET,
                "form_data_location": f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
            })

            if not rec.get("stop_after_loan_summary") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "loan_summary",  # stepper maps to "eligibility_analysis"
                        "payload": carry_payload,
                    },
                )
                lg.info(f"[SQS] loan_summary -> eligibility_analysis queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at loan_summary; not enqueuing eligibility_analysis.")

        except Exception as e:
            root_logger.exception(f"[ERROR] loan-request-summarizer failed: {e}")
            _flush(root_logger)
            raise
        finally:
            _flush(lg)