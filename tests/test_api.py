"""Tests for the Weishaupt WebIF API module."""

import asyncio
import importlib
import importlib.metadata
import json
import logging
import os
import re
import stat
import time
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from bs4 import BeautifulSoup

import weishaupt_webif_api._version as version_mod
from weishaupt_webif_api import (
    WEBIF_CATEGORY_MAP,
    WEBIF_KEY_MAP,
    ColoredFormatter,
    ConnectionTimeoutError,
    CooldownActiveError,
    McuResourceError,
    SessionExpiredError,
    WebifConnection,
    WeishauptWebifError,
    __version__,
    denormalize_webif_category,
    normalize_webif_category,
    normalize_webif_key,
)
from weishaupt_webif_api.api import MAX_CONSECUTIVE_INTEGRITY_FAILURES
from weishaupt_webif_api.const import (
    EXPECTED_COUNTS,
    INFO_HEADER,
    NAV_LABEL_TO_CATEGORY,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_STACK_ID = "F9AF"
_INFO_HEADER = INFO_HEADER.format(token=_STACK_ID)
_HK1_CODE = f"0C000C1900000000000000{_STACK_ID}020003000401"
_WP_CODE = f"0C000C2200000000000000{_STACK_ID}020003000401"
_WEZ_CODE = f"0C000C2300000000000000{_STACK_ID}020003000401"
_STAT_CODE = f"0C000C2700000000000000{_STACK_ID}020003000401"
_OVERVIEW_HTML = (
    f'<html><a href="/settings_export.html?stack={_INFO_HEADER}">Info</a></html>'
)
_DISCOVERY_HTML = (
    "<html>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_HK1_CODE}">'
    "<h5>Heizkreis 1</h5></a>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_WP_CODE}">'
    "<h5>Wärmepumpe</h5></a>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_WEZ_CODE}">'
    "<h5>2. WEZ</h5></a>"
    f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}">'
    "<h5>Statistik</h5></a>"
    "</html>"
)


def test_const_heating_circuit_mappings() -> None:
    """Verify EXPECTED_COUNTS and NAV_LABEL_TO_CATEGORY include HK1..HK5."""
    assert "Heizukreis1" not in EXPECTED_COUNTS
    for idx in range(1, 6):
        assert EXPECTED_COUNTS[f"Heizkreis{idx}"] == 6  # noqa: PLR2004
        assert NAV_LABEL_TO_CATEGORY[f"Heizkreis {idx}"] == f"Heizkreis{idx}"


@pytest.mark.asyncio
async def test_public_exports_and_version_sync(api: WebifConnection) -> None:
    """Top-level exports and User-Agent stay synchronized with package version."""
    assert __version__ == "0.1.5"
    user_agent = api._headers["User-Agent"]  # noqa: SLF001
    assert user_agent == f"Mozilla/5.0 Weishaupt-Webif-API/{__version__}"
    assert normalize_webif_category("Statistik") == "statistics"
    assert denormalize_webif_category("statistics") == "Statistik"
    assert normalize_webif_key("Vorlauftemperatur") == "flow_temperature"
    assert "Statistik" in WEBIF_CATEGORY_MAP
    assert "Vorlauftemperatur" in WEBIF_KEY_MAP


@pytest.mark.asyncio
async def test_update_selective_success(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Test autodetect, discovery, and selective polling of a normalized category."""
    mock_html = load_fixture("info_statistik.html")

    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text=_DISCOVERY_HTML),
        )
        route = respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=mock_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        data = await normalized_api.update_all(["statistics"])

        assert route.called
        assert set(data) == {"statistics"}
        assert len(data["statistics"]) == 12  # noqa: PLR2004
        assert normalized_api.get_value("statistics", "electrical_energy_day") == (
            "0.423"
        )
        assert "heat_pump" not in data


@pytest.mark.asyncio
async def test_update_all_none_polls_only_discovered_categories(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """When categories is None, poll only discovered categories and never ',None'."""
    hk1_html = load_fixture("info_hk1.html")
    wp_html = load_fixture("info_wp.html")
    wez_html = load_fixture("info_2wez.html")
    stat_html = load_fixture("info_statistik.html")

    async with respx.mock as router:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text=_DISCOVERY_HTML),
        )
        hk1_route = respx.get(url__regex=re.compile(r".*0C000C19.*")).mock(
            return_value=httpx.Response(200, text=hk1_html),
        )
        wp_route = respx.get(url__regex=re.compile(r".*0C000C22.*")).mock(
            return_value=httpx.Response(200, text=wp_html),
        )
        wez_route = respx.get(url__regex=re.compile(r".*0C000C23.*")).mock(
            return_value=httpx.Response(200, text=wez_html),
        )
        stat_route = respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=stat_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        data = await normalized_api.update_all()

        assert hk1_route.call_count == 1
        assert wp_route.call_count == 1
        assert wez_route.call_count == 1
        assert stat_route.call_count == 1
        assert set(data) == {
            "heating_circuit1",
            "heat_pump",
            "electric_heater",
            "statistics",
        }
        assert all(",None" not in str(call.request.url) for call in router.calls)


@pytest.mark.asyncio
async def test_update_all_fails_when_token_autodetect_fails(
    normalized_api: WebifConnection,
) -> None:
    """Raise McuResourceError when token autodetection finds no token."""
    async with respx.mock:
        overview_route = respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text="<html>no links</html>"),
        )

        with pytest.raises(McuResourceError, match="autodetect"):
            await normalized_api.update_all(["statistics"])

        assert overview_route.call_count == 1
        assert normalized_api._token is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_update_all_clears_token_when_stack_discovery_empty(
    normalized_api: WebifConnection,
    tmp_path: Path,
) -> None:
    """Clear token, persist state, and raise McuResourceError if discovery is empty."""
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text="<html>no menu</html>"),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        with pytest.raises(McuResourceError, match="stack codes"):
            await normalized_api.update_all(["statistics"])

    assert normalized_api._token is None  # noqa: SLF001
    assert normalized_api._stack_codes == {}  # noqa: SLF001
    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] is None
    assert saved["stack_codes"] == {}


@pytest.mark.asyncio
async def test_fetch_category_data_skips_http_when_code_missing(
    normalized_api: WebifConnection,
) -> None:
    """Return None without issuing an HTTP request when stack code is missing."""
    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

    async with respx.mock(assert_all_called=False) as router:
        result = await normalized_api._fetch_category_data("heat_pump", _INFO_HEADER)  # noqa: SLF001

        assert result is None
        assert len(router.calls) == 0


@pytest.mark.asyncio
async def test_partial_and_total_failure_do_not_mask_with_stale_data(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Drop stale failed keys on partial failure and raise on total failure."""
    wp_html = load_fixture("info_wp.html")
    stat_html = load_fixture("info_statistik.html")
    incomplete_html = '<html><div class="col-3"></div></html>'

    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {  # noqa: SLF001
        "Waermepumpe": _WP_CODE,
        "Statistik": _STAT_CODE,
    }

    async with respx.mock:
        wp_route = respx.get(url__regex=re.compile(r".*0C000C22.*")).mock(
            side_effect=[
                httpx.Response(200, text=wp_html),
                httpx.Response(200, text=incomplete_html),
                httpx.Response(200, text=incomplete_html),
            ],
        )
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            side_effect=[
                httpx.Response(200, text=stat_html),
                httpx.Response(200, text=stat_html),
                httpx.Response(200, text=incomplete_html),
            ],
        )

        first = await normalized_api.update_all(["heat_pump", "statistics"])
        assert set(first) == {"heat_pump", "statistics"}
        assert normalized_api.get_value("heat_pump", "flow_temperature") is not None

        second = await normalized_api.update_all(["heat_pump", "statistics"])
        assert set(second) == {"statistics"}
        assert normalized_api.get_value("heat_pump", "flow_temperature") is None
        assert (
            normalized_api.get_value("statistics", "electrical_energy_day") is not None
        )

        with pytest.raises(McuResourceError, match="All requested WebIF categories"):
            await normalized_api.update_all(["heat_pump", "statistics"])

        assert wp_route.call_count == 3  # noqa: PLR2004
        assert normalized_api._token is None  # noqa: SLF001
        assert normalized_api._stack_codes == {}  # noqa: SLF001


@pytest.mark.asyncio
async def test_consecutive_single_category_integrity_failures_invalidate_discovery(
    normalized_api: WebifConnection,
    tmp_path: Path,
) -> None:
    """Repeated single-category integrity failures invalidate token and stack codes."""
    empty_values_html = "<html>" + '<div class="col-3"></div>' * 3 + "</html>"

    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {  # noqa: SLF001
        "Statistik": _STAT_CODE,
    }

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=empty_values_html),
        )

        for attempt in range(1, MAX_CONSECUTIVE_INTEGRITY_FAILURES):
            with pytest.raises(McuResourceError):
                await normalized_api.update_all(["statistics"])
            assert normalized_api._token == _STACK_ID  # noqa: SLF001
            assert normalized_api._consecutive_integrity_failures == attempt  # noqa: SLF001

        with pytest.raises(McuResourceError):
            await normalized_api.update_all(["statistics"])

    assert normalized_api._token is None  # noqa: SLF001
    assert normalized_api._stack_codes == {}  # noqa: SLF001
    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] is None
    assert saved["stack_codes"] == {}


@pytest.mark.asyncio
async def test_persistence_logic(tmp_path: Path) -> None:
    """Verify cooldown_until, token, and stack_codes persist to disk cleanly."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
    ) as conn_writer:
        conn_writer._cooldown_until = time.monotonic() + 300.0  # noqa: SLF001
        conn_writer._token = _STACK_ID  # noqa: SLF001
        conn_writer._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001
        await conn_writer._save_state()  # noqa: SLF001

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
    ) as conn_reader:
        assert conn_reader._cooldown_until > time.monotonic() + 298.0  # noqa: SLF001
        assert conn_reader._cooldown_until <= time.monotonic() + 300.0  # noqa: SLF001
        assert conn_reader._token == _STACK_ID  # noqa: SLF001
        assert conn_reader._stack_codes == {"Statistik": _STAT_CODE}  # noqa: SLF001

    assert (tmp_path / "lwp_state.json").exists()


@pytest.mark.asyncio
async def test_login_redirection_recovers_on_retry(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Successful re-authentication followed by valid HTML returns parsed data."""
    stat_html = load_fixture("info_statistik.html")
    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            side_effect=[
                httpx.Response(303, headers={"Location": "/login.html"}),
                httpx.Response(200, text=stat_html),
            ],
        )
        respx.get("http://10.10.1.225/login.html").mock(
            return_value=httpx.Response(200, text='<html>name="pass"</html>'),
        )
        login_post = respx.post("http://10.10.1.225/login.html").mock(
            return_value=httpx.Response(303, headers={"Location": "/home.html"}),
        )
        respx.get("http://10.10.1.225/home.html").mock(
            return_value=httpx.Response(200),
        )

        data = await normalized_api.update_all(["statistics"])

        assert login_post.called
        assert "statistics" in data
        assert data["statistics"]["electrical_energy_day"] == "0.423"


@pytest.mark.asyncio
async def test_login_redirection_repeated_raises_session_expired(
    normalized_api: WebifConnection,
) -> None:
    """Raise SessionExpiredError when retry after login is still unauthenticated."""
    async with respx.mock:
        respx.get(url__regex=re.compile(r".*settings_export.html.*")).mock(
            return_value=httpx.Response(303, headers={"Location": "/login.html"}),
        )
        respx.get(url__regex=re.compile(r".*login.html.*")).mock(
            return_value=httpx.Response(200, text='<html>name="pass"</html>'),
        )
        login_post = respx.post(url__regex=re.compile(r".*login.html.*")).mock(
            return_value=httpx.Response(303, headers={"Location": "/home.html"}),
        )
        respx.get(url__regex=re.compile(r".*home.html.*")).mock(
            return_value=httpx.Response(200),
        )

        with pytest.raises(SessionExpiredError, match="after retry"):
            await normalized_api.update_all(["heating_circuit1"])

        assert login_post.called
        login_headers = login_post.calls[0].request.headers
        assert login_headers["origin"] == "http://10.10.1.225"
        assert login_headers["referer"] == "http://10.10.1.225/login.html"


@pytest.mark.parametrize(
    ("redirect_path", "expected_exc", "match"),
    [
        ("/login.html?wrongpassword=1", WeishauptWebifError, "Invalid credentials"),
        ("/login.html?nocon=1", McuResourceError, "MCU database"),
    ],
)
@pytest.mark.asyncio
async def test_login_error_redirects(
    api: WebifConnection,
    redirect_path: str,
    expected_exc: type[WeishauptWebifError],
    match: str,
) -> None:
    """Verify wrongpassword and nocon login redirects raise expected domain errors."""
    async with respx.mock:
        respx.post("http://10.10.1.225/login.html").mock(
            return_value=httpx.Response(303, headers={"Location": redirect_path}),
        )
        respx.get(f"http://10.10.1.225{redirect_path}").mock(
            return_value=httpx.Response(200, text="<html>error</html>"),
        )

        with pytest.raises(expected_exc, match=match):
            await api._login()  # noqa: SLF001


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectTimeout("connect timed out"),
        httpx.ReadTimeout("read timed out"),
    ],
)
@pytest.mark.asyncio
async def test_request_timeouts_activate_cooldown_and_increment_stats(
    tmp_path: Path,
    exc: httpx.TimeoutException,
) -> None:
    """ConnectTimeout and ReadTimeout raise ConnectionTimeoutError with cooldown."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=30.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

        async with respx.mock:
            respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(side_effect=exc)

            with pytest.raises(ConnectionTimeoutError):
                await conn.update_all(["statistics"])

        assert conn.stats["timeouts"] == 1
        assert conn._cooldown_until > time.monotonic()  # noqa: SLF001


@pytest.mark.asyncio
async def test_retry_after_login_maps_timeout_to_domain_error(
    tmp_path: Path,
) -> None:
    """Retry after re-authentication uses the same timeout and cooldown handling."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=30.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        async with respx.mock:
            respx.get("http://10.10.1.225/settings_export.html").mock(
                side_effect=[
                    httpx.Response(303, headers={"Location": "/login.html"}),
                    httpx.ReadTimeout("retry timed out"),
                ],
            )
            respx.get("http://10.10.1.225/login.html").mock(
                return_value=httpx.Response(200, text='<html>name="pass"</html>'),
            )
            respx.post("http://10.10.1.225/login.html").mock(
                return_value=httpx.Response(303, headers={"Location": "/home.html"}),
            )
            respx.get("http://10.10.1.225/home.html").mock(
                return_value=httpx.Response(200),
            )

            with pytest.raises(ConnectionTimeoutError):
                await conn.update_all(["statistics"])

        assert conn.stats["timeouts"] == 1
        assert conn._cooldown_until > time.monotonic()  # noqa: SLF001


@pytest.mark.asyncio
async def test_login_timeout_and_connect_error_set_cooldown(
    tmp_path: Path,
) -> None:
    """Login TimeoutException and ConnectError update cooldown and persist state."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=25.0,
        storage_path=tmp_path,
    ) as timeout_conn:
        async with respx.mock:
            respx.post("http://10.10.1.225/login.html").mock(
                side_effect=httpx.ReadTimeout("login timeout"),
            )
            with pytest.raises(ConnectionTimeoutError):
                await timeout_conn._login()  # noqa: SLF001

        assert timeout_conn.stats["timeouts"] == 1
        assert timeout_conn._cooldown_until > time.monotonic()  # noqa: SLF001
        saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
        assert saved["cooldown_expiry"] > time.time()

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=25.0,
        storage_path=tmp_path,
    ) as connect_conn:
        async with respx.mock:
            respx.post("http://10.10.1.225/login.html").mock(
                side_effect=httpx.ConnectError("refused"),
            )
            with pytest.raises(WeishauptWebifError, match="Connection error"):
                await connect_conn._login()  # noqa: SLF001

        assert connect_conn._cooldown_until > time.monotonic()  # noqa: SLF001


@pytest.mark.asyncio
async def test_get_headers_and_initial_request_no_breather_delay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET requests omit POST-only headers and the first request skips breather wait."""
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=10.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
    ) as conn:
        assert conn._last_request_time is None  # noqa: SLF001
        assert "Content-Type" not in conn._headers  # noqa: SLF001
        assert "Origin" not in conn._headers  # noqa: SLF001
        assert "Referer" not in conn._headers  # noqa: SLF001

        async with respx.mock:
            route = respx.get("http://10.10.1.225/settings_export.html").mock(
                return_value=httpx.Response(200, text=_OVERVIEW_HTML),
            )

            await conn._request("GET", "/settings_export.html")  # noqa: SLF001
            sleep_mock.assert_not_awaited()
            req_headers = route.calls[0].request.headers
            assert "content-type" not in req_headers
            assert "origin" not in req_headers
            assert "referer" not in req_headers

            await conn._request("GET", "/settings_export.html")  # noqa: SLF001
            sleep_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_save_state_atomic_and_close_resets_stats(
    tmp_path: Path,
) -> None:
    """Atomic _save_state leaves no temp files and close() resets stats cleanly."""
    conn = WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        storage_path=tmp_path,
    )
    conn._token = _STACK_ID  # noqa: SLF001
    conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001
    await conn._save_state()  # noqa: SLF001

    tmp_files = await asyncio.to_thread(lambda: list(tmp_path.glob("*.tmp")))
    assert tmp_files == []
    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] == _STACK_ID

    conn._stats["requests"] = 4  # noqa: SLF001
    conn._stats["successes"] = 3  # noqa: SLF001
    await conn.close()
    assert conn.stats["requests"] == 0
    assert conn.stats["successes"] == 0
    assert conn._client is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_stats_increment(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Verify stats increment accurately across success and integrity failure."""
    stat_html = load_fixture("info_statistik.html")
    empty_html = "<html>" + '<div class="col-3"></div>' * 6 + "</html>"

    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            side_effect=[
                httpx.Response(200, text=stat_html),
                httpx.Response(200, text=empty_html),
            ],
        )

        await normalized_api.update_all(["statistics"])
        assert normalized_api.stats["requests"] == 1
        assert normalized_api.stats["successes"] == 1
        assert normalized_api.stats["integrity_failures"] == 0

        with pytest.raises(McuResourceError):
            await normalized_api.update_all(["statistics"])

        assert normalized_api.stats["requests"] == 2  # noqa: PLR2004
        assert normalized_api.stats["successes"] == 1
        assert normalized_api.stats["integrity_failures"] == 1


@pytest.mark.asyncio
async def test_autodetect_token_splits_delimiters_and_validates_hex(
    api: WebifConnection,
) -> None:
    """Autodetection splits stack on ',' and '&' and rejects non-hex tokens."""
    invalid_stack_id = "ZZZZ"
    invalid_header = INFO_HEADER.format(token=invalid_stack_id)
    html = (
        "<html>"
        f'<a href="/settings_export.html?stack={invalid_header}&foo=1">Bad</a>'
        f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}&x=2">Ok</a>'
        "</html>"
    )
    async with respx.mock:
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=html),
        )

        token = await api._autodetect_token()  # noqa: SLF001

    assert token == _STACK_ID


@pytest.mark.asyncio
async def test_update_all_mock_get_value_and_postprocess(
    normalized_api: WebifConnection,
) -> None:
    """Mock updates normalize values, support get_value(), and run postprocessing."""
    data = await normalized_api.update_all_mock(
        ["heating_circuit1", "heat_pump", "electric_heater"]
    )

    assert data["heating_circuit1"]["flow_target_temperature"] is None
    assert normalized_api.get_value("heating_circuit1", "flow_target_temperature") is (
        None
    )
    assert normalized_api.get_value("heating_circuit1", "flow_temperature") == "62.0"
    assert normalized_api.get_value("heat_pump", "fault_message") is None
    assert normalized_api.get_value("heat_pump", "flow_temperature") == "63.0"
    assert normalized_api.get_value("electric_heater", "status") == "0"
    assert normalized_api.get_value("missing_category", "key") is None


def test_version_fallback_when_package_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_version falls back cleanly when package metadata is unavailable."""

    def raise_not_found(_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", raise_not_found)
    reloaded = importlib.reload(version_mod)
    assert reloaded.__version__ == "0.1.5"

    monkeypatch.undo()
    importlib.reload(version_mod)


@pytest.mark.asyncio
async def test_load_state_oserror_and_save_state_atomic_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_load_state recovers from OSError and _save_state cleans temp files on error."""
    conn = WebifConnection("10.10.1.225", "user", "pass", storage_path=tmp_path)

    original_to_thread = asyncio.to_thread

    async def fail_load(
        func: Callable[..., object], *args: object, **kwargs: object
    ) -> object:
        if getattr(func, "__name__", "") == "_load":
            msg = "disk failure"
            raise OSError(msg)
        return await original_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", fail_load)
    await conn._load_state()  # noqa: SLF001
    assert conn._cooldown_until == 0.0  # noqa: SLF001
    assert conn._stack_codes == {}  # noqa: SLF001
    monkeypatch.undo()

    def fail_dump(*_args: object, **_kwargs: object) -> None:
        msg = "serialize failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(json, "dump", fail_dump)
    with pytest.raises(RuntimeError, match="serialize failure"):
        await conn._save_state()  # noqa: SLF001

    tmp_files = await asyncio.to_thread(lambda: list(tmp_path.glob("*.tmp")))
    assert tmp_files == []
    await conn.close()


@pytest.mark.asyncio
async def test_request_cooldown_wait_and_error_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover cooldown sleep, PoolTimeout, ConnectError, and unexpected errors."""
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=10.0,
        storage_path=tmp_path,
    ) as conn:
        conn._cooldown_until = time.monotonic() + 5.0  # noqa: SLF001

        async with respx.mock:
            respx.get("http://10.10.1.225/settings_export.html").mock(
                side_effect=[
                    httpx.PoolTimeout("pool exhausted"),
                    httpx.ConnectError("connection refused"),
                    WeishauptWebifError("domain error"),
                    RuntimeError("boom"),
                ],
            )

            with pytest.raises(ConnectionTimeoutError, match="Request timeout"):
                await conn._request("GET", "/settings_export.html")  # noqa: SLF001
            assert conn.stats["cooldowns"] == 1
            sleep_mock.assert_awaited_once()

            conn._cooldown_until = 0.0  # noqa: SLF001
            with pytest.raises(WeishauptWebifError, match="Connection refused"):
                await conn._request("GET", "/settings_export.html")  # noqa: SLF001

            conn._cooldown_until = 0.0  # noqa: SLF001
            with pytest.raises(WeishauptWebifError, match="domain error"):
                await conn._request("GET", "/settings_export.html")  # noqa: SLF001

            conn._cooldown_until = 0.0  # noqa: SLF001
            with pytest.raises(WeishauptWebifError, match="Unexpected error: boom"):
                await conn._request("GET", "/settings_export.html")  # noqa: SLF001


@pytest.mark.asyncio
async def test_handle_expired_session_on_login_url_and_login_edge_cases(
    api: WebifConnection,
) -> None:
    """Cover direct /login.html redirect, HTTPError, and unexpected login response."""
    with pytest.raises(SessionExpiredError, match="Redirected to login"):
        await api._handle_expired_session("GET", "/login.html")  # noqa: SLF001

    async with respx.mock:
        respx.post("http://10.10.1.225/login.html").mock(
            side_effect=httpx.DecodingError("corrupt"),
        )
        with pytest.raises(WeishauptWebifError, match="HTTP error during login"):
            await api._login()  # noqa: SLF001

    async with respx.mock:
        respx.post("http://10.10.1.225/login.html").mock(
            return_value=httpx.Response(200, text="<html>other</html>"),
        )
        with pytest.raises(WeishauptWebifError, match="Unexpected response"):
            await api._login()  # noqa: SLF001


@pytest.mark.asyncio
async def test_autodetect_non_200_and_discovery_filter_branches(
    api: WebifConnection,
) -> None:
    """Cover non-200 overview, non-stack links, missing h5, and unknown menu labels."""
    async with respx.mock:
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(500, text="error"),
        )
        assert await api._autodetect_token() is None  # noqa: SLF001

    overview_with_noise = (
        "<html>"
        '<a href="/home.html">Home</a>'
        f'<a href="/settings_export.html?stack={_INFO_HEADER}">Info</a>'
        "</html>"
    )
    discovery_with_noise = (
        "<html>"
        '<a href="/home.html">NoH5</a>'
        '<a href="/settings_export.html?stack=abc,def"><h5>Unbekannt</h5></a>'
        f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}">'
        "<h5>Statistik</h5></a>"
        "</html>"
    )
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(
            return_value=httpx.Response(200, text=discovery_with_noise),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=overview_with_noise),
        )
        token = await api._autodetect_token()  # noqa: SLF001
        assert token == _STACK_ID
        api._token = token  # noqa: SLF001
        codes = await api._discover_stack_codes()  # noqa: SLF001
        assert codes == {"Statistik": _STAT_CODE}


@pytest.mark.asyncio
async def test_update_all_cancelled_http_500_count_mismatch_and_invalid_category(
    normalized_api: WebifConnection,
) -> None:
    """Cover CancelledError cleanup, HTTP 500 skip, count mismatch, and ValueError."""
    with pytest.raises(ValueError, match="Invalid category"):
        await normalized_api.update_all(["invalid_category"])

    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {  # noqa: SLF001
        "Heizkreis1": _HK1_CODE,
        "Statistik": _STAT_CODE,
    }

    partial_hk1_html = (
        "<html>"
        '<div class="col-3"></div>'
        '<div class="col-3"></div>'
        '<div class="col-3">'
        '<div class="nav-link browseobj"><h5>Außentemperatur</h5>11.5 °C</div>'
        "</div></html>"
    )
    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C19.*")).mock(
            return_value=httpx.Response(200, text=partial_hk1_html),
        )
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(500, text="server error"),
        )
        result = await normalized_api.update_all(["heating_circuit1", "statistics"])
        assert result == {"heating_circuit1": {"outside_temperature": "11.5"}}

    def raise_cancelled(_request: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            side_effect=raise_cancelled,
        )
        with pytest.raises(asyncio.CancelledError):
            await normalized_api.update_all(["statistics"])
        assert normalized_api._client is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_discover_persists_across_restarts_and_supports_force(
    tmp_path: Path,
    load_fixture: Callable[[str], str],
) -> None:
    """Discover stack codes once, reuse lwp_state.json, and allow forced refresh."""
    stat_html = load_fixture("info_statistik.html")
    new_stack_id = "BEEF"
    new_header = INFO_HEADER.format(token=new_stack_id)
    new_stat_code = f"0C000C2700000000000000{new_stack_id}020003000401"
    new_overview = (
        f'<html><a href="/settings_export.html?stack={new_header}">Info</a></html>'
    )
    new_discovery = (
        "<html>"
        f'<a href="/settings_export.html?stack={new_header},{new_stat_code}">'
        "<h5>Statistik</h5></a>"
        "</html>"
    )

    async with respx.mock:
        disc_route = respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(return_value=httpx.Response(200, text=_DISCOVERY_HTML))
        overview_route = respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        async with WebifConnection(
            "10.10.1.225",
            "user",
            "pass",
            request_delay=0.0,
            storage_path=tmp_path,
            normalized=True,
        ) as first_conn:
            codes = await first_conn.discover()
            assert codes["statistics"] == _STAT_CODE
            assert overview_route.call_count == 1
            assert disc_route.call_count == 1

    # New instance loads lwp_state.json and makes ZERO discovery HTTP calls.
    async with respx.mock(assert_all_called=False) as router:
        stat_route = router.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=stat_html),
        )
        async with WebifConnection(
            "10.10.1.225",
            "user",
            "pass",
            request_delay=0.0,
            storage_path=tmp_path,
            normalized=True,
        ) as second_conn:
            cached = await second_conn.discover()
            assert cached["statistics"] == _STAT_CODE
            assert len(router.calls) == 0

            data = await second_conn.update_all(["statistics"])
            assert "statistics" in data
            assert stat_route.call_count == 1

    # Forced re-discovery overwrites lwp_state.json with new token and stack codes.
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": new_header},
        ).mock(return_value=httpx.Response(200, text=new_discovery))
        respx.get(url__regex=re.compile(r".*BEEF.*")).mock(
            return_value=httpx.Response(200, text=stat_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=new_overview),
        )

        async with WebifConnection(
            "10.10.1.225",
            "user",
            "pass",
            request_delay=0.0,
            storage_path=tmp_path,
            normalized=True,
        ) as third_conn:
            refreshed = await third_conn.update_all(
                ["statistics"],
                force_rediscover=True,
            )
            assert "statistics" in refreshed
            assert third_conn._token == new_stack_id  # noqa: SLF001

    saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
    assert saved["token"] == new_stack_id
    assert saved["stack_codes"] == {"Statistik": new_stat_code}


@pytest.mark.asyncio
async def test_discover_closes_client_on_error(api: WebifConnection) -> None:
    """discover() resets the HTTP client and propagates McuResourceError on failure."""
    async with respx.mock:
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text="<html>no token</html>"),
        )
        with pytest.raises(McuResourceError, match="autodetect"):
            await api.discover(force=True)
        assert api._client is None  # noqa: SLF001


@pytest.mark.parametrize(
    "html",
    [
        '<html><div class="col-3"></div></html>',
        "<html>" + '<div class="col-3"></div>' * 3 + "</html>",
    ],
)
@pytest.mark.asyncio
async def test_incomplete_fetch_triggers_cooldown_penalty(
    tmp_path: Path,
    html: str,
) -> None:
    """Incomplete columns or zero parsed values apply and persist cooldown_delay."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=20.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        assert conn.request_delay == 0.0
        assert conn.cooldown_delay == 20.0  # noqa: PLR2004
        assert conn.cooldown_remaining == 0.0

        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

        async with respx.mock:
            respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
                return_value=httpx.Response(200, text=html),
            )
            with pytest.raises(McuResourceError):
                await conn.update_all(["statistics"])

        assert conn.cooldown_remaining > 0.0
        saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
        assert saved["cooldown_expiry"] > time.time()


@pytest.mark.asyncio
async def test_count_mismatch_does_not_trigger_cooldown(tmp_path: Path) -> None:
    """Different field count on another device variant does not trigger cooldown."""
    partial_hk1_html = (
        "<html>"
        '<div class="col-3"></div>'
        '<div class="col-3"></div>'
        '<div class="col-3">'
        '<div class="nav-link browseobj"><h5>Außentemperatur</h5>11.5 °C</div>'
        "</div></html>"
    )
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=20.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Heizkreis1": _HK1_CODE}  # noqa: SLF001

        async with respx.mock:
            respx.get(url__regex=re.compile(r".*0C000C19.*")).mock(
                return_value=httpx.Response(200, text=partial_hk1_html),
            )
            result = await conn.update_all(["heating_circuit1"])

        assert result == {"heating_circuit1": {"outside_temperature": "11.5"}}
        assert conn.cooldown_remaining == 0.0


@pytest.mark.asyncio
async def test_stacked_requests_batch_small_categories_and_isolate_heat_pump(
    tmp_path: Path,
    load_fixture: Callable[[str], str],
) -> None:
    """stack_requests=True combines non-heat_pump categories into one stacked GET."""
    hk1_soup = BeautifulSoup(load_fixture("info_hk1.html"), "html.parser")
    wez_soup = BeautifulSoup(load_fixture("info_2wez.html"), "html.parser")
    stat_soup = BeautifulSoup(load_fixture("info_statistik.html"), "html.parser")
    wp_html = load_fixture("info_wp.html")

    hk1_col = str(hk1_soup.find_all("div", class_="col-3")[2])
    wez_col = str(wez_soup.find_all("div", class_="col-3")[2])
    stat_col = str(stat_soup.find_all("div", class_="col-3")[2])
    stacked_html = (
        '<html><div class="col-3"></div><div class="col-3"></div>'
        f"{hk1_col}{wez_col}{stat_col}</html>"
    )
    expected_stack = f"{_INFO_HEADER},{_HK1_CODE},{_WEZ_CODE},{_STAT_CODE}"

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
        normalized=True,
        stack_requests=True,
    ) as conn:
        assert conn.stack_requests is True
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {  # noqa: SLF001
            "Heizkreis1": _HK1_CODE,
            "2WEZ": _WEZ_CODE,
            "Statistik": _STAT_CODE,
            "Waermepumpe": _WP_CODE,
        }

        async with respx.mock:
            stacked_route = respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": expected_stack},
            ).mock(return_value=httpx.Response(200, text=stacked_html))
            wp_route = respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": f"{_INFO_HEADER},{_WP_CODE}"},
            ).mock(return_value=httpx.Response(200, text=wp_html))

            data = await conn.update_all()

        assert stacked_route.call_count == 1
        assert wp_route.call_count == 1
        assert set(data) == {
            "heating_circuit1",
            "electric_heater",
            "statistics",
            "heat_pump",
        }
        assert conn.get_value("heating_circuit1", "outside_temperature") == "11.5"
        assert conn.get_value("electric_heater", "status") == "0"
        assert conn.get_value("statistics", "electrical_energy_day") == "0.423"
        assert conn.get_value("heat_pump", "flow_temperature") == "51.5"


@pytest.mark.asyncio
async def test_stacked_request_edge_cases(
    tmp_path: Path,
    load_fixture: Callable[[str], str],
) -> None:
    """Cover missing codes, single-present fallback, HTTP 500, short cols, partial."""
    stat_html = load_fixture("info_statistik.html")
    partial_hk1_col = (
        '<div class="col-3">'
        '<div class="nav-link browseobj"><h5>Außentemperatur</h5>11.5 °C</div>'
        "</div>"
    )
    empty_col = '<div class="col-3"></div>'
    partial_stacked_html = (
        '<html><div class="col-3"></div><div class="col-3"></div>'
        f"{partial_hk1_col}{empty_col}</html>"
    )

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=15.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

        # All requested codes missing -> no HTTP calls, McuResourceError.
        async with respx.mock(assert_all_called=False) as router:
            with pytest.raises(McuResourceError):
                await conn.update_all(
                    ["heating_circuit1", "electric_heater"], stack=True
                )
            assert len(router.calls) == 0

        # Only 1 of 2 requested codes present -> delegates to single-category fetch.
        async with respx.mock:
            single_route = respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": f"{_INFO_HEADER},{_STAT_CODE}"},
            ).mock(return_value=httpx.Response(200, text=stat_html))
            res = await conn.update_all(["heating_circuit1", "statistics"], stack=True)
            assert single_route.call_count == 1
            assert set(res) == {"statistics"}

        conn._stack_codes = {  # noqa: SLF001
            "Heizkreis1": _HK1_CODE,
            "Statistik": _STAT_CODE,
        }
        stacked_param = f"{_INFO_HEADER},{_HK1_CODE},{_STAT_CODE}"

        # Non-200 HTTP response on stacked request.
        async with respx.mock:
            respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": stacked_param},
            ).mock(return_value=httpx.Response(500, text="err"))
            with pytest.raises(McuResourceError):
                await conn.update_all(["heating_circuit1", "statistics"], stack=True)

        # Insufficient columns triggers cooldown penalty.
        async with respx.mock:
            respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": stacked_param},
            ).mock(
                return_value=httpx.Response(
                    200,
                    text="<html>" + '<div class="col-3"></div>' * 3 + "</html>",
                ),
            )
            with pytest.raises(McuResourceError):
                await conn.update_all(["heating_circuit1", "statistics"], stack=True)
            assert conn.cooldown_remaining > 0.0

        # Partial stacked response: 1 col has partial count, 1 col has 0 values.
        conn._cooldown_until = 0.0  # noqa: SLF001
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {  # noqa: SLF001
            "Heizkreis1": _HK1_CODE,
            "Statistik": _STAT_CODE,
        }
        async with respx.mock:
            respx.get(
                "http://10.10.1.225/settings_export.html",
                params={"stack": stacked_param},
            ).mock(return_value=httpx.Response(200, text=partial_stacked_html))
            partial = await conn.update_all(
                ["heating_circuit1", "statistics"],
                stack=True,
            )
            assert partial == {"heating_circuit1": {"outside_temperature": "11.5"}}
            assert conn.cooldown_remaining > 0.0


@pytest.mark.asyncio
async def test_request_budget_stops_redirect_loop_and_resets_per_poll(
    tmp_path: Path,
) -> None:
    """Stop before the 8th wire send across redirects and reset on next cycle."""
    sent: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        return httpx.Response(302, headers={"Location": "/again"})

    conn = WebifConnection(
        "example.invalid",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
        normalized=True,
    )
    assert conn.max_requests_per_update == 7  # noqa: PLR2004
    conn._initialized = True  # noqa: SLF001
    conn._token = _STACK_ID  # noqa: SLF001
    conn._stack_codes = {"Waermepumpe": _WP_CODE}  # noqa: SLF001

    for poll in (1, 2):
        async with httpx.AsyncClient(
            base_url="http://example.invalid",
            transport=httpx.MockTransport(redirect),
            follow_redirects=True,
        ) as http:
            conn._client = http  # noqa: SLF001
            with pytest.raises(WeishauptWebifError, match="request limit"):
                await conn.update_all(["heat_pump"])
        assert len(sent) == 7 * poll
        assert conn.requests_sent == 7  # noqa: PLR2004


@pytest.mark.asyncio
async def test_login_replay_counts_against_request_budget(tmp_path: Path) -> None:
    """Authentication and replay share the same wire request budget."""
    sent: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        if len(sent) == 1:
            return httpx.Response(200, text='<input name="pass">')
        if request.method == "POST":
            return httpx.Response(303, headers={"Location": "/home.html"})
        if request.url.path == "/home.html":
            return httpx.Response(200, text="Home")
        return httpx.Response(
            200,
            text=(
                '<div class="col-3"></div>' * 2
                + '<div class="col-3"><div class="nav-link browseobj">'
                + "<h5>Vorlauftemperatur</h5>35 °C</div></div>"
            ),
        )

    conn = WebifConnection(
        "example.invalid",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
        normalized=True,
    )
    conn._initialized = True  # noqa: SLF001
    conn._token = _STACK_ID  # noqa: SLF001
    conn._stack_codes = {"Waermepumpe": _WP_CODE}  # noqa: SLF001

    async with httpx.AsyncClient(
        base_url="http://example.invalid",
        transport=httpx.MockTransport(serve),
        follow_redirects=True,
    ) as http:
        conn._client = http  # noqa: SLF001
        result = await conn.update_all(["heat_pump"])

    assert result["heat_pump"]["flow_temperature"] == "35"
    assert sent == ["GET", "POST", "GET", "GET"]
    assert conn.requests_sent == 4  # noqa: PLR2004


@pytest.mark.parametrize(
    ("raw_ip", "expected_ip", "expected_base_url"),
    [
        ("192.168.1.50", "192.168.1.50", "http://192.168.1.50"),
        ("  192.168.1.50/  ", "192.168.1.50", "http://192.168.1.50"),
        ("http://192.168.1.50/", "192.168.1.50", "http://192.168.1.50"),
        ("HTTPS://heatpump.local/", "heatpump.local", "https://heatpump.local"),
    ],
)
def test_normalize_host_and_init_log(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    raw_ip: str,
    expected_ip: str,
    expected_base_url: str,
) -> None:
    """Normalize IP/scheme input and log the normalized target URL."""
    with caplog.at_level(logging.DEBUG, logger="weishaupt_webif_api.api"):
        conn = WebifConnection(raw_ip, "user", "pass", storage_path=tmp_path)

    assert conn._ip == expected_ip  # noqa: SLF001
    assert conn._base_url == expected_base_url  # noqa: SLF001
    assert f"WebIF connection initialized for {expected_base_url}" in caplog.text


@pytest.mark.asyncio
async def test_corrupt_cookie_jar_clears_and_proceeds(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Corrupt lwp_cookies.txt triggers a warning, clears jar, and continues."""
    cookie_file = tmp_path / "lwp_cookies.txt"
    cookie_file.write_text("not a valid LWP cookie file\n", encoding="utf-8")

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        storage_path=tmp_path,
    ) as conn:
        with caplog.at_level(logging.WARNING, logger="weishaupt_webif_api.api"):
            client = await conn._get_client()  # noqa: SLF001

        assert client is not None
        assert len(conn._cookie_jar) == 0  # noqa: SLF001
        assert "Failed to load cookie jar" in caplog.text


@pytest.mark.asyncio
async def test_do_request_http_error_sets_cooldown_and_saves_state(
    tmp_path: Path,
) -> None:
    """Non-timeout httpx.HTTPError sets cooldown, persists state, and wraps error."""
    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=20.0,
        storage_path=tmp_path,
    ) as conn:
        async with respx.mock:
            respx.get("http://10.10.1.225/settings_export.html").mock(
                side_effect=httpx.RemoteProtocolError("incomplete chunked read"),
            )
            with pytest.raises(WeishauptWebifError, match="HTTP error"):
                await conn._request("GET", "/settings_export.html")  # noqa: SLF001

        assert conn._last_request_time is not None  # noqa: SLF001
        assert conn._cooldown_until > time.monotonic()  # noqa: SLF001
        saved = json.loads((tmp_path / "lwp_state.json").read_text(encoding="utf-8"))
        assert saved["cooldown_expiry"] > time.time()


@pytest.mark.asyncio
async def test_discover_stack_codes_non_200_and_query_param_parsing(
    api: WebifConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Non-200 discovery returns {} and urlparse/parse_qs handles edge links."""
    api._token = _STACK_ID  # noqa: SLF001

    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(return_value=httpx.Response(503, text="busy"))
        with caplog.at_level(logging.WARNING, logger="weishaupt_webif_api.api"):
            assert await api._discover_stack_codes() == {}  # noqa: SLF001
        assert "HTTP 503" in caplog.text

    overview_html = (
        "<html>"
        '<a href="/settings_export.html">NoStackParam</a>'
        f'<a href="/settings_export.html?foo=1&stack={_INFO_HEADER},{_STAT_CODE}">'
        "Ok</a>"
        "</html>"
    )
    discovery_html = (
        "<html>"
        f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}&extra=1">'
        "<h5>Statistik</h5></a>"
        "</html>"
    )
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(return_value=httpx.Response(200, text=discovery_html))
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=overview_html),
        )
        assert await api._autodetect_token() == _STACK_ID  # noqa: SLF001
        assert await api._discover_stack_codes() == {  # noqa: SLF001
            "Statistik": _STAT_CODE,
        }


@pytest.mark.asyncio
async def test_login_cookie_permissions_and_save_oserror_tolerance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Login restricts cookie file mode to 0o600 and survives cookie save OSError."""
    async with (
        WebifConnection(
            "10.10.1.225",
            "user",
            "pass",
            request_delay=0.0,
            storage_path=tmp_path,
        ) as conn,
        respx.mock,
    ):
        respx.post("http://10.10.1.225/login.html").mock(
            return_value=httpx.Response(303, headers={"Location": "/home.html"}),
        )
        respx.get("http://10.10.1.225/home.html").mock(
            return_value=httpx.Response(200, text="Home"),
        )

        await conn._login()  # noqa: SLF001

        cookie_file = tmp_path / "lwp_cookies.txt"
        assert cookie_file.exists()
        if os.name == "posix":
            expected_mode = stat.S_IRUSR | stat.S_IWUSR
            assert stat.S_IMODE(cookie_file.stat().st_mode) == expected_mode

        def fail_save(*_args: object, **_kwargs: object) -> None:
            msg = "read-only filesystem"
            raise OSError(msg)

        monkeypatch.setattr(conn._cookie_jar, "save", fail_save)  # noqa: SLF001
        with caplog.at_level(logging.WARNING, logger="weishaupt_webif_api.api"):
            await conn._login()  # noqa: SLF001

        assert "Failed to save WebIF session cookies" in caplog.text


@pytest.mark.asyncio
async def test_handle_expired_session_rejects_login_query_url(
    api: WebifConnection,
) -> None:
    """Any URL containing login.html raises SessionExpiredError immediately."""
    with pytest.raises(SessionExpiredError, match="Redirected to login"):
        await api._handle_expired_session("GET", "/login.html?retry=1")  # noqa: SLF001


@pytest.mark.asyncio
async def test_update_all_serializes_concurrent_calls_and_returns_copies(
    tmp_path: Path,
    load_fixture: Callable[[str], str],
) -> None:
    """Concurrent update_all() calls are serialized and return defensive copies."""
    stat_html = load_fixture("info_statistik.html")
    in_flight = 0
    max_in_flight = 0

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=0.0,
        storage_path=tmp_path,
        normalized=True,
    ) as conn:
        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

        original_fetch = conn._fetch_category_data  # noqa: SLF001

        async def tracked_fetch(
            category: str,
            info_header: str,
        ) -> dict[str, str | None] | None:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.01)
            try:
                return await original_fetch(category, info_header)
            finally:
                in_flight -= 1

        conn._fetch_category_data = tracked_fetch  # type: ignore[method-assign]  # noqa: SLF001

        async with respx.mock:
            respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
                return_value=httpx.Response(200, text=stat_html),
            )
            first, second = await asyncio.gather(
                conn.update_all(["statistics"]),
                conn.update_all(["statistics"]),
            )

        assert max_in_flight == 1
        assert first is not second
        first["statistics"]["electrical_energy_day"] = "mutated"
        assert conn.get_value("statistics", "electrical_energy_day") == "0.423"

        mock_copy = await conn.update_all_mock(["statistics"])
        mock_copy["statistics"]["electrical_energy_day"] = "mutated"
        assert conn.get_value("statistics", "electrical_energy_day") != "mutated"


@pytest.mark.asyncio
async def test_wait_on_cooldown_false_raises_cooldown_active_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wait_on_cooldown=False raises CooldownActiveError without sleeping."""
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    async with WebifConnection(
        "10.10.1.225",
        "user",
        "pass",
        request_delay=0.0,
        cooldown_delay=20.0,
        storage_path=tmp_path,
        normalized=True,
        wait_on_cooldown=False,
    ) as conn:
        assert conn.wait_on_cooldown is False
        conn._cooldown_until = time.monotonic() + 12.0  # noqa: SLF001

        with pytest.raises(CooldownActiveError) as disc_err:
            await conn.discover(force=True)
        assert disc_err.value.retry_after > 0.0

        conn._token = _STACK_ID  # noqa: SLF001
        conn._stack_codes = {"Statistik": _STAT_CODE}  # noqa: SLF001

        with pytest.raises(CooldownActiveError) as upd_err:
            await conn.update_all(["statistics"])
        assert upd_err.value.retry_after > 0.0
        assert isinstance(upd_err.value, WeishauptWebifError)
        sleep_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_discover_stack_codes_logs_unmapped_menu_entry_at_debug(
    api: WebifConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unmapped Info menu labels are logged at DEBUG level during discovery."""
    api._token = _STACK_ID  # noqa: SLF001
    html = (
        "<html>"
        '<a href="/settings_export.html?stack=abc,99"><h5>ServiceMenu</h5></a>'
        f'<a href="/settings_export.html?stack={_INFO_HEADER},{_STAT_CODE}">'
        "<h5>Statistik</h5></a>"
        "</html>"
    )
    async with respx.mock:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(return_value=httpx.Response(200, text=html))

        with caplog.at_level(logging.DEBUG, logger="weishaupt_webif_api.api"):
            codes = await api._discover_stack_codes()  # noqa: SLF001

    assert codes == {"Statistik": _STAT_CODE}
    assert "Ignoring unmapped WebIF Info menu entry: 'ServiceMenu'" in caplog.text


def test_package_null_handler_colored_formatter_and_mock_data_copies(
    api: WebifConnection,
) -> None:
    """Verify package NullHandler, pre-built ColoredFormatter, and copied mock dicts."""
    pkg_logger = logging.getLogger("weishaupt_webif_api")
    assert any(isinstance(h, logging.NullHandler) for h in pkg_logger.handlers)

    formatter = ColoredFormatter()
    info_record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "hello", (), None
    )
    custom_record = logging.LogRecord("test", 15, __file__, 1, "custom", (), None)
    assert ColoredFormatter.blue in formatter.format(info_record)
    assert "custom" in formatter.format(custom_record)

    mock_data = api._get_mock_data()  # noqa: SLF001
    assert mock_data["Heizkreis"] == mock_data["Heizkreis5"]
    assert mock_data["Heizkreis"] is not mock_data["Heizkreis5"]


@pytest.mark.asyncio
async def test_legacy_mode_discovery_fallback_postprocess_and_mock(
    api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Default normalized=False mode stays 0.1.4-compatible with German names."""
    hk1_html = load_fixture("info_hk1.html")
    wp_html = load_fixture("info_wp.html")
    wez_html = load_fixture("info_2wez.html")
    stat_html = load_fixture("info_statistik.html")

    assert api.normalized is False

    async with respx.mock as router:
        respx.get(
            "http://10.10.1.225/settings_export.html",
            params={"stack": _INFO_HEADER},
        ).mock(return_value=httpx.Response(200, text=_DISCOVERY_HTML))
        respx.get(url__regex=re.compile(r".*0C000C19.*")).mock(
            return_value=httpx.Response(200, text=hk1_html),
        )
        respx.get(url__regex=re.compile(r".*0C000C22.*")).mock(
            return_value=httpx.Response(200, text=wp_html),
        )
        respx.get(url__regex=re.compile(r".*0C000C23.*")).mock(
            return_value=httpx.Response(200, text=wez_html),
        )
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text=stat_html),
        )
        respx.get("http://10.10.1.225/settings_export.html").mock(
            return_value=httpx.Response(200, text=_OVERVIEW_HTML),
        )

        # discover() returns raw German category keys in legacy mode.
        discovered = await api.discover()
        assert set(discovered) == {"Heizkreis1", "Waermepumpe", "2WEZ", "Statistik"}

        # Selective update with German category and Heizkreis -> Heizkreis1 fallback.
        selective = await api.update_all(["Statistik", "Heizkreis"])
        assert set(selective) == {"Statistik", "Heizkreis"}
        assert selective["Statistik"]["elektrische Energie Tag"] == "0.423"
        assert api.get_value("Statistik", "elektrische Energie Tag") == "0.423"
        assert selective["Heizkreis"]["Vorlaufsolltemperatur"] == "--"
        assert api.get_value("Heizkreis", "Außentemperatur") == "11.5"

        # update_all(None) fetches only discovered categories using German keys.
        all_data = await api.update_all()
        assert set(all_data) == {"Heizkreis1", "Waermepumpe", "2WEZ", "Statistik"}
        assert all_data["Waermepumpe"]["Störmeldung"] == "--"
        assert all(",None" not in str(call.request.url) for call in router.calls)

    # Legacy mode rejects normalized English category names.
    with pytest.raises(ValueError, match="Invalid category"):
        await api.update_all(["statistics"])

    # Mock mode returns German keys, preserves "--", and returns defensive copies.
    mock_data = await api.update_all_mock(["Statistik", "Waermepumpe"])
    assert set(mock_data) == {"Statistik", "Waermepumpe"}
    assert mock_data["Waermepumpe"]["Störmeldung"] == "--"
    assert mock_data["Statistik"]["elektrische Energie Tag"] == "1.882"
    mock_data["Statistik"]["elektrische Energie Tag"] = "mutated"
    assert api.get_value("Statistik", "elektrische Energie Tag") == "1.882"

    # Incomplete page raises McuResourceError in legacy mode.
    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C27.*")).mock(
            return_value=httpx.Response(200, text="<html>incomplete</html>"),
        )
        with pytest.raises(McuResourceError):
            await api.update_all(["Statistik"])


@pytest.mark.asyncio
async def test_normalized_mode_heating_circuit_fallback(
    normalized_api: WebifConnection,
    load_fixture: Callable[[str], str],
) -> None:
    """Normalized mode also falls back from heating_circuit to Heizkreis1."""
    hk1_html = load_fixture("info_hk1.html")
    assert normalized_api.normalized is True

    normalized_api._initialized = True  # noqa: SLF001
    normalized_api._token = _STACK_ID  # noqa: SLF001
    normalized_api._stack_codes = {"Heizkreis1": _HK1_CODE}  # noqa: SLF001

    async with respx.mock:
        respx.get(url__regex=re.compile(r".*0C000C19.*")).mock(
            return_value=httpx.Response(200, text=hk1_html),
        )
        data = await normalized_api.update_all(["heating_circuit"])

    assert set(data) == {"heating_circuit"}
    assert data["heating_circuit"]["outside_temperature"] == "11.5"
    assert data["heating_circuit"]["flow_target_temperature"] is None
    assert normalized_api.get_value("heating_circuit", "outside_temperature") == "11.5"
