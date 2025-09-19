import os
import json
import logging
from datetime import datetime, timezone

from typing import Optional, Dict, Any  
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import put_text, key_for

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")

# Root logger for bootstrap/errors
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()
def _derive_deal_id(rec: Dict[str, Any]) -> str:
    """
    Find deal_id in several likely places:
      - top-level 'deal_id'
      - original_event.deal_id
      - original_event.payload.deal_id
    """
    oe = rec.get("original_event") or {}
    payload = oe.get("payload") or {}
    return rec.get("deal_id") or oe.get("deal_id") or payload.get("deal_id") or "unknown"


def _pick_details(rec: Dict[str, Any]) -> str:
    """
    Accept common detail keys sent by various workers/helpers.
    """
    return (
        rec.get("details")
        or rec.get("error_message")
        or rec.get("message")
        or rec.get("error")
        or "No details provided"
    )


def _compact(obj: Any, max_chars: int = 20000) -> Any:
    """
    If original_event is huge, store a compact preview to keep artifacts readable.
    """
    try:
        s = json.dumps(obj, ensure_ascii=False)
        if len(s) <= max_chars:
            return obj
        return {"truncated": True, "preview": s[:max_chars]}
    except Exception:
        return obj

def lambda_handler(event, context):
    try:
        records = parse_sqs_event(event)
        if not records:
            root_logger.info("[error-handler] No records to process.")
            return

        for rec in records:
            deal_id = _derive_deal_id(rec)

            error_type = rec.get("error_type") or "UnspecifiedError"

            original_event = _compact(rec.get("original_event") or {}, max_chars=20000)
            details = _pick_details(rec)

            # Per-deal structured logger → logs to s3://LOG_BUCKET/deals/{deal_id}/logs/{lambda}/...
            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=LOG_BUCKET,
            )

            lg.error(f"[ERROR_HANDLER] deal_id={deal_id} type={error_type}")
            lg.debug(f"Original event: {json.dumps(original_event, ensure_ascii=False)}")
            lg.debug(f"Details: {details}")

            # Persist a compact error artifact alongside logs
            
            ts = datetime.now(timezone.utc).isoformat()
            safe_type = error_type.replace(" ", "_")

            s3_key = key_for(deal_id, "errors", f"{ts}_{safe_type}_{context.aws_request_id}.json")
            payload = {
                "deal_id": deal_id,
                "error_type": error_type,
                "details": details,                 # canonical field we’ll use going forward
                "error_message": details,           # keep compatibility with other producers
                "original_event": original_event,   # possibly compacted
                "timestamp": ts,
                "request_id": context.aws_request_id,
                "function_name": context.function_name,
            }


            ok = put_text(LOG_BUCKET, s3_key, json.dumps(payload, ensure_ascii=False), content_type="application/json")
            if ok:
                lg.info(f"[S3] Error event saved to s3://{LOG_BUCKET}/{s3_key}")
            else:
                lg.error(f"[S3] Failed to save error event to s3://{LOG_BUCKET}/{s3_key}")

            _flush(lg)

    except Exception:
        root_logger.exception("[FATAL] error-handler itself failed")
        _flush(root_logger)
        raise
