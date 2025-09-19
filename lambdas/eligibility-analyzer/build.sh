#!/bin/bash
set -e

LAMBDA_NAME="eligibility-analyzer"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Step 1: Clean up previous builds
rm -rf package
mkdir -p package

# Step 2: Install Python dependencies
if [[ -f requirements.txt ]]; then
  echo "📦 Installing dependencies..."
  pip install -r requirements.txt -t package/
fi

# Step 3: Copy Lambda handler and optional event file
cp handler.py package/
cp event.json package/ 2>/dev/null || true  # Optional for local testing

# Step 4: Copy shared Python utilities
cp -r $SHARED_DIR/*.py package/ || true

# Step 5: Create ZIP deployment package
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 6: Move ZIP to deployment directory
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
