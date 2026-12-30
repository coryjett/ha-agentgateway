"""Test-environment bootstrap for the plain-pytest suite.

The core (custom_components/agentgateway/agw_client.py) imports
requests for exactly one thing: the `except requests.RequestException`
around every HTTP call. The tests raise real requests exceptions
(requests.ConnectionError) from their fake sessions. HA core ships
requests, CI installs it with the test harness
(requirements_test.txt), and a bare local run installs
tests/requirements.txt — but when none of that is in play, every
module that imports requests dies at import and the suite cannot
even be collected.

So: use the real requests whenever it is importable, and when it is
not, stand in with only the exception hierarchy the core and the
tests touch — RequestException and its subclasses, aliased at the
top level the way requests itself aliases them, plus the
requests.exceptions module. Nothing else is faked: the session is
always the tests' own fake, and where the real package is installed
the stand-in changes nothing.

The HA-side pieces this file carries, all active only when the harness
plugin package is installed, are: the enabling of custom-integration
loading for the HA-backed tests in test_init.py, through the harness's
own enable_custom_integrations fixture; an event_loop fixture for the
older harness lines' autouse fixtures when no registered plugin
provides one — neither pytest-asyncio 1.x nor a missing pytest-asyncio
does; and plain no-op overrides of the newer harness lines' autouse
loop fixtures (configure_event_loop and friends) when nothing in the
venv would drive them — an async autouse fixture no plugin drives, and
on Python 3.14+ a sync one that grabs the current loop, error EVERY
test at setup. All three below.
"""
import asyncio
import importlib.util
import sys
import types

# --- custom integrations for the HA-backed tests -----------------------------
#
# With the CI harness installed (requirements_test.txt), the tests in
# test_init.py run the integration inside a real Home Assistant, and
# HA's loader only sees custom_components/agentgateway once the
# harness's own enable_custom_integrations fixture has cleared its
# cached component list. Pulling that fixture in lazily — only for a
# test that requests `hass` itself — keeps every plain-pytest test in
# this suite free of a full HA instance, exactly as before: an
# autouse fixture with a direct enable_custom_integrations (hence
# hass) dependency would stand Home Assistant up and tear it back
# down for all ~180 HA-free tests, for a loader patch only the
# HA-backed ones can use.
#
# Whether that fixture can be registered at all is just the question
# of whether the harness package is installed, so ask it directly:
# find_spec looks the package up without importing anything, and an
# import of homeassistant wrapped in except ImportError would also
# swallow a half-installed harness. The fixture comes from the
# harness plugin, not from homeassistant itself; and a broken install
# hides nothing here — test_init's own import fails in that case,
# which skip-marks its tests rather than letting them pass unseen.
#
# The other side of that skip arrangement lives in test_init.py: its
# HA-backed tests are skip-marked, not importorskipped, when the
# harness is absent — a module-level importorskip would leave pytest
# with nothing collected from the module (exit code 5, which reads as
# a failure), while a skip mark keeps the suite collected and each
# test reported with a reason either way. This file follows the same
# rule at its own end: it never imports homeassistant at module
# level, so the plain suite stays collectable on an interpreter where
# the harness's core cannot run (it needs Python >= 3.14).
if importlib.util.find_spec(
        "pytest_homeassistant_custom_component") is not None:
    import pytest

    @pytest.fixture(autouse=True)
    def _enable_custom_integrations(request):
        """Enable custom integrations for HA-backed tests only."""
        if "hass" in request.fixturenames:
            request.getfixturevalue("enable_custom_integrations")

    # --- the event_loop fixture the harness's autouse fixtures ask for -----
    #
    # The harness plugin installs autouse fixtures over EVERY test, and
    # on the 0.13.109/0.13.11x line two of them — enable_event_loop_debug
    # and verify_cleanup — take an `event_loop` argument. That fixture
    # is pytest-asyncio's, and pytest-asyncio 1.0 removed it (loops
    # became per-scope runners); worse, that harness line never imports
    # pytest-asyncio itself, so the plugin loads and asks for
    # event_loop even in a venv where pytest-asyncio was never
    # installed or whose plugin failed to register. Every test then
    # errors at setup with "fixture 'event_loop' not found" — all
    # ~180 HA-free tests included, for a loop object no HA-free test
    # ever touches. (The pinned CI stack pairs releases that agree; a
    # venv that resolved them differently must still run the suite.)
    #
    # So hand the harness a plain loop — but only when nothing else
    # provides event_loop, and the probe has to be the REGISTERED
    # plugins rather than an import: a pytest_asyncio that imports
    # fine but whose plugin never registered (a pytest it cannot
    # drive) and no pytest_asyncio at all both leave the request
    # unfilled, and an import-based probe answers "provided" for the
    # first. With the pinned stack this file must still NOT shadow
    # pytest-asyncio's event_loop, whose loop the harness's hass
    # machinery rides on — hence "unless a registered plugin already
    # defines the fixture", checked once all plugins are in place, in
    # pytest_configure. A fresh loop per test is all those two
    # fixtures do anything with: set_debug(True), all_tasks(loop),
    # and run_until_complete of the loop's own executor shutdown at
    # teardown — and a fixture's finalizer runs after the fixtures
    # that depend on it, so verify_cleanup gets a live loop and the
    # close comes after it.
    class _EventLoopShim:
        """Stands in for the event_loop fixture; registered below only
        when no plugin provides one, so it never shadows a real one."""

        @pytest.fixture
        def event_loop(self):
            """A plain per-test loop, the way pytest-asyncio < 1.0's
            function-scoped event_loop fixture handed one out."""
            loop = asyncio.new_event_loop()
            try:
                yield loop
            finally:
                loop.close()

    # The newer harness lines (0.13.206+) autouse a different set of
    # loop fixtures: configure_event_loop and enable_event_loop_debug
    # are async def declared with plain @pytest.fixture,
    # configure_session_event_loop is an async session fixture, and
    # verify_cleanup grabs the current loop with
    # asyncio.get_event_loop(). Only a registered pytest-asyncio in
    # auto mode drives an async fixture, and from Python 3.14 on
    # get_event_loop() raises instead of conjuring a loop — so in a
    # venv where the harness plugin loaded but pytest-asyncio is not
    # registered (or runs in strict mode), EVERY test, the HA-free
    # sync ones included, errors at setup inside those fixtures. The
    # plain tests here need nothing those fixtures do (HTTP is stubbed
    # and the HA-backed tests skip unless pytest-asyncio is
    # installed), so when the harness plugin is loaded and nothing
    # would drive its loop fixtures, register plain sync no-op
    # overrides — a later-registered plugin's fixtures win over the
    # harness's, and the overrides go in only in that state, so the
    # driven stack keeps the harness's own machinery for the
    # hass-backed tests.
    # The four fixtures below shadow the harness's autouse loop
    # fixtures of the same names for this suite's tests — a
    # later-registered plugin's fixtures replace an earlier plugin's
    # (the same precedence the _EventLoopShim relies on), and pytest
    # finds them only when they sit in the class body, since it scans
    # the plugin's TYPE. A harness line that defines none of these
    # names just runs four no-ops, which is why they are all declared
    # unconditionally once the not-driven state is known.
    class _HarnessLoopOverrides:
        """No-op stand-ins for the harness plugin's autouse loop
        fixtures, registered only when nothing would drive the real
        ones (see the comment above)."""

        @pytest.fixture(autouse=True)
        def configure_event_loop(self):
            yield

        @pytest.fixture(autouse=True, scope="session")
        def configure_session_event_loop(self):
            yield

        @pytest.fixture(autouse=True)
        def enable_event_loop_debug(self):
            yield

        @pytest.fixture(autouse=True)
        def verify_cleanup(self):
            yield

    def _registered_plugin(config, prefix):
        """The registered plugin whose module name starts with prefix,
        or None — the probe is the plugin list, not an import, so a
        package that imports but whose plugin never registered reads
        as absent, which is the shape that matters here."""
        for plugin in config.pluginmanager.get_plugins():
            name = getattr(plugin, "__name__", None)
            if isinstance(name, str) and name.startswith(prefix):
                return plugin
        return None

    def _async_fixtures_are_driven(config):
        """True when a registered pytest-asyncio in auto mode will run
        the harness's async autouse fixtures instead of leaving every
        test to error on them."""
        plugin = _registered_plugin(config, "pytest_asyncio")
        if plugin is None:
            return False
        try:
            return config.getini("asyncio_mode") == "auto"
        except ValueError:  # the option is not registered: not driven
            return False

    def pytest_configure(config):
        """Shim event_loop unless a plugin owns it, and override the
        harness's autouse loop fixtures unless something drives them."""
        plugin = _registered_plugin(config, "pytest_asyncio")
        if plugin is None or not hasattr(plugin, "event_loop"):
            config.pluginmanager.register(_EventLoopShim(),
                                          name="agw_event_loop_shim")
        driven = _async_fixtures_are_driven(config)
        # read by pytest_collection_modifyitems below, and by the
        # guard test in test_config_flow.py
        config._agw_async_driven = driven
        harness = _registered_plugin(
            config, "pytest_homeassistant_custom_component")
        if harness is None or driven:
            return  # nothing autouses loop fixtures, or it works
        config.pluginmanager.register(
            _HarnessLoopOverrides(), name="agw_harness_loop_overrides")

    def pytest_collection_modifyitems(config, items):
        """Skip async tests when no registered plugin would run them.
        Without a driver an async def test is an error, not a skip;
        the module-level guards in test_init.py and
        test_config_flow.py cover the installed-but-registered cases,
        this is the belt for a pytest-asyncio whose plugin never made
        it into the run."""
        if getattr(config, "_agw_async_driven", True):
            return
        skip = pytest.mark.skip(
            reason="async tests need a registered pytest-asyncio in "
                   "auto mode; this run drives no async fixtures")
        for item in items:
            func = getattr(item, "function", None)
            if func is not None and asyncio.iscoroutinefunction(func):
                item.add_marker(skip)


def _install_requests_stand_in():
    try:
        import requests  # noqa: F401
    except ImportError:
        # not installed here (bare interpreter, no harness): fall
        # through and stand in with the hierarchy below
        requests = None
    if requests is not None:
        return

    mod = types.ModuleType("requests")
    exc_mod = types.ModuleType("requests.exceptions")

    class RequestException(Exception):
        pass

    class ConnectionError(RequestException):
        pass

    class Timeout(RequestException):
        pass

    class HTTPError(RequestException):
        pass

    class TooManyRedirects(RequestException):
        pass

    for cls in (RequestException, ConnectionError, Timeout, HTTPError,
                TooManyRedirects):
        setattr(exc_mod, cls.__name__, cls)
        # requests re-exports its exceptions at the top level; the
        # core's except clause and the tests' raises use that spelling.
        setattr(mod, cls.__name__, cls)
    mod.exceptions = exc_mod
    sys.modules["requests"] = mod
    sys.modules["requests.exceptions"] = exc_mod


_install_requests_stand_in()
