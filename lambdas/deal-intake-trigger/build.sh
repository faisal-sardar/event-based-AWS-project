#!/bin/bash
set -e  # Stop on error

LAMBDA_NAME="deal-intake-trigger"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Step 1: Clean previous build
rm -rf package
mkdir -p package

# Step 2: Install dependencies if needed
if [[ -f requirements.txt ]]; then
  echo "📦 Installing dependencies..."
  pip install -r requirements.txt -t package/
fi

# Step 3: Copy Lambda source code
cp handler.py package/

# Step 4: Copy shared libraries (if any)
cp -r $SHARED_DIR/*.py package/ || true

# Step 5: Create ZIP for deployment
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 6: Move ZIP to deploy dir
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"

# Step 7: Clean up temp files
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
