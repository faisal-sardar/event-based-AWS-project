import os
import json
import logging
import boto3
from typing import Optional

from shared.config import setup_s3_logging
from shared.sqs_utils import send_message_to_sqs, QUEUE_MAP
from shared.db_utils import upsert_pipeline_status
# SQS client
sqs = boto3.client("sqs")

# Root logger for bootstrap/errors
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _resolve_next_queue_url(current_step: str) -> str:
    """
    Route by queue key: current_step must equal a key in QUEUE_MAP.
    Example keys: 'folder_creation', 'contact_validation', 'property_api',
                  'market_research', 'loan_summary', 'property_summary',
                  'eligibility_analysis', 'pricing_calculation',
                  'quote_generation', 'pdf_prefill', 'document_conversion',
                  'action_item', 'email_draft'
    """
    url = QUEUE_MAP.get(current_step)
    if not url:
        configured = ", ".join([k for k, v in QUEUE_MAP.items() if v])
        raise ValueError(
            f"No queue URL configured for step '{current_step}'. "
            f"Configured steps: {configured or '(none)'}"
        )
    return url

def lambda_handler(event, context):
    log_bucket = os.environ.get("LOG_BUCKET", "quote-engine-logs")

    try:
        for rec in event.get("Records", []):
            body = json.loads(rec.get("body", "{}"))
            deal_id = body.get("deal_id", "unknown")
            current_step = body.get("current_step")

            if not current_step:
                raise ValueError(f"Missing 'current_step' in message: {body}")

            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=log_bucket)
            lg.info(f"[ORCHESTRATOR] deal={deal_id} step='{current_step}'")
            upsert_pipeline_status(deal_id, "running", current_step=current_step)
            lg.debug(f"Message body: {json.dumps(body, ensure_ascii=False)}")

            next_queue_url = _resolve_next_queue_url(current_step)
            ok, mid = send_message_to_sqs(sqs, next_queue_url, body)
            if not ok:
                raise RuntimeError(f"Failed to forward deal {deal_id} to {current_step}")

            lg.info(f"[SQS] Forwarded deal {deal_id} to '{current_step}' (MessageId={mid})")
            _flush(lg)

    except Exception as e:
        root_logger.exception(f"[ERROR] deal-orchestrator failed: {e}")
        _flush(root_logger)
        raise
