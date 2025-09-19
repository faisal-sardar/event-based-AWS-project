import os
import json
import logging
from typing import Optional, Dict, Any

import boto3
from shared.stepper import enqueue_next
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import upload_file_to_s3  # uses S3_BUCKET from env
from shared.llm_utils import query_model

# Optional: Markdown → HTML using the 'markdown' package if present
try:
    import markdown  # pip install markdown
except Exception:
    markdown = None

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")

# SQS client for enqueue_next
sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def convert_markdown_to_html(md: str) -> str:
    """Convert markdown to HTML. Falls back to a minimal wrapper if 'markdown' isn't installed."""
    if markdown:
        return markdown.markdown(md, extensions=["extra", "tables", "sane_lists"])
    return f"<html><body><pre>{md}</pre></body></html>"

def _extract_strategy_and_address(record: Dict[str, Any], lg: logging.Logger) -> tuple[Optional[str], Optional[str]]:
    """
    Extract investment strategy and property address from form data.
    """
    payload = record.get("payload", {})
    all_data = {**record, **payload}
    
    # Extract strategy - check multiple possible field names
    strategy_fields = ['strategy', 'investment_strategy', 'loan_strategy', 'property_strategy']
    strategy = None
    
    for field in strategy_fields:
        strategy = all_data.get(field)
        if strategy:
            lg.info(f"[STRATEGY] Found strategy in field '{field}': {strategy}")
            break
    
    # If no explicit strategy, infer from other fields
    if not strategy:
        loan_product = all_data.get('loan_product_type') or all_data.get('loanProduct') or all_data.get('loan_type')
        property_type = all_data.get('property_type') or all_data.get('propertyType')
        intended_use = all_data.get('intended_use') or all_data.get('intendedUse')
        
        # Default strategy inference
        if loan_product == 'DSCR':
            strategy = 'STR'  # Default for DSCR loans
        elif intended_use:
            strategy = intended_use
        elif property_type:
            strategy = f"{property_type} Investment"
        else:
            strategy = 'Investment Property'
        
        lg.info(f"[STRATEGY] Inferred strategy: {strategy} (from loan_product: {loan_product})")
    
    # Extract property address - reuse logic but simplified
    address_fields = [
        'property_address', 'propertyAddress', 'subject_property_address', 
        'subjectPropertyAddress', 'address', 'full_address'
    ]
    
    address = None
    for field in address_fields:
        address = all_data.get(field)
        if address and isinstance(address, str) and len(address.strip()) > 5:
            lg.info(f"[ADDRESS] Found property address in field '{field}': {address}")
            address = address.strip()
            break
    
    if not address:
        lg.error("[ADDRESS] No valid property address found")
        lg.error(f"Available fields: {list(all_data.keys())}")
    
    return strategy, address

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[market-analysis-researcher] No records to process.")
        return

    for record in records:
        lg = None
        try:
            # Extract data from form/payload
            payload_in: Dict[str, Any] = record.get("payload", {}) or {}
            deal_id = record.get("deal_id") or payload_in.get("deal_id")
            
            if not deal_id:
                raise ValueError("Missing 'deal_id' in message.")

            # Per-deal structured logger
            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=LOG_BUCKET)
            lg.info(f"[START] Market analysis for deal {deal_id}")

            # Extract strategy and address from form data
            strategy, address = _extract_strategy_and_address(record, lg)
            
            if not strategy or not address:
                raise ValueError(f"Missing strategy or property address for deal {deal_id}")

            lg.info(f"Analysis Parameters: Strategy={strategy} | Address={address}")

            # Check for comparable data from previous step
            comparable_addresses = payload_in.get("comparable_addresses", [])
            if comparable_addresses:
                lg.info(f"[COMPARABLES] Including {len(comparable_addresses)} comparable properties in analysis")

            # Build comprehensive prompt
            prompt = f"""
You are a real estate investment analyst. Based on the following strategy and location,
provide a comprehensive market analysis for an investor.

Investment Strategy: {strategy}
Subject Property Address: {address}
"""

            if comparable_addresses:
                prompt += f"\nComparable Properties: {', '.join(comparable_addresses)}"

            prompt += """

Please provide analysis covering:

1. **Market Overview**
   - Current market conditions in this area
   - Supply/demand dynamics
   - Price trends and appreciation

2. **Investment Strategy Analysis**
   - Viability for the specified strategy
   - Expected returns and cash flow potential
   - Market saturation and competition

3. **Risk Assessment**
   - Market-specific risks
   - Economic factors affecting performance
   - Regulatory considerations

4. **Recommendations**
   - Investment attractiveness (1-10 scale)
   - Key success factors
   - Timeline considerations

Format the response in clear, well-structured markdown with headers and bullet points.
Keep the analysis concise but comprehensive, suitable for investment decision-making.
""".strip()

            lg.info("Sending market analysis prompt to LLM...")
            markdown_out = query_model(prompt)
            if not markdown_out:
                raise RuntimeError("LLM returned no content for market analysis")

            html_out = convert_markdown_to_html(markdown_out)

            # Save to S3 using new structure - llm_responses folder
            base_prefix = f"deals/{deal_id}/llm_responses"
            md_key = f"{base_prefix}/llm_market_summary.md"
            html_key = f"{base_prefix}/llm_market_summary.html"

            lg.info(f"[S3] Saving market analysis to {base_prefix}/")
            ok_md = upload_file_to_s3(markdown_out, md_key, content_type="text/markdown")
            ok_html = upload_file_to_s3(html_out, html_key, content_type="text/html")

            if not (ok_md and ok_html):
                raise RuntimeError("Failed to upload market analysis artifacts to S3")

            lg.info(f"[S3] Market analysis saved: {md_key}")

            # Hand off to next step (loan_summary) via the orchestrator
            carry_payload = dict(payload_in)  # keep upstream fields
            carry_payload.update({
                "market_analysis_md_key": md_key,
                "market_analysis_html_key": html_key,
                "market_analysis_bucket": S3_BUCKET,
                "strategy": strategy,
                "property_address": address,
                "market_analysis_complete": True
            })

            if not record.get("stop_after_market_research") and not record.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "market_research",  # stepper maps this to "loan_summary"
                        "payload": carry_payload,
                    },
                )
                lg.info(f"[SQS] market_research -> loan_summary queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at market_research; not enqueuing loan_summary.")

        except Exception as e:
            root_logger.exception(f"[ERROR] market-analysis-researcher failed: {e}")
            _flush(root_logger)
            raise
        finally:
            _flush(lg)