import os
import logging
import time
from typing import Optional, Tuple

try:
    # New SDK
    from openai import OpenAI
    from openai import APIError, RateLimitError, APITimeoutError
except Exception:
    # Fallback types if package is older; errors will raise at runtime if missing
    OpenAI = None
    APIError = Exception
    RateLimitError = Exception
    APITimeoutError = Exception

from shared.config import get_api_key  # uses API_KEYS_SECRET_NAME if set, else env

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_client: Optional[OpenAI] = None

def _get_api_key() -> Optional[str]:
    # Prefer secret bag if configured, else raw env (you asked to keep raw env visible)
    return get_api_key("openai") or os.getenv("OPENAI_API_KEY")

def client() -> OpenAI:
    global _client
    if _client is None:
        api_key = _get_api_key()
        if not api_key:
            raise RuntimeError("[llm_utils] Missing OPENAI_API_KEY")
        if OpenAI is None:
            raise RuntimeError("[llm_utils] OpenAI SDK not available; install 'openai' >= 1.0.0")
        _client = OpenAI(api_key=api_key)
    return _client

def query_model(
    prompt: str,
    model: str = "gpt-4o-mini",
    temperature: float = 0.7,
    max_tokens: int = 300,
    retries: int = 3,
    backoff_seconds: float = 2.0,
) -> Optional[str]:
    """
    Query the OpenAI chat model and return the response text.
    """
    for attempt in range(1, retries + 1):
        try:
            resp = client().chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            text = (resp.choices[0].message.content or "").strip()
            logger.info("[llm_utils] LLM response received.")
            return text
        except (RateLimitError, APITimeoutError) as e:
            logger.warning(f"[llm_utils] Transient LLM error (attempt {attempt}/{retries}): {e}")
        except APIError as e:
            # APIError covers 4xx/5xx in new SDK; non-retryable for most 4xx
            logger.error(f"[llm_utils] OpenAI API error: {e}")
            if getattr(e, "status_code", 500) >= 500 and attempt < retries:
                pass  # retry on 5xx
            else:
                return None
        except Exception as e:
            logger.error(f"[llm_utils] Unexpected LLM error: {e}")
            if attempt >= retries:
                return None
        time.sleep(backoff_seconds * attempt)
    return None

def _markdown_to_html(md: str) -> str:
    """
    Minimal markdown-to-HTML conversion without external deps.
    - Converts headings like '### ' to <h3>
    - Preserves paragraphs and line breaks
    This is intentionally simple; swap with a proper renderer if you add one later.
    """
    lines = md.splitlines()
    html_lines = []
    for line in lines:
        if line.startswith("### "):
            html_lines.append(f"<h3>{line[4:].strip()}</h3>")
        elif line.startswith("## "):
            html_lines.append(f"<h2>{line[3:].strip()}</h2>")
        elif line.startswith("# "):
            html_lines.append(f"<h1>{line[2:].strip()}</h1>")
        else:
            if line.strip() == "":
                html_lines.append("<br>")
            else:
                html_lines.append(f"<p>{line}</p>")
    html = "\n".join(html_lines)
    # Collapse multiple <br>
    html = html.replace("<br>\n<br>", "<br>")
    return html

def summarize_property_data(batchdata: str, rentcast: str, product_type: str) -> Tuple[str, str]:
    """
    Summarizes the property data using a custom prompt for the model.
    Returns (markdown, html).
    """
    prompt = f"""
You are a real-estate underwriting assistant.
Summarize the following property data for product type: {product_type}.

Goals:
- Property value and comps signal
- Rent trends and achievable rent (LTR/STR if applicable)
- Neighborhood/location notes (schools, transit, demand)
- Red flags and data caveats
- A short bullet list of next steps

Respond in concise, readable **markdown** with headings and bullet points.

BatchData (JSON/text):
{batchdata}

RentCast (JSON/text):
{rentcast}
""".strip()

    logger.info(f"[llm_utils] Generating property data summary for product_type={product_type}")
    md = query_model(prompt)
    if not md:
        logger.error("[llm_utils] Failed to get summary from LLM.")
        return "", ""

    # Ensure there's a header to help downstream renderers
    if not md.lstrip().startswith("#"):
        md = f"### Property Data Summary ({product_type})\n\n{md}"

    html = _markdown_to_html(md)
    return md, html
