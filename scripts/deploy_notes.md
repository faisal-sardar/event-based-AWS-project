deploy_notes.md
Project: Automated Quote Processing — Lambda Deployment Notes
 Directory Structure (Example for s3-folder-creator)
pgsql
Copy
Edit
s3-folder-creator/
├── build.sh
├── handler.py
├── event.json
├── requirements.txt
 Deployment Steps (Manual via AWS Console)
Navigate to Lambda Console

Go to: https://console.aws.amazon.com/lambda

Click "Create function" > "Author from scratch"

Function Configuration

Name: s3-folder-creator

Runtime: Python 3.11

Permissions: Attach an IAM role with at least:

s3:PutObject

logs:CreateLogGroup, logs:CreateLogStream, logs:PutLogEvents

Package and Upload Code

Run build.sh to create a .zip package:

bash
Copy
Edit
./build.sh
In the AWS Console > Code Source:

Choose "Upload from" → ".zip file"

Upload s3-folder-creator.zip

Set Environment Variables

Example:

S3_BUCKET = deal-engine-prod

Add SQS Trigger

Go to Configuration → Triggers

Add the corresponding SQS queue (e.g., folder-creation-queue)

Test the Lambda

Use the provided event.json from this folder to simulate SQS input

Run a test via the "Test" tab in AWS Lambda UI

 Common IAM Policies Needed (Attach to Execution Role)
json
Copy
Edit
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": "arn:aws:s3:::deal-engine-prod/*"
    },
    {
      "Effect": "Allow",
      "Action": ["logs:*"],
      "Resource": "*"
    }
  ]
}
