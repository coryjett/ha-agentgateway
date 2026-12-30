"""Config flow for the Agentgateway integration.

Step `user`: the base URL of an OpenAI-compatible LLM route agentgateway
serves (ending /v1), the bearer key (a password field, masked in the
UI), and the DEPLOYMENT MODE —
`standalone` | `kubernetes`, standalone first and the default, stored
in entry data. The route+key are validated by one
list_models call, so a wrong URL or key is caught at setup, not at
first chat.
Step `metrics` (optional, skippable): where to read the gateway's own
Prometheus metrics — `endpoints` (one or more data-plane
http://<host>:15020/metrics URLs, summed across replicas) or
`prometheus` (a Prometheus server that already scrapes them, for
gateways whose pods HA cannot reach). Each is validated by one poll.
The mode sets the defaults and the help, never a capability:
standalone lists `endpoints` first and pre-fills the stats convention
`http://<route host>:15020/metrics` plus the optional admin URL
`http://<route host>:15000` (set, it enables the inventory sensors —
bind config.statsAddr/adminAddr to a reachable address); kubernetes
lists `prometheus` first, leaves the URL fields blank, and says the
data-plane admin listens on localhost:15000 in the pod and must be
exposed to use inventory.
Step `reconfigure` (the entry's ⋮ → Reconfigure): the deployment
mode, the metrics source fields and the admin URL of an EXISTING
entry, each defaulting to its current value, validated the way the
setup steps validate — one poll of the source the entry uses, and
one /config_dump when an admin URL is set — then saved with
async_update_reload_and_abort. The entry, its unique id and its
entity ids survive; the route URL and key are not offered, they are
the entry's identity.
The options flow holds the conversation settings: model (from
list_models, plus an empty choice — no model keeps the conversation
agent off), prompt, the HA LLM API, max tokens, temperature, the
metrics poll interval (default 60 s, minimum 10 s), the per-caller
breakdown (a breakdown_enabled checkbox, off by default, and the
breakdown label
it groups by, pre-filled with "agent" — validated as a Prometheus
label name only when the box is on, and required then) and the
Prometheus-only options: the query window (1h/6h/24h/7d, default
24h), the top_n cap on the per-route / per-tool / per-gateway sensor
groups (default 8), and llm_only_breakdown (default on), which makes
the breakdown-label requests sensors count only protocol="llm"
traffic.

All HTTP goes through agw_client, which never puts the key in an
exception message — these error strings are what HA shows the user.
"""
import requests
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .agw_client import (
    AuthError,
    ConnectError,
    ResponseError,
    DEFAULT_TIMEOUT,
    PROMQL_REQUESTS,
    config_dump,
    is_valid_label_name,
    list_models,
    parse_prometheus_text,
    prometheus_query,
)
from .const import (
    CONF_ADMIN_URL,
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_BREAKDOWN_ENABLED,
    CONF_BREAKDOWN_LABEL,
    CONF_DEPLOYMENT_MODE,
    CONF_HA_LLM_API,
    CONF_LLM_ONLY_BREAKDOWN,
    CONF_MAX_TOKENS,
    CONF_METRICS_ENDPOINTS,
    CONF_METRICS_SOURCE,
    CONF_MODEL,
    CONF_POLL_INTERVAL,
    CONF_PROMETHEUS_URL,
    CONF_PROMPT,
    CONF_TEMPERATURE,
    CONF_TOP_N,
    CONF_WINDOW,
    DEFAULT_BREAKDOWN_ENABLED,
    DEFAULT_BREAKDOWN_LABEL,
    DEFAULT_DEPLOYMENT_MODE,
    DEFAULT_LLM_ONLY_BREAKDOWN,
    DEFAULT_MAX_TOKENS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_TEMPERATURE,
    DEFAULT_TOP_N,
    DEFAULT_WINDOW,
    DOMAIN,
    MODE_CHOICES,
    MODE_KUBERNETES,
    MODE_STANDALONE,
    SOURCE_ENDPOINTS,
    SOURCE_PROMETHEUS,
    WINDOW_CHOICES,
    default_admin_url,
    default_metrics_endpoint,
    effective_breakdown_label,
)


def _parse_url_list(raw):
    return [u.strip() for u in raw.replace(",", "\n").splitlines()
            if u.strip()]


def _probe_endpoints(urls):
    """One poll of every endpoint URL; True only if all answered and at
    least one sample parsed. A metrics source that reads nothing must
    fail at setup, not show zero sensors forever. An endpoint that
    answers with something that is not exposition text — an HTML proxy
    page, a captive portal — makes parse_prometheus_text raise
    ResponseError: that is a wrong URL, not a crash, so it is caught
    here and answered False, which is what shows both callers their
    invalid_metrics error instead of an unknown one."""
    if not urls:
        return False
    session = requests.Session()
    for url in urls:
        try:
            resp = session.get(url, timeout=DEFAULT_TIMEOUT)
        except requests.RequestException:
            return False
        if resp.status_code >= 400:
            return False
        try:
            samples = parse_prometheus_text(resp.text)
        except ResponseError:
            return False
        if not samples:
            return False
    return True


# Per-mode help for the metrics steps' and the reconfigure step's
# descriptions, passed as the {mode_help} placeholder: what to bind
# or expose on the user's gateway so the picked source — and the
# optional admin URL that enables the inventory sensors — is
# reachable from Home Assistant.
_MODE_HELP = {
    (SOURCE_ENDPOINTS, MODE_STANDALONE):
        "Standalone: the stats server is config.statsAddr "
        "(conventionally :15020) and the admin API is config.adminAddr "
        "(conventionally :15000) — bind both to an address reachable "
        "from Home Assistant, not just localhost.",
    (SOURCE_ENDPOINTS, MODE_KUBERNETES):
        "Kubernetes: every data-plane pod serves :15020/metrics; "
        "point at the pods themselves. The admin API listens on "
        "localhost:15000 inside the pod — expose it to Home Assistant "
        "to use the inventory sensors.",
    (SOURCE_PROMETHEUS, MODE_STANDALONE):
        "Standalone: the optional admin URL is config.adminAddr "
        "(conventionally :15000) and enables the inventory sensors — "
        "bind it to an address reachable from Home Assistant.",
    (SOURCE_PROMETHEUS, MODE_KUBERNETES):
        "Kubernetes: the data-plane admin API listens on "
        "localhost:15000 inside each pod — expose it to Home "
        "Assistant to use the inventory sensors.",
}


class AgentgatewayConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Agentgateway."""

    VERSION = 1

    def __init__(self):
        self._base_url = None
        self._api_key = None
        # a flow that never sees a mode choice (nothing picked)
        # is standalone — the default, like a new entry.
        self._deployment_mode = DEFAULT_DEPLOYMENT_MODE

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """HA calls this hook synchronously: declared async it hands
        back a coroutine HA never awaits and the options flow 500s.
        Plain function, not a coroutine."""
        return AgentgatewayOptionsFlow(config_entry)

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            base = user_input[CONF_BASE_URL].strip()
            key = (user_input.get(CONF_API_KEY) or "").strip()
            try:
                await self.hass.async_add_executor_job(
                    list_models, base, key, requests.Session())
            except AuthError:
                errors["base"] = "auth"
            except (ConnectError, ResponseError):
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(base.rstrip("/"))
                self._abort_if_unique_id_configured()
                self._base_url, self._api_key = base, key
                # the mode picked here drives the metrics-step
                # defaults and help; the schema default keeps an
                # un-picked entry standalone.
                self._deployment_mode = user_input.get(
                    CONF_DEPLOYMENT_MODE, DEFAULT_DEPLOYMENT_MODE)
                return await self.async_step_metrics()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_BASE_URL): str,
                # masked in the UI (HACS review): the bearer key is a
                # secret, it must not sit in the form in plain text
                vol.Optional(CONF_API_KEY, default=""):
                    TextSelector(TextSelectorConfig(
                        type=TextSelectorType.PASSWORD)),
                # standalone first, standalone the default
                vol.Optional(CONF_DEPLOYMENT_MODE,
                             default=DEFAULT_DEPLOYMENT_MODE):
                    vol.In(MODE_CHOICES),
            }),
            errors=errors,
            description_placeholders={
                "example_base": "https://gateway.example/v1"},
        )

    async def async_step_metrics(self, user_input=None):
        # the mode's default source is listed first; both
        # sources stay selectable in both modes
        if self._deployment_mode == MODE_KUBERNETES:
            menu = [SOURCE_PROMETHEUS, SOURCE_ENDPOINTS, "skip"]
        else:
            menu = [SOURCE_ENDPOINTS, SOURCE_PROMETHEUS, "skip"]
        return self.async_show_menu(step_id="metrics", menu_options=menu)

    def _mode_defaults(self):
        """Standalone pre-fills the conventions on the route's
        host — statsAddr :15020/metrics and the optional adminAddr
        :15000. In Kubernetes the pods are elsewhere: the fields
        start blank and the help says what to expose."""
        if self._deployment_mode == MODE_KUBERNETES:
            return "", ""
        return (default_metrics_endpoint(self._base_url),
                default_admin_url(self._base_url))

    async def async_step_endpoints(self, user_input=None):
        errors = {}
        if user_input is not None:
            urls = _parse_url_list(user_input[CONF_METRICS_ENDPOINTS])
            admin = (user_input.get(CONF_ADMIN_URL) or "").strip()
            ok = await self.hass.async_add_executor_job(
                _probe_endpoints, urls)
            if ok:
                return self._create_entry({
                    CONF_METRICS_SOURCE: SOURCE_ENDPOINTS,
                    CONF_METRICS_ENDPOINTS: urls,
                    # empty = unset: no inventory sensors
                    CONF_ADMIN_URL: admin,
                })
            errors["base"] = "invalid_metrics"
        default_urls, default_admin = self._mode_defaults()
        return self.async_show_form(
            step_id=SOURCE_ENDPOINTS,
            data_schema=vol.Schema({
                vol.Required(CONF_METRICS_ENDPOINTS,
                             default=default_urls): str,
                vol.Optional(CONF_ADMIN_URL, default=default_admin): str,
            }),
            errors=errors,
            description_placeholders={
                "mode_help": _MODE_HELP[(SOURCE_ENDPOINTS,
                                         self._deployment_mode)]},
        )

    async def async_step_prometheus(self, user_input=None):
        errors = {}
        if user_input is not None:
            url = user_input[CONF_PROMETHEUS_URL].strip()
            admin = (user_input.get(CONF_ADMIN_URL) or "").strip()
            try:
                await self.hass.async_add_executor_job(
                    prometheus_query, url, PROMQL_REQUESTS,
                    requests.Session())
            except AuthError:
                errors["base"] = "auth"
            except (ConnectError, ResponseError):
                errors["base"] = "invalid_metrics"
            else:
                return self._create_entry({
                    CONF_METRICS_SOURCE: SOURCE_PROMETHEUS,
                    CONF_PROMETHEUS_URL: url,
                    CONF_ADMIN_URL: admin,
                })
        _, default_admin = self._mode_defaults()
        return self.async_show_form(
            step_id=SOURCE_PROMETHEUS,
            data_schema=vol.Schema({
                vol.Required(CONF_PROMETHEUS_URL): str,
                # optional in both modes: set, it enables the
                # inventory sensors
                vol.Optional(CONF_ADMIN_URL, default=default_admin): str,
            }),
            errors=errors,
            description_placeholders={
                "mode_help": _MODE_HELP[(SOURCE_PROMETHEUS,
                                         self._deployment_mode)]},
        )

    async def async_step_skip(self, user_input=None):
        return self._create_entry({CONF_METRICS_SOURCE: None})

    def _create_entry(self, metrics_data):
        return self.async_create_entry(
            title=self._base_url,
            data={
                CONF_BASE_URL: self._base_url,
                CONF_API_KEY: self._api_key,
                # the mode rides in entry data: it is how the
                # entry was configured, not a conversation option
                CONF_DEPLOYMENT_MODE: self._deployment_mode,
                **metrics_data,
            },
        )

    async def async_step_reconfigure(self, user_input=None):
        """Settings → Devices & services → the entry's ⋮ →
        Reconfigure: change the deployment mode, the metrics source
        fields and the admin URL of an existing entry in place — no
        delete-and-re-add, so the entry keeps its id, its unique id
        stays the route URL, and every entity keeps its entity id.

        The form defaults to what the entry has now, and the save
        re-runs the setup validation: the source the entry uses gets
        its one poll, and a set admin URL gets one /config_dump
        (setup never probed the admin URL — a dead one only surfaced
        as unavailable inventory sensors — so reconfigure checks it
        once, before saving). The route URL and key are not offered:
        they are the entry's identity, and changing those still
        means re-adding the integration. A skipped-metrics entry has
        no source fields and no admin URL to show: without a source
        there is no coordinator to read either."""
        entry = self._get_reconfigure_entry()
        source = entry.data.get(CONF_METRICS_SOURCE)
        errors = {}
        if user_input is not None:
            updates = {
                CONF_DEPLOYMENT_MODE: user_input.get(
                    CONF_DEPLOYMENT_MODE, DEFAULT_DEPLOYMENT_MODE),
            }
            if source == SOURCE_ENDPOINTS:
                urls = _parse_url_list(user_input[CONF_METRICS_ENDPOINTS])
                ok = await self.hass.async_add_executor_job(
                    _probe_endpoints, urls)
                if ok:
                    updates[CONF_METRICS_ENDPOINTS] = urls
                else:
                    errors["base"] = "invalid_metrics"
            elif source == SOURCE_PROMETHEUS:
                url = user_input[CONF_PROMETHEUS_URL].strip()
                try:
                    await self.hass.async_add_executor_job(
                        prometheus_query, url, PROMQL_REQUESTS,
                        requests.Session())
                except AuthError:
                    errors["base"] = "auth"
                except (ConnectError, ResponseError):
                    errors["base"] = "invalid_metrics"
                else:
                    updates[CONF_PROMETHEUS_URL] = url
            if source and CONF_ADMIN_URL in user_input:
                admin = (user_input[CONF_ADMIN_URL] or "").strip()
                updates[CONF_ADMIN_URL] = admin
                if not errors and admin:
                    try:
                        await self.hass.async_add_executor_job(
                            config_dump, admin, requests.Session())
                    except (AuthError, ConnectError, ResponseError):
                        errors["base"] = "invalid_admin_url"
            if not errors:
                # writes the new data, reloads the entry, ends the
                # flow: same entry, same unique id, same entity ids
                return self.async_update_reload_and_abort(
                    entry, data_updates=updates)
        mode = entry.data.get(CONF_DEPLOYMENT_MODE,
                              DEFAULT_DEPLOYMENT_MODE)
        schema = {
            vol.Optional(CONF_DEPLOYMENT_MODE, default=mode):
                vol.In(MODE_CHOICES),
        }
        if source == SOURCE_ENDPOINTS:
            schema[vol.Optional(
                CONF_METRICS_ENDPOINTS,
                default="\n".join(
                    entry.data.get(CONF_METRICS_ENDPOINTS, [])))] = str
        elif source == SOURCE_PROMETHEUS:
            schema[vol.Optional(
                CONF_PROMETHEUS_URL,
                default=entry.data.get(CONF_PROMETHEUS_URL, ""))] = str
        if source:
            schema[vol.Optional(
                CONF_ADMIN_URL,
                default=entry.data.get(CONF_ADMIN_URL, ""))] = str
            # the mode's help also explains what to expose for the
            # admin URL; a skipped entry shows neither
            help_source = source
        else:
            help_source = SOURCE_PROMETHEUS
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "mode_help": _MODE_HELP[(help_source, mode)]},
        )


class AgentgatewayOptionsFlow(config_entries.OptionsFlow):
    """Conversation settings, the poll interval, the per-caller
    breakdown checkbox and its label, and the Prometheus query
    options (window, top_n, llm_only_breakdown), after
    setup."""

    def __init__(self, config_entry):
        self._config_entry = config_entry
        self._models = []

    async def async_step_init(self, user_input=None):
        errors = {}
        if not self._models:
            entry = self._config_entry
            try:
                self._models = await self.hass.async_add_executor_job(
                    list_models, entry.data[CONF_BASE_URL],
                    entry.data.get(CONF_API_KEY, ""), requests.Session())
            except (AuthError, ConnectError, ResponseError):
                self._models = []
        if user_input is not None:
            enabled = bool(user_input.get(CONF_BREAKDOWN_ENABLED,
                                          DEFAULT_BREAKDOWN_ENABLED))
            label = (user_input.get(CONF_BREAKDOWN_LABEL) or "").strip()
            user_input[CONF_BREAKDOWN_LABEL] = label
            if enabled and not label:
                # The checkbox on with nothing to group by is a request
                # for sensors that cannot exist: refuse it here rather
                # than save a checkbox that does nothing.
                errors["base"] = "breakdown_label_required"
            elif enabled and not is_valid_label_name(label):
                # A name PromQL cannot parse would make the breakdown
                # queries fail every poll; catch the typo here instead.
                # Only worth an error while the breakdown is on: a
                # label the checkbox leaves inert is not the user's
                # problem.
                errors["base"] = "invalid_breakdown_label"
            else:
                return self.async_create_entry(title="", data=user_input)
        options = self._config_entry.options
        # vol.In over an empty list rejects everything: if the route
        # cannot be probed now, fall back to a free-text model name.
        # The empty choice is always on the list: no model keeps the
        # conversation agent off, so the options can be saved to
        # change only the poll interval or the breakdown (HACS
        # review).
        model_field = (vol.In(["", *self._models]) if self._models
                       else str)
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema({
                vol.Optional(CONF_MODEL,
                             default=options.get(CONF_MODEL, "")):
                    model_field,
                vol.Optional(CONF_PROMPT,
                             default=options.get(CONF_PROMPT, "")): str,
                vol.Optional(CONF_HA_LLM_API,
                             default=options.get(CONF_HA_LLM_API,
                                                 "assist")):
                    vol.In(["assist", ""]),
                vol.Optional(CONF_MAX_TOKENS,
                             default=options.get(CONF_MAX_TOKENS,
                                                 DEFAULT_MAX_TOKENS)): int,
                vol.Optional(CONF_TEMPERATURE,
                             default=options.get(CONF_TEMPERATURE,
                                                 DEFAULT_TEMPERATURE)): float,
                # a floor of 10 s (HACS review): a sub-10 s poll
                # hammers the gateway's metrics endpoint for no
                # visible gain
                vol.Optional(CONF_POLL_INTERVAL,
                             default=options.get(CONF_POLL_INTERVAL,
                                                 DEFAULT_POLL_INTERVAL)):
                    vol.All(vol.Coerce(int), vol.Range(min=10)),
                # the per-caller breakdown is an explicit
                # checkbox, off by default. Its default shows the
                # EFFECTIVE state (effective_breakdown_label), so a
                # pre-checkbox entry with a saved label comes up
                # checked and saving the form does not silently
                # switch its sensors off.
                vol.Optional(CONF_BREAKDOWN_ENABLED,
                             default=effective_breakdown_label(
                                 options) is not None): bool,
                vol.Optional(CONF_BREAKDOWN_LABEL,
                             default=options.get(
                                 CONF_BREAKDOWN_LABEL,
                                 DEFAULT_BREAKDOWN_LABEL)): str,
                # Prometheus-source options; the endpoints
                # source ignores them. vol.In over WINDOW_CHOICES is
                # what keeps a hand-typed window out of the query
                # builders, which would refuse it every poll.
                vol.Optional(CONF_WINDOW,
                             default=options.get(CONF_WINDOW,
                                                 DEFAULT_WINDOW)):
                    vol.In(WINDOW_CHOICES),
                vol.Optional(CONF_TOP_N,
                             default=options.get(CONF_TOP_N,
                                                 DEFAULT_TOP_N)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
                vol.Optional(CONF_LLM_ONLY_BREAKDOWN,
                             default=options.get(
                                 CONF_LLM_ONLY_BREAKDOWN,
                                 DEFAULT_LLM_ONLY_BREAKDOWN)):
                    bool,
            }),
        )
