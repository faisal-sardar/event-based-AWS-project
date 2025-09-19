import os
import json
import logging
from datetime import datetime
from typing import Optional, List, Dict, Any

import boto3
from shared.config import setup_s3_logging, get_secret
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import download_file_from_s3, upload_file_to_s3
from shared.db_utils import insert_llm_response
from shared.stepper import enqueue_next

# pdfkit is optional; wkhtmltopdf binary must be present (layer/custom runtime)
try:
    import pdfkit  # type: ignore
except Exception:
    pdfkit = None

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
DB_SECRET_NAME = os.environ.get("DB_SECRET_NAME")
S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")
WKHTMLTOPDF_PATH = os.environ.get("WKHTMLTOPDF_PATH", "/opt/bin/wkhtmltopdf")

sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

# Where each section might live (first match wins)
SECTION_CANDIDATES = {
    "loan_request": [
        "generated/loan_request_summary.html",
        "summaries/loan_request_summary.html",
    ],
    "property_summary": [
        "summaries/property_summary.html",
        "generated/property_summary.html",
    ],
    "market_analysis": [
        "generated/market_analysis.html",
        "summaries/market_analysis.html",
    ],
    "eligibility": [
        "summaries/eligibility_analysis.html",
        "generated/eligibility_analysis.html",
    ],
    "pricing": [
        "pricing/pricing.html",
        "summaries/pricing_summary.html",
        "generated/pricing_summary.html",
    ],
    "roi": [
        "summaries/roi_summary.html",
        "generated/roi_summary.html",
    ],
}

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _pick_first_existing(prefix: str, rel_candidates: List[str]) -> Optional[str]:
    """Return the contents of the first existing key under deals/{deal_id}/..."""
    for rel in rel_candidates:
        key = f"{prefix}/{rel}"
        content = download_file_from_s3(key)
        if content is not None:
            return content
    return None

def _pdfkit_config():
    """Return pdfkit config that points to wkhtmltopdf if present."""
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
        root_logger.info("[quote-generator] No records to process.")
        return

    for rec in records:
        lg = None
        deal_id = rec.get("deal_id", "unknown")
        try:
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}

            deal_id = rec.get("deal_id") or payload_in.get("deal_id") or deal_id
            product_type = rec.get("loan_product_type") or payload_in.get("loan_product_type", "DSCR")

            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=LOG_BUCKET,
            )
            lg.info(f"[START] Quote generation | deal={deal_id} | product={product_type}")

            in_prefix = f"deals/{deal_id}"
            sections_html = []

            # Load each section (skip if not found)
            for label, candidates in SECTION_CANDIDATES.items():
                html = _pick_first_existing(in_prefix, candidates)
                if html:
                    sections_html.append(f"<h2>{label.replace('_',' ').title()}</h2>\n{html}")
                    lg.info(f"[LOAD] Section loaded: {label}")
                else:
                    lg.warning(f"[SKIP] Section missing: {label}")

            if not sections_html:
                raise RuntimeError("No sections found; cannot build quote.")

            timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
            full_html = f"""<!doctype html>
<html>
  <head>
    <meta charset="UTF-8" />
    <title>Loan Quote</title>
    <style>
      body {{ font-family: Arial, Helvetica, sans-serif; line-height: 1.4; }}
      h1 {{ margin-bottom: 0; }}
      h2 {{ margin-top: 28px; }}
      hr {{ margin: 24px 0; border: none; border-top: 1px solid #ddd; }}
    </style>
  </head>
  <body>
    <h1>Final Quote for Deal {deal_id}</h1>
    <p><em>Generated on {timestamp}</em></p>
    {'<hr>'.join(sections_html)}
  </body>
</html>
"""

            out_prefix = f"deals/{deal_id}/final"
            html_key = f"{out_prefix}/quote.html"

            ok_html = upload_file_to_s3(
                full_html,
                html_key,
                content_type="text/html; charset=utf-8",
            )
            if not ok_html:
                raise RuntimeError("Failed to upload quote HTML")

            lg.info("[S3] Uploaded combined HTML quote")

            # Prepare payload for downstream steps
            carry = dict(payload_in)  # keep any upstream fields
            carry.update({
                "quote_html_key": html_key,
                "quote_bucket": S3_BUCKET,
                # Provide inline HTML to enable direct PDF rendering downstream if needed.
                # (Mind the ~256KB SQS limit; this is usually fine for our template.)
                "html_content": full_html,
            })

            # PDF (optional if pdfkit & wkhtmltopdf available)
            if pdfkit:
                try:
                    cfg = _pdfkit_config()
                    pdf_bytes = pdfkit.from_string(full_html, False, configuration=cfg)
                    pdf_key = f"{out_prefix}/quote.pdf"
                    ok_pdf = upload_file_to_s3(
                        pdf_bytes,
                        pdf_key,
                        content_type="application/pdf",
                    )
                    if ok_pdf:
                        lg.info("[S3] Uploaded PDF version")
                        # Hand the ready-made PDF forward so document-converter can pass-through
                        carry["converted_pdf_key"] = pdf_key
                        carry["converted_pdf_bucket"] = S3_BUCKET
                    else:
                        lg.error("Failed to upload PDF version")
                except Exception as e:
                    lg.warning(f"[PDF] Skipping PDF generation (error: {e})")
            else:
                lg.info("[PDF] pdfkit not available; skipping PDF generation")

            # Hand off to next step (quote_generation -> pdf_prefill via stepper)
            if not rec.get("stop_after_quote_generation") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "quote_generation",  # stepper maps to "pdf_prefill"
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] quote_generation -> pdf_prefill queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at quote_generation; not enqueuing pdf_prefill.")

            # Optional: record in DB
            try:
                pg_creds = get_secret(DB_SECRET_NAME)
                insert_llm_response(
                    deal_id=deal_id,
                    step="quote_generated",
                    markdown="N/A",
                    html=full_html,
                    db_creds={
                        "host": pg_creds.get("host"),
                        "port": pg_creds.get("port"),
                        "dbname": pg_creds.get("dbname") or pg_creds.get("database"),
                        "user": pg_creds.get("username") or pg_creds.get("user"),
                        "password": pg_creds.get("password"),
                    },
                )
                lg.info("[DB] Quote record inserted")
            except Exception as db_err:
                lg.warning(f"[DB] Skipping DB insert (error: {db_err})")

        except Exception as e:
            root_logger.error(f"[ERROR] quote-generator failed for deal {deal_id}: {e}", exc_info=True)
            _flush(root_logger)
            raise
        finally:
            _flush(lg)
