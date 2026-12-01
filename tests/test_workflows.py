"""The CI workflows are the release gate, so their shape is pinned
here: validate.yml keeps all four triggers, no token permissions, the
HACS validation of the integration category with no ignored checks,
and hassfest on the checked-out repo; tests.yml runs the suite on
Python 3.14 with the harness pinned in requirements_test.txt, and the
root pytest.ini carries the asyncio options that harness needs. A
trigger or check dropped from a workflow is invisible in GitHub's UI
until the next push; here it fails on the spot.
"""
import configparser
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

HARNESS_PIN = "pytest-homeassistant-custom-component==0.13.375"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers_of(workflow):
    """The `on:` mapping. PyYAML reads a bare `on:` key as the
    boolean True (YAML 1.1), so accept either spelling."""
    return workflow.get("on", workflow.get(True))


def all_steps(workflow):
    return [step
            for job in workflow["jobs"].values()
            for step in job["steps"]]


# --- both files -------------------------------------------------------------

def test_both_workflows_parse():
    for name in ("validate.yml", "tests.yml"):
        workflow = load(name)
        assert isinstance(workflow, dict), "%s is not a mapping" % name
        assert workflow.get("jobs"), "%s declares no jobs" % name


# --- validate.yml -----------------------------------------------------------

def test_validate_workflow_name_and_triggers():
    workflow = load("validate.yml")
    assert workflow.get("name") == "Validate"
    triggers = triggers_of(workflow)
    assert set(triggers) == {
        "push", "pull_request", "schedule", "workflow_dispatch"}, (
        "validate.yml must keep exactly the four triggers")
    assert triggers["schedule"] == [{"cron": "0 0 * * *"}], (
        "the nightly validator sweep must stay scheduled")


def test_validate_workflow_grants_no_permissions():
    assert load("validate.yml").get("permissions") == {}, (
        "the validators need no token permissions")


def test_hacs_step_validates_the_integration_with_no_ignored_checks():
    hacs = [step for step
            in load("validate.yml")["jobs"]["validate-hacs"]["steps"]
            if str(step.get("uses", "")).startswith("hacs/action@")]
    assert len(hacs) == 1, "exactly one HACS validation step"
    step = hacs[0]
    assert step["uses"] == "hacs/action@main"
    assert step.get("name") == "HACS validation"
    assert step["with"]["category"] == "integration"
    assert "ignore" not in step["with"], (
        "an ignore list widens the checks HACS may skip")


def test_hassfest_job_runs_on_the_checked_out_repo():
    uses = [step.get("uses")
            for step in load("validate.yml")["jobs"]["hassfest"]["steps"]]
    assert uses == ["actions/checkout@v4",
                    "home-assistant/actions/hassfest@master"], (
        "hassfest runs after checkout, from the upstream action")


# --- tests.yml --------------------------------------------------------------

def test_tests_workflow_runs_on_push_and_pull_request():
    assert {"push", "pull_request"} <= set(triggers_of(load("tests.yml"))), (
        "the suite must run on every push and pull request")


def test_tests_workflow_uses_python_314():
    setups = [step for step in all_steps(load("tests.yml"))
              if str(step.get("uses", "")).startswith("actions/setup-python@")]
    assert setups, "tests.yml must pin the interpreter"
    assert setups[0]["with"]["python-version"] == "3.14", (
        "the quoted version must stay 3.14")


def test_tests_workflow_installs_the_pinned_harness_and_runs_pytest():
    runs = " ".join(step.get("run", "")
                    for step in all_steps(load("tests.yml")))
    assert "requirements_test.txt" in runs, (
        "the install must come from the single pin file")
    assert "pytest -q" in runs
    assert HARNESS_PIN in (ROOT / "requirements_test.txt").read_text(), (
        "the harness pin tests.yml installs must stay exact")


# --- root pytest.ini (read by `pytest -q` in tests.yml) ----------------------

def test_pytest_ini_gives_the_harness_its_asyncio_mode():
    """pytest-homeassistant-custom-component autouses an async
    fixture (configure_event_loop) over every test; pytest-asyncio
    only handles it in auto mode, so without these options every
    test errors with PytestRemovedIn9Warning before it runs."""
    parser = configparser.ConfigParser()
    assert parser.read(ROOT / "pytest.ini"), "the root pytest.ini is missing"
    options = parser["pytest"]
    assert options["asyncio_mode"] == "auto", (
        "the harness needs pytest-asyncio auto mode")
    assert options["asyncio_default_fixture_loop_scope"] == "function", (
        "the per-test event loop scope must stay pinned, or the "
        "harness warns on every run")
