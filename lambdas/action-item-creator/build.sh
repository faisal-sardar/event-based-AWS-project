#!/bin/bash
set -e

LAMBDA_NAME="action-item-creator"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo "🔧 Building Lambda: $LAMBDA_NAME"

# Cleanup old build artifacts
rm -rf package
mkdir -p package

# Install dependencies
if [[ -f requirements.txt ]]; then
  echo "📦 Installing dependencies from requirements.txt"
  pip install -r requirements.txt -t package/
fi

# Copy source files
cp handler.py package/
cp -r $SHARED_DIR/*.py package/ || true  # Avoid error if no shared .py files

# Zip package
mkdir -p "$DEPLOY_DIR"
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Move zip to deploy directory
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo "✅ $LAMBDA_NAME.zip created at $DEPLOY_DIR"
