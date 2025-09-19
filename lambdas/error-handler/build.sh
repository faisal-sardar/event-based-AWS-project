#!/bin/bash
set -e

LAMBDA_NAME="error-handler"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Step 1: Clean previous build
rm -rf package
mkdir -p package

# Step 2: Install Python dependencies
if [[ -f requirements.txt ]]; then
  echo "📦 Installing dependencies..."
  pip install -r requirements.txt -t package/
fi

# Step 3: Copy Lambda source and shared files
cp handler.py package/
cp -r $SHARED_DIR/*.py package/ || true

# Step 4: Create deployment package (ZIP)
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 5: Move ZIP and clean up
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
