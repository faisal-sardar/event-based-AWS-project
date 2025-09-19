import os
import json
import logging
from io import StringIO
from typing import Dict, Any, Optional

import boto3
import pandas as pd

from shared.stepper import enqueue_next
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import upload_file_to_s3  # uses S3_BUCKET from env

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-logs")
S3_BUCKET  = os.environ.get("S3_BUCKET", "deal-engine-prod")

# SQS client for enqueue_next
sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

def _as_float(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return float(default)

def calculate_pricing(inputs: dict) -> dict:
    loan_amount     = _as_float(inputs.get("loan_amount", 0))
    interest_rate   = _as_float(inputs.get("interest_rate", 0))   # annual %
    term_years      = int(inputs.get("term_years", 30))
    monthly_rent    = _as_float(inputs.get("monthly_rent", 0))
    property_taxes  = _as_float(inputs.get("property_taxes", 0))  # annual
    insurance       = _as_float(inputs.get("insurance", 0))       # annual
    closing_costs   = _as_float(inputs.get("closing_costs", 0))

    r = (interest_rate / 100.0) / 12.0
    n = term_years * 12
    if r == 0:
        monthly_payment = loan_amount / n if n else 0.0
    else:
        monthly_payment = loan_amount * r * (1 + r) ** n / ((1 + r) ** n - 1)

    monthly_taxes = property_taxes / 12.0
    monthly_ins   = insurance / 12.0
    total_expenses = monthly_payment + monthly_taxes + monthly_ins

    cash_flow = monthly_rent - total_expenses
    annual_cash_flow = cash_flow * 12.0
    roi = (annual_cash_flow / closing_costs * 100.0) if closing_costs else 0.0

    return {
        "Loan Amount": loan_amount,
        "Interest Rate (%)": interest_rate,
        "Term (Years)": term_years,
        "Monthly Payment": round(monthly_payment, 2),
        "Monthly Taxes": round(monthly_taxes, 2),
        "Monthly Insurance": round(monthly_ins, 2),
        "Monthly Expenses": round(total_expenses, 2),
        "Monthly Rent": monthly_rent,
        "Cash Flow": round(cash_flow, 2),
        "Annual Cash Flow": round(annual_cash_flow, 2),
        "ROI (%)": round(roi, 2),
    }

def lambda_handler(event, context):
    records = parse_sqs_event(event)
    if not records:
        root_logger.info("[pricing-calculator] No records to process.")
        return

    for rec in records:
        lg: Optional[logging.Logger] = None
        try:
            # Allow both shapes:
            # 1) {"deal_id": "...", "inputs": {...}}
            # 2) {"deal_id": "...", "payload": {"inputs": {...}}}
            payload_in: Dict[str, Any] = rec.get("payload", {}) or {}
            deal_id = rec.get("deal_id") or payload_in.get("deal_id")
            inputs  = rec.get("inputs") or payload_in.get("inputs")

            if not deal_id or inputs is None:
                raise ValueError("Missing 'deal_id' or 'inputs' in message.")

            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=LOG_BUCKET,
            )

            lg.info(f"[START] Calculating pricing for deal {deal_id}")

            result = calculate_pricing(inputs)
            df = pd.DataFrame([result])

            # CSV
            csv_buf = StringIO()
            df.to_csv(csv_buf, index=False)

            # Markdown (requires 'tabulate' installed) → fallback to CSV if missing
            try:
                md_output = df.to_markdown(index=False)
            except Exception:
                md_output = df.to_csv(index=False)

            # HTML
            html_output = df.to_html(index=False)

            base_prefix = f"deals/{deal_id}/pricing"
            csv_key  = f"{base_prefix}/pricing.csv"
            md_key   = f"{base_prefix}/pricing.md"
            html_key = f"{base_prefix}/pricing.html"

            ok_csv  = upload_file_to_s3(csv_buf.getvalue(), csv_key,  content_type="text/csv; charset=utf-8")
            ok_md   = upload_file_to_s3(md_output,          md_key,   content_type="text/markdown; charset=utf-8")
            ok_html = upload_file_to_s3(html_output,        html_key, content_type="text/html; charset=utf-8")

            if not (ok_csv and ok_md and ok_html):
                raise RuntimeError("Failed to upload one or more pricing artifacts to S3")

            lg.info(f"[S3] Pricing artifacts uploaded under {base_prefix}/")

            # ---- hand off to next step (quote_generation) via orchestrator ----
            carry = dict(payload_in)
            carry.update({
                "pricing_bucket": S3_BUCKET,
                "pricing_csv_key": csv_key,
                "pricing_md_key": md_key,
                "pricing_html_key": html_key,
                # handy scalar fields for downstream templates
                "pricing": result,
            })

            if not rec.get("stop_after_pricing") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "pricing_calculation",  # stepper maps to "quote_generation"
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] pricing_calculation -> quote_generation queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at pricing_calculation; not enqueuing quote_generation.")

        except Exception as e:
            root_logger.error(f"[ERROR] pricing-calculator failed: {e}", exc_info=True)
            for h in root_logger.handlers:
                if hasattr(h, "flush_to_s3"):
                    h.flush_to_s3()
            raise
        finally:
            if lg:
                for h in lg.handlers:
                    if hasattr(h, "flush_to_s3"):
                        h.flush_to_s3()
