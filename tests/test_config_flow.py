"""The config flow's steps — reconfigure, setup and options — driven for real, two ways.

The reconfigure step's promise — an existing entry keeps its id,
unique id and entity ids while its mode, metrics fields and admin
URL change — is behaviour, not structure, and AST cannot check it.
What makes the flow untestable is really only its three HA imports
(config_entries, core and the helpers.selector the masked API key
field needs) and voluptuous; everything else it calls (list_models,
_probe_endpoints, prometheus_query, config_dump) is the HA-free
core the rest of the suite already exercises through fake sessions.

Which way the steps are driven depends on what is installed:

* Home Assistant importable (CI installs it with the pinned
  pytest-homeassistant-custom-component harness): config_flow.py is
  loaded against the real homeassistant modules and the steps run
  through the harness's hass fixture with a MockConfigEntry — the
  real ConfigFlow._get_reconfigure_entry and
  async_update_reload_and_abort against the real entry manager. The
  one seam is hass.config_entries.async_schedule_reload: HA's
  reload would set up the agentgateway integration for real inside
  the test hass, so the tests record the scheduled entry id instead
  of letting it run. Nothing here touches a homeassistant name in
  sys.modules: the harness's own autouse fixtures patch
  homeassistant.util.logging and friends, and every test errors at
  setup once a test file swaps those names out from under them
  (issue #12).

* Home Assistant not importable (bare interpreter, no harness):
  stand in for exactly those HA names (config_entries, core and the
  helpers.selector the masked API key field needs), load config_flow.py
  from the component as a package member (its relative imports are
  real), and drive the steps with the user_input dicts HA hands
  them after validating the form. The stand-ins are minimal on
  purpose: the ConfigFlow base returns the same result dicts HA's
  flow manager passes downstream and applies
  async_update_reload_and_abort to a plain fake entry the way HA
  applies it to a real one.

Either way the voluptuous stand-in constructs forms (its Markers
carry the key in .schema like the real ones; the real voluptuous
keeps a Marker's default in a zero-arg factory and marks "no
default" with its UNDEFINED sentinel, the stand-in keeps the
value and its own sentinel, and _field_defaults unwraps both
spellings) but does not validate — HA validates in production,
and these tests call the steps with already-valid input, as HA
does — and it prefers the real package whenever that is
importable. What this file installs into
sys.modules it removes once the module is loaded, and it removes
only what it installed: a name that was already in sys.modules
before this file ran is never replaced or deleted (the guard test
below pins that). The loaded module's `requests` is swapped per
test for a routing session, so "reachable" and "unreachable" mean
exactly what the fake routes say. Both paths assert the same
outcome: same entry id, same unique id, new data.
"""
import asyncio
import importlib.util
import pathlib
import sys
import types

import pytest

import requests  # real, or the tests/conftest.py stand-in — the
                 # classes agw_client and _probe_endpoints catch

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "agentgateway"

_NO_PAYLOAD = object()


# --- the HA stand-ins (only installed when HA is not importable) -------------

def _install_homeassistant_stand_in():
    ha = types.ModuleType("homeassistant")
    core = types.ModuleType("homeassistant.core")
    core.callback = lambda func: func

    ce = types.ModuleType("homeassistant.config_entries")

    class ConfigFlow:
        VERSION = 1

        def __init_subclass__(cls, domain=None, **kwargs):
            # HA's metaclass takes the flow's domain as a class
            # keyword; accept and ignore it here.
            super().__init_subclass__(**kwargs)

        async def async_set_unique_id(self, unique_id, **kwargs):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self, **kwargs):
            pass

        def async_show_form(self, *, step_id, data_schema=None,
                            errors=None, description_placeholders=None,
                            **kwargs):
            return {"type": "form", "step_id": step_id,
                    "data_schema": data_schema,
                    "errors": errors if errors is not None else {},
                    "description_placeholders": description_placeholders}

        def async_show_menu(self, *, step_id, menu_options, **kwargs):
            return {"type": "menu", "step_id": step_id,
                    "menu_options": menu_options}

        def async_create_entry(self, *, title, data, **kwargs):
            return {"type": "create_entry", "title": title, "data": data}

        def _get_reconfigure_entry(self):
            return self.config_entry

        def async_update_reload_and_abort(self, entry, *, data=None,
                                          data_updates=None, reason=None,
                                          **kwargs):
            # what HA does to the entry, minus the reload: replace
            # (data) or merge (data_updates), then abort the flow.
            merged = dict(data) if data is not None else dict(entry.data)
            if data_updates is not None:
                merged.update(data_updates)
            entry.data = merged
            return {"type": "abort",
                    "reason": reason or "reconfigure_successful"}

    class OptionsFlow:
        # the same result dicts the ConfigFlow stand-in returns: the
        # options step is driven exactly like a config step
        def __init__(self, config_entry=None, **kwargs):
            self.config_entry = config_entry

        def async_show_form(self, *, step_id, data_schema=None,
                            errors=None, description_placeholders=None,
                            **kwargs):
            return {"type": "form", "step_id": step_id,
                    "data_schema": data_schema,
                    "errors": errors if errors is not None else {},
                    "description_placeholders": description_placeholders}

        def async_create_entry(self, *, title, data, **kwargs):
            return {"type": "create_entry", "title": title, "data": data}

    ce.ConfigFlow = ConfigFlow
    ce.OptionsFlow = OptionsFlow
    ha.config_entries = ce
    ha.core = core

    # homeassistant.helpers.selector: the flow masks the API key with
    # a TextSelector(type=PASSWORD). The real TextSelectorConfig is a
    # TypedDict — called, it is just the dict — and the real
    # TextSelector stores its config on .config; TextSelectorType is a
    # StrEnum, so its PASSWORD compares equal to "password", exactly
    # what the stand-in's plain string does for the test below.
    helpers = types.ModuleType("homeassistant.helpers")
    selector = types.ModuleType("homeassistant.helpers.selector")

    class TextSelectorType:
        TEXT = "text"
        PASSWORD = "password"

    class TextSelector:
        def __init__(self, config=None):
            self.config = dict(config) if config else {}

        def __call__(self, value):
            # the real Selector is callable — it validates the value
            # and returns it — and voluptuous accepts a schema value
            # only if it is; with the real voluptuous installed (the
            # harness brings it) a non-callable stand-in would make
            # the flow's own vol.Schema fail to compile
            return value

    def TextSelectorConfig(**kwargs):
        return kwargs

    selector.TextSelector = TextSelector
    selector.TextSelectorConfig = TextSelectorConfig
    selector.TextSelectorType = TextSelectorType
    helpers.selector = selector
    ha.helpers = helpers

    names = {"homeassistant": ha,
             "homeassistant.config_entries": ce,
             "homeassistant.core": core,
             "homeassistant.helpers": helpers,
             "homeassistant.helpers.selector": selector}
    sys.modules.update(names)
    return set(names)


def _voluptuous_stand_in():
    try:
        import voluptuous
        return voluptuous, True
    except ImportError:
        pass

    mod = types.ModuleType("voluptuous")

    class _Unset:
        def __repr__(self):
            return "<default>"

    unset = _Unset()

    class Schema:
        def __init__(self, schema):
            self.schema = schema

        def __call__(self, data):
            return data

    class _Marker:
        # the validated key in .schema like the real Marker; the
        # default (or the module-level `default` sentinel) in
        # .default as the value itself — the real voluptuous wraps
        # it in a zero-arg factory instead, which _field_defaults
        # unwraps
        def __init__(self, schema, default=unset, description=None,
                     msg=None):
            self.schema = schema
            self.default = default
            self.description = description
            self.msg = msg

        def __hash__(self):
            return id(self)

    class Required(_Marker):
        pass

    class Optional(_Marker):
        pass

    class In:
        def __init__(self, choices):
            self.choices = list(choices)

        def __call__(self, value):
            if value not in self.choices:
                raise ValueError("%r is not one of %s"
                                 % (value, self.choices))
            return value

    class All:
        def __init__(self, *validators):
            self.validators = validators

        def __call__(self, value):
            for validator in self.validators:
                value = validator(value)
            return value

    class Coerce:
        def __init__(self, typ):
            self.typ = typ

        def __call__(self, value):
            return self.typ(value)

    class Range:
        def __init__(self, min=None, max=None):
            self.min = min
            self.max = max

        def __call__(self, value):
            if self.min is not None and value < self.min:
                raise ValueError("%r below %r" % (value, self.min))
            if self.max is not None and value > self.max:
                raise ValueError("%r above %r" % (value, self.max))
            return value

    for name, obj in (("Schema", Schema), ("Required", Required),
                      ("Optional", Optional), ("In", In), ("All", All),
                      ("Coerce", Coerce), ("Range", Range),
                      ("default", unset)):
        setattr(mod, name, obj)
    sys.modules["voluptuous"] = mod
    return mod, False


# --- load the flow under test -------------------------------------------------

# What sys.modules holds for the homeassistant names this file could
# disturb, captured before this file touches anything; the guard
# test below compares the state after the loading against this.
_HA_NAMES = ("homeassistant", "homeassistant.core",
             "homeassistant.config_entries", "homeassistant.helpers",
             "homeassistant.helpers.selector", "homeassistant.util")
_HA_BEFORE = {name: sys.modules.get(name) for name in _HA_NAMES}
# The Tests workflow installs the pinned harness, which brings
# homeassistant itself (requirements_test.txt); when it is
# importable the flow is loaded against the real thing and no
# homeassistant name is touched at all.
_HA = importlib.util.find_spec("homeassistant") is not None
# the harness PLUGIN, whose autouse fixtures request loop fixtures the
# installed pytest-asyncio may not provide or may not drive (event_loop
# on the 0.13.109/0.13.11x line; configure_event_loop and friends on
# the newer ones) — tests/conftest.py shims and overrides those; the
# tests below pin both
_HARNESS = (importlib.util.find_spec(
    "pytest_homeassistant_custom_component") is not None)

_ha_installed = set()
if not _HA:
    _ha_installed = _install_homeassistant_stand_in()
vol, _vol_real = _voluptuous_stand_in()

_PKG = "agentgateway_flow_under_test"
_pkg = types.ModuleType(_PKG)
_pkg.__path__ = [str(COMPONENT)]
sys.modules[_PKG] = _pkg
_mods = {}
for _name in ("const", "agw_client", "config_flow"):
    _full = "%s.%s" % (_PKG, _name)
    _spec = importlib.util.spec_from_file_location(
        _full, COMPONENT / ("%s.py" % _name))
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[_full] = _module
    setattr(_pkg, _name, _module)
    _spec.loader.exec_module(_module)
    _mods[_name] = _module

cf = _mods["config_flow"]
const = _mods["const"]

# Remove only what this file installed — with the real HA loaded
# (CI) that is nothing, and every homeassistant name stays exactly
# where the harness left it. Without HA, a later `import
# homeassistant` should still fail like it does on main, not
# silently get a fake.
for _stub in _ha_installed:
    del sys.modules[_stub]
if not _vol_real:
    del sys.modules["voluptuous"]

# The real-HA path's tools. Both imports are present exactly when
# the harness is installed; without it the tests that use them
# skip. config_flow's own exec above already imported the real
# homeassistant.config_entries when HA was importable.
try:
    from homeassistant import config_entries as _ha_config_entries
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
    )
except ImportError:
    _ha_config_entries = None
    MockConfigEntry = None

_STAND_IN = pytest.mark.skipif(
    _HA, reason="with homeassistant installed the flow is driven "
                "against the real ConfigFlow instead")
# The harness pin decides which core runs here (requirements_test.txt
# — 2026.10.4 today), but a venv that resolved an older core must
# skip, not fail: the reconfigure flow these tests drive is built
# through the flow context's SOURCE_RECONFIGURE and the real
# _get_reconfigure_entry, an API older cores simply do not have.
# And the steps are async def, so they need a pytest-asyncio to
# drive them at all: a venv with the harness but without that
# plugin (the harness line up to 0.13.11x never installs it) cannot
# run them, and pytest without it reports an async test as a
# failure. Same rule as test_init.py's skip marks — an environment
# that cannot run the HA-backed tests reports a reason, never a
# failure.
_REAL_HA = pytest.mark.skipif(
    MockConfigEntry is None
    or not hasattr(_ha_config_entries, "SOURCE_RECONFIGURE")
    or importlib.util.find_spec("pytest_asyncio") is None,
    reason="needs homeassistant and pytest-homeassistant-custom-component, "
           "with a core new enough to carry the reconfigure API, and "
           "pytest-asyncio to drive the async steps")


# --- the fakes a driven step needs --------------------------------------------

BASE_URL = "https://gateway.example/v1"
METRICS_URL = "http://gateway.example:15020/metrics"
ADMIN_URL = "http://gateway.example:15000"
PROM_URL = "http://prometheus.example:9090"

METRICS_TEXT = 'gen_ai_client_token_usage_sum{route="a"} 5\n'
DUMP = {"binds": [], "routes": [], "policies": [], "backends": [],
        "models": []}
PROM_ANSWER = {"status": "success", "data": {"result": []}}


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=_NO_PAYLOAD):
        self.status_code = status_code
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is _NO_PAYLOAD:
            raise ValueError("not JSON")
        return self._payload


class RoutingSession:
    """get(url, ...) -> the route's FakeResponse; a URL with no route
    is unreachable — requests.ConnectionError, the class agw_client
    and _probe_endpoints both translate."""

    def __init__(self, routes):
        self._routes = routes

    def get(self, url, **kwargs):
        handler = self._routes.get(url)
        if handler is None:
            raise requests.ConnectionError("cannot reach %s" % url)
        return handler()


class FakeHass:
    async def async_add_executor_job(self, func, *args):
        return func(*args)


ENTRY_ID = "01ENTRY000000000000000001"


class FakeEntry:
    """Only the attributes the flow touches: entry_id, data,
    unique_id."""

    def __init__(self, entry_id, data, unique_id):
        self.entry_id = entry_id
        self.data = dict(data)
        self.unique_id = unique_id
        self.options = {}


def _entry_data(**overrides):
    """A standalone entry with an endpoints source and no admin URL
    — the entry the reconfigure tests change, shared by both paths
    so they drive the same thing."""
    data = {
        const.CONF_BASE_URL: BASE_URL,
        const.CONF_API_KEY: "secret",
        const.CONF_DEPLOYMENT_MODE: const.MODE_STANDALONE,
        const.CONF_METRICS_SOURCE: const.SOURCE_ENDPOINTS,
        const.CONF_METRICS_ENDPOINTS: [METRICS_URL],
        const.CONF_ADMIN_URL: "",
    }
    data.update(overrides)
    return data


def _entry(**overrides):
    return FakeEntry(entry_id=ENTRY_ID, data=_entry_data(**overrides),
                     unique_id=BASE_URL)


def _swap_requests(routes):
    # the flow builds its own requests.Session() (in _probe_endpoints
    # and for the prometheus_query / config_dump calls): swap the
    # module's requests for one whose sessions follow the routes.
    cf.requests = types.SimpleNamespace(
        Session=lambda: RoutingSession(routes),
        RequestException=requests.RequestException)


def _reconfigure_flow(entry, routes):
    _swap_requests(routes)
    flow = cf.AgentgatewayConfigFlow()
    flow.hass = FakeHass()
    flow.config_entry = entry
    return flow


def _ha_reconfigure_flow(hass, entry, routes):
    # the same flow, set up the way HA's reconfigure flow manager
    # sets it up: the real _get_reconfigure_entry resolves the entry
    # through the flow context and the real entry manager, so the
    # MockConfigEntry has to be added to the test hass first.
    _swap_requests(routes)
    flow = cf.AgentgatewayConfigFlow()
    flow.hass = hass
    flow.context = {"source": _ha_config_entries.SOURCE_RECONFIGURE,
                    "entry_id": entry.entry_id}
    return flow


def _field_defaults(data_schema):
    """{field: default} for the schema fields that carry one.

    The two spellings of "carries a default" are both read here:
    the real voluptuous Marker keeps the key in .schema and the
    default in .default as a zero-arg factory (Optional(k,
    default=v).default is default_factory(v) — the value wrapped
    in a lambda unless it is already callable — and its UNDEFINED
    sentinel marks a field with no default), the stand-in keeps
    the value itself and its own sentinel (vol.default). Unwrap
    the factory so either way the dict maps field -> the value
    the form was built with."""
    no_default = (None, getattr(vol, "UNDEFINED", None),
                  getattr(vol, "default", None))
    out = {}
    for key in data_schema.schema:
        default = getattr(key, "default", None)
        if any(default is sentinel for sentinel in no_default):
            continue
        if callable(default):
            default = default()
        out[getattr(key, "schema", key)] = default
    return out


def _ok(text=None, payload=None):
    def handler():
        return FakeResponse(text=text or "", payload=payload)
    return handler


def _schema_fields(data_schema):
    """{field: validator} for one shown form's schema — the marker
    unwrap of _field_defaults, keeping the validator instead of the
    default."""
    return {getattr(key, "schema", key): validator
            for key, validator in data_schema.schema.items()}


# --- the HACS review fixes (masked key, metrics probe, options) ---------------
#
# These run against the stand-in ConfigFlow AND the real one: the
# steps they drive need only an async_add_executor_job on hass and
# the plain dicts async_show_form / async_create_entry return — the
# real FlowManager builds those without a flow context. The real
# reconfigure step is the exception: its _get_reconfigure_entry
# resolves through the flow context and the entry manager, so the
# reconfigure scans below are stand-in-only (the _REAL_HA tests
# further down drive reconfigure against a real hass).

def test_api_key_fields_are_password_selectors():
    """The review: the bearer key is a secret, so every flow schema
    field that asks for CONF_API_KEY is a TextSelector of type
    PASSWORD — masked in the UI — not a bare str. The user step is
    the step that asks for it (the reconfigure step does not: the
    key is the entry's identity there); with HA stood in the
    reconfigure form is scanned too, so a step that starts offering
    the key cannot offer it unmasked."""
    flow = cf.AgentgatewayConfigFlow()
    flow.hass = FakeHass()
    fields = _schema_fields(
        asyncio.run(flow.async_step_user())["data_schema"])
    assert const.CONF_API_KEY in fields, "the user step lost the key"
    selector = fields[const.CONF_API_KEY]
    assert isinstance(selector, cf.TextSelector), (
        "the user step's API key field is %s, not a TextSelector"
        % type(selector).__name__)
    assert selector.config.get("type") == "password", (
        "the API key field is not masked: config %r" % selector.config)

    if not _HA:
        # stand-in only: the real step's _get_reconfigure_entry
        # needs the flow context and the entry manager (the
        # _REAL_HA tests drive that path against a real hass)
        fields = _schema_fields(asyncio.run(
            _reconfigure_flow(_entry(), {}).async_step_reconfigure())
            ["data_schema"])
    else:
        fields = {}
    if const.CONF_API_KEY in fields:
        selector = fields[const.CONF_API_KEY]
        assert isinstance(selector, cf.TextSelector), (
            "the reconfigure step's API key field is not a TextSelector")
        assert selector.config.get("type") == "password", (
            "the reconfigure step's API key field is not masked")


def test_probe_returns_false_on_a_non_metrics_page():
    """The review: an endpoint that answers 200 with something that is
    not exposition text — an HTML proxy page — makes
    parse_prometheus_text raise ResponseError. _probe_endpoints must
    catch that and return False, so both callers — the endpoints step
    of setup and the reconfigure step — show their invalid_metrics
    error instead of an unknown one."""
    html = "<html><body>502 from the proxy in front of the gateway" \
           "</body></html>"
    routes = {METRICS_URL: _ok(text=html)}

    _swap_requests(routes)
    assert cf._probe_endpoints([METRICS_URL]) is False, (
        "an HTML page read as metrics text")

    flow = cf.AgentgatewayConfigFlow()
    flow.hass = FakeHass()
    result = asyncio.run(flow.async_step_endpoints({
        const.CONF_METRICS_ENDPOINTS: METRICS_URL,
        const.CONF_ADMIN_URL: "",
    }))
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_metrics"}

    if not _HA:
        # stand-in only: the real step's _get_reconfigure_entry
        # needs the flow context and the entry manager (the
        # _REAL_HA tests drive that path against a real hass)
        entry = _entry()
        result = asyncio.run(_reconfigure_flow(entry, routes)
                              .async_step_reconfigure({
                                  const.CONF_DEPLOYMENT_MODE:
                                      const.MODE_STANDALONE,
                                  const.CONF_METRICS_ENDPOINTS:
                                      METRICS_URL,
                                  const.CONF_ADMIN_URL: "",
                              }))
        assert result["type"] == "form"
        assert result["errors"] == {"base": "invalid_metrics"}
        # refused: the entry keeps the source it had
        assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


def test_options_save_without_a_model_and_poll_interval_has_a_minimum():
    """The review: the options step's model field carries the empty
    choice, so the options can be saved to change only the poll
    interval or the breakdown — no model, conversation agent off —
    and the poll interval has a 10 s floor: a 0 would hammer the
    gateway's metrics endpoint every second."""
    entry = _entry()
    entry.options = {const.CONF_MODEL: "gpt-test",
                     const.CONF_POLL_INTERVAL: 60}
    _swap_requests({BASE_URL + "/models": _ok(payload={
        "data": [{"id": "gpt-test"}, {"id": "oai-mini"}]})})
    flow = cf.AgentgatewayOptionsFlow(entry)
    flow.hass = FakeHass()
    form = asyncio.run(flow.async_step_init())
    assert form["type"] == "form" and form["step_id"] == "init"

    fields = _schema_fields(form["data_schema"])
    # the route answered models: the field is a choice list, and the
    # empty choice — no model — is on it (a bare vol.In(models) would
    # reject it)
    assert fields[const.CONF_MODEL]("") == ""
    assert fields[const.CONF_MODEL]("gpt-test") == "gpt-test"
    # the poll interval floor: 30 s passes, 0 is refused. The error
    # type is whichever voluptuous is in play: the real one raises
    # vol.Invalid, the stand-in raises ValueError.
    assert fields[const.CONF_POLL_INTERVAL](30) == 30
    with pytest.raises(getattr(vol, "Invalid", ValueError)):
        fields[const.CONF_POLL_INTERVAL](0)

    # and the step saves the form as HA hands it back after
    # validating: empty model, new poll interval, nothing else moved
    result = asyncio.run(flow.async_step_init({
        const.CONF_MODEL: "",
        const.CONF_PROMPT: "",
        const.CONF_HA_LLM_API: "assist",
        const.CONF_MAX_TOKENS: 4096,
        const.CONF_TEMPERATURE: 0.7,
        const.CONF_POLL_INTERVAL: 30,
        const.CONF_BREAKDOWN_ENABLED: False,
        const.CONF_BREAKDOWN_LABEL: "agent",
        const.CONF_WINDOW: "24h",
        const.CONF_TOP_N: 8,
        const.CONF_LLM_ONLY_BREAKDOWN: True,
    }))
    assert result["type"] == "create_entry"
    assert result["data"][const.CONF_MODEL] == ""
    assert result["data"][const.CONF_POLL_INTERVAL] == 30


# --- the rule that broke CI (issue #12) ---------------------------------------

def test_config_flow_leaves_real_homeassistant_modules_alone():
    """Loading this file must never replace or remove a real
    homeassistant module. The harness's autouse fixtures patch
    homeassistant.util.logging (fail_on_log_exception) and more,
    and once this file deletes the real homeassistant from
    sys.modules every test in the suite errors at setup. When the
    real HA is installed, the sys.modules entries for the four
    names below must be the very same objects after this file's
    module loading as before it."""
    if not _HA:
        pytest.skip("no real homeassistant installed to protect")
    for name, before in _HA_BEFORE.items():
        if before is not None:
            assert sys.modules.get(name) is before, (
                "this file removed or replaced the real %r module "
                "that was already in sys.modules" % name)


# --- the rule that errored every test in the rework rounds ---------------------

@pytest.mark.skipif(
    not _HARNESS,
    reason="without the harness plugin nothing asks for event_loop, and "
           "tests/conftest.py registers its shim only with the plugin")
def test_event_loop_fixture_resolves_when_the_harness_is_installed(
        event_loop):  # verifier: guard-test
    """The harness plugin (0.13.109/0.13.11x line) installs autouse
    fixtures over every test that take an event_loop argument —
    enable_event_loop_debug and verify_cleanup — but does not provide
    that fixture itself, and pytest-asyncio 1.x removed it (a venv
    without any pytest-asyncio never had it). With nothing to answer
    the request, EVERY test in the suite errored at setup with
    "fixture 'event_loop' not found" — both rework rounds of this
    issue. tests/conftest.py registers a plain-loop shim exactly when
    no registered plugin owns the fixture; this pins that whenever the
    harness plugin is installed the name resolves to a usable event
    loop, whichever pytest-asyncio (or none) the venv resolved."""
    assert isinstance(event_loop, asyncio.AbstractEventLoop)


@pytest.mark.skipif(
    not _HARNESS,
    reason="nothing to drive or override when the harness package is "
           "absent")
def test_harness_loop_fixtures_are_driven_or_overridden(request):
    """The newer harness lines autouse loop fixtures an undriven run
    turns into a setup error for EVERY test: configure_event_loop and
    enable_event_loop_debug are async def on plain @pytest.fixture
    (only pytest-asyncio in auto mode runs those), and verify_cleanup
    calls asyncio.get_event_loop(), which from Python 3.14 on raises
    when no loop is current. This sync test only gets to run at all if
    tests/conftest.py overrode them (or a driver owns them); pin which
    of the two this run is, so a future conftest cannot quietly drop
    the override and re-error the whole suite."""
    if getattr(request.config, "_agw_async_driven", True):
        pytest.skip("a registered pytest-asyncio in auto mode drives "
                    "the harness's real fixtures; no override by design")
    harness = sys.modules.get(
        "pytest_homeassistant_custom_component.plugins")
    if harness is None:
        pytest.skip("the harness package is installed but its plugin "
                    "did not load, so it autouses nothing")
    for name in ("configure_event_loop", "configure_session_event_loop",
                 "enable_event_loop_debug", "verify_cleanup"):
        if hasattr(harness, name):
            assert request.config.pluginmanager.hasplugin(
                "agw_harness_loop_overrides"), (
                "the harness autouse fixture %r was left undriven and "
                "un-overridden: every test would error at setup" % name)


# --- the reconfigure flow, without Home Assistant -----------------------------

@_STAND_IN
def test_reconfigure_switches_mode_and_admin_url():
    """The brief: an existing standalone entry with no admin URL,
    reconfigured to Kubernetes with an admin URL, ends with the new
    mode and URL in entry data — and the same entry, same unique id,
    same everything downstream. The form first comes up with the
    entry's current values as defaults."""
    entry = _entry()
    flow = _reconfigure_flow(entry, {
        METRICS_URL: _ok(text=METRICS_TEXT),
        ADMIN_URL + "/config_dump": _ok(payload=DUMP),
    })

    form = asyncio.run(flow.async_step_reconfigure())
    assert form["type"] == "form"
    assert form["step_id"] == "reconfigure"
    defaults = _field_defaults(form["data_schema"])
    assert defaults[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert defaults[const.CONF_METRICS_ENDPOINTS] == METRICS_URL
    assert defaults[const.CONF_ADMIN_URL] == ""
    assert form["description_placeholders"]["mode_help"]

    result = asyncio.run(flow.async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_METRICS_ENDPOINTS: METRICS_URL,
        const.CONF_ADMIN_URL: ADMIN_URL,
    }))
    assert result == {"type": "abort",
                      "reason": "reconfigure_successful"}
    # the entry itself survives: id and unique id unchanged, so
    # every entity id hangs off the same entry as before
    assert entry.entry_id == ENTRY_ID
    assert entry.unique_id == BASE_URL
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_KUBERNETES
    assert entry.data[const.CONF_ADMIN_URL] == ADMIN_URL
    # identity and source untouched
    assert entry.data[const.CONF_BASE_URL] == BASE_URL
    assert entry.data[const.CONF_API_KEY] == "secret"
    assert entry.data[const.CONF_METRICS_SOURCE] == const.SOURCE_ENDPOINTS
    assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


@_STAND_IN
def test_reconfigure_rejects_unreachable_admin_url():
    """Same check as setup's one-poll validation, on the endpoint
    the inventory sensors read: an admin URL that never answers
    /config_dump is refused on the form instead of being saved to
    leave those sensors unavailable — and the entry keeps what it
    had."""
    entry = _entry()
    flow = _reconfigure_flow(entry, {
        METRICS_URL: _ok(text=METRICS_TEXT),
        # no route for the admin URL: unreachable
    })
    result = asyncio.run(flow.async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_METRICS_ENDPOINTS: METRICS_URL,
        const.CONF_ADMIN_URL: "http://dead.example:15000",
    }))
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_admin_url"}
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert entry.data.get(const.CONF_ADMIN_URL, "") == ""
    assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


@_STAND_IN
def test_reconfigure_revalidates_the_prometheus_source():
    """The other source, the same one-query check the setup step
    runs: a Prometheus that answers nothing is refused (invalid_metrics)
    with the entry untouched; one that answers lets the mode switch
    save."""
    entry = _entry(**{
        const.CONF_METRICS_SOURCE: const.SOURCE_PROMETHEUS,
        const.CONF_PROMETHEUS_URL: PROM_URL,
    })
    del entry.data[const.CONF_METRICS_ENDPOINTS]

    result = asyncio.run(_reconfigure_flow(
        entry, {}).async_step_reconfigure({
            const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
            const.CONF_PROMETHEUS_URL: PROM_URL,
            const.CONF_ADMIN_URL: "",
        }))
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_metrics"}
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert entry.data[const.CONF_PROMETHEUS_URL] == PROM_URL

    flow = _reconfigure_flow(entry, {
        PROM_URL + "/api/v1/query": _ok(payload=PROM_ANSWER),
    })
    result = asyncio.run(flow.async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_PROMETHEUS_URL: PROM_URL,
        const.CONF_ADMIN_URL: "",
    }))
    assert result == {"type": "abort",
                      "reason": "reconfigure_successful"}
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_KUBERNETES
    assert entry.data[const.CONF_PROMETHEUS_URL] == PROM_URL


# --- the same flow, against the real Home Assistant ---------------------------
#
# Same user_input dicts, same fake routes, same outcomes asserted —
# the difference is that the flow base is the real ConfigFlow:
# _get_reconfigure_entry resolves the MockConfigEntry through the
# flow context and the real entry manager, and
# async_update_reload_and_abort writes through
# hass.config_entries.async_update_entry. Its abort dict carries
# extra keys (flow_id, handler, translation_domain), so the abort
# is checked by type and reason, not by dict equality. The reload
# it schedules is recorded, not run: async_reload would set up the
# agentgateway integration for real inside the test hass.

@_REAL_HA
async def test_reconfigure_switches_mode_and_admin_url_against_real_ha(
        hass, monkeypatch):
    entry = MockConfigEntry(domain=const.DOMAIN, entry_id=ENTRY_ID,
                            data=_entry_data(), unique_id=BASE_URL)
    entry.add_to_hass(hass)
    reloaded = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload",
                        reloaded.append)

    flow = _ha_reconfigure_flow(hass, entry, {
        METRICS_URL: _ok(text=METRICS_TEXT),
        ADMIN_URL + "/config_dump": _ok(payload=DUMP),
    })

    form = await flow.async_step_reconfigure()
    assert form["type"] == "form"
    assert form["step_id"] == "reconfigure"
    defaults = _field_defaults(form["data_schema"])
    assert defaults[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert defaults[const.CONF_METRICS_ENDPOINTS] == METRICS_URL
    assert defaults[const.CONF_ADMIN_URL] == ""
    assert form["description_placeholders"]["mode_help"]

    result = await flow.async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_METRICS_ENDPOINTS: METRICS_URL,
        const.CONF_ADMIN_URL: ADMIN_URL,
    })
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert reloaded == [ENTRY_ID]
    # the entry itself survives: id and unique id unchanged, so
    # every entity id hangs off the same entry as before
    assert entry.entry_id == ENTRY_ID
    assert entry.unique_id == BASE_URL
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_KUBERNETES
    assert entry.data[const.CONF_ADMIN_URL] == ADMIN_URL
    # identity and source untouched
    assert entry.data[const.CONF_BASE_URL] == BASE_URL
    assert entry.data[const.CONF_API_KEY] == "secret"
    assert entry.data[const.CONF_METRICS_SOURCE] == const.SOURCE_ENDPOINTS
    assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


@_REAL_HA
async def test_reconfigure_rejects_unreachable_admin_url_against_real_ha(
        hass, monkeypatch):
    entry = MockConfigEntry(domain=const.DOMAIN, entry_id=ENTRY_ID,
                            data=_entry_data(), unique_id=BASE_URL)
    entry.add_to_hass(hass)
    reloaded = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload",
                        reloaded.append)

    flow = _ha_reconfigure_flow(hass, entry, {
        METRICS_URL: _ok(text=METRICS_TEXT),
        # no route for the admin URL: unreachable
    })
    result = await flow.async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_METRICS_ENDPOINTS: METRICS_URL,
        const.CONF_ADMIN_URL: "http://dead.example:15000",
    })
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_admin_url"}
    # refused on the form: nothing updated, nothing reloaded
    assert reloaded == []
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert entry.data.get(const.CONF_ADMIN_URL, "") == ""
    assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


@_REAL_HA
async def test_reconfigure_revalidates_the_prometheus_source_against_real_ha(
        hass, monkeypatch):
    data = _entry_data(**{
        const.CONF_METRICS_SOURCE: const.SOURCE_PROMETHEUS,
        const.CONF_PROMETHEUS_URL: PROM_URL,
    })
    del data[const.CONF_METRICS_ENDPOINTS]
    entry = MockConfigEntry(domain=const.DOMAIN, entry_id=ENTRY_ID,
                            data=data, unique_id=BASE_URL)
    entry.add_to_hass(hass)
    reloaded = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload",
                        reloaded.append)

    result = await _ha_reconfigure_flow(
        hass, entry, {}).async_step_reconfigure({
            const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
            const.CONF_PROMETHEUS_URL: PROM_URL,
            const.CONF_ADMIN_URL: "",
        })
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_metrics"}
    assert reloaded == []
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_STANDALONE
    assert entry.data[const.CONF_PROMETHEUS_URL] == PROM_URL

    result = await _ha_reconfigure_flow(hass, entry, {
        PROM_URL + "/api/v1/query": _ok(payload=PROM_ANSWER),
    }).async_step_reconfigure({
        const.CONF_DEPLOYMENT_MODE: const.MODE_KUBERNETES,
        const.CONF_PROMETHEUS_URL: PROM_URL,
        const.CONF_ADMIN_URL: "",
    })
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert reloaded == [ENTRY_ID]
    assert entry.entry_id == ENTRY_ID
    assert entry.unique_id == BASE_URL
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_KUBERNETES
    assert entry.data[const.CONF_PROMETHEUS_URL] == PROM_URL
