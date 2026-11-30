"""The chat half of agw_client (#901): model list, request building,
response parsing, and SSE stream parsing — all HTTP stubbed with a
fake session, so the suite runs with no network.

The key rule is pinned here too: the API key goes out in the
Authorization header and appears in NO exception text and NO repr,
because HA logs the repr of whatever a poll raises.
"""
import json
import pathlib
import sys
import traceback

import pytest
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agw_client  # noqa: E402

# Deliberately letters and hyphens only, no digits and no random
# suffix: gitleaks' generic-api-key rule reads `KEY = "<value>"` as a
# real key when the value carries Shannon entropy above 3.5, and
# digits keep it out of the scanner's letter-only allowlist — an
# entropy-bearing test value fails the gitleaks CI job while testing
# nothing better (the #897 lesson, tools/labtools-mcp/test_web_tools.py).
KEY = "agw-test-key-not-a-secret"


class FakeResponse:
    def __init__(self, status=200, text="", lines=None):
        self.status_code = status
        self.text = text
        self._lines = lines or []

    def json(self):
        return json.loads(self.text)

    def iter_lines(self):
        return iter(self._lines)


class FakeSession:
    """Stands in for requests.Session: get/post return the canned
    response, or raise the canned exception (a requests one, the way a
    real network failure arrives)."""

    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []

    def _fire(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if self.exc is not None:
            raise self.exc
        return self.response

    def get(self, url, **kw):
        return self._fire("GET", url, **kw)

    def post(self, url, **kw):
        return self._fire("POST", url, **kw)


def sse(payloads):
    """data: lines for a list of chunk dicts, closed with [DONE]."""
    lines = ["data: " + json.dumps(p) for p in payloads]
    lines.append("data: [DONE]")
    return lines


# --- list_models -------------------------------------------------------------

def test_list_models_ok_and_sorted():
    session = FakeSession(FakeResponse(
        text=json.dumps({"data": [{"id": "b-model"}, {"id": "a-model"}]})))
    assert agw_client.list_models("https://gw.example/v1", KEY, session) \
        == ["a-model", "b-model"]
    method, url, kw = session.calls[0]
    assert method == "GET" and url == "https://gw.example/v1/models"
    assert kw["headers"] == {"Authorization": "Bearer " + KEY}


def test_list_models_trailing_slash_base():
    session = FakeSession(FakeResponse(text=json.dumps({"data": []})))
    agw_client.list_models("https://gw.example/v1/", KEY, session)
    assert session.calls[0][1] == "https://gw.example/v1/models"


@pytest.mark.parametrize("status", [401, 403])
def test_list_models_auth_error(status):
    session = FakeSession(FakeResponse(status=status, text="denied"))
    with pytest.raises(agw_client.AuthError):
        agw_client.list_models("https://gw.example/v1", KEY, session)


def test_list_models_500_is_response_error():
    session = FakeSession(FakeResponse(status=500, text="boom"))
    with pytest.raises(agw_client.ResponseError):
        agw_client.list_models("https://gw.example/v1", KEY, session)


def test_list_models_non_json_is_connect_error():
    session = FakeSession(FakeResponse(text="<html>proxy error</html>"))
    with pytest.raises(agw_client.ConnectError):
        agw_client.list_models("https://gw.example/v1", KEY, session)


def test_list_models_network_error_is_connect_error():
    session = FakeSession(exc=requests.ConnectionError(
        "HTTPSConnectionPool(host='gw.example'): Max retries exceeded"))
    with pytest.raises(agw_client.ConnectError):
        agw_client.list_models("https://gw.example/v1", KEY, session)


def test_key_never_in_exception_text_or_repr():
    """Every failure path, with the key set: no str(), no repr() and no
    chained exception carries it. A 500 body that echoes the request
    must not reach the message either."""
    session = FakeSession(FakeResponse(status=500,
                                       text="auth header was: " + KEY))
    for call in (lambda: agw_client.list_models("https://gw.example/v1",
                                                KEY, session),
                 lambda: agw_client.chat("https://gw.example/v1", KEY,
                                         session, {"model": "m"}),
                 lambda: agw_client.chat_stream("https://gw.example/v1",
                                                KEY, session,
                                                {"model": "m"}),
                 lambda: list(agw_client.chat_stream_events(
                     "https://gw.example/v1", KEY, session,
                     {"model": "m"}))):
        with pytest.raises(agw_client.GatewayError) as ei:
            call()
        assert KEY not in str(ei.value)
        assert KEY not in repr(ei.value)
        assert KEY not in "".join(
            traceback.format_exception(ei.type, ei.value, ei.tb))


def test_key_never_in_repr_on_network_error():
    """The requests exception embeds the PreparedRequest — headers, the
    key, included — so ConnectError must drop the chain, not carry it."""
    session = FakeSession(exc=requests.ConnectionError("refused"))
    with pytest.raises(agw_client.ConnectError) as ei:
        agw_client.list_models("https://gw.example/v1", KEY, session)
    assert ei.value.__cause__ is None
    # `raise ... from None` still records __context__, but the printed
    # chain must not carry it — that printout is what HA's logger writes.
    assert KEY not in "".join(
        traceback.format_exception(ei.type, ei.value, ei.tb))


# --- build_request -----------------------------------------------------------

def test_build_request_plain():
    body = agw_client.build_request(
        "qwen", [{"role": "user", "content": "hi"}],
        prompt="You are HA.", max_tokens=512, temperature=0.6)
    assert body["model"] == "qwen"
    assert body["messages"][0] == {"role": "system", "content": "You are HA."}
    assert body["messages"][1] == {"role": "user", "content": "hi"}
    assert body["max_tokens"] == 512
    assert body["temperature"] == 0.6
    assert body["stream"] is True


def test_build_request_ha_tools_become_openai_functions():
    tools = [{"name": "HassGetState",
              "description": "Get a state",
              "input_schema": {"type": "object",
                               "properties": {"state_object_id":
                                              {"type": "string"}}}}]
    body = agw_client.build_request("m", [{"role": "user", "content": "x"}],
                                    tools=tools)
    assert body["tools"] == [{
        "type": "function",
        "function": {"name": "HassGetState",
                     "parameters": {"type": "object",
                                    "properties": {
                                        "state_object_id":
                                            {"type": "string"}}},
                     "description": "Get a state"}}]
    assert body["tool_choice"] == "auto"


def test_build_request_openai_style_tool_passes_through():
    body = agw_client.build_request("m", [{"role": "user", "content": "x"}],
                                    tools=[{"name": "t",
                                            "parameters": {"type": "object"}}])
    assert body["tools"][0]["function"]["parameters"] == {"type": "object"}


class HaTool:
    """The shape of homeassistant.helpers.llm.Tool (dev, 2026-11-30):
    name/description/parameters are ATTRIBUTES, not dict keys —
    tool.get("parameters") on one raises AttributeError, which is why
    the dict-only tests above never covered the real tool objects."""

    def __init__(self, name, description, parameters):
        self.name = name
        self.description = description
        self.parameters = parameters


def test_build_request_ha_llm_tool_object():
    tool = HaTool("light_turn_on", "Turn a light on",
                  {"type": "object", "properties": {}})
    body = agw_client.build_request("m", [{"role": "user", "content": "x"}],
                                    tools=[tool])
    assert body["tools"] == [{
        "type": "function",
        "function": {"name": "light_turn_on",
                     "parameters": {"type": "object", "properties": {}},
                     "description": "Turn a light on"}}]


def test_build_request_ha_llm_tool_voluptuous_parameters(monkeypatch):
    """HA's Tool.parameters is a voluptuous Schema, not a JSON dict.
    HA core's own llm.py converts schemas with probatio.to_openapi
    (voluptuous-serde, an HA core dependency in requirements.txt);
    stub the module to pin that the schema goes through the converter
    and the converted dict is what the route sees."""
    seen = []

    class FakeProbatio:
        @staticmethod
        def to_openapi(schema):
            seen.append(schema)
            return {"type": "object",
                    "properties": {"entity_id": {"type": "string"}}}

    monkeypatch.setitem(sys.modules, "probatio", FakeProbatio)

    class VolSchema:
        pass  # anything not a dict must be converted, not passed through

    schema = VolSchema()
    tool = HaTool("hass_get_state", None, schema)
    body = agw_client.build_request("m", [{"role": "user", "content": "x"}],
                                    tools=[tool])
    assert seen == [schema], "parameters never reached the converter"
    fn = body["tools"][0]["function"]
    assert fn["name"] == "hass_get_state"
    assert fn["parameters"] == {
        "type": "object",
        "properties": {"entity_id": {"type": "string"}}}
    assert "description" not in fn, "a None description must drop out"


def test_build_request_tool_result_message():
    msgs = [{"role": "tool_result", "tool_call_id": "call_1",
             "name": "HassGetState", "content": {"state": "on"}}]
    body = agw_client.build_request("m", msgs)
    assert body["messages"] == [{"role": "tool", "tool_call_id": "call_1",
                                 "content": "{'state': 'on'}"}]


def test_build_request_assistant_tool_calls_round_trip():
    msgs = [{"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "name": "f",
                             "arguments": {"a": 1}}]}]
    body = agw_client.build_request("m", msgs)
    tc = body["messages"][0]["tool_calls"][0]
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "f"
    assert json.loads(tc["function"]["arguments"]) == {"a": 1}


# --- parse_response ----------------------------------------------------------

def test_parse_response_text_only():
    body = {"choices": [{"message": {"role": "assistant",
                                     "content": "the answer"}}]}
    assert agw_client.parse_response(body) == ("the answer", [])


def test_parse_response_one_tool_call():
    body = {"choices": [{"message": {"tool_calls": [{
        "id": "call_9", "function": {
            "name": "HassGetState",
            "arguments": "{\"state_object_id\": \"light.bedroom\"}"}}]}}]}
    text, calls = agw_client.parse_response(body)
    assert text == ""
    assert calls == [{"id": "call_9", "name": "HassGetState",
                      "arguments": {"state_object_id": "light.bedroom"}}]


def test_parse_response_two_tool_calls():
    body = {"choices": [{"message": {"content": "working", "tool_calls": [
        {"id": "c1", "function": {"name": "a", "arguments": "{}"}},
        {"id": "c2", "function": {"name": "b",
                                  "arguments": "{\"x\": [1, 2]}"}}]}}]}
    text, calls = agw_client.parse_response(body)
    assert text == "working"
    assert [c["name"] for c in calls] == ["a", "b"]
    assert calls[1]["arguments"] == {"x": [1, 2]}


def test_parse_response_bad_args_json():
    body = {"choices": [{"message": {"tool_calls": [{
        "id": "c1", "function": {"name": "broken",
                                 "arguments": "{\"a\": noth"}}]}}]}
    with pytest.raises(agw_client.ResponseError):
        agw_client.parse_response(body)


def test_parse_response_missing_choices():
    with pytest.raises(agw_client.ResponseError):
        agw_client.parse_response({"choices": []})


# --- parse_stream ------------------------------------------------------------

def test_parse_stream_text_deltas():
    lines = sse([{"choices": [{"delta": {"content": "Hel"}}]},
                 {"choices": [{"delta": {"content": "lo"}}]}])
    text, calls = agw_client.parse_stream(lines)
    assert text == "Hello"
    assert calls == []


def test_parse_stream_bytes_lines_and_blank_keepalives():
    lines = [b'data: {"choices":[{"delta":{"content":"a"}}]}',
             "", b": keepalive",
             b'data: {"choices":[{"delta":{"content":"b"}}]}',
             b"data: [DONE]"]
    assert agw_client.parse_stream(lines)[0] == "ab"


def test_parse_stream_tool_call_split_across_chunks():
    """The OpenAI streaming shape: id+name on the first chunk, the
    arguments string in fragments after, all under one index."""
    lines = sse([
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_7",
            "function": {"name": "HassTurnOn", "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"arguments": "{\"entity"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"arguments": "_name\": \"light.k\"}"}}]}}]},
    ])
    text, calls = agw_client.parse_stream(lines)
    assert text == ""
    assert calls == [{"id": "call_7", "name": "HassTurnOn",
                      "arguments": {"entity_name": "light.k"}}]


def test_parse_stream_two_tool_calls_by_index():
    lines = sse([
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "c1", "function": {"name": "a",
                                                 "arguments": "{}"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 1, "id": "c2", "function": {"name": "b",
                                                 "arguments": "{\"x\""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 1, "function": {"arguments": ": 2}"}}]}}]},
    ])
    _, calls = agw_client.parse_stream(lines)
    assert [(c["id"], c["name"], c["arguments"]) for c in calls] == \
        [("c1", "a", {}), ("c2", "b", {"x": 2})]


def test_parse_stream_truncated_without_done():
    """A stream that stops mid-flight is a truncated answer, not a
    complete one — parse_stream says so instead of returning partial
    text as if it were the reply."""
    lines = ['data: {"choices":[{"delta":{"content":"half"}}]}']
    with pytest.raises(agw_client.ResponseError):
        agw_client.parse_stream(lines)


def test_parse_stream_bad_chunk_json():
    with pytest.raises(agw_client.ResponseError):
        agw_client.parse_stream(['data: {"choices": [oops', "data: [DONE]"])


# --- stream_events: the events the conversation agent streams on -------------
#
# #901 review fix: the reply must reach HA token by token, so the SSE
# parse is an event generator, not just a collector. These tests pin
# the generator's own contract; the tuple contract above is then
# stream_events collected (one implementation, not two).

def test_stream_events_yields_text_deltas_as_the_lines_arrive():
    """A collector that waits for [DONE] streams nothing: the first
    text delta must come out of the generator before the rest of the
    stream has been read."""
    lines = ["data: " + json.dumps({"choices": [{"delta": {"content": c}}]})
             for c in "abc"]
    lines.append("data: [DONE]")
    read = []

    def counting():
        for line in lines:
            read.append(line)
            yield line

    events = agw_client.stream_events(counting())
    assert next(events) == ("text", "a")
    assert len(read) == 1, "the generator read ahead of the first delta"
    assert list(events) == [("text", "b"), ("text", "c")]


def test_stream_events_tool_call_chunks_assemble_into_one_final_event():
    events = list(agw_client.stream_events(sse([
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1",
             "function": {"name": "get_time", "arguments": '{"tz"'}}]}}]},
        {"choices": [{"delta": {"content": "sure"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": ': "UTC"}'}}]}}]},
    ])))
    assert events == [("text", "sure"),
                      ("tool_calls", [{"id": "c1", "name": "get_time",
                                       "arguments": {"tz": "UTC"}}])]


def test_stream_events_truncated_raises_after_the_deltas_it_yielded():
    """A stream that stops short still streamed what it carried; the
    ResponseError says the answer was cut short afterwards, and the
    collector never hands back a partial answer."""
    half = ['data: {"choices": [{"delta": {"content": "half"}}]}']
    gen = agw_client.stream_events(half)
    assert next(gen) == ("text", "half")
    with pytest.raises(agw_client.ResponseError):
        list(gen)
    with pytest.raises(agw_client.ResponseError):
        agw_client.parse_stream(half)


def test_parse_stream_is_stream_events_collected():
    lines = sse([
        {"choices": [{"delta": {"content": "hi"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1",
             "function": {"name": "f", "arguments": "{}"}}]}}]},
    ])
    text, calls = agw_client.parse_stream(lines)
    assert text == "hi"
    assert calls == [{"id": "c1", "name": "f", "arguments": {}}]
    assert list(agw_client.stream_events(lines)) == [
        ("text", "hi"), ("tool_calls", calls)]


# --- chat / chat_stream over the stub ---------------------------------------

def test_chat_non_streaming_posts_and_parses():
    session = FakeSession(FakeResponse(text=json.dumps(
        {"choices": [{"message": {"content": "hi"}}]})))
    text, calls = agw_client.chat("https://gw.example/v1", KEY, session,
                                  {"model": "m", "stream": True})
    assert text == "hi" and calls == []
    method, url, kw = session.calls[0]
    assert method == "POST"
    assert url == "https://gw.example/v1/chat/completions"
    assert kw["json"]["stream"] is False
    assert kw["headers"]["Authorization"] == "Bearer " + KEY


def test_chat_stream_posts_streaming_and_reads_lines():
    session = FakeSession(FakeResponse(lines=sse(
        [{"choices": [{"delta": {"content": "yo"}}]}])))
    text, _ = agw_client.chat_stream("https://gw.example/v1", KEY, session,
                                     {"model": "m"})
    assert text == "yo"
    method, url, kw = session.calls[0]
    assert method == "POST" and kw["stream"] is True
    assert kw["json"]["stream"] is True


def test_chat_stream_auth_error_before_reading():
    session = FakeSession(FakeResponse(status=401, text="nope"))
    with pytest.raises(agw_client.AuthError):
        agw_client.chat_stream("https://gw.example/v1", KEY, session,
                               {"model": "m"})


def test_chat_stream_events_posts_streaming_and_yields_events_lazily():
    """The path the conversation agent's executor job drives: the POST
    is made, and its SSE lines are consumed event by event, header key
    and all — nothing is collected before the caller sees the first
    delta."""
    session = FakeSession(FakeResponse(lines=sse(
        [{"choices": [{"delta": {"content": "a"}}]},
         {"choices": [{"delta": {"content": "b"}}]}])))
    events = agw_client.chat_stream_events("https://gw.example/v1", KEY,
                                           session, {"model": "m"})
    assert next(events) == ("text", "a")
    method, url, kw = session.calls[0]
    assert method == "POST" and kw["stream"] is True
    assert kw["json"]["stream"] is True
    assert url == "https://gw.example/v1/chat/completions"
    assert kw["headers"]["Authorization"] == "Bearer " + KEY
    assert list(events) == [("text", "b")]


def test_chat_stream_events_auth_error_on_first_event():
    """The generator is lazy, so the 401 arrives when the caller asks
    for the first event — inside the executor job, where the
    conversation agent's read() maps it onto an ("error", err) event."""
    session = FakeSession(FakeResponse(status=401, text="nope"))
    events = agw_client.chat_stream_events("https://gw.example/v1", KEY,
                                           session, {"model": "m"})
    with pytest.raises(agw_client.AuthError):
        next(events)
