# Always target the local k3s cluster explicitly: never rely on the
# current kubectl context (it may point at a real cluster).
KUBECONFIG ?= /etc/rancher/k3s/k3s.yaml
KUBECTL    := kubectl --kubeconfig $(KUBECONFIG)
HELM       := helm --kubeconfig $(KUBECONFIG)
NS         := llm-serving
OVERLAY    ?= deploy/k8s/overlays/local

-include .env
export

.PHONY: up bootstrap secrets deploy prefetch wait status down smoke validate dashboard \
        autoscale-demo exclusive bench-sweep bench-resilience charts

up: secrets deploy prefetch wait smoke ## Full bring-up on the local k3s cluster

bootstrap: ## Cluster add-ons: GPU device plugin, Prometheus/Grafana, DCGM exporter
	KUBECONFIG=$(KUBECONFIG) scripts/cluster/bootstrap.sh

dashboard: ## Regenerate the Grafana dashboard JSON
	python3 scripts/dashboards/gen_dashboard.py
	$(KUBECTL) apply -k deploy/k8s/monitoring

secrets: ## Create/refresh secrets from .env (never committed)
	@test -f .env || { echo "copy .env.example to .env first"; exit 1; }
	@$(KUBECTL) create ns $(NS) --dry-run=client -o yaml | $(KUBECTL) apply -f - >/dev/null
	@$(KUBECTL) -n $(NS) create secret generic gateway-api-key \
	  --from-literal=GATEWAY_API_KEY="$(GATEWAY_API_KEY)" --dry-run=client -o yaml | $(KUBECTL) apply -f -
	@$(KUBECTL) -n $(NS) create secret generic hf-token \
	  --from-literal=HF_TOKEN="$(HF_TOKEN)" --dry-run=client -o yaml | $(KUBECTL) apply -f -

deploy: ## Apply manifests
	$(KUBECTL) apply -k $(OVERLAY)

prefetch: ## Wait for model weights to be on the PVC
	$(KUBECTL) -n $(NS) wait --for=condition=complete job/model-prefetch --timeout=20m

wait: ## Wait until vLLM has loaded the model and is Ready
	$(KUBECTL) -n $(NS) rollout status deploy/vllm --timeout=15m
	$(KUBECTL) -n $(NS) rollout status deploy/gateway --timeout=2m

autoscale-demo: ## Time-slice the GPU into 2 units and deploy the KEDA 1<->2 overlay
	$(KUBECTL) label node --all nvidia.com/device-plugin.config=timeslice --overwrite
	$(KUBECTL) -n $(NS) delete job model-prefetch --ignore-not-found
	$(MAKE) deploy OVERLAY=deploy/k8s/overlays/local-autoscale prefetch wait

exclusive: ## Back to 1 GPU = 1 replica and the main 3B deployment
	$(KUBECTL) -n $(NS) delete scaledobject vllm --ignore-not-found
	$(KUBECTL) label node --all nvidia.com/device-plugin.config=exclusive --overwrite
	$(KUBECTL) -n $(NS) delete job model-prefetch --ignore-not-found
	$(MAKE) deploy prefetch
	$(KUBECTL) -n $(NS) scale deploy vllm --replicas=1
	$(MAKE) wait

bench-sweep: ## Concurrency sweep 1..128 on ShareGPT (results/phase4-sweep-*)
	scripts/bench/sweep.sh results/phase4-sweep-3b-awq

bench-resilience: ## Kill the vLLM pod under load (graceful and forced)
	scripts/bench/resilience.py --kill-mode graceful --out results/phase4-resilience/graceful
	$(MAKE) wait
	scripts/bench/resilience.py --kill-mode force --out results/phase4-resilience/force

charts: ## Regenerate charts and results tables from raw results
	scripts/analysis/make_charts.py

smoke: ## One chat completion through the gateway
	@curl -sf http://localhost:8088/v1/chat/completions \
	  -H "Authorization: Bearer $(GATEWAY_API_KEY)" -H 'Content-Type: application/json' \
	  -d '{"model":"qwen2.5-3b-instruct","messages":[{"role":"user","content":"Reply with OK."}],"max_tokens":5}' \
	  && echo

status:
	$(KUBECTL) -n $(NS) get pods,svc,pvc -o wide

CRD_SCHEMAS := https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json
validate: ## Schema-validate every overlay incl. CRDs (KEDA, ServiceMonitor); no cluster needed
	@for o in deploy/k8s/overlays/* deploy/k8s/monitoring; do echo "== $$o"; \
	  kubectl kustomize $$o | kubeconform -strict -summary -schema-location default -schema-location '$(CRD_SCHEMAS)' - || exit 1; done

down:
	$(KUBECTL) delete -k $(OVERLAY) --ignore-not-found
