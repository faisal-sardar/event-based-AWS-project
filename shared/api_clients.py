import os
import logging
from typing import Dict, Any
from urllib.parse import urlencode

import requests

from shared.config import get_api_key, ENV_MODE

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Optional base URLs (set in env or your Lambda config)
BATCH_DATA_BASE_URL = os.getenv("BATCH_DATA_BASE_URL", "").rstrip("/")
RENT_CAST_BASE_URL  = os.getenv("RENT_CAST_BASE_URL", "").rstrip("/")

# Timeouts
HTTP_TIMEOUT = int(os.getenv("API_HTTP_TIMEOUT", "12"))

def _get_headers(api_key: str, *, header_name_env: str) -> Dict[str, str]:
    """
    Build auth headers. Default is 'Authorization: Bearer <key>'.
    Override header name via env (e.g. BATCH_DATA_AUTH_HEADER=X-API-KEY).
    """
    header_name = os.getenv(header_name_env, "Authorization")
    if header_name.lower() == "authorization":
        return {"Authorization": f"Bearer {api_key}"}
    return {header_name: api_key}

def _http_get_json(url: str, headers: Dict[str, str]) -> Dict[str, Any]:
    resp = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text}

def fetch_batchdata(address: str) -> Dict[str, Any]:
    """
    Fetch property data from your BatchData endpoint using an API key.
    - Set BATCH_DATA_BASE_URL to something like: https://api.your-batchdata.com
    - Optional: BATCH_DATA_AUTH_HEADER (defaults to Authorization)
    """
    api_key = get_api_key("batch_data")
    if not api_key:
        raise RuntimeError("Missing BatchData API key (BATCH_DATA_API_KEY or in API_KEYS secret)")

    if not BATCH_DATA_BASE_URL:
        if ENV_MODE.upper() == "LOCAL":
            logger.warning("[api_clients] BATCH_DATA_BASE_URL not set; returning mock payload (LOCAL mode).")
            return {"_mock": True, "address": address, "provider": "batchdata"}
        raise RuntimeError("BATCH_DATA_BASE_URL is not set")

    # You can change the path/query to match your provider’s API shape.
    # Example: GET {BASE}/v1/property?{address=...}
    query = urlencode({"address": address})
    url = f"{BATCH_DATA_BASE_URL}/v1/property?{query}"
    headers = _get_headers(api_key, header_name_env="BATCH_DATA_AUTH_HEADER")

    logger.info(f"[api_clients] GET {url}")
    return _http_get_json(url, headers)

def fetch_rentcast(address: str) -> Dict[str, Any]:
    """
    Fetch rental-related data from your RentCast endpoint using an API key.
    - Set RENT_CAST_BASE_URL to something like: https://api.rentcast.io
    - Optional: RENT_CAST_AUTH_HEADER (defaults to Authorization)
    """
    api_key = get_api_key("rent_cast")
    if not api_key:
        raise RuntimeError("Missing RentCast API key (RENT_CAST_API_KEY or in API_KEYS secret)")

    if not RENT_CAST_BASE_URL:
        if ENV_MODE.upper() == "LOCAL":
            logger.warning("[api_clients] RENT_CAST_BASE_URL not set; returning mock payload (LOCAL mode).")
            return {"_mock": True, "address": address, "provider": "rentcast"}
        raise RuntimeError("RENT_CAST_BASE_URL is not set")

    # Example: GET {BASE}/v1/estimates/rent?{address=...}
    query = urlencode({"address": address})
    url = f"{RENT_CAST_BASE_URL}/v1/estimates/rent?{query}"
    headers = _get_headers(api_key, header_name_env="RENT_CAST_AUTH_HEADER")

    logger.info(f"[api_clients] GET {url}")
    return _http_get_json(url, headers)
