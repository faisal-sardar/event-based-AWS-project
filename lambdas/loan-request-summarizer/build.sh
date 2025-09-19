#!/bin/bash
set -e

LAMBDA_NAME="loan-request-summarizer"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Step 1: Clean previous build
rm -rf package
mkdir -p package

# Step 2: Install dependencies
if [[ -f requirements.txt ]]; then
  echo "📦 Installing dependencies..."
  pip install -r requirements.txt -t package/
fi

# Step 3: Copy handler and shared modules
cp handler.py package/
cp -r $SHARED_DIR/*.py package/ || true

# Step 4: Package ZIP
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 5: Move ZIP to deploy dir
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
