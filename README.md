# Home Assistant integration for Agentgateway (#901)

A generic Home Assistant custom integration for [agentgateway](https://agentgateway.dev):

1. **Assist conversation agent** — Home Assistant's Assist talks to any
   OpenAI-compatible LLM route your agentgateway exposes (`GET /v1/models`,
   `POST /v1/chat/completions`, including `tools`).
2. **Gateway sensors** — tokens, requests and latency from agentgateway's
   own Prometheus metrics: `agentgateway_gen_ai_client_token_usage`,
   `agentgateway_requests`, `agentgateway_gen_ai_server_request_duration`
   and `agentgateway_gen_ai_server_time_to_first_token`; plus, from a
   Prometheus source, the Enterprise-UI-parity groups (#928): error
   rate and errors by reason, requests and mean duration by route,
   MCP tool calls (`agentgateway_mcp_requests_total`), mean time per
   output token (`agentgateway_gen_ai_server_time_per_output_token`)
   and a requests / tokens / error-rate view per gateway.

Nothing here is specific to any one deployment: you give it your route URL,
your key, and where to read the metrics.

## Install

Copy `custom_components/agentgateway/` into
`<ha-config>/custom_components/agentgateway/` and restart Home
Assistant, then add the integration from Settings → Devices & Services
→ Add Integration → **Agentgateway**. Installing is one folder:
everything the integration runs, including its tested core client
(`agw_client.py`), lives inside the package (#930) — which is what
makes it installable by HACS as well.

(Alternatively, add it through HA's Marketplace "Add from link" — the
custom repository JSON must serve that folder.)

No pip requirements: `requests` ships with HA core, and `voluptuous` with
it.

## Setup

**Step 1 — LLM route.** Base URL ending in `/v1`, e.g.
`https://gateway.example/v1`, plus the bearer key the route expects (empty
if the route is open). The key travels only in the `Authorization` header;
it never appears in an exception message or log line. The flow calls
`GET /v1/models` once to prove the URL and key before accepting them.

**Step 2 — metrics (optional).** Pick a source:

- **Pod endpoints** — one or more `http://<host>:15020/metrics` URLs, one
  per line. Every agentgateway data-plane pod serves its metrics at
  `:15020/metrics`; several replicas sum into one view. Make that port
  reachable from Home Assistant (it is a plain HTTP GET, no auth).
- **Prometheus server** — for gateways whose pods are not reachable from
  HA: point at a Prometheus that already scrapes them. Sensors then read
  `increase()` values over the configured window (default 24 h).
- **Skip** — conversation only, no sensors.

The chosen source is polled once at setup; a source that answers nothing
is refused there rather than shown as zeros.

**Options** (three-dot menu on the integration entry): the **model**
(listed from the route), a **system prompt**, the **Home Assistant LLM
API** (`assist` gives the model HA's tools, `none` is plain chat),
**max tokens**, **temperature**, the metrics **poll interval**
(default 60 s), an optional **breakdown label**, and — Prometheus
source only (#928) — the query **window** (one of `1h`, `6h`, `24h`,
`7d`, default `24h`; it replaces the old hard-coded 24 h in every
query, and the per-minute values divide by the window's minutes),
**top N** (default 8: how many per-route, per-MCP-tool and per-gateway
sensors each group creates — values beyond the cap are not created),
and **LLM-only breakdown** (default on, see below). Saving options
reloads the entry, so a new poll interval or window takes effect at
once. Picking
a model is what turns the conversation agent on; the entity registers
itself as a conversation agent, so it appears in the agent list under
Settings → Voice Assistants. Turns are kept in HA's own conversation
history, so follow-ups see what was said before, and replies stream
to the chat/voice pipeline token by token (the route's SSE deltas go
through HA's chat-log delta stream).

**Breakdown label** (empty by default): name any metric label your
gateway carries — `agent` if you add one to the metrics the way this
lab does, `route`, `gen_ai_system`, anything. Tokens and requests are
then *also* grouped by that label's values, and the integration
creates one tokens sensor and one requests sensor per value seen
(`<value> tokens`, `<value> requests`) plus a `top <label>` sensor
whose state is the value with the most tokens. Samples without the
label group under `unknown`. Leave it empty and none of those sensors
exist.

**LLM-only breakdown** (on by default, Prometheus source): with it on,
the `<value> requests` sensors count only series with
`protocol="llm"` — the LLM traffic that breakdown label drew — instead
of ALL gateway traffic. Off, a label value that fronts a busy web
site or GitLab reads its full request count, which is not what the
tokens next to it say.

## Sensors

"Window" below means the options **window** (default 24 h → 1440
minutes); the endpoints source has no window.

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
| `<route> requests` and `<route> mean duration` (s) — top N routes by requests (#928) | — | window totals; `_sum`/`_count` ratio per route |
| `slowest route` — the route with the highest mean duration; the seconds are an attribute | — | same ratio |
| `tool <name> calls` — top N MCP tools by `tools/call` count (the serving `servers` are an attribute), and `top tool` (state: the tool; count and servers as attributes) | — | window `agentgateway_mcp_requests_total` increases |
| Mean time per output token (ms) | — | ratio of window increases ×1000 |
| `gateway <name> requests`, `gateway <name> tokens` (only where that gateway has token series) and `gateway <name> error rate` (%) — top N gateways by requests, each rate that gateway's own 5xx over its own requests ×100 (#928) | — | window totals grouped by the `gateway` label |

**Why no histogram quantiles:** the Enterprise UI's "slowest paths"
could tempt a `histogram_quantile` over
`agentgateway_request_duration_seconds_bucket`, but measured
2026-11-30 the quantile answers ~1e308 for long-running routes —
those requests pass the histogram's top bucket, and the quantile
extrapolates without bound past it. The integration only ever reads
the `_sum`/`_count` ratio: a mean over the window, which cannot
produce such a value.

**Nothing per-route, per-tool or per-gateway is lab-specific:** the
groups follow whatever the `route`, `resource`/`server` and `gateway`
labels your gateway carries; the sample values in `fixtures/` are
this lab's, the code hard-codes none of them.

A counter that goes down (a gateway replica restarted) makes that poll's
rate blank and restarts the baseline from that poll — rates never go
negative. A failed poll — including a Prometheus where every query
failed — marks the sensors **unavailable**, never zero. One failed
Prometheus query, or a query that matches no series, marks only **its
own group's** sensors unavailable (#928): the groups that answered
keep reporting.

**A note on the requests counter's name:** the pods serve
`agentgateway_requests` at `:15020`, but a Prometheus that parses the
scrape as OpenMetrics stores it as `agentgateway_requests_total`
(verified 2026-11-30: the bare-name query answers no series against
such a Prometheus). The integration accepts both spellings at
`:15020` and matches both in its Prometheus queries, so it works
whichever way your scrape stored it.

## Repo layout / testing

```
tools/ha-agentgateway/
├── agw_client.py            # loader only: execs the package copy by path
│                            #   so the suite can `import agw_client`
├── custom_components/agentgateway/   # the whole component, one folder:
│   ├── agw_client.py                  #   the core (chat + metrics, no
│   ...                                #   homeassistant imports) plus the
│                                      #   thin HA glue (config flow,
│                                      #   coordinator, sensors, conversation)
├── fixtures/                # recorded metrics text + Prometheus answers
│                            #   (fixtures/live/ = verbatim capture-tool
│                            #    answers from this lab's Prometheus)
└── test_*.py                # plain pytest, all HTTP stubbed
```

Run it like any tool in this repo: `python3 ci/per_tool_pytest.py
tools/ha-agentgateway` (CI runs it as its own matrix entry). The suite
needs no Home Assistant package and no network: the glue is compile- and
structure-checked, and everything that can behave without HA is tested
against `agw_client`.
