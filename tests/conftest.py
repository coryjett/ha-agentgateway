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

The two HA-side pieces this file carries are the enabling of custom-
integration loading for the HA-backed tests in test_init.py, through
the harness's own enable_custom_integrations fixture, and an
event_loop fixture for the harness plugin's autouse fixtures when no
registered plugin provides one — neither pytest-asyncio 1.x nor a
missing pytest-asyncio does (both below).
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

    def pytest_configure(config):
        """Register the shim unless a registered plugin owns event_loop."""
        for plugin in config.pluginmanager.get_plugins():
            name = getattr(plugin, "__name__", None)
            if (isinstance(name, str)
                    and name.startswith("pytest_asyncio")
                    and hasattr(plugin, "event_loop")):
                return  # the plugin's own fixture stays in charge
        config.pluginmanager.register(_EventLoopShim(),
                                      name="agw_event_loop_shim")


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
