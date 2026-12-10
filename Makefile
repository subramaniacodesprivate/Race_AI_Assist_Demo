# VDVC demo v2 — common tasks. Run `make help`.
SHELL := /bin/bash
PY ?= python3

.PHONY: help sync install setup-deploy preflight test test-ccu test-gateway test-infra synth bootstrap deploy user app-config selftest logs status stop start shell gateway-shell can-ui can-ui-allow can-ui-close can-ui-password destroy

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n", $$1, $$2}'

sync: ## Copy specs/ and shared/kvs_signaling.py into the gateway and CCU packages
	@bash ./scripts/sync-specs.sh

install: sync ## Install all dev dependencies (Python venv + npm)
	$(PY) -m venv .venv && . .venv/bin/activate && pip install -q -r ccu/requirements-dev.txt -r gateway/requirements-dev.txt
	cd infra && npm ci

setup-deploy: ## Deploy-only dependencies (npm), cache in /tmp to fit the 1 GB CloudShell home
	cd infra && npm ci --no-audit --no-fund --cache /tmp/npm-cache
	rm -rf /tmp/npm-cache

preflight: ## Read-only checks of the AWS account (Bedrock models, KVS, quotas) before deploying
	bash ./scripts/preflight.sh

test: sync test-ccu test-gateway test-infra ## Run every test and the security-checked synth

test-ccu: ## tool2can + MCP + ESP simulator + CAN UI tests (virtual CAN bus)
	. .venv/bin/activate && cd ccu && python -m pytest -q

test-gateway: ## Gateway tests incl. the phone -> gateway -> CCU -> CAN loopback over real WebRTC
	. .venv/bin/activate && cd gateway && python -m pytest -q

test-infra: ## CDK assertions + cdk-nag synth (fails on unacknowledged findings)
	cd infra && npm test && env -u CDK_DEFAULT_ACCOUNT npx cdk synth --quiet

synth: sync ## Synthesize CloudFormation (with cdk-nag)
	cd infra && npx cdk synth --quiet

bootstrap: sync ## One-time CDK bootstrap, separate from any other CDK app in the account (CDKToolkit-vdvc, qualifier vdvc)
	cd infra && ACCOUNT=$$(aws sts get-caller-identity --query Account --output text) && \
	REGION=$$(python3 -c "import json;print(json.load(open('cdk.json'))['context']['region'])") && \
	npx cdk bootstrap aws://$$ACCOUNT/$$REGION --qualifier vdvc --toolkit-stack-name CDKToolkit-vdvc \
	  --tags project=vdvc-demo

deploy: sync ## Deploy (first removes the v1 IoT certificate if it is still there)
	bash ./scripts/cleanup-v1.sh
	cd infra && npx cdk deploy --all --require-approval never

user: ## Create an app user: make user EMAIL=you@example.com
	bash ./scripts/create-demo-user.sh $(EMAIL)

app-config: ## Print the configuration to paste into the Android app
	bash ./scripts/app-config.sh

selftest: ## On the gateway: Nova 2 Sonic speaks, reasoner answers, CCU connected
	bash ./scripts/selftest.sh

logs: ## Recent logs of the gateway and the CCU services
	bash ./scripts/logs.sh

status: ## State and addresses of the gateway and CCU instances
	bash ./scripts/power.sh status

stop: ## Stop both instances (only their disks are billed while stopped)
	bash ./scripts/power.sh stop

start: ## Start both instances again
	bash ./scripts/power.sh start

shell: ## Shell on the CCU instance via Session Manager
	bash ./scripts/shell.sh ccu

gateway-shell: ## Shell on the gateway instance via Session Manager
	bash ./scripts/shell.sh gateway

can-ui: ## Open the CAN UI on http://localhost:8080 via SSM port forwarding
	bash ./scripts/open-can-ui.sh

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

destroy: ## Remove the stack (and any v1 IoT leftovers)
	bash ./scripts/cleanup-v1.sh || true
	cd infra && npx cdk destroy --all
