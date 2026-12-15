<p align="center">
  <img src="docs/images/logo.png" alt="agentgateway logo" width="96">
</p>

<h1 align="center">Agentgateway for Home Assistant</h1>

<p align="center">
  Talk to your LLMs through <a href="https://agentgateway.dev">agentgateway</a>, and watch its traffic, from Home Assistant.
</p>

<p align="center">
  <a href="https://hacs.xyz"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.10%2B-18BCF2.svg" alt="Home Assistant 2026.10+">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/coryjett/ha-agentgateway" alt="License"></a>
</p>

A Home Assistant integration for the open-source agentgateway. It adds an Assist
conversation agent backed by any model your gateway serves, and sensors built from
the gateway's own Prometheus metrics. No extra services are needed.

<p align="center">
  <img src="docs/images/dashboard-dark.png" alt="Example dashboard built from the integration's sensors (sample data)" width="100%">
</p>

## Features

- **Assist agent**: chat and voice through any OpenAI-compatible agentgateway route, with Home Assistant tools and streamed replies
- **Traffic sensors**: requests, errors, tokens and latency (time to first token, per output token, per request)
- **Breakdowns**: by route, model, gateway, error reason and MCP tool
- **Per-caller view (optional)**: group tokens and requests by any metric label, such as an API key's caller
- **Two metric sources**: read the gateway pods directly or a Prometheus that already scrapes them
- **Cost and p95**: total and per-model spend when the gateway reports cost, per-route p95 latency (clamped to the histogram's top bucket)
- **Config inventory (optional)**: binds, routes, policies, backends, models and a config-synced sensor from the gateway's admin API; standalone or Kubernetes deployments

## Dashboard

An example dashboard ships with the integration: paste
[examples/dashboard-gateway.yaml](examples/dashboard-gateway.yaml) into a
dashboard's raw configuration editor. It is built from core cards only;
mushroom cards work just as well if you prefer them.

## Install

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=coryjett&repository=ha-agentgateway&category=integration)

1. In HACS, add `https://github.com/coryjett/ha-agentgateway` as a custom repository (category **Integration**) and download it.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Agentgateway**, or use this button:

   [![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=agentgateway)

## Documentation

- [Installation](docs/installation.md)
- [Configuration](docs/configuration.md)
- [Sensors](docs/sensors.md)
- [Development](docs/development.md)

## License

[Apache 2.0](LICENSE)
