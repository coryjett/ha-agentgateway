"""The metrics coordinator for the Agentgateway integration.

Polls whichever metrics source the entry picked — the data-plane pods'
:15020/metrics text (summed across replicas, since-start counters plus
per-minute rates) or a Prometheus server's /api/v1/query (increases
over the configured window) — through agw_client, in the
executor so HA's event loop never blocks on HTTP.

A failed poll raises UpdateFailed: HA marks every entity of this
coordinator UNAVAILABLE. The sensors never fall back to zero — "the
gateway stopped reporting" and "the gateway served zero tokens" are
different facts, and showing zero for the first is a lie. One
failed Prometheus query is not a failed poll: it hands its group's
results in as None, which makes
that group's sensors unavailable while the groups that answered keep
reporting. Every query failing is a failed poll — a Prometheus that
answers nothing should say so in HA's log, not sit silently with
every sensor unknown.

The poll interval, the effective breakdown label and the Prometheus
query options — window, top_n, llm_only_breakdown — come from
entry.options (what the options flow writes), with entry.data as the
fallback; __init__ reloads the entry when options change, so a new
interval or window takes effect without a restart. The breakdown
label is the one const.effective_breakdown_label says is in
force: on only when the breakdown_enabled checkbox is ticked and
the label is non-empty — and an entry whose options carry a
saved non-empty label with no checkbox key counts as enabled, so its
sensors survive the upgrade. When it is off, the breakdown queries
are never built at all.

The deployment mode changes nothing here: every query and
endpoint read is one open-source agentgateway serves in either mode.
What matters for the poll is the optional admin URL the setup flow
may have stored — with one set, each poll also fetches
<admin>/config_dump and adds the inventory flag and store counts
(binds, routes, policies, backends, models) to the dict; a failed
dump marks only those sensors unavailable. The Prometheus poll also
runs the cost, config-synchronized and clamped-p95 queries, and
the endpoints parser reads the same cost and sync families from the
:15020 text.
"""
import logging
from datetime import timedelta

import requests

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .agw_client import (
    DEFAULT_TIMEOUT,
    INVENTORY_KEYS,
    AuthError,
    ConnectError,
    ResponseError,
    config_dump,
    parse_prometheus_text,
    prometheus_query,
    promql_breakdown_requests,
    promql_breakdown_tokens,
    promql_config_synchronized,
    promql_cost_by_model,
    promql_cost_total,
    promql_duration,
    promql_error_rate,
    promql_errors_by_reason,
    promql_gateway_errors,
    promql_gateway_requests,
    promql_gateway_tokens,
    promql_mcp_tools,
    promql_model_tokens,
    promql_requests,
    promql_route_buckets,
    promql_route_p95,
    promql_time_per_output_token,
    promql_route_duration,
    promql_route_requests,
    promql_token_types,
    promql_ttft,
    summarize_config_dump,
    summarize_metrics,
    summarize_prometheus,
)
from .const import (
    CONF_ADMIN_URL,
    CONF_LLM_ONLY_BREAKDOWN,
    CONF_METRICS_ENDPOINTS,
    CONF_METRICS_SOURCE,
    CONF_POLL_INTERVAL,
    CONF_PROMETHEUS_URL,
    CONF_TOP_N,
    CONF_WINDOW,
    DEFAULT_LLM_ONLY_BREAKDOWN,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_TOP_N,
    DEFAULT_WINDOW,
    DOMAIN,
    SOURCE_ENDPOINTS,
    SOURCE_PROMETHEUS,
    effective_breakdown_label,
)

_LOGGER = logging.getLogger(__name__)


class AgentgatewayMetricsCoordinator(DataUpdateCoordinator):
    """One poll per interval; the previous result is kept so
    summarize_metrics can diff counters between polls."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        # entry.options FIRST: the options flow saves poll_interval and
        # the breakdown options there, and an option that only ever
        # read entry.data would silently do nothing (review).
        # entry.data stays the fallback for entries configured without
        # options.
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(
                    CONF_POLL_INTERVAL,
                    entry.data.get(CONF_POLL_INTERVAL,
                                   DEFAULT_POLL_INTERVAL))),
        )
        self._source = entry.data.get(CONF_METRICS_SOURCE)
        self._endpoints = entry.data.get(CONF_METRICS_ENDPOINTS) or []
        self._prometheus_url = entry.data.get(CONF_PROMETHEUS_URL)
        # the label in force is whatever the one helper says —
        # checkbox off means no breakdown even with a label saved, and
        # an entry with a saved label and no checkbox key
        # keeps its breakdown. None here means _poll never builds the
        # two breakdown queries.
        self._breakdown_label = effective_breakdown_label(entry.options)
        # the Prometheus query options, options-first like the
        # interval above. A window outside PROM_WINDOWS raises in the
        # query builders at every poll — the options flow's vol.In is
        # what keeps it one of the four.
        self._window = (entry.options.get(
            CONF_WINDOW, entry.data.get(CONF_WINDOW, DEFAULT_WINDOW))
            or DEFAULT_WINDOW)
        self._top_n = (entry.options.get(
            CONF_TOP_N, entry.data.get(CONF_TOP_N, DEFAULT_TOP_N))
            or DEFAULT_TOP_N)
        self._llm_only_breakdown = entry.options.get(
            CONF_LLM_ONLY_BREAKDOWN,
            entry.data.get(CONF_LLM_ONLY_BREAKDOWN,
                           DEFAULT_LLM_ONLY_BREAKDOWN))
        # the optional admin URL (entry data, empty = unset)
        # enables the inventory sensors in BOTH deployment modes and
        # with EITHER metrics source; the mode itself changes nothing
        # here — everything read is open-source agentgateway.
        self._admin_url = (entry.data.get(CONF_ADMIN_URL) or "").strip() \
            or None
        self._session = requests.Session()
        self._previous = None

    async def _async_update_data(self):
        try:
            data = await self.hass.async_add_executor_job(self._poll)
        except (AuthError, ConnectError, ResponseError) as err:
            # err carries URL and status only — never the key — and it
            # is what HA logs as the UpdateFailed reason.
            raise UpdateFailed(str(err)) from None
        self._previous = data
        return data

    def _poll(self):
        if self._source == SOURCE_ENDPOINTS:
            by_endpoint = {}
            for url in self._endpoints:
                try:
                    resp = self._session.get(url, timeout=DEFAULT_TIMEOUT)
                except requests.RequestException as exc:
                    raise ConnectError(
                        "cannot reach %s (%s)"
                        % (url, type(exc).__name__)) from None
                if resp.status_code in (401, 403):
                    raise AuthError("%s: HTTP %d"
                                    % (url, resp.status_code))
                if resp.status_code >= 400:
                    raise ResponseError("%s: HTTP %d"
                                        % (url, resp.status_code))
                by_endpoint[url] = parse_prometheus_text(resp.text)
            return self._with_inventory(
                summarize_metrics(by_endpoint, self._previous,
                                  breakdown_label=self._breakdown_label))
        if self._source == SOURCE_PROMETHEUS:
            w = self._window
            # one query per group, all with the chosen window (plus
            # the cost / sync / p95 queries); the unpack
            # below is positional on this list — keep the order and
            # the names in step
            queries = [promql_token_types(w), promql_requests(w),
                       promql_model_tokens(w), promql_ttft(w),
                       promql_duration(w),
                       promql_error_rate(w), promql_errors_by_reason(w),
                       promql_route_requests(w), promql_route_duration(w),
                       promql_mcp_tools(w), promql_time_per_output_token(w),
                       promql_gateway_requests(w), promql_gateway_tokens(w),
                       promql_gateway_errors(w),
                       promql_cost_total(w), promql_cost_by_model(w),
                       promql_config_synchronized(),
                       promql_route_p95(w), promql_route_buckets(w)]
            if self._breakdown_label:
                queries += [
                    promql_breakdown_tokens(self._breakdown_label, w),
                    promql_breakdown_requests(
                        self._breakdown_label, w,
                        llm_only=self._llm_only_breakdown)]
            results = [self._query_or_none(query) for query in queries]
            if all(result is None for result in results):
                # every query failed: that is a down or unreachable
                # Prometheus, not nineteen honest empty groups — fail
                # the poll so HA logs it (and the setup first-refresh
                # retries instead of setting up blind)
                raise ConnectError(
                    "every Prometheus query failed at %s"
                    % self._prometheus_url)
            (token_types, requests_result, models, ttft, duration,
             error_rate, errors_by_reason, route_requests, route_duration,
             mcp_tools, time_per_output_token,
             gateway_requests, gateway_tokens,
             gateway_errors, cost_total, cost_by_model,
             config_synchronized, route_p95,
             route_buckets) = results[:19]
            breakdown = results[19:] if self._breakdown_label else []
            return self._with_inventory(summarize_prometheus(
                token_types, requests_result, models, ttft, duration,
                breakdown_tokens=(breakdown[0] if breakdown else None),
                breakdown_requests=(breakdown[1] if breakdown else None),
                breakdown_label=self._breakdown_label,
                window=w,
                top_n=self._top_n,
                error_rate=error_rate,
                errors_by_reason=errors_by_reason,
                route_requests=route_requests,
                route_duration=route_duration,
                mcp_tools=mcp_tools,
                time_per_output_token=time_per_output_token,
                gateway_requests=gateway_requests,
                gateway_tokens=gateway_tokens,
                gateway_errors=gateway_errors,
                cost_total=cost_total,
                cost_by_model=cost_by_model,
                config_synchronized=config_synchronized,
                route_p95=route_p95,
                route_buckets=route_buckets))
        raise ConnectError("no metrics source configured")

    def _with_inventory(self, result):
        """With an admin URL set, flag the entry inventory-
        enabled (sensor.py creates the inventory and config-
        synchronized sensors only on this flag) and add the
        /config_dump store counts. A failed dump marks THOSE sensors
        unavailable — it does not fail the poll: the metrics source
        answered, and the admin API is a different endpoint. Without
        an admin URL none of these keys appear at all."""
        if self._admin_url:
            result["inventory_enabled"] = True
            try:
                result.update(summarize_config_dump(
                    config_dump(self._admin_url, self._session)))
            except (AuthError, ConnectError, ResponseError):
                # the dump endpoint is down or answering junk: the
                # inventory sensors go unavailable, the metrics that
                # did answer keep reporting
                for key in INVENTORY_KEYS:
                    result[key] = None
        return result

    def _query_or_none(self, query):
        """One Prometheus query; None when it fails. A failed
        query marks ITS group's sensors unavailable (the summarizers
        read None exactly like an empty vector), not the whole
        entry's — the groups that answered keep reporting. The
        all-failed case is the caller's failed poll."""
        try:
            return prometheus_query(self._prometheus_url, query,
                                    self._session)
        except (AuthError, ConnectError, ResponseError):
            return None
