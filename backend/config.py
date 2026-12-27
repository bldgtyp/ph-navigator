"""Centralized settings — Pydantic v2 Settings.

Every config value is a field here; no `os.getenv` calls anywhere
else in the codebase. Reads from `backend/.env` in local dev and
from process env in production (env vars win on conflict).
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Auth
    app_version: str = "0.1.0"
    environment: str = "development"
    git_sha: str = ""
    render_instance_id: str = ""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "console"
    log_sql: bool = False
    log_sample_health: bool = False
    session_lifetime_minutes: int = 480
    # Throttle for the per-request sessions.last_seen_at / expires_at UPDATE.
    # The response cookie's expires_at is recomputed on every authenticated
    # response; the DB row's expires_at only advances when this throttle
    # fires, so the gap between cookie and DB expires_at is bounded by this
    # value. 0 disables throttling; UPDATE on every authenticated request.
    session_touch_throttle_seconds: int = 60
    session_cookie_name: str = "phn_session"
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    # App-only custom header required on admin user-management mutations, on top
    # of the global Origin allow-list (defense-in-depth CSRF). The frontend API
    # client sends it on every request; the backend enforces it for the
    # `/api/v1/admin/` surface. See features/shared/middleware.py.
    csrf_header_name: str = "X-PHN-CSRF"

    # Admin user-management account tokens (invite / password-reset). Lifetimes
    # were locked in admin-user-management Phase 00; they are Settings fields so
    # they can be tuned without a migration.
    account_invite_token_ttl_hours: int = 168  # 7 days
    account_reset_token_ttl_minutes: int = 30
    # Keyed-hash secret for account tokens. Raw tokens are never stored; the DB
    # holds HMAC-SHA256(secret, raw). Must be set (sync: false) in production so
    # a DB-only reader cannot forge a usable token from a stolen hash. Empty in
    # local/test falls back to an unkeyed digest, which is fine off-production.
    account_token_secret: str = ""
    # Canonical frontend base URL used to build invite/reset links. Links are
    # always built from this configured value, never from the request Host, so a
    # spoofed Host header cannot point a recovery link at an attacker origin.
    frontend_base_url: str = "http://localhost:5173"
    password_argon2_time_cost: int = 3
    password_argon2_memory_cost: int = 65536
    password_argon2_parallelism: int = 4
    # Public login governance. The route equalizes known/unknown-user timing
    # with Argon2, so reject excess work before password verification or audit
    # writes. In-process limits match the single-instance deployment model.
    login_rate_limit_enabled: bool = True
    login_rate_limit_per_ip_per_minute: int = 20
    login_rate_limit_per_account_per_minute: int = 10
    login_password_verify_concurrency_limit: int = 4
    # Public agent device-flow endpoints are intentionally Origin-exempt because
    # they run outside a browser session. Bound their per-IP request budgets.
    agent_device_rate_limit_enabled: bool = True
    agent_device_start_per_ip_per_minute: int = 10
    agent_device_poll_per_ip_per_minute: int = 120

    # Database
    database_url: str = Field(default="postgresql://phn:phn_local_only@localhost:5433/ph_navigator_v2")
    database_pool_min_size: int = 2
    database_pool_max_size: int = 10
    database_pool_timeout_seconds: float = 10.0
    slow_query_ms: float = 500.0
    project_document_max_body_bytes: int = 8 * 1024 * 1024

    # Object storage (R2)
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    # Local/dev default. Production overrides this to `ph-navigator-prod` in
    # render.prod.yaml; optional recreated staging also uses ph-navigator-v2-dev.
    r2_bucket: str = "ph-navigator-v2-dev"
    r2_endpoint_url: str = ""
    # Explicit guard + audit identity for operator-only licensed dataset CLIs.
    phn_datasets_allow_production: bool = False
    phn_datasets_applied_by: str = "local-cli"
    asset_signed_url_ttl_preview_seconds: int = 15 * 60
    asset_signed_url_ttl_download_seconds: int = 60 * 60
    asset_thumbnail_render_timeout_seconds: int = 10
    asset_heic_conversion_timeout_seconds: int = 10
    asset_max_file_size_mb_hard_cap: int = 100

    # Project location geodata
    location_derive_timeout_seconds: float = 4.0
    epw_catalog_urls: str = ""

    # Future at-rest field encryption. Not used by TB-01 session cookies,
    # which are opaque pointers to rows in the sessions table.
    fernet_secret_key: str = ""

    # Grasshopper Data API (`/api/v1/gh`). Anonymous GETs are allowed, so the
    # router carries its own per-IP rate limit (V2 has no global limiter). The
    # limiter is a single-instance in-process fixed window — deliberately
    # minimal; do not build distributed limiting. Disabled in the test suite
    # (conftest sets GH_API_RATE_LIMIT_ENABLED=false) so shared IPs don't 429.
    gh_api_rate_limit_enabled: bool = True
    gh_api_rate_limit_per_minute: int = 30

    # CORS — comma-separated origins in env, list at use site
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"

    # MCP resource-server metadata for Streamable HTTP clients.
    mcp_issuer_url: str = "http://localhost:8000"
    mcp_resource_server_url: str = "http://localhost:8000/mcp"
    mcp_enable_dns_rebinding_protection: bool = True
    mcp_allowed_hosts: str = ""
    mcp_allowed_origins: str = ""
    render_external_url: str = ""
    render_external_hostname: str = ""

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def cors_origins_set(self) -> frozenset[str]:
        return frozenset(self.cors_origins_list)

    @property
    def max_request_body_bytes(self) -> int:
        """Twice the document cap, so a write as large as the biggest document fits.

        The cap measures compact JSON, which is how browsers and MCP clients send it; the
        rest is headroom for spacing, escapes and the call itself. Indented JSON can use all of it when
        the document is near the cap. Derived, so raising the cap cannot leave this behind.
        """
        return 2 * self.project_document_max_body_bytes

    @property
    def mcp_allowed_hosts_list(self) -> list[str]:
        local_hosts = ["localhost:*", "127.0.0.1:*", "[::1]:*"]
        configured_hosts = _comma_separated(self.mcp_allowed_hosts)
        derived_hosts = [
            host
            for url in [self.mcp_issuer_url, self.mcp_resource_server_url, self.render_external_url]
            for host in _url_host_patterns(url)
        ]
        render_hostname_patterns = _hostname_patterns(self.render_external_hostname)
        return _dedupe([*local_hosts, *configured_hosts, *derived_hosts, *render_hostname_patterns])

    @property
    def mcp_allowed_origins_list(self) -> list[str]:
        local_origins = ["http://localhost:*", "http://127.0.0.1:*"]
        configured_origins = _comma_separated(self.mcp_allowed_origins)
        derived_origins = [
            _url_origin(url) for url in [self.mcp_issuer_url, self.mcp_resource_server_url, *self.cors_origins_list]
        ]
        return _dedupe([*local_origins, *configured_origins, *derived_origins])

    @property
    def session_cookie_secure(self) -> bool:
        return self.environment not in {"development", "test", "local"}


def _comma_separated(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _url_netloc(value: str) -> str | None:
    parsed = urlparse(value)
    return parsed.netloc or None


def _url_host_patterns(value: str) -> list[str]:
    parsed = urlparse(value)
    if not parsed.netloc:
        return []
    if parsed.port is not None or parsed.hostname is None:
        return [parsed.netloc]
    return [parsed.netloc, f"{parsed.hostname}:*"]


def _hostname_patterns(value: str) -> list[str]:
    hostname = value.strip()
    if not hostname:
        return []
    if ":" in hostname:
        return [hostname]
    return [hostname, f"{hostname}:*"]


def _url_origin(value: str) -> str | None:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def _dedupe(values: list[str | None]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        if value is None or value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped


settings = Settings()
