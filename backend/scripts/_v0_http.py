"""Read-only, rate-paced HTTP access to the legacy V0 API and its file hosts.

The HTTP method alone is not treated as proof that a request is read-only.
The extractor may call only the route templates in ``ALLOWED_ROUTES``; each
handler was read and confirmed write-free before it was listed.
``build_v0_path`` is the only way to produce a V0 path, and the client only
ever issues GET with redirects disabled, so a mistyped or malformed
parameter cannot reach any other handler.

V0 is one small instance, and its limiter may key on a shared proxy address.
Requests are therefore strictly sequential, paced per route below each
route's own server-side limit, backed off on 429/5xx, and the whole run stops
if V0 keeps failing rather than hammering it.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

FORBIDDEN_ROUTE_WORDS: tuple[str, ...] = (
    "refresh",
    "connect",
    "create",
    "add",
    "update",
    "delete",
    "upload",
    "duplicate",
)


class RouteNotAllowed(Exception):
    """A V0 request fell outside the read-only allowlist."""


class V0Unhealthy(Exception):
    """V0 failed repeatedly; the run stops instead of adding load."""


@dataclass(frozen=True)
class AllowedRoute:
    name: str
    template: str
    params: tuple[str, ...]
    min_interval_s: float


ALLOWED_ROUTES: dict[str, AllowedRoute] = {
    route.name: route
    for route in (
        # Server limit 10/minute; stay well under it.
        AllowedRoute("airtable_table_records", "/air_table/{bt_number}/{table_key}", ("bt_number", "table_key"), 8.5),
        # Server limit 30/minute.
        AllowedRoute(
            "assembly_thermal_resistance", "/assembly/thermal-resistance/{assembly_id}", ("assembly_id",), 2.5
        ),
        # No server limit; cap at 2 requests per second.
        AllowedRoute("aperture_u_value", "/aperture/get-u-value/{aperture_id}", ("aperture_id",), 0.5),
    )
}


def _static_segments(template: str) -> list[str]:
    return [seg for seg in template.split("/") if seg and not seg.startswith("{")]


def assert_template_is_read_only(template: str) -> None:
    for segment in _static_segments(template):
        lowered = segment.lower()
        for word in FORBIDDEN_ROUTE_WORDS:
            if word in lowered:
                raise RouteNotAllowed(f"route template {template!r} contains forbidden word {word!r}")


for _route in ALLOWED_ROUTES.values():
    assert_template_is_read_only(_route.template)

_DIGITS = re.compile(r"^[0-9]+$")


def _encode_param(name: str, value: str | int) -> str:
    text = str(value)
    if name in ("assembly_id", "aperture_id"):
        if not _DIGITS.match(text):
            raise RouteNotAllowed(f"{name} must be an integer")
        return text
    if name == "bt_number":
        if not _DIGITS.match(text):
            raise RouteNotAllowed("bt_number must be digits")
        return text
    if name == "table_key":
        if not text or "/" in text or "\\" in text or text in (".", "..") or not text.isprintable():
            raise RouteNotAllowed("table_key is not a single safe path segment")
        return quote(text, safe="")
    raise RouteNotAllowed(f"unknown route parameter {name!r}")


def build_v0_path(route_name: str, **params: str | int) -> str:
    """Render an allowlisted route template; anything else raises ``RouteNotAllowed``."""
    route = ALLOWED_ROUTES.get(route_name)
    if route is None:
        raise RouteNotAllowed(f"route {route_name!r} is not in the read-only allowlist")
    if set(params) != set(route.params):
        raise RouteNotAllowed(f"route {route_name!r} takes exactly {route.params}")
    path = route.template
    for name in route.params:
        path = path.replace("{" + name + "}", _encode_param(name, params[name]))
    return path


@dataclass(frozen=True)
class FetchResult:
    status: int | None
    body: bytes | None
    error: str | None

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.body is not None


_RETRYABLE = frozenset({429, 500, 502, 503, 504})
MAX_5XX_RETRIES = 2
MAX_429_RETRIES = 4
ABORT_AFTER_CONSECUTIVE_FAILURES = 5


class PoliteV0Client:
    """Sequential GET-only client for the allowlisted V0 routes."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        backoff_s: float = 3.0,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(120.0, connect=15.0),
            follow_redirects=False,
            transport=transport,
        )
        self._sleep = sleep
        self._clock = clock
        self._backoff_s = backoff_s
        self._last_call: dict[str, float] = {}
        self._consecutive_failures = 0
        self.request_count = 0

    def close(self) -> None:
        self._http.close()

    def _pace(self, route: AllowedRoute) -> None:
        last = self._last_call.get(route.name)
        if last is not None:
            wait = route.min_interval_s - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_call[route.name] = self._clock()

    def get(self, route_name: str, **params: str | int) -> FetchResult:
        path = build_v0_path(route_name, **params)
        route = ALLOWED_ROUTES[route_name]
        server_errors = 0
        throttled = 0
        while True:
            self._pace(route)
            self.request_count += 1
            try:
                response = self._http.get(path)
            except httpx.HTTPError as exc:
                status, body, error = None, None, type(exc).__name__
            else:
                status, body, error = response.status_code, response.content, None
            if status == 429 and throttled < MAX_429_RETRIES:
                throttled += 1
                self._sleep(_retry_after(response) or self._backoff_s * 2**throttled)
                continue
            if (status is None or status in _RETRYABLE) and status != 429 and server_errors < MAX_5XX_RETRIES:
                server_errors += 1
                self._sleep(self._backoff_s * 3**server_errors)
                continue
            return self._settle(FetchResult(status, body if status == 200 else None, error or _error_text(status)))

    def _settle(self, result: FetchResult) -> FetchResult:
        if result.status == 429:
            return result
        if result.status is None or result.status >= 500:
            self._consecutive_failures += 1
            if self._consecutive_failures >= ABORT_AFTER_CONSECUTIVE_FAILURES:
                raise V0Unhealthy(f"{self._consecutive_failures} consecutive V0 requests failed; stopping the run")
        else:
            self._consecutive_failures = 0
        return result


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return min(float(value), 120.0) if value else None
    except ValueError:
        return None


def _error_text(status: int | None) -> str | None:
    return None if status == 200 else f"HTTP {status}"


# --------------------------------------------------------------------------- downloads

# Exact hosts, plus a domain whose subdomains are all allowed (Airtable's per-region file hosts).
DOWNLOAD_HOSTS: tuple[str, ...] = ("storage.googleapis.com", "dl.airtable.com")
DOWNLOAD_HOST_DOMAINS: tuple[str, ...] = ("airtableusercontent.com",)


def download_host_allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return False
    return host in DOWNLOAD_HOSTS or any(host == d or host.endswith(f".{d}") for d in DOWNLOAD_HOST_DOMAINS)


@dataclass(frozen=True)
class DownloadResult:
    status: int | None
    size: int
    sha256: str
    md5: str
    error: str | None

    @property
    def ok(self) -> bool:
        return self.error is None


class FileDownloader:
    """GET-only streaming downloader for public bucket and Airtable attachment URLs."""

    def __init__(
        self,
        max_file_bytes: int,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        min_interval_s: float = 0.25,
    ) -> None:
        self._http = httpx.Client(
            timeout=httpx.Timeout(300.0, connect=15.0), follow_redirects=True, transport=transport
        )
        self._max = max_file_bytes
        self._sleep = sleep
        self._interval = min_interval_s

    def close(self) -> None:
        self._http.close()

    def download(self, url: str, dest: Path) -> DownloadResult:
        """Stream ``url`` to ``dest`` via a ``.part`` file; ``dest`` appears only when complete."""
        if not download_host_allowed(url):
            return DownloadResult(None, 0, "", "", "download host not allowlisted")
        last: DownloadResult | None = None
        for attempt in range(MAX_5XX_RETRIES + 1):
            self._sleep(self._interval if attempt == 0 else 5.0 * 3**attempt)
            last = self._attempt(url, dest)
            if last.ok or (last.status is not None and last.status < 500 and last.status != 429):
                return last
        assert last is not None
        return last

    def _attempt(self, url: str, dest: Path) -> DownloadResult:
        part = dest.with_name(dest.name + ".part")
        sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
        try:
            with self._http.stream("GET", url) as response:
                if response.status_code != 200:
                    return DownloadResult(response.status_code, 0, "", "", f"HTTP {response.status_code}")
                if final := response.url:
                    if not download_host_allowed(str(final)):
                        return DownloadResult(response.status_code, 0, "", "", "redirected off the allowlisted hosts")
                with part.open("wb") as handle:
                    for chunk in response.iter_bytes(1 << 16):
                        size += len(chunk)
                        if size > self._max:
                            raise _TooLarge
                        sha.update(chunk)
                        md5.update(chunk)
                        handle.write(chunk)
        except _TooLarge:
            part.unlink(missing_ok=True)
            return DownloadResult(200, size, "", "", f"exceeds the {self._max}-byte per-file limit")
        except httpx.HTTPError as exc:
            part.unlink(missing_ok=True)
            return DownloadResult(None, 0, "", "", type(exc).__name__)
        part.replace(dest)
        return DownloadResult(200, size, sha.hexdigest(), md5.hexdigest(), None)


class _TooLarge(Exception):
    pass
