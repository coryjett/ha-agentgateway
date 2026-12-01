"""The metrics half of agw_client: the exposition-format parser
and both summarizers, HTTP stubbed / fixture-driven, no network.

Fixtures: fixtures/metrics_15020.txt is built from the real
:15020/metrics answer measured 2026-11-30 — the
input_cache_read line (value 1876075505) is that capture verbatim and
the four gen_ai_token_type values, the metric families and the label
sets are exactly what the capture records; the remaining numbers are
representative values in that shape (the full capture was not
reachable from CI, so it is trimmed to one line per series here). The
prom_*.json fixtures are hand-made in the standard Prometheus
/api/v1/query response shape (status/data.resultType/result with
[unix_seconds, "string value"] pairs); no live Prometheus was queried
for them, and the numbers are internally consistent (the per-model
totals sum to the per-token-type totals). The new fixtures
(prom_error_rate, prom_errors_by_reason, prom_route_*, prom_mcp_tools,
prom_time_per_output_token, prom_gateway_*) carry the sample values
the brief recorded from this lab's Prometheus on 2026-11-30, in
that same hand-made shape, and each _note says which query it answers.
The fixtures/live/ files ARE verbatim captures from this lab's
Prometheus: 2026-11-30 for which counter name live Prometheus
actually stores and that the union-spelling queries answer it with
real series, and 2026-12-01 — the cost queries answer an
EMPTY vector for this gateway version, the sync gauge answers 1, and
the p95 pair answers ~1e308 quantiles over a histogram whose top
finite le is itself float-max-sized (the buckets capture is the
unfiltered production query; the p95 capture is the same query
filtered to the trap routes to keep the fixture small, and the
capture tool's secret scrubber redacts that huge le label to
"<redacted>" — the code has to skip unparseable le labels too). The
new hand-made fixtures are in the same shapes: config_dump.json is a
trimmed admin /config_dump (the same top-level StoresDump keys, small
generic lists), prom_cost_total / prom_cost_by_model answer the cost
queries, and prom_route_p95 / prom_route_buckets are the p95 pair —
the p95 fixture carries the ~1e308 answer for a long-running route,
the buckets fixture the bound the clamp reports.
"""
import json
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agw_client  # noqa: E402

FIX = pathlib.Path(__file__).resolve().parent / "fixtures"


def fixture_text(name):
    return (FIX / name).read_text()


def prom_fixture(name):
    return json.loads(fixture_text(name))["data"]["result"]


def live_fixture(name):
    """A verbatim capture tool answer: {captured_at, request,
    response}; return the result vector the code would have seen."""
    return json.loads(fixture_text("live/" + name))["response"]["data"][
        "result"]


# --- parse_prometheus_text ---------------------------------------------------

def test_parse_fixture_families_and_counts():
    """The guard on the recorded capture: what it examined, and the
    families it must contain."""
    samples = agw_client.parse_prometheus_text(fixture_text(
        "metrics_15020.txt"))
    assert samples, "the fixture parsed to nothing"
    names = {s.name for s in samples}
    assert agw_client.TOKEN_USAGE + "_sum" in names
    assert agw_client.REQUEST_DURATION + "_sum" in names
    assert agw_client.TIME_TO_FIRST_TOKEN + "_count" in names
    assert agw_client.REQUESTS in names
    assert "agentgateway_downstream_connections" in names
    # the four token types the gateway emits
    types = {s.labels.get("gen_ai_token_type")
             for s in samples
             if s.name == agw_client.TOKEN_USAGE + "_sum"}
    assert types == {"input", "output", "input_cache_read",
                     "input_cache_write"}, types


def test_parse_fixture_quoted_line_verbatim():
    """The line, value and labels exactly as measured."""
    samples = agw_client.parse_prometheus_text(fixture_text(
        "metrics_15020.txt"))
    hit = [s for s in samples
           if s.name == agw_client.TOKEN_USAGE + "_sum"
           and s.labels.get("gen_ai_token_type") == "input_cache_read"]
    assert len(hit) == 1
    assert hit[0].value == 1876075505.0
    assert hit[0].labels["gen_ai_request_model"] == "qwen3.8-flash-next"
    assert hit[0].labels["route"] == "llm/strata"
    assert hit[0].labels["bind"] == "443/ingress/external-gateway"


def test_parse_ignores_help_type_and_blanks():
    samples = agw_client.parse_prometheus_text(
        "# HELP x_total something\n"
        "# TYPE x_total counter\n"
        "\n"
        "x_total 1\n")
    assert [(s.name, s.labels, s.value) for s in samples] == \
        [("x_total", {}, 1.0)]


def test_parse_bare_and_labeled_and_scientific():
    samples = agw_client.parse_prometheus_text(
        'plain 7\na_total{b="c",d="e f"} 2.5e2\n')
    assert samples[0].value == 7.0 and samples[0].labels == {}
    assert samples[1].labels == {"b": "c", "d": "e f"}
    assert samples[1].value == 250.0


def test_parse_escaped_label_values():
    """Prometheus escapes \\", \\\\ and \\n inside quoted values; the
    parser must hand back the real characters, not the escapes."""
    samples = agw_client.parse_prometheus_text(
        'x_total{a="he said \\"hi\\"",b="back\\\\slash",c="up\\nnext"} 3')
    assert samples[0].labels == {"a": 'he said "hi"',
                                 "b": "back\\slash",
                                 "c": "up\nnext"}


def test_parse_label_value_with_brace_and_space():
    samples = agw_client.parse_prometheus_text('x_total{a="we{ird"} 1')
    assert samples[0].labels == {"a": "we{ird"}


def test_parse_skips_non_finite_values():
    samples = agw_client.parse_prometheus_text(
        'a_total{q="1"} NaN\nb_total{q="1"} +Inf\nc_total{q="1"} 4')
    assert [s.name for s in samples] == ["c_total"]


def test_parse_rejects_malformed_lines():
    for bad in ('x_total{a="unclosed 1',
                'x_total{a} 1',
                'x_total{a="v"} notanumber'):
        with pytest.raises(agw_client.ResponseError):
            agw_client.parse_prometheus_text(bad)


# --- summarize_metrics -------------------------------------------------------

def ep(url, text):
    return url, agw_client.parse_prometheus_text(text)


TOKEN_TEXT = """
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1"} 100
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="output",gen_ai_request_model="m1"} 40
agentgateway_gen_ai_server_time_to_first_token_sum 10
agentgateway_gen_ai_server_time_to_first_token_count 5
agentgateway_gen_ai_server_request_duration_sum 50
agentgateway_gen_ai_server_request_duration_count 5
agentgateway_requests 5
"""

TOKEN_TEXT_2 = """
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1"} 300
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="output",gen_ai_request_model="m1"} 90
agentgateway_gen_ai_server_time_to_first_token_sum 30
agentgateway_gen_ai_server_time_to_first_token_count 10
agentgateway_gen_ai_server_request_duration_sum 120
agentgateway_gen_ai_server_request_duration_count 10
agentgateway_requests 15
"""


def test_summarize_first_poll_totals_and_no_rates():
    data = agw_client.summarize_metrics(
        dict([ep("http://a:15020/metrics", TOKEN_TEXT)]), None)
    assert data["tokens"] == {"input": 100.0, "output": 40.0}
    assert data["models"] == {"m1": 140.0}
    assert data["requests"] == 5.0
    assert data["mean_ttft"] is None       # no previous poll to diff
    assert data["mean_duration"] is None
    assert all(v is None for v in data["token_rates"].values())
    assert data["request_rate"] is None


def test_summarize_sums_across_two_endpoints():
    """Several gateway replicas: one view over both :15020 answers."""
    data = agw_client.summarize_metrics(dict([
        ep("http://a:15020/metrics", TOKEN_TEXT),
        ep("http://b:15020/metrics", TOKEN_TEXT.replace('gen_ai_request_model="m1"',
                                                        'gen_ai_request_model="m2"')),
    ]), None)
    assert data["tokens"] == {"input": 200.0, "output": 80.0}
    assert data["models"] == {"m1": 140.0, "m2": 140.0}
    assert data["requests"] == 10.0


def test_summarize_rates_between_two_polls():
    first = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT)]), None, now=1000.0)
    second = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT_2)]), first, now=1600.0)  # 10 minutes later
    assert second["token_rates"] == {"input": 20.0, "output": 5.0}
    assert second["model_rates"] == {"m1": 25.0}
    assert second["request_rate"] == 1.0
    # means are _sum/_count DELTAS: (30-10)/(10-5) = 4 s ttft,
    # (120-50)/(10-5) = 14 s duration
    assert second["mean_ttft"] == pytest.approx(4.0)
    assert second["mean_duration"] == pytest.approx(14.0)


def test_summarize_counter_reset_restarts_the_baseline():
    """A pod restarted: totals went DOWN. That poll's rate is None, not
    negative, and the NEXT poll measures from the reset baseline."""
    first = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT_2)]), None, now=1000.0)
    restarted = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT)]), first, now=1600.0)
    assert all(v is None for v in restarted["token_rates"].values())
    assert restarted["request_rate"] is None
    assert restarted["mean_ttft"] is None
    assert restarted["mean_duration"] is None
    third = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT_2)]), restarted, now=2200.0)
    assert third["token_rates"] == {"input": 20.0, "output": 5.0}
    assert third["request_rate"] == 1.0


def test_summarize_new_model_or_type_has_no_rate_yet():
    """A model that just appeared has no previous total: rate None, not
    a rate measured from zero, which would print a fake burst."""
    first = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT)]), None, now=1000.0)
    grown = agw_client.summarize_metrics(dict([ep(
        "u", TOKEN_TEXT + '\nagentgateway_gen_ai_client_token_usage_sum'
                         '{gen_ai_token_type="input",gen_ai_request_model="new"} 7')]),
        first, now=1600.0)
    assert grown["model_rates"]["new"] is None
    assert grown["model_rates"]["m1"] == 0.0


def test_summarize_production_shape_without_now():
    """The coordinator calls summarize_metrics(by_endpoint, previous)
    with no `now` — review lesson: the seam default must be
    exercised the way production calls it. The default is the wall
    clock, so the previous poll is stamped 60 s back and the rate is
    the delta per minute."""
    first = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT)]), None)
    assert first["counters"]["last_poll"] == pytest.approx(
        time.time(), abs=5)
    first["counters"]["last_poll"] = time.time() - 60
    second = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT_2)]), first)
    # input went 100 -> 300 and requests 5 -> 15 in ~1 minute
    assert second["token_rates"]["input"] == pytest.approx(200.0, rel=0.05)
    assert second["request_rate"] == pytest.approx(10.0, rel=0.05)


def test_summarize_fixture_end_to_end():
    data = agw_client.summarize_metrics(
        dict([ep("http://gw1:15020/metrics",
                 fixture_text("metrics_15020.txt"))]), None)
    assert data["tokens"]["input_cache_read"] == 1876075505.0
    assert data["requests"] == 4188 + 122  # both route series sum
    assert data["models"] == {"qwen3.8-flash-next":
                              5123400 + 98452 + 1876075505 + 122100}
    assert data["mean_ttft"] is None  # single poll: no window to mean


# --- prometheus_query + summarize_prometheus ---------------------------------

def test_prometheus_query_ok_and_params():
    class FakeResponse:
        status_code = 200
        text = fixture_text("prom_requests.json")

        def json(self):
            return json.loads(self.text)

    class FakeSession:
        def __init__(self):
            self.calls = []

        def get(self, url, **kw):
            self.calls.append((url, kw))
            return FakeResponse()

    session = FakeSession()
    result = agw_client.prometheus_query(
        "http://prom:9090", agw_client.PROMQL_REQUESTS, session)
    assert result[0]["value"][1] == "4310"
    url, kw = session.calls[0]
    assert url == "http://prom:9090/api/v1/query"
    assert kw["params"] == {"query": agw_client.PROMQL_REQUESTS}


def test_prometheus_query_error_status_and_auth():
    class Resp:
        def __init__(self, status, text):
            self.status_code = status
            self.text = text

        def json(self):
            return json.loads(self.text)

    class FakeSession:
        def __init__(self, resp):
            self.resp = resp

        def get(self, url, **kw):
            return self.resp

    with pytest.raises(agw_client.AuthError):
        agw_client.prometheus_query("http://p", "up",
                                    FakeSession(Resp(401, "{}")))
    with pytest.raises(agw_client.ResponseError):
        agw_client.prometheus_query(
            "http://p", "up",
            FakeSession(Resp(200, '{"status":"error","errorType":"bad"}')))


def test_promql_queries_are_the_named_ones():
    """The brief names the token and model queries verbatim; the
    coordinator runs these constants, so the strings are pinned here
    rather than trusted from the module. The REQUESTS query differs
    from the brief's spelling: the brief's bare `agentgateway_requests`
    answers an EMPTY vector against live Prometheus, which stores the
    counter as agentgateway_requests_total (review finding 3;
    fixtures/live/prom_requests_bare_empty.json proves the brief's
    query answers nothing, prom_requests_total.json the _total name,
    and prom_requests_union.json this union answering). The union of
    both spellings works whichever exposition format the user's scrape
    used, and one scrape can only ever store one of them."""
    assert agw_client.PROMQL_TOKEN_TYPES == (
        "sum by (gen_ai_token_type) "
        "(increase(agentgateway_gen_ai_client_token_usage_sum[24h]))")
    assert agw_client.PROMQL_MODEL_TOKENS == (
        "sum by (gen_ai_request_model) "
        "(increase(agentgateway_gen_ai_client_token_usage_sum[24h]))")
    assert agw_client.PROMQL_REQUESTS == (
        'sum(increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total"}[24h]))')
    # and the pinned string is exactly the query the live capture sent
    captured = json.loads(fixture_text("live/prom_requests_union.json"))
    assert captured["request"]["params"]["query"] == \
        agw_client.PROMQL_REQUESTS


def test_promql_breakdown_queries_and_label_validation():
    """The breakdown queries group the same totals by the user's
    label, and a label name PromQL could not parse is refused rather
    than shipped into a query that fails every poll."""
    assert agw_client.promql_breakdown_tokens("agent") == (
        "sum by (agent) "
        "(increase(agentgateway_gen_ai_client_token_usage_sum[24h]))")
    assert agw_client.promql_breakdown_requests("agent") == (
        'sum by (agent) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total"}[24h]))')
    for good in ("agent", "_x", "a1", "gen_ai_system"):
        assert agw_client.is_valid_label_name(good)
    for bad in ("", "1abc", "a-b", "a b", "a.b"):
        assert not agw_client.is_valid_label_name(bad)
    with pytest.raises(ValueError):
        agw_client.promql_breakdown_tokens("not a label")


def test_summarize_prometheus_on_fixtures():
    data = agw_client.summarize_prometheus(
        prom_fixture("prom_token_types.json"),
        prom_fixture("prom_requests.json"),
        prom_fixture("prom_model_tokens.json"),
        prom_fixture("prom_ttft.json"),
        prom_fixture("prom_duration.json"))
    assert data["source"] == "prometheus"
    assert data["tokens"] == {"input": 512340.0, "output": 9845.0,
                              "input_cache_read": 18760755.0,
                              "input_cache_write": 12210.0}
    assert data["models"] == {"qwen3.8-flash-next": 19294100.0,
                              "gpt-4o-mini": 1050.0}
    assert data["requests"] == 4310.0
    assert data["mean_ttft"] == pytest.approx(0.113)
    assert data["mean_duration"] == pytest.approx(1.94)
    # rates are the 24 h increase over the 1440-minute window
    assert data["request_rate"] == pytest.approx(4310 / 1440)
    assert data["token_rates"]["input"] == pytest.approx(512340 / 1440)
    # the per-model and per-type views describe the same traffic
    assert sum(data["models"].values()) == pytest.approx(
        sum(data["tokens"].values()))


def test_summarize_prometheus_same_shape_as_endpoints():
    """The two sources are one interface: the sensor platform reads the
    same keys whichever source the entry picked."""
    prom = agw_client.summarize_prometheus(
        prom_fixture("prom_token_types.json"),
        prom_fixture("prom_requests.json"),
        prom_fixture("prom_model_tokens.json"))
    ends = agw_client.summarize_metrics(
        dict([ep("u", TOKEN_TEXT)]), None)
    shared = {"source", "tokens", "token_rates", "models", "model_rates",
              "requests", "request_rate", "mean_ttft", "mean_duration"}
    assert shared <= set(prom) and shared <= set(ends)
    # no ttft/duration fixtures passed: the means are None, not zero
    assert prom["mean_ttft"] is None and prom["mean_duration"] is None


def test_summarize_prometheus_empty_result_is_empty_not_zero():
    """Review finding 3, second half: an EMPTY result vector means
    "this Prometheus has no such series" — the sensors go
    unavailable (None), they do not print a confident 0."""
    prom = agw_client.summarize_prometheus(
        prom_fixture("prom_token_types_empty.json"), [], [], [], [])
    assert prom["tokens"] == {} and prom["models"] == {}
    assert prom["requests"] is None
    assert prom["request_rate"] is None


def test_summarize_prometheus_on_live_captures():
    """The live captures (fixtures/live/, 2026-11-30): the union query
    PROMQL_REQUESTS sends answers one real series, and the review's
    bare-name query answers nothing — read through the summarizer, the
    first is the true total and the second is unavailable, not zero."""
    prom = agw_client.summarize_prometheus(
        [], live_fixture("prom_requests_union.json"), [])
    assert prom["requests"] == 1688003.0209465655
    assert prom["request_rate"] == 1688003.0209465655 / 1440
    bare = agw_client.summarize_prometheus(
        [], live_fixture("prom_requests_bare_empty.json"), [])
    assert bare["requests"] is None
    assert bare["request_rate"] is None


def test_summarize_prometheus_zero_series_is_a_real_zero():
    """The other side of the same line: a series that ANSWERS with 0
    is a real zero, not a failure."""
    zero = [{"metric": {}, "value": [1764489600, "0"]}]
    prom = agw_client.summarize_prometheus([], zero, [])
    assert prom["requests"] == 0.0
    assert prom["request_rate"] == 0.0


# --- breakdown_label ----------------------------------------------------

AGENT_TEXT = """
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1",agent="coder"} 100
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1",agent="boss"} 30
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="output",gen_ai_request_model="m1"} 40
agentgateway_requests{agent="coder"} 4
agentgateway_requests 6
"""

AGENT_TEXT_2 = """
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1",agent="coder"} 300
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="input",gen_ai_request_model="m1",agent="boss"} 90
agentgateway_gen_ai_client_token_usage_sum{gen_ai_token_type="output",gen_ai_request_model="m1"} 40
agentgateway_requests{agent="coder"} 14
agentgateway_requests 6
"""


def test_breakdown_groups_values_and_missing_label_is_unknown():
    """The brief's breakdown: tokens and requests also grouped by the
    label's values; a sample WITHOUT the label groups under unknown;
    top_breakdown names the value with the most tokens."""
    data = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT)]), None, breakdown_label="agent")
    assert data["breakdown_label"] == "agent"
    assert data["breakdown_tokens"] == {"coder": 100.0, "boss": 30.0,
                                        "unknown": 40.0}
    assert data["breakdown_requests"] == {"coder": 4.0, "unknown": 6.0}
    assert data["top_breakdown"] == {"label": "agent", "value": "coder",
                                     "tokens": 100.0}
    # the totals are unchanged by the breakdown
    assert data["tokens"] == {"input": 130.0, "output": 40.0}
    assert data["requests"] == 10.0


def test_breakdown_off_by_default_no_breakdown_keys():  # verifier: guard-test
    # guard: the absence half (the checkbox change touched only this
    # docstring); the client already returns no breakdown keys for a
    # None/"" label on main, so red/green cannot hold here — the
    # coordinator-side gate that feeds it None is pinned in
    # test_glue.py
    """With no effective breakdown label — the default, the
    checkbox off — the coordinator hands in None or "", and then the
    breakdown keys do not exist at all: the sensor platform creates
    no per-value sensors."""
    on = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT)]), None)
    off = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT)]), None, breakdown_label="")
    for data in (on, off):
        assert data["breakdown_label"] is None
        for key in ("breakdown_tokens", "breakdown_token_rates",
                    "breakdown_requests", "breakdown_request_rates",
                    "top_breakdown"):
            assert key not in data, key


def test_breakdown_rates_between_polls_and_reset():
    first = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT)]), None, now=1000.0,
        breakdown_label="agent")
    assert all(v is None
               for v in first["breakdown_token_rates"].values())
    second = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT_2)]), first, now=1600.0,
        breakdown_label="agent")  # 10 minutes later
    assert second["breakdown_token_rates"] == {"coder": 20.0, "boss": 6.0,
                                               "unknown": 0.0}
    assert second["breakdown_request_rates"] == {"coder": 1.0,
                                                 "unknown": 0.0}
    # a restart: per value, coder and boss went DOWN so their rates are
    # None (never negative); unknown did not move, so it keeps a real
    # 0.0 rate — the reset handling is per counter, not all-or-nothing
    restarted = agw_client.summarize_metrics(
        dict([ep("u", AGENT_TEXT)]), second, now=2200.0,
        breakdown_label="agent")
    assert restarted["breakdown_token_rates"] == {"coder": None,
                                                  "boss": None,
                                                  "unknown": 0.0}
    assert restarted["breakdown_request_rates"] == {"coder": None,
                                                    "unknown": 0.0}


def test_summarize_metrics_accepts_the_total_spelling_of_requests():
    """A gateway that serves OpenMetrics at :15020 spells the counter
    agentgateway_requests_total; the endpoints parser accepts both
    spellings (they never both describe one scrape)."""
    data = agw_client.summarize_metrics(dict([ep(
        "u", "agentgateway_requests_total{agent=\"coder\"} 11\n"
             "agentgateway_gen_ai_client_token_usage_sum"
             "{gen_ai_token_type=\"input\",agent=\"coder\"} 5")]),
        None, breakdown_label="agent")
    assert data["requests"] == 11.0
    assert data["breakdown_requests"] == {"coder": 11.0}


def test_summarize_prometheus_breakdown_on_fixtures():
    """Hand-made grouped answers (see the fixtures' _note): values
    grouped, a series without the label under unknown, rates over the
    1440-minute window, and the top value named."""
    prom = agw_client.summarize_prometheus(
        prom_fixture("prom_token_types.json"),
        prom_fixture("prom_requests.json"),
        prom_fixture("prom_model_tokens.json"),
        breakdown_tokens=prom_fixture("prom_breakdown_tokens.json"),
        breakdown_requests=prom_fixture("prom_breakdown_requests.json"),
        breakdown_label="agent")
    assert prom["breakdown_tokens"] == {"coder": 18000000.0,
                                        "boss": 1200000.0,
                                        "unknown": 95150.0}
    assert prom["breakdown_requests"] == {"coder": 3100.0, "boss": 1100.0,
                                          "unknown": 110.0}
    assert prom["breakdown_token_rates"]["coder"] == 18000000.0 / 1440
    assert prom["breakdown_request_rates"]["boss"] == 1100.0 / 1440
    assert prom["top_breakdown"] == {"label": "agent", "value": "coder",
                                     "tokens": 18000000.0}
    # the breakdown covers the same traffic as the ungrouped totals
    assert sum(prom["breakdown_tokens"].values()) == pytest.approx(
        sum(prom["tokens"].values()))
    assert sum(prom["breakdown_requests"].values()) == pytest.approx(
        prom["requests"])


# --- window, queries, new groups -------------------------------------

def test_promql_every_query_built_with_the_chosen_window():
    """The hard-coded 24 h is now the `window` option, and every
    Prometheus query carries it. Pin all four windows through every
    builder, and refuse anything else — a window the options flow does
    not offer would make every query answer HTTP 400."""
    for window, minutes in (("1h", 60), ("6h", 360), ("24h", 1440),
                            ("7d", 10080)):
        assert agw_client.PROM_WINDOWS[window] == minutes
        assert agw_client.promql_token_types(window) == (
            "sum by (gen_ai_token_type) "
            "(increase(agentgateway_gen_ai_client_token_usage_sum[%s]))"
            % window)
        assert agw_client.promql_model_tokens(window) == (
            "sum by (gen_ai_request_model) "
            "(increase(agentgateway_gen_ai_client_token_usage_sum[%s]))"
            % window)
        assert agw_client.promql_requests(window) == (
            'sum(increase({__name__=~"agentgateway_requests|'
            'agentgateway_requests_total"}[%s]))' % window)
        assert agw_client.promql_ttft(window) == (
            "sum(increase(agentgateway_gen_ai_server_time_to_first_token"
            "_sum[%s])) / sum(increase(agentgateway_gen_ai_server_time"
            "_to_first_token_count[%s]))" % (window, window))
        assert agw_client.promql_duration(window) == (
            "sum(increase(agentgateway_gen_ai_server_request_duration"
            "_sum[%s])) / sum(increase(agentgateway_gen_ai_server"
            "_request_duration_count[%s]))" % (window, window))
        assert agw_client.promql_breakdown_tokens("agent", window) == (
            "sum by (agent) (increase(agentgateway_gen_ai_client_token"
            "_usage_sum[%s]))" % window)
    for bad in ("", "30m", "24H", "yesterday", "24 h"):
        with pytest.raises(ValueError):
            agw_client.promql_requests(bad)
    # the default window is the 24 h the constants carried before
    assert agw_client.promql_requests() == agw_client.PROMQL_REQUESTS


def test_promql_breakdown_requests_llm_only():
    """With llm_only_breakdown on, the breakdown-label requests
    query adds protocol="llm" (today the per-value request sensors
    count ALL gateway traffic — web sites, GitLab); off, it must not
    appear anywhere in the query."""
    on = agw_client.promql_breakdown_requests("agent", "6h", llm_only=True)
    assert on == (
        'sum by (agent) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total",protocol="llm"}[6h]))')
    off = agw_client.promql_breakdown_requests("agent", "6h",
                                               llm_only=False)
    assert 'protocol="llm"' not in off
    assert off == agw_client.promql_breakdown_requests("agent", "6h")
    with pytest.raises(ValueError):
        agw_client.promql_breakdown_requests("not a label", "6h",
                                             llm_only=True)


def test_promql_parity_queries_are_the_verified_ones():
    """The brief's queries, run against the live Prometheus
    2026-11-30, pinned as the code builds them — with the requests
    counter's union spelling (see PROMQL_REQUESTS). MEAN duration is a
    ratio of increases, NEVER histogram_quantile: the quantile answers
    ~1e308 for long-running routes (requests pass the top bucket).
    The one quantile query the integration does send (the p95) is
    a different builder, and its answer is clamped downstream — the
    guard below pins that none of these builders drifted into
    quantiles."""
    assert agw_client.promql_error_rate() == (
        'sum(increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total",status=~"5.."}[24h])) '
        '/ sum(increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total"}[24h]))')
    assert agw_client.promql_errors_by_reason() == (
        'sum by (reason) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total",status=~"5.."}[24h]))')
    assert agw_client.promql_route_requests() == (
        'sum by (route) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total"}[24h]))')
    assert agw_client.promql_route_duration() == (
        "sum by (route) (increase(agentgateway_request_duration_"
        "seconds_sum[24h])) / sum by (route) (increase(agentgateway_"
        "request_duration_seconds_count[24h]))")
    assert agw_client.promql_mcp_tools() == (
        'sum by (resource, server) (increase(agentgateway_mcp_requests_'
        'total{method="tools/call"}[24h]))')
    assert agw_client.promql_time_per_output_token() == (
        "sum(increase(agentgateway_gen_ai_server_time_per_output_token"
        "_sum[24h])) / sum(increase(agentgateway_gen_ai_server_time_per"
        "_output_token_count[24h]))")
    # item 8: the gateway label, no lab-specific names anywhere
    assert agw_client.promql_gateway_requests() == (
        'sum by (gateway) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total"}[24h]))')
    assert agw_client.promql_gateway_tokens() == (
        "sum by (gateway) (increase(agentgateway_gen_ai_client_token"
        "_usage_sum[24h]))")
    assert agw_client.promql_gateway_errors() == (
        'sum by (gateway) (increase({__name__=~"agentgateway_requests|'
        'agentgateway_requests_total",status=~"5.."}[24h]))')
    # the guard against the histogram trap: no query built by ANY of
    # these builders mentions quantiles or buckets
    for builder in (agw_client.promql_error_rate,
                    agw_client.promql_errors_by_reason,
                    agw_client.promql_route_requests,
                    agw_client.promql_route_duration,
                    agw_client.promql_mcp_tools,
                    agw_client.promql_time_per_output_token,
                    agw_client.promql_gateway_requests,
                    agw_client.promql_gateway_tokens,
                    agw_client.promql_gateway_errors):
        query = builder("7d")
        assert "histogram" not in query and "quantile" not in query, query
        assert "[7d]" in query


def _parity(**kw):
    """summarize_prometheus fed the new fixtures over the base trio."""
    return agw_client.summarize_prometheus(
        prom_fixture("prom_token_types.json"),
        prom_fixture("prom_requests.json"),
        prom_fixture("prom_model_tokens.json"),
        **kw)


def test_summarize_prometheus_error_rate_errors_and_per_minute():
    """Query 1 x100, query 2 as the by_reason attribute, and the
    errors total over the window's minutes."""
    prom = _parity(
        error_rate=prom_fixture("prom_error_rate.json"),
        errors_by_reason=prom_fixture("prom_errors_by_reason.json"))
    assert prom["error_rate"] == pytest.approx(0.5)  # 0.005 x 100
    assert prom["errors_by_reason"] == {"Upstream": 4180.0,
                                        "UpstreamFailure": 3404.0,
                                        "NoHealthyBackend": 1674.0,
                                        "Timeout": 0.0}
    assert prom["errors"] == pytest.approx(9258.0)
    assert prom["errors_per_minute"] == pytest.approx(9258.0 / 1440)


def test_summarize_prometheus_error_groups_empty_is_unavailable():
    """Brief rule 3: a query with no series marks that group's sensors
    unavailable, never zero — and never a division by an empty
    denominator."""
    prom = _parity(error_rate=[], errors_by_reason=[])
    assert prom["error_rate"] is None
    assert prom["errors"] is None
    assert prom["errors_per_minute"] is None
    assert prom["errors_by_reason"] == {}
    # a ratio over a zero-request window answers NaN: dropped, not 0;
    # and a reason vector of nothing but NaN groups to {} -> no total
    nan = [{"metric": {}, "value": [1764489600, "NaN"]}]
    prom = _parity(error_rate=nan, errors_by_reason=nan)
    assert prom["error_rate"] is None
    assert prom["errors"] is None and prom["errors_by_reason"] == {}


def test_summarize_prometheus_routes_capped_ordered_and_slowest():
    """Queries 3 and 4: per-route sensors capped at top_n by requests,
    biggest first; mean duration from the ratio, so no ~1e308 value
    ever appears; the slowest route is the highest mean over ALL
    duration series — including one outside the cap — with its seconds
    in an attribute."""
    prom = _parity(
        route_requests=prom_fixture("prom_route_requests.json"),
        route_duration=prom_fixture("prom_route_duration.json"))
    routes = list(prom["routes"])
    assert len(routes) == agw_client.DEFAULT_TOP_N
    assert routes[0] == "gitlab-agent/gitlab"  # the brief's top, 1.23M
    assert routes == sorted(routes, key=lambda r: -prom["routes"][r])
    assert "home-command-center" not in routes   # beyond the cap
    assert "mcp-netops" not in routes            # beyond the cap
    assert list(prom["route_durations"]) == routes  # same capped set
    assert prom["route_durations"]["llm/strata"] == 8.4
    # the histogram trap: every duration is a plain seconds ratio
    assert all(v < 1e6 for v in prom["route_durations"].values())
    assert prom["slowest_route"] == {"route": "mcp-netops",
                                     "seconds": 12.5}


def test_summarize_prometheus_mcp_tools_capped_and_top():
    """Query 5: `tool <resource> calls` capped at top_n by calls;
    mr_reply sums across its two servers; top_tool names the winner
    with its count and servers."""
    prom = _parity(mcp_tools=prom_fixture("prom_mcp_tools.json"))
    tools = list(prom["mcp_tools"])
    assert len(tools) == agw_client.DEFAULT_TOP_N
    assert tools[0] == "web_search"  # the brief's top, 365
    assert prom["mcp_tools"]["mr_reply"] == 55.0  # 40 + 15 across servers
    assert "capture_metrics" not in tools and "read_issue" not in tools
    assert prom["mcp_tool_servers"]["mr_reply"] == ["labtools-mcp",
                                                    "labtools-write"]
    assert prom["top_tool"] == {"tool": "web_search", "calls": 365.0,
                                "servers": ["researcher-mcp"]}


def test_summarize_prometheus_time_per_output_token_ms():
    """Query 7: 0.008 s from Prometheus, 8.0 ms in the dict the sensor
    reads."""
    prom = _parity(
        time_per_output_token=prom_fixture(
            "prom_time_per_output_token.json"))
    assert prom["mean_time_per_output_token_ms"] == pytest.approx(8.0)
    assert _parity(time_per_output_token=[])[
        "mean_time_per_output_token_ms"] is None


def test_summarize_prometheus_per_gateway():
    """Item 8: the three queries group by `gateway`; per-gateway error
    rate is THAT gateway's 5xx over THAT gateway's requests x100; a
    gateway with request series but no token series (the internal
    gateway has no LLM traffic) gets requests and error-rate sensors
    and no tokens sensor. No lab-specific gateway name is hard-coded
    anywhere in the code."""
    prom = _parity(
        gateway_requests=prom_fixture("prom_gateway_requests.json"),
        gateway_tokens=prom_fixture("prom_gateway_tokens.json"),
        gateway_errors=prom_fixture("prom_gateway_errors.json"))
    assert list(prom["gateways"]) == ["ingress/internal-gateway",
                                      "ingress/external-gateway",
                                      "default/cluster-internal"]
    assert prom["gateways"]["ingress/internal-gateway"] == 1660000.0
    # external has tokens, internal does not -> no tokens sensor for it
    assert prom["gateway_tokens"] == {"ingress/external-gateway":
                                      2960000000.0,
                                      "default/cluster-internal":
                                      62500000.0}
    assert "ingress/internal-gateway" not in prom["gateway_tokens"]
    rates = prom["gateway_error_rates"]
    assert rates["ingress/internal-gateway"] == pytest.approx(
        7134.0 / 1660000.0 * 100)
    assert rates["ingress/external-gateway"] == pytest.approx(
        368.0 / 99000.0 * 100)
    assert rates["default/cluster-internal"] == pytest.approx(
        1802.0 / 69000.0 * 100)


def test_summarize_prometheus_gateway_missing_pieces_unavailable():
    """A gateway absent from the error series has no error rate (not a
    confident 0), and an empty gateway vector gives no gateway sensors
    at all; a gateway with zero requests and zero errors divides
    nothing."""
    prom = _parity(
        gateway_requests=[{"metric": {"gateway": "gw-a"},
                           "value": [1764489600, "100"]},
                          {"metric": {"gateway": "gw-b"},
                           "value": [1764489600, "50"]}],
        gateway_errors=[{"metric": {"gateway": "gw-a"},
                         "value": [1764489600, "5"]}])
    assert prom["gateway_error_rates"] == {"gw-a": 5.0}
    assert "gw-b" not in prom["gateway_error_rates"]
    empty = _parity(gateway_requests=[], gateway_tokens=[],
                    gateway_errors=[])
    assert empty["gateways"] == {}
    assert empty["gateway_tokens"] == {}
    assert empty["gateway_error_rates"] == {}
    zero = _parity(
        gateway_requests=[{"metric": {"gateway": "gw-z"},
                           "value": [1764489600, "0"]}],
        gateway_errors=[{"metric": {"gateway": "gw-z"},
                         "value": [1764489600, "0"]}])
    assert zero["gateway_error_rates"] == {}  # no rate, no ZeroDivision


def test_summarize_prometheus_window_option_sets_the_minutes():
    """`window` is not just the query text — the per-minute
    values divide by the window's minutes, so a 1 h window divides by
    60, not a silent 1440; and an unknown window is a ValueError."""
    prom = agw_client.summarize_prometheus(
        [], prom_fixture("prom_requests.json"), [],
        errors_by_reason=prom_fixture("prom_errors_by_reason.json"),
        window="1h")
    assert prom["window"] == "1h" and prom["window_minutes"] == 60
    assert prom["request_rate"] == pytest.approx(4310.0 / 60)
    assert prom["errors_per_minute"] == pytest.approx(9258.0 / 60)
    with pytest.raises(ValueError):
        agw_client.summarize_prometheus([], [], [], window="30m")


def test_summarize_prometheus_top_n_option_caps_every_group():
    """top_n is an option, not a constant: with 2, two routes, two
    tools and two gateways exist and the rest do not."""
    prom = _parity(
        top_n=2,
        route_requests=prom_fixture("prom_route_requests.json"),
        route_duration=prom_fixture("prom_route_duration.json"),
        mcp_tools=prom_fixture("prom_mcp_tools.json"),
        gateway_requests=prom_fixture("prom_gateway_requests.json"),
        gateway_tokens=prom_fixture("prom_gateway_tokens.json"),
        gateway_errors=prom_fixture("prom_gateway_errors.json"))
    assert list(prom["routes"]) == ["gitlab-agent/gitlab", "llm/strata"]
    assert list(prom["route_durations"]) == list(prom["routes"])
    assert list(prom["mcp_tools"])[:2] == ["web_search", "fetch_url"]
    assert list(prom["gateways"])[:2] == ["ingress/internal-gateway",
                                          "ingress/external-gateway"]
    # tokens follow the capped gateway set: cluster-internal is out of
    # the top 2 by requests, so it gets no sensors at all, and the
    # internal gateway has no token series — only external remains
    assert list(prom["gateway_tokens"]) == ["ingress/external-gateway"]
    assert list(prom["gateway_error_rates"]) == ["ingress/internal-gateway",
                                                 "ingress/external-gateway"]


def test_summarize_prometheus_failed_query_none_is_unavailable():
    """The coordinator hands a FAILED query in as None (brief rule 3:
    a failed query marks that group's sensors unavailable, never
    zero); every group reads unavailable and the groups that answered
    keep their values."""
    prom = _parity(
        error_rate=None, errors_by_reason=None, route_requests=None,
        route_duration=None, mcp_tools=None,
        time_per_output_token=None, gateway_requests=None,
        gateway_tokens=None, gateway_errors=None,
        ttft=None, duration=None)
    assert prom["error_rate"] is None
    assert prom["errors"] is None and prom["errors_by_reason"] == {}
    assert prom["routes"] == {} and prom["route_durations"] == {}
    assert prom["slowest_route"] is None
    assert prom["mcp_tools"] == {} and prom["top_tool"] is None
    assert prom["mean_time_per_output_token_ms"] is None
    assert prom["gateways"] == {} and prom["gateway_tokens"] == {}
    assert prom["gateway_error_rates"] == {}
    # the groups that answered still report
    assert prom["requests"] == 4310.0


def test_promql_parity_queries_are_what_the_live_captures_sent():
    """The fixtures/live/ captures (2026-11-30, the Prometheus capture
    tool) were taken with the code's EXACT union-spelling query
    strings — pin that, so a query edit is a fixture edit too: these
    are the queries that answer this lab's Prometheus with real
    series."""
    for name, query in (
            ("prom_error_rate", agw_client.promql_error_rate()),
            ("prom_errors_by_reason",
             agw_client.promql_errors_by_reason()),
            ("prom_route_requests", agw_client.promql_route_requests()),
            ("prom_route_duration", agw_client.promql_route_duration()),
            ("prom_mcp_tools", agw_client.promql_mcp_tools()),
            ("prom_time_per_output_token",
             agw_client.promql_time_per_output_token()),
            ("prom_gateway_requests",
             agw_client.promql_gateway_requests()),
            ("prom_gateway_tokens", agw_client.promql_gateway_tokens()),
            ("prom_gateway_errors", agw_client.promql_gateway_errors())):
        captured = json.loads(fixture_text("live/" + name + ".json"))
        assert captured["request"]["params"]["query"] == query, name


def test_summarize_prometheus_on_live_parity_captures():
    """The new live captures read through the summarizer: the union
    spellings answer real series, the top_n cap bites on live data
    (44 routes, 43 tools), the route-duration vector's NaN series
    (zero-request routes: 0/0) is dropped so no NaN or ~1e308 value
    can reach a sensor, the internal gateway has no token series, and
    each gateway's error rate is its own 5xx over its own requests."""
    prom = agw_client.summarize_prometheus(
        [], live_fixture("prom_requests_union.json"), [],
        error_rate=live_fixture("prom_error_rate.json"),
        errors_by_reason=live_fixture("prom_errors_by_reason.json"),
        route_requests=live_fixture("prom_route_requests.json"),
        route_duration=live_fixture("prom_route_duration.json"),
        mcp_tools=live_fixture("prom_mcp_tools.json"),
        time_per_output_token=live_fixture(
            "prom_time_per_output_token.json"),
        gateway_requests=live_fixture("prom_gateway_requests.json"),
        gateway_tokens=live_fixture("prom_gateway_tokens.json"),
        gateway_errors=live_fixture("prom_gateway_errors.json"))
    assert prom["error_rate"] == pytest.approx(0.530000077429996)
    assert prom["errors_by_reason"]["Timeout"] == 0.0
    assert len(prom["routes"]) == agw_client.DEFAULT_TOP_N
    assert prom["routes"]["gitlab-agent/gitlab"] == pytest.approx(
        1263350.8460804457)
    # the NaN trap: the two zero-request routes answer NaN in the
    # duration vector and appear nowhere in the results
    assert "home-dashboard/http-to-https-redirect" not in \
        prom["route_durations"]
    assert "keycloak/keycloak-http-redirect" not in \
        prom["route_durations"]
    assert all(v < 1e6 for v in prom["route_durations"].values())
    assert prom["slowest_route"] == {"route": "agents/mcp",
                                     "seconds": pytest.approx(
                                         47.16151091734063)}
    assert len(prom["mcp_tools"]) == agw_client.DEFAULT_TOP_N
    assert prom["top_tool"] == {
        "tool": "web_search",
        "calls": pytest.approx(369.3642684095213),
        "servers": ["labtools"]}
    assert prom["mean_time_per_output_token_ms"] == pytest.approx(
        8.333242141525499)
    assert list(prom["gateways"])[0] == "ingress/internal-gateway"
    assert "ingress/internal-gateway" not in prom["gateway_tokens"]
    assert prom["gateway_error_rates"]["ingress/external-gateway"] == \
        pytest.approx(367.8580525463368 / 101331.48014066645 * 100)
    assert prom["gateway_error_rates"]["default/cluster-internal"] == \
        pytest.approx(1803.7731811914982 / 68940.11857863386 * 100)


# --- open-source additions: cost, clamped p95, inventory -------

def test_config_dump_fixture_shape_and_counts():
    """The trimmed /config_dump fixture carries the open-source
    StoresDump's top-level keys with small lists; summarize_config_dump
    counts the five inventoried stores. A store the dump does not
    carry reads None — unavailable, not 0 — and a dump that is not a
    dict counts nothing."""
    dump = json.loads(fixture_text("config_dump.json"))
    assert set(dump) == {"workloads", "services", "binds", "routes",
                         "policies", "backends", "models", "version",
                         "config"}, "the fixture drifted off StoresDump"
    inv = agw_client.summarize_config_dump(dump)
    assert inv == {"inventory_binds": 2, "inventory_routes": 3,
                   "inventory_policies": 5, "inventory_backends": 7,
                   "inventory_models": 2}
    assert set(inv) == set(agw_client.INVENTORY_KEYS)
    partial = agw_client.summarize_config_dump({"binds": [1, 2],
                                                "routes": "not a store"})
    assert partial["inventory_binds"] == 2
    assert partial["inventory_routes"] is None, (
        "a store that is not a list/dict must not be counted")
    empty = agw_client.summarize_config_dump({})
    assert all(empty[key] is None for key in agw_client.INVENTORY_KEYS)


def test_config_dump_http_and_shape_errors():
    """config_dump is the module's usual HTTP contract: GET
    <admin>/config_dump, errors carry URL and status only, and JSON
    that is not an object is a ResponseError — counting a list would
    invent inventory numbers."""
    class Resp:
        def __init__(self, status, text):
            self.status_code = status
            self.text = text

        def json(self):
            return json.loads(self.text)

    class FakeSession:
        def __init__(self, resp):
            self.resp = resp
            self.urls = []

        def get(self, url, **kw):
            self.urls.append(url)
            return self.resp

    session = FakeSession(Resp(200, fixture_text("config_dump.json")))
    dump = agw_client.config_dump("http://admin:15000/", session)
    assert session.urls == ["http://admin:15000/config_dump"]
    assert len(dump["binds"]) == 2
    with pytest.raises(agw_client.AuthError):
        agw_client.config_dump("http://a", FakeSession(Resp(403, "{}")))
    with pytest.raises(agw_client.ResponseError):
        agw_client.config_dump("http://a", FakeSession(Resp(200, "[1,2]")))
    with pytest.raises(agw_client.ConnectError):
        class NotJson(Resp):
            def json(self):
                raise ValueError("no json here")
        agw_client.config_dump("http://a", FakeSession(NotJson(200, "")))


def test_promql_cost_sync_and_p95_queries():
    """The new query builders, pinned as the code builds them: the
    cost counter over the window (total and by model), the sync gauge
    (a min, no window — it answers the current state), and the p95 /
    bucket pair over the duration histogram."""
    assert agw_client.promql_cost_total() == (
        "sum(increase(agentgateway_gen_ai_client_cost_usd_total[24h]))")
    assert agw_client.promql_cost_by_model() == (
        "sum by (gen_ai_request_model) (increase("
        "agentgateway_gen_ai_client_cost_usd_total[24h]))")
    assert agw_client.promql_config_synchronized() == (
        "min(agentgateway_config_synchronized)")
    assert agw_client.promql_route_p95() == (
        "histogram_quantile(0.95, sum by (route, le) (increase("
        "agentgateway_request_duration_seconds_bucket[24h])))")
    assert agw_client.promql_route_buckets() == (
        "sum by (route, le) (increase("
        "agentgateway_request_duration_seconds_bucket[24h]))")
    # the window option reaches all windowed builders
    assert "[1h]" in agw_client.promql_cost_total("1h")
    assert "[7d]" in agw_client.promql_route_p95("7d")
    assert "[6h]" in agw_client.promql_route_buckets("6h")
    with pytest.raises(ValueError):
        agw_client.promql_cost_total("30m")


def test_summarize_prometheus_cost_total_and_per_model():
    """Cost sensors over the window: the total and the per-
    model split; an absent cost metric is None / {} — unavailable,
    never $0."""
    prom = _parity(cost_total=prom_fixture("prom_cost_total.json"),
                   cost_by_model=prom_fixture("prom_cost_by_model.json"))
    assert prom["cost_usd"] == pytest.approx(12.34)
    assert prom["cost_by_model"] == {"model-a": 8.0,
                                     "model-b": pytest.approx(4.34)}
    assert sum(prom["cost_by_model"].values()) == pytest.approx(
        prom["cost_usd"])
    absent = _parity(cost_total=[], cost_by_model=[])
    assert absent["cost_usd"] is None
    assert absent["cost_by_model"] == {}
    failed = _parity(cost_total=None, cost_by_model=None)
    assert failed["cost_usd"] is None and failed["cost_by_model"] == {}


def test_summarize_prometheus_route_p95_clamps_the_inf_bucket():
    """The brief's clamp: a p95 whose quantile lands in the +Inf
    bucket — Prometheus answers ~1e308 — comes back as the route's
    largest finite le with capped=True, never a value >= 1e300.
    Ordinary quantiles pass through; the p95 follows the same
    top_n-by-requests route set as the other route groups; and a
    capped route with no bucket series is left out (unavailable)
    rather than reported as ~1e308."""
    routes = [{"metric": {"route": "llm/chat"},
               "value": [1764489600, "900"]},
              {"metric": {"route": "long/stream"},
               "value": [1764489600, "40"]}]
    prom = _parity(route_requests=routes,
                   route_p95=prom_fixture("prom_route_p95.json"),
                   route_buckets=prom_fixture("prom_route_buckets.json"))
    assert prom["route_p95"]["llm/chat"] == pytest.approx(0.42)
    assert prom["route_p95"]["long/stream"] == 10.0  # largest finite le
    assert prom["route_p95_capped"] == {"long/stream": True}
    assert all(v < 1e300 for v in prom["route_p95"].values()), (
        "a ~1e308 quantile reached the dict the sensor reads")
    # the p95 set follows the capped route set
    assert list(prom["route_p95"]) == list(prom["routes"])
    # a capped route with no bucket series: no bound to report
    prom = _parity(
        route_requests=routes,
        route_p95=[{"metric": {"route": "llm/chat"},
                    "value": [1764489600, "1.7976931348623157e+308"]}],
        route_buckets=[])
    assert prom["route_p95"] == {} and prom["route_p95_capped"] == {}
    # measured 2026-12-01 (fixtures/live/prom_route_buckets.json):
    # the gateway's TOP FINITE le is itself float-max-sized — a
    # 300+ digit label the capture tool's scrubber redacts — and the
    # quantile interpolates inside it. An le at or above the
    # threshold is no usable bound (it would re-report the very
    # number the clamp removes), and neither is an unparseable one;
    # the clamp falls back to the largest usable le
    prom = _parity(
        route_requests=routes,
        route_p95=[{"metric": {"route": "long/stream"},
                    "value": [1764489600, "1.2e+308"]}],
        route_buckets=[
            {"metric": {"route": "long/stream", "le": "10"},
             "value": [1764489600, "40"]},
            {"metric": {"route": "long/stream",
                        "le": "1.7976931348623157e+308"},
             "value": [1764489600, "40"]},
            {"metric": {"route": "long/stream", "le": "1" + "0" * 310},
             "value": [1764489600, "40"]},
            {"metric": {"route": "long/stream", "le": "<redacted>"},
             "value": [1764489600, "40"]},
            {"metric": {"route": "long/stream", "le": "+Inf"},
             "value": [1764489600, "40"]}])
    assert prom["route_p95"] == {"long/stream": 10.0}
    assert prom["route_p95_capped"] == {"long/stream": True}
    # a NaN p95 series — a route with no requests in the window,
    # present in this lab's live capture — is dropped, never shown
    prom = _parity(
        route_requests=[{"metric": {"route": "llm/chat"},
                         "value": [1764489600, "0"]}],
        route_p95=[{"metric": {"route": "llm/chat"},
                    "value": [1764489600, "NaN"]}],
        route_buckets=prom_fixture("prom_route_buckets.json"))
    assert prom["route_p95"] == {} and prom["route_p95_capped"] == {}
    # failed / empty queries: no p95 sensors, never 0
    prom = _parity(route_requests=routes, route_p95=None,
                   route_buckets=None)
    assert prom["route_p95"] == {} and prom["route_p95_capped"] == {}
    # a route only in the p95 vector (outside the requests cap) is
    # not invented into a sensor
    prom = _parity(
        route_requests=[{"metric": {"route": "llm/chat"},
                         "value": [1764489600, "5"]}],
        route_p95=prom_fixture("prom_route_p95.json"),
        route_buckets=prom_fixture("prom_route_buckets.json"))
    assert list(prom["route_p95"]) == ["llm/chat"]


def test_summarize_prometheus_config_synchronized():
    """The sync gauge over Prometheus: min across gateways is
    what the query answers; absent or failed -> None (unavailable),
    never 0."""
    prom = _parity(config_synchronized=[
        {"metric": {}, "value": [1764489600, "1"]}])
    assert prom["config_synchronized"] == 1.0
    prom = _parity(config_synchronized=[
        {"metric": {}, "value": [1764489600, "0"]}])
    assert prom["config_synchronized"] == 0.0
    assert _parity(config_synchronized=[])["config_synchronized"] is None
    assert _parity(config_synchronized=None)["config_synchronized"] is None


def test_summarize_metrics_cost_and_synchronized_endpoints():
    """The same two families read from the :15020 text (both
    deployment modes serve them): spend since-start total and per
    model, the sync gauge as the min across replicas; absent metrics
    read None / {}, never 0."""
    text = (
        'agentgateway_gen_ai_client_cost_usd_total{gen_ai_request_model='
        '"model-a",gateway="gw-a"} 4.5\n'
        'agentgateway_gen_ai_client_cost_usd_total{gen_ai_request_model='
        '"model-b",gateway="gw-a"} 2.0\n'
        'agentgateway_config_synchronized{gateway="gw-a"} 1\n'
        'agentgateway_config_synchronized{gateway="gw-b"} 0\n')
    ends = agw_client.summarize_metrics(
        {"u": agw_client.parse_prometheus_text(text)})
    assert ends["cost_usd"] == pytest.approx(6.5)
    assert ends["cost_by_model"] == {"model-a": 4.5, "model-b": 2.0}
    assert ends["config_synchronized"] == 0.0
    plain = agw_client.summarize_metrics(
        {"u": agw_client.parse_prometheus_text(
            'agentgateway_requests{route="r"} 7\n')})
    assert plain["cost_usd"] is None
    assert plain["cost_by_model"] == {}
    assert plain["config_synchronized"] is None
    # the endpoints dict carries the keys the same way the Prometheus
    # dict does: one interface, either source
    assert {"cost_usd", "cost_by_model",
            "config_synchronized"} <= set(ends) <= set(plain)


def test_promql_new_queries_are_what_the_live_captures_sent():
    """The new builders against the 2026-12-01 fixtures/live/
    captures: the pinned query string is byte-equal to the one the
    capture tool actually sent. (The p95 capture is the same query
    filtered to the trap routes to keep the fixture small, so its
    request string is not the builder's — the unfiltered p95 string
    is pinned in test_promql_cost_sync_and_p95_queries, and the
    buckets capture for the same histogram and window is
    unfiltered.)"""
    for name, built in (
            ("prom_cost_total_empty.json", agw_client.promql_cost_total()),
            ("prom_cost_by_model_empty.json",
             agw_client.promql_cost_by_model()),
            ("prom_config_synchronized.json",
             agw_client.promql_config_synchronized()),
            ("prom_route_buckets.json", agw_client.promql_route_buckets())):
        captured = json.loads(fixture_text("live/" + name))
        assert captured["request"]["params"]["query"] == built, name


def test_summarize_prometheus_on_live_cost_sync_and_p95_captures():
    """The new live captures read through the summarizer: this lab's
    Prometheus answers BOTH cost queries as an empty vector, so spend
    is None — unavailable, never $0 — while the sync gauge answers 1.
    The p95 clamp bites on real data: the four runaway quantiles in
    the capture (1.0e308 to 1.3e308) come back as each route's
    largest usable finite le — 80 s, the float-max-sized top le and
    the scrubber-redacted one both skipped — with capped=True, while
    llm/strata's ordinary ~55 s quantile passes through uncapped and
    the NaN route never appears. No value >= 1e300 and no NaN reaches
    the dict the sensors read; and at the default top_n the p95 set
    is still the top_n-by-requests set (llm/strata is in the live top
    8, agents/mcp is rank 19 and gets no sensor)."""
    base = dict(
        route_requests=live_fixture("prom_route_requests.json"),
        cost_total=live_fixture("prom_cost_total_empty.json"),
        cost_by_model=live_fixture("prom_cost_by_model_empty.json"),
        config_synchronized=live_fixture("prom_config_synchronized.json"),
        route_p95=live_fixture("prom_route_p95_trap_routes.json"),
        route_buckets=live_fixture("prom_route_buckets.json"))
    prom = agw_client.summarize_prometheus(
        [], live_fixture("prom_requests_union.json"), [], top_n=46, **base)
    assert prom["cost_usd"] is None and prom["cost_by_model"] == {}
    assert prom["config_synchronized"] == 1.0
    for route in ("agents/mcp", "agents/reviewer", "agents/verifier",
                  "agents/researcher"):
        assert prom["route_p95"][route] == 80.0
        assert prom["route_p95_capped"][route] is True
    assert prom["route_p95"]["llm/strata"] == pytest.approx(
        55.179313871294994)
    assert "llm/strata" not in prom["route_p95_capped"]
    assert "home-dashboard/http-to-https-redirect" not in prom["route_p95"]
    assert all(v < 1e300 for v in prom["route_p95"].values()), (
        "a runaway live quantile reached the dict the sensor reads")
    capped = agw_client.summarize_prometheus(
        [], live_fixture("prom_requests_union.json"), [], **base)
    assert "llm/strata" in capped["route_p95"]
    assert "agents/mcp" not in capped["route_p95"]
    assert set(capped["route_p95"]) <= set(capped["routes"])
