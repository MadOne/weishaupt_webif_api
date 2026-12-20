# Weishaupt WebIF API

A Python library for interacting asynchronously with the Weishaupt heating system web interface (WebIF). This library allows you to programmatically retrieve telemetry data and system statistics.

## Features

- **Asynchronous Design**: Built on `httpx` and `asyncio` for non-blocking I/O.
- **Selective Updates**: Fetch only the categories you need (e.g., `"Statistik"`, `"Heizkreis"` in legacy mode, or `"statistics"`, `"heating_circuit1"` with `normalized=True`) to minimize load on the device's MCU.
- **Persistence**: Automatically manages session cookies and internal state (cooldowns, discovered token, and stack codes) across restarts using atomic local storage.
- **Rate-Limited Polling, Optional Stacking & Auto-Discovery**: Automatically discovers the device-specific token and per-category stack codes at runtime, serializes HTTP requests with configurable breather and cooldown delays, and supports optional multi-category request stacking (`stack_requests=True` / `stack=True`) on compatible firmware.
- **Robust Error Handling**: Detects session expiration, login redirections, timeouts, and MCU resource errors.
- **Mock Mode**: Access real-world sample data without polling the device—perfect for developing Home Assistant integrations.
- **CLI Monitor**: A built-in command-line tool to monitor your heat pump telemetry in real-time.

## Installation

```bash
pip install weishaupt-webif-api
```

For local development:

```bash
pip install -e ".[test]"
```

## Quick Start

By default (`normalized=False`), `WebifConnection` stays **100% backward-compatible with `0.1.4`** using raw German WebIF category/key names and preserving `"--"`. Pass `normalized=True` to opt into normalized English category/key names and `None` for missing (`"--"`) values.

```python
import asyncio
from weishaupt_webif_api import WebifConnection


async def main() -> None:
    # Legacy 0.1.4-compatible mode (default: normalized=False)
    async with WebifConnection(
        ip="10.10.1.225", user="user", password="pass", storage_path="./data"
    ) as api:
        data = await api.update_all(["Statistik", "Heizkreis"])
        mock_data = await api.update_all_mock(["Statistik", "Waermepumpe"])

    # Recommended normalized English mode (opt-in: normalized=True)
    async with WebifConnection(
        ip="10.10.1.225",
        user="user",
        password="pass",
        storage_path="./data",
        normalized=True,
    ) as api:
        # Fetch specific normalized categories (or omit to poll all discovered categories)
        data = await api.update_all(["statistics", "heating_circuit1"])

        # Fetch mock data for development purposes. This is not real data and won't change!
        mock_data = await api.update_all_mock(["statistics", "heating_circuit1"])

        for category, values in data.items():
            print(f"--- {category} ---")
            for key, value in values.items():
                print(f"{key}: {value}")


if __name__ == "__main__":
    asyncio.run(main())
```

## Modes, Categories & Data Access

| Mode | Categories | Parameter keys | Missing (`"--"`) |
| --- | --- | --- | --- |
| `normalized=False` (default, `0.1.4`-compatible) | `Heizkreis`, `Heizkreis1`–`Heizkreis5`, `Waermepumpe`, `2WEZ`, `Statistik` | Raw German WebIF labels | `"--"` |
| `normalized=True` (recommended for new integrations) | `heating_circuit`, `heating_circuit1`–`heating_circuit5`, `heat_pump`, `electric_heater`, `statistics` | Normalized English keys | `None` |

When `update_all()` is called with `categories=None`, only the categories discovered on the device are polled. If `"Heizkreis"` (or `"heating_circuit"`) is explicitly requested on a multi-circuit device that exposes `"Heizkreis1"`, the client falls back to `"Heizkreis1"`'s stack code automatically.

Cached values can be looked up directly via `get_value()` using the active mode's naming:

```python
# normalized=False (default)
await api.update_all(["Waermepumpe"])
flow_temp = api.get_value("Waermepumpe", "Vorlauftemperatur")

# normalized=True
await api.update_all(["heat_pump"])
flow_temp = api.get_value("heat_pump", "flow_temperature")
```

> **Home Assistant integrations:** Pin an exact release version in `manifest.json` (for example, `"requirements": ["weishaupt-webif-api==0.2.0"]`) and pass `normalized=True` when adopting normalized output.

## CLI Usage

Run the built-in monitor using positional arguments, optional flags (`--ip`, `--user`, `--password`), or environment variables (`WEISHAUPT_IP`, `WEISHAUPT_USER`, `WEISHAUPT_PASSWORD`):

```bash
# Positional credentials
weishaupt-api 10.10.1.225 user pass --interval 300 --path ./data

# Flags mixed with environment variables
export WEISHAUPT_PASSWORD="pass"
weishaupt-api --ip 10.10.1.225 --user user --interval 60 --path ./data

# Mock mode (no credentials or device required)
weishaupt-api --mock --interval 10 --path ./data
```

Common options:

- `--mock`: Poll static sample data without connecting to a device (omitted credentials default to `"mock"`).
- `--normalized`: Enable normalized English category/key names and `None` for missing values (defaults to legacy `0.1.4` German names).
- `--interval`: Polling interval in seconds (default: `300`).
- `--path`: Directory for `lwp_cookies.txt`, `lwp_state.json`, and `weishaupt_webif_api.log` (created automatically if missing).
- `--ip`, `--user`, `--password`: Optional credential flags (take precedence over positional arguments and `WEISHAUPT_IP` / `WEISHAUPT_USER` / `WEISHAUPT_PASSWORD`).

## Configuration & State

The library creates several files in `storage_path` to maintain state:

- `lwp_cookies.txt`: Stores session cookies to avoid redundant logins.
- `lwp_state.json`: Stores internal metadata, including cooldown timers, the autodetected token, and discovered stack codes.
- `weishaupt_webif_api.log`: Contains diagnostic logs for troubleshooting (created by the CLI).

These files are excluded from version control by default via `.gitignore`.

## Development

### Running Tests

The project uses `pytest` with `pytest-asyncio`, `pytest-cov`, and `respx` for mocking API responses (requiring Python 3.14+).

```bash
pytest
ruff check .
ruff format --check .
mypy src tests
```

Tests utilize HTML fixtures located in `tests/fixtures/` to simulate real device responses without requiring access to physical hardware.

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Disclaimer

*This project is not affiliated with or endorsed by Weishaupt. Use it at your own risk. Frequent polling can put significant stress on the device's web interface.*
