# VDVC cloud demo — common tasks. Run `make help`.
SHELL := /bin/bash
PY ?= python3

.PHONY: help sync install setup-deploy preflight ccu-stop ccu-start ccu-status can-ui-allow can-ui-close can-ui-password test test-ccu test-api test-infra build-frontend synth bootstrap deploy provision user can-ui shell destroy local-dev

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n", $$1, $$2}'

sync: ## Copy specs/ into backend/api and ccu packages
	@bash ./scripts/sync-specs.sh

install: ## Install all dev dependencies (Python venv + npm)
	$(PY) -m venv .venv && . .venv/bin/activate && pip install -q -r ccu/requirements-dev.txt boto3
	cd frontend && npm ci
	cd infra && npm ci

setup-deploy: ## Deploy-only dependencies (npm), cache in /tmp to fit the 1 GB CloudShell home
	cd frontend && npm ci --no-audit --no-fund --cache /tmp/npm-cache
	cd infra && npm ci --no-audit --no-fund --cache /tmp/npm-cache
	rm -rf /tmp/npm-cache

preflight: ## Read-only checks of the AWS account before deploying
	bash ./scripts/preflight.sh

test: sync test-ccu test-api build-frontend test-infra ## Run every test and the security-checked synth

test-ccu: ## CCU bridge + ESP simulator + CAN UI tests (virtual CAN bus)
	. .venv/bin/activate && cd ccu && python -m pytest -q

test-api: ## API Lambda tests (rules, planner, handler, Bedrock request shape)
	. .venv/bin/activate && cd backend/api && python -m pytest -q

test-infra: ## CDK assertions + cdk-nag synth (fails on unacknowledged findings)
	cd infra && npm test && env -u CDK_DEFAULT_ACCOUNT npx cdk synth --quiet

build-frontend: ## Type-check and build the web app
	cd frontend && npm run build

synth: sync build-frontend ## Synthesize CloudFormation (with cdk-nag)
	cd infra && npx cdk synth --quiet

bootstrap: sync build-frontend ## One-time CDK bootstrap, separate from any other CDK app in the account (CDKToolkit-vdvc, qualifier vdvc)
	cd infra && ACCOUNT=$$(aws sts get-caller-identity --query Account --output text) && \
	REGION=$$(python3 -c "import json;print(json.load(open('cdk.json'))['context']['region'])") && \
	WAF=$$(python3 -c "import json;print(str(json.load(open('cdk.json'))['context'].get('enableWaf', True)).lower())") && \
	TARGETS="aws://$$ACCOUNT/$$REGION" && if [ "$$WAF" = "true" ]; then TARGETS="$$TARGETS aws://$$ACCOUNT/us-east-1"; fi && \
	npx cdk bootstrap $$TARGETS --qualifier vdvc --toolkit-stack-name CDKToolkit-vdvc \
	  --tags project=vdvc-demo

deploy: sync build-frontend ## Deploy all stacks
	cd infra && npx cdk deploy --all

provision: ## Create/rotate the CCU's IoT certificate and hand it to the instance
	bash ./scripts/provision-ccu-identity.sh

user: ## Create a web app user: make user EMAIL=you@example.com
	bash ./scripts/create-demo-user.sh $(EMAIL)

can-ui: ## Open the CAN UI on http://localhost:8080 via SSM port forwarding
	bash ./scripts/open-can-ui.sh

ccu-stop: ## Stop the CCU instance overnight (only its disk is billed while stopped)
	bash ./scripts/ccu-power.sh stop

ccu-start: ## Start the CCU instance again (new public address: make can-ui-password)
	bash ./scripts/ccu-power.sh start

ccu-status: ## Show the CCU instance state and public address
	bash ./scripts/ccu-power.sh status

can-ui-allow: ## Open the CAN UI to one IP: make can-ui-allow IP=203.0.113.7 (redeploys, CCU replaced)
	@test -n "$(IP)" || { echo "usage: make can-ui-allow IP=<your laptop's public IP, see https://checkip.amazonaws.com>"; exit 1; }
	python3 -c "import json,os;p='infra/cdk.context.json';d=json.load(open(p)) if os.path.exists(p) else {};d['canUiAllowedCidr']='$(IP)'+('' if '/' in '$(IP)' else '/32');json.dump(d,open(p,'w'),indent=2);print('canUiAllowedCidr =',d['canUiAllowedCidr'])"
	$(MAKE) deploy
	@echo "Wait ~5 min for the new CCU instance, then: make can-ui-password"

can-ui-close: ## Back to tunnel-only CAN UI (removes the port 8080 rule, redeploys)
	python3 -c "import json,os;p='infra/cdk.context.json';d=json.load(open(p)) if os.path.exists(p) else {};d.pop('canUiAllowedCidr',None);json.dump(d,open(p,'w'),indent=2)"
	$(MAKE) deploy

can-ui-password: ## Show the CAN UI address and password (direct access mode)
	bash ./scripts/can-ui-password.sh

shell: ## Shell on the CCU instance via Session Manager
	bash ./scripts/ccu-shell.sh

destroy: ## Remove the CCU identity, then all stacks
	bash ./scripts/deprovision-ccu-identity.sh || true
	cd infra && npx cdk destroy --all

local-dev: ## Run the web app locally against the deployed API (needs allowLocalhostCors=true)
	cd frontend && npm run dev
