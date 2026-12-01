"""The config flow's reconfigure step, driven for real.

HA is not installable in CI, so the flow was always pinned
structurally (test_glue). The reconfigure step's promise — an
existing entry keeps its id, unique id and entity ids while its
mode, metrics fields and admin URL change — is behaviour, not
structure, and AST cannot check it. What makes the flow untestable
is really only its two HA imports and voluptuous; everything else
it calls (list_models, _probe_endpoints, prometheus_query,
config_dump) is the HA-free core the rest of the suite already
exercises through fake sessions. So stand in for exactly those
three names, load config_flow.py from the component as a package
member (its relative imports are real), and drive the steps with
the user_input dicts HA hands them after validating the form.

The stand-ins are minimal on purpose: the ConfigFlow base returns
the same result dicts HA's flow manager passes downstream and
applies async_update_reload_and_abort to a plain fake entry the way
HA applies it to a real one; the voluptuous stand-in constructs
forms (its Markers carry .schema/.default like the real ones) but
does not validate — HA validates in production, and these tests
call the steps with already-valid input, as HA does. The loaded
module's `requests` is swapped per test for a routing session, so
"reachable" and "unreachable" mean exactly what the fake routes
say. The stubs are removed from sys.modules once the module is
loaded: no other module in this suite imports homeassistant, and a
later import should fail like it does on main, not silently get a
fake.
"""
import asyncio
import importlib.util
import pathlib
import sys
import types

import requests  # real, or the tests/conftest.py stand-in — the
                 # classes agw_client and _probe_endpoints catch

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "agentgateway"

_NO_PAYLOAD = object()


# --- the three stand-ins -----------------------------------------------------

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
        def __init__(self, config_entry=None, **kwargs):
            self.config_entry = config_entry

    ce.ConfigFlow = ConfigFlow
    ce.OptionsFlow = OptionsFlow
    ha.config_entries = ce
    ha.core = core
    names = {"homeassistant": ha,
             "homeassistant.config_entries": ce,
             "homeassistant.core": core}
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
        # like the real Marker: the validated key in .schema, the
        # default (or the module-level `default` sentinel) in .default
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

_ha_stub_names = _install_homeassistant_stand_in()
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

for _stub in _ha_stub_names:
    del sys.modules[_stub]
if not _vol_real:
    del sys.modules["voluptuous"]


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


class FakeEntry:
    """Only the attributes the flow touches: entry_id, data,
    unique_id."""

    def __init__(self, entry_id, data, unique_id):
        self.entry_id = entry_id
        self.data = dict(data)
        self.unique_id = unique_id
        self.options = {}


def _entry(**overrides):
    data = {
        const.CONF_BASE_URL: BASE_URL,
        const.CONF_API_KEY: "secret",
        const.CONF_DEPLOYMENT_MODE: const.MODE_STANDALONE,
        const.CONF_METRICS_SOURCE: const.SOURCE_ENDPOINTS,
        const.CONF_METRICS_ENDPOINTS: [METRICS_URL],
        const.CONF_ADMIN_URL: "",
    }
    data.update(overrides)
    return FakeEntry(entry_id="01ENTRY000000000000000001",
                     data=data, unique_id=BASE_URL)


def _reconfigure_flow(entry, routes):
    # the flow builds its own requests.Session() (in _probe_endpoints
    # and for the prometheus_query / config_dump calls): swap the
    # module's requests for one whose sessions follow the routes.
    cf.requests = types.SimpleNamespace(
        Session=lambda: RoutingSession(routes),
        RequestException=requests.RequestException)
    flow = cf.AgentgatewayConfigFlow()
    flow.hass = FakeHass()
    flow.config_entry = entry
    return flow


def _field_defaults(data_schema):
    """{field: default} for the schema fields that carry one — the
    real voluptuous Marker and the stand-in both keep the key in
    .schema and the default in .default."""
    unset = getattr(vol, "default", None)
    out = {}
    for key in data_schema.schema:
        default = getattr(key, "default", None)
        if default is not None and default is not unset:
            out[getattr(key, "schema", key)] = default
    return out


def _ok(text=None, payload=None):
    def handler():
        return FakeResponse(text=text or "", payload=payload)
    return handler


# --- the reconfigure flow ------------------------------------------------------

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
    assert entry.entry_id == "01ENTRY000000000000000001"
    assert entry.unique_id == BASE_URL
    assert entry.data[const.CONF_DEPLOYMENT_MODE] == const.MODE_KUBERNETES
    assert entry.data[const.CONF_ADMIN_URL] == ADMIN_URL
    # identity and source untouched
    assert entry.data[const.CONF_BASE_URL] == BASE_URL
    assert entry.data[const.CONF_API_KEY] == "secret"
    assert entry.data[const.CONF_METRICS_SOURCE] == const.SOURCE_ENDPOINTS
    assert entry.data[const.CONF_METRICS_ENDPOINTS] == [METRICS_URL]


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
