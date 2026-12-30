"""Packaging checks for HACS / the Home Assistant Marketplace.

Everything HACS and the marketplace validate, plus the house rules for
a public repo: no internal issue references, no lab names or
addresses, no edition wording, the docs the README links exist, and
the manifest carries what a custom integration needs.

Needles for the scans are built from parts so this file passes its own
checks.
"""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "agentgateway"

ISSUE_REF = re.compile("#" + "[0-9]" * 3)
EDITION = "enter" + "prise"
OWNER_HANDLE = "cj" + "ett"
LAB_NET = "192" + ".168."
LAB_AGENT = "cod" + "er"
LAB_REVIEWER = "reviewer-" + "opus"

MARKETPLACE_CATEGORIES = ("ai_voice.ai_models",
                          "computers_network.monitoring")


def load_manifest():
    return json.loads((COMPONENT / "manifest.json").read_text())


def text_files():
    """Every text file in the repo outside .git; binary files
    (brand/, docs/images/) are skipped, not scanned."""
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or ".git" in path.relative_to(ROOT).parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        yield path, text


def flat_keys(obj, prefix=()):
    """Dotted key paths of a nested JSON object."""
    keys = set()
    for key, value in obj.items():
        keys.add(prefix + (key,))
        if isinstance(value, dict):
            keys |= flat_keys(value, prefix + (key,))
    return keys


# --- no internal references in anything we publish ---------------------------

def test_no_internal_issue_numbers():
    for path, text in text_files():
        assert not ISSUE_REF.search(text), (
            "%s cites an internal issue number"
            % path.relative_to(ROOT))


def test_no_lab_identity_anywhere():
    for path, text in text_files():
        for needle in (OWNER_HANDLE, LAB_NET):
            assert needle not in text, (
                "%s contains %r" % (path.relative_to(ROOT), needle))


def test_no_edition_wording():
    """Features are described on their own terms, never as an
    edition's parity; the scan skips only this file, whose needle it
    builds itself."""
    here = pathlib.Path(__file__).resolve()
    for path, text in text_files():
        if path.resolve() == here:
            continue
        assert EDITION not in text.lower(), (
            "%s mentions an edition" % path.relative_to(ROOT))


def test_readme_and_docs_name_no_lab_internals():  # verifier: guard-test
    docs = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        for needle in (OWNER_HANDLE, LAB_NET, LAB_AGENT, LAB_REVIEWER):
            assert needle not in text, (
                "%s contains %r" % (doc.relative_to(ROOT), needle))


def test_fixture_listener_names_are_generic():
    text = (ROOT / "tests" / "fixtures"
            / "metrics_15020.txt").read_text(encoding="utf-8")
    assert 'listener="https-wildcard"' in text, (
        "the captured listener label must stay generic")


# --- HACS / marketplace metadata ---------------------------------------------

def test_hacs_json_parses_and_names_the_project():
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs.get("name"), "hacs.json needs a name"
    assert hacs.get("render_readme") is True, (
        "the README is HACS-facing: render it")


def test_manifest_marketplace_fields():
    manifest = load_manifest()
    assert manifest["domain"] == "agentgateway"
    for key in ("version", "documentation", "issue_tracker", "codeowners"):
        assert manifest.get(key), "manifest is missing %s" % key
    assert manifest["issue_tracker"] == (
        manifest["documentation"].rstrip("/") + "/issues"), (
        "issue_tracker must be the repo's /issues URL")
    assert all(owner.startswith("@")
               for owner in manifest["codeowners"])


def test_manifest_keys_in_hassfest_order():
    """hassfest fails the whole validation job on key order alone:
    domain, name, then every remaining key in alphabetical order.
    json.load keeps the file's key order, so this reads exactly what
    hassfest reads."""
    keys = list(load_manifest())
    expected = ["domain", "name"] + sorted(
        key for key in keys if key not in ("domain", "name"))
    assert keys == expected, (
        "manifest keys must be domain, name, then alphabetical: %s"
        % keys)


def test_manifest_version_is_plain_semver():  # verifier: guard-test
    """The release tag is v + this version (docs/development.md); the
    marketplace refuses a manifest whose version does not match the
    tag, so the version must be plain semver on its own."""
    version = load_manifest().get("version") or ""
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), (
        "manifest version %r is not X.Y.Z" % version)


def test_manifest_version_is_0_2_3():
    """The release the HACS review asked for: the manifest version and
    the docs' version/tag example must read 0.2.3 / v0.2.3 together
    (the tag is v + the manifest version; the cross-file agreement is
    pinned by test_manifest_version_matches_docs)."""
    assert load_manifest().get("version") == "0.2.3"
    doc = (ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    assert "0.2.3" in doc, "development.md does not state the version"
    assert "v0.2.3" in doc, "development.md does not state the tag"


def test_manifest_version_matches_docs():
    """Every X.Y.Z version the README or docs state is the release
    version: the tag is v + the manifest version and HACS and the
    marketplace refuse a release whose tag and manifest disagree, so a
    version written into the docs that drifts from the manifest is a
    broken release waiting to happen. Home Assistant minimums are
    two-part (2026.10) and are not release versions, so they are not
    matched by this scan."""
    version = load_manifest().get("version") or ""
    semver = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
    docs = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        for stated in semver.findall(text):
            assert stated == version, (
                "%s states version %s, the manifest says %s"
                % (doc.relative_to(ROOT), stated, version))


def test_manifest_categories_are_documented_values():
    categories = load_manifest().get("categories")
    assert isinstance(categories, list), "categories must be a list"
    assert 1 <= len(categories) <= 3, (
        "the marketplace allows 1-3 categories")
    for category in categories:
        assert category in MARKETPLACE_CATEGORIES, (
            "%r is not a documented marketplace category" % category)


def test_translations_cover_every_strings_key():  # verifier: guard-test
    """Custom integrations are loaded from translations/en.json;
    strings.json stays for hassfest. Every key of one must be in the
    other both ways or the UI shows raw keys."""
    strings = json.loads((COMPONENT / "strings.json").read_text())
    en = json.loads((COMPONENT / "translations" / "en.json").read_text())
    missing = flat_keys(strings) - flat_keys(en)
    assert not missing, "translations/en.json lacks %s" % sorted(missing)
    extra = flat_keys(en) - flat_keys(strings)
    assert not extra, "strings.json lacks %s" % sorted(extra)


def string_values(obj):
    """Every string value in a nested JSON object."""
    if isinstance(obj, dict):
        for value in obj.values():
            yield from string_values(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from string_values(value)
    elif isinstance(obj, str):
        yield obj


def test_strings_selector_is_top_level():
    """hassfest reads selector translations from the TOP level of
    strings.json; a "selector" block nested under config or options
    is invisible to HA, and the fields render with no labels. And no
    flow text carries a URL: HA shows descriptions as-is, so the
    example URLs live in the docs and reach the UI through
    description placeholders instead."""
    for name in ("strings.json",
                 "translations/en.json"):
        doc = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        nested = sorted(p for p in flat_keys(doc)
                        if p[-1] == "selector" and len(p) > 1)
        assert not nested, (
            "%s nests selectors under %s: they belong at the top level"
            % (name, nested))
        urls = sorted(v for v in string_values(doc)
                      if "http://" in v or "https://" in v)
        assert not urls, (
            "%s puts a URL in flow text (%s): use the docs and "
            "description placeholders" % (name, urls))


def test_no_urls_or_html_in_strings():  # verifier: guard-test
    """hassfest's translation check rejects a string that reads as
    HTML — an example host written as <host> is a tag to it — and a
    URL in flow text is rejected the same way: HA shows descriptions
    as-is. Examples reach the UI through description placeholders
    ({example_base}, {mode_help}) instead. Check every string value
    of both files, which must stay identical."""
    html = re.compile(r"<[^>]*>")
    docs = {name: json.loads((COMPONENT / name).read_text(encoding="utf-8"))
            for name in ("strings.json", "translations/en.json")}
    for name, doc in docs.items():
        for value in string_values(doc):
            assert not html.search(value), (
                "%s has HTML-ish text %r: no <...> in strings"
                % (name, value))
            assert "http://" not in value and "https://" not in value, (
                "%s has a URL in flow text %r: use the docs and "
                "description placeholders" % (name, value))
    assert docs["strings.json"] == docs["translations/en.json"], (
        "strings.json and translations/en.json must stay identical")


def test_brand_icons_are_pngs():  # verifier: guard-test
    """HA 2026.x serves brand/icon.png and brand/icon@2x.png from the
    integration folder; both must exist and be real PNGs."""
    for name in ("icon.png", "icon@2x.png"):
        data = (COMPONENT / "brand" / name).read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n"), (
            "brand/%s must be a real PNG" % name)


def test_license_is_apache_2():  # verifier: guard-test
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0" in text, (
        "the repo is Apache-2.0 licensed; keep the license file real")


# --- README and docs shape ----------------------------------------------------

def test_readme_is_short_and_links_what_exists():  # verifier: guard-test
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    lines = readme.splitlines()
    assert len(lines) < 60, "README is %d lines, keep it under 60" % len(lines)
    for image in ("docs/images/logo.png", "docs/images/dashboard-dark.png"):
        assert image in readme, "README must reference %s" % image
        assert (ROOT / image).is_file(), "%s does not exist" % image
    for doc in ("docs/installation.md", "docs/configuration.md",
                "docs/sensors.md", "docs/development.md"):
        assert doc in readme, "README must link %s" % doc
        assert (ROOT / doc).is_file(), "%s does not exist" % doc


def test_configuration_doc_has_the_per_caller_section():  # verifier: guard-test
    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    assert "Per-caller breakdown (optional)" in text, (
        "the per-caller breakdown section is what makes the breakdown "
        "label usable: keep the heading")
    assert "apiKey.agent" in text, (
        "the section must show the API-key metadata expression")
    assert "unknown" in text, (
        "the section must say calls without the metadata group "
        "under unknown")
