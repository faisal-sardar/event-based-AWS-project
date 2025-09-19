import os
import re
import logging
import json
from typing import Optional, Dict, Any, List
from datetime import datetime, date

from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import get_text
from shared.db_utils import insert_into_contact_intake, contact_exists
import boto3
from shared.stepper import enqueue_next

sqs = boto3.client("sqs")  
logger = logging.getLogger()
logger.setLevel(logging.INFO)

S3_BUCKET = os.environ.get("S3_BUCKET", "deal-engine-prod")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

def _flush(lg: logging.Logger):
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def _read_form_data_from_s3(deal_id: str, lg: logging.Logger) -> Optional[Dict[str, Any]]:
    """
    Read form data from S3 where s3-folder-creator saved it.
    """
    form_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
    
    lg.info(f"[S3] Reading form data from s3://{S3_BUCKET}/{form_key}")
    
    try:
        form_data_json = get_text(S3_BUCKET, form_key)
        if not form_data_json:
            lg.error(f"[S3] No form data found at {form_key}")
            return None
            
        form_data = json.loads(form_data_json)
        lg.info(f"[S3] Successfully loaded form data with {len(form_data)} fields")
        return form_data
        
    except Exception as e:
        lg.error(f"[S3] Failed to read form data: {e}")
        return None

def _extract_contacts_from_form(record: Dict[str, Any], lg: logging.Logger) -> List[Dict[str, Any]]:
    """
    Extract contact information from form submission data.
    Handles channel-based contact logic:
    - If channel = borrower: guarantor_info becomes 'borrower' contact
    - Else: guarantor_info becomes 'protected_borrower', broker_info becomes 'broker'
    """
    contacts = []
    payload = record.get("payload", {})
    all_data = {**record, **payload}
    
    # Determine the channel
    channel = all_data.get("channel") or "broker"  # default to broker if not specified
    lg.info(f"[CHANNEL] Processing channel: {channel}")
    
    # Extract contact info objects
    guarantor_info = all_data.get("guarantor_info", {})
    broker_info = all_data.get("broker_info", {})
    
    lg.info(f"[CONTACT_EXTRACTION] Processing form data with {len(all_data)} fields")
    lg.info(f"[CONTACT_DATA] Guarantor info present: {bool(guarantor_info)}")
    lg.info(f"[CONTACT_DATA] Broker info present: {bool(broker_info)}")
    
    if channel.lower() == "borrower":
        # Direct borrower channel - guarantor_info becomes borrower contact
        guarantor_email = guarantor_info.get("email")
        if guarantor_email and EMAIL_RE.match(str(guarantor_email)):
            borrower_contact = {
                'email': guarantor_email,
                'type': 'borrower',
                'first_name': guarantor_info.get("firstName", ""),
                'last_name': guarantor_info.get("lastName", ""),
                'phone_number': guarantor_info.get("phoneNumber", ""),
                'credit_score': guarantor_info.get("creditScore"),
                'net_worth': guarantor_info.get("netWorth"),
                'liquidity': guarantor_info.get("liquidity"),
                'entity_name': guarantor_info.get("entityName"),
                'entity_type': guarantor_info.get("entityType"),
                'citizenship': guarantor_info.get("citizenship"),
                'guarantor_info': guarantor_info,
                'occupation': 'Real Estate Investor',
                'is_primary': True
            }
            contacts.append(borrower_contact)
            lg.info(f"[BORROWER] Found borrower contact: {guarantor_email}")
    else:
        # Broker channel - guarantor_info becomes protected_borrower, broker_info becomes broker
        
        # Process guarantor as protected_borrower
        guarantor_email = guarantor_info.get("email")
        if guarantor_email and EMAIL_RE.match(str(guarantor_email)):
            protected_borrower_contact = {
                'email': guarantor_email,
                'type': 'protected_borrower',
                'first_name': guarantor_info.get("firstName", ""),
                'last_name': guarantor_info.get("lastName", ""),
                'phone_number': guarantor_info.get("phoneNumber", ""),
                'credit_score': guarantor_info.get("creditScore"),
                'net_worth': guarantor_info.get("netWorth"),
                'liquidity': guarantor_info.get("liquidity"),
                'entity_name': guarantor_info.get("entityName"),
                'entity_type': guarantor_info.get("entityType"),
                'citizenship': guarantor_info.get("citizenship"),
                'guarantor_info': guarantor_info,
                'occupation': 'Real Estate Investor',
                'is_primary': False
            }
            contacts.append(protected_borrower_contact)
            lg.info(f"[PROTECTED_BORROWER] Found protected borrower: {guarantor_email}")
        
        # Process broker as broker (primary contact)
        broker_email = broker_info.get("brokerEmail")
        if broker_email and EMAIL_RE.match(str(broker_email)):
            broker_contact = {
                'email': broker_email,
                'type': 'broker',
                'first_name': broker_info.get("brokerFirstName", ""),
                'last_name': broker_info.get("brokerLastName", ""),
                'phone_number': broker_info.get("brokerPhoneNumber", ""),
                'occupation': 'Real Estate Broker',
                'target_comp': broker_info.get("targetComp"),
                'broker_points': broker_info.get("brokerPoints"),
                'broker_info': broker_info,
                'is_primary': True
            }
            contacts.append(broker_contact)
            lg.info(f"[BROKER] Found broker contact: {broker_email}")
    
    if not contacts:
        lg.error(f"[ERROR] No valid contacts found for channel '{channel}'")
        lg.error(f"Guarantor email: {guarantor_info.get('email', 'N/A')}")
        lg.error(f"Broker email: {broker_info.get('brokerEmail', 'N/A')}")
    
    return contacts

def _process_contact(contact: Dict[str, Any], deal_id: str, lg: logging.Logger) -> bool:
    """
    Process a single contact - check if exists, insert/update as needed.
    Returns True if successful, False if failed.
    """
    try:
        email = contact['email']
        contact_type = contact['type']
        
        # Check if contact exists in master table
        exists = contact_exists(email)
        
        if exists:
            lg.info(f"[EXISTS] {contact_type.title()} contact exists: {email}")
            # TODO: Update associated_deals and other relevant fields
            return True
        else:
            # Insert new contact intake record with only supported parameters
            insert_into_contact_intake(
                email=email,
                deal_id=deal_id,
                source='pipeline'
            )
            lg.info(f"[NEW] {contact_type.title()} contact intake recorded: {email}")
            return True
            
    except Exception as e:
        lg.error(f"[ERROR] Failed to process contact {contact.get('email', 'unknown')}: {e}")
        return False

def lambda_handler(event, context):
    log_bucket = os.environ.get("LOG_BUCKET", "quote-engine-logs")

    try:
        records = parse_sqs_event(event)
        if not records:
            if isinstance(event, dict) and "deal_id" in event:
                records = [event]
            else:
                logger.info("[contact-validator] No records to process.")
                return

        for rec in records:
            deal_id = rec.get("deal_id")
            if not deal_id:
                raise ValueError(f"Missing 'deal_id' in message: {rec}")

            lg = setup_s3_logging(context.function_name, deal_id, log_bucket=log_bucket)
            lg.info(f"[START] Validating contacts for deal {deal_id}")

            # Read form data from S3 (where s3-folder-creator saved it)
            form_data = _read_form_data_from_s3(deal_id, lg)
            if not form_data:
                raise ValueError(f"Could not read form data from S3 for deal {deal_id}")

            # Extract all contacts from the form data
            contacts = _extract_contacts_from_form(form_data, lg)
            
            if not contacts:
                raise ValueError(f"No valid email addresses found in deal {deal_id}")

            lg.info(f"[VALIDATION] Processing {len(contacts)} contact(s) for deal {deal_id}")

            # Process each contact
            processed_contacts = []
            for contact in contacts:
                success = _process_contact(contact, deal_id, lg)
                if success:
                    processed_contacts.append(contact)
                else:
                    lg.warning(f"[WARNING] Failed to process contact: {contact.get('email')}")

            if not processed_contacts:
                raise RuntimeError(f"Failed to process any contacts for deal {deal_id}")

            lg.info(f"[SUCCESS] Processed {len(processed_contacts)}/{len(contacts)} contacts")

            # Enqueue next step unless caller asked us to stop here
            if not rec.get("stop_after_contact_validation") and not rec.get("stop_after"):
                carry_payload = dict(rec.get("payload", {}))
                carry_payload.update({
                    "contacts_processed": len(processed_contacts),
                    "primary_contact_email": next((c['email'] for c in processed_contacts if c.get('is_primary')), processed_contacts[0]['email'] if processed_contacts else None),
                    "broker_present": any(c['type'] == 'broker' for c in processed_contacts),
                    "contact_types": [c['type'] for c in processed_contacts]
                })
                
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "contact_validation",  # stepper maps to "property_api"
                        "payload": carry_payload,
                    },
                )
                lg.info(f"[SQS] contact_validation -> property_api queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at contact_validation; not enqueuing property_api.")

            _flush(lg)

    except Exception as e:
        logger.exception(f"[ERROR] contact-validator failed: {e}")
        _flush(logger)
        raise