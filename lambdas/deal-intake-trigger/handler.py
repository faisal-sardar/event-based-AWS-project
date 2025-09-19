import os
import json
import logging
import boto3
from typing import Dict, Any, Optional
from shared.db_utils import upsert_pipeline_status
from shared.config import setup_s3_logging
from shared.sqs_utils import send_message_to_sqs

# Reusable SQS client
sqs = boto3.client("sqs")

# Root logger for bootstrap/errors
logger = logging.getLogger()
logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _from_ddb_image(new_image: Dict[str, Any]) -> Dict[str, Any]:
    """
    Convert DynamoDB Streams 'NewImage' to a plain dict.
    Handles types like {"S": "x"}, {"N": "1"}, {"BOOL": true}, {"M": {...}}, {"L": [...]}
    """
    def _val(v):
        if not isinstance(v, dict) or not v:
            return v
        (t, val), = v.items()
        if t == "S" or t == "B" or t == "NULL":
            return val
        if t == "N":
            # Try int, else float
            try:
                i = int(val)
                return i
            except ValueError:
                try:
                    return float(val)
                except ValueError:
                    return val
        if t == "BOOL":
            return bool(val)
        if t == "M":
            return {kk: _val(vv) for kk, vv in val.items()}
        if t == "L":
            return [_val(item) for item in val]
        # Fallback
        return val

    return {k: _val(v) for k, v in new_image.items()}

def lambda_handler(event, context):
    log_bucket = os.environ.get("LOG_BUCKET", "quote-engine-logs")
    queue_url = os.environ.get("DEAL_PROCESSING_QUEUE_URL")
    if not queue_url:
        raise RuntimeError("DEAL_PROCESSING_QUEUE_URL is not set")

    try:
        for rec in event.get("Records", []):
            if rec.get("eventName") not in ("INSERT", "MODIFY"):
                continue

            new_image = rec.get("dynamodb", {}).get("NewImage")
            if not new_image:
                continue

            deal_data = _from_ddb_image(new_image)
            deal_id = str(deal_data.get("deal_id") or deal_data.get("id") or "unknown")

            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=log_bucket)
            lg.info(f"[TRIGGER] Captured deal change (event={rec.get('eventName')})")
            lg.debug(f"Payload: {json.dumps(deal_data, ensure_ascii=False)}")


            # Decide where the pipeline should start.
            # Priority: value from DDB item -> env override -> default "folder_creation"
            start_step = (
                deal_data.get("current_step")
                or deal_data.get("start_step")
                or os.environ.get("PIPELINE_START_STEP", "folder_creation")
            )

            # Build payload for the orchestrator:
            # - put deal_id at top
            # - set current_step to the starting step
            # - everything else rides in "payload"
            payload = {k: v for k, v in deal_data.items() if k not in ("deal_id", "current_step", "start_step")}
            msg = {
                "deal_id": deal_id,
                "current_step": start_step,
                "payload": payload,
                # (optional) pass-thru flags if you want to short-circuit later steps
                "stop_after": deal_data.get("stop_after"),
            }

            ok, mid = send_message_to_sqs(sqs, queue_url, msg)
            if not ok:
                raise RuntimeError(f"Failed to enqueue deal {deal_id} to {queue_url}")
            lg.info(f"[SQS] Enqueued {deal_id} start='{start_step}' (MessageId={mid})")
            upsert_pipeline_status(deal_id, "queued", current_step=start_step)



            _flush(lg)

        return sqs, queue_url, msg

    except Exception as e:
        logger.exception(f"[ERROR] deal-intake-trigger failed: {e}")
        _flush(logger)
        raise
