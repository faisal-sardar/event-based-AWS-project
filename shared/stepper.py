# shared/stepper.py
import os
from shared.sqs_utils import send_message_to_sqs

# PIPELINE = [
#     "folder_creation","contact_validation","property_api","market_research",
#     "loan_summary","property_summary","eligibility_analysis","pricing_calculation",
#     "quote_generation","pdf_prefill","document_conversion","action_item","email_draft",
# ]

PIPELINE = [
    "folder_creation","contact_validation","property_api","property_summary",
    "market_research","eligibility_analysis","pricing_calculation","loan_summary",
    "pdf_prefill","document_conversion","quote_generation","email_draft","action_item",
]

NEXT = {PIPELINE[i]: PIPELINE[i+1] for i in range(len(PIPELINE)-1)}

def enqueue_next(sqs_client, body):
    current = body["current_step"]
    nxt = NEXT.get(current)
    if not nxt:
        return False, None  # last step or unknown
    msg = {
        "deal_id": body["deal_id"],
        "current_step": nxt,
        "payload": body.get("payload", {}),
    }
    return send_message_to_sqs(sqs_client, os.environ["DEAL_PROCESSING_QUEUE_URL"], msg)
