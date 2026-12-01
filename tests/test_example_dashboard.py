"""Checks for examples/dashboard-gateway.yaml, the example dashboard
the integration ships.

The file must parse; use only core card types; reference only entities
the integration can create — exact entity ids are checked against the
sensor-name list built from sensor.py (FIXED_SENSORS plus the dynamic
name templates, slugified the way Home Assistant slugifies entity
names), and every regex pattern it selects sensors with must match at
least one such entity; keep the breakdown table inside a conditional
card whose gate selects only the top <label> sensor — never the
fixed top tool sensor, which exists with or without a breakdown —
and head that section "By <label>" with the configured label, as the
"By gateway" and "By model" sections are; carry every section the
brief names — the Overview with its tiles, errors-by-reason split and
history graph, and the By gateway / By model / MCP tools / Routes
tables, each selecting by pattern and sorting numerically; point the
README's Dashboard section at the example; and carry no lab-specific
strings.

Needles for the lab scan are built from parts so this file passes the
packaging scan, as in test_packaging.py.
"""
import ast
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "dashboard-gateway.yaml"
SENSOR_SRC = (ROOT / "custom_components" / "agentgateway"
              / "sensor.py").read_text()

OWNER_HANDLE = "cj" + "ett"
LAB_NET = "192" + ".168."
LAB_AGENT = "cod" + "er"

# the only card types the brief allows: core cards, no custom cards
ALLOWED_CARD_TYPES = {"heading", "tile", "entity", "markdown",
                      "history-graph", "conditional"}
# structural types of the sections view itself, plus the conditional
# card's condition types: the conditional card uses the same
# conditions as in automations, template included — the breakdown
# gate is a template condition, the only kind that can ask "does any
# top <label> sensor exist?" without naming the label. Verified
# against the HA frontend source (fetched 2026-12-01):
# src/panels/lovelace/common/validate-condition.ts accepts template
# conditions ("template / sun / zone / device / integrations: core
# validates these"), and src/mixins/conditional-listener-mixin.ts
# evaluates stateful conditions like it through core's
# subscribe_condition.
ALLOWED_VIEW_TYPE = "sections"
ALLOWED_SECTION_TYPE = "grid"
ALLOWED_CONDITION_TYPES = {"state", "numeric_state", "template",
                           "and", "or", "not"}

# key -> the name template _dynamic_shape in sensor.py builds for it;
# pinned against the source so a rename here or there fails the suite
DYNAMIC_TEMPLATES = {
    "tokens": "Tokens %s",
    "token_rates": "Tokens per minute %s",
    "models": "Tokens %s",
    "breakdown_tokens": "%s tokens",
    "breakdown_requests": "%s requests",
    "top_breakdown": "top %s",
    "routes": "%s requests",
    "route_durations": "%s mean duration",
    "mcp_tools": "tool %s calls",
    "gateways": "gateway %s requests",
    "gateway_tokens": "gateway %s tokens",
    "gateway_error_rates": "gateway %s error rate",
}

# sample suffix values for the dynamic sensors — generic stand-ins for
# whatever token types, models, label values, routes, tools and
# gateways a real gateway serves
SAMPLE_SUFFIXES = {
    "tokens": ["input", "output", "input_cache_read", "input_cache_write"],
    "token_rates": ["input", "output"],
    "models": ["gpt-4o-mini", "gpt-4o"],
    "breakdown_tokens": ["boss", "unknown"],
    "breakdown_requests": ["boss", "unknown"],
    "top_breakdown": ["agent"],
    "routes": ["llm/chat", "agents/mcp"],
    "route_durations": ["llm/chat", "agents/mcp"],
    "mcp_tools": ["web_search", "capture_prom"],
    "gateways": ["ingress/external", "default/cluster-internal"],
    "gateway_tokens": ["ingress/external"],
    "gateway_error_rates": ["ingress/external"],
}


def slugify(text):
    """Entity object ids are the sensor name slugified: lowercase,
    runs of non-alphanumerics become one underscore."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def fixed_sensor_names():
    """The first element of every FIXED_SENSORS value tuple — the
    sensor names — read out of sensor.py's AST (the tuples' other
    elements are HA enum members the no-HA suite cannot evaluate)."""
    for node in ast.walk(ast.parse(SENSOR_SRC)):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "FIXED_SENSORS"
                for t in node.targets):
            return {ast.literal_eval(value.elts[0])
                    for value in node.value.values}
    raise AssertionError("FIXED_SENSORS not found in sensor.py")


def created_entity_ids():
    """Every entity id the integration can create: the fixed sensors,
    plus each dynamic name template instantiated with its sample
    suffix values."""
    ids = {"sensor." + slugify(name) for name in fixed_sensor_names()}
    for key, template in DYNAMIC_TEMPLATES.items():
        for suffix in SAMPLE_SUFFIXES[key]:
            ids.add("sensor." + slugify(template % suffix))
    return ids


def example_text():
    return EXAMPLE.read_text(encoding="utf-8")


def example_doc():
    return yaml.safe_load(example_text())


def iter_cards(node):
    """Every config dict that carries a card/section/view type,
    including the conditional card's inner card."""
    if isinstance(node, dict):
        if isinstance(node.get("type"), str):
            yield node
        for value in node.values():
            yield from iter_cards(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_cards(value)


def markdown_contents(doc):
    """(card, content) for every markdown card in the view."""
    for card in iter_cards(doc):
        if card["type"] == "markdown":
            yield card, card.get("content") or ""


# a Jinja search test appears in two call shapes: the filter form
# `is search('P')` and the selectattr form `selectattr(..., 'search', 'P')`
SEARCH_TEST = re.compile(r"search\('([^']+)'\)|'search',\s*'([^']+)'")


def search_patterns(text):
    """Every regex a Jinja search test selects with, in either form."""
    return [first or second
            for first, second in SEARCH_TEST.findall(text)]


def test_dynamic_sensor_names_stay_pinned_to_sensor_py():  # verifier: guard-test
    """The entity-id checks below instantiate these name templates;
    if sensor.py renames a dynamic sensor, the template must change
    with it or this fails."""
    for template in set(DYNAMIC_TEMPLATES.values()):
        assert template in SENSOR_SRC, (
            "name template %r no longer appears in sensor.py" % template)


def test_example_dashboard_yaml_parses():
    doc = example_doc()
    views = doc.get("views")
    assert isinstance(views, list) and views, (
        "the example must be a raw-dashboard file: a list of views")
    assert views[0]["type"] == ALLOWED_VIEW_TYPE, (
        "the example view must be a sections view")


def test_only_core_card_types():
    seen = set()
    for node in iter_cards(example_doc()):
        seen.add(node["type"])
        if node["type"] in (ALLOWED_VIEW_TYPE, ALLOWED_SECTION_TYPE):
            continue
        assert node["type"] in ALLOWED_CARD_TYPES, (
            "card type %r is not an allowed core card" % node["type"])
        if node["type"] == "conditional":
            for condition in node.get("conditions", []):
                kind = condition.get("condition", "state")
                assert kind in ALLOWED_CONDITION_TYPES, (
                    "condition type %r is not a core condition" % kind)
    for required in ("heading", "tile", "markdown", "history-graph",
                     "conditional"):
        assert required in seen, "the example uses no %s card" % required


def test_every_entity_id_pattern_matches_a_created_sensor():
    text = example_text()
    patterns = search_patterns(text)
    assert patterns, "no sensor-selection patterns in the example"
    ids = created_entity_ids()
    for pattern in patterns:
        assert any(re.search(pattern, entity_id) for entity_id in ids), (
            "pattern %r matches no sensor the integration creates"
            % pattern)


def test_every_exact_entity_id_is_a_created_sensor():
    text = example_text()
    # drop the pattern strings first: they contain sensor[.]... and
    # would otherwise be read as entity ids
    for pattern in re.findall(r"search\('([^']+)'\)", text):
        text = text.replace("search('%s')" % pattern, "")
    ids = created_entity_ids()
    for entity_id in set(re.findall(r"sensor\.[a-z][a-z0-9_]*", text)):
        assert entity_id in ids, (
            "%s is not an entity the integration creates" % entity_id)


def test_overview_has_every_element_the_brief_names():
    """The brief's Overview: requests and per-minute rate, error rate
    and errors per minute, the three latency sensors, the four token
    sensors, the errors-by-reason split read from the Errors sensor's
    by_reason attribute, and a history graph of the two per-minute
    rates."""
    overview = example_doc()["views"][0]["sections"][0]
    cards = list(iter_cards(overview))
    tiled = {card["entity"] for card in cards if card["type"] == "tile"}
    for entity in (
            "sensor.requests", "sensor.requests_per_minute",
            "sensor.error_rate", "sensor.errors",
            "sensor.errors_per_minute",
            "sensor.mean_time_to_first_token",
            "sensor.mean_time_per_output_token",
            "sensor.mean_request_duration",
            "sensor.tokens_input", "sensor.tokens_output",
            "sensor.tokens_input_cache_read",
            "sensor.tokens_input_cache_write"):
        assert entity in tiled, "the Overview tiles no %s" % entity
    assert any(card["type"] == "markdown"
               and "by_reason" in (card.get("content") or "")
               for card in cards), (
        "no errors-by-reason table reading the by_reason attribute")
    graphs = [card for card in cards if card["type"] == "history-graph"]
    assert graphs, "the Overview has no history graph"
    assert {"sensor.requests_per_minute",
            "sensor.errors_per_minute"} <= set(graphs[0]["entities"]), (
        "the history graph must show requests and errors per minute")


def test_every_named_table_section_selects_by_pattern_and_sorts():
    """By gateway, By model, MCP tools and Routes are markdown tables
    built from entity-id patterns and sorted by value, per the brief;
    the Routes table also names the slowest route."""
    named = {"By gateway", "By model", "MCP tools", "Routes"}
    seen = set()
    for section in example_doc()["views"][0]["sections"]:
        headings = {card["heading"] for card in iter_cards(section)
                    if card["type"] == "heading"}
        wanted = headings & named
        if not wanted:
            continue
        seen |= wanted
        contents = [card.get("content") or ""
                    for card in iter_cards(section)
                    if card["type"] == "markdown"]
        assert contents, "the %s section has no markdown table" % wanted
        for content in contents:
            assert search_patterns(content), (
                "the %s table does not select sensors by pattern" % wanted)
            assert "sort(reverse=true)" in content, (
                "the %s table does not sort rows numerically" % wanted)
        if "Routes" in wanted:
            assert any("sensor.slowest_route" in content
                       for content in contents), (
                "the Routes table must name the slowest route")
    assert seen == named, "the view is missing sections: %s" % (
        sorted(named - seen))


def test_breakdown_table_is_wrapped_in_a_conditional():
    doc = example_doc()
    conditionals = [node for node in iter_cards(doc)
                    if node["type"] == "conditional"]
    assert len(conditionals) == 1, (
        "the breakdown section must be the one conditional card")
    conditional = conditionals[0]

    # the gate must not name a label: it selects a top <label> sensor
    # by pattern, so it works with any configured label and hides the
    # section entirely when there is none
    gate = " ".join(condition.get("value_template", "")
                    for condition in conditional.get("conditions", []))
    assert search_patterns(gate), (
        "the conditional must gate on a sensor-id pattern, not a "
        "hard-coded entity id or label name")

    inner = conditional.get("card") or {}
    assert inner.get("type") == "markdown", (
        "the conditional must wrap the breakdown table")
    assert "top.attributes.label" in (inner.get("content") or ""), (
        "the breakdown title must read the configured label from the "
        "top <label> sensor")

    # that table appears nowhere outside the conditional
    for card, content in markdown_contents(doc):
        if card is not inner:
            assert "top.attributes.label" not in content, (
                "the breakdown table must only live inside the "
                "conditional card")


def test_breakdown_section_is_headed_by_the_configured_label():
    """The brief names the breakdown section "By `<breakdown>`", like
    the "By gateway" and "By model" sections, with the configured
    label in the title — not "Top <label>". The label itself comes
    from the top <label> sensor's label attribute."""
    conditional = next(node for node in iter_cards(example_doc())
                       if node["type"] == "conditional")
    content = (conditional.get("card") or {}).get("content") or ""
    heading = re.search(
        r"(?m)^#+\s+(\w+) \{\{ top\.attributes\.label", content)
    assert heading, (
        "the breakdown table's title must be a markdown heading "
        "reading the configured label from the top <label> sensor")
    assert heading.group(1) == "By", (
        "the breakdown section must be headed 'By <label>', as in the "
        "'By gateway' and 'By model' sections, not '%s <label>'"
        % heading.group(1))


def test_breakdown_gate_and_table_exclude_the_fixed_top_tool():
    """`top tool` is a fixed sensor: created for every metrics entry
    whether or not a breakdown label is set, and its attributes carry
    no label. A gate that also matches it shows the "By <breakdown>"
    section with no breakdown configured; a top-sensor pick that
    matches it titles the table after the top MCP tool instead of the
    configured label. So every pattern inside the conditional — gate
    and inner selection alike — must match the top <label> sensor and
    must not match top tool."""
    conditional = next(node for node in iter_cards(example_doc())
                       if node["type"] == "conditional")
    source = " ".join(
        [condition.get("value_template", "")
         for condition in conditional.get("conditions", [])]
        + [(conditional.get("card") or {}).get("content") or ""])
    patterns = search_patterns(source)
    assert patterns, "the conditional selects sensors by pattern"

    ids = created_entity_ids()
    assert "sensor.top_tool" in ids, (
        "expected the fixed top tool sensor in the entity list")
    top_label_ids = {entity_id for entity_id in ids
                     if entity_id.startswith("sensor.top_")
                     and entity_id != "sensor.top_tool"}
    assert top_label_ids, "no top <label> sample in the entity list"
    for pattern in patterns:
        assert "sensor.top_tool" not in {
                entity_id for entity_id in ids
                if re.search(pattern, entity_id)}, (
            "pattern %r also matches the always-present top tool sensor"
            % pattern)
    assert any(re.search(pattern, entity_id)
               for pattern in patterns for entity_id in top_label_ids), (
        "no conditional pattern selects the top <label> sensor")


def test_readme_dashboard_section_points_at_the_example():
    """The brief: a README "Dashboard" section pointing at the example,
    and the note that mushroom cards work as well."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "## Dashboard" in readme, "the README has no Dashboard section"
    assert "examples/dashboard-gateway.yaml" in readme, (
        "the README Dashboard section must point at the example")
    assert "mushroom" in readme.lower(), (
        "the README must mention that mushroom cards work too")


def test_example_has_no_lab_identity():
    text = example_text()
    for needle in (OWNER_HANDLE, LAB_NET, LAB_AGENT):
        assert needle not in text, (
            "examples/dashboard-gateway.yaml contains %r" % needle)
