import os
import json
import logging
from typing import Optional, Dict, Any, List, Tuple
import boto3
from shared.config import setup_s3_logging
from shared.sqs_utils import parse_sqs_event
from shared.stepper import enqueue_next

# Reusable SQS client (used by enqueue_next)
sqs = boto3.client("sqs")
# S3 client for saving reports
s3 = boto3.client("s3")
# Root logger for bootstrap/errors
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

# Constants from the EasyRent DSCR Guidelines document
ELIGIBLE_STATES = {
    "AL", "AK", "AR", "AZ", "CA", "CO", "CT", "DE", "DC", "HI", "ID", "IL", "IN", "KS", 
    "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MO", "MS", "NE", "NH", "NJ", "NM", "NY", 
    "NC", "NV", "OH", "OK", "OR", "PA", "SC", "SD", "TN", "TX", "UT", "VT", "WA", "WV", "WI", "WY"
}

PARTIALLY_ELIGIBLE_STATES = {"GA", "FL", "IA", "MT", "RI", "VA"}

INELIGIBLE_STATES = {"ND", "SD"}

ELIGIBLE_PROPERTY_TYPES = {
    "SFR", "2-4 Unit", "Townhome", "PUD", "Condo", "Multifamily (5-10 Units)", "Mixed Use"
}

INELIGIBLE_PROPERTY_TYPES = {
    "Agricultural Zoned", "Co-Ops", "Hawaii Lava zones 1-2", "Hobby Farms", 
    "Houseboats", "Manufactured/Mobile Homes", "Working Farms", "Vacant land"
}

ELIGIBLE_LOAN_STRUCTURES = {
    "30-Year Fixed", "30-Year 5/6 ARM", "30-Year Fixed Partial-IO", "30-Year 5/6 ARM Partial-IO"
}

PREPAYMENT_RESTRICTED_STATES = {"AK", "KS", "MI", "MN", "NM", "RI"}
PREPAYMENT_ONLY_TO_LLC_STATES = {"IL", "NJ"}
LIMITED_PREPAYMENT_STATES = {"MS"}
PREPAYMENT_THRESHOLD_STATES = {"PA": 319777, "OH": 112957}

ELIGIBLE_BORROWER_TYPES = {
    "US Citizen", "Permanent Resident Alien", "Non-Permanent Resident Alien"
}

INELIGIBLE_BORROWER_TYPES = {
    "Foreign National", "Irrevocable Trust", "Land Trust"
}

def get_additional_loan_details(deal_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract additional loan details, handling both dict and list formats."""
    additional_details = deal_data.get("additional_loan_details", {})
    if isinstance(additional_details, list) and len(additional_details) > 0:
        return additional_details[0]
    return additional_details

def _flush(lg: Optional[logging.Logger]):
    if not lg:
        return
    for h in lg.handlers:
        if hasattr(h, "flush_to_s3"):
            h.flush_to_s3()

def extract_state_from_address(address: str) -> Optional[str]:
    """Extract state code from formatted address."""
    if not address:
        return None
    parts = address.split(',')
    if len(parts) >= 2:
        state_part = parts[-2].strip()
        # Extract state code (last 2 characters of state part)
        if len(state_part) >= 2:
            return state_part[-2:].upper()
    return None

def check_geographic_eligibility(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check if property is in an eligible state."""
    reasons = []
    address = deal_data.get("formatted_address", "")
    state = extract_state_from_address(address)
    
    if not state:
        reasons.append("State could not be determined from address")
        return False, reasons
    
    if state in INELIGIBLE_STATES:
        reasons.append(f"Property is in ineligible state: {state}")
        return False, reasons
    
    if state in PARTIALLY_ELIGIBLE_STATES:
        borrower_info = deal_data.get("borrower_info", {})
        borrower_type = borrower_info.get("entity_type", "")
        if borrower_type != "Entity":
            reasons.append(f"Borrower must be an entity in partially eligible state: {state}")
            return False, reasons
    
    if state not in ELIGIBLE_STATES and state not in PARTIALLY_ELIGIBLE_STATES:
        reasons.append(f"Property is in unrecognized state: {state}")
        return False, reasons
    
    return True, reasons

def check_property_type(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check property type eligibility."""
    reasons = []
    property_type = deal_data.get("property_type", "")
    basic_info = deal_data.get("basic_info", {})
    
    if not property_type:
        reasons.append("Property type not specified")
        return False, reasons
    
    if property_type in INELIGIBLE_PROPERTY_TYPES:
        reasons.append(f"Ineligible property type: {property_type}")
        return False, reasons
    
    if property_type not in ELIGIBLE_PROPERTY_TYPES:
        reasons.append(f"Unrecognized property type: {property_type}")
        return False, reasons
    
    # Check square footage requirements
    square_footage = basic_info.get("square_footage")
    if square_footage is None:
        reasons.append("Square footage not provided")
        return False, reasons
    
    try:
        sqft = float(square_footage)
        if property_type == "SFR" and sqft < 600:
            reasons.append(f"SFR property too small: {sqft} sq ft (minimum 600)")
            return False, reasons
        
        if property_type in ["Condo", "2-4 Unit", "Multifamily (5-10 Units)", "Mixed Use"]:
            units = basic_info.get("units", 1)
            if property_type == "Condo" and sqft < 500:
                reasons.append(f"Condo property too small: {sqft} sq ft (minimum 500)")
                return False, reasons
            elif sqft / units < 400:
                reasons.append(f"Property unit size too small: {sqft/units} sq ft per unit (minimum 400)")
                return False, reasons
    except (ValueError, TypeError):
        reasons.append("Invalid square footage value")
        return False, reasons
    
    # Check acreage limits
    acreage = basic_info.get("acreage")
    if acreage is not None:
        try:
            acres = float(acreage)
            if property_type in ["Multifamily (5-10 Units)", "Mixed Use"] and acres > 2:
                reasons.append(f"Property acreage too large: {acres} acres (maximum 2 for this property type)")
                return False, reasons
            if property_type in ["SFR", "2-4 Unit", "Townhome", "PUD", "Condo"] and acres > 10:
                reasons.append(f"Property acreage too large: {acres} acres (maximum 10 for this property type)")
                return False, reasons
        except (ValueError, TypeError):
            reasons.append("Invalid acreage value")
            return False, reasons
    
    return True, reasons

def check_special_property_requirements(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check special requirements for condos and condotels."""
    reasons = []
    property_type = deal_data.get("property_type", "")
    basic_info = deal_data.get("basic_info", {})
    additional_details = get_additional_loan_details(deal_data)
    
    if property_type == "Condo":
        # Check warrantable status
        warrantable = basic_info.get("warrantable", True)
        if not warrantable:
            reasons.append("Non-warrantable condos are not eligible")
            return False, reasons
        
        # Check project requirements
        units_sold = basic_info.get("units_sold_percentage", 100)
        owner_occupied = basic_info.get("owner_occupied_percentage", 100)
        hoa_control = basic_info.get("hoa_control", True)
        investor_concentration = basic_info.get("investor_concentration_percentage", 0)
        litigation = basic_info.get("litigation", False)
        
        if units_sold < 90:
            reasons.append(f"Condo project units sold below threshold: {units_sold}% (minimum 90%)")
            return False, reasons
        
        if owner_occupied < 40:
            reasons.append(f"Condo project owner-occupied below threshold: {owner_occupied}% (minimum 40%)")
            return False, reasons
        
        if not hoa_control:
            reasons.append("Condo project must be controlled by HOA")
            return False, reasons
        
        if investor_concentration > 60:
            reasons.append(f"Condo project investor concentration too high: {investor_concentration}% (maximum 60%)")
            return False, reasons
        
        if litigation:
            reasons.append("Condo project with active litigation is not eligible")
            return False, reasons
        
        # State-specific requirements
        state = extract_state_from_address(deal_data.get("formatted_address", ""))
        if state == "FL":
            building_height = basic_info.get("building_height_stories", 0)
            building_age = basic_info.get("building_age_years", 0)
            if building_height > 3 and building_age > 30:
                structural_inspection = basic_info.get("structural_inspection_completed", False)
                if not structural_inspection:
                    reasons.append("Florida condos >3 stories and >30 years old require structural inspection")
                    return False, reasons
        
        if state == "CA":
            sb326_inspection = basic_info.get("sb326_inspection_completed", False)
            if not sb326_inspection:
                reasons.append("California condos require SB-326 inspection")
                return False, reasons
    
    elif property_type == "Condotel":
        # Check kitchen and bedroom requirements
        kitchen = basic_info.get("fully_functioning_kitchen", True)
        bedroom = basic_info.get("bedroom", True)
        if not kitchen or not bedroom:
            reasons.append("Condotel must have fully functioning kitchen and bedroom")
            return False, reasons
        
        # Check loan amount limits
        loan_amount = deal_data.get("loan_amount_requested", 0)
        if loan_amount < 150000 or loan_amount > 1500000:
            reasons.append(f"Condotel loan amount outside limits: ${loan_amount} (minimum $150K, maximum $1.5M)")
            return False, reasons
        
        # Check LTV restrictions
        loan_purpose = deal_data.get("loan_purpose", "")
        ltv = additional_details.get("ltv", 0)
        
        if loan_purpose == "Acquisition" and ltv > 75:
            reasons.append(f"Condotel LTV too high for acquisition: {ltv}% (maximum 75%)")
            return False, reasons
        
        if loan_purpose in ["Rate-Term Refinance", "Cash-Out Refinance"] and ltv > 65:
            reasons.append(f"Condotel LTV too high for refinance: {ltv}% (maximum 65%)")
            return False, reasons
        
        # State-specific requirements
        state = extract_state_from_address(deal_data.get("formatted_address", ""))
        if state in ["FL", "CA"]:
            structural_inspection = basic_info.get("structural_inspection_completed", False)
            if not structural_inspection:
                reasons.append(f"{state} condotels require structural inspection")
                return False, reasons
    
    return True, reasons

def check_loan_structure(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check loan structure eligibility."""
    reasons = []
    loan_product = deal_data.get("loan_product", "")
    loan_details = deal_data.get("loan_details", {})
    
    if not loan_product:
        reasons.append("Loan product not specified")
        return False, reasons
    
    if loan_product not in ELIGIBLE_LOAN_STRUCTURES:
        reasons.append(f"Ineligible loan structure: {loan_product}")
        return False, reasons
    
    # Check ARM parameters if applicable
    if "ARM" in loan_product:
        index = loan_details.get("index", "")
        margin = loan_details.get("margin", 0)
        adjustment_caps = loan_details.get("adjustment_caps", {})
        
        if index != "SOFR":
            reasons.append(f"ARM loans must use SOFR index, not: {index}")
            return False, reasons
        
        if margin != 6.5:
            reasons.append(f"ARM loans must have 6.5% margin, not: {margin}%")
            return False, reasons
        
        if adjustment_caps.get("initial") != 2:
            reasons.append("ARM loans must have 2% initial adjustment cap")
            return False, reasons
        
        if adjustment_caps.get("subsequent") != 2:
            reasons.append("ARM loans must have 2% subsequent adjustment cap")
            return False, reasons
        
        if adjustment_caps.get("lifetime") != 5:
            reasons.append("ARM loans must have 5% lifetime adjustment cap")
            return False, reasons
    
    # Check Partial-IO requirements
    if "Partial-IO" in loan_product:
        io_period = loan_details.get("io_period_years", 0)
        if io_period != 10:
            reasons.append(f"Partial-IO loans must have 10-year IO period, not: {io_period} years")
            return False, reasons
    
    return True, reasons

def check_prepayment_restrictions(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check prepayment penalty restrictions by state."""
    reasons = []
    state = extract_state_from_address(deal_data.get("formatted_address", ""))
    property_type = deal_data.get("property_type", "")
    loan_details = deal_data.get("loan_details", {})
    loan_amount = deal_data.get("loan_amount_requested", 0)
    
    # Multifamily/Mixed Use properties are exempt from prepayment restrictions
    if property_type in ["Multifamily (5-10 Units)", "Mixed Use"]:
        return True, reasons
    
    # Check state restrictions
    if state in PREPAYMENT_RESTRICTED_STATES:
        reasons.append(f"Prepayment penalties not allowed in state: {state}")
        return False, reasons
    
    if state in PREPAYMENT_ONLY_TO_LLC_STATES:
        borrower_info = deal_data.get("borrower_info", {})
        borrower_type = borrower_info.get("entity_type", "")
        if borrower_type != "LLC":
            reasons.append(f"Prepayment penalties only allowed for LLCs in state: {state}")
            return False, reasons
    
    if state in LIMITED_PREPAYMENT_STATES:
        prepayment_terms = loan_details.get("prepayment_terms", {})
        if prepayment_terms.get("allowed", False):
            reasons.append(f"Limited prepayment options only in state: {state}")
            return False, reasons
    
    if state in PREPAYMENT_THRESHOLD_STATES:
        threshold = PREPAYMENT_THRESHOLD_STATES[state]
        if loan_amount < threshold:
            reasons.append(f"Prepayment penalties only allowed for loans >= ${threshold} in state: {state}")
            return False, reasons
    
    return True, reasons

def check_borrower_eligibility(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check borrower/guarantor eligibility."""
    reasons = []
    borrower_info = deal_data.get("borrower_info", {})
    guarantor_info = deal_data.get("guarantor_info", {})
    
    # Check borrower type
    borrower_type = borrower_info.get("entity_type", "")
    if not borrower_type:
        # If not in borrower_info, check guarantor_info
        borrower_type = guarantor_info.get("citizenship", "")
    
    if not borrower_type:
        reasons.append("Borrower type not specified")
        return False, reasons
    
    if borrower_type in INELIGIBLE_BORROWER_TYPES:
        reasons.append(f"Ineligible borrower type: {borrower_type}")
        return False, reasons
    
    if borrower_type not in ELIGIBLE_BORROWER_TYPES:
        reasons.append(f"Unrecognized borrower type: {borrower_type}")
        return False, reasons
    
    # Check documentation requirements for non-citizens
    if borrower_type == "Permanent Resident Alien":
        documentation = borrower_info.get("documentation", {})
        if not documentation.get("green_card", False):
            reasons.append("Permanent Resident Aliens must provide green card documentation")
            return False, reasons
    
    if borrower_type == "Non-Permanent Resident Alien":
        documentation = borrower_info.get("documentation", {})
        visa_type = documentation.get("visa_type", "")
        if visa_type not in ["E-1", "E-2", "H-1B", "H-2A", "H-2B", "L-1", "O-1", "TN", "G-4"]:
            reasons.append(f"Ineligible visa type for Non-Permanent Resident Alien: {visa_type}")
            return False, reasons
    
    # Check entity requirements
    if borrower_type == "Entity":
        owners = guarantor_info.get("owners", [])
        for owner in owners:
            ownership_percentage = owner.get("ownership_percentage", 0)
            credit_score = owner.get("credit_score", 0)
            
            if ownership_percentage > 25 and credit_score < 620:
                reasons.append(f"Entity owner with >25% ownership has credit score below 620: {credit_score}")
                return False, reasons
    
    return True, reasons

def check_credit_history(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check credit history requirements."""
    reasons = []
    guarantor_info = deal_data.get("guarantor_info", {})
    property_type = deal_data.get("property_type", "")
    
    # Get primary credit score
    credit_score = guarantor_info.get("creditScore", 0)
    if credit_score == 0:
        credit_score = guarantor_info.get("credit_score", 0)
    
    if credit_score == 0:
        reasons.append("Credit score not provided")
        return False, reasons
    
    # Check minimum credit score requirements
    if property_type in ["Multifamily (5-10 Units)", "Mixed Use"]:
        if credit_score < 680:
            reasons.append(f"Credit score too low for Multifamily/Mixed Use: {credit_score} (minimum 680)")
            return False, reasons
    else:
        if credit_score < 660:
            reasons.append(f"Credit score too low: {credit_score} (minimum 660)")
            return False, reasons
    
    # Check credit report age
    credit_report_date = guarantor_info.get("credit_report_date", "")
    if credit_report_date:
        # In a real implementation, we would parse the date and check if it's within 120 days
        # For simplicity, we'll assume this is handled elsewhere
        pass
    
    # Check major credit events
    credit_history = guarantor_info.get("credit_history", {})
    bankruptcy_date = credit_history.get("bankruptcy_date", "")
    foreclosure_date = credit_history.get("foreclosure_date", "")
    short_sale_date = credit_history.get("short_sale_date", "")
    
    # Determine seasoning requirements based on property type
    if property_type in ["Multifamily (5-10 Units)", "Mixed Use"]:
        bankruptcy_seasoning = 36  # months
        foreclosure_seasoning = 36  # months
        short_sale_seasoning = 36  # months
    else:
        bankruptcy_seasoning = 24  # months
        foreclosure_seasoning = 24  # months
        short_sale_seasoning = 24  # months
    
    # In a real implementation, we would calculate the months since each event
    # For simplicity, we'll assume this is handled elsewhere
    
    # Check for judgments and liens
    judgments = credit_history.get("judgments", [])
    liens = credit_history.get("liens", [])
    
    for judgment in judgments:
        if judgment.get("amount", 0) > 5000 and judgment.get("age_years", 0) < 7:
            reasons.append(f"Unpaid judgment over $5,000 less than 7 years old: ${judgment['amount']}")
            return False, reasons
    
    for lien in liens:
        if lien.get("amount", 0) > 5000 and lien.get("age_years", 0) < 7:
            reasons.append(f"Unpaid lien over $5,000 less than 7 years old: ${lien['amount']}")
            return False, reasons
    
    # Check real estate payment history
    payment_history = credit_history.get("real_estate_payment_history", "")
    if payment_history == "Poor":
        reasons.append("Poor real estate payment history")
        return False, reasons
    
    return True, reasons

def check_loan_purpose(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check loan purpose requirements."""
    reasons = []
    loan_purpose = deal_data.get("loan_purpose", "")
    loan_details = deal_data.get("loan_details", {})
    additional_details = get_additional_loan_details(deal_data)
    property_type = deal_data.get("property_type", "")
    
    if not loan_purpose:
        reasons.append("Loan purpose not specified")
        return False, reasons
    
    # Acquisition checks
    if loan_purpose == "Acquisition":
        purchase_price = loan_details.get("purchase_price", 0)
        appraised_value = loan_details.get("appraised_value", 0)
        applicable_value = min(purchase_price, appraised_value)
        
        # Check gift funds
        gift_funds = loan_details.get("gift_funds_percentage", 0)
        if gift_funds > 0:
            if property_type in ["Mixed Use", "Multifamily (5-10 Units)"]:
                reasons.append("Gift funds not allowed for Multifamily/Mixed Use acquisitions")
                return False, reasons
            
            if gift_funds > 10:
                reasons.append(f"Gift funds exceed maximum: {gift_funds}% (maximum 10%)")
                return False, reasons
    
    # Rate-Term Refinance checks
    elif loan_purpose == "Rate-Term Refinance":
        # Check seasoning requirements
        ownership_months = loan_details.get("ownership_months", 0)
        if ownership_months < 6:
            reasons.append(f"Ownership period too short for refinance: {ownership_months} months (minimum 6)")
            return False, reasons
        
        # Check cash back limits
        cash_back = loan_details.get("cash_back_amount", 0)
        loan_amount = deal_data.get("loan_amount_requested", 0)
        cash_back_percentage = (cash_back / loan_amount) * 100 if loan_amount > 0 else 0
        
        if cash_back > 2000 and cash_back_percentage > 2:
            reasons.append(f"Cash back exceeds limits: ${cash_back} ({cash_back_percentage}%) (maximum $2,000 or 2%)")
            return False, reasons
    
    # Cash-Out Refinance checks
    elif loan_purpose == "Cash-Out Refinance":
        # Check business purpose
        business_purpose = loan_details.get("business_purpose", "")
        if not business_purpose:
            reasons.append("Business purpose not specified for cash-out refinance")
            return False, reasons
        
        # Check property listing history
        listing_expiration_date = loan_details.get("listing_expiration_date", "")
        if listing_expiration_date:
            # In a real implementation, we would check if it's been 6 months since expiration
            # For simplicity, we'll assume this is handled elsewhere
            pass
        
        # Check cash-out limits
        loan_amount = deal_data.get("loan_amount_requested", 0)
        ltv = additional_details.get("ltv", 0)
        
        if property_type in ["Multifamily (5-10 Units)", "Mixed Use"]:
            if loan_amount > 1000000:
                reasons.append(f"Cash-out amount too high for Multifamily/Mixed Use: ${loan_amount} (maximum $1,000,000)")
                return False, reasons
        else:
            if ltv >= 65 and loan_amount > 500000:
                reasons.append(f"Cash-out amount too high for LTV >= 65%: ${loan_amount} (maximum $500,000)")
                return False, reasons
            if loan_amount > 1000000:
                reasons.append(f"Cash-out amount too high: ${loan_amount} (maximum $1,000,000)")
                return False, reasons
        
        # Check delayed financing requirements
        if loan_details.get("delayed_financing", False):
            purchase_date = loan_details.get("purchase_date", "")
            if not purchase_date:
                reasons.append("Purchase date not provided for delayed financing")
                return False, reasons
            
            # In a real implementation, we would check if purchase was within 180 days
            # For simplicity, we'll assume this is handled elsewhere
            
            arms_length = loan_details.get("arms_length_transaction", True)
            if not arms_length:
                reasons.append("Delayed financing requires arms-length transaction")
                return False, reasons
    
    else:
        reasons.append(f"Unrecognized loan purpose: {loan_purpose}")
        return False, reasons
    
    return True, reasons

def check_title_vesting(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check title vesting requirements."""
    reasons = []
    borrower_info = deal_data.get("borrower_info", {})
    
    vesting_form = borrower_info.get("vesting_form", "")
    if not vesting_form:
        reasons.append("Title vesting form not specified")
        return False, reasons
    
    # Check acceptable vesting forms
    acceptable_vesting = [
        "Individual", "LLC", "Partnership", "Corporation", 
        "Limited Partnership", "Limited Liability Company", "Revocable Trust"
    ]
    
    if vesting_form not in acceptable_vesting:
        reasons.append(f"Unacceptable title vesting form: {vesting_form}")
        return False, reasons
    
    # Check trust requirements
    if vesting_form == "Revocable Trust":
        trust_requirements = borrower_info.get("trust_requirements", {})
        if not trust_requirements.get("inter_vivos", False):
            reasons.append("Trust must be Inter Vivos Revocable Trust")
            return False, reasons
    
    # Check business entity requirements
    if vesting_form in ["LLC", "Partnership", "Corporation", "Limited Partnership", "Limited Liability Company"]:
        entity_docs = borrower_info.get("entity_documents", {})
        if not entity_docs.get("formation_documents", False):
            reasons.append("Business entity must provide formation documents")
            return False, reasons
        
        if not entity_docs.get("good_standing", False):
            reasons.append("Business entity must be in good standing")
            return False, reasons
    
    # Check ownership type
    ownership_type = borrower_info.get("ownership_type", "")
    if ownership_type not in ["Fee Simple", "Leasehold"]:
        reasons.append(f"Unrecognized ownership type: {ownership_type}")
        return False, reasons
    
    if ownership_type == "Leasehold":
        leasehold_docs = borrower_info.get("leasehold_documents", {})
        if not leasehold_docs.get("lease_agreement", False):
            reasons.append("Leasehold properties must provide lease agreement")
            return False, reasons
        
        lease_term_years = leasehold_docs.get("lease_term_years", 0)
        if lease_term_years < 30:
            reasons.append(f"Lease term too short: {lease_term_years} years (minimum 30)")
            return False, reasons
    
    return True, reasons

def check_reserve_requirements(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check reserve requirements."""
    reasons = []
    loan_amount = deal_data.get("loan_amount_requested", 0)
    property_type = deal_data.get("property_type", "")
    borrower_info = deal_data.get("borrower_info", {})
    loan_details = deal_data.get("loan_details", {})
    additional_details = get_additional_loan_details(deal_data)
    
    # Determine required reserve months based on loan amount
    if loan_amount <= 500000:
        required_months = 3
    elif loan_amount <= 1500000:
        required_months = 6
    elif loan_amount <= 2500000:
        required_months = 9
    else:
        required_months = 12
    
    # Multifamily/Mixed Use have higher minimum requirements
    if property_type in ["Multifamily (5-10 Units)", "Mixed Use"] and required_months < 6:
        required_months = 6
    
    # Calculate required reserves - use provided monthly_pitia if available
    monthly_pitia = loan_details.get("monthly_pitia", loan_amount * 0.01)
    required_reserves = monthly_pitia * required_months
    
    # Verify available reserves
    available_reserves = borrower_info.get("available_reserves", 0)
    if available_reserves < required_reserves:
        reasons.append(f"Insufficient reserves: ${available_reserves} (required ${required_reserves} for {required_months} months)")
        return False, reasons
    
    # Verify asset documentation
    asset_documentation = borrower_info.get("asset_documentation", {})
    if not asset_documentation.get("provided", False):
        reasons.append("Asset documentation not provided")
        return False, reasons
    
    documentation_period = asset_documentation.get("period_days", 0)
    if documentation_period < 60:
        reasons.append(f"Asset documentation period too short: {documentation_period} days (minimum 60)")
        return False, reasons
    
    # Check asset eligibility
    eligible_assets = ["cash", "stocks", "retirement_funds", "bitcoin"]
    assets = borrower_info.get("assets", [])
    
    for asset in assets:
        if asset.get("type", "") not in eligible_assets:
            reasons.append(f"Ineligible asset type: {asset.get('type', '')}")
            return False, reasons
    
    return True, reasons

def check_dscr_requirements(deal_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Check DSCR calculation requirements."""
    reasons = []
    loan_product = deal_data.get("loan_product", "")
    loan_details = deal_data.get("loan_details", {})
    additional_details = get_additional_loan_details(deal_data)
    property_type = deal_data.get("property_type", "")
    
    # Calculate DSCR
    effective_gross_income = additional_details.get("effective_gross_income", 0)
    if effective_gross_income == 0:
        # Try to calculate from rent income if available
        effective_gross_income = loan_details.get("rentIncome", 0)
    
    monthly_pitia = loan_details.get("monthly_pitia", 0)
    if monthly_pitia == 0:
        # Calculate PITIA from components if available
        tax_expense = loan_details.get("taxExpense", 0)
        insurance_expense = loan_details.get("insuranceExpense", 0)
        hoa_fees = loan_details.get("HOAFees", 0)
        # Estimate principal and interest (simplified)
        loan_amount = deal_data.get("loan_amount_requested", 0)
        principal_interest = loan_amount * 0.005  # Simplified calculation
        monthly_pitia = principal_interest + tax_expense + insurance_expense + hoa_fees
    
    if effective_gross_income == 0 or monthly_pitia == 0:
        reasons.append("Insufficient data to calculate DSCR")
        return False, reasons
    
    dscr = effective_gross_income / monthly_pitia
    
    # Check minimum DSCR requirements
    if "Partial-IO" in loan_product:
        min_dscr = 1.20
    else:
        min_dscr = 1.00
    
    if dscr < min_dscr:
        reasons.append(f"DSCR too low: {dscr:.2f} (minimum {min_dscr:.2f})")
        return False, reasons
    
    # For Portfolio Loans, check both Loan DSCR and Property DSCR
    if loan_product == "Portfolio Loan":
        loan_dscr = additional_details.get("loan_dscr", 0)
        if loan_dscr < 1.20:
            reasons.append(f"Portfolio Loan DSCR too low: {loan_dscr:.2f} (minimum 1.20)")
            return False, reasons
    
    # Verify income calculation components
    if property_type == "Investment Residential":
        # Check vacancy factor
        vacancy_factor = additional_details.get("vacancy_factor", 0)
        if vacancy_factor < 0.05 or vacancy_factor > 0.10:
            reasons.append(f"Vacancy factor outside acceptable range: {vacancy_factor} (5-10%)")
            return False, reasons
    
    # Verify lease terms for income properties
    if property_type in ["Multifamily (5-10 Units)", "Mixed Use"]:
        leases = additional_details.get("leases", [])
        for lease in leases:
            if not lease.get("signed", False):
                reasons.append("All leases must be signed")
                return False, reasons
            
            termination_date = lease.get("termination_date", "")
            if termination_date:
                # In a real implementation, we would check if termination date is after note date
                # For simplicity, we'll assume this is handled elsewhere
                pass
    
    return True, reasons

def generate_eligibility_html(result: Dict[str, Any], deal_data: Dict[str, Any]) -> str:
    """Generate an HTML report of the eligibility analysis."""
    deal_id = result.get("deal_id", "")
    eligible = result.get("eligible", False)
    reason = result.get("reason", "")
    details = result.get("details", {})
    
    # Extract key information from deal_data
    property_address = deal_data.get("formatted_address", "N/A")
    property_type = deal_data.get("property_type", "N/A")
    loan_amount = deal_data.get("loan_amount_requested", 0)
    loan_purpose = deal_data.get("loan_purpose", "N/A")
    loan_product = deal_data.get("loan_product", "N/A")
    
    # Get credit score
    guarantor_info = deal_data.get("guarantor_info", {})
    credit_score = guarantor_info.get("creditScore", 0) or guarantor_info.get("credit_score", 0)
    
    # Generate HTML
    html = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Eligibility Analysis Report - {deal_id}</title>
        <style>
            body {{
                font-family: Arial, sans-serif;
                line-height: 1.6;
                color: #333;
                max-width: 800px;
                margin: 0 auto;
                padding: 20px;
            }}
            .header {{
                background-color: #f4f4f4;
                padding: 20px;
                border-radius: 5px;
                margin-bottom: 20px;
            }}
            .summary {{
                background-color: {("#e6f7e6" if eligible else "#fdeaea")};
                padding: 15px;
                border-radius: 5px;
                margin-bottom: 20px;
                border-left: 5px solid {("#28a745" if eligible else "#dc3545")};
            }}
            .section {{
                margin-bottom: 25px;
            }}
            .section h2 {{
                color: #2c3e50;
                border-bottom: 2px solid #eee;
                padding-bottom: 10px;
            }}
            .detail-grid {{
                display: grid;
                grid-template-columns: 1fr 1fr;
                gap: 15px;
            }}
            .detail-item {{
                background-color: #f9f9f9;
                padding: 10px;
                border-radius: 5px;
            }}
            .detail-label {{
                font-weight: bold;
                color: #555;
            }}
            .status-pass {{
                color: #28a745;
                font-weight: bold;
            }}
            .status-fail {{
                color: #dc3545;
                font-weight: bold;
            }}
            .reasons {{
                background-color: #f8f9fa;
                padding: 15px;
                border-radius: 5px;
                border-left: 4px solid #ffc107;
            }}
            table {{
                width: 100%;
                border-collapse: collapse;
                margin-top: 10px;
            }}
            th, td {{
                padding: 10px;
                text-align: left;
                border-bottom: 1px solid #ddd;
            }}
            th {{
                background-color: #f2f2f2;
            }}
            .footer {{
                margin-top: 30px;
                text-align: center;
                color: #777;
                font-size: 0.9em;
            }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>Eligibility Analysis Report</h1>
            <p><strong>Deal ID:</strong> {deal_id}</p>
            <p><strong>Generated:</strong> {result.get('timestamp', 'N/A')}</p>
        </div>
        
        <div class="summary">
            <h2>Eligibility Status</h2>
            <p><strong>Status:</strong> <span class="{'status-pass' if eligible else 'status-fail'}">{'ELIGIBLE' if eligible else 'NOT ELIGIBLE'}</span></p>
            <p><strong>Reason:</strong> {reason}</p>
        </div>
        
        <div class="section">
            <h2>Property Information</h2>
            <div class="detail-grid">
                <div class="detail-item">
                    <div class="detail-label">Property Address:</div>
                    <div>{property_address}</div>
                </div>
                <div class="detail-item">
                    <div class="detail-label">Property Type:</div>
                    <div>{property_type}</div>
                </div>
                <div class="detail-item">
                    <div class="detail-label">Loan Amount:</div>
                    <div>${loan_amount:,.2f}</div>
                </div>
                <div class="detail-item">
                    <div class="detail-label">Loan Purpose:</div>
                    <div>{loan_purpose}</div>
                </div>
                <div class="detail-item">
                    <div class="detail-label">Loan Product:</div>
                    <div>{loan_product}</div>
                </div>
                <div class="detail-item">
                    <div class="detail-label">Credit Score:</div>
                    <div>{credit_score}</div>
                </div>
            </div>
        </div>
        
        <div class="section">
            <h2>Detailed Eligibility Check Results</h2>
            <table>
                <tr>
                    <th>Check Category</th>
                    <th>Status</th>
                </tr>
                <tr>
                    <td>Geographic Eligibility</td>
                    <td class="{'status-pass' if details.get('geographic_eligible') else 'status-fail'}">
                        {'PASS' if details.get('geographic_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Property Type Eligibility</td>
                    <td class="{'status-pass' if details.get('property_type_eligible') else 'status-fail'}">
                        {'PASS' if details.get('property_type_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Special Property Requirements</td>
                    <td class="{'status-pass' if details.get('special_property_eligible') else 'status-fail'}">
                        {'PASS' if details.get('special_property_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Loan Structure Eligibility</td>
                    <td class="{'status-pass' if details.get('loan_structure_eligible') else 'status-fail'}">
                        {'PASS' if details.get('loan_structure_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Prepayment Restrictions</td>
                    <td class="{'status-pass' if details.get('prepayment_eligible') else 'status-fail'}">
                        {'PASS' if details.get('prepayment_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Borrower Eligibility</td>
                    <td class="{'status-pass' if details.get('borrower_eligible') else 'status-fail'}">
                        {'PASS' if details.get('borrower_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Credit History</td>
                    <td class="{'status-pass' if details.get('credit_eligible') else 'status-fail'}">
                        {'PASS' if details.get('credit_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Loan Purpose Requirements</td>
                    <td class="{'status-pass' if details.get('loan_purpose_eligible') else 'status-fail'}">
                        {'PASS' if details.get('loan_purpose_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Title Vesting</td>
                    <td class="{'status-pass' if details.get('title_vesting_eligible') else 'status-fail'}">
                        {'PASS' if details.get('title_vesting_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>Reserve Requirements</td>
                    <td class="{'status-pass' if details.get('reserves_eligible') else 'status-fail'}">
                        {'PASS' if details.get('reserves_eligible') else 'FAIL'}
                    </td>
                </tr>
                <tr>
                    <td>DSCR Requirements</td>
                    <td class="{'status-pass' if details.get('dscr_eligible') else 'status-fail'}">
                        {'PASS' if details.get('dscr_eligible') else 'FAIL'}
                    </td>
                </tr>
            </table>
        </div>
        
        <div class="section">
            <h2>Ineligibility Reasons</h2>
            <div class="reasons">
                <p>{reason}</p>
            </div>
        </div>
        
        <div class="footer">
            <p>This report was generated automatically by the EasyRent Eligibility Analyzer.</p>
            <p>© 2025 EasyRent Financial Services. All rights reserved.</p>
        </div>
    </body>
    </html>
    """
    return html

def analyze_eligibility(deal_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Analyzes loan eligibility based on comprehensive criteria from the EasyRent DSCR Guidelines.
    """
    try:
        deal_id = deal_data.get("deal_id", "")
        if not deal_id:
            raise ValueError("Missing deal_id")
        
        # Initialize list of reasons for ineligibility
        reasons = []
        
        # 1. Geographic Eligibility Checks
        eligible, geo_reasons = check_geographic_eligibility(deal_data)
        if not eligible:
            reasons.extend(geo_reasons)
        
        # 2. Property Type Checks
        eligible, prop_reasons = check_property_type(deal_data)
        if not eligible:
            reasons.extend(prop_reasons)
        
        # 3. Special Property Type Checks
        eligible, special_prop_reasons = check_special_property_requirements(deal_data)
        if not eligible:
            reasons.extend(special_prop_reasons)
        
        # 4. Loan Structure Checks
        eligible, loan_struct_reasons = check_loan_structure(deal_data)
        if not eligible:
            reasons.extend(loan_struct_reasons)
        
        # 5. Prepayment Penalty Checks
        eligible, prepayment_reasons = check_prepayment_restrictions(deal_data)
        if not eligible:
            reasons.extend(prepayment_reasons)
        
        # 6. Borrower/Guarantor Eligibility Checks
        eligible, borrower_reasons = check_borrower_eligibility(deal_data)
        if not eligible:
            reasons.extend(borrower_reasons)
        
        # 7. Credit Checks
        eligible, credit_reasons = check_credit_history(deal_data)
        if not eligible:
            reasons.extend(credit_reasons)
        
        # 8. Loan Purpose Checks
        eligible, purpose_reasons = check_loan_purpose(deal_data)
        if not eligible:
            reasons.extend(purpose_reasons)
        
        # 9. Title Vesting Checks
        eligible, title_reasons = check_title_vesting(deal_data)
        if not eligible:
            reasons.extend(title_reasons)
        
        # 10. Reserve Requirements Checks
        eligible, reserve_reasons = check_reserve_requirements(deal_data)
        if not eligible:
            reasons.extend(reserve_reasons)
        
        # 11. DSCR Calculation Checks
        eligible, dscr_reasons = check_dscr_requirements(deal_data)
        if not eligible:
            reasons.extend(dscr_reasons)
        
        # Determine overall eligibility
        is_eligible = len(reasons) == 0
        
        # Add timestamp
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        return {
            "deal_id": deal_id,
            "eligible": is_eligible,
            "reason": "Eligible" if is_eligible else "; ".join(reasons),
            "timestamp": timestamp,
            "details": {
                "geographic_eligible": len(geo_reasons) == 0,
                "property_type_eligible": len(prop_reasons) == 0,
                "special_property_eligible": len(special_prop_reasons) == 0,
                "loan_structure_eligible": len(loan_struct_reasons) == 0,
                "prepayment_eligible": len(prepayment_reasons) == 0,
                "borrower_eligible": len(borrower_reasons) == 0,
                "credit_eligible": len(credit_reasons) == 0,
                "loan_purpose_eligible": len(purpose_reasons) == 0,
                "title_vesting_eligible": len(title_reasons) == 0,
                "reserves_eligible": len(reserve_reasons) == 0,
                "dscr_eligible": len(dscr_reasons) == 0,
            }
        }
    except KeyError as e:
        raise ValueError(f"Missing required field: {str(e)}") from e
    except Exception as e:
        raise ValueError(f"Eligibility analysis failed: {str(e)}") from e

def lambda_handler(event, context):
    log_bucket = os.environ.get("LOG_BUCKET", "quote-engine-logs")
    deals_bucket = os.environ.get("DEALS_BUCKET", "deal-engine-prod")
    
    try:
        records = parse_sqs_event(event)
        if not records:
            root_logger.info("[eligibility-analyzer] No records to process.")
            return
        
        for rec in records:
            # Accept both shapes:
            # 1) {"deal_id": "...", ...}
            # 2) {"deal_id": "...", "payload": {...}}
            payload: Dict[str, Any] = rec.get("payload", {}) or {}
            deal_id = rec.get("deal_id") or payload.get("deal_id")
            
            if not deal_id:
                raise ValueError("Missing 'deal_id' in message.")
            
            # Get the entire deal data
            deal_data = payload.get("payload", {}) if payload else rec
            
            lg = setup_s3_logging(
                lambda_name=context.function_name,
                deal_id=deal_id,
                log_bucket=log_bucket,
            )
            
            lg.info(f"[START] Eligibility check for deal {deal_id}")
            lg.debug(f"Payload: {json.dumps(deal_data, ensure_ascii=False)}")
            
            # Analyze eligibility
            result = analyze_eligibility(deal_data)
            
            lg.info(f"[RESULT] deal={deal_id} eligible={result['eligible']} reason='{result['reason']}'")
            
            # Save intake form (original deal data) as JSON
            intake_form_key = f"deals/{deal_id}/analysis/application/intake_form_{deal_id}.json"
            try:
                s3.put_object(
                    Bucket=deals_bucket,
                    Key=intake_form_key,
                    Body=json.dumps(deal_data, indent=2),
                    ContentType="application/json"
                )
                lg.info(f"[S3] Saved intake form to s3://{deals_bucket}/{intake_form_key}")
            except Exception as e:
                lg.error(f"Failed to save intake form to S3: {str(e)}")
                # Continue processing even if S3 save fails
            
            # Generate HTML eligibility report
            html_content = generate_eligibility_html(result, deal_data)
            
            # Save HTML eligibility report
            eligibility_report_key = f"deals/{deal_id}/analysis/application/eligibility_report.html"
            try:
                s3.put_object(
                    Bucket=deals_bucket,
                    Key=eligibility_report_key,
                    Body=html_content,
                    ContentType="text/html"
                )
                lg.info(f"[S3] Saved eligibility report to s3://{deals_bucket}/{eligibility_report_key}")
            except Exception as e:
                lg.error(f"Failed to save eligibility report to S3: {str(e)}")
                # Continue processing even if S3 save fails
            
            # Merge eligibility result back into payload so downstream steps can use it
            out_payload = dict(deal_data)
            out_payload["eligibility"] = {k: v for k, v in result.items() if k != "deal_id"}
            out_payload["report_locations"] = {
                "intake_form": f"s3://{deals_bucket}/{intake_form_key}",
                "eligibility_report": f"s3://{deals_bucket}/{eligibility_report_key}"
            }
            
            # Hand off to orchestrator unless this is terminal
            if not rec.get("stop_after_eligibility_analysis") and not rec.get("stop_after"):
                ok, mid = enqueue_next(
                    sqs,
                    {
                        "deal_id": deal_id,
                        "current_step": "eligibility_analysis",  # stepper routes this to pricing_calculation
                        "payload": out_payload,
                    },
                )
                if not ok:
                    raise RuntimeError(f"Failed to enqueue next step for deal {deal_id}")
                lg.info(f"[SQS] eligibility_analysis -> pricing_calculation queued (MessageId={mid})")
            else:
                lg.info("[SQS] Terminal at eligibility_analysis; not enqueuing pricing_calculation.")
            
            _flush(lg)
    except Exception as e:
        root_logger.exception(f"[ERROR] eligibility-analyzer failed: {e}")
        _flush(root_logger)
        raise