"""The testable core of the Agentgateway integration, as an import
for the plain-pytest suite.

The core itself is custom_components/agentgateway/agw_client.py — that
is the copy that ships when the integration is installed, and the glue
imports it relatively. This module loads that same file **by path**
under its own name, so the tests can ``import agw_client`` without
touching the integration package's ``__init__`` (which imports
homeassistant and is not importable without it). One file, no copy:
whatever the tests exercise is what HA runs.
"""

import importlib.util
import pathlib

_CORE_PATH = (pathlib.Path(__file__).resolve().parent.parent
              / "custom_components" / "agentgateway" / "agw_client.py")

_spec = importlib.util.spec_from_file_location("agw_client_core",
                                               _CORE_PATH)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)

# The public surface, re-exported by name so `agw_client.X` resolves.
DEFAULT_TIMEOUT = _core.DEFAULT_TIMEOUT
# getattr, not an attribute read: on a source tree from before the
# chat read timeout existed this loader must still import, so the
# test that exercises the constant fails on the missing value itself
# instead of an AttributeError here taking every module that imports
# this loader down with a collection error.
CHAT_READ_TIMEOUT = getattr(_core, "CHAT_READ_TIMEOUT", None)
TOKEN_USAGE = _core.TOKEN_USAGE
REQUEST_DURATION = _core.REQUEST_DURATION
TIME_TO_FIRST_TOKEN = _core.TIME_TO_FIRST_TOKEN
REQUESTS = _core.REQUESTS
REQUEST_DURATION_SECONDS = _core.REQUEST_DURATION_SECONDS
MCP_REQUESTS_TOTAL = _core.MCP_REQUESTS_TOTAL
TIME_PER_OUTPUT_TOKEN = _core.TIME_PER_OUTPUT_TOKEN
REQUESTS_TOTAL = _core.REQUESTS_TOTAL
COST = _core.COST
CONFIG_SYNCHRONIZED = _core.CONFIG_SYNCHRONIZED
P95_CLAMP_THRESHOLD = _core.P95_CLAMP_THRESHOLD
BREAKDOWN_UNKNOWN = _core.BREAKDOWN_UNKNOWN
PROM_WINDOWS = _core.PROM_WINDOWS
DEFAULT_WINDOW = _core.DEFAULT_WINDOW
DEFAULT_TOP_N = _core.DEFAULT_TOP_N
PROMQL_TOKEN_TYPES = _core.PROMQL_TOKEN_TYPES
PROMQL_MODEL_TOKENS = _core.PROMQL_MODEL_TOKENS
PROMQL_REQUESTS = _core.PROMQL_REQUESTS
PROMQL_TTFT = _core.PROMQL_TTFT
PROMQL_DURATION = _core.PROMQL_DURATION
window_minutes = _core.window_minutes
is_valid_label_name = _core.is_valid_label_name
promql_token_types = _core.promql_token_types
promql_model_tokens = _core.promql_model_tokens
promql_requests = _core.promql_requests
promql_ttft = _core.promql_ttft
promql_duration = _core.promql_duration
promql_breakdown_tokens = _core.promql_breakdown_tokens
promql_breakdown_requests = _core.promql_breakdown_requests
promql_error_rate = _core.promql_error_rate
promql_errors_by_reason = _core.promql_errors_by_reason
promql_route_requests = _core.promql_route_requests
promql_route_duration = _core.promql_route_duration
promql_mcp_tools = _core.promql_mcp_tools
promql_time_per_output_token = _core.promql_time_per_output_token
promql_gateway_requests = _core.promql_gateway_requests
promql_gateway_tokens = _core.promql_gateway_tokens
promql_gateway_errors = _core.promql_gateway_errors
promql_cost_total = _core.promql_cost_total
promql_cost_by_model = _core.promql_cost_by_model
promql_config_synchronized = _core.promql_config_synchronized
promql_route_p95 = _core.promql_route_p95
promql_route_buckets = _core.promql_route_buckets
GatewayError = _core.GatewayError
AuthError = _core.AuthError
ConnectError = _core.ConnectError
ResponseError = _core.ResponseError
list_models = _core.list_models
build_request = _core.build_request
parse_response = _core.parse_response
stream_events = _core.stream_events
parse_stream = _core.parse_stream
chat = _core.chat
chat_stream = _core.chat_stream
chat_stream_events = _core.chat_stream_events
Sample = _core.Sample
parse_prometheus_text = _core.parse_prometheus_text
summarize_metrics = _core.summarize_metrics
prometheus_query = _core.prometheus_query
summarize_prometheus = _core.summarize_prometheus
INVENTORY_KEYS = _core.INVENTORY_KEYS
config_dump = _core.config_dump
summarize_config_dump = _core.summarize_config_dump
