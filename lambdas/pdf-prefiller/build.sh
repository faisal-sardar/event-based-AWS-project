#!/bin/bash
set -e

LAMBDA_NAME="pdf-prefiller"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Step 1: Clean previous build
rm -rf package
mkdir -p package

# Step 2: Install dependencies
if [[ -f requirements.txt ]]; then
  echo "📦 Installing Python dependencies..."
  pip install -r requirements.txt -t package/
fi

# Step 3: Copy handler and optional test data
cp handler.py package/
cp event.json package/ 2>/dev/null || true

# Step 4: Copy shared code
cp -r $SHARED_DIR/*.py package/ || true

# Step 5: Package into ZIP
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Step 6: Move ZIP and cleanup
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo "✅ Build complete → $DEPLOY_DIR/$LAMBDA_NAME.zip"
