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
this file changes nothing.
"""
import sys
import types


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
