Full execution order (happy path)
1.	deal-intake-trigger (DynamoDB Stream → SQS)
Detects a new/updated deal in DynamoDB and pushes a message to the main queue (with deal_id, basic deal fields, and current_step:"create_folders").
2.	deal-orchestrator (SQS → SQS)
Reads the message and routes it to the next queue based on current_step.
3.	s3-folder-creator
Creates the S3 folder scaffold for the deal, then the orchestrator advances current_step:"contact_validation".
4.	contact-validator
Validates/upsserts contact into DB → advance current_step:"property_api".
5.	property-api-caller
Calls external property APIs; saves raw API JSON to S3 and logs to DB → advance current_step:"property_summary".
6.	property-data-summarizer
Uses LLM to create property summaries (MD/HTML) to S3 (and DB) → advance current_step:"market_analysis".
7.	market-analysis-researcher
Generates market analysis (MD/HTML) to S3 → advance current_step:"eligibility".
8.	eligibility-analyzer
Computes eligibility and sends a result message → advance current_step:"pricing".
9.	pricing-calculator
Calculates payment/cashflow/ROI; saves CSV/MD/HTML to S3 → advance current_step:"loan_request_summary".
10.	loan-request-summarizer
Summarizes the original intake form (from S3) into MD/HTML → advance:
•	If DSCR: current_step:"pdf_prefill"
•	Otherwise: current_step:"quote"
11.	pdf-prefiller (DSCR only)
Prefills the application PDF and saves to S3 → advance current_step:"quote".
12.	document-converter (optional, only if you send HTML blobs that need PDF)
Converts arbitrary HTML to PDF and saves to S3 → advance current_step:"quote".
13.	quote-generator
Pulls all section HTMLs (loan request, property summary, market analysis, eligibility, pricing, etc.) from S3, stitches a final quote.html and quote.pdf, saves to S3 and logs to DB → advance current_step:"outlook".
14.	outlook-integration
Creates an Outlook folder/draft (and attaches files pulled from S3 if requested) → advance current_step:"action_item" (if you want to track follow-ups).
15.	action-item-creator
Writes an action item row in DB (e.g., “Send quote to borrower”, “Collect docs”) — pipeline complete.
________________________________________
Side paths (not linear steps)
•	error-handler
Any function can post structured errors to the error queue; this lambda logs details to S3 (and you can extend it to notify).
•	pipeline-status-monitor (EventBridge scheduled)
Periodically scans DB for “stuck” deals and requeues them to the main processing queue, so the orchestrator can resume them at the right current_step.
________________________________________
One-line arrow view
deal-intake-trigger → deal-orchestrator → s3-folder-creator → contact-validator → property-api-caller → property-data-summarizer → market-analysis-researcher → eligibility-analyzer → pricing-calculator → loan-request-summarizer → (DSCR? → pdf-prefiller) → (optional → document-converter) → quote-generator → outlook-integration → action-item-creator
(error-handler: anytime on failure)
(pipeline-status-monitor: runs on a schedule)



Core idea
•	On success (most workers): publish back to deal-processing-queue so deal-orchestrator decides the next step.
•	On failure (all workers): publish to error-queue (your error-handler consumes it).
•	Orchestrator is the only component that puts messages onto the stage-specific queues.
•	Final steps (like email send) usually don’t enqueue anything further.
________________________________________
Triggers vs. Destinations
Lambda	Trigger (you set)	Success → publish to	Failure → publish to
deal-intake-trigger	DynamoDB stream (not SQS)	deal-processing-queue	error-queue
deal-orchestrator	deal-processing-queue	stage queue as needed (one of the queues below)	error-queue
s3-folder-creator	folder-creation-queue	deal-processing-queue	error-queue
contact-validator	contact-validation-queue	deal-processing-queue	error-queue
property-api-caller	property-api-queue	deal-processing-queue	error-queue
market-analysis-researcher	market-research-queue	deal-processing-queue	error-queue
loan-request-summarizer	loan-summary-queue	deal-processing-queue	error-queue
property-data-summarizer	property-summary-queue	deal-processing-queue	error-queue
eligibility-analyzer	eligibility-analysis-queue	deal-processing-queue	error-queue
pricing-calculator	pricing-calculation-queue	deal-processing-queue	error-queue
quote-generator	quote-generation-queue	deal-processing-queue	error-queue
pdf-prefiller	pdf-prefill-queue	deal-processing-queue	error-queue
document-converter	document-conversion-queue	deal-processing-queue	error-queue
action-item-creator	action-item-queue	deal-processing-queue	error-queue
outlook-integration	email-draft-queue	(none / terminal step)	error-queue
error-handler	error-queue	(notify/log only) none	—
pipeline-status-monitor	EventBridge schedule	(usually none, or write metrics/DB)	—
Who fills email-draft-queue?
deal-orchestrator—after it sees all prior steps done (e.g., quote generated + PDF converted), it enqueues a message to email-draft-queue which triggers outlook-integration.
________________________________________
Typical stage order (example)
deal-intake-trigger → deal-orchestrator → s3-folder-creator → contact-validator → property-api-caller → market-analysis-researcher → loan-request-summarizer → property-data-summarizer → eligibility-analyzer → pricing-calculator → quote-generator → pdf-prefiller → document-converter → action-item-creator → (orchestrator) → outlook-integration (final)
________________________________________
Notes
•	With SQS triggers, “Lambda Destinations” (the aws_lambda_event_invoke_config on_success/on_failure) don’t apply; routing is done by your own code publishing to SQS. Your SQS redrive policy handles DLQs.
•	Keep publishing helpers centralized (e.g., shared.sqs_utils) and map logical names → actual queue URLs from env.
•	Make sure you removed AWS_REGION from Lambda env vars (it’s a reserved key; the SDK already knows the region).

