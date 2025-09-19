import os
import json
import boto3
import logging
from io import StringIO
from datetime import datetime, timezone
from typing import Any, Dict, Optional

# -----------------------------
# Optional: load .env locally
# -----------------------------
if os.environ.get("AWS_EXECUTION_ENV") is None:
    try:
        from dotenv import load_dotenv  # type: ignore
        load_dotenv()
    except Exception:
        pass

# -----------------------------
# Environment / Constants
# -----------------------------
REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1"))
ENV_MODE = os.getenv("ENV_MODE", "LOCAL")

S3_BUCKET = os.getenv("S3_BUCKET", "deal-engine-prod")
LOG_BUCKET = os.getenv("LOG_BUCKET", "quote-engine-logs")

# Optional queues you may wire as needed
QUEUE_URLS: Dict[str, Optional[str]] = {
    "deal_processing_queue": os.getenv("DEAL_PROCESSING_QUEUE_URL"),
    "error_queue": os.getenv("ERROR_QUEUE_URL"),
    "retry_queue": os.getenv("RETRY_QUEUE_URL"),
}

# Secrets (names, not values)
DB_SECRET_NAME = os.getenv("DB_SECRET_NAME")
GRAPH_SECRET_NAME = os.getenv("GRAPH_SECRET_NAME")
API_KEYS_SECRET_NAME = os.getenv("API_KEYS_SECRET_NAME")  # optional bag: {openai, anthropic, grok, rent_cast, batch_data}

# -----------------------------
# boto3 clients (lazy singletons)
# -----------------------------
_boto3_clients: Dict[str, Any] = {}

def get_boto3_client(service: str):
    """
    Returns a boto3 client for the specified service. Caches the client for reuse.
    """
    client = _boto3_clients.get(service)
    if client is None:
        client = boto3.client(service, region_name=REGION)
        _boto3_clients[service] = client
    return client

# -----------------------------
# Secrets Manager (cached)
# -----------------------------
_secret_cache: Dict[str, Dict[str, Any]] = {}

def get_secret(secret_name: Optional[str]) -> Dict[str, Any]:
    """
    Fetch and cache a JSON secret from AWS Secrets Manager.
    Returns {} if not found or on error.
    """
    if not secret_name:
        logging.error("[config.get_secret] Missing secret name.")
        return {}

    if secret_name in _secret_cache:
        return _secret_cache[secret_name]

    sm = get_boto3_client("secretsmanager")
    try:
        resp = sm.get_secret_value(SecretId=secret_name)
        if "SecretString" in resp and resp["SecretString"]:
            secret_val = json.loads(resp["SecretString"])
        else:
            # Handle binary secrets if ever used
            secret_val = {}
        _secret_cache[secret_name] = secret_val
        return secret_val
    except Exception as e:
        logging.getLogger().exception(f"[config.get_secret] Failed to retrieve secret '{secret_name}': {e}")
        return {}

def get_api_key(name: str) -> Optional[str]:
    """
    Convenience helper:
    1) If API_KEYS_SECRET_NAME is set, read that JSON bag and return key by name.
    2) Otherwise, fall back to direct env vars (e.g., OPENAI_API_KEY, ANTHROPIC_API_KEY).
    """
    if API_KEYS_SECRET_NAME:
        bag = get_secret(API_KEYS_SECRET_NAME)
        val = bag.get(name)
        if val:
            return val
    # fallback to raw env (lets you keep keys visible locally if you want)
    return os.getenv({
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "grok": "GROK_API_KEY",
        "rent_cast": "RENT_CAST_API_KEY",
        "batch_data": "BATCH_DATA_API_KEY",
    }.get(name, name))

# -----------------------------
# S3 Logging Handler
# -----------------------------
class S3BufferingLogHandler(logging.Handler):
    """
    Buffers logs in-memory and uploads them to S3 when flush_to_s3() is called.
    Creates a new object per invocation, e.g.:
      s3://{LOG_BUCKET}/deals/{deal_id}/logs/{lambda_name}/{ts}.log
    """
    def __init__(self, bucket: str, s3_key_prefix: str, level=logging.INFO):
        super().__init__(level=level)
        self.bucket = bucket
        self.s3_key_prefix = s3_key_prefix.rstrip("/")
        self.buffer = StringIO()
        self._s3 = get_boto3_client("s3")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            log_entry = self.format(record)
            if not log_entry.endswith("\n"):
                log_entry += "\n"
            self.buffer.write(log_entry)
        except Exception:
            # Avoid raising within emit
            pass

    def flush_to_s3(self) -> Optional[str]:
        """
        Upload buffered logs to S3 and return the s3 key.
        """
        try:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            key = f"{self.s3_key_prefix}/{ts}.log"
            body = self.buffer.getvalue().encode("utf-8")
            self._s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType="text/plain; charset=utf-8"
            )
            # Reset the buffer so we don't double-upload if called again
            self.buffer = StringIO()
            return key
        except Exception as e:
            logging.getLogger().exception(f"[config.S3BufferingLogHandler] Failed to upload logs to S3: {e}")
            return None

# -----------------------------
# Logger Setup (structured)
# -----------------------------
class JsonFormatter(logging.Formatter):
    """
    Minimal JSON formatter for structured logs.
    """
    def format(self, record: logging.LogRecord) -> str:
        base = {
            "level": record.levelname,
            "logger": record.name,
            "time": datetime.utcfromtimestamp(record.created).isoformat() + "Z",
            "message": record.getMessage(),
        }
        if hasattr(record, "extra") and isinstance(record.extra, dict):
            base.update(record.extra)
        if record.exc_info:
            base["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(base, ensure_ascii=False)

def setup_s3_logging(
    lambda_name: str,
    deal_id: str = "unknown",
    log_bucket: Optional[str] = None,
    level: int = logging.INFO
) -> logging.Logger:
    """
    Configure a dedicated logger that writes JSON logs and buffers them to S3.
    """
    bucket = log_bucket or LOG_BUCKET
    logger_name = f"{lambda_name}:{deal_id}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    logger.propagate = False  # avoid double-logging to root

    # Clear existing handlers (idempotent across retries)
    for h in list(logger.handlers):
        logger.removeHandler(h)

    # S3 handler: s3://bucket/deals/{deal_id}/logs/{lambda_name}/<timestamp>.log
    s3_key_prefix = f"deals/{deal_id}/logs/{lambda_name}"
    s3_handler = S3BufferingLogHandler(bucket=bucket, s3_key_prefix=s3_key_prefix, level=level)
    s3_handler.setFormatter(JsonFormatter())

    # Also attach a CW-compatible console handler for live debugging
    cw_handler = logging.StreamHandler()
    cw_handler.setLevel(level)
    cw_handler.setFormatter(JsonFormatter())

    logger.addHandler(s3_handler)
    logger.addHandler(cw_handler)
    return logger

# -----------------------------
# Small helpers
# -----------------------------
def get_env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "y", "on")

def get_env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except Exception:
        return default

def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
