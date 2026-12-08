"""
OAuth 2.1 (PKCE, public client) helper for the hosted Tableau MCP at mcp.tableau.com.

The hosted MCP is an OAuth-protected resource. Its auth server is Tableau SSO
(https://sso.online.tableau.com). Key facts discovered from the live metadata:

  - authorization_endpoint: https://sso.online.tableau.com/oauth2/authorize
  - token_endpoint:         https://sso.online.tableau.com/oauth2/token
  - PKCE S256 required; public clients allowed (token_endpoint_auth_method "none")
  - grant types: authorization_code, refresh_token
  - NO dynamic client registration. Instead the auth server supports a
    Client ID Metadata Document (CIMD): the client_id IS a public HTTPS URL that
    serves a JSON document describing this client. See client_metadata_document().

This module owns the token lifecycle (authorize URL, code exchange, refresh) via
a small httpx-based implementation. We deliberately do NOT use mcp's
OAuthClientProvider, which is built around dynamic client registration and a
blocking CLI-style redirect/callback — the wrong shape for a multi-user web app
where we own the /oauth/* routes.

Only the chat agent's MCP transport uses this. Embedding/catalog/VDS keep using
the connected-app HS256 JWT (see utilities/embed_token.py, utilities/tableau_rest.py).
"""

import base64
import hashlib
import logging
import os
import secrets
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# Hosted MCP endpoint the chat agent connects to.
MCP_URL = os.getenv("TABLEAU_MCP_URL", "https://mcp.tableau.com").rstrip("/")

# Verified fallbacks used when live discovery fails (see get_metadata()).
_FALLBACK_AUTHORIZE = "https://sso.online.tableau.com/oauth2/authorize"
_FALLBACK_TOKEN = "https://sso.online.tableau.com/oauth2/token"
_FALLBACK_ISSUER = "https://sso.online.tableau.com"

# Read-oriented MCP scopes the chat agent needs. Override with OAUTH_SCOPES
# (space-delimited). Includes mcp_site_settings:read + entitlements:read, which
# the server appears to need to establish a session (it reads site settings to
# decide which tools to expose). If Tableau does not return a refresh_token with
# these, try adding "offline_access".
_DEFAULT_SCOPES = (
    "tableau:mcp:datasource:read "
    "tableau:mcp:workbook:read "
    "tableau:mcp:view:read "
    "tableau:mcp:view:download "
    "tableau:mcp:content:read "
    "tableau:mcp:pulse:read "
    "tableau:mcp:knowledge:read "
    "tableau:mcp_site_settings:read "
    "tableau:viz_data_service:read "
    "tableau:content:read "
    "tableau:views:download "
    "tableau:insights:read "
    "tableau:entitlements:read"
)

_HTTP_TIMEOUT = 30.0

# Cached discovery result: {"authorize": url, "token": url, "issuer": url}.
_metadata_cache: Optional[dict] = None


def app_base_url() -> str:
    """Public HTTPS base URL of this app (for redirect_uri + the CIMD client_id).

    Must be reachable by Tableau SSO. For local dev, point this at a tunnel
    (cloudflared/ngrok) via APP_BASE_URL.
    """
    return os.getenv("APP_BASE_URL", "").rstrip("/")


def redirect_uri() -> str:
    return f"{app_base_url()}/oauth/callback"


def client_id() -> str:
    """The OAuth client_id — a public HTTPS URL serving the CIMD JSON (default)."""
    explicit = os.getenv("OAUTH_CLIENT_ID", "").strip()
    if explicit:
        return explicit
    return f"{app_base_url()}/oauth/client-metadata.json"


def scopes() -> str:
    """Synchronous best-effort scope string (used by the CIMD doc).

    Priority: explicit OAUTH_SCOPES env override > the server's full advertised
    scope set (if discovery has run) > the static default. The hosted MCP
    requires ALL advertised scopes (incl. write/create) or it 403s with
    insufficient_scope, so we request the complete set.
    """
    env = os.getenv("OAUTH_SCOPES", "").strip()
    if env:
        return env
    if _metadata_cache and _metadata_cache.get("scopes_supported"):
        return " ".join(_metadata_cache["scopes_supported"])
    return _DEFAULT_SCOPES


async def effective_scopes() -> str:
    """Scopes actually requested at authorize time.

    Explicit OAUTH_SCOPES wins; otherwise request the server's FULL advertised
    scopes_supported set (the hosted MCP treats its entire advertised list as
    required and rejects tokens missing any of them).
    """
    env = os.getenv("OAUTH_SCOPES", "").strip()
    if env:
        return env
    meta = await get_metadata()
    supported = meta.get("scopes_supported") or []
    if supported:
        return " ".join(supported)
    return _DEFAULT_SCOPES


def client_metadata_document() -> dict:
    """The Client ID Metadata Document served at the client_id URL.

    Tableau SSO fetches this to learn the client's redirect_uris and auth method
    (there is no dynamic client registration). `client_id` MUST equal the URL
    this document is served from.
    """
    return {
        "client_id": client_id(),
        "client_name": "Tableau MCP Portal (Tabby)",
        "redirect_uris": [redirect_uri()],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": scopes(),
    }


def generate_pkce() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) for PKCE S256."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def new_state() -> str:
    return secrets.token_urlsafe(24)


async def get_metadata() -> dict:
    """Discover (and cache) the auth server's authorize/token endpoints.

    Follows the MCP flow: protected-resource metadata -> authorization server ->
    its oauth-authorization-server metadata. Falls back to the verified Tableau
    SSO endpoints if any step fails.
    """
    global _metadata_cache
    if _metadata_cache:
        return _metadata_cache

    authorize, token, issuer = _FALLBACK_AUTHORIZE, _FALLBACK_TOKEN, _FALLBACK_ISSUER
    scopes_supported: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, follow_redirects=True) as client:
            pr = await client.get(f"{MCP_URL}/.well-known/oauth-protected-resource")
            pr.raise_for_status()
            pr_data = pr.json()
            servers = pr_data.get("authorization_servers") or [_FALLBACK_ISSUER]
            issuer = (servers[0] or _FALLBACK_ISSUER).rstrip("/")
            scopes_supported = pr_data.get("scopes_supported") or []

            asm = await client.get(f"{issuer}/.well-known/oauth-authorization-server")
            asm.raise_for_status()
            data = asm.json()
            authorize = data.get("authorization_endpoint") or _FALLBACK_AUTHORIZE
            token = data.get("token_endpoint") or _FALLBACK_TOKEN
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
        logger.warning("OAuth discovery failed (%s); using verified fallbacks", exc)

    _metadata_cache = {"authorize": authorize, "token": token, "issuer": issuer,
                       "scopes_supported": scopes_supported}
    logger.info("OAuth metadata: %s", _metadata_cache)
    return _metadata_cache


async def build_authorize_url(state: str, challenge: str) -> str:
    """Build the Tableau SSO authorization URL for the auth-code + PKCE flow."""
    from urllib.parse import urlencode

    meta = await get_metadata()
    params = {
        "response_type": "code",
        "client_id": client_id(),
        "redirect_uri": redirect_uri(),
        "scope": await effective_scopes(),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # RFC 8707 resource indicator: bind the token's audience to the MCP
        # server, as required by the MCP authorization spec. Without this the
        # issued token may be rejected (401) by mcp.tableau.com.
        "resource": MCP_URL,
    }
    return f"{meta['authorize']}?{urlencode(params)}"


async def _token_request(form: dict) -> dict:
    """POST to the token endpoint (public client — no client secret)."""
    meta = await get_metadata()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, follow_redirects=True) as client:
        resp = await client.post(
            meta["token"],
            data=form,
            headers={"Accept": "application/json",
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Token endpoint error (HTTP {resp.status_code}): {resp.text[:300]}")
    return resp.json()


async def exchange_code(code: str, verifier: str) -> dict:
    """Exchange an authorization code for tokens. Returns the token response."""
    resp = await _token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": client_id(),
        "code_verifier": verifier,
        "resource": MCP_URL,
    })
    logger.info(
        "OAuth token exchanged (granted scopes: %s; aud=%s; refresh=%s)",
        resp.get("scope", "<none>"),
        decode_claims(resp.get("access_token", "")).get("aud"),
        "yes" if resp.get("refresh_token") else "no",
    )
    return resp


async def refresh_tokens(refresh_token: str) -> dict:
    """Exchange a refresh token for a fresh access (and possibly rotated refresh) token."""
    return await _token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id(),
        "resource": MCP_URL,
    })


def decode_claims(access_token: str) -> dict:
    """Best-effort decode of a JWT access token's claims (UNVERIFIED).

    Returns {} for opaque (non-JWT) tokens. For diagnostics + a display label
    only; never used for trust decisions.
    """
    try:
        parts = access_token.split(".")
        if len(parts) < 2:
            return {}
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        import json
        return json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, KeyError, TypeError):
        return {}


def decode_user_key(access_token: str) -> Optional[str]:
    """Best-effort stable user identifier from a JWT access token (unverified).

    Used only for a display label; thread ownership is bound to the session id.
    """
    claims = decode_claims(access_token)
    return claims.get("sub") or claims.get("user") or claims.get("username")
