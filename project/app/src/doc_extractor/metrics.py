"""Prometheus metrics: online quality proxies next to latency and token usage.

Ground truth is not available in production, so the service exports signals
that move with quality: JSON/schema validity, null-field rates and item counts.
Offline accuracy against labels is measured by project/eval.
"""

from prometheus_client import Counter, Histogram, Info

PIPELINE = Info("extract_pipeline", "Active pipeline configuration")
REQUESTS = Counter("extract_requests_total", "Extraction requests by outcome", ["outcome"])
DURATION = Histogram(
    "extract_duration_seconds",
    "Time per stage",
    ["stage"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32),
)
TOKENS = Counter("extract_llm_tokens_total", "LLM tokens used by the service", ["type"])
NULL_FIELDS = Counter("extract_null_fields_total", "Header fields returned as null", ["field"])
ITEMS = Histogram(
    "extract_items_per_document", "Line items extracted per document", buckets=(0, 1, 2, 3, 5, 8, 13, 21, 34)
)
INPUT_CHARS = Histogram(
    "extract_input_chars",
    "Characters sent to the LLM after preprocessing",
    buckets=(100, 250, 500, 1000, 2000, 4000, 8000),
)
