"""The Agentgateway integration (#901): a generic Home Assistant
integration for agentgateway — an Assist conversation agent through any
OpenAI-compatible LLM route the gateway serves, plus sensors from the
gateway's own Prometheus metrics.

The installable component is exactly this directory (#930): the tested
core client (agw_client.py) ships inside it, so installing is one
folder copy — HACS-ready. The agw_client.py at the tool's repo root is
only a loader that execs that same file by path so the plain-pytest
suite can exercise it without importing this __init__ (which needs
homeassistant). One file, no copy.
"""
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_METRICS_SOURCE, DOMAIN
from .coordinator import AgentgatewayMetricsCoordinator

PLATFORMS = [Platform.SENSOR, Platform.CONVERSATION]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """One metrics coordinator when the entry picked a metrics source;
    the conversation entity is set up by the conversation platform and
    skips itself when no model is configured."""
    data = {}
    if entry.data.get(CONF_METRICS_SOURCE):
        coordinator = AgentgatewayMetricsCoordinator(hass, entry)
        # first_refresh raises ConfigEntryNotReady when the source is
        # down now — the entry retries instead of setting up blind.
        await coordinator.async_config_entry_first_refresh()
        data["coordinator"] = coordinator
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = data
    # The options flow writes entry.options; without a reload the
    # running coordinator keeps its old poll interval and breakdown
    # label until HA restarts (#901 review: the poll-interval option
    # was inert end to end).
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Options changed: reload the entry so the coordinator is built
    from the new options."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
