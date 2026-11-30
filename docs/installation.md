# Installation

## Requirements

- Home Assistant 2026.10 or newer.
- An [agentgateway](https://agentgateway.dev) with an OpenAI-compatible LLM route (for the Assist agent).
- For the sensors, either of:
  - the gateway's metrics endpoint (`http://<gateway>:15020/metrics`) reachable from Home Assistant, or
  - a Prometheus server that already scrapes the gateway.

There are no Python requirements to install: the integration uses only what ships with Home Assistant.

## HACS (recommended)

1. Open **HACS → ⋮ → Custom repositories**.
2. Add `https://github.com/coryjett/ha-agentgateway` with category **Integration**.
3. Find **Agentgateway** in HACS and select **Download**.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration → Agentgateway** and follow [Configuration](configuration.md).

## Manual

1. Download the latest release, or clone this repository.
2. Copy `custom_components/agentgateway/` into `<config>/custom_components/agentgateway/`.
3. Restart Home Assistant and add the integration as above.

## Upgrading

Update through HACS, or replace the `custom_components/agentgateway/` folder, then restart Home Assistant.
Your settings are kept.
