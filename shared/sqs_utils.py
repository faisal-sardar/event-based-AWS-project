import os
import json
import logging
from typing import Dict, Any, Optional, List, Tuple

from botocore.exceptions import ClientError
from shared.config import get_boto3_client  # reuses cached boto3 clients

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Region is read-only here (we do NOT set it as a Lambda env var)
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")

# One shared SQS client for this module
sqs = get_boto3_client("sqs")

# SQS imposes a 256 KB limit *including* attributes; keep some headroom.
_MAX_SQS_BYTES = 250 * 1024

# Friendly-name → Queue URL map (from environment)
QUEUE_MAP: Dict[str, Optional[str]] = {
    # orchestrator (deal-processing fan-in)
    "deal_processing": os.getenv("DEAL_PROCESSING_QUEUE_URL"),

    # worker queues (must match your step keys)
    "folder_creation": os.getenv("FOLDER_CREATION_QUEUE_URL"),
    "contact_validation": os.getenv("CONTACT_VALIDATION_QUEUE_URL"),
    "property_api": os.getenv("PROPERTY_API_QUEUE_URL"),
    "market_research": os.getenv("MARKET_RESEARCH_QUEUE_URL"),
    "loan_summary": os.getenv("LOAN_SUMMARY_QUEUE_URL"),
    "property_summary": os.getenv("PROPERTY_SUMMARY_QUEUE_URL"),
    "eligibility_analysis": os.getenv("ELIGIBILITY_ANALYSIS_QUEUE_URL"),
    "pricing_calculation": os.getenv("PRICING_CALCULATION_QUEUE_URL"),
    "quote_generation": os.getenv("QUOTE_GENERERATION_QUEUE_URL") if os.getenv("QUOTE_GENERERATION_QUEUE_URL") else os.getenv("QUOTE_GENERATION_QUEUE_URL"),
    "pdf_prefill": os.getenv("PDF_PREFILL_QUEUE_URL"),
    "document_conversion": os.getenv("DOCUMENT_CONVERSION_QUEUE_URL"),
    "action_item": os.getenv("ACTION_ITEM_QUEUE_URL"),
    "email_draft": os.getenv("EMAIL_DRAFT_QUEUE_URL"),

    # optional error sink
    "error_queue": os.getenv("ERROR_QUEUE_URL"),
}

# The ordered pipeline keys (kept here as a single source of truth
# to cross-check environment; must match your stepper/orchestrator usage)
PIPELINE_KEYS: List[str] = [
    "folder_creation",
    "contact_validation",
    "property_api",
    "market_research",
    "loan_summary",
    "property_summary",
    "eligibility_analysis",
    "pricing_calculation",
    "quote_generation",
    "pdf_prefill",
    "document_conversion",
    "action_item",
    "email_draft",
]

def _log_missing_queues_once() -> None:
    """Log a compact warning once if any required pipeline queues are not configured."""
    missing = [k for k in ["deal_processing", *PIPELINE_KEYS] if not QUEUE_MAP.get(k)]
    if missing:
        logger.warning("[sqs_utils] Missing SQS URLs for: %s", ", ".join(missing))

# Call at import time (cheap; only logs when something's missing)
_log_missing_queues_once = True
if _log_missing_queues_once:
    _log_missing_queues_once = False
    _log_missing_queues_once()

def refresh_queue_map() -> None:
    """If envs are updated at runtime, refresh the in-memory QUEUE_MAP."""
    for k in list(QUEUE_MAP.keys()):
        env_key = {
            "deal_processing": "DEAL_PROCESSING_QUEUE_URL",
            "folder_creation": "FOLDER_CREATION_QUEUE_URL",
            "contact_validation": "CONTACT_VALIDATION_QUEUE_URL",
            "property_api": "PROPERTY_API_QUEUE_URL",
            "market_research": "MARKET_RESEARCH_QUEUE_URL",
            "loan_summary": "LOAN_SUMMARY_QUEUE_URL",
            "property_summary": "PROPERTY_SUMMARY_QUEUE_URL",
            "eligibility_analysis": "ELIGIBILITY_ANALYSIS_QUEUE_URL",
            "pricing_calculation": "PRICING_CALCULATION_QUEUE_URL",
            "quote_generation": "QUOTE_GENERATION_QUEUE_URL",
            "pdf_prefill": "PDF_PREFILL_QUEUE_URL",
            "document_conversion": "DOCUMENT_CONVERSION_QUEUE_URL",
            "action_item": "ACTION_ITEM_QUEUE_URL",
            "email_draft": "EMAIL_DRAFT_QUEUE_URL",
            "error_queue": "ERROR_QUEUE_URL",
        }.get(k)
        if env_key:
            QUEUE_MAP[k] = os.getenv(env_key)

def get_queue_url(name: str, required: bool = True) -> Optional[str]:
    """
    Resolve a queue URL from QUEUE_MAP. When required=True, log a clear error if missing.
    """
    url = QUEUE_MAP.get(name)
    if not url and required:
        configured = [k for k, v in QUEUE_MAP.items() if v]
        logger.error(
            "[sqs_utils] No SQS URL configured for '%s'. Configured keys: %s",
            name, ", ".join(configured) or "(none)",
        )
    return url

def _serialize_message(message: Dict[str, Any]) -> str:
    """Serialize and verify message size for SQS."""
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=False)
    size = len(body.encode("utf-8"))
    if size > _MAX_SQS_BYTES:
        raise ValueError(f"[sqs_utils] Message exceeds ~250KB limit (size={size} bytes)")
    return body

# ---------------------------
# Event parsing
# ---------------------------
def parse_sqs_event(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Normalize an SQS Lambda trigger event to a list of dict payloads.
    Returns [] if nothing parseable.
    """
    out: List[Dict[str, Any]] = []
    for rec in event.get("Records", []):
        body = rec.get("body")
        if not body:
            continue
        try:
            out.append(json.loads(body))
        except Exception:
            logger.warning("[sqs_utils] Skipping non-JSON SQS body")
    return out

# ---------------------------
# Simple send (by name)
# ---------------------------
def send_to_queue(
    queue_name: str,
    message: Dict[str, Any],
    delay_seconds: int = 0,
    queue_url_override: Optional[str] = None,
    *,
    message_group_id: Optional[str] = None,
    message_deduplication_id: Optional[str] = None,
) -> bool:
    """
    Sends a message to an SQS queue by friendly name or URL override.
    Supports FIFO via message_group_id/message_deduplication_id.
    """
    queue_url = queue_url_override or get_queue_url(queue_name, required=True)
    if not queue_url:
        return False

    try:
        body = _serialize_message(message)
        params = {
            "QueueUrl": queue_url,
            "MessageBody": body,
            "DelaySeconds": delay_seconds,
        }
        # FIFO support if provided
        if message_group_id:
            params["MessageGroupId"] = message_group_id
        if message_deduplication_id:
            params["MessageDeduplicationId"] = message_deduplication_id

        resp = sqs.send_message(**params)
        logger.info(f"[sqs_utils] Sent -> {queue_name} (MessageId={resp.get('MessageId')})")
        return True
    except ClientError as e:
        logger.exception(f"[sqs_utils] Failed to send to {queue_name}: {e}")
        return False
    except ValueError as e:
        logger.error(str(e))
        return False

# ---------------------------
# Direct send (by URL)
# ---------------------------
def send_message_to_sqs(
    sqs_client,
    queue_url: str,
    message: Dict[str, Any],
    *,
    delay_seconds: int = 0,
    message_group_id: Optional[str] = None,
    message_deduplication_id: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Sends a message using a provided sqs_client + queue_url.
    Returns (ok, message_id).
    """
    try:
        body = _serialize_message(message)
        params = {
            "QueueUrl": queue_url,
            "MessageBody": body,
            "DelaySeconds": delay_seconds,
        }
        if message_group_id:
            params["MessageGroupId"] = message_group_id
        if message_deduplication_id:
            params["MessageDeduplicationId"] = message_deduplication_id

        resp = sqs_client.send_message(**params)
        mid = resp.get("MessageId")
        logger.info(f"[sqs_utils] Sent -> {queue_url} (MessageId={mid})")
        return True, mid
    except ClientError as e:
        logger.exception(f"[sqs_utils] Failed to send to {queue_url}: {e}")
        return False, None
    except ValueError as e:
        logger.error(str(e))
        return False, None

# ---------------------------
# Batch send helper
# ---------------------------
def send_batch_to_queue(
    queue_name: str,
    messages: List[Dict[str, Any]],
    *,
    queue_url_override: Optional[str] = None,
    message_group_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Sends up to 10 messages in a single batch call (SQS limit).
    Returns a summary dict with counts.
    """
    queue_url = queue_url_override or get_queue_url(queue_name, required=True)
    if not queue_url:
        raise ValueError(f"[sqs_utils] No SQS URL configured for queue: {queue_name}")

    entries = []
    for i, m in enumerate(messages[:10]):  # up to 10
        body = _serialize_message(m)
        entry = {
            "Id": str(i),
            "MessageBody": body,
        }
        if message_group_id:
            entry["MessageGroupId"] = message_group_id
        entries.append(entry)

    resp = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
    failed = resp.get("Failed", [])
    success = resp.get("Successful", [])
    logger.info(f"[sqs_utils] Batch -> {queue_name}: ok={len(success)} fail={len(failed)}")
    return {"ok": len(success), "failed": len(failed), "details": resp}

# ---------------------------
# Convenience: send to orchestrator fan-in queue
# ---------------------------
def send_to_deal_processing(
    message: Dict[str, Any],
    *,
    delay_seconds: int = 0,
    message_group_id: Optional[str] = None,
    message_deduplication_id: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Convenience helper for workers/ingesters to push back into the orchestrator.
    Returns (ok, message_id).
    """
    queue_url = get_queue_url("deal_processing", required=True)
    if not queue_url:
        return False, None
    return send_message_to_sqs(
        sqs, queue_url, message,
        delay_seconds=delay_seconds,
        message_group_id=message_group_id,
        message_deduplication_id=message_deduplication_id,
    )
