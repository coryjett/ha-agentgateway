# Development

```
custom_components/agentgateway/   the integration (everything Home Assistant loads)
  agw_client.py                   core client: chat + metrics, no homeassistant imports
  config_flow.py, sensor.py, ...  thin Home Assistant glue
agw_client.py                     test loader: imports the package copy so tests can `import agw_client`
fixtures/                         recorded metrics text and Prometheus answers
test_*.py                         pytest suite, all HTTP stubbed
```

## Running the tests

```bash
pip install -r requirements.txt
pytest
```

The suite needs no Home Assistant install and no network. The Home Assistant glue is compile-
and structure-checked; everything that can run without Home Assistant is tested against
`agw_client`.

## Releases

The `version` in `custom_components/agentgateway/manifest.json` matches the release tag.
