# observability/ — two lenses on one timeline

| Lens | Question | Sources |
|---|---|---|
| **System health** | Is the platform healthy and how hard is the GPU working? | vLLM `/metrics` (TTFT, ITL, E2E, queue, KV cache, preemptions, tokens/s), DCGM exporter (GPU util, memory, power, temperature), kube-state-metrics (replicas) |
| **Product quality** | Is the extraction good, and what does it cost? | doc-extractor `/metrics` (online proxies: valid-output rate, null fields, items/doc, tokens/doc, latency by stage) and the Pushgateway (offline EMS/ESS/SSS/DES + cost per experiment variant) |

Both dashboards show the experiment-run annotations written by `experiments/lib/run_experiment.py`,
so any chart can be read experiment by experiment.

```
observability/
  helm/                 kube-prometheus-stack (5 s scrape, lean single node), Pushgateway
  k8s/                  DCGM exporter DaemonSet, ServiceMonitors, dashboard ConfigMaps
  dashboards/           dashboards as code -> k8s/dashboards/*.json
  tools/                PromQL helpers (window averages, timeline export) used by experiments
```

```bash
make observability      # Prometheus :30090, Grafana :3000 (anonymous viewer), Pushgateway :30091
python3 observability/dashboards/gen_dashboards.py && kubectl apply -k observability/k8s
```

Notes:
- DCGM runs without requesting `nvidia.com/gpu`, so it never takes a GPU unit from inference.
  On WSL2 the core fields work; profiling counters are not validated there.
- Batch results go through the Pushgateway with `honorLabels` so experiment/variant labels
  survive; this is the standard pattern for job output, not for live services.
