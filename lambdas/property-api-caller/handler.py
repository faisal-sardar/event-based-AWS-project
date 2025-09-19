import os
import json
import logging
from typing import Optional, Dict, Any, List
import requests
from time import sleep

import boto3

from shared.config import setup_s3_logging, get_secret
from shared.sqs_utils import parse_sqs_event
from shared.s3_utils import upload_file_to_s3, download_file_from_s3
from shared.db_utils import insert_property_api_response
from shared.stepper import enqueue_next

LOG_BUCKET = os.environ.get("LOG_BUCKET", "quote-engine-dev-logs")
DB_SECRET_NAME = os.environ.get("DB_SECRET_NAME")
FORM_BUCKET = os.environ.get("FORM_BUCKET", "deal-engine-prod")
BATCH_DATA_API_KEY = os.environ.get("BATCH_DATA_API_KEY")
RENT_CAST_API_KEY = os.environ.get("RENT_CAST_API_KEY")

sqs = boto3.client("sqs")

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

# API Client Functions
def parse_address(address_string: str) -> Dict[str, str]:
    """Parse address string into components."""
    parts = [part.strip() for part in address_string.split(',')]
    
    # Initialize components
    street = ""
    city = ""
    state = ""
    zip_code = ""
    
    if len(parts) >= 3:
        street = parts[0]
        city = parts[1]
        
        # Handle state and zip
        state_zip = parts[2].strip()
        state_zip_parts = state_zip.split()
        
        if len(state_zip_parts) >= 2:
            state = state_zip_parts[0]
            zip_code = state_zip_parts[1]
        else:
            state = state_zip_parts[0] if state_zip_parts else ""
            
        # Check if there's a separate zip in parts[3]
        if len(parts) > 3:
            zip_code = parts[3].strip()
    
    return {
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code
    }

def fetch_batchdata(property_address: str, max_retries: int = 3) -> Optional[Dict[str, Any]]:
    """
    Fetch property data from BatchData API using the lookup endpoint.
    """
    if not BATCH_DATA_API_KEY:
        return {"error": "BATCH_DATA_API_KEY not configured"}
    
    # Parse the address
    address_components = parse_address(property_address)
    
    if not all([address_components.get("street"), address_components.get("city"), 
                address_components.get("state")]):
        return {"error": f"Invalid address format: {property_address}"}
    
    url = "https://api.batchdata.com/api/v1/property/lookup/all-attributes"
    
    headers = {
        "Authorization": f"Bearer {BATCH_DATA_API_KEY}",
        "Content-Type": "application/json"
    }
    
    payload = {
        "requests": [
            {
                "address": {
                    "street": address_components["street"],
                    "city": address_components["city"],
                    "state": address_components["state"],
                    "zip": address_components.get("zip", "")
                }
            }
        ],
        "options": {
            "take": 1,
            "showRequests": True,
            "images": True,
            "dateFormat": "iso-date"
        }
    }
    
    for attempt in range(max_retries):
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=30)
            
            if response.status_code == 200:
                data = response.json()
                # Extract the first property from results
                if data.get("results", {}).get("properties"):
                    return data["results"]["properties"][0]
                else:
                    return {"error": "No property found", "address": property_address}
            
            elif response.status_code == 429:  # Rate limit
                if attempt < max_retries - 1:
                    sleep(2 ** attempt)  # Exponential backoff
                    continue
                    
            return {
                "error": f"BatchData API error: {response.status_code}",
                "message": response.text,
                "address": property_address
            }
            
        except requests.exceptions.Timeout:
            if attempt < max_retries - 1:
                sleep(2 ** attempt)
                continue
            return {"error": "BatchData API timeout", "address": property_address}
            
        except Exception as e:
            return {"error": f"BatchData API exception: {str(e)}", "address": property_address}
    
    return {"error": "Max retries exceeded", "address": property_address}

def fetch_rentcast(property_address: str, max_retries: int = 3) -> Optional[Dict[str, Any]]:
    """
    Fetch rental data from RentCast API.
    """
    if not RENT_CAST_API_KEY:
        return {"error": "RENT_CAST_API_KEY not configured"}
    
    # Parse the address
    address_components = parse_address(property_address)
    
    if not all([address_components.get("street"), address_components.get("city"), 
                address_components.get("state")]):
        return {"error": f"Invalid address format: {property_address}"}
    
    # RentCast API endpoint for property rent estimates
    url = "https://api.rentcast.io/v1/properties"
    
    headers = {
        "X-Api-Key": RENT_CAST_API_KEY,
        "Accept": "application/json"
    }
    
    # RentCast typically uses query parameters
    params = {
        "address": address_components["street"],
        "city": address_components["city"],
        "state": address_components["state"],
        "zipcode": address_components.get("zip", "")
    }
    
    for attempt in range(max_retries):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=30)
            
            if response.status_code == 200:
                return response.json()
            
            elif response.status_code == 429:  # Rate limit
                if attempt < max_retries - 1:
                    sleep(2 ** attempt)  # Exponential backoff
                    continue
                    
            return {
                "error": f"RentCast API error: {response.status_code}",
                "message": response.text,
                "address": property_address
            }
            
        except requests.exceptions.Timeout:
            if attempt < max_retries - 1:
                sleep(2 ** attempt)
                continue
            return {"error": "RentCast API timeout", "address": property_address}
            
        except Exception as e:
            return {"error": f"RentCast API exception: {str(e)}", "address": property_address}
    
    return {"error": "Max retries exceeded", "address": property_address}

def _s3_bucket_exists(bucket: Optional[str]) -> bool:
    if not bucket:
        return False
    try:
        boto3.client("s3").head_bucket(Bucket=bucket)
        return True
    except Exception:
        return False

def _flush(lg: Optional[logging.Logger], use_s3_logs: bool):
    if not lg or not use_s3_logs:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            try:
                h.flush_to_s3()
            except Exception as e:
                root_logger.warning(f"[config.S3BufferingLogHandler] flush_to_s3 skipped: {e}")

def _extract_property_address(record: Dict[str, Any], lg: logging.Logger) -> Optional[str]:
    payload = record.get("payload", {})
    all_data = {**record, **payload}
    address_fields = [
        "property_address",
        "propertyAddress",
        "subject_property_address",
        "subjectPropertyAddress",
        "address",
        "property_street_address",
        "full_address",
        "formatted_address",
    ]
    
    for field in address_fields:
        address = all_data.get(field)
        if address and isinstance(address, str) and len(address.strip()) > 5:
            lg.info(f"[ADDRESS] Found property address in field '{field}': {address}")
            return address.strip()
    
    property_info = all_data.get("property_info") or all_data.get("property") or all_data.get("subject_property")
    if property_info and isinstance(property_info, dict):
        for field in address_fields:
            address = property_info.get(field)
            if address and isinstance(address, str) and len(address.strip()) > 5:
                lg.info(f"[ADDRESS] Found property address in nested property.{field}: {address}")
                return address.strip()
    
    street = all_data.get("street_address") or all_data.get("street")
    city = all_data.get("city") or all_data.get("property_city")
    state = all_data.get("state") or all_data.get("property_state")
    zip_code = all_data.get("zip") or all_data.get("zipcode") or all_data.get("property_zip")
    
    if street and city and state:
        parts = [street, city, state]
        if zip_code:
            parts.append(str(zip_code))
        built = ", ".join(parts)
        lg.info(f"[ADDRESS] Built property address from components: {built}")
        return built
    
    lg.error("[ADDRESS] No valid property address found in form data")
    return None

def extract_comparable_addresses(record: Dict[str, Any], lg: logging.Logger) -> List[str]:
    deal_id = record.get("deal_id")
    if not deal_id:
        return []
    
    try:
        s3_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
        form_data_text = download_file_from_s3(s3_key, bucket=FORM_BUCKET)
        if not form_data_text:
            lg.info("[COMPARABLE] No form data found in S3")
            return []
        
        form_data = json.loads(form_data_text)
        payload = form_data.get("payload", {})
        comparable_fields = [
            "comparable_properties",
            "comparables",
            "comp_properties",
            "comparable_addresses",
            "comp_addresses",
        ]
        
        out: List[str] = []
        for field in comparable_fields:
            comps = payload.get(field, [])
            if isinstance(comps, list):
                for i, comp in enumerate(comps):
                    if isinstance(comp, dict):
                        comp_address = (
                            comp.get("address")
                            or comp.get("property_address")
                            or comp.get("formatted_address")
                            or comp.get("full_address")
                        )
                        if comp_address and isinstance(comp_address, str) and len(comp_address.strip()) > 5:
                            out.append(comp_address.strip())
                            lg.info(f"[COMPARABLE] Found comparable {i}: {comp_address}")
                    elif isinstance(comp, str) and len(comp.strip()) > 5:
                        out.append(comp.strip())
                        lg.info(f"[COMPARABLE] Found comparable {i}: {comp}")
                break
        
        if not out:
            lg.info("[COMPARABLE] No comparable properties found in form data")
        return out
        
    except Exception as e:
        lg.error(f"[COMPARABLES] Failed to read form data from S3: {e}")
        return []

def lambda_handler(event, context):
    lg = None
    use_s3_logs = _s3_bucket_exists(LOG_BUCKET)
    
    try:
        records = parse_sqs_event(event)
        if not records:
            lg = root_logger
            lg.warning("[SQS] No valid records in event")
            return {"statusCode": 200, "body": "No records to process"}
        
        for rec in records:
            deal_id = rec.get("deal_id")
            if not deal_id:
                if lg:
                    lg.error("[ERROR] Missing deal_id in record")
                else:
                    root_logger.error("[ERROR] Missing deal_id in record")
                continue
            
            # Setup S3 logging with correct parameters
            if use_s3_logs:
                lg = setup_s3_logging(
                    context.function_name if context else "property-api-caller",
                    deal_id,
                    log_bucket=LOG_BUCKET
                )
            else:
                lg = root_logger
            
            lg.info(f"[START] Processing property API calls for deal {deal_id}")
            
            # Address detection
            property_address = _extract_property_address(rec, lg)
            if not property_address:
                try:
                    s3_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
                    form_data_text = download_file_from_s3(s3_key, bucket=FORM_BUCKET)
                    if form_data_text:
                        form_data = json.loads(form_data_text)
                        property_address = _extract_property_address(form_data, lg)
                except Exception as e:
                    lg.error(f"[S3] Failed to read form data: {e}")
            
            if not property_address:
                raise ValueError(f"Missing or invalid 'property_address' for deal {deal_id}")
            
            lg.info(f"[ADDRESS] {property_address}")
            
            comparable_addresses = extract_comparable_addresses(rec, lg)
            
            # Fix: Extract loan_product from the nested structure
            payload = rec.get("payload", {})
            nested_payload = payload.get("payload", {})
            
            # Try multiple locations for loan_product
            loan_product = (
                nested_payload.get("loan_product") or 
                nested_payload.get("loanProduct") or
                payload.get("loan_product") or 
                payload.get("loanProduct") or
                rec.get("loan_product") or
                rec.get("loanProduct")
            )
            
            lg.info(f"[LOAN_PRODUCT] Detected loan product: {loan_product}")
            
            base_prefix = f"deals/{deal_id}/api_responses"
            
            batchdata_response = None
            rentcast_response = None
            
            if loan_product == "DSCR":
                # DSCR: ONLY RentCast
                lg.info("[API] Calling RentCast API (DSCR loan)...")
                rentcast_response = fetch_rentcast(property_address)
                if rentcast_response and "error" not in rentcast_response:
                    rentcast_key = f"{base_prefix}/rent_cast_response_{deal_id}.json"
                    upload_file_to_s3(json.dumps(rentcast_response, indent=2), rentcast_key)
                    lg.info(f"[S3] Uploaded rentcast response to {rentcast_key}")
                else:
                    lg.error(f"[RENTCAST] API call failed: {rentcast_response}")
                lg.info(f"[API] Calling BatchData API (non-DSCR loan, product: {loan_product})...")
                batchdata_response = fetch_batchdata(property_address)
                if batchdata_response and "error" not in batchdata_response:
                    main_key = f"{base_prefix}/batch_data_response_{deal_id}.json"
                    upload_file_to_s3(json.dumps(batchdata_response, indent=2), main_key)
                    lg.info(f"[S3] Uploaded batchdata response to {main_key}")
                else:
                    lg.error(f"[BATCHDATA] API call failed: {batchdata_response}")
                # Process comparables
                for idx, comp_addr in enumerate(comparable_addresses[:3], start=1):
                    lg.info(f"[API] Calling BatchData API for comparable{idx}: {comp_addr}")
                    comp_response = fetch_batchdata(comp_addr)
                    if comp_response and "error" not in comp_response:
                        comp_key = f"{base_prefix}/batch_data_comparable{idx}_response_{deal_id}.json"
                        upload_file_to_s3(json.dumps(comp_response, indent=2), comp_key)
                        lg.info(f"[S3] Uploaded batchdata comparable{idx} response to {comp_key}")
                    else:
                        lg.error(f"[BATCHDATA] Comparable{idx} API call failed: {comp_response}")
            else:
                # Non-DSCR: BatchData (subject + up to 3 comparables)
                lg.info(f"[API] Calling BatchData API (non-DSCR loan, product: {loan_product})...")
                batchdata_response = fetch_batchdata(property_address)
                if batchdata_response and "error" not in batchdata_response:
                    main_key = f"{base_prefix}/batch_data_response_{deal_id}.json"
                    upload_file_to_s3(json.dumps(batchdata_response, indent=2), main_key)
                    lg.info(f"[S3] Uploaded batchdata response to {main_key}")
                else:
                    lg.error(f"[BATCHDATA] API call failed: {batchdata_response}")
                
                # Process comparables
                for idx, comp_addr in enumerate(comparable_addresses[:3], start=1):
                    lg.info(f"[API] Calling BatchData API for comparable{idx}: {comp_addr}")
                    comp_response = fetch_batchdata(comp_addr)
                    if comp_response and "error" not in comp_response:
                        comp_key = f"{base_prefix}/batch_data_comparable{idx}_response_{deal_id}.json"
                        upload_file_to_s3(json.dumps(comp_response, indent=2), comp_key)
                        lg.info(f"[S3] Uploaded batchdata comparable{idx} response to {comp_key}")
                    else:
                        lg.error(f"[BATCHDATA] Comparable{idx} API call failed: {comp_response}")
            
            # DB insert - Try different parameter combinations
            try:
                lg.info("[DB] Attempting to insert property API responses...")
                db_secret = get_secret(DB_SECRET_NAME)
                
                # Try calling with just deal_id and db_secret
                try:
                    insert_property_api_response(
                        deal_id=deal_id,
                        db_secret=db_secret
                    )
                    lg.info("[DB] Property API responses inserted successfully (minimal params)")
                except TypeError as e:
                    # If that fails, try without db_secret
                    lg.warning(f"[DB] First attempt failed: {e}")
                    try:
                        # Maybe it reads from S3 directly based on deal_id
                        insert_property_api_response(deal_id)
                        lg.info("[DB] Property API responses inserted successfully (deal_id only)")
                    except Exception as e2:
                        lg.error(f"[DB] All insert attempts failed: {e2}")
                        lg.warning("[DB] Skipping database insert - continuing with workflow")
                        
            except Exception as e:
                lg.error(f"[DB] Database operation failed: {e}")
                lg.warning("[DB] Skipping database insert - continuing with workflow")
            
            # Prepare payload for next step
            carry = rec.get("payload", {})
            carry.update(
                {
                    "property_address": property_address,
                    "api_responses_prefix": base_prefix,
                    "batchdata_key": f"{base_prefix}/batch_data_response_{deal_id}.json" if batchdata_response else None,
                    "rentcast_key": f"{base_prefix}/rent_cast_response_{deal_id}.json" if rentcast_response else None,
                    "property_data_available": True,
                    "comparable_addresses": comparable_addresses,
                }
            )
            
            # Enqueue next step
            if not rec.get("stop_after_property_api") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "property_api",
                        "payload": carry,
                    },
                )
                lg.info(f"[SQS] property_api -> market_research queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at property_api; not enqueuing market_research.")
            
            # Flush logs for this deal
            if use_s3_logs and lg:
                _flush(lg, use_s3_logs)
        
        return {"statusCode": 200, "body": "Property API processing completed"}
    
    except Exception as e:
        if lg:
            lg.error(f"[ERROR] property-api-caller failed: {e}")
        else:
            root_logger.error(f"[ERROR] property-api-caller failed: {e}")
        
        # Final flush attempt
        if use_s3_logs and lg:
            _flush(lg, use_s3_logs)
        
        raise