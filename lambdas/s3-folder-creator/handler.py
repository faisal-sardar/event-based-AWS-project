import os
import json
import logging
import boto3
from typing import Optional, Dict, Any

from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.stepper import enqueue_next

s3 = boto3.client("s3")
sqs = boto3.client("sqs")  # for enqueue_next

S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")
LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")

FOLDER_STRUCTURE = {
    "DSCR": [
        "quotes/",
        "api_responses/",
        "llm_responses/",
        "email_attachments/",
        "action_items/",
        "analysis/",
        "analysis/application/",
        "analysis/entity/",
        "analysis/financials/",
        "analysis/valuation/",
        "analysis/credit/",
        "analysis/insurance/",
        "analysis/rent_qualification/",
        "analysis/title/",
        "analysis/underwriting/",
        "analysis/loan_documents/",
        "analysis/internal/",
    ],
    "OTHER": [
        "quotes/",
        "api_responses/",
        "llm_responses/",
        "email_attachments/",
        "action_items/",
        "analysis/",
        "analysis/application/",
        "analysis/credit/",
        "analysis/borrower_provided/",
        "analysis/insurance/",
        "analysis/title/",
    ]
}

def _create_s3_folders(bucket: str, base_prefix: str, folders: list, logger: logging.Logger):
    """Create S3 folder structure by uploading empty objects"""
    for folder in folders:
        key = base_prefix + folder
        s3.put_object(Bucket=bucket, Key=key, Body=b"")  # zero-byte placeholder
        logger.info(f"[S3] Created folder: s3://{bucket}/{key}")

def _save_form_data(bucket: str, deal_id: str, form_data: Dict[str, Any], logger: logging.Logger):
    """Save form submission data to S3 in analysis/application folder"""
    try:
        # Save form data to analysis/application/intake_form_{deal_id}.json
        form_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
        
        # Convert form data to JSON string
        form_json = json.dumps(form_data, indent=2, default=str)
        
        # Save to S3
        s3.put_object(
            Bucket=bucket,
            Key=form_key,
            Body=form_json.encode('utf-8'),
            ContentType='application/json'
        )
        
        logger.info(f"[S3] Saved form data: s3://{bucket}/{form_key}")
        return True
        
    except Exception as e:
        logger.error(f"[ERROR] Failed to save form data: {e}")
        return False

def _extract_form_data(record: Dict[str, Any], logger: logging.Logger) -> Optional[Dict[str, Any]]:
    """Extract form data from SQS message payload"""
    try:
        # The form data comes from n8n in the SQS message
        # It could be in the root record or in a nested payload
        form_data = dict(record)
        
        # If there's a nested payload, merge it
        if 'payload' in record and isinstance(record['payload'], dict):
            form_data.update(record['payload'])
        
        # Remove pipeline-specific fields, keep actual form data
        pipeline_fields = {
            'current_step', 'next_step', 'previous_step', 'stop_after', 
            'stop_after_folder_creation', 'pipeline_status'
        }
        
        for field in pipeline_fields:
            form_data.pop(field, None)
        
        # Ensure we have essential fields
        if not form_data.get('deal_id'):
            logger.warning("No deal_id in form data")
            return None
            
        # Add metadata
        form_data['saved_at'] = str(context.aws_request_id if 'context' in globals() else 'unknown')
        form_data['pipeline_entry_point'] = 'folder_creation'
        form_data['processing_timestamp'] = str(context.get_remaining_time_in_millis() if 'context' in globals() else 'unknown')
        
        logger.info(f"[FORM] Extracted form data with {len(form_data)} fields for deal {form_data.get('deal_id')}")
        return form_data
        
    except Exception as e:
        logger.error(f"[ERROR] Failed to extract form data: {e}")
        return None

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        logging.info("[s3-folder-creator] No records to process.")
        return

    for rec in records:
        lg = None
        try:
            # Accept both shapes: {deal_id,...} and {payload:{...}}
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}
            deal_id = rec.get("deal_id") or payload_in.get("deal_id")
            if not deal_id:
                raise ValueError("Missing 'deal_id' in message.")

            # Get loan product type - check multiple possible field names
            loan_product_type = (
                rec.get("loan_product_type") or 
                rec.get("loanProduct") or 
                rec.get("loan_product") or 
                payload_in.get("loan_product_type") or 
                payload_in.get("loanProduct") or 
                payload_in.get("loan_product") or 
                "OTHER"
            ).upper()

            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=LOG_BUCKET,
            )

            lg.info(f"Creating S3 folders for deal {deal_id} ({loan_product_type})")

            # Determine folder structure based on loan product type
            if loan_product_type == "DSCR":
                folders_to_create = FOLDER_STRUCTURE["DSCR"]
            else:
                folders_to_create = FOLDER_STRUCTURE["OTHER"]

            # Create folder structure
            base_prefix = f"deals/{deal_id}/"
            _create_s3_folders(S3_BUCKET, base_prefix, folders_to_create, lg)

            lg.info(f"All folders created successfully for {loan_product_type} loan.")

            # Save form data to analysis/application folder
            form_data = _extract_form_data(rec, lg)
            if form_data:
                success = _save_form_data(S3_BUCKET, deal_id, form_data, lg)
                if success:
                    lg.info(f"[FORM] Form data saved successfully for deal {deal_id}")
                else:
                    lg.warning(f"[FORM] Failed to save form data for deal {deal_id}")
            else:
                lg.warning(f"[FORM] No form data found in message for deal {deal_id}")

            # Hand off to next step via orchestrator
            if not rec.get("stop_after_folder_creation") and not rec.get("stop_after"):
                carry = dict(payload_in)  # keep upstream fields
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "folder_creation",  # stepper maps to "contact_validation"
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] folder_creation -> contact_validation queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at folder_creation; not enqueuing contact_validation.")

        except Exception as e:
            logging.exception(f"[ERROR] s3-folder-creator failed: {e}")
            for h in logging.getLogger().handlers:
                if hasattr(h, "flush_to_s3"):
                    h.flush_to_s3()
            raise
        finally:
            if lg:
                for h in lg.handlers:
                    if hasattr(h, "flush_to_s3"):
                        h.flush_to_s3()