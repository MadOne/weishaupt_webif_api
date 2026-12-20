"""Tests for the Weishaupt WebIF API CLI."""

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest

from weishaupt_webif_api import WebifConnection
from weishaupt_webif_api.__main__ import _main, _parse_args, main

if TYPE_CHECKING:
    from pathlib import Path


def test_parse_args_mock_defaults_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """When --mock is set, missing credentials default to 'mock'."""
    monkeypatch.delenv("WEISHAUPT_IP", raising=False)
    monkeypatch.delenv("WEISHAUPT_USER", raising=False)
    monkeypatch.delenv("WEISHAUPT_PASSWORD", raising=False)

    args = _parse_args(["--mock", "--stack-requests", "--normalized"])

    assert args.mock is True
    assert args.stack_requests is True
    assert args.normalized is True
    assert args.ip == "mock"
    assert args.user == "mock"
    assert args.password == "mock"  # noqa: S105

    default_args = _parse_args(["--mock"])
    assert default_args.normalized is False


def test_parse_args_positional_and_flags_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Support positional args, optional flags, and mixed env vars."""
    monkeypatch.delenv("WEISHAUPT_IP", raising=False)
    monkeypatch.delenv("WEISHAUPT_USER", raising=False)
    monkeypatch.delenv("WEISHAUPT_PASSWORD", raising=False)

    positional = _parse_args(["10.0.0.1", "admin", "secret"])
    assert (positional.ip, positional.user, positional.password) == (
        "10.0.0.1",
        "admin",
        "secret",
    )

    monkeypatch.setenv("WEISHAUPT_PASSWORD", "env-secret")
    mixed = _parse_args(["--ip", "10.0.0.2", "--user", "operator"])
    assert (mixed.ip, mixed.user, mixed.password) == (
        "10.0.0.2",
        "operator",
        "env-secret",
    )


def test_parse_args_requires_credentials_without_mock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject missing credentials when --mock is not enabled."""
    monkeypatch.delenv("WEISHAUPT_IP", raising=False)
    monkeypatch.delenv("WEISHAUPT_USER", raising=False)
    monkeypatch.delenv("WEISHAUPT_PASSWORD", raising=False)

    with pytest.raises(SystemExit):
        _parse_args(["--ip", "10.0.0.1"])


@pytest.mark.asyncio
async def test_cli_creates_storage_dir_and_cleans_up_handlers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_main creates missing --path directory and removes/closes log handlers."""
    nested_dir = tmp_path / "nested" / "logs"

    async def stop_after_first_poll(_seconds: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_first_poll)

    logger = logging.getLogger("weishaupt_webif_api")
    handlers_before = list(logger.handlers)

    args = _parse_args(["--mock", "--path", str(nested_dir), "--interval", "1"])
    await _main(args)
    await _main(args)

    assert await asyncio.to_thread(nested_dir.is_dir)
    assert await asyncio.to_thread((nested_dir / "weishaupt_webif_api.log").is_file)
    assert logger.handlers == handlers_before


@pytest.mark.asyncio
async def test_cli_live_mode_error_retry_and_critical_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise live update_all, inner retry on failure, and outer critical handler."""
    calls: list[bool] = []

    async def fake_update_all(
        _self: WebifConnection,
        *,
        force_rediscover: bool = False,
    ) -> dict[str, dict[str, str]]:
        calls.append(force_rediscover)
        if len(calls) == 1:
            return {"statistics": {"electrical_energy_day": "1.0"}}
        msg = "transient failure"
        raise RuntimeError(msg)

    sleep_calls = 0

    async def fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:  # noqa: PLR2004
            msg = "fatal sleep failure"
            raise RuntimeError(msg)

    monkeypatch.setattr(WebifConnection, "update_all", fake_update_all)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    args = _parse_args(
        [
            "10.0.0.1",
            "admin",
            "secret",
            "--path",
            str(tmp_path),
            "--interval",
            "1",
            "--retry-interval",
            "1",
            "--rediscover",
        ],
    )
    await _main(args)

    assert calls == [True, False]
    assert sleep_calls == 2  # noqa: PLR2004


def test_cli_main_entrypoint_invokes_async_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() parses argv and runs _main() suppressing KeyboardInterrupt."""
    called = False

    async def fake_main(_args: object) -> None:
        nonlocal called
        called = True
        raise KeyboardInterrupt

    monkeypatch.setattr("weishaupt_webif_api.__main__._main", fake_main)

    main(["--mock", "--path", str(tmp_path)])

    assert called is True
