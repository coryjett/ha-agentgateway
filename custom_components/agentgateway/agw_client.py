"""agw_client: the testable core of the Agentgateway Home Assistant
integration. Three halves in one module -- chat, metrics,
and the admin-API inventory -- and NO homeassistant imports: everything
here runs and is tested with plain pytest.

Chat half: talk to any OpenAI-compatible LLM route agentgateway serves.
base_url ends at /v1; the route answers GET <base>/models and POST
<base>/chat/completions. list_models, build_request (HA llm.Tool
objects — attributes, voluptuous parameters through probatio — and
dict specs both become OpenAI {"type":"function",...} bodies),
parse_response, stream_events
(SSE lines -> events as they arrive: ("text", delta) per content
delta, one ("tool_calls", ...) once the calls are assembled across
chunks), parse_stream (stream_events collected to (text, tool_calls)),
chat, chat_stream and chat_stream_events (the lazy event generator the
conversation agent streams on).

Metrics half: agentgateway's own Prometheus metrics, two sources behind
one output shape. The data-plane pods each serve text at
:15020/metrics (parse_prometheus_text + summarize_metrics: all-time
counters summed across endpoints, plus per-minute rates between polls);
a Prometheus server that already scrapes the gateways is the
alternative for pods HA cannot reach (prometheus_query +
summarize_prometheus: increases over the configured window -- 1h/6h/
24h/7d, default 24h -- and the totals divided by the window's
minutes for the rates). Both return the same core dict: tokens by
gen_ai_token_type, tokens per gen_ai_request_model, requests, mean
time-to-first-token and mean request duration, and per-minute rates.
A counter that went DOWN (a pod restart) makes that poll's rate
None -- the baseline restarts from that poll, it never goes negative.
An empty Prometheus result vector is None (unavailable), never 0.0.
The requests counter is matched under both spellings: the pods serve
agentgateway_requests, a Prometheus scraping it as OpenMetrics stores
agentgateway_requests_total. With the optional breakdown_label, both
summarizers also group tokens and requests by that label's values
(missing label -> "unknown") and name the top value.

The Prometheus source adds the error-rate, route, MCP-tool and
per-gateway groups: error rate, errors by reason, requests and mean
duration per route (plus the slowest route), MCP tool calls per tool
(plus the top tool), mean time per output token, and requests /
tokens / error rate per gateway -- each group capped at top_n
values, biggest first, and each query built through the promql_*
builders with the chosen window. Mean durations are ratios of
increases, never histogram_quantile: the quantile answers ~1e308
for long-running routes -- from inside the +Inf bucket, or
interpolating inside the gateway's float-max-sized top finite
bucket (measured 2026-12-01).

Everything all three halves read is open-source agentgateway:
the metric families above plus
`agentgateway_gen_ai_client_cost_usd_total`
(cost, total and per model over the window) and the
`agentgateway_config_synchronized` gauge, the request-duration
histogram for a clamped per-route p95 (a quantile that runs away --
into the +Inf bucket or the gateway's float-max-sized top bucket --
reports the largest usable finite bucket bound with capped=True, a
"> x seconds" reading, never ~1e308), and the admin API's
`GET /config_dump`, whose stores give the inventory counts (binds,
routes, policies, backends, models) in both deployment modes.

The API key travels only in the Authorization header. It never reaches
an exception message, a log line or a repr: error text carries the URL
and the HTTP status only, never a response body (a gateway body can
echo request details), and the requests exception behind a ConnectError
is dropped with `raise ... from None` because it embeds the request --
headers included.
"""
import json
import math
import time

import requests

# Seconds for the metrics and model-list reads. A route or a metrics
# endpoint that does not answer in this long is down for our purposes;
# ConnectError then turns the sensors unavailable rather than hanging
# the poll. Chat reads are different: a model can think far longer than
# this before its first streamed token, so they get their own, longer
# read timeout (CHAT_READ_TIMEOUT below).
DEFAULT_TIMEOUT = 10.0

# Read timeout for the chat POSTs (chat, chat_stream,
# chat_stream_events): a streamed answer stays open while the model
# works, and 10 s would cut off a turn that is merely thinking
# (review).
CHAT_READ_TIMEOUT = 120.0

# The metric families agentgateway emits (measured 2026-11-30 on the
# lab gateway; the names are agentgateway's, not this lab's).
TOKEN_USAGE = "agentgateway_gen_ai_client_token_usage"
REQUEST_DURATION = "agentgateway_gen_ai_server_request_duration"
TIME_TO_FIRST_TOKEN = "agentgateway_gen_ai_server_time_to_first_token"
REQUESTS = "agentgateway_requests"
# The gateway-wide request duration histogram ("slowest paths").
# Distinct from REQUEST_DURATION, which times the LLM requests; the
# route queries below read it for the slowest-paths view and,
# through its _bucket series, for the clamped per-route p95.
# Verified 2026-11-30 against this lab's Prometheus.
REQUEST_DURATION_SECONDS = "agentgateway_request_duration_seconds"
# The MCP request counter. Verified 2026-11-30 with the _total
# spelling: sum by (resource, server) (increase(...{method=
# "tools/call"}[24h])) answers web_search 365, fetch_url 211,
# grep_repo 141 and so on.
MCP_REQUESTS_TOTAL = "agentgateway_mcp_requests_total"
# The per-output-token timer: ratio of increases, verified
# 2026-11-30 (0.008 s in this lab).
TIME_PER_OUTPUT_TOKEN = "agentgateway_gen_ai_server_time_per_output_token"
# The spend counter and the config-synchronization gauge. Both
# are open-source agentgateway families (agentgateway's
# schema/metrics.md, checked 2026-11-30): cost carries the
# gen_ai_request_model label, so spend reads per model as well as in
# total; the gauge is 1 when the gateway has its config applied.
COST = "agentgateway_gen_ai_client_cost_usd_total"
CONFIG_SYNCHRONIZED = "agentgateway_config_synchronized"
# The requests counter's OTHER spelling. The pods' :15020 text serves
# the bare name (measured 2026-11-30, fixtures/metrics_15020.txt), but
# a Prometheus that parsed the scrape as OpenMetrics normalizes
# counters to the _total suffix: this lab's Prometheus stores
# agentgateway_requests_total and the bare-name query answers an EMPTY
# vector (measured 2026-11-30, fixtures/live/prom_requests_total.json
# and prom_requests_bare_empty.json). Both spellings are accepted at
# :15020 and matched by the Prometheus queries; they can never
# describe the same scrape, so neither can double-count.
REQUESTS_TOTAL = REQUESTS + "_total"

# Grouped under this when a sample or series lacks the breakdown label
# (brief: "Missing label on a sample = grouped under unknown").
BREAKDOWN_UNKNOWN = "unknown"

# The Prometheus query window: the options flow offers these
# four, default 24 h. The minutes are what the per-minute values
# (rates, errors per minute) divide the window totals by.
PROM_WINDOWS = {"1h": 60, "6h": 360, "24h": 1440, "7d": 10080}
DEFAULT_WINDOW = "24h"
# How many per-value sensors each per-route / per-tool / per-gateway
# group creates; values beyond the cap are not created.
DEFAULT_TOP_N = 8
# The p95 clamp threshold: measured 2026-11-30 and again
# 2026-12-01 (fixtures/live/prom_route_p95_trap_routes.json), a
# histogram_quantile over the duration histogram answers ~1e308 for
# long-running routes -- the quantile extrapolates without bound
# inside +Inf, and the gateway also serves a float-max-sized TOP
# FINITE le (a 300+ digit label), inside which the quantile
# interpolates to ~1e308 as well. A quantile at or above this is
# read as "beyond the usable histogram": the sensor reports the
# route's largest finite bucket bound BELOW this threshold with
# capped=True instead -- a "> x" reading, never a ~1e300 one.
P95_CLAMP_THRESHOLD = 1e300


def _bad_window(window):
    return ValueError("not a query window: %r (pick one of %s)"
                      % (window, ", ".join(sorted(PROM_WINDOWS))))


def window_minutes(window):
    """The minutes in a query window — what the per-minute values
    divide by. Refuses a window the options flow does not offer (the
    same rule as _window_clause): dividing a 1 h total by a silent
    1440 is a wrong number, not a missing one."""
    if window not in PROM_WINDOWS:
        raise _bad_window(window)
    return PROM_WINDOWS[window]


def _window_clause(window):
    """The `[W]` clause of a query, refusing a window the options flow
    does not offer: a typo would make EVERY query answer HTTP 400 and
    every sensor sit unavailable with no hint what the problem was."""
    if window not in PROM_WINDOWS:
        raise _bad_window(window)
    return "[%s]" % window


# The Prometheus-source queries, all built with the chosen window
# (the hard-coded 24 h became the `window` option, and these
# builders are the only way to get a query). The ratio-of-increases
# shape for the means is what a mean over the window means: sum of
# deltas over count of deltas. The PROMQL_* constants are the
# default-window answers, pinned by the suite and by fixtures/live/.
def promql_token_types(window=DEFAULT_WINDOW):
    return ("sum by (gen_ai_token_type) (increase(%s_sum%s))"
            % (TOKEN_USAGE, _window_clause(window)))


def promql_model_tokens(window=DEFAULT_WINDOW):
    return ("sum by (gen_ai_request_model) (increase(%s_sum%s))"
            % (TOKEN_USAGE, _window_clause(window)))


# The counter name as a UNION of both spellings (see REQUESTS_TOTAL):
# verified 2026-11-30 against this lab's Prometheus, which answers it
# with one series while the brief's bare-name query answers none
# (fixtures/live/prom_requests_union.json). Every query below that
# counts requests carries the same union.
def promql_requests(window=DEFAULT_WINDOW):
    return ('sum(increase({__name__=~"%s|%s"}%s))'
            % (REQUESTS, REQUESTS_TOTAL, _window_clause(window)))


def promql_ttft(window=DEFAULT_WINDOW):
    w = _window_clause(window)
    return ("sum(increase(%s_sum%s)) / sum(increase(%s_count%s))"
            % (TIME_TO_FIRST_TOKEN, w, TIME_TO_FIRST_TOKEN, w))


def promql_duration(window=DEFAULT_WINDOW):
    w = _window_clause(window)
    return ("sum(increase(%s_sum%s)) / sum(increase(%s_count%s))"
            % (REQUEST_DURATION, w, REQUEST_DURATION, w))


PROMQL_TOKEN_TYPES = promql_token_types()
PROMQL_MODEL_TOKENS = promql_model_tokens()
PROMQL_REQUESTS = promql_requests()
PROMQL_TTFT = promql_ttft()
PROMQL_DURATION = promql_duration()


# Prometheus queries for the optional breakdown label: the same
# token/request totals grouped by one more label the user's gateway
# carries (this lab adds an `agent` label to its metrics; any
# name works). Call them through promql_breakdown_* below, which
# refuse a label name PromQL could not parse.
def is_valid_label_name(label):
    """True for a Prometheus label name: letters, digits and
    underscores, not starting with a digit. The options flow validates
    with this so a typo is caught there, not as an unreachable
    breakdown forever."""
    if not label:
        return False
    if not (label[0].isalpha() or label[0] == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in label)


def promql_breakdown_tokens(label, window=DEFAULT_WINDOW):
    if not is_valid_label_name(label):
        raise ValueError("not a Prometheus label name: %r" % label)
    return ("sum by (%s) (increase(%s_sum%s))"
            % (label, TOKEN_USAGE, _window_clause(window)))


def promql_breakdown_requests(label, window=DEFAULT_WINDOW,
                              llm_only=False):
    """The requests total grouped by the breakdown label. With
    `llm_only` only series with protocol="llm" count: without
    it the per-value requests sensors count ALL gateway traffic —
    web sites, GitLab — which is why a busy agent label can read more
    than the tokens it actually moved."""
    if not is_valid_label_name(label):
        raise ValueError("not a Prometheus label name: %r" % label)
    protocol = ',protocol="llm"' if llm_only else ""
    return ('sum by (%s) (increase({__name__=~"%s|%s"%s}%s))'
            % (label, REQUESTS, REQUESTS_TOTAL, protocol,
               _window_clause(window)))


# The extra Prometheus queries: error rate, errors by
# reason, requests and mean duration by route, MCP tool calls, mean
# time per output token, and the same three traffic views per
# gateway. Every one was run against the live Prometheus 2026-11-30
# (the sample values are in the fixtures' _note fields).
def promql_error_rate(window=DEFAULT_WINDOW):
    """The 5xx share of all requests, 0..1; the sensor reads it ×100.
    A window with no requests at all answers NaN, and _vector_values
    drops non-finite values, so a gateway nobody queried reads
    unavailable rather than 0%."""
    w = _window_clause(window)
    return ('sum(increase({__name__=~"%s|%s",status=~"5.."}%s)) '
            '/ sum(increase({__name__=~"%s|%s"}%s))'
            % (REQUESTS, REQUESTS_TOTAL, w, REQUESTS, REQUESTS_TOTAL, w))


def promql_errors_by_reason(window=DEFAULT_WINDOW):
    """The 5xx counted by `reason` (Upstream, UpstreamFailure,
    NoHealthyBackend, Timeout, ...)."""
    return ('sum by (reason) (increase({__name__=~"%s|%s",'
            'status=~"5.."}%s))'
            % (REQUESTS, REQUESTS_TOTAL, _window_clause(window)))


def promql_route_requests(window=DEFAULT_WINDOW):
    return ('sum by (route) (increase({__name__=~"%s|%s"}%s))'
            % (REQUESTS, REQUESTS_TOTAL, _window_clause(window)))


def promql_route_duration(window=DEFAULT_WINDOW):
    """The mean duration per route — NEVER histogram_quantile:
    measured 2026-11-30, the quantile answers ~1e308 for
    long-running routes because their requests pass the top bucket of
    the gateway's duration histogram. A ratio of increases cannot."""
    w = _window_clause(window)
    return ("sum by (route) (increase(%s_sum%s)) "
            "/ sum by (route) (increase(%s_count%s))"
            % (REQUEST_DURATION_SECONDS, w, REQUEST_DURATION_SECONDS, w))


def promql_mcp_tools(window=DEFAULT_WINDOW):
    """MCP tool calls by tool (`resource`) and the MCP server
    (`server`) that serves it."""
    return ('sum by (resource, server) '
            '(increase(%s{method="tools/call"}%s))'
            % (MCP_REQUESTS_TOTAL, _window_clause(window)))


def promql_time_per_output_token(window=DEFAULT_WINDOW):
    w = _window_clause(window)
    return ("sum(increase(%s_sum%s)) / sum(increase(%s_count%s))"
            % (TIME_PER_OUTPUT_TOKEN, w, TIME_PER_OUTPUT_TOKEN, w))


def promql_gateway_requests(window=DEFAULT_WINDOW):
    return ('sum by (gateway) (increase({__name__=~"%s|%s"}%s))'
            % (REQUESTS, REQUESTS_TOTAL, _window_clause(window)))


def promql_gateway_tokens(window=DEFAULT_WINDOW):
    return ("sum by (gateway) (increase(%s_sum%s))"
            % (TOKEN_USAGE, _window_clause(window)))


def promql_gateway_errors(window=DEFAULT_WINDOW):
    return ('sum by (gateway) (increase({__name__=~"%s|%s",'
            'status=~"5.."}%s))'
            % (REQUESTS, REQUESTS_TOTAL, _window_clause(window)))


# The open-source additions: cost, the config-synchronization
# gauge, and the per-route p95. Every family here is one an
# open-source agentgateway serves (its schema/metrics.md), in both
# deployment modes.
def promql_cost_total(window=DEFAULT_WINDOW):
    return "sum(increase(%s%s))" % (COST, _window_clause(window))


def promql_cost_by_model(window=DEFAULT_WINDOW):
    return ("sum by (gen_ai_request_model) (increase(%s%s))"
            % (COST, _window_clause(window)))


def promql_config_synchronized():
    """The config-synchronization gauge: min across the gateways, so
    one replica that never synced its config reads 0. A gauge of the
    current state — no window clause."""
    return "min(%s)" % CONFIG_SYNCHRONIZED


def promql_route_p95(window=DEFAULT_WINDOW):
    """The p95 request duration per route. Unlike the mean
    duration (a ratio of increases, see promql_route_duration), this
    IS a histogram_quantile — which is exactly why its answer is
    clamped downstream: long-running routes answer ~1e308 (their
    quantile interpolates inside the +Inf bucket or inside the
    gateway's float-max-sized top finite bucket, measured
    2026-12-01), and summarize_prometheus replaces that with the
    usable bucket bound, capped (see P95_CLAMP_THRESHOLD)."""
    return ('histogram_quantile(0.95, sum by (route, le) '
            '(increase(%s_bucket%s)))'
            % (REQUEST_DURATION_SECONDS, _window_clause(window)))


def promql_route_buckets(window=DEFAULT_WINDOW):
    """The same histogram's bucket increases by route and `le`: the
    source of the largest finite bucket bound the p95 clamp
    reports."""
    return ('sum by (route, le) (increase(%s_bucket%s))'
            % (REQUEST_DURATION_SECONDS, _window_clause(window)))


class GatewayError(Exception):
    """Base for everything this module raises. Messages carry the URL
    and the status only -- never the API key, never a response body."""


class AuthError(GatewayError):
    """HTTP 401/403: the route or metrics endpoint rejected the key."""


class ConnectError(GatewayError):
    """Network failure, or an answer that is not JSON where JSON was
    required."""


class ResponseError(GatewayError):
    """A well-delivered answer with bad content: a non-2xx that is not
    an auth problem, a payload with the wrong shape, or tool-call
    arguments that are not valid JSON."""


def _headers(api_key):
    return {"Authorization": "Bearer %s" % api_key} if api_key else {}


def _request(method, url, session, api_key=None, body=None, params=None,
             stream=False):
    """One HTTP call, translated into this module's errors. The
    requests exception is dropped (`from None`): its repr embeds the
    PreparedRequest, headers -- the key -- included."""
    try:
        if method == "GET":
            resp = session.get(url, headers=_headers(api_key),
                               params=params, timeout=DEFAULT_TIMEOUT)
        else:
            # every POST here is a /chat/completions call: its read
            # gets CHAT_READ_TIMEOUT, not the metrics timeout
            resp = session.post(url, json=body, headers=_headers(api_key),
                                params=params, stream=stream,
                                timeout=CHAT_READ_TIMEOUT)
    except requests.RequestException as exc:
        raise ConnectError("cannot reach %s (%s)"
                           % (url, type(exc).__name__)) from None
    if resp.status_code in (401, 403):
        raise AuthError("%s: HTTP %d (check the API key)"
                        % (url, resp.status_code))
    if resp.status_code >= 400:
        raise ResponseError("%s: HTTP %d" % (url, resp.status_code))
    return resp


def _json_or_raise(resp, url):
    try:
        return resp.json()
    except ValueError:
        # requests' JSONDecodeError is a ValueError; the body may carry
        # request echoes, so it never goes into the message.
        raise ConnectError("%s answered non-JSON (HTTP %d)"
                           % (url, resp.status_code)) from None


# ---------------------------------------------------------------------------
# chat
# ---------------------------------------------------------------------------

def list_models(base_url, api_key, session):
    """GET <base>/models -> the model ids, sorted. This is the setup
    probe: it proves the base URL is an OpenAI-compatible route and the
    key works."""
    url = base_url.rstrip("/") + "/models"
    data = _json_or_raise(_request("GET", url, session, api_key), url)
    try:
        return sorted(m["id"] for m in data["data"])
    except (KeyError, TypeError):
        raise ResponseError("%s answered JSON without a data list of "
                            "models" % url) from None


def _openai_tool(tool):
    """One tool -> the OpenAI function form.

    Two shapes. A dict (tests, hand-written specs): name, description,
    and parameters or input_schema already as JSON. Or HA's
    llm.Tool object: name/description/parameters are ATTRIBUTES, and
    parameters is a voluptuous schema, which probatio (an HA core
    dependency, requirements.txt) converts to JSON Schema. Reading an
    llm.Tool with tool.get(...) raises AttributeError -- it is not a
    mapping."""
    if isinstance(tool, dict):
        name = tool.get("name")
        description = tool.get("description")
        params = tool.get("parameters") or tool.get("input_schema") or {}
    else:
        name = tool.name
        description = tool.description
        params = tool.parameters
        if not isinstance(params, dict):
            import probatio
            params = probatio.to_openapi(params)
    fn = {"name": name, "parameters": params}
    if description:
        fn["description"] = description
    return {"type": "function", "function": fn}


def build_request(model, messages, prompt=None, tools=None,
                  max_tokens=None, temperature=None, stream=True):
    """The OpenAI chat body. `messages` are dicts already close to the
    OpenAI form; a tool result may arrive as HA's
    {"role":"tool_result","tool_call_id":...,"content":...} and comes
    out as OpenAI's {"role":"tool",...}. HA-style tools become
    {"type":"function","function":{...}}."""
    out = []
    if prompt:
        out.append({"role": "system", "content": prompt})
    for msg in messages:
        role = msg.get("role")
        if role == "tool_result":
            out.append({"role": "tool",
                        "tool_call_id": msg.get("tool_call_id", ""),
                        "content": str(msg.get("content", ""))})
            continue
        entry = {"role": role, "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            entry["tool_calls"] = [
                {"id": tc.get("id", ""),
                 "type": "function",
                 "function": {"name": tc.get("name", ""),
                              "arguments": json.dumps(
                                  tc.get("arguments") or {})}}
                for tc in msg["tool_calls"]]
        out.append(entry)
    body = {"model": model, "messages": out, "stream": bool(stream)}
    if tools:
        body["tools"] = [_openai_tool(t) for t in tools]
        body["tool_choice"] = "auto"
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if temperature is not None:
        body["temperature"] = temperature
    return body


def _parse_args(raw, name=""):
    """Tool-call arguments arrive as a JSON string; they must come out
    a dict. Bad JSON is a ResponseError -- a half-parsed tool call must
    never reach HA's tool execution."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except ValueError:
        raise ResponseError("tool call arguments are not valid JSON%s"
                            % ((" for " + name) if name else "")) from None
    if not isinstance(value, dict):
        raise ResponseError("tool call arguments are not a JSON object%s"
                            % ((" for " + name) if name else ""))
    return value


def parse_response(body):
    """A parsed /chat/completions answer -> (text, tool_calls).
    tool_calls entries are {"id","name","arguments"} with arguments
    already JSON-parsed."""
    try:
        choice = body["choices"][0]
    except (KeyError, IndexError, TypeError):
        raise ResponseError("chat completion answer has no choices[0]") \
            from None
    msg = choice.get("message") or {}
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        name = fn.get("name") or ""
        calls.append({"id": tc.get("id") or "",
                      "name": name,
                      "arguments": _parse_args(fn.get("arguments"), name)})
    return msg.get("content") or "", calls


def stream_events(lines):
    """SSE lines (str or bytes, as requests' iter_lines yields them)
    -> events, yielded as they arrive: ("text", delta) for every
    content delta, and one ("tool_calls", [call, ...]) event once the
    stream has ended and the calls are assembled. A tool call can be
    split across chunks -- id and name on the first, argument
    fragments after -- and is assembled per `index`. The stream must
    end with `data: [DONE]`; a stream that stops short is a truncated
    answer, not a complete one: the deltas it
    did carry come out first, then the ResponseError says the answer
    was cut short, and the collector below never returns a partial
    one. This generator is what lets the conversation agent stream
    the reply to HA token by token (review)."""
    calls = {}
    done = False
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        line = line.strip()
        if not line or not line.startswith("data:"):
            continue  # blank keep-alives, comments, event: lines
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            done = True
            break
        try:
            chunk = json.loads(payload)
        except ValueError:
            raise ResponseError("stream chunk is not valid JSON") from None
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                yield ("text", delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(
                    tc.get("index", len(calls)),
                    {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
    if not done:
        raise ResponseError("stream ended without [DONE]")
    assembled = []
    for index in sorted(calls):
        slot = calls[index]
        assembled.append({"id": slot["id"],
                          "name": slot["name"],
                          "arguments": _parse_args(slot["arguments"],
                                                   slot["name"])})
    if assembled:
        yield ("tool_calls", assembled)


def parse_stream(lines):
    """SSE lines -> (text, tool_calls): stream_events collected. One
    implementation, not two; the conversation agent streams on
    stream_events itself."""
    text_parts = []
    calls = []
    for kind, payload in stream_events(lines):
        if kind == "text":
            text_parts.append(payload)
        else:
            calls = payload
    return "".join(text_parts), calls


def chat(base_url, api_key, session, body):
    """One non-streaming POST /chat/completions -> (text, tool_calls)."""
    url = base_url.rstrip("/") + "/chat/completions"
    body = dict(body, stream=False)
    data = _json_or_raise(
        _request("POST", url, session, api_key, body=body), url)
    return parse_response(data)


def chat_stream(base_url, api_key, session, body):
    """One streaming POST /chat/completions -> (text, tool_calls), the
    SSE lines read through parse_stream."""
    url = base_url.rstrip("/") + "/chat/completions"
    body = dict(body, stream=True)
    resp = _request("POST", url, session, api_key, body=body, stream=True)
    return parse_stream(resp.iter_lines())


def chat_stream_events(base_url, api_key, session, body):
    """One streaming POST /chat/completions -> a generator of
    stream_events events over the response's SSE lines. The lines are
    read lazily, so a caller sees each text delta as it arrives -- the
    conversation agent's token-by-token path to HA (review)."""
    url = base_url.rstrip("/") + "/chat/completions"
    body = dict(body, stream=True)
    resp = _request("POST", url, session, api_key, body=body, stream=True)
    yield from stream_events(resp.iter_lines())


# ---------------------------------------------------------------------------
# metrics: source 1 -- the pods' :15020/metrics text
# ---------------------------------------------------------------------------

class Sample:
    """One exposition-format sample: name, labels dict, float value."""
    __slots__ = ("name", "labels", "value")

    def __init__(self, name, labels, value):
        self.name = name
        self.labels = labels
        self.value = value

    def __repr__(self):
        return "Sample(%s, %r, %r)" % (self.name, self.labels, self.value)


def _split_sample_line(line):
    """name, labels dict, value-string for one line. Hand-scanned, not
    one regex: a quoted label value may contain `}` and spaces, and the
    escapes Prometheus uses (\\", \\\\, \\n) must come back as the real
    characters."""
    i = 0
    while i < len(line) and line[i] not in "{ \t":
        i += 1
    name = line[:i]
    labels = {}
    if i < len(line) and line[i] == "{":
        i += 1
        while i < len(line):
            if line[i] in " \t}":
                break
            j = i
            while j < len(line) and line[j] not in "= \t":
                j += 1
            key = line[i:j]
            if j >= len(line) or line[j] != "=":
                raise ResponseError("metrics line has a label without a "
                                    "value: %r" % line)
            j += 1
            if j >= len(line) or line[j] != '"':
                raise ResponseError("metrics line has an unquoted label "
                                    "value: %r" % line)
            j += 1
            chars = []
            closed = False
            while j < len(line):
                ch = line[j]
                if ch == "\\" and j + 1 < len(line):
                    nxt = line[j + 1]
                    chars.append({"n": "\n", "\\": "\\", '"': '"'}.get(
                        nxt, "\\" + nxt))
                    j += 2
                    continue
                if ch == '"':
                    closed = True
                    j += 1
                    break
                chars.append(ch)
                j += 1
            if not closed:
                raise ResponseError("metrics line has an unterminated "
                                    "quoted value: %r" % line)
            labels[key] = "".join(chars)
            i = j
            while i < len(line) and line[i] == ",":
                i += 1
        if i < len(line) and line[i] == "}":
            i += 1  # the label block's closing brace is not part of the value
    rest = line[i:].strip()
    return name, labels, rest


def parse_prometheus_text(text):
    """The Prometheus exposition format -> a list of Sample. `#` lines
    (HELP/TYPE) and blanks are ignored; non-finite values (NaN, +Inf)
    are skipped -- a NaN token count summarized into a total would
    poison every sensor downstream."""
    samples = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, labels, rest = _split_sample_line(line)
        try:
            value = float(rest)
        except ValueError:
            raise ResponseError("metrics line has a non-numeric value: "
                                "%r" % line) from None
        if not math.isfinite(value):
            continue
        samples.append(Sample(name, labels, value))
    return samples


def summarize_metrics(samples_by_endpoint, previous=None, now=None,
                      breakdown_label=None):
    """Samples from one or more :15020/metrics endpoints (several
    gateway replicas sum into one view) -> the shared metrics dict.

    `previous` is the dict from the previous poll; its counters give
    the per-minute rates and the window means. `now` is a seam for the
    tests -- the coordinator calls this without it, on the wall clock.

    `breakdown_label` (empty/None = off): when set to a label
    name the gateway carries, tokens and requests are ALSO grouped by
    that label's values -- breakdown_tokens, breakdown_requests and
    their rates, plus top_breakdown, the value with the most tokens.
    A sample without the label groups under BREAKDOWN_UNKNOWN. When
    off, none of those keys appear at all.

    A current total below the previous one means a counter reset (a
    pod restarted): that poll's rate is None and the baseline restarts
    from this poll's totals, so a rate never goes negative."""
    if now is None:
        now = time.time()
    breakdown = bool(breakdown_label)
    token_totals = {}
    model_totals = {}
    requests_total = 0.0
    breakdown_token_totals = {}
    breakdown_request_totals = {}
    sums = {TIME_TO_FIRST_TOKEN: 0.0, REQUEST_DURATION: 0.0}
    counts = {TIME_TO_FIRST_TOKEN: 0.0, REQUEST_DURATION: 0.0}
    # the spend counter (since-start here, like every other
    # endpoints counter) and the config-synchronization gauge
    cost_seen = False
    cost_total = 0.0
    cost_by_model = {}
    sync_values = []
    for _url, samples in samples_by_endpoint.items():
        for s in samples:
            if s.name == TOKEN_USAGE + "_sum":
                ttype = s.labels.get("gen_ai_token_type")
                if ttype:
                    token_totals[ttype] = \
                        token_totals.get(ttype, 0.0) + s.value
                model = s.labels.get("gen_ai_request_model")
                if model:
                    model_totals[model] = \
                        model_totals.get(model, 0.0) + s.value
                if breakdown:
                    bkey = s.labels.get(breakdown_label) or BREAKDOWN_UNKNOWN
                    breakdown_token_totals[bkey] = \
                        breakdown_token_totals.get(bkey, 0.0) + s.value
            elif s.name in (REQUESTS, REQUESTS_TOTAL):
                # both spellings (see REQUESTS_TOTAL); one scrape uses
                # one of them, never both
                requests_total += s.value
                if breakdown:
                    bkey = (s.labels.get(breakdown_label)
                            or BREAKDOWN_UNKNOWN)
                    breakdown_request_totals[bkey] = \
                        breakdown_request_totals.get(bkey, 0.0) + s.value
            elif s.name == COST:
                cost_seen = True
                cost_total += s.value
                model = s.labels.get("gen_ai_request_model")
                if model:
                    cost_by_model[model] = \
                        cost_by_model.get(model, 0.0) + s.value
            elif s.name == CONFIG_SYNCHRONIZED:
                sync_values.append(s.value)
            elif s.name.startswith((TIME_TO_FIRST_TOKEN + "_sum",
                                    TIME_TO_FIRST_TOKEN + "_count",
                                    REQUEST_DURATION + "_sum",
                                    REQUEST_DURATION + "_count")):
                family = (TIME_TO_FIRST_TOKEN
                          if s.name.startswith(TIME_TO_FIRST_TOKEN)
                          else REQUEST_DURATION)
                if s.name.endswith("_sum"):
                    sums[family] += s.value
                else:
                    counts[family] += s.value

    prev = (previous or {}).get("counters") or {}
    minutes = None
    if prev.get("last_poll") is not None:
        minutes = (now - prev["last_poll"]) / 60.0

    def rate(current, before):
        if minutes is None or minutes <= 0 or before is None:
            return None
        if current < before:
            return None  # counter reset: restart the baseline, never go negative
        return (current - before) / minutes

    token_rates = {t: rate(v, (prev.get("token_sum") or {}).get(t))
                   for t, v in token_totals.items()}
    model_rates = {m: rate(v, (prev.get("model_sum") or {}).get(m))
                   for m, v in model_totals.items()}
    breakdown_token_rates = {
        v: rate(t, (prev.get("breakdown_token_sum") or {}).get(v))
        for v, t in breakdown_token_totals.items()}
    breakdown_request_rates = {
        v: rate(t, (prev.get("breakdown_requests_sum") or {}).get(v))
        for v, t in breakdown_request_totals.items()}

    def window_mean(family):
        psum = (prev.get(family) or {}).get("sum")
        pcount = (prev.get(family) or {}).get("count")
        if psum is None or pcount is None:
            return None
        dsum = sums[family] - psum
        dcount = counts[family] - pcount
        if dsum < 0 or dcount <= 0:
            return None  # reset, or nothing measured in this window
        return dsum / dcount

    top_breakdown = None
    if breakdown and breakdown_token_totals:
        top_value = max(breakdown_token_totals,
                        key=lambda v: breakdown_token_totals[v])
        top_breakdown = {"label": breakdown_label, "value": top_value,
                         "tokens": breakdown_token_totals[top_value]}

    result = {
        "source": "endpoints",
        "tokens": token_totals,
        "token_rates": token_rates,
        "models": model_totals,
        "model_rates": model_rates,
        "requests": requests_total,
        "request_rate": rate(requests_total, prev.get("requests")),
        "mean_ttft": window_mean(TIME_TO_FIRST_TOKEN),
        "mean_duration": window_mean(REQUEST_DURATION),
        # spend (since-start here) and the sync gauge — min
        # across replicas, so one replica that never synced reads 0;
        # an absent metric is None (unavailable), never 0
        "cost_usd": cost_total if cost_seen else None,
        "cost_by_model": cost_by_model,
        "config_synchronized": (min(sync_values) if sync_values
                                else None),
        "breakdown_label": breakdown_label if breakdown else None,
        # what the NEXT poll diffs against; the coordinator keeps the
        # whole dict and hands it back as `previous`.
        "counters": {
            "last_poll": now,
            "token_sum": token_totals,
            "model_sum": model_totals,
            "requests": requests_total,
            TIME_TO_FIRST_TOKEN: {"sum": sums[TIME_TO_FIRST_TOKEN],
                                  "count": counts[TIME_TO_FIRST_TOKEN]},
            REQUEST_DURATION: {"sum": sums[REQUEST_DURATION],
                               "count": counts[REQUEST_DURATION]},
        },
    }
    if breakdown:
        result.update({
            "breakdown_tokens": breakdown_token_totals,
            "breakdown_token_rates": breakdown_token_rates,
            "breakdown_requests": breakdown_request_totals,
            "breakdown_request_rates": breakdown_request_rates,
            "top_breakdown": top_breakdown,
        })
        result["counters"]["breakdown_token_sum"] = breakdown_token_totals
        result["counters"]["breakdown_requests_sum"] = \
            breakdown_request_totals
    return result


# ---------------------------------------------------------------------------
# metrics: source 2 -- a Prometheus server's /api/v1/query
# ---------------------------------------------------------------------------

def prometheus_query(base_url, promql, session):
    """GET <base>/api/v1/query?query=<promql> -> the result vector
    (list of {"metric": {...}, "value": [ts, "num"]}). No API key: the
    Prometheus server is a different endpoint with its own access."""
    url = base_url.rstrip("/") + "/api/v1/query"
    data = _json_or_raise(
        _request("GET", url, session, params={"query": promql}), url)
    if data.get("status") != "success":
        raise ResponseError("%s answered status %r"
                            % (url, data.get("status")))
    try:
        return data["data"]["result"]
    except (KeyError, TypeError):
        raise ResponseError("%s answered success without a data.result "
                            "list" % url) from None


def _vector_values(result, label=None):
    """{label value or "": float} for one instant-vector result. "NaN"
    values (a ratio over an empty window) are skipped."""
    out = {}
    for item in result or []:
        try:
            value = float(item["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        key = (item.get("metric") or {}).get(label, "") if label else ""
        out[key] = out.get(key, 0.0) + value
    return out


def _group_values(result, label):
    """{label value: float} for one instant-vector result — the
    breakdown label and the reason / route / resource /
    gateway groups all read through this. A series without the label
    (or with an empty value) groups under BREAKDOWN_UNKNOWN — the same
    rule summarize_metrics uses for a sample missing the breakdown
    label. A failed query arrives as None and reads {} — the group's
    sensors go unavailable, never zero."""
    out = {}
    for item in result or []:
        try:
            value = float(item["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        key = (item.get("metric") or {}).get(label) or BREAKDOWN_UNKNOWN
        out[key] = out.get(key, 0.0) + value
    return out


def _top_grouped(values, top_n):
    """The `top_n` largest entries of a {value: float} map, biggest
    first (ties by name, so the order is stable across polls). The
    per-value sensor groups are capped — a gateway with forty routes
    does not get eighty sensors nobody reads; values beyond the cap
    are not created."""
    ordered = sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))
    return dict(ordered[:top_n])


def _largest_finite_le(buckets):
    """{route: largest usable finite `le` bucket bound} for a bucket
    vector (the p95 clamp). The bound comes from the series'
    labels, not its value: a bucket exists whether or not it saw
    traffic in the window. "+Inf" is not a bound — and neither is a
    float-max-sized one: measured 2026-12-01 against this lab's
    gateway, the top finite le is a 300+ digit string (fixtures/
    live/prom_route_buckets.json, redacted there to "<redacted>" by
    the capture tool's secret scrubber), which is what makes the
    quantile answer ~1e308 in the first place. A bound at or above
    P95_CLAMP_THRESHOLD would re-report the very number the clamp
    exists to remove, so it is skipped along with unparseable labels
    (that redacted one included); a route with no usable bound has
    none."""
    out = {}
    for item in buckets or []:
        metric = item.get("metric") or {}
        le = metric.get("le")
        if le is None or le == "+Inf":
            continue
        try:
            bound = float(le)
        except ValueError:
            continue
        if not math.isfinite(bound) or bound >= P95_CLAMP_THRESHOLD:
            continue
        route = metric.get("route") or BREAKDOWN_UNKNOWN
        if bound > out.get(route, float("-inf")):
            out[route] = bound
    return out


def summarize_prometheus(token_types, requests_result, models,
                         ttft=None, duration=None,
                         breakdown_tokens=None, breakdown_requests=None,
                         breakdown_label=None,
                         window=DEFAULT_WINDOW, top_n=DEFAULT_TOP_N,
                         error_rate=None, errors_by_reason=None,
                         route_requests=None, route_duration=None,
                         mcp_tools=None, time_per_output_token=None,
                         gateway_requests=None, gateway_tokens=None,
                         gateway_errors=None,
                         cost_total=None, cost_by_model=None,
                         config_synchronized=None,
                         route_p95=None, route_buckets=None):
    """The same metrics dict as summarize_metrics, built from recorded
    instant-vector results: increases over `window` for the totals,
    and those totals divided by the window's minutes for the rates.

    `breakdown_label` + the two extra grouped results behave as in
    summarize_metrics: breakdown_tokens/breakdown_requests/top_breakdown
    appear only when the label is set, and series without the label
    group under BREAKDOWN_UNKNOWN.

    `window` is the choice the queries were built with: it sets
    the minutes the per-minute values divide by, and a window the
    query builders do not offer is a ValueError, not a silent 1440.
    `top_n` caps the route, MCP-tool and gateway groups,
    biggest first.

    The extra Prometheus results add: error_rate (the 0..1
    ratio, read ×100), errors + errors_by_reason + errors_per_minute,
    routes + route_durations + slowest_route, mcp_tools +
    mcp_tool_servers + top_tool, mean_time_per_output_token_ms
    (the ratio is seconds; the sensor reads ms), and gateways +
    gateway_tokens + gateway_error_rates (each gateway's own 5xx over
    its own requests, ×100 — a gateway absent from the error series
    has no rate, not a 0).

    The open-source results add: cost_usd + cost_by_model (the
    spend counter over the window; an absent metric is None / {},
    unavailable, never 0), config_synchronized (the gauge, min
    across gateways; None when absent), and route_p95 +
    route_p95_capped — the p95 over the same top_n-by-requests route
    set, with the clamp: a quantile at or above P95_CLAMP_THRESHOLD
    (~1e308 — answered from inside the +Inf bucket, or, measured
    2026-12-01, from inside the gateway's float-max-sized top
    finite bucket) comes back as that route's largest usable finite
    `le` bucket bound with capped=True, and a capped route with no
    usable bound to clamp against is left out (unavailable) rather
    than reported as ~1e308.

    An EMPTY result vector — or a failed query, which the coordinator
    hands in as None — is None, never 0.0: "this Prometheus has no
    such series" (the review's live finding — a query naming the
    wrong counter answers empty) and "the gateway served zero" are
    different facts, and the sensors go unavailable for the first.
    A series that carries an actual 0 still
    reads 0.0."""
    minutes = window_minutes(window)
    tokens = _vector_values(token_types, "gen_ai_token_type")
    models_map = _vector_values(models, "gen_ai_request_model")
    req = _vector_values(requests_result)
    requests_total = req.get("") if req else None
    ttft_map = _vector_values(ttft)
    dur_map = _vector_values(duration)
    result = {
        "source": "prometheus",
        "tokens": tokens,
        "token_rates": {t: v / minutes for t, v in tokens.items()},
        "models": models_map,
        "model_rates": {m: v / minutes for m, v in models_map.items()},
        "requests": requests_total,
        "request_rate": (None if requests_total is None
                         else requests_total / minutes),
        "mean_ttft": ttft_map.get("") if ttft_map else None,
        "mean_duration": dur_map.get("") if dur_map else None,
        "breakdown_label": breakdown_label if breakdown_label else None,
        "window": window,
        "window_minutes": minutes,
    }

    # --- error rate / errors / errors per minute ---
    er = _vector_values(error_rate)
    result["error_rate"] = er.get("") * 100 if er else None
    reasons = _group_values(errors_by_reason, "reason")
    result["errors_by_reason"] = reasons
    errors = sum(reasons.values()) if reasons else None
    result["errors"] = errors
    result["errors_per_minute"] = (None if errors is None
                                   else errors / minutes)

    # --- requests and mean duration per route ---
    routes = _top_grouped(_group_values(route_requests, "route"), top_n)
    result["routes"] = routes
    durations_all = _group_values(route_duration, "route")
    # the per-route duration sensors follow the top_n-by-requests set;
    # the slowest route is the highest mean over ALL duration series,
    # value in an attribute (the slowest-paths row)
    result["route_durations"] = {r: durations_all[r] for r in routes
                                 if r in durations_all}
    result["slowest_route"] = None
    if durations_all:
        slowest = max(durations_all, key=lambda r: durations_all[r])
        result["slowest_route"] = {"route": slowest,
                                   "seconds": durations_all[slowest]}

    # --- p95 per route, on the same top_n-by-requests set ---
    p95 = _group_values(route_p95, "route")
    le_bounds = _largest_finite_le(route_buckets)
    p95_out = {}
    p95_capped = {}
    for route in routes:
        if route not in p95:
            continue
        value = p95[route]
        if value >= P95_CLAMP_THRESHOLD:
            # the quantile ran away — inside +Inf, or (measured
            # 2026-12-01) interpolating inside the gateway's
            # float-max-sized top finite bucket: report the largest
            # usable finite bound and mark it capped (a "> x
            # seconds" reading) — never ~1e308; and with no usable
            # bound there is nothing to report, so the route stays
            # unavailable
            bound = le_bounds.get(route)
            if bound is None:
                continue
            value = bound
            p95_capped[route] = True
        p95_out[route] = value
    result["route_p95"] = p95_out
    result["route_p95_capped"] = p95_capped

    # --- MCP tool calls ---
    tools = _top_grouped(_group_values(mcp_tools, "resource"), top_n)
    result["mcp_tools"] = tools
    servers = {}
    for item in mcp_tools or []:
        metric = item.get("metric") or {}
        resource = metric.get("resource") or BREAKDOWN_UNKNOWN
        if metric.get("server"):
            servers.setdefault(resource, set()).add(metric["server"])
    result["mcp_tool_servers"] = {r: sorted(s) for r, s in servers.items()
                                  if r in tools}
    result["top_tool"] = None
    if tools:
        top = next(iter(tools))  # _top_grouped keeps the biggest first
        result["top_tool"] = {"tool": top, "calls": tools[top],
                              "servers": result["mcp_tool_servers"].get(
                                  top, [])}

    # --- mean time per output token (the sensor reads ms) ---
    tpot = _vector_values(time_per_output_token)
    result["mean_time_per_output_token_ms"] = (
        tpot.get("") * 1000 if tpot else None)

    # --- per gateway (the `gateway` label, no lab-specific
    # names: whatever gateways the user's gateway label carries) ---
    gateways = _top_grouped(_group_values(gateway_requests, "gateway"),
                            top_n)
    result["gateways"] = gateways
    gw_tokens = _group_values(gateway_tokens, "gateway")
    # a gateway with request series but no token series (no LLM
    # traffic) simply gets no tokens sensor
    result["gateway_tokens"] = {g: gw_tokens[g] for g in gateways
                                if g in gw_tokens}
    gw_errors = _group_values(gateway_errors, "gateway")
    # each gateway's OWN 5xx share of its OWN requests; a gateway
    # missing from the error series has no rate (unavailable), never a
    # confident 0
    result["gateway_error_rates"] = {
        g: gw_errors[g] / gateways[g] * 100 for g in gateways
        if g in gw_errors and gateways[g] > 0}

    # --- cost and the sync gauge (open-source families) ---
    # an absent cost metric is None / {} — unavailable, not 0 spend
    cost_map = _vector_values(cost_total)
    result["cost_usd"] = cost_map.get("") if cost_map else None
    result["cost_by_model"] = _group_values(cost_by_model,
                                            "gen_ai_request_model")
    sync_map = _vector_values(config_synchronized)
    result["config_synchronized"] = sync_map.get("") if sync_map else None

    if breakdown_label:
        btoken_map = _group_values(breakdown_tokens, breakdown_label)
        breq_map = _group_values(breakdown_requests, breakdown_label)
        top_breakdown = None
        if btoken_map:
            top_value = max(btoken_map, key=lambda v: btoken_map[v])
            top_breakdown = {"label": breakdown_label, "value": top_value,
                             "tokens": btoken_map[top_value]}
        result.update({
            "breakdown_tokens": btoken_map,
            "breakdown_token_rates": {v: t / minutes
                                      for v, t in btoken_map.items()},
            "breakdown_requests": breq_map,
            "breakdown_request_rates": {v: t / minutes
                                        for v, t in breq_map.items()},
            "top_breakdown": top_breakdown,
        })
    return result


# ---------------------------------------------------------------------------
# inventory: the admin API's /config_dump
# ---------------------------------------------------------------------------

# The five stores the inventory sensors count. The admin dump is the
# open-source StoresDump (agentgateway's schema/admin.json): top-level
# keys workloads, services, binds, routes, policies, backends,
# models, version, config — served by both the standalone adminAddr
# and the Kubernetes data-plane admin.
INVENTORY_KEYS = ("inventory_binds", "inventory_routes",
                  "inventory_policies", "inventory_backends",
                  "inventory_models")


def config_dump(admin_url, session):
    """GET <admin>/config_dump -> the StoresDump dict. Errors are the
    module's usual ones: the admin API is a plain HTTP endpoint, no
    key, and a non-object answer is a ResponseError (a list or a
    string is not a dump, and counting it would invent numbers)."""
    url = admin_url.rstrip("/") + "/config_dump"
    data = _json_or_raise(_request("GET", url, session), url)
    if not isinstance(data, dict):
        raise ResponseError("%s answered JSON that is not an object"
                            % url)
    return data


def summarize_config_dump(dump):
    """The inventory counts from a StoresDump: {"inventory_<store>":
    int}. A store the dump does not carry — or one that is not a
    list/dict — reads None: unavailable, not 0.
    A gateway whose dump genuinely has 3 routes says 3; one that
    never answered a `policies` store says nothing about policies."""
    out = {}
    for store in ("binds", "routes", "policies", "backends", "models"):
        value = (dump or {}).get(store)
        out["inventory_" + store] = (len(value)
                                     if isinstance(value, (list, dict))
                                     else None)
    return out
