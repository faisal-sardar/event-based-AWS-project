import os
import json
import logging
from datetime import datetime, timezone
from typing import Optional

import boto3
from shared.stepper import enqueue_next
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.db_utils import execute_query

# Root logger for bootstrap/errors before we have a deal_id
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

# SQS client (used only for DLQ/error queue)
sqs = boto3.client("sqs")

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _create_action_item(deal_id: str, action_type: str, created_by: str = "pipeline") -> None:
    """
    Insert an action item. Adjust schema/table/columns as needed.
    """
    query = """
        INSERT INTO pipeline.action_items (deal_id, action_type, created_by)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING;
    """
    execute_query(query, (deal_id, action_type, created_by))

def _handle_error(err: Exception, original: Optional[dict] = None):
    """
    Send a compact error message to ERROR_QUEUE_URL if configured.
    """
    error_queue_url = os.environ.get("ERROR_QUEUE_URL")
    if not error_queue_url:
        return

    payload = {
        "error_message": str(err),
        "error_type": type(err).__name__,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if original:
        # keep it small; SQS has a 256KB limit
        try:
            payload["original_event"] = {k: original.get(k) for k in ("deal_id", "action_type", "created_by")}
        except Exception:
            pass

    try:
        sqs.send_message(QueueUrl=error_queue_url, MessageBody=json.dumps(payload))
        root_logger.info("[DLQ] Sent error message to ERROR_QUEUE_URL")
    except Exception as e:
        root_logger.error(f"[DLQ] Failed to send error to DLQ: {e}")

def lambda_handler(event, context):
    log_bucket = os.environ.get("LOG_BUCKET", "quote-engine-logs")
    records = parse_sqs_event(event)

    try:
        if not records:
            root_logger.info("[action-items-creator] No records in event")
            return

        for record in records:
            deal_id = record.get("deal_id")
            action_type = record.get("action_type")
            created_by = record.get("created_by", "pipeline")

            if not deal_id or not action_type:
                raise ValueError(f"Missing required fields: deal_id or action_type in {record}")

            # Per-deal structured logger → logs to s3://LOG_BUCKET/deals/{deal_id}/logs/{lambda}/...
            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=log_bucket)
            lg.info(f"[START] action item | deal_id={deal_id} action_type={action_type} created_by={created_by}")

            _create_action_item(deal_id=deal_id, action_type=action_type, created_by=created_by)
            lg.info(f"[SUCCESS] Created action item for deal {deal_id}")

           

            # >>> enqueue next step unless this is a terminal action
            payload = record.get("payload", {})

            # allow message to stop the pipeline here
            if not record.get("stop_after_action_item") and not record.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "action_item",  # <- this function's step
                        "payload": payload,
                    },
                )
                lg.info(f"[SQS] action_item -> email_draft queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at action_item; not enqueuing email_draft.")

            



            _flush(lg)

    except Exception as e:
        root_logger.exception(f"[ERROR] action-items-creator failed: {e}")
        # Try to tell DLQ with a compact snapshot of the first record (if any)
        _handle_error(e, records[0] if records else None)
        _flush(root_logger)
        raise
