Custom CRM automation system
Objective
Deliver a reliable, audit-ready, and scalable pipeline that turns raw loan submissions into client ready quotes. The system automates intake, validation, data enrichment, underwriting (DSCR/eligibility), pricing, document generation (HTML/PDF), and email drafting end to end with full traceability and error handling.
Outcomes
•	Faster time to quote (minutes, not hours)
•	Consistent underwriting decisions and documentation
•	Clear audit trail for every deal (artifacts in S3)
•	Seamless handoff into your existing email and CRM workflows
________________________________________
Solution Architecture (High Level)
Pattern: Event driven, serverless pipeline on AWS (SQS + Lambda)
Infrastructure as Code: All AWS resources (Lambdas, queues, policies, triggers, IAM roles) provisioned and managed via Terraform, ensuring reproducibility, compliance, and version control.
Storage & Artifacts: Amazon S3 (per deal folders)
Data Sources: BatchData (property), RentCast (rent; DSCR loans)
Productivity: Microsoft Graph (Outlook draft with attachments)
Orchestration: Lightweight step router; each Lambda performs one responsibility
A detailed architecture diagram is available and maps each Lambda, queue, Terraform managed policy, and artifact path.
 
________________________________________
![alt text](image.png)
End to End Flow 
1.	Deal Intake & Scaffolding
o	DynamoDB → SQS trigger creates a processing message.
o	S3 Folder Creator establishes deals/{deal_id}/… and persists the raw intake JSON under analysis/application/.
2.	Contact Validation
o	Normalizes borrower / protected_borrower / broker roles, validates emails, and records a minimal contact intake entry.
3.	Property & Rent Enrichment
o	BatchData for subject and up to three comparable properties; RentCast for DSCR rent estimates.
o	Responses archived in api_responses/ and optionally mirrored in Postgres.
4.	LLM Summaries
o	Loan Request Summary and Market Analysis generated in Markdown → HTML; saved to analysis/ and llm_responses/.
5.	Deterministic Underwriting & DSCR
o	Rule engine enforces geographic, property type, condo/condotel, loan structure (ARM caps, Partial IO), prepayment restrictions, borrower/credit, loan purpose, title vesting, reserves, and DSCR with graceful PITIA/EGI fallbacks.
o	Produces a color coded Eligibility Report (HTML) and structured JSON verdict.
6.	Pricing
o	Amortization, PITIA, cash flow, and ROI. Outputs CSV/MD/HTML and passes key scalars forward.
7.	Quote Generation & Conversion
o	Sections (request, property, market, eligibility, pricing) stitched into quote.html and, when available, quote.pdf.
o	Document Converter renders HTML→PDF or pass throughs a pre made PDF.
8.	PDF Pre Fill (Optional)
o	Populates lender application forms (AcroForm fields) to documents/pre_filled_application.pdf.
9.	Action Items & Draft Email
o	Action items recorded; Outlook draft email created with attachments (quote + pre filled app) for human review and send.
10.	Monitoring & Recovery
•	Status monitor re queues stalled deals; centralized error handler snapshots failures to S3 with original context.
________________________________________
Key Capabilities
•	Infrastructure-as-Code with Terraform: Complete lifecycle management of Lambda functions, SQS queues, IAM policies, triggers, and logging configuration.
•	Deterministic + Generative: Clear separation between rule based underwriting and LLM narrative content.
•	Artifact Driven Auditability: Every stage yields human readable outputs (MD/HTML/CSV/PDF) under the deal’s S3 folder.
•	Idempotent & Resilient: SQS decoupling, exponential backoff for external APIs, pass through PDF logic, and per deal log streams.
•	Configurable: Start step, thresholds, and feature toggles via environment/Secrets.
________________________________________
Integrations
•	Data: BatchData (property attributes & comps), RentCast (rent estimates for DSCR)
•	Productivity: Microsoft Graph (Outlook folder + draft)
•	Orchestration: n8n event trigger → SQS
•	Persistence: S3 (artifacts, logs), Postgres (pipeline status, optional API & LLM records)
________________________________________
Security & Compliance
•	Secrets: AWS Secrets Manager (DB creds, API keys).
•	Policies & Triggers: All IAM roles, SQS permissions, and event triggers defined declaratively in Terraform for review and audit.
•	Data Residency: All artifacts persisted to your AWS account S3 bucket(s).
•	Audit Trail: Immutable artifact history per deal and structured error snapshots.
________________________________________
Operational Metrics (Suggested SLOs)
•	Time to Quote: p95 ≤ 5 minutes for standard DSCR deals (excluding third party API delays).
•	Pipeline Reliability: ≥ 99.9% successful step handoffs (SQS → Lambda).
•	Data Freshness: External API retries with exponential backoff; failures surfaced in action items.
________________________________________
Deliverables
1.	Deployed Serverless Pipeline (Terraform managed resources)
2.	Per Deal S3 Artifact Structure with sample deals
3.	Eligibility Report Template (HTML + styles)
4.	Quote Templates (HTML/PDF)
5.	Operations Runbook (monitoring, debugging, re queue policies)
6.	Integration Notes (BatchData, RentCast, Outlook)
________________________________________
Implementation Approach & Timeline (Indicative)
•	Week 1: Environments, IAM (Terraform), queues, logging; S3 scaffolding; contact validation
•	Week 2: Property APIs + persistence; LLM summaries (market, loan request)
•	Week 3: Eligibility rules & DSCR; pricing calculator; quote assembly
•	Week 4: PDF pre fill; Outlook draft integration; QA, runbook, and go live support
________________________________________

Glossary
•	DSCR: Debt Service Coverage Ratio = Effective Gross Income / PITIA
•	PITIA: Principal, Interest, Taxes, Insurance, HOA
•	LLM: Large Language Model (used only for narrative summaries)
•	SQS/Lambda: Managed AWS queueing and compute used for decoupled, scalable processing
•	Terraform: Infrastructure as Code tool used to provision and manage AWS resources (Lambdas, SQS, IAM, triggers)
________________________________________
Appendix: Notable Design Choices
•	Underwriting in Code for determinism and auditability; LLMs only for explanatory text.
•	Infrastructure Managed in Terraform for repeatability and compliance (all policies, triggers, roles defined as code).
•	Message Contracts kept compact for SQS limits (≤ 256KB) with S3 keys for large payloads.
•	Pass Through Conversion to avoid redundant rendering when a PDF already exists.
•	Requeue Strategy to auto heal transient failures (network/API) without operator load.

