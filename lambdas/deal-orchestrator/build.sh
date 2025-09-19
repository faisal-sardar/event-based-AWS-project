#!/bin/bash
set -e  # Exit on error

LAMBDA_NAME="deal-orchestrator"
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

# Step 3: Copy Lambda source and shared code
cp handler.py package/
cp -r $SHARED_DIR/*.py package/ || true

# Step 4: Package as ZIP
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 5: Move ZIP to deploy directory
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"

# Step 6: Cleanup
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
