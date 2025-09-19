import os
import json
import logging
from typing import Optional, Dict, Any

import boto3
from shared.config import setup_s3_logging, get_secret
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import download_file_from_s3, upload_file_to_s3  # uses S3_BUCKET from env
from shared.llm_utils import summarize_property_data
from shared.db_utils import insert_llm_response
from shared.stepper import enqueue_next

LOG_BUCKET   = os.environ.get("LOG_BUCKET", "quote-engine-logs")
DB_SECRET_NAME = os.environ.get("DB_SECRET_NAME")
S3_BUCKET    = os.environ.get("S3_BUCKET", "deal-engine-prod")

sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _db_creds_from_secret() -> Dict[str, str]:
    sec = get_secret(DB_SECRET_NAME)
    if not sec:
        raise RuntimeError(f"Secret not found or empty: {DB_SECRET_NAME}")
    return {
        "host": sec.get("host"),
        "port": sec.get("port"),
        "dbname": sec.get("dbname") or sec.get("database"),
        "user": sec.get("username") or sec.get("user"),
        "password": sec.get("password"),
    }

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[property-data-summarizer] No records to process.")
        return

    for rec in records:
        lg = None
        try:
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}
            deal_id = rec.get("deal_id") or payload_in.get("deal_id")
            
            # Extract loan_product_type from various possible locations
            product_type = (
                rec.get("loan_product_type") or
                rec.get("loan_product") or
                rec.get("loanProduct") or
                payload_in.get("loan_product_type") or
                payload_in.get("loan_product") or
                payload_in.get("loanProduct") or
                # Check nested payload structure (from property-api-caller)
                payload_in.get("payload", {}).get("loan_product") or
                payload_in.get("payload", {}).get("loanProduct") or
                "DSCR"  # Default to DSCR if not found
            )
            
            if not deal_id:
                raise ValueError("Missing 'deal_id' in message.")

            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=LOG_BUCKET,
            )
            lg.info(f"[START] Property data summarization | deal={deal_id} | product_type={product_type}")

            # ----- Load API responses based on loan product type -----
            in_prefix = payload_in.get("api_responses_prefix") or f"deals/{deal_id}/api_responses"
            
            batchdata = None
            rentcast = None
            
            if product_type == "DSCR":
                # For DSCR loans, we need BOTH BatchData and RentCast
                lg.info("[DSCR] Loading both BatchData and RentCast responses...")
                
                batchdata_key = payload_in.get("batchdata_key") or f"{in_prefix}/batch_data_response_{deal_id}.json"
                rentcast_key = payload_in.get("rentcast_key") or f"{in_prefix}/rent_cast_response_{deal_id}.json"
                
                batchdata = download_file_from_s3(batchdata_key)
                rentcast = download_file_from_s3(rentcast_key)
                
                if batchdata is None:
                    raise FileNotFoundError(f"Missing BatchData for DSCR loan: s3://{S3_BUCKET}/{batchdata_key}")
                if rentcast is None:
                    raise FileNotFoundError(f"Missing RentCast for DSCR loan: s3://{S3_BUCKET}/{rentcast_key}")
                    
                lg.info("[DSCR] Successfully loaded both BatchData and RentCast data")
                
            else:
                # For non-DSCR loans, we only need BatchData
                lg.info(f"[{product_type}] Loading BatchData response only...")
                
                batchdata_key = payload_in.get("batchdata_key") or f"{in_prefix}/batch_data_response_{deal_id}.json"
                batchdata = download_file_from_s3(batchdata_key)
                
                if batchdata is None:
                    raise FileNotFoundError(f"Missing BatchData for {product_type} loan: s3://{S3_BUCKET}/{batchdata_key}")
                
                # Set rentcast to empty dict for non-DSCR loans so LLM can handle it gracefully
                rentcast = "{}"
                lg.info(f"[{product_type}] Successfully loaded BatchData (RentCast not required)")

            # ----- Summarize via LLM -----
            lg.info(f"[LLM] Summarizing property data for {product_type} loan...")
            summary_md, summary_html = summarize_property_data(batchdata, rentcast, product_type)
            if not (summary_md and summary_html):
                raise RuntimeError("LLM returned empty summary.")

            # ----- Save summaries to S3 -----
            out_prefix = f"deals/{deal_id}/summaries"
            ok_md = upload_file_to_s3(
                summary_md,  f"{out_prefix}/property_summary.md",
                content_type="text/markdown; charset=utf-8"
            )
            ok_ht = upload_file_to_s3(
                summary_html, f"{out_prefix}/property_summary.html",
                content_type="text/html; charset=utf-8"
            )
            if not (ok_md and ok_ht):
                raise RuntimeError("Failed to upload one or more summary artifacts to S3")

            lg.info(f"[S3] Saved summaries under {out_prefix}/")

            # ----- Optional: insert into DB -----
            pg_creds = _db_creds_from_secret()
            insert_llm_response(
                deal_id=deal_id,
                step="property_summary",
                markdown=summary_md,
                html=summary_html,
                db_creds=pg_creds,
            )
            lg.info("[DB] Summary inserted")

            # ----- Hand off to next step (eligibility_analysis) via orchestrator -----
            carry = dict(payload_in)  # keep upstream fields
            carry.update({
                "property_summary_md_key":   f"{out_prefix}/property_summary.md",
                "property_summary_html_key": f"{out_prefix}/property_summary.html",
                "property_summary_bucket":   S3_BUCKET,
                "loan_product_type": product_type,  # Preserve for downstream steps
            })

            if not rec.get("stop_after_property_summary") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "property_summary",  # stepper maps to "eligibility_analysis"
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] property_summary -> eligibility_analysis queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at property_summary; not enqueuing eligibility_analysis.")

        except Exception as e:
            root_logger.error(f"[ERROR] property-data-summarizer failed: {e}", exc_info=True)
            _flush(root_logger)
            raise
        finally:
            _flush(lg)