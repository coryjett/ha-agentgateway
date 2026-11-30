# Sensors

Sensors depend on the metrics source chosen during [configuration](configuration.md).
"Window" means the **Window** option (default 24 h). The pod-endpoints source has no window: it
reports counters since the gateway started and rates since the previous poll.

| Sensor | Endpoints source | Prometheus source |
|---|---|---|
| Tokens `<type>` (`input`, `output`, `input_cache_read`, `input_cache_write`) | since-start counter | window total |
| Tokens per minute `<type>` | rate since the previous poll | window total / window minutes |
| Tokens `<model>` (one per `gen_ai_request_model` seen, created as models appear) | since-start counter | window total |
| Requests / Requests per minute | counter + rate | window total + rate |
| Mean time to first token | `_sum`/`_count` delta over the last poll | ratio of window increases |
| Mean request duration | same | same |
| `<value> tokens` / `<value> requests` (only with a breakdown label; one pair per label value seen; with LLM-only breakdown on, the requests count only `protocol="llm"`) | since-start counters | window totals |
| `top <label>` (only with a breakdown label) | label value with the most tokens; the count is an attribute | same |
| Error rate (%) | — | window 5xx / window requests, ×100 |
| Errors (a `by_reason` attribute) / Errors per minute | — | window 5xx total (by `reason`), / window minutes |
| `<route> requests` and `<route> mean duration` (s) — top N routes by requests | — | window totals; `_sum`/`_count` ratio per route |
| `slowest route` — the route with the highest mean duration; the seconds are an attribute | — | same ratio |
| `tool <name> calls` — top N MCP tools by `tools/call` count (the serving `servers` are an attribute), and `top tool` (state: the tool; count and servers as attributes) | — | window `agentgateway_mcp_requests_total` increases |
| Mean time per output token (ms) | — | ratio of window increases ×1000 |
| `gateway <name> requests`, `gateway <name> tokens` (only where that gateway has token series) and `gateway <name> error rate` (%) — top N gateways by requests, each rate that gateway's own 5xx over its own requests ×100 | — | window totals grouped by the `gateway` label |

Route, MCP-tool and gateway sensors follow whatever `route`, `resource`/`server` and `gateway`
labels your gateway's metrics carry. Nothing is hard-coded.

## Behaviour

- **Restarts.** When a counter goes down (a gateway replica restarted), that poll's rate is left
  blank and counting restarts from there. Rates are never negative.
- **Failures.** A failed poll marks the sensors **unavailable**, never zero. With Prometheus, a
  single failed query, or one that matches no series, marks only its own group unavailable; the
  other groups keep reporting.
- **Latency is a mean.** Durations are the `_sum`/`_count` ratio over the window. Histogram
  quantiles are not used: for long-running requests that overflow the top bucket they return
  meaningless values (around 1e308).
- **Counter names.** Gateway pods serve `agentgateway_requests`, while a Prometheus that parses
  the scrape as OpenMetrics stores `agentgateway_requests_total`. Both spellings are accepted.
