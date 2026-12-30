"""The chat half of agw_client: model list, request building,
response parsing, and SSE stream parsing — all HTTP stubbed with a
fake session, so the suite runs with no network.

The key rule is pinned here too: the API key goes out in the
Authorization header and appears in NO exception text and NO repr,
because HA logs the repr of whatever a poll raises.

The end of the file drives the conversation agent's glue
(conversation.py) without Home Assistant — the stand-in mechanism is
the same one test_config_flow.py uses for the config flow.
"""
import asyncio
import importlib.util
import json
import pathlib
import sys
import traceback
import types
import typing

import pytest
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agw_client  # noqa: E402

# Deliberately letters and hyphens only, no digits and no random
# suffix: gitleaks' generic-api-key rule reads `KEY = "<value>"` as a
# real key when the value carries Shannon entropy above 3.5, and
# digits keep it out of the scanner's letter-only allowlist — an
# entropy-bearing test value fails the gitleaks CI job while testing
# nothing better (an earlier gitleaks lesson).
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
# review fix: the reply must reach HA token by token, so the SSE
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


def test_chat_requests_use_the_longer_read_timeout():
    """The HACS review: a chat answer stays open while the model
    thinks, so the chat POSTs read with CHAT_READ_TIMEOUT (120 s) —
    the 10 s DEFAULT_TIMEOUT would cut off a turn that is merely
    thinking — while the metrics and model-list reads keep the short
    one, which turns a dead endpoint into unavailable sensors fast."""
    assert agw_client.CHAT_READ_TIMEOUT == 120

    session = FakeSession(FakeResponse(lines=sse(
        [{"choices": [{"delta": {"content": "hi"}}]}])))
    text, _ = agw_client.chat_stream("https://gw.example/v1", KEY, session,
                                     {"model": "m"})
    assert text == "hi"
    method, url, kw = session.calls[0]
    assert method == "POST" and url.endswith("/chat/completions")
    assert kw["timeout"] == agw_client.CHAT_READ_TIMEOUT, (
        "the chat POST reads with %r, not CHAT_READ_TIMEOUT"
        % kw["timeout"])

    session = FakeSession(FakeResponse(text=json.dumps({"data": []})))
    agw_client.list_models("https://gw.example/v1", KEY, session)
    method, url, kw = session.calls[0]
    assert method == "GET" and url.endswith("/models")
    assert kw["timeout"] == agw_client.DEFAULT_TIMEOUT, (
        "the model-list read lost the short timeout")


# --- the conversation agent's glue, driven without Home Assistant ----------
#
# Three of the HACS review's fixes live in conversation.py: a stream
# dropped mid-answer must end the turn with an error, the result's
# continue_conversation must follow the chat log, and the HA LLM API's
# api_prompt must join the system prompt. Those are behaviours, not
# structure, so — exactly the way test_config_flow.py does for the
# config flow — the homeassistant names the glue imports are stood in
# for, conversation.py is exec'd as a member of a package (its
# relative imports are real), and its methods are driven with the
# fakes below. The stand-in runs in EVERY environment, with Home
# Assistant installed or not: driving the glue against the real
# ChatLog/llm API needs a core new enough to carry them, so a venv
# that resolved an older core (the harness pin decides, but a venv
# builds what pip could resolve) would skip exactly the tests the
# review asked for — while the behaviours under test are the glue's,
# not core's. What makes that safe with the harness installed is the
# restore rule below, the lesson of issue #14: the section shadows
# the homeassistant names it installs and, once the module is
# loaded, hands back the very module objects that were in sys.modules
# before it — deleting a name it merely shadowed takes the real
# module away and the harness's autouse fixtures then error every
# test in the suite at setup. The guard test below pins that;
# test_init.py still runs the integration inside real HA.

_CONV_HA = importlib.util.find_spec("homeassistant") is not None

_COMPONENT_DIR = (pathlib.Path(__file__).resolve().parent.parent
                  / "custom_components" / "agentgateway")


def _install_conversation_stand_in():
    """Only the homeassistant surface conversation.py touches. The
    ChatLog keeps the parts the turn drives: the delta stream passed
    through as an async generator, and the continue_conversation flag
    under test. The intent stand-in records what the response was set
    to, so the assertions can read the turn's outcome back off it."""
    ha = types.ModuleType("homeassistant")

    core = types.ModuleType("homeassistant.core")

    class HomeAssistant:
        pass

    core.HomeAssistant = HomeAssistant

    ce = types.ModuleType("homeassistant.config_entries")

    class ConfigEntry:
        pass

    ce.ConfigEntry = ConfigEntry

    exceptions = types.ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    exceptions.HomeAssistantError = HomeAssistantError

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.MATCH_ALL = "*"

    components = types.ModuleType("homeassistant.components")
    conv = types.ModuleType("homeassistant.components.conversation")

    class ConversationEntity:
        _attr_name = None
        _attr_unique_id = None
        _attr_supported_features = None
        hass = None

    class AbstractConversationAgent:
        pass

    class ConversationEntityFeature:
        CONTROL = 1

    class ChatLog:
        def __init__(self):
            self.content = []
            self.continue_conversation = True

        def async_add_assistant_content_without_tools(self, content):
            self.content.append(content)

        async def async_add_delta_content_stream(self, agent_id, stream):
            async for delta in stream:
                yield delta

    class ConversationInput:
        pass

    class ConversationResult:
        def __init__(self, *, response, conversation_id=None,
                     continue_conversation=True):
            self.response = response
            self.conversation_id = conversation_id
            self.continue_conversation = continue_conversation

    class AssistantContentDeltaDict(dict):
        pass

    class ToolResultContent:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    conv.AbstractConversationAgent = AbstractConversationAgent
    conv.AssistantContentDeltaDict = AssistantContentDeltaDict
    conv.ChatLog = ChatLog
    conv.ConversationEntity = ConversationEntity
    conv.ConversationEntityFeature = ConversationEntityFeature
    conv.ConversationInput = ConversationInput
    conv.ConversationResult = ConversationResult
    conv.ToolResultContent = ToolResultContent
    conv.async_set_agent = lambda hass, entry, agent: None
    conv.async_unset_agent = lambda hass, entry: None
    components.conversation = conv

    helpers = types.ModuleType("homeassistant.helpers")

    intent = types.ModuleType("homeassistant.helpers.intent")

    class IntentResponse:
        def __init__(self, language=None):
            self.language = language
            self.response_type = None
            self.speech = None
            self.error_code = None
            self.error_message = None

        def async_set_error(self, error_code, error_message):
            self.error_code = error_code
            self.error_message = error_message

        def async_set_speech(self, speech):
            self.speech = speech

    class IntentResponseErrorCode:
        FAILED_TO_HANDLE = "failed_to_handle"

    class IntentResponseType:
        ACTION_DONE = "action_done"
        QUERY_ANSWER = "query_answer"

    intent.IntentResponse = IntentResponse
    intent.IntentResponseErrorCode = IntentResponseErrorCode
    intent.IntentResponseType = IntentResponseType

    llm_mod = types.ModuleType("homeassistant.helpers.llm")

    class Tool:
        pass

    class ToolInput:
        def __init__(self, *, tool_name, tool_args, id=None, external=None):
            self.tool_name = tool_name
            self.tool_args = tool_args
            self.id = id
            self.external = external

    class ToolResult:
        def __init__(self, *, data, error=False):
            self.data = data
            self.error = error

    async def async_get_api(hass, api_id, llm_context):
        raise HomeAssistantError("no API installed in the stand-in")

    llm_mod.Tool = Tool
    llm_mod.ToolInput = ToolInput
    llm_mod.ToolResult = ToolResult
    llm_mod.async_get_api = async_get_api

    entity_platform = types.ModuleType(
        "homeassistant.helpers.entity_platform")

    class AddEntitiesCallback:
        pass

    entity_platform.AddEntitiesCallback = AddEntitiesCallback

    helpers.intent = intent
    helpers.llm = llm_mod
    helpers.entity_platform = entity_platform

    ha.core = core
    ha.config_entries = ce
    ha.exceptions = exceptions
    ha.const = ha_const
    ha.components = components
    ha.helpers = helpers

    names = {
        "homeassistant": ha,
        "homeassistant.core": core,
        "homeassistant.config_entries": ce,
        "homeassistant.exceptions": exceptions,
        "homeassistant.const": ha_const,
        "homeassistant.components": components,
        "homeassistant.components.conversation": conv,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.intent": intent,
        "homeassistant.helpers.llm": llm_mod,
        "homeassistant.helpers.entity_platform": entity_platform,
    }
    sys.modules.update(names)
    return set(names)


# What sys.modules holds for every homeassistant name this section
# could shadow, captured before it touches anything: with the real HA
# installed these are the real modules, and the load below must hand
# each one back. Deleting a name this file only shadowed removes the
# real module from under the harness's autouse fixtures — the exact
# issue #14 failure, every test in the suite errors at setup — so the
# restore below rebinds the original object when there was one and
# deletes the stub only when the name was this file's own.
_CONV_HA_NAMES = ("homeassistant", "homeassistant.core",
                  "homeassistant.config_entries",
                  "homeassistant.exceptions", "homeassistant.const",
                  "homeassistant.components",
                  "homeassistant.components.conversation",
                  "homeassistant.helpers",
                  "homeassistant.helpers.intent",
                  "homeassistant.helpers.llm",
                  "homeassistant.helpers.entity_platform")
_CONV_BEFORE = {name: sys.modules.get(name) for name in _CONV_HA_NAMES}

_conv_installed = _install_conversation_stand_in()
if not hasattr(typing, "override"):
    # conversation.py's @override marker decorator is 3.12 typing;
    # at runtime it is the identity function, so on an older
    # interpreter this stands in faithfully. CI's harness runs a
    # newer Python, where typing.override exists and this is a
    # no-op.
    typing.override = lambda func: func
_conv_pkg_name = "agentgateway_conversation_under_test"
_conv_pkg = types.ModuleType(_conv_pkg_name)
_conv_pkg.__path__ = [str(_COMPONENT_DIR)]
sys.modules[_conv_pkg_name] = _conv_pkg
_conv_mods = {}
# agw_client and const first: conversation.py's relative imports
# are real, and this package's agw_client is the same shipped file
# the loader at the top of this file execs.
for _name in ("agw_client", "const", "conversation"):
    _full = "%s.%s" % (_conv_pkg_name, _name)
    _spec = importlib.util.spec_from_file_location(
        _full, _COMPONENT_DIR / ("%s.py" % _name))
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[_full] = _module
    setattr(_conv_pkg, _name, _module)
    _spec.loader.exec_module(_module)
    _conv_mods[_name] = _module
conv_mod = _conv_mods["conversation"]
conv_const = _conv_mods["const"]
for _stub in _conv_installed:
    _original = _CONV_BEFORE[_stub]
    if _original is None:
        del sys.modules[_stub]  # this file installed the name
    else:
        sys.modules[_stub] = _original  # this file only shadowed it


def test_conversation_stand_in_leaves_real_homeassistant_modules_alone():  # verifier: guard-test
    """Loading this section must never replace or remove a real
    homeassistant module: the harness's autouse fixtures patch the
    real homeassistant names, and once a test file deletes them
    every test in the suite errors at setup (issue #14). With the
    real HA installed, every name the section shadows must be the
    very same object after the load as before it."""
    if not _CONV_HA:
        pytest.skip("no real homeassistant installed to protect")
    for name, before in _CONV_BEFORE.items():
        if before is not None:
            assert sys.modules.get(name) is before, (
                "this file removed or replaced the real %r module "
                "that was already in sys.modules" % name)


class ConvHass:
    """hass, as far as the streaming read goes: the event loop, and an
    executor job that really runs the blocking read in a thread the
    way HA's executor does — that thread is where a dropped
    connection raises."""

    def __init__(self, loop):
        self.loop = loop

    def async_add_executor_job(self, func, *args):
        return self.loop.run_in_executor(None, func, *args)


class ConvEntry:
    def __init__(self, **options):
        self.entry_id = "01ENTRY000000000000000001"
        self.data = {conv_const.CONF_BASE_URL: "https://gw.example/v1",
                     conv_const.CONF_API_KEY: KEY}
        self.options = {conv_const.CONF_MODEL: "gpt-test", **options}


class ConvUserInput:
    def __init__(self, text="kitchen lights?"):
        self.text = text
        self.language = "en"
        self.conversation_id = "conv-1"

    def as_llm_context(self, domain):
        return object()


def _drive_turn(entity_options, stream, llm_api=None,
                continue_conversation=True):
    """One full _async_handle_message turn: the entity, a chat log
    carrying the flag, and the module's chat_stream_events swapped for
    the given generator function — plus its llm.async_get_api for
    llm_api when the turn picks an HA LLM API. Both swaps are undone
    whatever the turn does."""
    entry = ConvEntry(**entity_options)
    chat_log = conv_mod.ChatLog()
    chat_log.continue_conversation = continue_conversation
    user_input = ConvUserInput()

    # the entity builds a requests.Session(); on a bare interpreter
    # the tests/conftest.py stand-in carries only the exception
    # hierarchy, so hand it an inert one — the session never gets used
    # here anyway, the stream function is swapped. The real requests
    # has Session, and is left alone.
    had_session = hasattr(conv_mod.requests, "Session")
    if not had_session:
        conv_mod.requests.Session = lambda: None

    original_stream = conv_mod.chat_stream_events
    original_get_api = conv_mod.llm.async_get_api
    conv_mod.chat_stream_events = stream
    if llm_api is not None:
        conv_mod.llm.async_get_api = llm_api
    try:
        entity = conv_mod.AgentgatewayConversation(entry)

        async def run():
            entity.hass = ConvHass(asyncio.get_running_loop())
            return await entity._async_handle_message(user_input,
                                                       chat_log)
        return asyncio.run(run())
    finally:
        conv_mod.chat_stream_events = original_stream
        conv_mod.llm.async_get_api = original_get_api
        if not had_session:
            del conv_mod.requests.Session


def test_a_stream_dropped_midway_is_an_error_not_a_complete_answer():
    """The review: a connection that drops or times out MID-stream
    makes iterating the SSE body raise requests' errors, not
    agw_client's — the read must queue that as a ConnectError event,
    or the turn ends with the partial text reported as a complete
    answer. On main the uncaught exception only leaves the read's
    finally queueing "done", which is exactly what the asserts below
    catch."""

    def dropped(base_url, api_key, session, body):
        yield ("text", "the kitchen light is ")
        raise requests.ConnectionError("peer closed connection")

    result = _drive_turn({conv_const.CONF_HA_LLM_API: ""}, dropped)
    assert result.response.error_message is not None, (
        "a dropped stream ended the turn with no error at all")
    assert "ConnectionError" in result.response.error_message
    assert result.response.speech is None, (
        "the partial answer was reported as the complete one")


def test_continue_conversation_follows_the_chat_log():
    """The review: continue_conversation must ride the chat log's
    flag, not the constant True — a reply that does not ask for
    anything back must stop a voice satellite from listening on. The
    flag's other way has to ride through too."""

    def answered(base_url, api_key, session, body):
        yield ("text", "The kitchen light is on.")

    result = _drive_turn({conv_const.CONF_HA_LLM_API: ""}, answered,
                         continue_conversation=False)
    assert result.response.speech == "The kitchen light is on."
    assert result.continue_conversation is False, (
        "the result ignored the chat log's flag — the constant True "
        "keeps every satellite listening after every reply")
    result = _drive_turn({conv_const.CONF_HA_LLM_API: ""}, answered,
                         continue_conversation=True)
    assert result.continue_conversation is True


def test_the_llm_api_prompt_is_in_the_system_prompt():
    """The review: with an HA LLM API selected, that API's api_prompt
    joins the system prompt, AFTER the configured one — the model has
    to be told what the API gives it, which the user's prompt cannot
    know."""
    bodies = []

    def recorder(base_url, api_key, session, body):
        bodies.append(body)
        return iter(())

    class FakeApi:
        tools = []
        api_prompt = "Use the exposed entities; answer briefly."

        async def async_call_tool(self, tool_input):
            raise AssertionError("no tool calls in this turn")

    async def get_api(hass, api_id, llm_context):
        assert api_id == "assist"
        return FakeApi()

    _drive_turn({conv_const.CONF_HA_LLM_API: "assist",
                 conv_const.CONF_PROMPT: "You are the home bot."},
                recorder, llm_api=get_api)
    assert len(bodies) == 1, "the turn made %d chat requests" % len(bodies)
    system = bodies[0]["messages"][0]
    assert system["role"] == "system"
    assert FakeApi.api_prompt in system["content"], (
        "the LLM API's own prompt never reached the model")
    assert (system["content"].index("You are the home bot.")
            < system["content"].index(FakeApi.api_prompt)), (
        "the API prompt must come after the configured prompt")
