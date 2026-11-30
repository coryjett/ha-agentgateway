"""Config flow for the Agentgateway integration (#901).

Step `user`: the base URL of an OpenAI-compatible LLM route agentgateway
serves (ending /v1) plus the bearer key — validated by one list_models
call, so a wrong URL or key is caught at setup, not at first chat.
Step `metrics` (optional, skippable): where to read the gateway's own
Prometheus metrics — `endpoints` (one or more data-plane
http://<host>:15020/metrics URLs, summed across replicas) or
`prometheus` (a Prometheus server that already scrapes them, for
gateways whose pods HA cannot reach). Each is validated by one poll.
The options flow holds the conversation settings: model (from
list_models), prompt, the HA LLM API, max tokens, temperature, the
metrics poll interval (default 60 s), the optional breakdown label —
a metric label to group tokens and requests by, validated as a
Prometheus label name before it is saved — and the Prometheus-only
options from #928: the query window (1h/6h/24h/7d, default 24h), the
top_n cap on the per-route / per-tool / per-gateway sensor groups
(default 8), and llm_only_breakdown (default on), which makes the
breakdown-label requests sensors count only protocol="llm" traffic.

All HTTP goes through agw_client, which never puts the key in an
exception message — these error strings are what HA shows the user.
"""
import requests
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback

from .agw_client import (
    AuthError,
    ConnectError,
    ResponseError,
    DEFAULT_TIMEOUT,
    PROMQL_REQUESTS,
    is_valid_label_name,
    list_models,
    parse_prometheus_text,
    prometheus_query,
)
from .const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_BREAKDOWN_LABEL,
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
    DEFAULT_BREAKDOWN_LABEL,
    DEFAULT_LLM_ONLY_BREAKDOWN,
    DEFAULT_MAX_TOKENS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_TEMPERATURE,
    DEFAULT_TOP_N,
    DEFAULT_WINDOW,
    DOMAIN,
    SOURCE_ENDPOINTS,
    SOURCE_PROMETHEUS,
    WINDOW_CHOICES,
)


def _parse_url_list(raw):
    return [u.strip() for u in raw.replace(",", "\n").splitlines()
            if u.strip()]


def _probe_endpoints(urls):
    """One poll of every endpoint URL; True only if all answered and at
    least one sample parsed. A metrics source that reads nothing must
    fail at setup, not show zero sensors forever (docs/false-green.md)."""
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
        if not parse_prometheus_text(resp.text):
            return False
    return True


class AgentgatewayConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Agentgateway."""

    VERSION = 1

    def __init__(self):
        self._base_url = None
        self._api_key = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """HA calls this hook synchronously: declared async it hands
        back a coroutine HA never awaits and the options flow 500s
        (#925). Plain function, like the Strata integration."""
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
                return await self.async_step_metrics()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_BASE_URL): str,
                vol.Optional(CONF_API_KEY, default=""): str,
            }),
            errors=errors,
        )

    async def async_step_metrics(self, user_input=None):
        return self.async_show_menu(
            step_id="metrics",
            menu_options=[SOURCE_ENDPOINTS, SOURCE_PROMETHEUS, "skip"],
        )

    async def async_step_endpoints(self, user_input=None):
        errors = {}
        if user_input is not None:
            urls = _parse_url_list(user_input[CONF_METRICS_ENDPOINTS])
            ok = await self.hass.async_add_executor_job(
                _probe_endpoints, urls)
            if ok:
                return self._create_entry({
                    CONF_METRICS_SOURCE: SOURCE_ENDPOINTS,
                    CONF_METRICS_ENDPOINTS: urls,
                })
            errors["base"] = "invalid_metrics"
        return self.async_show_form(
            step_id=SOURCE_ENDPOINTS,
            data_schema=vol.Schema({vol.Required(CONF_METRICS_ENDPOINTS): str}),
            errors=errors,
        )

    async def async_step_prometheus(self, user_input=None):
        errors = {}
        if user_input is not None:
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
                return self._create_entry({
                    CONF_METRICS_SOURCE: SOURCE_PROMETHEUS,
                    CONF_PROMETHEUS_URL: url,
                })
        return self.async_show_form(
            step_id=SOURCE_PROMETHEUS,
            data_schema=vol.Schema({vol.Required(CONF_PROMETHEUS_URL): str}),
            errors=errors,
        )

    async def async_step_skip(self, user_input=None):
        return self._create_entry({CONF_METRICS_SOURCE: None})

    def _create_entry(self, metrics_data):
        return self.async_create_entry(
            title=self._base_url,
            data={
                CONF_BASE_URL: self._base_url,
                CONF_API_KEY: self._api_key,
                **metrics_data,
            },
        )


class AgentgatewayOptionsFlow(config_entries.OptionsFlow):
    """Conversation settings, the poll interval, the breakdown label
    and the Prometheus query options (window, top_n,
    llm_only_breakdown — #928), after setup."""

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
            label = (user_input.get(CONF_BREAKDOWN_LABEL) or "").strip()
            if label and not is_valid_label_name(label):
                # A name PromQL cannot parse would make the breakdown
                # queries fail every poll; catch the typo here instead.
                errors["base"] = "invalid_breakdown_label"
            else:
                user_input[CONF_BREAKDOWN_LABEL] = label
                return self.async_create_entry(title="", data=user_input)
        options = self._config_entry.options
        # vol.In over an empty list rejects everything: if the route
        # cannot be probed now, fall back to a free-text model name.
        model_field = vol.In(self._models) if self._models else str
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
                vol.Optional(CONF_POLL_INTERVAL,
                             default=options.get(CONF_POLL_INTERVAL,
                                                 DEFAULT_POLL_INTERVAL)): int,
                vol.Optional(CONF_BREAKDOWN_LABEL,
                             default=options.get(
                                 CONF_BREAKDOWN_LABEL,
                                 DEFAULT_BREAKDOWN_LABEL)): str,
                # Prometheus-source options (#928); the endpoints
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
