"""Main API module for Weishaupt WebIF communication."""

import asyncio
import json
import logging
import os
import tempfile
import time
from http.cookiejar import LoadError, LWPCookieJar
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Self, TypedDict, cast
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup
from bs4.element import Tag

from ._version import __version__
from .const import (
    EXPECTED_COUNTS,
    INFO_HEADER,
    MIN_DATA_COLUMNS,
    MIN_STACK_LENGTH,
    NAV_LABEL_TO_CATEGORY,
    TOKEN_END,
    TOKEN_HEX_RE,
    TOKEN_START,
    UNIT_SUFFIX_RE,
)
from .exceptions import (
    ConnectionTimeoutError,
    CooldownActiveError,
    McuResourceError,
    SessionExpiredError,
    WeishauptWebifError,
)
from .translation import WEBIF_CATEGORY_MAP, WEBIF_KEY_MAP

if TYPE_CHECKING:
    import types

_LOGGER = logging.getLogger(__name__)

MAX_STATS_REQS = 100
MAX_CONSECUTIVE_INTEGRITY_FAILURES = 3
DEFAULT_MAX_REQUESTS_PER_UPDATE = 7
HTTP_OK = 200

_REVERSE_CATEGORY_MAP: dict[str, str] = {
    normalized: raw for raw, normalized in WEBIF_CATEGORY_MAP.items()
}


def _normalize_raw_value(
    raw_value: str,
    *,
    keep_dash: bool = False,
) -> str | None:
    """Strip a trailing measurement unit from numeric strings and handle '--'."""
    cleaned = raw_value.strip()
    if cleaned == "--":
        return "--" if keep_dash else None
    match = UNIT_SUFFIX_RE.match(cleaned)
    return match.group(1) if match else cleaned


def _find_tags(
    soup: BeautifulSoup | Tag,
    name: str,
    *,
    class_: str | None = None,
) -> list[Tag]:
    """Return matching Tag elements from a BeautifulSoup tree."""
    found = soup.find_all(name, class_=class_) if class_ else soup.find_all(name)
    return [el for el in found if isinstance(el, Tag)]


class CommunicationStats(TypedDict):
    """Typed communication statistics for a WebifConnection."""

    requests: int
    successes: int
    integrity_failures: int
    timeouts: int
    cooldowns: int
    max_duration: float


class WebifConnection:
    """A connection handler for the Weishaupt WebIF module.

    This class manages an asynchronous HTTP session, handles authentication
    via cookies, and provides methods to fetch and parse heat pump data.
    It includes built-in rate-limiting and error recovery logic to avoid
    overwhelming the heat pump microcontroller.
    """

    def __init__(  # noqa: PLR0913
        self,
        ip: str,
        user: str,
        password: str,
        *,
        request_delay: float = 10.0,
        cooldown_delay: float = 15.0,
        storage_path: str | Path | None = None,
        normalized: bool = False,
        stack_requests: bool = False,
        max_requests_per_update: int | None = DEFAULT_MAX_REQUESTS_PER_UPDATE,
        wait_on_cooldown: bool = True,
    ) -> None:
        """Initialize the connection.

        :param ip: The IP address of the heat pump module.
        :param user: The username for login.
        :param password: The password for login.
        :param storage_path: Optional path for storing cookies and state files.
        :param request_delay: Breather delay between requests in seconds.
        :param cooldown_delay: Cooldown penalty after failure in seconds.
        :param normalized: When ``False`` (default, 0.1.4-compatible), accept
            and return raw German WebIF category/key names and preserve ``"--"``.
            When ``True``, accept and return normalized English category/key
            names and convert ``"--"`` to ``None``.
        :param stack_requests: Combine multiple small categories into one
            stacked HTTP request when supported by the device firmware.
        :param max_requests_per_update: Maximum HTTP wire sends (including
            redirects, login, and retry) allowed per ``update_all()`` or
            ``discover()`` cycle, or ``None`` for unlimited.
        :param wait_on_cooldown: When ``True`` (default), sleep until an active
            cooldown expires. When ``False``, raise ``CooldownActiveError``
            immediately so callers can skip the poll without blocking.
        """
        self._ip, self._base_url = self._normalize_host(ip)
        self._username = user
        self._password = password
        self._normalized = normalized
        self._stack_requests = stack_requests
        self._max_requests_per_update = max_requests_per_update
        self._wait_on_cooldown = wait_on_cooldown
        self._requests_sent = 0
        self._budget_active = False
        self._token: str | None = None
        self._stack_codes: dict[str, str] = {}
        self._consecutive_integrity_failures = 0
        self._warned_unknown_keys: set[str] = set()
        _LOGGER.debug("WebIF connection initialized for %s", self._base_url)
        self._storage_path = Path(storage_path) if storage_path else Path.cwd()

        self._state_file = self._storage_path / "lwp_state.json"
        self._request_lock = asyncio.Lock()
        self._update_lock = asyncio.Lock()
        self._request_delay = request_delay
        self._cooldown_delay = cooldown_delay
        self._last_request_time: float | None = None
        self._cooldown_until = 0.0
        self._values: dict[str, dict[str, dict[str, str | None]]] = {}
        self._initialized = False
        self._stats: CommunicationStats = {
            "requests": 0,
            "successes": 0,
            "integrity_failures": 0,
            "timeouts": 0,
            "cooldowns": 0,
            "max_duration": 0.0,
        }

        self._headers = {
            "User-Agent": f"Mozilla/5.0 Weishaupt-Webif-API/{__version__}",
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "de-DE,de;q=0.9",
        }

        self._client: httpx.AsyncClient | None = None
        self._cookies_loaded = False

        self._cookie_file = self._storage_path / "lwp_cookies.txt"
        self._cookie_jar = LWPCookieJar(filename=str(self._cookie_file))

    @staticmethod
    def _normalize_host(ip: str) -> tuple[str, str]:
        """Normalize host/URL input into ``(host, base_url)``."""
        cleaned = ip.strip().rstrip("/")
        lower = cleaned.lower()
        if lower.startswith("https://"):
            host = cleaned[8:].rstrip("/")
            return host, f"https://{host}"
        if lower.startswith("http://"):
            host = cleaned[7:].rstrip("/")
            return host, f"http://{host}"
        return cleaned, f"http://{cleaned}"

    async def _load_state(self) -> None:
        """Load persisted timers and stack codes from the state file."""
        await asyncio.to_thread(
            self._storage_path.mkdir,
            parents=True,
            exist_ok=True,
        )

        def _load() -> dict[str, Any]:
            """Load state from the file."""
            try:
                with self._state_file.open(encoding="utf-8") as f:
                    return cast("dict[str, Any]", json.load(f))
            except FileNotFoundError, json.JSONDecodeError:
                return {}

        try:
            state = await asyncio.to_thread(_load)

            expiry = state.get("cooldown_expiry", 0.0)
            remaining = expiry - time.time()

            if remaining > 0:
                self._cooldown_until = time.monotonic() + remaining
            else:
                self._cooldown_until = 0.0

            self._stack_codes = cast(
                "dict[str, str]",
                state.get("stack_codes", {}),
            )
            self._token = state.get("token", self._token)

        except OSError:
            self._cooldown_until = 0.0
            self._stack_codes = {}

        self._initialized = True

    async def _save_state(self) -> None:
        """Persist current timers and stack codes to the state file."""
        remaining = max(
            0,
            self._cooldown_until - time.monotonic(),
        )

        state_data = {
            "cooldown_expiry": (time.time() + remaining if remaining > 0 else 0.0),
            "stack_codes": self._stack_codes,
            "token": self._token,
        }

        def _save() -> None:
            self._storage_path.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._storage_path,
                prefix=f"{self._state_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                try:
                    json.dump(state_data, tmp)
                    tmp.flush()
                except BaseException:
                    tmp_path.unlink(missing_ok=True)
                    raise
            tmp_path.replace(self._state_file)

        await asyncio.to_thread(_save)

    async def _get_client(self) -> httpx.AsyncClient:
        """Return the initialized client and load session cookies."""
        if not self._cookies_loaded:
            try:
                await asyncio.to_thread(
                    self._cookie_jar.load,
                    ignore_discard=True,
                )
            except FileNotFoundError:
                _LOGGER.debug("Starting with empty cookie jar.")
            except (LoadError, OSError) as err:
                _LOGGER.warning(
                    "Failed to load cookie jar (%s); starting with a fresh session.",
                    err,
                )
                self._cookie_jar.clear()

            self._cookies_loaded = True

        if self._client is None:

            def _create_client() -> httpx.AsyncClient:
                return httpx.AsyncClient(
                    base_url=self._base_url,
                    headers=self._headers,
                    follow_redirects=True,
                    timeout=httpx.Timeout(60.0, connect=20.0),
                    limits=httpx.Limits(
                        max_connections=1,
                        max_keepalive_connections=1,
                        keepalive_expiry=120,
                    ),
                    cookies=self._cookie_jar,
                )

            self._client = await asyncio.to_thread(_create_client)

        hooks = self._client.event_hooks["request"]
        if self._count_wire_request not in hooks:
            hooks.append(self._count_wire_request)

        return self._client

    async def _count_wire_request(self, _request: httpx.Request) -> None:
        """Enforce the per-update HTTP request budget before each wire send."""
        if (
            self._budget_active
            and self._max_requests_per_update is not None
            and self._requests_sent >= self._max_requests_per_update
        ):
            msg = "WebIF request limit reached"
            raise WeishauptWebifError(msg)
        self._requests_sent += 1

    async def __aenter__(self) -> Self:
        """Support async context manager."""
        if not self._initialized:
            await self._load_state()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Close client on exit."""
        await self.close()

    def _check_and_reset_stats(self, *, force: bool = False) -> None:
        """Check if request count reached threshold, log and reset stats."""
        req_count = self._stats["requests"]

        if req_count >= MAX_STATS_REQS or (force and req_count > 0):
            period = "final" if force else f"last {MAX_STATS_REQS} requests"

            _LOGGER.info(
                "Communication Statistics (%s): %s",
                period,
                self._stats,
            )

            self._stats.update(
                {
                    "requests": 0,
                    "successes": 0,
                    "integrity_failures": 0,
                    "timeouts": 0,
                    "cooldowns": 0,
                    "max_duration": 0.0,
                },
            )

    @property
    def stats(self) -> CommunicationStats:
        """Return communication statistics."""
        return self._stats

    @property
    def request_delay(self) -> float:
        """Return the configured breather delay between requests in seconds."""
        return self._request_delay

    @property
    def cooldown_delay(self) -> float:
        """Return the configured cooldown penalty after failures in seconds."""
        return self._cooldown_delay

    @property
    def cooldown_remaining(self) -> float:
        """Return the remaining active cooldown duration in seconds."""
        return max(0.0, self._cooldown_until - time.monotonic())

    @property
    def stack_requests(self) -> bool:
        """Return whether multi-category request stacking is enabled by default."""
        return self._stack_requests

    @property
    def max_requests_per_update(self) -> int | None:
        """Return the maximum wire HTTP requests allowed per update cycle."""
        return self._max_requests_per_update

    @property
    def requests_sent(self) -> int:
        """Return the number of wire HTTP requests sent in the last cycle."""
        return self._requests_sent

    @property
    def normalized(self) -> bool:
        """Return whether normalized English category/key output is enabled."""
        return self._normalized

    @property
    def wait_on_cooldown(self) -> bool:
        """Return whether requests sleep through an active cooldown."""
        return self._wait_on_cooldown

    async def _close_client(self) -> None:
        """Close and clear the underlying HTTP client."""
        client = self._client
        self._client = None
        self._cookies_loaded = False
        if client is not None and not client.is_closed:
            await client.aclose()

    async def close(self) -> None:
        """Gracefully close the underlying HTTP client."""
        self._check_and_reset_stats(force=True)
        await self._close_client()

    async def _request(
        self,
        method: str,
        url: str,
        **kwargs: Any,  # noqa: ANN401
    ) -> httpx.Response:
        """Perform a serialized HTTP request."""
        async with self._request_lock:
            if not self._initialized:
                await self._load_state()

            now = time.monotonic()

            if now < self._cooldown_until:
                self._stats["cooldowns"] += 1
                wait_time = self._cooldown_until - now

                if not self._wait_on_cooldown:
                    _LOGGER.debug(
                        "In COOLDOWN period (%.1fs remaining); skipping request",
                        wait_time,
                    )
                    raise CooldownActiveError(wait_time)

                _LOGGER.warning(
                    "In COOLDOWN period. Waiting %.1fs",
                    wait_time,
                )

                await asyncio.sleep(wait_time)
                now = time.monotonic()

            if self._last_request_time is not None:
                elapsed = now - self._last_request_time

                if elapsed < self._request_delay:
                    time_to_wait = self._request_delay - elapsed

                    _LOGGER.debug(
                        "Breather delay: waiting %.1fs",
                        time_to_wait,
                    )

                    await asyncio.sleep(time_to_wait)

            return await self._do_request(
                method,
                url,
                **kwargs,
            )

    @staticmethod
    def _is_login_response(response: httpx.Response) -> bool:
        """Return True when the response indicates an unauthenticated session."""
        return "login.html" in str(response.url) or 'name="pass"' in response.text

    @staticmethod
    def _format_timeout_message(err: httpx.TimeoutException, url: str) -> str:
        """Return a human-readable message for an httpx timeout exception."""
        if isinstance(err, httpx.ConnectTimeout):
            return f"Connect timeout to {url}"
        if isinstance(err, httpx.ReadTimeout):
            return f"Read timeout from {url}"
        return f"Request timeout for {url}"

    async def _record_request_failure(self, *, is_timeout: bool = False) -> None:
        """Update timers, cooldown, and timeout stats after a transport failure."""
        if is_timeout:
            self._stats["timeouts"] += 1
        self._last_request_time = time.monotonic()
        self._cooldown_until = self._last_request_time + self._cooldown_delay
        await self._save_state()

    async def _save_cookies(self) -> None:
        """Persist session cookies and restrict file permissions on POSIX."""
        if self._client and isinstance(self._client.cookies.jar, LWPCookieJar):
            jar = self._client.cookies.jar

            def _write() -> None:
                jar.save(ignore_discard=True, ignore_expires=True)
                if os.name == "posix":
                    self._cookie_file.chmod(0o600)

            try:
                await asyncio.to_thread(_write)
            except OSError as err:
                _LOGGER.warning(
                    "Failed to save WebIF session cookies: %s",
                    err,
                )

    async def _do_request(
        self,
        method: str,
        url: str,
        *,
        retry: bool = True,
        **kwargs: Any,  # noqa: ANN401
    ) -> httpx.Response:
        """Execute an HTTP request and handle session expiration."""
        self._check_and_reset_stats()

        client = await self._get_client()
        self._stats["requests"] += 1
        start_time = time.monotonic()

        try:
            response = await client.request(
                method,
                url,
                **kwargs,
            )

        except httpx.TimeoutException as err:
            await self._record_request_failure(is_timeout=True)
            msg = self._format_timeout_message(err, url)
            raise ConnectionTimeoutError(msg) from err

        except httpx.HTTPError as err:
            await self._record_request_failure()
            msg = (
                f"Connection refused at {url}"
                if isinstance(err, httpx.ConnectError)
                else f"HTTP error for {url}: {err}"
            )
            raise WeishauptWebifError(msg) from err

        except Exception as err:
            if isinstance(err, WeishauptWebifError):
                raise

            msg = f"Unexpected error: {err}"
            raise WeishauptWebifError(msg) from err

        else:
            duration = time.monotonic() - start_time

            self._stats["max_duration"] = max(
                self._stats["max_duration"],
                duration,
            )
            self._last_request_time = time.monotonic()

            await self._save_state()

            if self._is_login_response(response):
                if not retry:
                    msg = (
                        "Authentication failed: Still redirected to login after retry."
                    )
                    raise SessionExpiredError(msg)
                return await self._handle_expired_session(
                    method,
                    url,
                    **kwargs,
                )

            _LOGGER.debug(
                "WEBIF %s %s -> %s%s",
                method,
                response.url,
                response.status_code,
                "" if retry else " (retry)",
            )

            return response

    async def _handle_expired_session(
        self,
        method: str,
        url: str,
        **kwargs: Any,  # noqa: ANN401
    ) -> httpx.Response:
        """Handle re-authentication when session expires."""
        if "login.html" in url:
            msg = "Authentication failed: Redirected to login."
            raise SessionExpiredError(msg)

        _LOGGER.info("Session expired. Re-authenticating...")

        await self._login()
        await asyncio.sleep(self._request_delay)

        return await self._do_request(
            method,
            url,
            retry=False,
            **kwargs,
        )

    async def _login(self) -> None:
        """Perform the authentication process."""
        client = await self._get_client()

        _LOGGER.info("Attempting login to Weishaupt WebIF...")

        self._stats["requests"] += 1
        start_time = time.monotonic()

        try:
            response = await client.post(
                "/login.html",
                data={
                    "user": self._username,
                    "pass": self._password,
                },
                headers={
                    "Origin": self._base_url,
                    "Referer": f"{self._base_url}/login.html",
                },
            )

            end_time = time.monotonic()

            self._last_request_time = end_time

            self._stats["max_duration"] = max(
                self._stats["max_duration"],
                end_time - start_time,
            )

            await self._save_state()

        except httpx.TimeoutException as err:
            await self._record_request_failure(is_timeout=True)
            msg = "Timeout during login"
            raise ConnectionTimeoutError(msg) from err

        except httpx.ConnectError as err:
            await self._record_request_failure()
            msg = f"Connection error during login: {err}"
            raise WeishauptWebifError(msg) from err

        except httpx.HTTPError as err:
            msg = f"HTTP error during login: {err}"
            raise WeishauptWebifError(msg) from err

        final_url = str(response.url)

        if "wrongpassword" in final_url:
            msg = "Authentication failed: Invalid credentials."
            raise WeishauptWebifError(msg)

        if "nocon" in final_url:
            msg = "MCU database connection failure."
            raise McuResourceError(msg)

        if "home.html" in final_url:
            self._stats["successes"] += 1
            _LOGGER.info("Successful Login!")
            await self._save_cookies()

        else:
            msg = "Login failed: Unexpected response."
            raise WeishauptWebifError(msg)

    async def _autodetect_token(self) -> str | None:
        """Fetch the settings_export overview page and parse the token."""
        _LOGGER.debug("Attempting to autodetect WebIF token...")

        response = await self._request(
            "GET",
            "/settings_export.html",
        )

        if response.status_code != HTTP_OK:
            _LOGGER.debug(
                "Could not reach /settings_export.html for autodetection",
            )
            return None

        soup = BeautifulSoup(
            response.content,
            "html.parser",
        )

        for link in _find_tags(soup, "a"):
            href = str(link.get("href", ""))
            parsed = urlparse(href)

            if not parsed.path.endswith("settings_export.html"):
                continue

            stack_values = parse_qs(parsed.query).get("stack")
            if not stack_values:
                continue

            stack = stack_values[0].split(",", 1)[0].strip()

            if len(stack) >= MIN_STACK_LENGTH:
                token = stack[TOKEN_START:TOKEN_END]
                if not TOKEN_HEX_RE.fullmatch(token):
                    continue

                self._stats["successes"] += 1

                _LOGGER.info(
                    "Autodetected WebIF token: '%s'",
                    token,
                )

                return token

        _LOGGER.warning(
            "Could not autodetect WebIF token from /settings_export.html",
        )

        return None

    async def _discover_stack_codes(self) -> dict[str, str]:
        """Discover this device's per-category second-level stack codes."""
        _LOGGER.debug("Discovering WebIF stack codes")

        info_header = INFO_HEADER.format(
            token=self._token,
        )

        response = await self._request(
            "GET",
            f"/settings_export.html?stack={info_header}",
        )

        if response.status_code != HTTP_OK:
            _LOGGER.warning(
                "WebIF returned HTTP %s while discovering stack codes",
                response.status_code,
            )
            return {}

        soup = BeautifulSoup(
            response.content,
            "html.parser",
        )

        codes: dict[str, str] = {}

        for link in _find_tags(soup, "a"):
            h5 = link.find("h5")
            href = str(link.get("href", ""))
            stack_values = parse_qs(urlparse(href).query).get("stack")

            if h5 is None or not stack_values or "," not in stack_values[0]:
                continue

            label = h5.text.strip()
            category = NAV_LABEL_TO_CATEGORY.get(label)

            if category is None:
                _LOGGER.debug(
                    "Ignoring unmapped WebIF Info menu entry: %r",
                    label,
                )
                continue

            codes[category] = stack_values[0].rsplit(",", maxsplit=1)[-1].strip()

        _LOGGER.debug(
            "Discovered WebIF stack codes (token '%s'): %s",
            self._token,
            codes,
        )

        if not codes:
            _LOGGER.warning(
                "Could not discover any category codes from the Info menu. "
                "The token '%s' is likely wrong for this device, or login failed.",
                self._token,
            )
        else:
            self._stats["successes"] += 1

        return codes

    async def _ensure_discovery(self, *, force: bool = False) -> None:
        """Ensure device token and category stack codes have been discovered."""
        if force:
            self._token = None
            self._stack_codes = {}

        if not self._token:
            detected_token = await self._autodetect_token()
            if not detected_token:
                msg = "Could not autodetect WebIF token from /settings_export.html"
                raise McuResourceError(msg)
            self._token = detected_token
            await self._save_state()

        if not self._stack_codes:
            self._stack_codes = await self._discover_stack_codes()
            if not self._stack_codes:
                self._token = None
                await self._save_state()
                msg = "Could not discover WebIF stack codes from Info menu"
                raise McuResourceError(msg)
            await self._save_state()

    async def discover(self, *, force: bool = False) -> dict[str, str]:
        """Return discovered category stack codes, persisting them to state.

        Reuses persisted stack codes from ``lwp_state.json`` unless ``force``
        is ``True`` or no stack codes have been discovered yet.
        """
        async with self._update_lock:
            self._requests_sent = 0
            self._budget_active = True
            try:
                if not self._initialized:
                    await self._load_state()
                await self._ensure_discovery(force=force)
            except CooldownActiveError:
                raise
            except Exception:
                await self._close_client()
                raise
            finally:
                self._budget_active = False

            return {
                self._from_raw_category(raw_category): code
                for raw_category, code in self._stack_codes.items()
            }

    def _to_raw_category(self, category: str) -> str:
        """Convert a caller category name to the internal raw WebIF name."""
        if self._normalized:
            return denormalize_webif_category(category)
        return category

    def _from_raw_category(self, raw_category: str) -> str:
        """Convert an internal raw WebIF category name to the caller format."""
        if self._normalized:
            return normalize_webif_category(raw_category)
        return raw_category

    def _resolve_stack_code(self, raw_category: str) -> str | None:
        """Look up a category stack code with Heizkreis -> Heizkreis1 fallback."""
        code = self._stack_codes.get(raw_category)
        if code is None and raw_category == "Heizkreis":
            return self._stack_codes.get("Heizkreis1")
        return code

    async def _handle_failed_cycle(
        self,
        requested: list[str],
        cycle_integrity_failures: int,
    ) -> NoReturn:
        """Invalidate discovery state on repeated integrity failures and raise."""
        if requested and (
            (len(requested) > 1 and cycle_integrity_failures == len(requested))
            or self._consecutive_integrity_failures
            >= MAX_CONSECUTIVE_INTEGRITY_FAILURES
        ):
            _LOGGER.warning(
                "Invalidating WebIF token and stack codes after repeated "
                "integrity failures (%d consecutive)",
                self._consecutive_integrity_failures,
            )
            self._stack_codes = {}
            self._token = None
            self._consecutive_integrity_failures = 0
            await self._save_state()

        msg = f"All requested WebIF categories failed: {requested}"
        raise McuResourceError(msg)

    def _build_batches(self, requested: list[str]) -> list[list[str]]:
        """Group requested categories into safe stacked batches.

        The heat pump section stays in its own single-category batch because it
        has substantially more entries than other sections; remaining categories
        are stacked together in caller order.
        """
        hp_category = "heat_pump" if self._normalized else "Waermepumpe"
        other = [cat for cat in requested if cat != hp_category]
        batches: list[list[str]] = []
        if other:
            batches.append(other)
        if hp_category in requested:
            batches.append([hp_category])
        return batches

    async def _poll_requested(
        self,
        requested: list[str],
        info_header: str,
        *,
        use_stack: bool,
    ) -> tuple[dict[str, dict[str, str | None]], int]:
        """Fetch all requested categories (stacked or individually) and update cache."""
        cycle_results: dict[str, dict[str, str | None]] = {}
        cycle_integrity_failures = 0

        batches = (
            self._build_batches(requested)
            if use_stack
            else [[category] for category in requested]
        )

        for batch in batches:
            prev_integrity = self._consecutive_integrity_failures
            if len(batch) == 1:
                section_data = await self._fetch_category_data(batch[0], info_header)
                fetched: dict[str, dict[str, str | None]] = (
                    {batch[0]: section_data} if section_data else {}
                )
            else:
                fetched = await self._fetch_stacked_categories(batch, info_header)

            batch_integrity_delta = (
                self._consecutive_integrity_failures - prev_integrity
            )
            failed_in_batch = 0

            for category in batch:
                cat_data = fetched.get(category)
                if cat_data:
                    self._consecutive_integrity_failures = 0
                    self._values["Info"][category] = cat_data
                    cycle_results[category] = cat_data
                    self._stats["successes"] += 1
                else:
                    self._values["Info"].pop(category, None)
                    failed_in_batch += 1

            if failed_in_batch and batch_integrity_delta > 0:
                cycle_integrity_failures += failed_in_batch

        return cycle_results, cycle_integrity_failures

    async def update_all(
        self,
        categories: list[str] | None = None,
        *,
        force_rediscover: bool = False,
        stack: bool | None = None,
    ) -> dict[str, dict[str, str | None]]:
        """Fetch and update data categories from the heat pump.

        Categories use the normalized API names, for example
        ``heat_pump`` or ``statistics``. When ``categories`` is ``None``,
        only the categories discovered on this device are polled. Pass
        ``force_rediscover=True`` to ignore persisted token/stack codes and
        re-discover them from the device. Pass ``stack=True`` (or initialize
        with ``stack_requests=True``) to combine multiple non-``heat_pump``
        categories into a single stacked HTTP request.

        Returns a dict containing only the categories that succeeded during
        the current cycle. Any requested category that fails in this cycle is
        removed from the cached values so stale readings are not served via
        ``get_value()``. Raises ``McuResourceError`` if token autodetection
        fails, no stack codes can be discovered, or every requested category
        fails in the cycle.
        """
        explicit_requested = (
            self._validate_categories(categories) if categories is not None else None
        )

        use_stack = self._stack_requests if stack is None else stack

        async with self._update_lock:
            self._values.setdefault("Info", {})
            self._requests_sent = 0
            self._budget_active = True

            try:
                if not self._initialized:
                    await self._load_state()

                await self._ensure_discovery(force=force_rediscover)

                requested = (
                    explicit_requested
                    if explicit_requested is not None
                    else [
                        self._from_raw_category(raw_category)
                        for raw_category in self._stack_codes
                    ]
                )

                info_header = INFO_HEADER.format(
                    token=self._token,
                )

                cycle_results, cycle_integrity_failures = await self._poll_requested(
                    requested,
                    info_header,
                    use_stack=use_stack,
                )

                if not cycle_results:
                    await self._handle_failed_cycle(requested, cycle_integrity_failures)

                _LOGGER.debug(
                    "WebIF update cycle done (token='%s').",
                    self._token,
                )

                self._postprocess_values()

            except CooldownActiveError:
                raise

            except Exception as err:
                _LOGGER.warning(
                    "WebIF update failed: %s. Resetting connection.",
                    err,
                )
                await self._close_client()
                raise

            except asyncio.CancelledError:
                _LOGGER.debug(
                    "WebIF update task cancelled. Cleaning up connection.",
                )
                await self._close_client()
                raise

            finally:
                self._budget_active = False

            return {cat: dict(vals) for cat, vals in cycle_results.items()}

    async def _record_integrity_failure(self) -> None:
        """Record an integrity failure and apply the configured cooldown penalty."""
        self._stats["integrity_failures"] += 1
        self._consecutive_integrity_failures += 1
        if self._cooldown_delay > 0:
            self._cooldown_until = time.monotonic() + self._cooldown_delay
            await self._save_state()

    async def _fetch_category_data(
        self,
        category: str,
        info_header: str,
    ) -> dict[str, str | None] | None:
        """Fetch and parse HTML data for a single WebIF category."""
        raw_category = self._to_raw_category(category)

        code = self._resolve_stack_code(raw_category)
        if code is None:
            _LOGGER.warning(
                "No discovered stack code for '%s'; skipping request",
                category,
            )
            return None

        url = f"/settings_export.html?stack={info_header},{code}"

        response = await self._request(
            "GET",
            url,
        )

        if response.status_code != HTTP_OK:
            _LOGGER.warning(
                "WebIF returned HTTP %s for '%s'; skipping this cycle",
                response.status_code,
                category,
            )
            return None

        soup = BeautifulSoup(
            response.content,
            "html.parser",
        )

        cols = _find_tags(soup, "div", class_="col-3")

        if len(cols) < MIN_DATA_COLUMNS:
            await self._record_integrity_failure()

            _LOGGER.warning(
                "Incomplete WebIF page for '%s': got %d column(s), "
                "expected at least %d. This just happens sometimes.",
                category,
                len(cols),
                MIN_DATA_COLUMNS,
            )

            return None

        section_data = self._get_values(cols[2])
        found = len(section_data)
        expected = EXPECTED_COUNTS.get(raw_category, 0)

        if found == 0:
            await self._record_integrity_failure()

            _LOGGER.warning(
                "No values parsed for '%s' (token '%s'); skipping",
                category,
                self._token,
            )

            return None

        if expected and found != expected:
            _LOGGER.debug(
                "Section [%s]: %d entries (reference device has %d); "
                "keeping all parsed values",
                category,
                found,
                expected,
            )

        return section_data

    async def _fetch_stacked_categories(
        self,
        categories: list[str],
        info_header: str,
    ) -> dict[str, dict[str, str | None]]:
        """Fetch and parse multiple categories in a single stacked WebIF request."""
        present: list[tuple[str, str, str]] = []
        for category in categories:
            raw_category = self._to_raw_category(category)
            code = self._resolve_stack_code(raw_category)
            if code is None:
                _LOGGER.warning(
                    "No discovered stack code for '%s'; skipping in stacked request",
                    category,
                )
                continue
            present.append((category, raw_category, code))

        if not present:
            return {}

        if len(present) == 1:
            single_cat = present[0][0]
            single_data = await self._fetch_category_data(single_cat, info_header)
            return {single_cat: single_data} if single_data else {}

        stack_string = ",".join([info_header, *(code for _, _, code in present)])
        response = await self._request(
            "GET",
            f"/settings_export.html?stack={stack_string}",
        )

        if response.status_code != HTTP_OK:
            _LOGGER.warning(
                "WebIF returned HTTP %s for stacked request %s; skipping this cycle",
                response.status_code,
                [cat for cat, _, _ in present],
            )
            return {}

        soup = BeautifulSoup(response.content, "html.parser")
        cols = _find_tags(soup, "div", class_="col-3")
        required_cols = (MIN_DATA_COLUMNS - 1) + len(present)

        if len(cols) < required_cols:
            await self._record_integrity_failure()
            _LOGGER.warning(
                "Incomplete stacked WebIF page for %s: got %d column(s), "
                "expected at least %d (device firmware may not support stacking).",
                [cat for cat, _, _ in present],
                len(cols),
                required_cols,
            )
            return {}

        results: dict[str, dict[str, str | None]] = {}
        for idx, (category, raw_category, _) in enumerate(present):
            section_data = self._get_values(cols[idx + (MIN_DATA_COLUMNS - 1)])
            found = len(section_data)
            expected = EXPECTED_COUNTS.get(raw_category, 0)

            if found == 0:
                await self._record_integrity_failure()
                _LOGGER.warning(
                    "No values parsed for '%s' in stacked response (token '%s'); "
                    "skipping",
                    category,
                    self._token,
                )
                continue

            if expected and found != expected:
                _LOGGER.debug(
                    "Section [%s]: %d entries (reference device has %d); "
                    "keeping all parsed values",
                    category,
                    found,
                    expected,
                )

            results[category] = section_data

        return results

    async def update_all_mock(
        self,
        categories: list[str] | None = None,
    ) -> dict[str, dict[str, str | None]]:
        """Return realistic data from a provided sample without polling.

        Categories use the normalized API names.
        """
        requested = self._validate_categories(categories)

        _LOGGER.debug(
            "Returning static mock data for development.",
        )

        mock_data = self._get_mock_data()
        self._values.setdefault("Info", {})

        for category in requested:
            raw_category = self._to_raw_category(category)
            raw_section_data = mock_data.get(raw_category, {})
            section_data = self._normalize_values(raw_section_data)
            self._values["Info"][category] = section_data

        self._postprocess_values()
        return {cat: dict(self._values["Info"][cat]) for cat in requested}

    def _validate_categories(
        self,
        categories: list[str] | None,
    ) -> list[str]:
        """Validate requested category names for the active mode."""
        valid_categories = (
            list(WEBIF_CATEGORY_MAP.values())
            if self._normalized
            else list(WEBIF_CATEGORY_MAP.keys())
        )
        requested = categories if categories is not None else valid_categories
        for category in requested:
            if category not in valid_categories:
                msg = (
                    f"Invalid category '{category}'. Valid options: {valid_categories}"
                )
                raise ValueError(msg)
        return requested

    def _get_mock_data(self) -> dict[str, dict[str, str]]:
        """Return the real-world raw WebIF data sample."""
        heating_circuit_sample = {
            "Außentemperatur": "24.5",
            "AT Mittelwert": "25.0",
            "AT Langzeitwert": "25.5",
            "Raumsolltemperatur": "16.0",
            "Vorlaufsolltemperatur": "--",
            "Vorlauftemperatur": "62.0",
        }
        return {
            **{
                name: dict(heating_circuit_sample)
                for name in (
                    "Heizkreis",
                    "Heizkreis1",
                    "Heizkreis2",
                    "Heizkreis3",
                    "Heizkreis4",
                    "Heizkreis5",
                )
            },
            "Waermepumpe": {
                "Betrieb": "PV Optimierung",
                "Störmeldung": "--",
                "Warmwassertemperatur": "53.0",
                "Leistungsanforderung": "100",
                "Solltemperatur": "59.5",
                "Anforderung": "4.3",
                "Schaltdifferenz dynamisch": "5.0",
                "Vorlauftemperatur": "63.0",
                "Rücklauftemperatur": "57.5",
                "Drehzahl Pumpe M1": "80",
                "Volumenstrom": "1.7",
                "Stellung Umschaltventil": "Warmwasser",
                "Version WWP-SG": "V3.0",
                "Version WWP-EC WBB": "V5.3",
                "Soll Leistung": "9.9",
                "Ist Leistung": "9.6",
                "Expansionsventil AG Eintr": "46.0",
                "Luftansaugtemperatur": "24.5",
                "Wärmetauscher AG Austrit": "15.0",
                "Verdichtersauggastemp.": "23.0",
                "EVI Sauggastemperatur": "57.5",
                "Kältemittel IG Austritt": "54.0",
                "Ölsumpftemperatur": "41.5",
                "Druckgastemperatur": "95.0",
                "Niederdruck": "10.3",
                "Verdampfungstemperatur": "11.5",
                "Hochdruck": "39.1",
                "Kondensationstemperatur": "62.0",
                "Mitteldruck": "20.8",
                "Sättigungstemperatur EVI": "36.0",
                "Überhitzung Heizen": "3.0",
                "Öffnungsgrad EXV Heizen": "22",
                "Überhitzung Verdichter": "11.0",
                "Öffnungsgrad EXV Kühlen": "0",
                "Überhitzung EVI": "21.5",
                "Öffnungsgrad EVI": "48",
                "Betriebsstd. Verdichter": "7704",
                "Schaltspiele Verdichter": "3712",
                "Schaltspiele Abtauen": "1490",
                "Verdichter": "5013",
                "Außengerät Variante": "RMHA-10",
            },
            "2WEZ": {
                "Status": "0",
                "Status E-Heizung 1": "Aus",
                "Status E-Heizung 2": "Aus",
                "Betriebsstunden E1": "106",
                "Betriebsstunden E2": "71",
                "Schaltspiele E1": "58",
                "Schaltspiele E2": "20",
            },
            "Statistik": {
                "th. Energie Heizen Tag": "1.630",
                "th. Energie WW Tag": "5.498",
                "th. Energie gesamt Tag": "7.129",
                "elektrische Energie Tag": "1.882",
                "th. Energie Heizen Monat": "3.832",
                "th. Energie WW Monat": "42.393",
                "th. Energie gesamt Monat": "46.226",
                "elektrische Energie Monat": "14.420",
                "th. Energie Heizen Jahr": "8474.162",
                "th. Energie WW Jahr": "1594.194",
                "th. Energie gesamt Jahr": "10068.356",
                "elektrische Energie Jahr": "3157.207",
            },
        }

    def _get_values(self, soup: Tag) -> dict[str, str | None]:
        """Parse and normalize parameter names and values from HTML."""
        soup_links = _find_tags(soup, "div", class_="nav-link browseobj")

        values: dict[str, str | None] = {}

        for item in soup_links:
            h5_tag = item.find("h5")

            if not h5_tag or not h5_tag.text:
                continue

            raw_key = h5_tag.text.strip()
            if self._normalized:
                key = WEBIF_KEY_MAP.get(raw_key)
                if key is None:
                    if raw_key not in self._warned_unknown_keys:
                        self._warned_unknown_keys.add(raw_key)
                        _LOGGER.warning(
                            "Unknown WebIF key %r in section; skipping",
                            raw_key,
                        )
                    continue
            else:
                key = raw_key

            raw_value = "".join(
                item.find_all(
                    string=True,
                    recursive=False,
                ),
            )
            values[key] = _normalize_raw_value(
                raw_value,
                keep_dash=not self._normalized,
            )

        return values

    def _normalize_values(
        self,
        values: dict[str, str],
    ) -> dict[str, str | None]:
        """Normalize raw WebIF parameter names and values for the active mode."""
        result: dict[str, str | None] = {}

        for key, value in values.items():
            if self._normalized:
                try:
                    target_key = normalize_webif_key(key)
                except WeishauptWebifError:
                    _LOGGER.exception("Unknown WebIF mock key: %r", key)
                    raise
            else:
                target_key = key

            result[target_key] = _normalize_raw_value(
                value,
                keep_dash=not self._normalized,
            )

        return result

    def _postprocess_values(self) -> None:
        """Safely clean up parsed values after fetching."""
        _LOGGER.debug(
            "Starting post processing of values",
        )

        info = self._values.get(
            "Info",
            {},
        )

        if self._normalized:
            hp_category = "heat_pump"
            actual_key = "actual_power"
            target_key = "target_power"
            request_key = "request"
        else:
            hp_category = "Waermepumpe"
            actual_key = "Ist Leistung"
            target_key = "Soll Leistung"
            request_key = "Anforderung"

        wp_info = info.get(hp_category)

        if not wp_info:
            _LOGGER.debug(
                "Category '%s' not available; skipping post-processing.",
                hp_category,
            )
            return

        if wp_info.get(actual_key) == "Aus":
            _LOGGER.debug(
                "Setting %s to 0",
                actual_key,
            )
            wp_info[actual_key] = "0"

        if wp_info.get(target_key) == "Aus":
            _LOGGER.debug(
                "Setting %s to 0",
                target_key,
            )
            wp_info[target_key] = "0"

        if request_key in wp_info and wp_info[request_key] in (None, "--"):
            _LOGGER.debug(
                "Setting %s to 0",
                request_key,
            )
            wp_info[request_key] = "0"

    def get_value(
        self,
        category: str,
        key: str,
    ) -> str | None:
        """Return a cached value for the given category and parameter key.

        Use raw German names (e.g. ``"Waermepumpe"``, ``"Vorlauftemperatur"``)
        when ``normalized=False`` (default), or normalized English names
        (e.g. ``"heat_pump"``, ``"flow_temperature"``) when ``normalized=True``.

        :param category: Category name for the active mode.
        :param key: Parameter key for the active mode.
        :return: The stored value, or ``None`` if unavailable.
        """
        return (
            self._values.get(
                "Info",
                {},
            )
            .get(
                category,
                {},
            )
            .get(key)
        )


def normalize_webif_category(category: str) -> str:
    """Convert a raw WebIF category to its normalized API name."""
    try:
        return WEBIF_CATEGORY_MAP[category]
    except KeyError as err:
        msg = f"Unknown WebIF category: {category!r}"
        raise WeishauptWebifError(msg) from err


def denormalize_webif_category(category: str) -> str:
    """Convert a normalized API category to its raw WebIF name."""
    try:
        return _REVERSE_CATEGORY_MAP[category]
    except KeyError as err:
        msg = f"Unknown normalized WebIF category: {category!r}"
        raise WeishauptWebifError(msg) from err


def normalize_webif_key(key: str) -> str:
    """Convert a raw WebIF parameter name to its normalized API name."""
    try:
        return WEBIF_KEY_MAP[key]
    except KeyError as err:
        msg = f"Unknown WebIF key: {key!r}"
        raise WeishauptWebifError(msg) from err
