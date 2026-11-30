"""Constants for the Agentgateway integration (#901).

No homeassistant import here on purpose: the config flow, the
coordinator and the no-HA suite that checks this tree all read this
module with HA not installed.
"""

DOMAIN = "agentgateway"

# entry data
CONF_BASE_URL = "base_url"          # OpenAI-compatible route, ends at /v1
CONF_API_KEY = "api_key"            # bearer key for the route
CONF_METRICS_SOURCE = "metrics_source"      # "endpoints" | "prometheus" | None
CONF_METRICS_ENDPOINTS = "metrics_endpoints"  # list of .../metrics URLs
CONF_PROMETHEUS_URL = "prometheus_url"      # Prometheus server base URL

# options (conversation + poll)
CONF_MODEL = "model"
CONF_PROMPT = "prompt"
CONF_HA_LLM_API = "ha_llm_api"      # "assist" or "" (no HA tools)
CONF_MAX_TOKENS = "max_tokens"
CONF_TEMPERATURE = "temperature"
CONF_POLL_INTERVAL = "poll_interval"
# optional metric label to group tokens and requests by (e.g. "agent");
# empty = no breakdown (#901)
CONF_BREAKDOWN_LABEL = "breakdown_label"
# Prometheus-source options (#928): `window` replaces the hard-coded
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

DEFAULT_POLL_INTERVAL = 60          # seconds
DEFAULT_BREAKDOWN_LABEL = ""        # off until the user names a label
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
