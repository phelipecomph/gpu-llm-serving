# Four domains, one entry point:
#   infra/          platform: host, cluster add-ons, generic vLLM serving, terraform
#   observability/  Prometheus, Grafana, DCGM, Pushgateway, dashboards
#   project/        the product: model choice, extraction app, data, evaluation
#   experiments/    project experiments (quality vs throughput) + serving benchmarks
#
# Always targets the local k3s cluster explicitly: never the current kubectl
# context (it may point at a real cluster).
KUBECONFIG ?= /etc/rancher/k3s/k3s.yaml
export KUBECONFIG
KUBECTL    := kubectl --kubeconfig $(KUBECONFIG)
NS         := llm-serving
OVERLAY    ?= project/deploy/overlays/local
APP_IMAGE  := localhost:5000/doc-extractor:0.5.2
EXP        ?= experiments/project/01-model-frontier
CRD_SCHEMAS := https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json

-include .env
export

.DEFAULT_GOAL := help
.PHONY: help up infra-host infra-cluster observability project-data project-build project-test \
        secrets project-deploy wait smoke api-check status experiment experiments serving-bench charts \
        validate tf-validate down

help: ## List targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n",$$1,$$2}'

up: infra-cluster observability project-build project-deploy smoke ## Everything after the host bootstrap

# ---------------------------------------------------------------- infra
infra-host: ## (root) NVIDIA Container Toolkit + k3s on a GPU host: sudo make infra-host
	bash infra/host/setup-gpu-host.sh all

infra-cluster: ## GPU device plugin, KEDA, local registry
	infra/cluster/bootstrap.sh

tf-validate: ## terraform fmt + validate for the GCP GKE GPU stack (no credentials needed)
	cd infra/terraform/gcp-gke && terraform fmt -check -recursive && terraform init -backend=false -input=false >/dev/null && terraform validate

# ---------------------------------------------------------------- observability
observability: ## Prometheus/Grafana, Pushgateway, DCGM exporter, dashboards
	observability/install.sh

# ---------------------------------------------------------------- project
project-data: ## Download invoices + run OCR once (cached in data/)
	uvx --from 'huggingface_hub[cli]' hf download katanaml-org/invoices-donut-data-v1 --repo-type dataset --local-dir data/invoices
	project/data/prepare_invoices.py
	project/data/export_images.py

project-test: ## Unit tests: app (local + inside the Docker image) and scoring
	cd project/app && uv run ruff check . && uv run pytest -q
	docker build -q --network host --target test -t doc-extractor-test project/app
	cd project/eval && uv run -q --python 3.12 --with pytest --with rapidfuzz --with fastembed pytest -q tests

project-build: project-test ## Build and push the extraction app image to the local registry
	docker build -q --network host -t $(APP_IMAGE) project/app
	docker push -q $(APP_IMAGE)

secrets: ## Create/refresh Kubernetes secrets from .env (never committed)
	@test -f .env || { echo "copy .env.example to .env first"; exit 1; }
	@$(KUBECTL) create ns $(NS) --dry-run=client -o yaml | $(KUBECTL) apply -f - >/dev/null
	@$(KUBECTL) -n $(NS) create secret generic gateway-api-key \
	  --from-literal=GATEWAY_API_KEY="$(GATEWAY_API_KEY)" --dry-run=client -o yaml | $(KUBECTL) apply -f -
	@$(KUBECTL) -n $(NS) create secret generic hf-token \
	  --from-literal=HF_TOKEN="$(HF_TOKEN)" --dry-run=client -o yaml | $(KUBECTL) apply -f -

project-deploy: secrets ## Deploy platform + app with the production model/pipeline
	$(KUBECTL) -n $(NS) delete job model-prefetch --ignore-not-found
	$(KUBECTL) apply -k $(OVERLAY)
	$(MAKE) wait

wait:
	$(KUBECTL) -n $(NS) wait --for=condition=complete job/model-prefetch --timeout=20m
	$(KUBECTL) -n $(NS) rollout status deploy/vllm --timeout=15m
	$(KUBECTL) -n $(NS) rollout status deploy/doc-extractor --timeout=5m
	$(KUBECTL) -n $(NS) rollout status deploy/gateway --timeout=2m

smoke: ## One extraction through the gateway
	@curl -sf http://localhost:8088/v1/extract -H "Authorization: Bearer $(GATEWAY_API_KEY)" \
	  -H 'Content-Type: application/json' \
	  -d '{"document_id":"smoke","text":"Invoice no: 123\nSeller: ACME Ltd 1 Main St Springfield, IL 62701\nTotal $$ 10,00"}' \
	  | python3 -m json.tool

api-check: ## Verify the gateway with the official OpenAI SDK (models, chat, SSE, json_schema, auth)
	GATEWAY_API_KEY="$(GATEWAY_API_KEY)" infra/tools/check_openai_compat.py

status:
	$(KUBECTL) -n $(NS) get pods,svc,pvc -o wide

# ---------------------------------------------------------------- experiments
experiment: ## Run one project experiment: make experiment EXP=experiments/project/02-serving-parallelism
	experiments/lib/run_experiment.py $(EXP)

experiments: ## Run all project experiments
	@for e in experiments/project/*/; do experiments/lib/run_experiment.py $$e || exit 1; done
	$(KUBECTL) apply -k $(OVERLAY)

serving-bench: ## Serving benchmark suite (sweep, tuning, quantization, resilience)
	experiments/serving/bench/suite.sh

charts: ## Rebuild serving charts/tables and experiment reports from raw results
	experiments/serving/analysis/make_charts.py
	@for e in experiments/project/*/; do experiments/lib/run_experiment.py $$e --report-only; done
	experiments/lib/production_runs.py

# ---------------------------------------------------------------- quality gates
validate: ## Schema-validate every kustomization (incl. CRDs) + terraform
	@for o in project/deploy/overlays/* experiments/project/*/variants/* experiments/serving/variants/* observability/k8s; do \
	  printf "%-70s " $$o; kubectl kustomize $$o | kubeconform -strict -summary -schema-location default \
	  -schema-location '$(CRD_SCHEMAS)' - | tail -1 || exit 1; done
	$(MAKE) tf-validate

down:
	$(KUBECTL) delete -k $(OVERLAY) --ignore-not-found
