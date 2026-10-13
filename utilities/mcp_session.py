"""
Per-user MCP connection + agent for the hosted Tableau MCP.

Each chat request opens a short-lived Streamable HTTP connection to
mcp.tableau.com whose transport carries THAT user's OAuth bearer token (via
PerUserBearerAuth), so Tableau enforces the signed-in user's own permissions.
The connection is opened and closed within the request's SSE generator — the
same task — which keeps isolation correct and avoids anyio cross-task teardown
hazards. (A warm per-user cache is a possible future optimization.)

Conversation memory is preserved by a single process-global InMemorySaver passed
in by the caller, keyed by thread_id — independent of these rebuilt agents.
"""

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Optional

import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared._httpx_utils import create_mcp_http_client
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.prebuilt import create_react_agent
from langgraph.prebuilt.tool_node import ToolNode

from utilities import oauth_client
from utilities.prompt import AGENT_SYSTEM_PROMPT
from utilities.token_store import TokenRecord, get_tokens, put_tokens

logger = logging.getLogger(__name__)

# Per-sid refresh locks so concurrent requests don't stampede the token endpoint.
_refresh_locks: dict[str, asyncio.Lock] = {}


def _refresh_lock(sid: str) -> asyncio.Lock:
    lock = _refresh_locks.get(sid)
    if lock is None:
        lock = asyncio.Lock()
        _refresh_locks[sid] = lock
    return lock


def apply_token_response(sid: str, resp: dict, fallback_refresh: str = "") -> TokenRecord:
    """Build/replace a TokenRecord from an OAuth token response and store it.

    Used both by the /oauth/callback (initial code exchange) and by refresh.
    Tableau may rotate the refresh_token; we persist the new one (falling back
    to the prior refresh_token if the response omits it).
    """
    access = resp["access_token"]
    refresh = resp.get("refresh_token") or fallback_refresh or ""
    expires_in = int(resp.get("expires_in", 3600))
    record = TokenRecord(
        sid=sid,
        access_token=access,
        refresh_token=refresh,
        expires_at=time.time() + expires_in,
        scope=resp.get("scope", ""),
        user_key=oauth_client.decode_user_key(access),
    )
    put_tokens(record)
    return record


async def ensure_fresh_token(sid: str, force: bool = False) -> Optional[str]:
    """Return a valid access token for `sid`, refreshing if near expiry/forced.

    Returns None when there is no session or the refresh fails (caller should
    treat that as "needs interactive re-login").
    """
    record = get_tokens(sid)
    if not record:
        return None
    if not force and not record.needs_refresh():
        return record.access_token
    if not record.refresh_token:
        return None

    async with _refresh_lock(sid):
        # Re-check inside the lock: another request may have refreshed already.
        record = get_tokens(sid)
        if not record:
            return None
        if not force and not record.needs_refresh():
            return record.access_token
        try:
            resp = await oauth_client.refresh_tokens(record.refresh_token)
        except Exception as exc:  # noqa: BLE001 - surface as re-login
            logger.warning("Token refresh failed for session: %s", exc)
            return None
        updated = apply_token_response(sid, resp, fallback_refresh=record.refresh_token)
        return updated.access_token


class PerUserBearerAuth(httpx.Auth):
    """httpx.Auth that injects the user's bearer token and refreshes on 401.

    httpx's sync `auth_flow` can't await, so we implement `async_auth_flow`
    (the streamable HTTP client uses an async transport).
    """

    def __init__(self, sid: str):
        self.sid = sid

    async def async_auth_flow(self, request):
        record = get_tokens(self.sid)
        token = record.access_token if record else ""
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            new_token = await ensure_fresh_token(self.sid, force=True)
            if new_token:
                request.headers["Authorization"] = f"Bearer {new_token}"
                yield request


def _diagnostic_http_client_factory(headers=None, timeout=None, auth=None):
    """Build the MCP HTTP client, adding a hook that logs the body of any 4xx/5xx
    response from the MCP endpoint (so a bare '403 Forbidden' reveals Tableau's
    actual reason). Diagnostics only."""
    client = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)

    async def _log_errors(response):
        if response.status_code >= 400:
            try:
                body = await response.aread()
                text = body.decode("utf-8", "replace")[:600]
            except Exception:
                text = "<unreadable body>"
            # Which JSON-RPC call failed? (initialize / tools/list / tools/call …)
            try:
                req_body = (response.request.content or b"").decode("utf-8", "replace")[:300]
            except Exception:
                req_body = "<unreadable request>"
            sid_hdr = response.request.headers.get("mcp-session-id", "<none>")
            logger.error(
                "MCP HTTP %s %s -> %s | mcp-session-id=%s | request: %s | response body: %s",
                response.request.method, response.request.url, response.status_code,
                sid_hdr, req_body, text,
            )

    client.event_hooks.setdefault("response", []).append(_log_errors)
    return client


@asynccontextmanager
async def open_agent(mcp_url: str, llm, saver, auth: Optional[httpx.Auth] = None):
    """Open an MCP connection and yield a react agent bound to it.

    The connection is torn down when the context exits (i.e. when the request's
    streaming generator finishes). `llm` and `saver` are the shared singletons
    built once at startup.

    `auth` is a PerUserBearerAuth for the hosted MCP (per-user OAuth), or None
    for a local/self-hosted MCP that needs no authentication (local dev mode).
    """
    logger.info("Opening MCP connection to %s (auth=%s)", mcp_url, "bearer" if auth else "none")
    async with streamablehttp_client(
        mcp_url, auth=auth, httpx_client_factory=_diagnostic_http_client_factory
    ) as (read, write, _get_session_id):
        async with ClientSession(read, write) as session:
            logger.info("MCP transport open; initializing session...")
            await session.initialize()
            logger.info("MCP session initialized; loading tools...")
            mcp_tools = await load_mcp_tools(session)
            logger.info("Loaded %d MCP tools from %s", len(mcp_tools), mcp_url)
            tool_node = ToolNode(mcp_tools, handle_tool_errors=True)
            agent = create_react_agent(
                model=llm,
                tools=tool_node,
                prompt=AGENT_SYSTEM_PROMPT,
                checkpointer=saver,
            )
            yield agent
