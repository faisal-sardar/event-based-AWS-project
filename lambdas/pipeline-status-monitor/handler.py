import os
import logging
import psycopg2
from typing import Optional, List, Dict

import boto3
from shared.sqs_utils import send_message_to_sqs
from shared.config import setup_s3_logging, get_secret


LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
SQS_QUEUE_URL = os.environ.get("DEAL_PROCESSING_QUEUE_URL")  # main intake queue
DB_SECRET_NAME = os.environ.get("DB_SECRET_NAME")

# Tunables (override via env if your schema differs)
TABLE_NAME = os.environ.get("PIPELINE_TABLE", "pipeline.pipeline_live")
STATUS_COL = os.environ.get("STATUS_COL", "status")
UPDATED_AT_COL = os.environ.get("UPDATED_AT_COL", "updated_at")
DEAL_ID_COL = os.environ.get("DEAL_ID_COL", "deal_id")
STUCK_MINUTES = int(os.environ.get("STUCK_MINUTES", "20"))
DONE_STATUS = os.environ.get("DONE_STATUS", "completed")
START_STEP = os.environ.get("PIPELINE_START_STEP", "folder_creation")

sqs = boto3.client("sqs")

def _find_stuck(cursor) -> List[Dict]:
    """
    Very simple heuristic:
      not completed AND updated_at older than STUCK_MINUTES
    Adjust env vars if your column/table names differ.
    """
    q = f"""
        SELECT {DEAL_ID_COL} AS deal_id
        FROM {TABLE_NAME}
        WHERE {STATUS_COL} <> %s
          AND NOW() - {UPDATED_AT_COL} > (%s || ' minutes')::interval
    """
    cursor.execute(q, (DONE_STATUS, str(STUCK_MINUTES)))
    rows = cursor.fetchall()
    return [{"deal_id": r[0]} for r in rows]

def lambda_handler(event, context):
    logger = setup_s3_logging(
        lambda_name=context.function_name,
        deal_id="pipeline-status-monitor",
        log_bucket=LOG_BUCKET,
    )

    if not DB_SECRET_NAME:
        logger.error("DB_SECRET_NAME is not set")
        return
    if not SQS_QUEUE_URL:
        logger.error("DEAL_PROCESSING_QUEUE_URL is not set")
        return

    logger.info(f"🔄 Checking for stuck deals (> {STUCK_MINUTES} min without progress)")

    conn = None
    cur = None
    try:
        # DB connect
        creds = get_secret(DB_SECRET_NAME)
        conn = psycopg2.connect(
            dbname=creds.get("dbname") or creds.get("database"),
            user=creds.get("username") or creds.get("user"),
            password=creds["password"],
            host=creds["host"],
            port=creds["port"],
            sslmode="require",
        )
        cur = conn.cursor()

        stuck = _find_stuck(cur)
        logger.info(f"Found {len(stuck)} stuck deal(s)")

        # Requeue
        for item in stuck:
            deal_id = str(item["deal_id"])
            payload = {
                "deal_id": deal_id,
                "current_step": START_STEP,                 # <-- real pipeline step
                "payload": {"requeued_by": "pipeline-status-monitor"},
            }

            ok, msg_id = send_message_to_sqs(
                sqs_client=sqs,
                queue_url=SQS_QUEUE_URL,
                message=payload,
            )
            if ok:
                logger.warning(f"[REQUEUED] deal={deal_id} start='{START_STEP}' msg_id={msg_id}")
            else:
                logger.error(f"[REQUEUE_FAILED] deal={deal_id}")

            

    except Exception as e:
        logger.exception(f"Error in pipeline-status-monitor: {e}")

    finally:
        try:
            if cur: cur.close()
            if conn: conn.close()
        finally:
            # Flush S3 logs
            for h in logger.handlers:
                if hasattr(h, "flush_to_s3"):
                    h.flush_to_s3()
