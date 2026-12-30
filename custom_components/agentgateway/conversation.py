"""The Assist conversation agent for the Agentgateway integration
: a ConversationEntity that answers through an OpenAI-compatible
LLM route the user exposes on their agentgateway.

The HTTP and the OpenAI wire format live in agw_client; this module
only converts. HA's call path is ConversationEntity.async_process ->
_async_handle_message(user_input, chat_log): the base class raises
NotImplementedError there, and supported_languages is an abstract
property (homeassistant/components/conversation/entity.py, dev branch,
checked 2026-11-30). The chat log is HA's: it already holds the
current user text, its earlier turns are replayed as history, and our
assistant/tool messages are added back to it so the next turn sees
them. The reply comes back as an intent.IntentResponse inside
ConversationResult.

When the entry's options pick the "assist" LLM API, llm.async_get_api
gives an APIInstance whose .tools are offered to the route as OpenAI
functions and run with api.async_call_tool, and whose .api_prompt
joins the system prompt after the configured one; the loop runs at
most TOOL_CALL_ROUNDS (10) rounds; with no LLM API the model just
answers.

This module is HA glue: test_glue.py pins it to the shapes of the
HA core modules cited above — conversation's entity and chat log,
helpers' llm — test_init.py runs it inside real HA, and test_chat.py
drives a whole turn — the streamed read, the chat log's
continue_conversation, the LLM API prompt — against HA stand-ins the
way test_config_flow.py drives the config flow. The route's answer
is read from the streamed
SSE body (chat_stream_events): the blocking read runs in an executor
job that hands stream_events events to the event loop through a queue,
and the text deltas and tool calls go into HA's chat log through
chat_log.async_add_delta_content_stream with _attr_supports_streaming
set -- that is the token-by-token path to the frontend, the same one
Home Assistant's own conversation agents drive. A custom agent
has one; it just has to drive it.
"""
import asyncio
import json
import logging
from typing import Literal, override

import requests

from homeassistant.components.conversation import (
    AbstractConversationAgent,
    AssistantContentDeltaDict,
    ChatLog,
    ConversationEntity,
    ConversationEntityFeature,
    ConversationInput,
    ConversationResult,
    ToolResultContent,
    async_set_agent,
    async_unset_agent,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent, llm
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .agw_client import AuthError, ConnectError, ResponseError, \
    build_request, chat_stream_events
from .const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_HA_LLM_API,
    CONF_MAX_TOKENS,
    CONF_MODEL,
    CONF_PROMPT,
    CONF_TEMPERATURE,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DOMAIN,
    TOOL_CALL_ROUNDS,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    options = {**entry.data, **entry.options}
    if not options.get(CONF_MODEL):
        return  # no model picked in options: conversation is off
    async_add_entities([AgentgatewayConversation(entry)])


def _history_from_chat_log(chat_log: ChatLog,
                           current_text: str) -> list[dict]:
    """The chat log's text turns as route messages. async_get_chat_log
    already appended the current user text as the last entry; earlier
    turns are here too. Core-pipeline assistant messages with tool
    calls are skipped: those tool-call ids are not ours to replay, and
    an orphan tool_calls entry breaks the OpenAI shape."""
    out = []
    for item in chat_log.content:
        if item.role == "user":
            out.append({"role": "user", "content": item.content})
        elif item.role == "assistant" and not item.tool_calls:
            out.append({"role": "assistant", "content": item.content or ""})
    if not out or out[-1]["role"] != "user" or out[-1]["content"] != current_text:
        out.append({"role": "user", "content": current_text})
    return out


def _tool_result_text(result: llm.ToolResult) -> str:
    """An HA LLM API ToolResult's data -> one string for the tool
    message."""
    data = result.data
    if isinstance(data, str):
        return data
    return json.dumps(data, default=str)


class AgentgatewayConversation(ConversationEntity, AbstractConversationAgent):
    """Assist answers through the gateway route."""

    _attr_name = "Agentgateway"
    # HA only forwards an agent's partial replies to the frontend when
    # the entity says it streams; the deltas go through
    # chat_log.async_add_delta_content_stream below (review).
    _attr_supports_streaming = True

    def __init__(self, entry: ConfigEntry):
        super().__init__()
        options = {**entry.data, **entry.options}
        self._entry = entry
        self._session = requests.Session()
        # The executor jobs reading a stream, kept referenced while they
        # run so the loop cannot drop one mid-round.
        self._pumps: set[asyncio.Future] = set()
        self._base_url = options[CONF_BASE_URL]
        self._api_key = options.get(CONF_API_KEY, "")
        self._model = options.get(CONF_MODEL)
        self._prompt = options.get(CONF_PROMPT, "")
        self._ha_llm = options.get(CONF_HA_LLM_API, "assist")
        self._max_tokens = options.get(CONF_MAX_TOKENS, DEFAULT_MAX_TOKENS)
        self._temperature = options.get(CONF_TEMPERATURE,
                                        DEFAULT_TEMPERATURE)
        self._attr_unique_id = "%s-conversation" % entry.entry_id
        if self._ha_llm == "assist":
            self._attr_supported_features = (
                ConversationEntityFeature.CONTROL)

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """The route answers in whatever language it is asked."""
        return MATCH_ALL

    @override
    async def async_added_to_hass(self) -> None:
        """Show up in Assist's conversation-agent list."""
        await super().async_added_to_hass()
        async_set_agent(self.hass, self._entry, self)

    @override
    async def async_will_remove_from_hass(self) -> None:
        async_unset_agent(self.hass, self._entry)
        await super().async_will_remove_from_hass()

    def _result(self, user_input: ConversationInput, chat_log: ChatLog,
                text: str, error: str | None,
                used_tool: bool) -> ConversationResult:
        response = intent.IntentResponse(
            language=user_input.language or self.hass.config.language)
        if error:
            response.async_set_error(
                intent.IntentResponseErrorCode.FAILED_TO_HANDLE, error)
        else:
            response.response_type = (
                intent.IntentResponseType.ACTION_DONE if used_tool
                else intent.IntentResponseType.QUERY_ANSWER)
            response.async_set_speech(text or "(the route returned no text)")
        return ConversationResult(
            response=response,
            conversation_id=user_input.conversation_id,
            # the chat log's flag, not a constant (HACS review): a
            # reply that does not ask for anything back must stop a
            # voice satellite from sitting and listening after it
            continue_conversation=chat_log.continue_conversation,
        )

    @override
    async def _async_handle_message(self, user_input: ConversationInput,
                                    chat_log: ChatLog) -> ConversationResult:
        llm_context = user_input.as_llm_context(DOMAIN)
        api = None
        ha_tools: dict[str, llm.Tool] = {}
        prompt = self._prompt
        if self._ha_llm == "assist":
            try:
                api = await llm.async_get_api(self.hass, "assist",
                                              llm_context)
            except HomeAssistantError as err:
                return self._result(user_input, chat_log, "",
                                    "HA LLM API unavailable: %s" % err,
                                    False)
            ha_tools = {tool.name: tool for tool in api.tools}
            # the API's own instructions ride along AFTER the
            # configured prompt (HACS review): they tell the model
            # what the HA LLM API gives it — entities, tools, the
            # assistant context — which the user's prompt cannot know
            if api.api_prompt:
                prompt = ("%s\n\n%s" % (prompt, api.api_prompt)
                          if prompt else api.api_prompt)

        messages = _history_from_chat_log(chat_log, user_input.text)
        text = ""
        error = None
        used_tool = False
        for _round in range(TOOL_CALL_ROUNDS + 1):
            body = build_request(
                self._model, messages, prompt=prompt or None,
                tools=list(ha_tools.values()) or None,
                max_tokens=self._max_tokens,
                temperature=self._temperature)
            round_result: dict = {"text": "", "calls": []}
            try:
                # Feeding the stream IS the reply path: every text
                # delta reaches the chat log (and through it the
                # frontend) as it arrives, and consuming the stream to
                # the end is what appends the round's complete
                # assistant message to the log. round_result carries
                # the same text and tool calls on to the tool loop.
                async for _content in chat_log.async_add_delta_content_stream(
                        DOMAIN, self._deltas(body, round_result)):
                    pass
            except (AuthError, ConnectError, ResponseError) as err:
                # agw_client keeps the key out of these messages, so
                # this is safe to hand to the user as the error text.
                error = str(err)
                break
            text = round_result["text"]
            calls = round_result["calls"]
            if not calls:
                break
            used_tool = True
            messages.append({"role": "assistant", "content": text,
                             "tool_calls": calls})
            for call in calls:
                if api is not None and call["name"] in ha_tools:
                    try:
                        result = await api.async_call_tool(llm.ToolInput(
                            tool_name=call["name"],
                            tool_args=call["arguments"],
                            id=call["id"]))
                    except HomeAssistantError as err:
                        # a failing tool is an answer the model can
                        # recover from, not a dead turn
                        result = llm.ToolResult(
                            data={"error": type(err).__name__,
                                  "error_text": str(err)},
                            error=True)
                else:
                    result = llm.ToolResult(
                        data={"error": "tool_not_available"}, error=True)
                chat_log.async_add_assistant_content_without_tools(
                    ToolResultContent(agent_id=DOMAIN,
                                      tool_call_id=call["id"],
                                      tool_name=call["name"],
                                      result=result))
                messages.append({"role": "tool_result",
                                 "tool_call_id": call["id"],
                                 "name": call["name"],
                                 "content": _tool_result_text(result)})
        return self._result(user_input, chat_log, text, error, used_tool)

    async def _deltas(self, body: dict, round_result: dict):
        """One streamed round, as chat-log deltas.

        The SSE read is blocking requests, so it runs in an executor
        job that pushes chat_stream_events events onto a queue; this
        generator drains that queue, which is what keeps the reply
        streaming. The first delta opens the assistant message (with
        `role`) and later ones append to it, so the text and the tool
        calls of one answer land as a single assistant message -- the
        shape the next round and the next turn have to see. The tool
        calls are flagged external: this agent runs them itself
        through the HA LLM API in _async_handle_message, and the chat
        log must not run them a second time. round_result collects the
        round's text and calls for the tool loop.
        """
        queue: asyncio.Queue = asyncio.Queue()
        loop = self.hass.loop

        def read():
            try:
                for event in chat_stream_events(self._base_url,
                                                self._api_key,
                                                self._session, body):
                    loop.call_soon_threadsafe(queue.put_nowait, event)
            except (AuthError, ConnectError, ResponseError) as err:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", err))
            except requests.RequestException as err:
                # the connection dropped or timed out MID-stream:
                # iterating the SSE body raises requests', not
                # agw_client's errors. Queue it as a ConnectError so
                # the turn ends with an error — without this the
                # finally below queues "done" and the partial answer
                # is reported as complete (HACS review). The message
                # carries the URL and the exception type only, never
                # the key.
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    ("error", ConnectError("cannot read the stream from "
                                           "%s (%s)"
                                           % (self._base_url,
                                              type(err).__name__))))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

        pump = self.hass.async_add_executor_job(read)
        self._pumps.add(pump)
        pump.add_done_callback(self._pumps.discard)

        new_message = True
        while True:
            kind, payload = await queue.get()
            if kind == "done":
                return
            if kind == "error":
                raise payload

            delta: AssistantContentDeltaDict = {}
            if kind == "text":
                round_result["text"] += payload
                delta["content"] = payload
            else:  # ("tool_calls", calls), assembled at the stream's end
                round_result["calls"] = payload
                delta["tool_calls"] = [
                    llm.ToolInput(tool_name=call["name"],
                                  tool_args=call["arguments"],
                                  id=call["id"],
                                  external=True)
                    for call in payload]

            if new_message:
                delta["role"] = "assistant"
                new_message = False
            yield delta
