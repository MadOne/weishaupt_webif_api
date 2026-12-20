# Changelog

All notable changes to `weishaupt-webif-api` are documented in this file.

## [0.2.0] - 2026-12-20

### Added
- **Opt-in normalized mode (`normalized: bool = False`)**: Keeps `WebifConnection` 100% backward-compatible with `0.1.4` by default (German category/key names and `"--"` preserved) while allowing callers to opt into normalized English category/key names and `None` for missing values via `normalized=True` (and `--normalized` in the CLI).
- **Heating circuit alias fallback**: Explicitly requesting `"Heizkreis"` (or `"heating_circuit"`) automatically falls back to `"Heizkreis1"`'s discovered stack code on multi-circuit devices.
- **Public discovery API**: Added `discover(force: bool = False)` and `update_all(..., force_rediscover=True)` to discover and persist stack codes once in `lwp_state.json`.
- **Optional request stacking**: Reintroduced multi-category stacking via `stack_requests=True` / `update_all(..., stack=True)` while isolating the larger heat-pump section.
- **Per-update HTTP wire request budget**: Added `max_requests_per_update: int | None = 7` (with `requests_sent` tracking) enforced via an `httpx` request hook covering login, redirects, and retries.
- **Non-blocking cooldown mode**: Added `wait_on_cooldown: bool = True`, `CooldownActiveError` (with `retry_after`), and `request_delay`, `cooldown_delay`, and `cooldown_remaining` properties.
- **Public exports & typing**: Exported `WEBIF_CATEGORY_MAP`, `WEBIF_KEY_MAP`, `normalize_webif_category`, `denormalize_webif_category`, `normalize_webif_key`, `CommunicationStats`, and `CooldownActiveError`; packaged `py.typed` and attached `logging.NullHandler()`.

### Changed
- **Fresh-only return values & defensive copies**: `update_all()` and `update_all_mock()` now return shallow copies of only the categories fetched in the current cycle, evicting failed requested categories from cache and raising `McuResourceError` when discovery or all requested categories fail.
- **Serialized updates**: Added `self._update_lock` around `update_all()` and `discover()` with unified error cleanup.
- **CLI improvements**: Added `--ip`/`--user`/`--password`, `--normalized`, `--rediscover`, and `--stack-requests` flags, automatic `--path` creation, clean log-handler teardown, and `"mock"` credential defaults in `--mock` mode.
- **Python 3.14 & packaging**: Targets Python 3.14+, strict `mypy`, full `ruff` compliance, `setuptools>=77.0.3`, and 100% test coverage with a 95% minimum coverage gate.

### Fixed
- Fixed double-normalization of already-normalized categories in `update_all()`.
- Fixed `"Heizukreis1"` typo in `EXPECTED_COUNTS` and added `Heizkreis2`–`Heizkreis5` mappings.
- Replaced substring unit stripping with a numeric-prefix suffix regex so German text values containing `" K"` or `" h"` are never corrupted.
- Reintroduced cooldown penalties on incomplete WebIF pages (`< 3` columns or `0` parsed values) and invalidated stale tokens/stack codes after repeated integrity failures.
- Hardened cookie jar loading (`LoadError`/`OSError` recovery), cookie file permissions (`0o600` on POSIX), atomic `lwp_state.json` writes, transport/timeout error handling (`httpx.TimeoutException`, `httpx.HTTPError`), login retry handling, HTML parsing (`response.content` + `urlparse`/`parse_qs`), and host/URL normalization in `__init__`.
