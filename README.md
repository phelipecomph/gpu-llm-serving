# gpu-llm-serving

Production-style LLM serving on a single GPU: vLLM behind an OpenAI-compatible API on Kubernetes (k3s),
with Prometheus/Grafana observability (vLLM + DCGM metrics), queue-depth autoscaling, load tests,
resilience tests and a cost estimate.

> Work in progress. Results will be published here with measured numbers only, and assumptions stated.
