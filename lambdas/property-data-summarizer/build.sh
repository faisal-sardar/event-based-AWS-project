#!/bin/bash
set -e

LAMBDA_NAME="property-data-summarizer"
DEPLOY_DIR="../../../deploy/manual/$LAMBDA_NAME"
SHARED_DIR="../../shared"

echo " Building Lambda: $LAMBDA_NAME"

# Clean previous build
rm -rf package
mkdir -p package

# Install dependencies
if [ -f requirements.txt ]; then
  pip install -r requirements.txt -t package/
fi

# Copy Lambda source
cp handler.py package/
cp event.json package/ 2>/dev/null || true

# Copy shared modules
cp -r $SHARED_DIR/*.py package/

# Zip the package
cd package
zip -r "../$LAMBDA_NAME.zip" . > /dev/null
cd ..

# Move the zip to deploy folder
mkdir -p "$DEPLOY_DIR"
mv "$LAMBDA_NAME.zip" "$DEPLOY_DIR/"
rm -rf package

echo " Build complete → $DEPLOY_DIR/$LAMBDA_NAME.zip"
