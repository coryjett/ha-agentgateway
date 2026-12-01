"""The HA glue, checked without HA: the manifest, the module
tree's parseability, the strings/translations, the invariants that keep
the pieces pointed at each other, and the HA names the platforms name
pinned against fixtures captured from the pinned upstream release —
including every SensorDeviceClass member sensor.py uses (review:
PERCENTAGE is not one, and naming it fails the platform import). CI
installs the HA test harness (requirements_test.txt) and test_init.py
runs the integration — platforms included — inside real HA there, but
these checks deliberately stay HA-free, so they pin the same names on
interpreters the harness cannot reach: the glue is compile-checked and
pinned by structure; every byte of behaviour that can be tested
without HA lives in test_chat.py and test_metrics.py against
agw_client."""
import ast
import builtins
import importlib.util
import json
import pathlib

TOOL = pathlib.Path(__file__).resolve().parent.parent
TESTS = pathlib.Path(__file__).resolve().parent
COMPONENT = TOOL / "custom_components" / "agentgateway"


def load_manifest():
    return json.loads((COMPONENT / "manifest.json").read_text())


def load_json(path):
    return json.loads(path.read_text())


def load_const():
    spec = importlib.util.spec_from_file_location(
        "agentgateway_const", COMPONENT / "const.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- manifest ----------------------------------------------------------------

def test_manifest_keys_and_values():
    manifest = load_manifest()
    assert manifest["domain"] == "agentgateway"
    assert manifest["name"] == "Agentgateway"
    assert manifest["config_flow"] is True
    assert manifest["iot_class"] == "local_polling"
    assert manifest["integration_type"] == "service"
    assert manifest["requirements"] == []
    assert "conversation" in manifest["dependencies"]
    assert manifest["version"], "a custom component needs a version"


def test_const_domain_matches_manifest():
    assert load_const().DOMAIN == load_manifest()["domain"]


def test_const_names_both_metrics_sources():
    const = load_const()
    assert const.SOURCE_ENDPOINTS == "endpoints"
    assert const.SOURCE_PROMETHEUS == "prometheus"


# --- the module tree ----------------------------------------------------------

def test_every_python_file_compiles():
    """ast.parse over the core and the whole component: HA loads each
    of these files itself, and a syntax error here is a component that
    fails at setup with a worse message."""
    checked = 0
    for path in sorted(TOOL.rglob("*.py")):
        if "fixtures" in path.parts:
            continue
        ast.parse(path.read_text(), filename=str(path))
        checked += 1
    assert checked >= 10, (
        "only %d python files found under %s; the tree moved"
        % (checked, TOOL))


def test_agw_client_imports_no_homeassistant():
    """The core is the testable half: it must stay importable without
    HA, so no homeassistant import may creep in. The core
    ships inside the component, so this reads THAT copy — the one HA
    loads and the one the tests/ loader execs."""
    tree = ast.parse((COMPONENT / "agw_client.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            assert not name.split(".")[0] == "homeassistant", (
                "agw_client.py must not import homeassistant: %r" % name)


def test_glue_imports_the_shipped_core():
    """The core ships inside the component directory, so the
    glue must import it as a sibling (`.agw_client`), not by a repo
    path HA cannot see."""
    for path in sorted(COMPONENT.glob("*.py")):
        if path.name in ("const.py", "__init__.py", "agw_client.py"):
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                if node.module == "agw_client":
                    break
        else:
            if "agw_client" in path.read_text():
                raise AssertionError(
                    "%s mentions agw_client without importing it from "
                    "the component package" % path.name)


def test_client_ships_inside_the_package():
    """The real client lives inside custom_components/agentgateway/,
    so installing is one folder (HACS-ready). tests/agw_client.py is
    only a loader for the plain-pytest suite — it execs the package copy
    by path and re-exports its names — so it must hold no def or class
    of its own: a second real client would be a silent second copy that
    drifts from what HA runs."""
    assert (COMPONENT / "agw_client.py").is_file(), (
        "the core must ship inside custom_components/agentgateway/")
    src = (TESTS / "agw_client.py").read_text()
    tree = ast.parse(src)
    own = sorted(n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.ClassDef)))
    assert not own, (
        "tests/agw_client.py must stay a loader, it defines: %s" % own)
    assert "spec_from_file_location" in src and "agw_client.py" in src, (
        "tests/agw_client.py must load the package copy by path")


def test_requests_exception_surface_the_core_catches():  # verifier: guard-test
    """The whole requests surface the suite leans on: the core catches
    requests.RequestException around every HTTP call, and the fake
    sessions raise requests.ConnectionError through it. On a bare
    pod with no requests installed, tests/conftest.py stands in for
    that hierarchy; if either the package or the stand-in loses it,
    every network test fails in a confusing cascade — pin the cause
    here, where the name says what broke."""
    import requests
    assert issubclass(requests.ConnectionError,
                      requests.RequestException)


def test_glue_files_use_only_names_they_import_or_define():  # verifier: guard-test
    """The review's failing case: coordinator.py read
    DEFAULT_BREAKDOWN_LABEL without importing it — ast.parse is happy
    with that, and every entry with a metrics source died at setup
    with NameError. The check is static by design — CI installs
    the HA harness, but it does not depend on it: every plain name
    a glue module reads must be imported,
    defined in the module, or a builtin."""
    allowed = set(dir(builtins)) | {"__name__"}

    def bind(target, bound):
        """Names an assignment/for/with/comprehension target binds."""
        if isinstance(target, ast.Name):
            bound.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                bind(elt, bound)
        elif isinstance(target, ast.Starred):
            bind(target.value, bound)

    checked = 0
    for path in sorted(COMPONENT.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        bound = set(allowed)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ClassDef):
                bound.add(node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound.add(node.name)
                args = node.args
                for arg in (args.posonlyargs + args.args
                            + args.kwonlyargs):
                    bound.add(arg.arg)
                for extra in (args.vararg, args.kwarg):
                    if extra is not None:
                        bound.add(extra.arg)
            elif isinstance(node, ast.Lambda):
                # The core (now inside the component) sorts with
                # key=lambda kv: ...; a lambda's params are bindings too.
                args = node.args
                for arg in (args.posonlyargs + args.args
                            + args.kwonlyargs):
                    bound.add(arg.arg)
                for extra in (args.vararg, args.kwarg):
                    if extra is not None:
                        bound.add(extra.arg)
            elif isinstance(node, (ast.Assign, ast.AugAssign,
                                   ast.AnnAssign)):
                targets = (node.targets if isinstance(node, ast.Assign)
                           else [node.target])
                for target in targets:
                    bind(target, bound)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                bind(node.target, bound)
            elif isinstance(node, ast.withitem):
                if node.optional_vars is not None:
                    bind(node.optional_vars, bound)
            elif isinstance(node, ast.comprehension):
                bind(node.target, bound)
            elif isinstance(node, ast.NamedExpr):
                bind(node.target, bound)
            elif isinstance(node, ast.ExceptHandler):
                if node.name:
                    bound.add(node.name)
            elif isinstance(node, ast.Global):
                bound.update(node.names)
        used = {n.id for n in ast.walk(tree)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        missing = used - bound
        assert not missing, (
            "%s reads names it never imports or defines: %s"
            % (path.name, sorted(missing)))
        checked += 1
    assert checked >= 6, "only %d glue files found" % checked


# --- strings and translations --------------------------------------------------

def test_strings_and_translations_parse_and_agree():
    strings = load_json(COMPONENT / "strings.json")
    en = load_json(COMPONENT / "translations" / "en.json")
    assert strings == en, "translations/en.json must mirror strings.json"


def test_options_flow_strings_sit_at_the_top_level():
    """HA reads the options flow's strings from a TOP-LEVEL "options"
    section (options.step.init.*, options.error.*), not from
    config.options. Nested under config, the options form the brief
    names shows raw field keys with no labels, and the options flow's
    invalid_breakdown_label error has no text the options flow will
    read (review)."""
    strings = load_json(COMPONENT / "strings.json")
    assert "options" in strings, "no top-level options section"
    assert "options" not in strings["config"], (
        "the options-flow strings sit under config, where HA does not "
        "look for them")
    for section in ("step", "error"):
        assert section in strings["options"], (
            "options flow has no options.%s strings" % section)
    assert "invalid_breakdown_label" in strings["options"]["error"]
    assert "invalid_breakdown_label" not in strings["config"]["error"], (
        "only the options flow raises that error; a copy under config "
        "is dead text")


def test_strings_carry_every_flow_error():
    """config_flow.py sets errors["base"] to these keys; strings.json
    must carry text for each, in the section HA actually reads for the
    flow that raises it: config steps read config.error, the options
    flow reads the top-level options.error (review). An error
    stringed only under config shows the user an empty error in the
    options form."""
    flow = (COMPONENT / "config_flow.py").read_text()
    tree = ast.parse(flow)

    def error_keys(node):
        keys = set()
        for sub in ast.walk(node):
            if (isinstance(sub, ast.Assign)
                    and any(isinstance(t, ast.Subscript)
                            and isinstance(t.slice, ast.Constant)
                            and t.slice.value == "base"
                            for t in sub.targets)
                    and isinstance(sub.value, ast.Constant)):
                keys.add(sub.value.value)
        return keys

    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    assert classes, "config_flow.py has no flow classes"
    strings = load_json(COMPONENT / "strings.json")
    total = set()
    missing = set()
    for cls in classes:
        section = "options" if "OptionsFlow" in cls.name else "config"
        keys = error_keys(cls)
        total |= keys
        missing |= keys - set(strings[section]["error"])
    assert total, "config_flow raises no errors: that is not this flow"
    assert not missing, "flow errors without strings: %s" % sorted(missing)


def test_config_flow_names_both_metrics_sources():
    """The brief's two sources must be spelled in the flow. HA maps a
    menu_options entry "endpoints" to async_step_endpoints, so the
    step methods are the names that matter — and the strings must
    describe the same three menu choices."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    steps = {n.name for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert {"async_step_user", "async_step_metrics", "async_step_endpoints",
            "async_step_prometheus", "async_step_skip"} <= steps, steps
    strings = load_json(COMPONENT / "strings.json")
    menu = strings["config"]["step"]["metrics"]["menu_options"]
    assert {"endpoints", "prometheus", "skip"} <= set(menu), menu


def test_flow_validates_with_list_models():
    """The brief: the user step validates the route+key with
    list_models, and the options flow's model choices come from
    list_models. Pinned structurally — the flow itself needs HA."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    called = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            called[node.name] = names
    assert "list_models" in called.get("async_step_user", set()), \
        "the user step must probe the route with list_models"
    assert "list_models" in called.get("async_step_init", set()), \
        "the options flow must offer models from list_models"


def test_strings_describe_every_flow_step():
    strings = load_json(COMPONENT / "strings.json")
    steps = set(strings["config"]["step"])
    assert {"user", "metrics", "endpoints", "prometheus",
            "reconfigure"} <= steps, steps
    user = strings["config"]["step"]["user"]["data"]
    # the first step carries the deployment mode choice
    assert "deployment_mode" in user, user
    for step in ("endpoints", "prometheus"):
        data = strings["config"]["step"][step]["data"]
        # the optional admin URL is described in both source steps
        assert "admin_url" in data, (step, data)
    # the reconfigure step offers the mode, both source fields and
    # the admin URL (which of them it shows follows the entry's
    # source; the strings describe all of them)
    reconf = strings["config"]["step"]["reconfigure"]["data"]
    for field in ("deployment_mode", "metrics_endpoints",
                  "prometheus_url", "admin_url"):
        assert field in reconf, (field, reconf)
    options = strings["options"]["step"]["init"]["data"]
    for field in ("model", "prompt", "ha_llm_api", "max_tokens",
                  "temperature", "poll_interval", "breakdown_enabled",
                  "breakdown_label"):
        assert field in options, options


def test_options_flow_hook_is_not_a_coroutine():
    """HA calls async_get_options_flow SYNCHRONOUSLY. Declared
    `async def`, the flow manager gets a coroutine it never awaits, the
    options flow answers HTTP 500, and the log says
    "coroutine 'async_get_options_flow' was never awaited" — so the
    model pick that turns the Assist agent on is unreachable. Pin the
    shape HA needs: a plain FunctionDef carrying the staticmethod
    and callback decorators."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    hooks = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name == "async_get_options_flow"]
    assert hooks, "the config flow declares no async_get_options_flow"
    hook = hooks[0]
    assert isinstance(hook, ast.FunctionDef), (
        "async_get_options_flow is an AsyncFunctionDef: HA calls the "
        "hook synchronously and never awaits the coroutine")
    decorators = {d.id for d in hook.decorator_list
                  if isinstance(d, ast.Name)}
    assert {"staticmethod", "callback"} <= decorators, decorators
    # callback must be imported from HA core, not merely named
    imported = {a.name for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module ==
                "homeassistant.core" for a in n.names}
    assert "callback" in imported


def test_options_flow_offers_every_named_option():
    """The options flow the brief names — model, prompt, HA LLM API,
    max tokens, temperature, poll interval (default 60 s), the
    per-caller breakdown checkbox (off by default) with its
    label (default "agent"), and the Prometheus options: window
    (default 24 h, from 1h/6h/24h/7d), top_n (default 8) and
    llm_only_breakdown (default on) — pinned at both ends: the schema
    in config_flow.py builds on these CONF_* constants, and their
    values are the fields strings.json describes."""
    const = load_const()
    assert const.DEFAULT_POLL_INTERVAL == 60
    # the breakdown is an explicit checkbox, off by default,
    # and the label field is pre-filled with "agent"
    assert const.DEFAULT_BREAKDOWN_ENABLED is False
    assert const.DEFAULT_BREAKDOWN_LABEL == "agent"
    assert const.TOOL_CALL_ROUNDS == 10
    assert const.DEFAULT_WINDOW == "24h"
    assert const.DEFAULT_TOP_N == 8
    assert const.DEFAULT_LLM_ONLY_BREAKDOWN is True
    assert const.WINDOW_CHOICES == ["1h", "6h", "24h", "7d"]
    names = {n.id for n in ast.walk(
        ast.parse((COMPONENT / "config_flow.py").read_text()))
        if isinstance(n, ast.Name)}
    for conf in ("CONF_MODEL", "CONF_PROMPT", "CONF_HA_LLM_API",
                 "CONF_MAX_TOKENS", "CONF_TEMPERATURE",
                 "CONF_POLL_INTERVAL", "CONF_BREAKDOWN_ENABLED",
                 "CONF_BREAKDOWN_LABEL",
                 "CONF_WINDOW", "CONF_TOP_N", "CONF_LLM_ONLY_BREAKDOWN"):
        assert conf in names, "options schema does not use %s" % conf
    strings = load_json(COMPONENT / "strings.json")
    described = set(strings["options"]["step"]["init"]["data"])
    assert described == {getattr(const, c) for c in (
        "CONF_MODEL", "CONF_PROMPT", "CONF_HA_LLM_API", "CONF_MAX_TOKENS",
        "CONF_TEMPERATURE", "CONF_POLL_INTERVAL", "CONF_BREAKDOWN_ENABLED",
        "CONF_BREAKDOWN_LABEL",
        "CONF_WINDOW", "CONF_TOP_N", "CONF_LLM_ONLY_BREAKDOWN")}


def test_window_choices_match_the_query_builders():  # verifier: guard-test
    """Drift guard: the options flow offers const.WINDOW_CHOICES,
    the query builders accept agw_client.PROM_WINDOWS. Two lists that
    drift mean either an option that fails every poll or a window no
    one can pick — pin the same set, the same default, the same
    top_n default. Pinned by structure, not by exec: the core imports
    requests at module level for its HTTP half, and this file's
    checks run without it; a window constant that stops being a
    module-level literal fails the missing-names assert loudly, not
    silently."""
    const = load_const()
    tree = ast.parse((COMPONENT / "agw_client.py").read_text())
    wanted = {"PROM_WINDOWS", "DEFAULT_WINDOW", "DEFAULT_TOP_N"}
    agw = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in wanted):
            try:
                agw[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass  # computed, not literal: the assert below fires
    assert set(agw) == wanted, (
        "agw_client.py no longer assigns %s as module-level literals"
        % ", ".join(sorted(wanted - set(agw))))
    assert set(const.WINDOW_CHOICES) == set(agw["PROM_WINDOWS"])
    assert const.DEFAULT_WINDOW == agw["DEFAULT_WINDOW"]
    assert const.DEFAULT_WINDOW in agw["PROM_WINDOWS"]
    assert const.DEFAULT_TOP_N == agw["DEFAULT_TOP_N"]


def test_options_flow_constrains_window_and_top_n():
    """The window is vol.In(WINDOW_CHOICES), not free text — a
    hand-typed window would reach the query builders and fail every
    poll — and top_n is a bounded int, not free text either."""
    src = (COMPONENT / "config_flow.py").read_text()
    tree = ast.parse(src)
    in_names = [n.args[0].id for n in ast.walk(tree)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "In"
                and n.args and isinstance(n.args[0], ast.Name)]
    assert "WINDOW_CHOICES" in in_names, (
        "the window option is not vol.In(WINDOW_CHOICES)")
    assert any(isinstance(n, ast.Attribute) and n.attr == "Range"
               for n in ast.walk(tree)), (
        "top_n is not range-bounded: a 0 or a million is not a cap")


def test_metrics_steps_are_validated_by_one_poll():
    """The brief: the metrics step is skippable, and each source is
    validated by ONE poll before the entry is created — endpoints by
    _probe_endpoints (one GET per URL, parsed with parse_prometheus_text),
    Prometheus by one prometheus_query. A source that answers nothing
    fails at setup instead of showing zero sensors forever. The options
    flow validates the breakdown label with is_valid_label_name."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    called = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Names, not just calls: the probe and the query are passed
            # to async_add_executor_job as arguments, not called inline.
            called[node.name] = {n.id for n in ast.walk(node)
                                 if isinstance(n, ast.Name)}
    assert "_probe_endpoints" in called.get("async_step_endpoints", set()), \
        "the endpoints step must poll the URLs once before creating"
    assert "parse_prometheus_text" in called.get("_probe_endpoints", set()), \
        "the probe must parse what it fetched, not trust a 200"
    assert "prometheus_query" in called.get("async_step_prometheus", set()), \
        "the Prometheus step must run one query before creating"
    assert "is_valid_label_name" in called.get("async_step_init", set()), \
        "the options flow must reject an unusable breakdown label"


def test_reconfigure_step_validates_like_setup_and_saves_in_place():
    """The reconfigure step re-runs the setup validation before it
    saves — the endpoints source through _probe_endpoints, the
    Prometheus source through prometheus_query, a set admin URL
    through config_dump — and saves through
    async_update_reload_and_abort on _get_reconfigure_entry: that is
    the call that changes the data on the SAME entry, which is what
    keeps the entry id, the unique id and every entity id."""
    _, fns = _flow_fns()
    step = fns.get("async_step_reconfigure")
    assert step, "config_flow.py has no async_step_reconfigure step"
    names = {n.id for n in ast.walk(step) if isinstance(n, ast.Name)}
    for helper in ("_probe_endpoints", "prometheus_query", "config_dump"):
        assert helper in names, \
            "reconfigure does not re-check the %s path" % helper
    attrs = {n.attr for n in ast.walk(step) if isinstance(n, ast.Attribute)}
    assert {"_get_reconfigure_entry",
            "async_update_reload_and_abort"} <= attrs, (
        "reconfigure does not save through async_update_reload_and_abort "
        "on the entry it was handed")


# --- the poll-interval and breakdown wiring (review) -----------------------

def test_coordinator_poll_interval_reads_options_first():
    """The review's failing case: the options flow saved
    poll_interval into entry.options while the coordinator read
    entry.data only — the option did nothing. Pin the exact read
    order: entry.options.get(CONF_POLL_INTERVAL,
    entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "update_interval":
            break
    else:
        raise AssertionError("coordinator sets no update_interval")

    def dotted_get(expr):
        """True for entry.<where>.get(...) for where in {options,data}."""
        return (isinstance(expr, ast.Call)
                and isinstance(expr.func, ast.Attribute)
                and expr.func.attr == "get"
                and isinstance(expr.func.value, ast.Attribute)
                and isinstance(expr.func.value.value, ast.Name)
                and expr.func.value.value.id == "entry")

    # update_interval=timedelta(seconds=<lookup>): the lookup is the
    # seconds= argument; options.get must be the OUTER call and
    # data.get nested inside it as the fallback — not the other way
    # round, and not a separate branch that options never reaches.
    opts = [g for g in ast.walk(node.value)
            if dotted_get(g) and g.func.value.attr == "options"]
    assert opts, "update_interval must read entry.options"
    inner = [g for g in ast.walk(opts[0])
             if dotted_get(g) and g.func.value.attr == "data"]
    assert inner, (
        "entry.data must be the fallback INSIDE the entry.options "
        "lookup; anything else and a saved option still does nothing")


def test_coordinator_passes_breakdown_label_and_reloads_on_options():
    """The breakdown label is an option, so the coordinator must
    derive it from entry.options through the ONE helper
    (effective_breakdown_label — a second read of the raw keys here
    would drift from what the options flow shows) and hand it to both
    summarizers; and an options change must reload the entry, or a
    saved poll interval still would not take effect until a
    restart."""
    coord = (COMPONENT / "coordinator.py").read_text()
    tree = ast.parse(coord)
    kwargs = {n.arg for n in ast.walk(tree) if isinstance(n, ast.keyword)}
    assert "breakdown_label" in kwargs, (
        "the coordinator never passes breakdown_label")
    eff = [n for n in ast.walk(tree)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
           and n.func.id == "effective_breakdown_label"]
    assert eff, (
        "the coordinator does not derive the label through the one "
        "helper")
    assert any(isinstance(a, ast.Attribute) and a.attr == "options"
               for n in eff for a in n.args), (
        "effective_breakdown_label is not fed entry.options")
    init = (COMPONENT / "__init__.py").read_text()
    assert "add_update_listener" in init, (
        "options changes never reach the running coordinator")


def test_sensor_builds_breakdown_and_top_sensors():
    """sensor.py must create the brief's breakdown entities: one
    tokens and one requests sensor per label value seen, plus the
    top-<label> sensor — pinned by the data keys it builds specs and
    names from."""
    sensor = (COMPONENT / "sensor.py").read_text()
    tree = ast.parse(sensor)
    strings = {n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    for key in ("breakdown_tokens", "breakdown_requests",
                "top_breakdown", "breakdown_label"):
        assert key in strings, "sensor.py never mentions %s" % key


# --- the per-caller breakdown option --------------------------------

def test_breakdown_option_defaults_off_with_agent_label():
    """The per-caller breakdown is an explicit option —
    the checkbox defaults OFF, and the label field is pre-filled with
    "agent", so a new user can discover the feature instead of
    guessing a free-text label name."""
    const = load_const()
    assert const.CONF_BREAKDOWN_ENABLED == "breakdown_enabled"
    assert const.CONF_BREAKDOWN_LABEL == "breakdown_label"
    assert const.DEFAULT_BREAKDOWN_ENABLED is False
    assert const.DEFAULT_BREAKDOWN_LABEL == "agent"


def test_effective_breakdown_needs_the_checkbox_keeps_old_entries():
    """The breakdown is on only when the checkbox is ticked AND
    the label is non-empty — disabled with a label set is OFF.
    Migration: an entry whose options carry a non-empty
    breakdown_label and NO breakdown_enabled key (every install
    predating the checkbox) counts as enabled, so its sensors
    survive the upgrade; an entry that never saved options has
    neither key and stays off."""
    const = load_const()
    eff = const.effective_breakdown_label
    label, enabled = const.CONF_BREAKDOWN_LABEL, const.CONF_BREAKDOWN_ENABLED
    assert eff({label: "agent"}) == "agent", (
        "the pre-checkbox migration: saved label, no checkbox key = on")
    assert eff({enabled: False, label: "agent"}) is None, (
        "disabled with a label set must be off")
    assert eff({enabled: True, label: "route"}) == "route"
    assert eff({enabled: True, label: "  "}) is None, (
        "enabled with an empty label is no breakdown")
    assert eff({enabled: True}) == "agent", (
        "enabled with no label key takes the pre-filled default")
    assert eff({}) is None, "an entry that never saved options stays off"
    assert eff({label: ""}) is None, (
        "a pre-checkbox entry that saved the empty label stays off")


def test_options_flow_rejects_enabled_breakdown_with_empty_label():
    """The options validation rejects the checkbox on with an
    empty label (error breakdown_label_required, stringed in
    options.error), and validates the label as a PromQL name only
    while the breakdown is on — an inert label is not worth an
    error."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    fns = {n.name: n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    init = fns["async_step_init"]
    names = {n.id for n in ast.walk(init) if isinstance(n, ast.Name)}
    assert "CONF_BREAKDOWN_ENABLED" in names, (
        "the options flow never reads the breakdown checkbox")
    assert "DEFAULT_BREAKDOWN_ENABLED" in names, (
        "the checkbox has no default in the validation")
    assert "effective_breakdown_label" in names, (
        "the checkbox default does not show the effective state, so "
        "saving a migrated entry's options would silently switch its "
        "sensors off")
    strs = {n.value for n in ast.walk(init)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "breakdown_label_required" in strs, (
        "enabled + empty label is not rejected by the options flow")
    assert "invalid_breakdown_label" in strs
    strings = load_json(COMPONENT / "strings.json")
    assert "breakdown_label_required" in strings["options"]["error"], (
        "the new options error has no text the flow will show")


def test_coordinator_issues_no_breakdown_queries_when_off():
    """Off means NO breakdown queries, not empty ones. The
    coordinator derives the label through the one helper from
    entry.options (None when the checkbox is off — pinned in the
    helper test above), and _poll builds the two breakdown queries
    only inside the label gate: a builder outside the gate would run
    even with the checkbox off."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    fns = {n.name: n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    eff = [n for n in ast.walk(fns["__init__"])
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
           and n.func.id == "effective_breakdown_label"]
    assert eff, "the coordinator does not derive the label via the helper"
    assert any(isinstance(a, ast.Attribute) and a.attr == "options"
               for a in eff[0].args), "the helper is not fed entry.options"
    poll = fns["_poll"]
    gates = [n for n in ast.walk(poll)
             if isinstance(n, ast.If)
             and isinstance(n.test, ast.Attribute)
             and n.test.attr == "_breakdown_label"]
    assert gates, "_poll runs the breakdown queries ungated by the label"
    inside = {n.func.id for g in gates for n in ast.walk(g)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    builders = {n.func.id for n in ast.walk(poll)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id in ("promql_breakdown_tokens",
                                  "promql_breakdown_requests")}
    assert {"promql_breakdown_tokens",
            "promql_breakdown_requests"} <= builders, (
        "the coordinator builds no breakdown queries at all")
    assert builders <= inside, (
        "a breakdown query sits outside the label gate: it would run "
        "even with the checkbox off")


def test_breakdown_registry_cleanup_selects_exactly_breakdown_entities():
    """Turning the breakdown off must remove its entities from
    the entity registry on the options-save reload — and only its.
    The helper picks exactly the three breakdown kinds sensor.py
    registers ("<entry_id>-<key>-<suffix>") and nothing else: not
    any other sensor of the same entry, not another entry's
    breakdown entities (id-prefix trap), not a key that merely
    starts like a breakdown key."""
    const = load_const()
    keep = [
        "01AB-requests-", "01AB-request_rate-", "01AB-error_rate-",
        "01AB-tokens-input", "01AB-token_rates-input",
        "01AB-models-m1", "01AB-top_tool-", "01AB-slowest_route-",
        "01AB-routes-/v1/chat", "01AB-mcp_tools-read_file",
        "01AB-gateways-gw1", "01AB-gateway_tokens-gw1",
        "01AB-gateway_error_rates-gw1",
        "01ABC-breakdown_tokens-coder",    # another entry, id-prefix trap
        "01AB-breakdown_tokensX-coder",    # a key that starts like one
        "01AB-breakdown_label",            # an option name, never an entity
    ]
    remove = ["01AB-breakdown_tokens-coder",
              "01AB-breakdown_requests-boss",
              "01AB-top_breakdown-agent"]
    picked = [u for u in keep + remove
              if const.is_breakdown_entity_unique_id("01AB", u)]
    assert picked == remove, (
        "the cleanup picked %s; it must select exactly the breakdown "
        "entities" % picked)
    # and sensor.py runs it, through HA's entity registry, when the
    # effective breakdown is off
    src = (COMPONENT / "sensor.py").read_text()
    assert "is_breakdown_entity_unique_id" in src, (
        "sensor.py never uses the cleanup helper")
    assert "async_entries_for_config_entry" in src and \
        "async_remove" in src, (
        "sensor.py never removes the stale entities from the registry")


# --- the error-rate, route, MCP-tool and per-gateway wiring ---------

def test_coordinator_builds_every_parity_query_with_the_window():
    """The Prometheus branch of _poll builds ALL its queries
    through the promql_* builders with the window option — the
    hard-coded default-window PROMQL_* constants must not come back,
    or that query would ignore the option — and hands window, top_n
    and every parity result to summarize_prometheus by keyword."""
    src = (COMPONENT / "coordinator.py").read_text()
    tree = ast.parse(src)
    called = {n.func.id for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    for builder in ("promql_token_types", "promql_requests",
                    "promql_model_tokens", "promql_ttft",
                    "promql_duration", "promql_error_rate",
                    "promql_errors_by_reason", "promql_route_requests",
                    "promql_route_duration", "promql_mcp_tools",
                    "promql_time_per_output_token",
                    "promql_gateway_requests", "promql_gateway_tokens",
                    "promql_gateway_errors", "promql_breakdown_tokens",
                    "promql_breakdown_requests", "promql_cost_total",
                    "promql_cost_by_model", "promql_config_synchronized",
                    "promql_route_p95", "promql_route_buckets"):
        assert builder in called, "coordinator never calls %s" % builder
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "agw_client":
            hard = {a.name for a in node.names
                    if a.name.startswith("PROMQL_")}
            assert not hard, (
                "hard-coded default-window constants came back: %s"
                % sorted(hard))
    kwargs = {n.arg for n in ast.walk(tree) if isinstance(n, ast.keyword)}
    for kw in ("window", "top_n", "llm_only",
               "error_rate", "errors_by_reason",
               "route_requests", "route_duration", "mcp_tools",
               "time_per_output_token", "gateway_requests",
               "gateway_tokens", "gateway_errors",
               "cost_total", "cost_by_model", "config_synchronized",
               "route_p95", "route_buckets"):
        assert kw in kwargs, "a call is not passed %s" % kw


def test_coordinator_query_order_matches_the_unpack():
    """The Prometheus branch unpacks `results` BY POSITION: a query
    inserted or reordered without the unpack, and every sensor
    downstream reads ANOTHER group's numbers — a wrong number, not a
    missing one. Pin that the nth builder in the
    queries list and the nth unpack name agree, in order."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    lists = [n for n in ast.walk(tree)
             if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "queries"
                     for t in n.targets)
             and isinstance(n.value, ast.List)]
    assert lists, "coordinator builds no queries list"
    builders = [e.func.id for e in lists[0].value.elts
                if isinstance(e, ast.Call) and isinstance(e.func, ast.Name)]
    unpacks = [n for n in ast.walk(tree)
               if isinstance(n, ast.Assign)
               and isinstance(n.targets[0], ast.Tuple)]
    assert unpacks, "coordinator never unpacks the results positionally"
    names = [e.id for e in unpacks[0].targets[0].elts]
    expected = [
        ("promql_token_types", "token_types"),
        ("promql_requests", "requests_result"),
        ("promql_model_tokens", "models"),
        ("promql_ttft", "ttft"),
        ("promql_duration", "duration"),
        ("promql_error_rate", "error_rate"),
        ("promql_errors_by_reason", "errors_by_reason"),
        ("promql_route_requests", "route_requests"),
        ("promql_route_duration", "route_duration"),
        ("promql_mcp_tools", "mcp_tools"),
        ("promql_time_per_output_token", "time_per_output_token"),
        ("promql_gateway_requests", "gateway_requests"),
        ("promql_gateway_tokens", "gateway_tokens"),
        ("promql_gateway_errors", "gateway_errors"),
        ("promql_cost_total", "cost_total"),
        ("promql_cost_by_model", "cost_by_model"),
        ("promql_config_synchronized", "config_synchronized"),
        ("promql_route_p95", "route_p95"),
        ("promql_route_buckets", "route_buckets"),
    ]
    assert builders[:len(expected)] == [b for b, _ in expected], builders
    assert names == [n for _, n in expected], names


def test_coordinator_reads_window_top_n_and_llm_only_from_options():
    """The poll-interval lesson again: the three new options are
    read from entry.options (options-first, entry.data as fallback) —
    an option read only from entry.data would silently do nothing."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    for conf in ("CONF_WINDOW", "CONF_TOP_N", "CONF_LLM_ONLY_BREAKDOWN",
                 "DEFAULT_WINDOW", "DEFAULT_TOP_N",
                 "DEFAULT_LLM_ONLY_BREAKDOWN"):
        assert conf in names, "coordinator never mentions %s" % conf
    opts = [g for g in ast.walk(tree)
            if isinstance(g, ast.Call)
            and isinstance(g.func, ast.Attribute) and g.func.attr == "get"
            and isinstance(g.func.value, ast.Attribute)
            and isinstance(g.func.value.value, ast.Name)
            and g.func.value.value.id == "entry"
            and g.func.value.attr == "options"]
    keys_read = {a.id for g in opts for a in g.args
                 if isinstance(a, ast.Name)}
    assert {"CONF_WINDOW", "CONF_TOP_N",
            "CONF_LLM_ONLY_BREAKDOWN"} <= keys_read, (
        "the new options are not read from entry.options: %s"
        % sorted(keys_read))


def test_coordinator_isolates_a_failed_query_to_its_group():
    """Brief rule 3: a failed Prometheus query marks ITS group's
    sensors unavailable, not the whole entry's — each query runs
    through a helper that catches the agw_client errors and hands
    None in — while EVERY query failing is still a failed poll
    (ConnectError -> UpdateFailed), so a down Prometheus says so in
    HA's log instead of sitting silently with every sensor unknown."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    helpers = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and n.name == "_query_or_none"]
    assert helpers, "no per-query failure isolation helper"
    caught = set()
    for node in ast.walk(helpers[0]):
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            caught.update(n.id for n in ast.walk(node.type)
                          if isinstance(n, ast.Name))
    assert {"AuthError", "ConnectError", "ResponseError"} <= caught, caught
    fns = {n.name: n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    poll = fns.get("_poll")
    assert poll, "coordinator has no _poll"
    assert any(isinstance(n, ast.Attribute)
               and n.attr == "_query_or_none" for n in ast.walk(poll)), (
        "_poll runs queries directly: one failure would take down "
        "every group")
    raised = {n.exc.func.id for n in ast.walk(poll)
              if isinstance(n, ast.Raise)
              and isinstance(n.exc, ast.Call)
              and isinstance(n.exc.func, ast.Name)}
    assert "ConnectError" in raised, (
        "every-query-failed must still fail the poll, not report "
        "nineteen empty groups")


def test_sensor_builds_the_parity_sensors():
    """sensor.py must create the new entities — Error rate, Errors,
    Errors per minute, per-route requests and mean duration, the
    slowest route, per-tool calls and the top tool, mean time per
    output token, and the three per-gateway sensors — pinned by the
    data keys and name shapes it builds from, and by the
    Prometheus-source gate (the endpoints dict never carries these
    keys, so none of them exists for that source)."""
    tree = ast.parse((COMPONENT / "sensor.py").read_text())
    strings = {n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    # the spec keys must be the summarizer's data keys: native_value
    # reads data.get(key), a singular spec key over a plural data dict
    # would leave every per-value sensor unavailable forever
    for key in ("error_rate", "errors", "errors_per_minute",
                "routes", "route_durations", "slowest_route",
                "mcp_tools", "top_tool", "mean_time_per_output_token_ms",
                "gateways", "gateway_tokens", "gateway_error_rates"):
        assert key in strings, "sensor.py never builds %s sensors" % key
    for name in ("%s requests", "%s mean duration", "tool %s calls",
                 "gateway %s requests", "gateway %s tokens",
                 "gateway %s error rate", "Error rate", "Errors",
                 "Errors per minute", "slowest route", "top tool",
                 "Mean time per output token"):
        assert name in strings, "no %r sensor name in sensor.py" % name
    assert "prometheus" in strings, (
        "the parity sensors must be created for the Prometheus source "
        "only")
    assert "by_reason" in strings, (
        "the Errors sensor carries no by_reason attribute")


# --- deployment mode, admin URL, inventory, cost, clamped p95 -----------

def _flow_fns():
    """(tree, {name: node}) for config_flow.py — the steps are
    async, so both function node types count."""
    tree = ast.parse((COMPONENT / "config_flow.py").read_text())
    return tree, {n.name: n for n in ast.walk(tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_deployment_mode_defaults_to_standalone():
    """The mode is a selector on the first step, standalone FIRST
    and standalone the default — a plain agentgateway process is
    what most people run, and the choice must reach entry data so
    the entry keeps its defaults after setup."""
    const = load_const()
    assert const.MODE_CHOICES == ["standalone", "kubernetes"], (
        "the selector order is the default: standalone first")
    assert const.DEFAULT_DEPLOYMENT_MODE == "standalone"
    assert const.CONF_DEPLOYMENT_MODE == "deployment_mode"
    assert const.CONF_ADMIN_URL == "admin_url"
    _, fns = _flow_fns()
    user = fns["async_step_user"]
    unames = {n.id for n in ast.walk(user) if isinstance(n, ast.Name)}
    for name in ("CONF_DEPLOYMENT_MODE", "DEFAULT_DEPLOYMENT_MODE",
                 "MODE_CHOICES"):
        assert name in unames, "the user step never offers %s" % name
    assert any(isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and n.func.attr == "In"
               and any(isinstance(a, ast.Name) and a.id == "MODE_CHOICES"
                       for a in n.args)
               for n in ast.walk(user)), (
        "the mode is not a vol.In(MODE_CHOICES) selector")
    assert any(k.arg == "default" and isinstance(k.value, ast.Name)
               and k.value.id == "DEFAULT_DEPLOYMENT_MODE"
               for n in ast.walk(user) if isinstance(n, ast.Call)
               for k in n.keywords), (
        "the mode selector does not default to standalone")
    create = fns["_create_entry"]
    assert "CONF_DEPLOYMENT_MODE" in {n.id for n in ast.walk(create)
                                      if isinstance(n, ast.Name)}, (
        "the mode never reaches entry data: nothing downstream would "
        "see it after setup")


def test_mode_defaults_endpoints_for_standalone_prometheus_for_kubernetes():
    """The mode drives the step defaults, it does not lock anything:
    a standalone gateway's stats server (config.statsAddr, :15020)
    and admin API (config.adminAddr, :15000) are on the route's
    host, so those fields pre-fill; in Kubernetes the pods are
    elsewhere, so they start blank. Each mode just lists its usual
    metrics source first — both stay selectable in both modes."""
    const = load_const()
    assert const.default_metrics_source("standalone") == \
        const.SOURCE_ENDPOINTS
    assert const.default_metrics_source(None) == const.SOURCE_ENDPOINTS, (
        "an entry with no stored mode behaves as standalone")
    assert const.default_metrics_source("kubernetes") == \
        const.SOURCE_PROMETHEUS
    assert const.default_metrics_endpoint(
        "https://gateway.example/v1") == \
        "http://gateway.example:15020/metrics"
    assert const.default_admin_url("https://gateway.example/v1") == \
        "http://gateway.example:15000"
    for junk in ("not a url", ""):
        assert const.default_metrics_endpoint(junk) == "", (
            "a route host that cannot be parsed must pre-fill nothing, "
            "not a broken URL")
        assert const.default_admin_url(junk) == ""
    _, fns = _flow_fns()
    orders = [[e.id for e in node.elts if isinstance(e, ast.Name)]
              for node in ast.walk(fns["async_step_metrics"])
              if isinstance(node, ast.List)]
    assert ["SOURCE_PROMETHEUS", "SOURCE_ENDPOINTS"] in orders, (
        "the Kubernetes menu does not list Prometheus first")
    assert ["SOURCE_ENDPOINTS", "SOURCE_PROMETHEUS"] in orders, (
        "the standalone menu does not list the stats endpoint first")
    helper = fns["_mode_defaults"]
    hnames = {n.id for n in ast.walk(helper) if isinstance(n, ast.Name)}
    assert {"MODE_KUBERNETES", "default_metrics_endpoint",
            "default_admin_url"} <= hnames, (
        "_mode_defaults does not route both fields through the "
        "const helpers")
    ep = fns["async_step_endpoints"]
    assert any(isinstance(n, ast.Attribute) and n.attr == "_mode_defaults"
               for n in ast.walk(ep)), (
        "the endpoints step ignores the mode defaults")
    assert "CONF_ADMIN_URL" in {n.id for n in ast.walk(ep)
                                if isinstance(n, ast.Name)}, (
        "the endpoints step never offers the admin URL")


def test_inventory_gated_on_the_admin_url():
    """The inventory sensors exist only when an admin URL is
    configured: the coordinator adds them through ONE helper gated
    on the stored admin URL, and a failed dump marks just the
    inventory sensors unavailable (caught like every other query
    failure) instead of failing the whole poll. Both flow steps
    offer the field; sensor.py builds the sensors only when the
    result says the inventory is on."""
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    fns = {n.name: n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    helper = fns.get("_with_inventory")
    assert helper, (
        "no single place adds the inventory to a poll result")
    gates = [n for n in ast.walk(helper)
             if isinstance(n, ast.If)
             and isinstance(n.test, ast.Attribute)
             and n.test.attr == "_admin_url"]
    assert gates, "the inventory is not gated on the admin URL"
    inside = {n.func.id for g in gates for n in ast.walk(g)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert {"config_dump", "summarize_config_dump"} <= inside, (
        "the gated branch never fetches or summarizes the dump")
    caught = set()
    for node in ast.walk(helper):
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            caught.update(n.id for n in ast.walk(node.type)
                          if isinstance(n, ast.Name))
    assert {"AuthError", "ConnectError", "ResponseError"} <= caught, (
        "a failed dump would fail the whole poll instead of marking "
        "just the inventory sensors unavailable")
    sstrings = {n.value for n in ast.walk(
        ast.parse((COMPONENT / "sensor.py").read_text()))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "inventory_enabled" in sstrings, (
        "sensor.py does not check whether the inventory is on")
    for key in ("inventory_binds", "inventory_routes",
                "inventory_policies", "inventory_backends",
                "inventory_models", "config_synchronized"):
        assert key in sstrings, "sensor.py never builds %s sensors" % key
    _, flow = _flow_fns()
    for step in ("async_step_endpoints", "async_step_prometheus"):
        assert "CONF_ADMIN_URL" in {n.id for n in ast.walk(flow[step])
                                    if isinstance(n, ast.Name)}, (
            "%s never offers the admin URL" % step)


def test_cost_p95_and_inventory_sensors_are_built():
    """The new sensors exist for the Prometheus source in either
    mode (cost and p95 ride the same queries; the config sensors
    ride the admin URL): pinned by the data keys and name shapes
    sensor.py builds from, the p95 capped attribute, the synced /
    not synced text state, and MONETARY — a device class HA has
    (the parity scan above checks every class named in the
    component against the HA fixture)."""
    src = (COMPONENT / "sensor.py").read_text()
    strings = {n.value for n in ast.walk(ast.parse(src))
               if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    for key in ("cost_usd", "cost_models", "route_p95",
                "route_p95_capped"):
        assert key in strings, "sensor.py never builds %s sensors" % key
    for name in ("Total spend", "%s spend", "%s p95 duration",
                 "config synchronized", "synced", "not synced",
                 "config binds", "config routes", "config policies",
                 "config backends", "config models"):
        assert name in strings, "no %r sensor name in sensor.py" % name
    assert "MONETARY" in sensor_device_class_names(src), (
        "the cost sensors carry no monetary device class")


def test_open_source_only_wording():  # verifier: guard-test
    """Everything here drives the OPEN-SOURCE agentgateway: no
    wording from a commercial edition or its marketing metrics
    anywhere in the tree — docs and fixtures included, not just
    the sources. The needles are built from adjacent literals so
    this file itself stays clean (the packaging scan checks the
    same thing for its own needles)."""
    needles = ("enter" "prise", "click" "house", "solo" ".io")
    planted = "an enter" "prise gateway, click" "house storage, solo" ".io"
    assert all(n in planted for n in needles), (
        "the planted string does not contain every needle: the scan "
        "would pass on a broken needle list")
    checked = 0
    for path in sorted(TOOL.rglob("*")):
        if path.suffix not in (".py", ".md", ".json"):
            continue
        if "__pycache__" in path.parts or ".git" in path.parts:
            continue
        checked += 1
        text = path.read_text(encoding="utf-8").lower()
        for needle in needles:
            assert needle not in text, (
                "%r appears in %s: everything here is the open-source "
                "gateway" % (needle, path))
    assert checked >= 20, (
        "the scan covered only %d files: it is not looking at the "
        "tree" % checked)


# --- the sensor device classes are ones HA has (review) -------------------
#
# These checks stay HA-free by design, so they keep running where
# the harness cannot (its core needs Python >= 3.14). With the
# harness installed — always in CI — test_init.py's
# test_entry_sets_up_and_loads_platforms also imports sensor.py
# through HA's loader, and a device class the enum does not have is
# fatal there too: the AttributeError fires while the platform is
# imported, HA logs
# an ImportError, and NO sensor of the integration sets up. An
# earlier integration hit exactly this with
# BinarySensorDeviceClass.ACTIVITY; the review caught
# SensorDeviceClass.PERCENTAGE twice (the FIXED_
# SENSORS entry builds at import, the per-gateway spec at entity
# creation). Pin every named member against the enum captured from the
# pinned upstream release, the way other integrations pin their binary
# sensor classes.

def sensor_device_class_names(source):
    """Every SensorDeviceClass.<NAME> used in one source string."""
    return {node.attr
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "SensorDeviceClass"}


def load_sensor_device_classes_fixture():
    return load_json(TESTS / "fixtures" / "ha"
                     / "sensor_device_classes.json")


def test_sensor_device_classes_exist_in_ha():  # verifier: guard-test
    """Every SensorDeviceClass member the component names must be one
    Home Assistant has. SensorDeviceClass.PERCENTAGE is not (the
    review): PERCENTAGE is a unit in homeassistant.const, and the
    dict entry that named it is evaluated at import, so the whole
    platform fails to load. Members come from the pinned upstream
    const.py (fixtures/ha/sensor_device_classes.json, sha256-pinned),
    not from memory."""
    fixture = load_sensor_device_classes_fixture()
    have = set(fixture["members"])
    assert len(have) >= 50, (
        "only %d members recorded: the fixture is trimmed or wrong, "
        "and this check would pass on anything" % len(have))
    assert f"/{fixture['homeassistant']}/" in fixture["source"], (
        "sensor_device_classes.json is not pinned to the release it "
        "claims, so the names in it could move under this test")
    assert len(fixture["sha256"]) == 64, (
        "no digest of the upstream file these members came from")
    assert "PERCENTAGE" not in have, (
        "the fixture claims PERCENTAGE is a SensorDeviceClass member; "
        "the review and the pinned const.py say it is not")

    used = set()
    for path in sorted(COMPONENT.rglob("*.py")):
        used |= sensor_device_class_names(path.read_text(encoding="utf-8"))
    assert used, (
        "no SensorDeviceClass.<NAME> in any component source: the scan "
        "found nothing, which is not the same as being clean")
    unknown = sorted(used - have)
    assert not unknown, (
        "SensorDeviceClass has no %s at HA %s (%s); it has %s"
        % (unknown, fixture["homeassistant"], fixture["source"],
           sorted(have)))


def test_the_device_class_helper_flags_a_name_ha_lacks():  # verifier: guard-test
    """Watch the guard fail on a deliberately broken input (the false-
    green rule): the exact line the review caught must come back
    out of the helper and miss the fixture list, or the check above is
    green because it examined nothing."""
    bad = sensor_device_class_names(
        '("Error rate", "%", SensorDeviceClass.PERCENTAGE, '
        "SensorStateClass.MEASUREMENT),")
    assert bad == {"PERCENTAGE"}
    have = set(load_sensor_device_classes_fixture()["members"])
    assert not bad & have, (
        "PERCENTAGE slipped into the fixture list, so the guard would "
        "pass on the very bug it exists to catch")


# --- the conversation agent's HA API surface (review) ---------------------
#
# Pinned against home-assistant/core dev (fetched 2026-11-30):
# conversation/entity.py — async_process delegates to
# _async_handle_message(user_input, chat_log: ChatLog), the base class
# raises NotImplementedError there, and supported_languages is an
# abstract property; conversation/__init__.py exports ChatLog,
# AssistantContent, ToolResultContent, async_set_agent (no
# AssistResponse anywhere in the package); conversation/const.py —
# ConversationEntityFeature has only CONTROL; helpers/llm.py —
# async_get_api(hass, api_id, llm_context), APIInstance.tools,
# ToolInput(tool_name=, tool_args=), APIInstance.async_call_tool
# (there is no async_get_tools(entity) and no tool.async_run).

def test_conversation_overrides_the_methods_ha_calls():
    """HA drives a ConversationEntity through async_process ->
    _async_handle_message(user_input, chat_log); a class that only
    defines async_generate — an API HA never calls — sits silent in
    Assist, and the abstract supported_languages property keeps the
    class unconstructable."""
    tree = ast.parse((COMPONENT / "conversation.py").read_text())
    cls = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
           and n.name == "AgentgatewayConversation"]
    assert cls, "no AgentgatewayConversation class"
    methods = {n.name for n in cls[0].body
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "_async_handle_message" in methods, (
        "HA calls _async_handle_message, whose base raises "
        "NotImplementedError; async_generate is not an HA API")
    assert "supported_languages" in methods, (
        "supported_languages is an abstract property of ConversationEntity")
    assert "async_generate" not in methods


def test_conversation_imports_names_ha_actually_exports():
    """AssistResponse is not in homeassistant.components.conversation
    or its models module, and TARGET_ENTITIES left
    ConversationEntityFeature (only CONTROL remains)."""
    src = (COMPONENT / "conversation.py").read_text()
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.ImportFrom)
                and node.module and node.module.startswith(
                    "homeassistant.components.conversation")):
            imported.update(a.name for a in node.names)
    assert "AssistResponse" not in imported, (
        "homeassistant.components.conversation.models defines only "
        "AgentInfo, ConversationInput, ConversationResult and "
        "AbstractConversationAgent")
    assert {"ChatLog", "ConversationEntity", "ConversationInput",
            "ConversationResult"} <= imported
    assert "TARGET_ENTITIES" not in src, (
        "ConversationEntityFeature has only CONTROL on dev")
    assert "CONTROL" in src


def test_conversation_uses_the_real_llm_api_calls():
    """HA's LLM API: llm.async_get_api(hass, api_id, llm_context) ->
    APIInstance with .tools, tools run through async_call_tool with a
    ToolInput. api.async_get_tools(hass, entity, None) and
    tool.async_run(arguments, api) do not exist."""
    src = (COMPONENT / "conversation.py").read_text()
    assert "async_get_api" in src
    assert "async_call_tool" in src
    assert "ToolInput" in src
    assert "async_get_tools" not in src, (
        "llm.API has no async_get_tools(hass, entity, ...)")
    assert "async_run" not in src, "HA tools are called with async_call"


def test_conversation_result_carries_only_conversation_result_fields():
    """ConversationResult(response: intent.IntentResponse,
    conversation_id, continue_conversation) — there is no usage=
    field, and the response is an intent.IntentResponse with speech
    set through async_set_speech."""
    tree = ast.parse((COMPONENT / "conversation.py").read_text())
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)
             and n.func.id == "ConversationResult"]
    assert calls, "conversation.py never builds a ConversationResult"
    for call in calls:
        kwargs = {k.arg for k in call.keywords}
        assert kwargs <= {"response", "conversation_id",
                          "continue_conversation"}, kwargs
        assert "response" in kwargs
    assert "intent.IntentResponse(" in (COMPONENT / "conversation.py").read_text()
    assert "async_set_speech" in (COMPONENT / "conversation.py").read_text()


def test_conversation_caps_tool_rounds_at_ten_and_streams():
    """The brief's two remaining conversation numbers: tool calls run
    AT MOST 10 rounds (const.TOOL_CALL_ROUNDS, and the loop is bounded
    by it), and the reply is read from the streamed SSE body
    (chat_stream_events) — never the one-shot chat()."""
    assert load_const().TOOL_CALL_ROUNDS == 10
    src = (COMPONENT / "conversation.py").read_text()
    assert "range(TOOL_CALL_ROUNDS + 1)" in src, (
        "the tool-call loop is not bounded by TOOL_CALL_ROUNDS")
    assert "chat_stream" in src, "the reply is not read from the stream"
    assert "chat(" not in src, "the one-shot chat() must not be used"


# --- the reply streams token by token (review fix, 2026-11-30) -----------
#
# The review's failing case: grepping conversation.py for
# async_add_delta_content_stream|supports_streaming found nothing, while
# HA 2026.11's ChatLog has the delta stream (its upstream method
# list is captured here as a fixture) and other custom conversation
# agents drive it through async_add_delta_content_stream. Structure
# checks again, no HA needed.

def test_conversation_declares_streaming_support():
    """ConversationEntity._attr_supports_streaming (False by default)
    is what makes HA open the delta path for the entity; without it
    the frontend never sees a partial reply."""
    tree = ast.parse((COMPONENT / "conversation.py").read_text())
    cls = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
           and n.name == "AgentgatewayConversation"]
    assert cls, "no AgentgatewayConversation class"
    streaming = [n for n in cls[0].body
                 if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name)
                         and t.id == "_attr_supports_streaming"
                         for t in n.targets)]
    assert streaming, (
        "_attr_supports_streaming is not set: HA keeps the reply whole")
    for node in streaming:
        assert (isinstance(node.value, ast.Constant)
                and node.value.value is True), (
            "_attr_supports_streaming must be True")


def test_conversation_streams_through_the_chat_log_delta_stream():
    """The review's requirement: text deltas and tool calls go through
    chat_log.async_add_delta_content_stream, fed by the blocking SSE
    read running in an executor job that hands chat_stream_events
    events to the event loop through a queue."""
    src = (COMPONENT / "conversation.py").read_text()
    tree = ast.parse(src)
    stream_calls = [n for n in ast.walk(tree)
                    if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "async_add_delta_content_stream"]
    assert stream_calls, (
        "chat_log.async_add_delta_content_stream is never called: the "
        "reply is not streamed to HA")
    assert any(isinstance(n, ast.AsyncFor) for n in ast.walk(tree)), (
        "the delta stream is not consumed as a stream")
    assert "async_add_executor_job" in src, (
        "the blocking SSE read must run in an executor job")
    assert "asyncio.Queue" in src and "call_soon_threadsafe" in src, (
        "the executor job must hand the parsed events back to the "
        "event loop through a queue")
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "agw_client":
            imported.update(a.name for a in node.names)
    assert "chat_stream_events" in imported, (
        "the round must read the SSE stream event by event")
    assert "chat_stream" not in imported, (
        "the collecting chat_stream() must not come back")


def test_conversation_no_longer_collects_the_whole_answer():
    """The reviewed shape — `text, calls = await executor(chat_stream,
    ...)` and one whole ConversationResult per turn — is gone: no
    executor job is awaited into a tuple (and the collector is not
    even imported), so nothing holds the round's answer back until it
    is complete — it streams through the chat log as it arrives."""
    tree = ast.parse((COMPONENT / "conversation.py").read_text())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Tuple)
                and isinstance(node.value, ast.Await)):
            continue
        call = node.value.value
        executor = (isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "async_add_executor_job")
        assert not executor, (
            "an executor job is awaited into a tuple: the whole answer "
            "is being collected before the result is built")


# --- failure is unavailable, never zero (brief: coordinator.py) ---------------

def test_failed_poll_raises_update_failed_and_sensors_never_zero():
    """The brief's rule: a failed poll makes
    the entities UNAVAILABLE, it never falls back to zero. The
    coordinator raises UpdateFailed (HA then clears
    last_update_success); the sensors are CoordinatorEntity, which
    rides that flag for availability; and native_value returns a
    missing value as None — no zero coercion in it."""
    coord = ast.parse((COMPONENT / "coordinator.py").read_text())
    fn = [n for n in ast.walk(coord)
          if isinstance(n, ast.AsyncFunctionDef)
          and n.name == "_async_update_data"]
    assert fn, "coordinator has no _async_update_data"
    raised = {n.exc.func.id for n in ast.walk(fn[0])
              if isinstance(n, ast.Raise)
              and isinstance(n.exc, ast.Call)
              and isinstance(n.exc.func, ast.Name)}
    assert "UpdateFailed" in raised, (
        "a failed poll must raise UpdateFailed, not return a zero dict")

    sensor_src = (COMPONENT / "sensor.py").read_text()
    assert "CoordinatorEntity" in sensor_src, (
        "sensors must ride the coordinator's last_update_success so a "
        "failed poll makes them unavailable")
    sensor = ast.parse(sensor_src)
    nv = [n for n in ast.walk(sensor)
          if isinstance(n, ast.FunctionDef) and n.name == "native_value"]
    assert nv, "sensor.py has no native_value"
    zeros = [n for n in ast.walk(nv[0])
             if isinstance(n, ast.Constant) and n.value == 0]
    assert not zeros, "native_value coerces a missing value to zero"


def test_model_and_breakdown_sensors_are_created_as_they_appear():
    """The brief: one tokens sensor per gen_ai_request_model seen,
    created AS models appear — sensor.py builds a ("models", <model>)
    spec from the live coordinator data and re-runs its add pass on
    every coordinator update (listener registered through
    async_on_unload), so a gateway that starts serving a new model,
    token type or breakdown value grows its own sensor."""
    src = (COMPONENT / "sensor.py").read_text()
    tree = ast.parse(src)
    strings = {n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "models" in strings, "sensor.py never builds per-model sensors"
    assert "tokens" in strings and "token_rates" in strings, (
        "per-type tokens and their rate sensors are missing")
    assert "endpoints" in src, (
        "the rate sensors must exist for the endpoints source")
    assert "async_add_listener" in src, (
        "new models/types/values never appear after setup")
    assert "async_on_unload" in src, (
        "the coordinator listener outlives the entry")
