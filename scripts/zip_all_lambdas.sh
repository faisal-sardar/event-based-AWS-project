#!/bin/bash
set -e

LAMBDA_ROOT="../lambdas"
OUTPUT_DIR="../deploy/manual"

echo "📦 Zipping all Lambda functions in '${LAMBDA_ROOT}'..."
rm -rf "$OUTPUT_DIR"
mkdir -p "$OUTPUT_DIR"
echo "Saving to: $(realpath "$OUTPUT_DIR")"

for dir in "$LAMBDA_ROOT"/*/; do
  LAMBDA_NAME=$(basename "$dir")
  ZIP_FILE="${OUTPUT_DIR}/${LAMBDA_NAME}.zip"
  echo "🔹 Zipping Lambda: ${LAMBDA_NAME}"

  (
    cd "$dir" || exit 1
    if [ -f requirements.txt ]; then
      echo "📦 Installing dependencies from requirements.txt"
      mkdir -p package
      pip install --target ./package -r requirements.txt --quiet
      cd package || exit 1
      ABS_ZIP_PATH="$(realpath "../../${ZIP_FILE}")"
      zip -r9 "$ABS_ZIP_PATH" . || echo "⚠️ Failed to zip dependencies"
      cd ..
    else
      ABS_ZIP_PATH="$(realpath "${ZIP_FILE}")"
      zip -r9 "$ABS_ZIP_PATH" . || echo "⚠️ Failed to zip basic files"
    fi

    zip -g "$ABS_ZIP_PATH" *.py || echo "⚠️ Failed to add Python files"
  )
done
