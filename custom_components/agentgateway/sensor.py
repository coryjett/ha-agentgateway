"""Sensors for the Agentgateway integration, read from the
coordinator's shared metrics dict — the same keys whichever source the
entry picked.

With the source at the pods' :15020/metrics: tokens per type as
since-start counters, each with a per-minute rate sensor next to it,
requests (counter + rate), mean time-to-first-token and mean request
duration over the last poll. With the Prometheus source: the token and
request sensors are totals over the configured window (1h/6h/24h/7d,
default 24h) and the rates are those totals over the window's
minutes; the means are ratios of increases over the same window.

One tokens sensor per gen_ai_request_model seen, created as models
appear — a gateway that starts serving a new model grows its own
sensor instead of hiding the traffic inside the totals.

With the per-caller breakdown switched on (Options: the
breakdown_enabled checkbox, off by default, plus the label to group
by): one tokens sensor and one requests sensor per label value
seen (`<value> tokens`, `<value> requests`; a sample without the
label groups under `unknown`), plus one `top <label>` sensor whose
state is the label value with the most tokens and whose count rides
as an attribute. Switching the breakdown off reloads the entry, and
this platform then removes those entities from the HA entity registry
— a stale `unavailable` per-value sensor is a lie by omission, not a
leftover to be ignored.

The error-rate, route, MCP-tool and per-gateway sensors, Prometheus
source only — the endpoints dict never carries these keys, so none
of them is ever created for that source: `Error rate` (%), `Errors`
(with a `by_reason` attribute), `Errors per minute`, `<route>
requests` and
`<route> mean duration` for the top_n routes by requests plus a
`slowest route` sensor (state: the route, seconds in an attribute),
`tool <name> calls` for the top_n MCP tools plus a `top tool` sensor,
`Mean time per output token` (ms), and `gateway <name> requests`,
`gateway <name> tokens` (only where the gateway has LLM token series)
and `gateway <name> error rate` (%) for the top_n gateways. A group
whose query failed or matched no series leaves its sensors
unavailable, never zero.

The cost, p95, inventory and sync sensors — all open-source, either
metrics source, and in either deployment mode: `Total spend` and
`<model> spend` from the cost counter (unavailable, not 0, where the
gateway has no cost metric); `<route> p95 duration` for the top_n
routes (Prometheus source — when the quantile runs away — into the
+Inf bucket or the gateway's float-max-sized top bucket — the state
is the largest finite bucket bound under 1e300 and the sensor
carries `capped: true`, a "> x seconds" reading, never ~1e308); and,
only when the entry set an admin URL, the inventory counts `config
binds` / `config routes` / `config policies` / `config backends` /
`config models` from the admin /config_dump plus `config
synchronized` (state "synced" / "not synced") from the gauge.
Label values — gateway, route, model — are shown exactly as the
gateway carries them (in Kubernetes that means `ns/name` for
gateway and route); the integration rewrites nothing.
"""
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .agw_client import INVENTORY_KEYS
from .const import (CONF_BASE_URL, DOMAIN,
                    is_breakdown_entity_unique_id)
from .coordinator import AgentgatewayMetricsCoordinator

_LOGGER = logging.getLogger(__name__)

# (data key, suffix) -> (name, unit, device class, state class). The
# suffix is the token type or model for the dynamic sensors and "" for
# the fixed ones.
FIXED_SENSORS = {
    ("requests", ""): ("Requests", "requests", None, SensorStateClass.TOTAL),
    ("request_rate", ""): ("Requests per minute", "requests/min", None,
                           SensorStateClass.MEASUREMENT),
    ("mean_ttft", ""): ("Mean time to first token", "s",
                        SensorDeviceClass.DURATION,
                        SensorStateClass.MEASUREMENT),
    ("mean_duration", ""): ("Mean request duration", "s",
                            SensorDeviceClass.DURATION,
                            SensorStateClass.MEASUREMENT),
    # The fixed group: their data keys exist only in the
    # Prometheus dict, and add_new creates them for that source alone.
    # Error-rate sensors carry the "%" unit with NO device class:
    # Home Assistant has no SensorDeviceClass.PERCENTAGE (review) —
    # PERCENTAGE is a unit in homeassistant.const, and naming a member
    # the enum lacks raises AttributeError while the platform is being
    # imported, which loses every sensor of the integration.
    ("error_rate", ""): ("Error rate", "%", None,
                         SensorStateClass.MEASUREMENT),
    ("errors", ""): ("Errors", "errors", None, SensorStateClass.TOTAL),
    ("errors_per_minute", ""): ("Errors per minute", "errors/min", None,
                                SensorStateClass.MEASUREMENT),
    ("mean_time_per_output_token_ms", ""): (
        "Mean time per output token", "ms", SensorDeviceClass.DURATION,
        SensorStateClass.MEASUREMENT),
    # text-state sensors: the winning route / tool is the state, the
    # count rides as an attribute (like top_breakdown)
    ("slowest_route", ""): ("slowest route", None, None, None),
    ("top_tool", ""): ("top tool", None, None, None),
    # ---- the cost, inventory and sync sensors ----
    # spend: created for EITHER source (the endpoints dict carries
    # the since-start counter, the Prometheus dict the window
    # total); unavailable, not 0, where the gateway has no cost
    # metric. MONETARY is a real SensorDeviceClass member (pinned by
    # fixtures/ha/sensor_device_classes.json) — unlike PERCENTAGE,
    # which is not and must never be named here.
    ("cost_usd", ""): ("Total spend", "$", SensorDeviceClass.MONETARY,
                       SensorStateClass.TOTAL),
    # inventory counts and the sync gauge: created only when the
    # coordinator flagged an admin URL (add_new gates on
    # inventory_enabled), text state for the gauge
    ("config_synchronized", ""): ("config synchronized", None, None, None),
    ("inventory_binds", ""): ("config binds", None, None, None),
    ("inventory_routes", ""): ("config routes", None, None, None),
    ("inventory_policies", ""): ("config policies", None, None, None),
    ("inventory_backends", ""): ("config backends", None, None, None),
    ("inventory_models", ""): ("config models", None, None, None),
}

# The Prometheus-only fixed keys: created whenever the source
# is Prometheus, so a failed or empty query leaves them UNAVAILABLE
# rather than silently absent.
PROMETHEUS_FIXED_KEYS = (
    "error_rate", "errors", "errors_per_minute", "slowest_route",
    "top_tool", "mean_time_per_output_token_ms")

# key -> the dict member that becomes the sensor's text state for the
# "winner" sensors (top_breakdown; slowest_route, top_tool)
STATE_FIELD_KEYS = {
    "top_breakdown": "value",
    "slowest_route": "route",
    "top_tool": "tool",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}
    coordinator = data.get("coordinator")
    if coordinator is None:
        return  # the entry skipped metrics; conversation only

    # With the effective breakdown off — the checkbox was just
    # unticked, or this entry never had one — the breakdown entities
    # a previous run registered are stale. The entity registry
    # outlives the options-save reload, so without this the per-value
    # sensors sit `unavailable` forever. Remove exactly the breakdown
    # entities (const.is_breakdown_entity_unique_id), nothing else.
    if not (coordinator.data or {}).get("breakdown_label"):
        registry = er.async_get(hass)
        stale = [reg for reg in er.async_entries_for_config_entry(
            registry, entry.entry_id)
            if is_breakdown_entity_unique_id(entry.entry_id,
                                             reg.unique_id)]
        for reg in stale:
            registry.async_remove(reg.entity_id)
        if stale:
            _LOGGER.info("breakdown off for entry %s: removed %d "
                         "stale breakdown entities", entry.entry_id,
                         len(stale))

    added = set()

    def add_new() -> None:
        """Add every sensor the coordinator has data for and we do not
        have yet — also its own coordinator listener, so new token
        types, models and breakdown values appear as the gateway
        starts serving them."""
        data = coordinator.data or {}
        source = data.get("source")
        specs = set(FIXED_SENSORS)
        for ttype in data.get("tokens") or {}:
            specs.add(("tokens", ttype))
            if source == "endpoints":
                specs.add(("token_rates", ttype))
        for model in data.get("models") or {}:
            specs.add(("models", model))
        breakdown_label = data.get("breakdown_label")
        if breakdown_label:
            # one tokens and one requests sensor per label value seen,
            # plus the top value of the label
            specs.add(("top_breakdown", breakdown_label))
            for value in data.get("breakdown_tokens") or {}:
                specs.add(("breakdown_tokens", value))
            for value in data.get("breakdown_requests") or {}:
                specs.add(("breakdown_requests", value))
        if source == "prometheus":
            # the groups; the summarizer already capped the
            # per-value sets at top_n, biggest first, so the sensors
            # follow that cap and order. The spec key is the
            # data-dict key — native_value reads data.get(key) — so
            # these are the plural names the summarizer emits.
            for key in PROMETHEUS_FIXED_KEYS:
                specs.add((key, ""))
            for route in data.get("routes") or {}:
                specs.add(("routes", route))
            for route in data.get("route_durations") or {}:
                specs.add(("route_durations", route))
            for tool in data.get("mcp_tools") or {}:
                specs.add(("mcp_tools", tool))
            for gateway in data.get("gateways") or {}:
                specs.add(("gateways", gateway))
            # a gateway with request series but no token series gets
            # no tokens sensor; a gateway absent from the error
            # series gets no error-rate sensor — unavailable, not 0
            for gateway in data.get("gateway_tokens") or {}:
                specs.add(("gateway_tokens", gateway))
            for gateway in data.get("gateway_error_rates") or {}:
                specs.add(("gateway_error_rates", gateway))
            # p95 per route: the summarizer already capped the set
            # at top_n and clamped the runaway quantiles — +Inf-bucket
            # and float-max-top-bucket alike — so the sensors follow
            # that cap; the endpoints dict carries no p95 (the clamp
            # needs a Prometheus quantile)
            for route in data.get("route_p95") or {}:
                specs.add(("route_p95", route))
        # spend: created for either source; a gateway with no
        # cost metric leaves it unavailable, never $0
        specs.add(("cost_usd", ""))
        for model in data.get("cost_by_model") or {}:
            specs.add(("cost_models", model))
        if data.get("inventory_enabled"):
            # inventory sensors exist only when the entry set an
            # admin URL — the coordinator adds the flag and
            # the counts together, so no flag means no sensor
            for key in INVENTORY_KEYS:
                specs.add((key, ""))
            specs.add(("config_synchronized", ""))
        new = specs - added
        if not new:
            return
        added.update(new)
        async_add_entities(
            AgentgatewaySensor(coordinator, entry, key, suffix)
            for key, suffix in sorted(new))

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class AgentgatewaySensor(CoordinatorEntity, SensorEntity):
    """One value out of the coordinator's metrics dict. A missing or
    None value leaves the entity unavailable — never zero."""

    def __init__(self, coordinator: AgentgatewayMetricsCoordinator,
                 entry: ConfigEntry, key: str, suffix: str):
        super().__init__(coordinator)
        self._key = key
        self._suffix = suffix
        name, unit, device_class, state_class = FIXED_SENSORS.get(
            (key, suffix), self._dynamic_shape(key, suffix))
        self._attr_name = name
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_unique_id = "%s-%s-%s" % (entry.entry_id, key, suffix)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.data[CONF_BASE_URL])},
            name="Agentgateway",
            model="Agentgateway",
            manufacturer="Agentgateway",
        )

    @staticmethod
    def _dynamic_shape(key, suffix):
        if key == "tokens":
            return ("Tokens %s" % suffix, "tokens", None,
                    SensorStateClass.TOTAL)
        if key == "token_rates":
            return ("Tokens per minute %s" % suffix, "tokens/min", None,
                    SensorStateClass.MEASUREMENT)
        if key == "breakdown_tokens":
            return ("%s tokens" % suffix, "tokens", None,
                    SensorStateClass.TOTAL)
        if key == "breakdown_requests":
            return ("%s requests" % suffix, "requests", None,
                    SensorStateClass.TOTAL)
        if key == "top_breakdown":
            # The busiest value of the breakdown label: the state is
            # the label VALUE (text), the token count rides as an
            # attribute. suffix is the label name, so the sensor reads
            # e.g. "top agent".
            return ("top %s" % suffix, None, None, None)
        # ---- the per-value groups (Prometheus source only) ----
        if key == "routes":
            return ("%s requests" % suffix, "requests", None,
                    SensorStateClass.TOTAL)
        if key == "route_durations":
            return ("%s mean duration" % suffix, "s",
                    SensorDeviceClass.DURATION, SensorStateClass.MEASUREMENT)
        if key == "mcp_tools":
            return ("tool %s calls" % suffix, "calls", None,
                    SensorStateClass.TOTAL)
        if key == "gateways":
            return ("gateway %s requests" % suffix, "requests", None,
                    SensorStateClass.TOTAL)
        if key == "gateway_tokens":
            return ("gateway %s tokens" % suffix, "tokens", None,
                    SensorStateClass.TOTAL)
        if key == "gateway_error_rates":
            # "%" unit, no device class — same reason as the
            # "Error rate" entry in FIXED_SENSORS
            return ("gateway %s error rate" % suffix, "%", None,
                    SensorStateClass.MEASUREMENT)
        # ---- the per-value cost and p95 groups ----
        if key == "route_p95":
            # clamped upstream: a capped route's state is the
            # largest usable finite bucket bound (read it as "> x"),
            # with capped=true as an attribute — never ~1e308
            return ("%s p95 duration" % suffix, "s",
                    SensorDeviceClass.DURATION, SensorStateClass.MEASUREMENT)
        if key == "cost_models":
            return ("%s spend" % suffix, "$", SensorDeviceClass.MONETARY,
                    SensorStateClass.TOTAL)
        # ("models", <model>): window totals from Prometheus,
        # since-start counters from the endpoints — TOTAL either way.
        return ("Tokens %s" % suffix, "tokens", None,
                SensorStateClass.TOTAL)

    @property
    def native_value(self):
        value = (self.coordinator.data or {}).get(self._key)
        if self._key == "config_synchronized":
            # the gauge is 1/0 (min across gateways/replicas); the
            # sensor says it in words; absent metric -> unavailable
            if value is None:
                return None
            return "synced" if value >= 1 else "not synced"
        if self._key in STATE_FIELD_KEYS:
            # value is a {"label"/"route"/"tool", …} dict or None;
            # the sensor shows the winning value (text).
            return (value or {}).get(STATE_FIELD_KEYS[self._key])
        if isinstance(value, dict):
            value = value.get(self._suffix)
        return value

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        if self._key == "top_breakdown":
            top = data.get("top_breakdown") or {}
            return {"label": top.get("label"), "tokens": top.get("tokens")}
        if self._key == "errors":
            # the 5xx total is the state; the split by `reason` rides
            # here (the error-reason panel)
            return {"by_reason": data.get("errors_by_reason") or {}}
        if self._key == "slowest_route":
            slow = data.get("slowest_route") or {}
            return {"seconds": slow.get("seconds")}
        if self._key == "top_tool":
            top = data.get("top_tool") or {}
            return {"calls": top.get("calls"),
                    "servers": top.get("servers") or []}
        if self._key == "mcp_tools":
            return {"servers": (data.get("mcp_tool_servers") or {}).get(
                self._suffix) or []}
        if self._key == "route_p95":
            # capped: the quantile ran away — into the histogram's
            # +Inf bucket, or interpolating inside the gateway's
            # float-max-sized top bucket — and the state is the
            # largest usable finite bucket bound; read it as
            # "> x seconds"
            return {"capped": bool(
                (data.get("route_p95_capped") or {}).get(self._suffix))}
        return super().extra_state_attributes
