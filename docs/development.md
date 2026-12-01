# Development

```
custom_components/agentgateway/   the integration (everything Home Assistant loads)
  agw_client.py                   core client: chat + metrics, no homeassistant imports
  config_flow.py, sensor.py, ...  thin Home Assistant glue
tests/
  agw_client.py                   test loader: imports the package copy so tests can `import agw_client`
  fixtures/                       recorded metrics text and Prometheus answers
  test_*.py                       pytest suite, all HTTP stubbed
hacs.json                         HACS / Home Assistant Marketplace metadata
examples/dashboard-gateway.yaml   example Lovelace dashboard, checked by
                                  tests/test_example_dashboard.py
```

## Running the tests

```bash
pip install -r tests/requirements.txt
pytest
```

The suite needs no Home Assistant install and no network. The Home Assistant glue is compile-
and structure-checked; everything that can run without Home Assistant is tested against
`agw_client`.

## Releases

The `version` in `custom_components/agentgateway/manifest.json` is the
release version, and the release tag is `v` followed by it: version
`0.1.0` is tagged `v0.1.0`. HACS and the Home Assistant Marketplace
read both, so they must agree; bump the manifest and tag the same
commit.
