# shared/log_utils.py
# Thin wrapper around the canonical logger in shared.config
import logging
from typing import Optional

from shared.config import setup_s3_logging as _setup_s3_logging, LOG_BUCKET

def setup_s3_logging(
    lambda_name: str,
    deal_id: str = "unknown",
    log_bucket: Optional[str] = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """
    Backward-compatible wrapper that calls the canonical setup in shared.config.
    Also attaches logger.flush_to_s3 for callers that relied on that convenience.
    """
    logger = _setup_s3_logging(
        lambda_name=lambda_name,
        deal_id=deal_id,
        log_bucket=log_bucket or LOG_BUCKET,
        level=level,
    )

    # Back-compat: some code may call logger.flush_to_s3()
    if not hasattr(logger, "flush_to_s3"):
        for h in logger.handlers:
            if hasattr(h, "flush_to_s3"):
                # expose the handler's flush_to_s3 on the logger for convenience
                setattr(logger, "flush_to_s3", h.flush_to_s3)
                break

    return logger
