 Automated Quote Processing System
This repository contains modular AWS Lambda functions that form a serverless, event-driven architecture to automate the end-to-end lifecycle of processing loan quote requests.

 System Overview
Trigger: DynamoDB stream or SQS
Orchestration: SQS queues
Outputs: S3 (data/documents), Outlook drafts, Postgres (audit), PDF quotes

 High-Level Workflow
less
Copy
Edit
Form Submission → DynamoDB → Lambda Trigger
        ↓
Deal Orchestrator (SQS-driven)
        ↓
Data APIs | LLM Summaries | Pricing | Market Analysis
        ↓
Quote PDF + Draft Email → S3 + Outlook
 Directory Structure
bash
Copy
Edit
├── shared/                    # Shared utility modules
│   ├── config.py
│   ├── db_utils.py
│   ├── s3_utils.py
│   ├── sqs_utils.py
│   └── graph_api.py
│
├── <lambda_name>/            # Each Lambda function in its own folder
│   ├── handler.py
│   ├── requirements.txt
│   ├── build.sh
│   └── event.json            # Local test event
│
├── zip_all_lambdas.sh        # Zips all Lambda deployments
├── deploy_notes.md           # Manual deployment steps
└── README.md                 # This file
 Deployment Options
 Manual UI Deployment (for each Lambda)
Run the build script:

bash
Copy
Edit
cd your-lambda/
./build.sh
Go to AWS Lambda Console

Create function or update code

Upload {lambda_name}.zip

 Batch Zipping
bash
Copy
Edit
chmod +x zip_all_lambdas.sh
./zip_all_lambdas.sh
 Local Testing
bash
Copy
Edit
python handler.py event.json
Use python-dotenv to load .env variables locally if needed.

 Dependencies
Each Lambda function uses its own requirements.txt. Common packages include:

boto3

psycopg2-binary

requests

python-docx, pypdf, etc. (for document functions)

 Secrets
Sensitive credentials like Microsoft Graph API and DB passwords are stored in AWS Secrets Manager and loaded via get_secret() in config.py.

 Database Tables
Ensure these schemas exist in Postgres:

deal_pipeline.intake_raw

property_api_response

llm_responses

action_items, action_status, action_history

 S3 Folder Pattern
css
Copy
Edit
deal-engine-prod/
  └── deals/{deal_id}/
        ├── summaries/
        ├── api_responses/
        ├── documents/
        └── quote.pdf
 Microsoft Graph API
Used to:

Create Outlook folders

Draft emails with attachments (PDF + Application)

 Architecture Principles
Serverless, event-driven (via SQS)

Modular Lambdas for every processing stage

Durable output to S3 and DB for transparency

Retry logic and error queue support

 Setup Checklist
 Create all required SQS queues

 Upload secrets to AWS Secrets Manager

 Ensure IAM roles for Lambda include SQS, S3, Secrets Manager, Graph

 Set up EventBridge rule for pipeline monitoring

 Define all environment variables via Lambda console or .env# Gach-project
