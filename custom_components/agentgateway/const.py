"""Constants for the Agentgateway integration.

No homeassistant import here on purpose: the config flow, the
coordinator and the no-HA suite that checks this tree all read this
module with HA not installed. The option-semantics and per-mode
default helpers at the bottom sit here for the same reason — the
config flow, the options flow and the coordinator share them, and the
no-HA suite can exec this module and test them directly.
"""
import urllib.parse

DOMAIN = "agentgateway"

# entry data
CONF_BASE_URL = "base_url"          # OpenAI-compatible route, ends at /v1
CONF_API_KEY = "api_key"            # bearer key for the route
CONF_METRICS_SOURCE = "metrics_source"      # "endpoints" | "prometheus" | None
CONF_METRICS_ENDPOINTS = "metrics_endpoints"  # list of .../metrics URLs
CONF_PROMETHEUS_URL = "prometheus_url"      # Prometheus server base URL
# how the gateway is deployed — it picks the defaults, the help
# text and the per-mode label recipes, not any capability: everything
# the integration reads is open-source agentgateway in both modes.
CONF_DEPLOYMENT_MODE = "deployment_mode"    # "standalone" | "kubernetes"
CONF_ADMIN_URL = "admin_url"        # optional admin API base URL;
                                    # enables the inventory sensors

# options (conversation + poll)
CONF_MODEL = "model"
CONF_PROMPT = "prompt"
CONF_HA_LLM_API = "ha_llm_api"      # "assist" or "" (no HA tools)
CONF_MAX_TOKENS = "max_tokens"
CONF_TEMPERATURE = "temperature"
CONF_POLL_INTERVAL = "poll_interval"
# the per-caller breakdown: breakdown_enabled is the checkbox, off by
# default, and breakdown_label names the metric label to group tokens
# and requests by. On only when the box is ticked AND the label is
# non-empty — effective_breakdown_label below is the one place that
# rule lives.
CONF_BREAKDOWN_LABEL = "breakdown_label"
CONF_BREAKDOWN_ENABLED = "breakdown_enabled"
# Prometheus-source options: `window` replaces the hard-coded
# 24 h in every query; `top_n` caps how many per-value sensors each
# per-route / per-tool / per-gateway group creates;
# `llm_only_breakdown` makes the breakdown-label requests sensors
# count only protocol="llm" traffic. The endpoints source ignores all
# three.
CONF_WINDOW = "window"
CONF_TOP_N = "top_n"
CONF_LLM_ONLY_BREAKDOWN = "llm_only_breakdown"

SOURCE_ENDPOINTS = "endpoints"      # the pods' :15020/metrics
SOURCE_PROMETHEUS = "prometheus"    # a Prometheus server that scrapes them

# Deployment modes: Standalone is the DEFAULT and is listed
# first; Kubernetes is the other choice. The mode never gates a
# feature — it sets the metrics-source default and the help text.
MODE_STANDALONE = "standalone"
MODE_KUBERNETES = "kubernetes"
MODE_CHOICES = [MODE_STANDALONE, MODE_KUBERNETES]
DEFAULT_DEPLOYMENT_MODE = MODE_STANDALONE

DEFAULT_POLL_INTERVAL = 60          # seconds
# the breakdown is OFF until the user ticks the box; the label
# field is then pre-filled with "agent" — the label this integration's
# own docs show, and still only useful if the gateway's metrics carry
# it
DEFAULT_BREAKDOWN_LABEL = "agent"
DEFAULT_BREAKDOWN_ENABLED = False
DEFAULT_MAX_TOKENS = 4096
DEFAULT_TEMPERATURE = 0.7
# the window every Prometheus query runs with; the options flow offers
# exactly these, and agw_client.PROM_WINDOWS carries the minutes
# (test_glue pins the two against each other)
WINDOW_CHOICES = ["1h", "6h", "24h", "7d"]
DEFAULT_WINDOW = "24h"
DEFAULT_TOP_N = 8
DEFAULT_LLM_ONLY_BREAKDOWN = True

# Max tool-call round trips through HA's LLM API per Assist turn. Ten
# is the number the brief pins; beyond it the answer is whatever the
# model said last, not another tool call.
TOOL_CALL_ROUNDS = 10


# The keys sensor.py puts in the breakdown entities' unique_ids
# ("<entry_id>-<key>-<suffix>"); the registry cleanup removes
# exactly these when the breakdown turns off.
BREAKDOWN_ENTITY_KEYS = ("breakdown_tokens", "breakdown_requests",
                         "top_breakdown")


def effective_breakdown_label(options):
    """The breakdown label actually in force, or None for no
    breakdown.

    The one place the on/off rule lives, shared by the options flow
    (what the checkbox shows) and the coordinator (whether it builds
    the breakdown queries at all): on only when breakdown_enabled is
    ticked AND the label is non-empty. Migration: an entry whose
    options carry a non-empty breakdown_label and NO
    breakdown_enabled key — every install predating the checkbox —
    counts as enabled, so its sensors survive the upgrade. An entry
    that never saved options has neither key: off, the new default.
    """
    if CONF_BREAKDOWN_ENABLED in options:
        if not options[CONF_BREAKDOWN_ENABLED]:
            return None
        label = options.get(CONF_BREAKDOWN_LABEL, DEFAULT_BREAKDOWN_LABEL)
    else:
        # Pre-checkbox entry: the saved non-empty label WAS the switch,
        # and no default applies here — no key at all meant off.
        label = options.get(CONF_BREAKDOWN_LABEL)
    return (label or "").strip() or None


def is_breakdown_entity_unique_id(entry_id, unique_id):
    """True for the entity unique_ids sensor.py gives the breakdown
    entities — "<entry_id>-<key>-<suffix>" with key one of
    BREAKDOWN_ENTITY_KEYS. The options-save cleanup uses it, so it
    must select exactly those and no other sensor of the entry: a
    false positive there deletes a working sensor. A unique_id from a
    DIFFERENT entry never matches, including when one entry's id is a
    prefix of another's."""
    prefix = "%s-" % entry_id
    if not unique_id.startswith(prefix):
        return False
    rest = unique_id[len(prefix):]
    return any(rest.startswith(key + "-")
               for key in BREAKDOWN_ENTITY_KEYS)


# --- per-mode defaults -------------------------------------------
#
# The config flow pre-fills these from the mode picked on its first
# step and the route's host; the no-HA suite tests them directly.
# A host-less base URL yields "" — a blank field the user fills in,
# not a half-built "http://:15020/metrics".


def default_metrics_source(mode):
    """The metrics source a mode defaults to: a standalone gateway's
    stats server (config.statsAddr, :15020) is right there to poll,
    while a Kubernetes data plane is usually scraped by a Prometheus
    that HA can reach. Both sources stay selectable in both modes."""
    return SOURCE_PROMETHEUS if mode == MODE_KUBERNETES else SOURCE_ENDPOINTS


def _route_host(base_url):
    try:
        return urllib.parse.urlsplit(base_url).hostname or ""
    except ValueError:
        return ""


def default_metrics_endpoint(base_url):
    """The standalone stats convention: config.statsAddr, port 15020,
    path /metrics — on the route's host."""
    host = _route_host(base_url)
    return "http://%s:15020/metrics" % host if host else ""


def default_admin_url(base_url):
    """The admin API convention: config.adminAddr, port 15000, on
    the route's host — the optional endpoint that enables the
    inventory sensors."""
    host = _route_host(base_url)
    return "http://%s:15000" % host if host else ""
