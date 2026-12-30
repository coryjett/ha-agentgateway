# Configuration

Add the integration from **Settings → Devices & services → Add integration → Agentgateway**.
Setup has two steps.

## 1. LLM route

| Field | Description |
|---|---|
| Base URL | An OpenAI-compatible route on your gateway, ending in `/v1` (for example `https://gateway.example/v1`). |
| API key | The bearer key the route expects. Leave it empty if the route is open. |
| Deployment mode | `standalone` (default) or `kubernetes`. |

The flow calls `GET /v1/models` once to check the URL and key. The key is sent only in the
`Authorization` header and never appears in logs or error messages.

The deployment mode only shapes the next step's defaults and help: a standalone gateway's stats
and admin servers sit on the route's host, so those fields pre-fill; in Kubernetes the pods are
elsewhere, so they start blank. Both metrics sources stay selectable in either mode.

## 2. Metrics source (optional)

| Source | When to use it |
|---|---|
| **Pod endpoints** | Home Assistant can reach the gateway pods. Enter one or more `http://<host>:15020/metrics` URLs, one per line; several replicas add up into one view. Plain HTTP GET, no auth. |
| **Prometheus server** | The pods are not reachable, but a Prometheus scrapes them. Sensors read `increase()` over the configured window. |
| **Skip** | Conversation agent only, no sensors. |

The source is polled once during setup. A source that returns nothing is rejected there instead of showing zeros.

### Admin API URL (optional)

Both metric sources also ask for an **Admin API URL**: the gateway's admin address
(`config.adminAddr`, conventionally port `15000`), pre-filled in standalone mode and blank in
Kubernetes. Set, it enables the config inventory sensors — `config binds`, `config routes`,
`config policies`, `config backends`, `config models` and `config synchronized` — read from the
admin API's `GET /config_dump`. By default the admin API listens only on `localhost`, on the
gateway's host or inside its pod, so it must be reachable from Home Assistant for those sensors
to exist; leave the field empty and they are never created. A configured admin API that is
unreachable marks only the inventory sensors unavailable.

## Options

Open the integration's **⋮ → Configure** menu. Saving reloads the entry, so changes apply at once.

| Option | Default | Description |
|---|---|---|
| Model | (none) | The model Assist uses, listed from the route. Picking one turns the conversation agent on; leaving it empty keeps it off. |
| System prompt | | Instructions sent with every conversation. |
| Home Assistant LLM API | `assist` | `assist` gives the model Home Assistant's tools and adds the API's own instructions to the system prompt; leaving it empty is plain chat. |
| Max tokens | 4096 | Reply length limit. |
| Temperature | 0.7 | Sampling temperature. |
| Poll interval | 60 s | How often metrics are read; at least 10 s. |
| Per-caller breakdown | off | Ticks the breakdown on or off. See [Per-caller breakdown](#per-caller-breakdown-optional). |
| Breakdown label | `agent` | The metric label to group by, while the breakdown is on. |
| Window | `24h` | Prometheus only: `1h`, `6h`, `24h` or `7d`. Per-minute values divide by the window's minutes. |
| Top N | 8 | Prometheus only: how many route, MCP-tool and gateway sensors each group creates. |
| LLM-only breakdown | on | Prometheus only: breakdown request counts include only `protocol="llm"` traffic. |

Once a model is set, the agent appears under **Settings → Voice assistants**. Conversation history
is kept by Home Assistant, so follow-up questions work, and replies stream token by token.

## Change settings later

**⋮ → Reconfigure** changes the deployment mode, the metrics source fields and the admin URL on
an existing entry — no delete-and-re-add, so the entry keeps its id and every sensor keeps its
entity id. The form comes up with the entry's current values; before saving, the metrics source
is polled once and a set admin URL must answer `GET /config_dump`, so a reconfigure cannot save
a source that would read as zeros. The route URL and API key are the entry's identity and are
not offered; changing those still means re-adding the integration.

## Per-caller breakdown (optional)

The breakdown is off by default: tick **Per-caller breakdown** and set **Breakdown label** to any
label your gateway's metrics carry, such as `route`, `gen_ai_system`, or one you add yourself
(the label field comes pre-filled with `agent`). Tokens and requests are then also grouped by
that label: the integration creates a `<value> tokens` and a `<value> requests` sensor for each
value it sees, plus a `top <label>` sensor naming the value with the most tokens. Turning the
checkbox off removes those sensors again.

Installs that set a breakdown label before the checkbox existed keep their sensors through the
upgrade: a saved non-empty label with no checkbox saved yet counts as enabled.

To see usage per caller, label traffic with API-key metadata in agentgateway. Give each API key
entry a caller name in its metadata:

```json
{"key": "<secret>", "metadata": {"agent": "<caller-name>"}}
```

Then copy that metadata onto the gateway's metrics. On Kubernetes, add it in the `frontend`
section of an `AgentgatewayPolicy` (the access-log part is optional):

```yaml
frontend:
  metrics:
    attributes:
      add:
        - name: agent
          expression: apiKey.agent
  accessLog:
    attributes:
      add:
        - name: agent
          expression: apiKey.agent
```

On a standalone gateway, add the same name and expression under `config.metrics.fields.add`.

Set **Breakdown label** to `agent`. Calls made without that metadata are grouped under `unknown`.
