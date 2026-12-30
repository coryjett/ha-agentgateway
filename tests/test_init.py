"""The integration inside a real Home Assistant (issue #3).

These tests run the component the way HA's loader does — manifest,
config flow, entry setup, platform forwarding, options flow — against
the core the harness pins (requirements_test.txt: pytest-homeassistant-
custom-component 0.13.375, homeassistant 2026.10.4). Two loader-level
bugs reached the live HA on 2026-11-30 and no AST-pinned test could
see them: an options flow hook declared async — HA calls
async_get_options_flow synchronously, got a coroutine it never
awaits, and the options flow 500s — and a device-class member the
pinned core's enum lacks — an AttributeError while the platform is
imported loses every sensor of the integration. Both fail here, at
the exact layer they broke: test_options_flow_opens drives the hook
through HA's options manager, and the setup test imports and
registers the platforms through HA's platform machinery.

All HTTP is mocked, no network: every requests.Session the
integration builds — the flow's list_models probe, the endpoints
poll, a Prometheus query, the admin config_dump — comes from the
patched factory below and answers from the routing table; an
unrouted URL raises instead of reaching the wire.

The four tests skip — collected, marked, reported with a reason —
when the HA test stack is not fully installed here: the core the
harness pins needs Python >= 3.14, and below that there is no
homeassistant to test inside; and these tests are async def, so
they need pytest-asyncio registered too — the harness plugin
installs itself without it, and a pytest that has no plugin to run
an async def reports it as a failure, which would read as a broken
component rather than an incomplete environment. They are
skip-marked, not importorskipped: a module-level
importorskip leaves pytest with nothing collected (exit 5, which
reads as a failure), while a skip mark keeps the plain suite green
and collectable either way (tests/conftest.py explains both sides
of that).
"""
import pathlib
from unittest import mock

import pytest

try:
    import requests
    # the tests below are async def: without pytest-asyncio registered
    # they cannot run at all (the harness plugin installs itself
    # without it, and pytest then reports an async test as a failure),
    # so the import guard covers it alongside the harness itself
    import pytest_asyncio  # noqa: F401
    from homeassistant.components.conversation.agent_manager import (
        async_get_agent,
    )
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.agentgateway import PLATFORMS
    from custom_components.agentgateway.const import (
        CONF_ADMIN_URL,
        CONF_API_KEY,
        CONF_BASE_URL,
        CONF_DEPLOYMENT_MODE,
        CONF_METRICS_ENDPOINTS,
        CONF_METRICS_SOURCE,
        CONF_MODEL,
        DOMAIN,
        MODE_STANDALONE,
        SOURCE_ENDPOINTS,
        SOURCE_PROMETHEUS,
    )
except ImportError:
    pytestmark = pytest.mark.skip(
        reason="the HA test stack (homeassistant, pytest-homeassistant-"
               "custom-component, pytest-asyncio) is not fully "
               "installed here")

# --- the canned HTTP answers ---------------------------------------------------

BASE_URL = "http://gateway.test/v1"
METRICS_URL = "http://gateway.test:15020/metrics"

# the real captured gateway text the no-HA suite already pins the parser
# to — the endpoints poll and the flow's probe parse this for real
METRICS_TEXT = (
    pathlib.Path(__file__).parent / "fixtures" / "metrics_15020.txt"
).read_text()

MODELS = {"data": [{"id": "model-a"}, {"id": "model-b"}]}
PROM_OK = {"status": "success", "data": {"result": []}}
DUMP = {"binds": [], "routes": [], "policies": [], "backends": [],
        "models": []}


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("fake response carries no JSON body")
        return self._payload


def _route(url):
    if url.endswith("/models"):
        return FakeResponse(payload=MODELS)
    if url.endswith("/metrics"):
        return FakeResponse(text=METRICS_TEXT)
    if url.endswith("/api/v1/query"):
        return FakeResponse(payload=PROM_OK)
    if url.endswith("/config_dump"):
        return FakeResponse(payload=DUMP)
    # never reach the wire: an URL no test planned for is a bug in
    # the test, and a ConnectionError surfaces it as the ConnectError
    # the core raises for unreachable endpoints
    raise requests.ConnectionError("unrouted URL in test: %s" % url)


class FakeSession:
    """Stands in for requests.Session (patched below, so every
    Session() the integration builds is one of these)."""

    def get(self, url, **kwargs):
        return _route(url)

    def post(self, url, **kwargs):
        return _route(url)


@pytest.fixture(autouse=True)
def _fake_http():
    """Mock ALL HTTP for every test in this module: the integration
    modules call requests.Session() at run time, so patching the
    attribute swaps every session they build."""
    with mock.patch.object(requests, "Session", FakeSession):
        yield


def _entry(**options):
    """A standalone entry on the endpoints source — the mode/source
    combination whose defaults the flow test also pins."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=BASE_URL,
        data={
            CONF_BASE_URL: BASE_URL,
            CONF_API_KEY: "test-key",
            CONF_DEPLOYMENT_MODE: MODE_STANDALONE,
            CONF_METRICS_SOURCE: SOURCE_ENDPOINTS,
            CONF_METRICS_ENDPOINTS: [METRICS_URL],
            CONF_ADMIN_URL: "",
        },
        options=options,
    )


# --- the tests -----------------------------------------------------------------

async def test_config_flow_creates_entry(hass):  # verifier: guard-test
    """user step -> metrics menu -> endpoints form -> create_entry,
    with the flow's probes (list_models, the endpoints poll) answered
    by the fake session."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: BASE_URL,
         CONF_API_KEY: "test-key",
         CONF_DEPLOYMENT_MODE: MODE_STANDALONE})
    # standalone lists its source first; the menu is a real step of
    # the flow, and the user picks it
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "metrics"
    assert list(result["menu_options"]) == [SOURCE_ENDPOINTS,
                                            SOURCE_PROMETHEUS, "skip"]

    # HA 2026.10 menus are configured with {"next_step_id": <step>}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_ENDPOINTS})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == SOURCE_ENDPOINTS

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_METRICS_ENDPOINTS: METRICS_URL, CONF_ADMIN_URL: ""})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == BASE_URL
    assert entry.data[CONF_BASE_URL] == BASE_URL
    assert entry.data[CONF_METRICS_SOURCE] == SOURCE_ENDPOINTS
    assert entry.data[CONF_METRICS_ENDPOINTS] == [METRICS_URL]

    # the entry the flow created sets up for real
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_entry_sets_up_and_loads_platforms(hass):  # verifier: guard-test
    """An entry reaches LOADED, and every platform in PLATFORMS
    imported and registered entities — a device-class or import error
    in a platform (the enum-member bug above) fails this, not just
    the log."""
    entry = _entry(**{CONF_MODEL: "model-a"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    registry = er.async_get(hass)
    registered = er.async_entries_for_config_entry(registry,
                                                   entry.entry_id)
    domains = {reg.domain for reg in registered}
    assert {p.value for p in PLATFORMS} <= domains

    # the registered entities have states — registered but never
    # added is not "loaded platforms"
    for reg in registered:
        assert hass.states.get(reg.entity_id) is not None, (
            "%s registered but has no state" % reg.entity_id)


async def test_options_flow_opens(hass):  # verifier: guard-test
    """HA calls async_get_options_flow SYNCHRONOUSLY: declared async
    it hands back a coroutine HA never awaits and the options flow
    500s — the first bug above. Opening the flow through HA's options
    manager must yield the init form."""
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"


async def test_conversation_agent_registered(hass):  # verifier: guard-test
    """With a model set in options the conversation platform adds
    its entity, and the entity registers itself as an Assist agent —
    the point of the integration."""
    entry = _entry(**{CONF_MODEL: "model-a"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    conv = [reg for reg in er.async_entries_for_config_entry(
        registry, entry.entry_id) if reg.domain == "conversation"]
    assert conv, "no conversation entity registered for the entry"
    assert hass.states.get(conv[0].entity_id) is not None

    # async_set_agent keyed it by entry id (conversation/agent_manager)
    agent = async_get_agent(hass, entry.entry_id)
    assert agent is not None
    assert agent.supports_streaming
