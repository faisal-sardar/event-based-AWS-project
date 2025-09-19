import os
import logging
from typing import Optional, Union

from botocore.exceptions import ClientError
from shared.config import get_boto3_client  # use the shared singleton + REGION

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

S3_BUCKET = os.getenv("S3_BUCKET", "deal-engine-prod")
s3 = get_boto3_client("s3")

# -----------------------------
# Canonical helpers (preferred)
# -----------------------------
def put_text(
    bucket: Optional[str],
    key: str,
    text: str,
    content_type: str = "text/plain; charset=utf-8",
) -> bool:
    """Upload UTF-8 text to S3."""
    try:
        s3.put_object(
            Bucket=bucket or S3_BUCKET,
            Key=key,
            Body=text.encode("utf-8"),
            ContentType=content_type,
        )
        logger.info(f"[s3_utils] Uploaded text to s3://{bucket or S3_BUCKET}/{key}")
        return True
    except ClientError as e:
        logger.error(f"[s3_utils] put_text failed: {e.response.get('Error', {}).get('Message', str(e))}")
        return False


def put_bytes(
    bucket: Optional[str],
    key: str,
    data: bytes,
    content_type: str,
) -> bool:
    """Upload raw bytes to S3."""
    try:
        s3.put_object(
            Bucket=bucket or S3_BUCKET,
            Key=key,
            Body=data,
            ContentType=content_type,
        )
        logger.info(f"[s3_utils] Uploaded bytes to s3://{bucket or S3_BUCKET}/{key}")
        return True
    except ClientError as e:
        logger.error(f"[s3_utils] put_bytes failed: {e.response.get('Error', {}).get('Message', str(e))}")
        return False


def get_text(bucket: Optional[str], key: str) -> Optional[str]:
    """Download a UTF-8 text object from S3."""
    try:
        resp = s3.get_object(Bucket=bucket or S3_BUCKET, Key=key)
        content = resp["Body"].read().decode("utf-8")
        logger.info(f"[s3_utils] Downloaded text from s3://{bucket or S3_BUCKET}/{key}")
        return content
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "NoSuchKey":
            logger.info(f"[s3_utils] Not found: s3://{bucket or S3_BUCKET}/{key}")
            return None
        logger.error(f"[s3_utils] get_text failed: {e.response.get('Error', {}).get('Message', str(e))}")
        return None


def get_bytes(bucket: Optional[str], key: str) -> Optional[bytes]:
    """Download raw bytes object from S3."""
    try:
        resp = s3.get_object(Bucket=bucket or S3_BUCKET, Key=key)
        data = resp["Body"].read()
        logger.info(f"[s3_utils] Downloaded bytes from s3://{bucket or S3_BUCKET}/{key}")
        return data
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "NoSuchKey":
            logger.info(f"[s3_utils] Not found: s3://{bucket or S3_BUCKET}/{key}")
            return None
        logger.error(f"[s3_utils] get_bytes failed: {e.response.get('Error', {}).get('Message', str(e))}")
        return None


def key_for(deal_id: str, *parts: str) -> str:
    """Standard deal path: deals/{deal_id}/..."""
    tail = "/".join(p.strip("/") for p in parts if p)
    return f"deals/{deal_id}/{tail}".rstrip("/")

# -----------------------------
# Backward-compatible helpers
# -----------------------------
def upload_file_to_s3(
    content: Union[str, bytes],
    key: str,
    content_type: str = "text/plain; charset=utf-8",
    bucket: Optional[str] = None,
) -> bool:
    """
    Legacy wrapper (kept for compatibility).
    Uploads string/bytes to S3.
    """
    data = content.encode("utf-8") if isinstance(content, str) else content
    return put_bytes(bucket or S3_BUCKET, key, data, content_type)


def download_file_from_s3(
    key: str,
    *,
    binary: bool = False,
    bucket: Optional[str] = None,
) -> Optional[Union[str, bytes]]:
    """
    Legacy wrapper (kept for compatibility).
    If binary=True → returns bytes; else returns UTF-8 string.
    """
    if binary:
        return get_bytes(bucket or S3_BUCKET, key)
    text = get_text(bucket or S3_BUCKET, key)
    return text


def file_exists(key: str, bucket: Optional[str] = None) -> bool:
    """Check if an object exists in S3."""
    try:
        s3.head_object(Bucket=bucket or S3_BUCKET, Key=key)
        logger.info(f"[s3_utils] Exists: s3://{bucket or S3_BUCKET}/{key}")
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NotFound", "NoSuchKey"):
            logger.info(f"[s3_utils] Not found: s3://{bucket or S3_BUCKET}/{key}")
            return False
        logger.error(f"[s3_utils] file_exists failed: {e.response.get('Error', {}).get('Message', str(e))}")
        raise


def generate_s3_key(deal_id: str, module: str, filename: str) -> str:
    """
    Legacy helper: deals/{deal_id}/{module}/{filename}
    Prefer key_for(deal_id, module, filename) going forward.
    """
    return key_for(deal_id, module, filename)


def upload_file_from_path(
    path: str,
    key: str,
    content_type: str,
    bucket: Optional[str] = None,
) -> bool:
    """Upload a local file path to S3."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        return put_bytes(bucket or S3_BUCKET, key, data, content_type)
    except Exception as e:
        logger.error(f"[s3_utils] upload_file_from_path failed: {e}")
        return False
