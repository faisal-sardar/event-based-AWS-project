.PHONY: all build clean deploy-terraform deploy-sam test lint zip

# Directory holding all Lambda function folders
LAMBDA_DIRS := $(shell find lambdas -maxdepth 1 -type d ! -path "lambdas")

# ---------- Build all Lambda ZIPs ----------
build:
	@echo " Building all Lambda packages..."
	@for dir in $(LAMBDA_DIRS); do \
		echo " Building $$dir..."; \
		cd $$dir && bash build.sh && cd - > /dev/null; \
	done

# ---------- Clean all zip files ----------
clean:
	@echo " Cleaning all build artifacts..."
	find lambdas -type f -name "*.zip" -delete

# ---------- Terraform Deploy ----------
deploy-terraform:
	@echo " Deploying infrastructure via Terraform..."
	cd infrastructure && terraform init && terraform apply -auto-approve

# ---------- AWS SAM Deploy ----------
deploy-sam:
	@echo " Deploying via AWS SAM..."
	sam build && sam deploy --guided

# ---------- Run Unit Tests ----------
test:
	@echo " Running tests..."
	ENV_MODE=LOCAL pytest tests/

# ---------- Lint shared Python code ----------
lint:
	@echo " Linting code..."
	flake8 shared/ --max-line-length=120

# ---------- Zip all lambdas (alt to individual builds) ----------
zip:
	@bash zip_all_lambdas.sh
