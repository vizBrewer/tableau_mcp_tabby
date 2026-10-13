# Web UI Libraries
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from fastapi.responses import HTMLResponse, StreamingResponse, Response, RedirectResponse, JSONResponse
from pydantic import BaseModel
from contextlib import asynccontextmanager

# LangChain / LangGraph
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

# Hosted-MCP (mcp.tableau.com) OAuth + agent plumbing. These are only exercised
# when OAuth is configured (APP_BASE_URL set); otherwise the app runs in local
# mode against a self-hosted MCP with no auth (see OAUTH_MODE below).
from utilities import oauth_client, token_store
from utilities.oauth_client import MCP_URL
from utilities.mcp_session import open_agent, PerUserBearerAuth, ensure_fresh_token, apply_token_response
from utilities.token_store import COOKIE_NAME, LoginState

# Set Local MCP Logging
from utilities.logging_config import setup_logging
logger = setup_logging("web_app.log")

# Message Formatter (the system prompt is applied inside utilities/mcp_session.py)
from utilities.chat import stream_agent_response
from utilities.model_provider import get_llm

# Tableau embedding: settings storage + connected-app JWT minting
from utilities.settings_store import (
    get_public_settings,
    save_settings,
    load_settings,
    get_signing_material,
    is_configured,
    derive_embedding_api_url,
    save_catalog,
    get_catalog,
    build_portal_projection,
    add_dashboards_to_group,
    get_examples,
    get_example,
    selected_example_key,
)
from utilities.embed_token import mint_embed_token
from utilities.tableau_rest import (
    fetch_catalog,
    fetch_view_preview,
    vds_query,
    vds_read_metadata,
    vds_distinct_values,
    fetch_workbook_connection_names,
)
import re
# LEGACY/TESTING: format_agent_response is commented out - uncomment if you need non-streaming endpoint
# from utilities.chat import format_agent_response

# Load Environment
import os
import json
from dotenv import load_dotenv

load_dotenv()

# Two operating modes:
#   OAUTH_MODE = True  -> hosted MCP (mcp.tableau.com) with per-user OAuth sign-in.
#                         Enabled by setting APP_BASE_URL (the app's public HTTPS
#                         base URL, needed for the OAuth client-metadata + redirect).
#   OAUTH_MODE = False -> local dev: connect to a self-hosted MCP with NO auth and
#                         NO sign-in (the original behavior). Nothing extra to set up.
OAUTH_MODE = bool(oauth_client.app_base_url())
# Self-hosted MCP endpoint used in local mode.
LOCAL_MCP_URL = os.getenv("TABLEAU_MCP_HTTP_URL", "http://localhost:3927/tableau-mcp")

def _static_html_response(filename: str) -> HTMLResponse:
    html = Path(f"static/{filename}").read_text(encoding="utf-8")
    return HTMLResponse(html)


def _index_html_response() -> HTMLResponse:
    return _static_html_response("index.html")

# Set Langfuse Tracing or local Tracing
callback_handler = None
_file_callback_handler_ctx = None  # Store context manager reference

if os.getenv("USE_LANGFUSE", "false").lower() == "true":
    from langfuse.langchain import CallbackHandler
    callback_handler = CallbackHandler()
elif os.getenv("USE_LANGFUSE", "false").lower() == "false":
    from langchain_core.callbacks import FileCallbackHandler
    os.makedirs(".logs", exist_ok=True)  # Ensure .logs directory exists
    # FileCallbackHandler will be entered as context manager in lifespan
    _file_callback_handler_ctx = FileCallbackHandler(filename=".logs/agent_trace.jsonl")
else:
    callback_handler = None
    _file_callback_handler_ctx = None


# Shared singletons built once at startup. Per-user MCP agents are created per
# request in /chat/stream, each bound to the signed-in user's OAuth bearer token
# (hosted MCP at mcp.tableau.com enforces that user's own Tableau permissions).
SHARED_LLM = None       # one stateless LLM instance, reused across all users
SHARED_SAVER = None     # one InMemorySaver: conversation memory keyed by thread_id
import uuid
# thread_id -> {"owner_sid": <session id>, "state": {}}. owner_sid binds a chat
# thread to the browser session that created it (cross-user isolation).
SESSION_STORE = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global SHARED_LLM, SHARED_SAVER, callback_handler, _file_callback_handler_ctx
    logger.info("Starting up application...")

    # Enter FileCallbackHandler context manager if using file-based callbacks
    if _file_callback_handler_ctx is not None:
        callback_handler = _file_callback_handler_ctx.__enter__()
        logger.info("FileCallbackHandler context entered")

    try:
        # The LLM and the conversation checkpointer are shared across all users.
        # The MCP connection is NOT global anymore: each chat request opens its
        # own connection to the hosted MCP with the user's bearer token.
        SHARED_LLM = get_llm()
        SHARED_SAVER = InMemorySaver()
        if OAUTH_MODE:
            logger.info("OAuth mode: per-user connections open per request against hosted MCP %s", MCP_URL)
        else:
            logger.info("Local mode (no OAuth): connections open per request against %s", LOCAL_MCP_URL)
        yield
    except Exception as e:
        logger.error(f"Failed to initialize application: {e}")
        raise
    finally:
        # Exit FileCallbackHandler context manager on shutdown
        if _file_callback_handler_ctx is not None:
            _file_callback_handler_ctx.__exit__(None, None, None)
            logger.info("FileCallbackHandler context exited")

# Create FastAPI app with lifespan
app = FastAPI(
    title="Tableau AI Chat", 
    description="Simple AI chat interface for Tableau data",
    lifespan=lifespan
)

# Serve static files (HTML, CSS, JS)
app.mount("/static", StaticFiles(directory="static"), name="static")

# Request/Response models
class ChatRequest(BaseModel):
    message: str
    thread_id: str

class ChatResponse(BaseModel):
    response: str





# ── OAuth 2.1 (PKCE) sign-in for the hosted Tableau MCP ─────────────────────
# Each visitor signs in to Tableau once; the chat agent then queries the hosted
# MCP as that user. Tokens live server-side keyed by a signed HttpOnly cookie.

def _resolve_sid(request: Request):
    """Return the validated session id from the signed cookie, or None."""
    return token_store.verify_cookie(request.cookies.get(COOKIE_NAME))


def _set_session_cookie(resp, sid: str) -> None:
    resp.set_cookie(
        COOKIE_NAME,
        token_store.sign_sid(sid),
        httponly=True,
        secure=True,          # requires HTTPS (the OAuth flow needs a public HTTPS URL anyway)
        samesite="lax",       # sent on the top-level redirect back from Tableau
        max_age=60 * 60 * 24 * 30,
        path="/",
    )


def _safe_next(next_path: str) -> str:
    """Only allow same-origin relative redirects (avoid open-redirect via ?next=)."""
    if next_path and next_path.startswith("/") and not next_path.startswith("//"):
        return next_path
    return "/"


def _unwrap_exc(exc) -> str:
    """Flatten an ExceptionGroup/TaskGroup error into its real leaf messages.

    anyio/MCP transport errors surface as a BaseExceptionGroup whose str is the
    unhelpful "unhandled errors in a TaskGroup (N sub-exceptions)"; the real
    cause is in .exceptions. Recurse to expose it.
    """
    leaves: list[str] = []

    def walk(e):
        subs = getattr(e, "exceptions", None)
        if subs:
            for s in subs:
                walk(s)
        else:
            leaves.append(f"{type(e).__name__}: {e}")

    walk(exc)
    return "; ".join(leaves) or f"{type(exc).__name__}: {exc}"


def _login_required_response():
    return JSONResponse(
        status_code=401,
        content={"error": "login_required", "login_url": "/oauth/login"},
    )


@app.get("/oauth/client-metadata.json")
async def oauth_client_metadata():
    """Client ID Metadata Document (CIMD). Tableau SSO fetches this (there is no
    dynamic client registration); the client_id is this document's own URL."""
    return oauth_client.client_metadata_document()


@app.get("/oauth/login")
async def oauth_login(request: Request, next: str = "/"):
    """Begin the authorization-code + PKCE flow; redirect to Tableau SSO."""
    if not oauth_client.app_base_url():
        return HTMLResponse(
            "<h3>OAuth not configured</h3><p>Set <code>APP_BASE_URL</code> to this app's "
            "public HTTPS base URL (e.g. a cloudflared/ngrok tunnel) so Tableau SSO can reach "
            "the client metadata document and redirect back.</p>",
            status_code=500,
        )
    sid = _resolve_sid(request)
    set_cookie = sid is None
    if sid is None:
        sid = token_store.new_sid()
    verifier, challenge = oauth_client.generate_pkce()
    state = oauth_client.new_state()
    token_store.put_login_state(
        LoginState(state=state, code_verifier=verifier, sid=sid, redirect_after=_safe_next(next))
    )
    auth_url = await oauth_client.build_authorize_url(state, challenge)
    resp = RedirectResponse(url=auth_url, status_code=302)
    if set_cookie:
        _set_session_cookie(resp, sid)
    return resp


@app.get("/oauth/callback")
async def oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    """OAuth redirect target: exchange the code for tokens, store under the sid."""
    if error:
        return HTMLResponse(f"<p>Tableau sign-in failed: {error}</p>", status_code=400)
    login = token_store.pop_login_state(state)
    if not code or not login:
        return HTMLResponse(
            "<p>Invalid or expired sign-in request. Please return to the app and try again.</p>",
            status_code=400,
        )
    try:
        tokens = await oauth_client.exchange_code(code, login.code_verifier)
        apply_token_response(login.sid, tokens)
    except Exception as exc:
        logger.error(f"OAuth token exchange failed: {exc}", exc_info=True)
        return HTMLResponse("<p>Could not complete sign-in. Please try again.</p>", status_code=502)

    resp = RedirectResponse(url=_safe_next(login.redirect_after), status_code=302)
    # Ensure the browser carries the sid the tokens were stored under.
    if _resolve_sid(request) != login.sid:
        _set_session_cookie(resp, login.sid)
    return resp


@app.post("/oauth/logout")
async def oauth_logout(request: Request):
    sid = _resolve_sid(request)
    token_store.delete_tokens(sid)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.get("/auth/status")
async def auth_status(request: Request):
    """Lightweight check the frontend can poll before enabling chat."""
    sid = _resolve_sid(request)
    record = token_store.get_tokens(sid) if sid else None
    if not record:
        return {"authenticated": False, "login_url": "/oauth/login"}
    return {"authenticated": True, "user": record.user_key}


@app.get("/")
def home():
    """Serve the main HTML page"""
    return _index_html_response()


@app.get("/index.html")
def static_index():
    return _index_html_response()


# ── Tableau embedding: showcase pages ──────────────────────────────────────
@app.get("/portal")
def portal_page():
    """Serve the embedded-dashboard portal (collapsible sidebar of curated groups)."""
    return _static_html_response("portal.html")


@app.get("/example")
def example_page():
    """Serve the generic example template. The page reads ?key= (or the
    configured default) and hydrates itself from /api/example/{key}."""
    return _static_html_response("example.html")


# Back-compat: the old dedicated routes now point at the generic template.
@app.get("/grants")
def grants_page():
    return RedirectResponse(url="/example?key=grants")


@app.get("/usda-hemp")
def usda_hemp_page():
    return RedirectResponse(url="/example?key=usda_hemp")


@app.get("/api/examples")
async def api_examples():
    """List example pages (key/label/icon) and the default selection. Used by
    the shared nav updater and the Settings selector."""
    return {
        "examples": [
            {"key": e.get("key"), "label": e.get("label") or e.get("key"),
             "icon": e.get("icon") or "fa-chart-column"}
            for e in get_examples() if e.get("key")
        ],
        "selected": selected_example_key(),
    }


@app.get("/api/examples/full")
async def api_examples_full():
    """Return the full example configs (seed-aware) for the Settings builder."""
    return {"examples": get_examples()}


@app.get("/api/example/{key}")
async def api_example(key: str):
    """Return one example's full config so the template can render it."""
    example = get_example(key)
    if not example:
        raise HTTPException(status_code=404, detail=f"No example '{key}'")
    return example


# ── Generic VDS-driven stat cards ───────────────────────────────────────────

def _format_stat(value, fmt: str) -> str:
    """Format a numeric VDS result for display per the card's `format`."""
    if value is None:
        return "n/a"
    try:
        if fmt == "pct":
            return f"{value * 100:.1f}%"
        if fmt == "float":
            return f"{value:,.2f}"
        if fmt == "raw":
            return str(value)
        return f"{round(value):,}"   # "int" default
    except (TypeError, ValueError):
        return str(value)


def _ds_luid(content_url: str) -> str | None:
    """Resolve a datasource content_url to its LUID via the synced catalog."""
    ds = next(
        (d for d in get_catalog().get("datasources", [])
         if d.get("content_url") == content_url),
        None,
    )
    return ds.get("id") if ds else None


@app.get("/api/example/{key}/stats")
async def api_example_stats(key: str):
    """Compute an example's stat cards. `static` cards echo their value; `vds`
    and `vds_ratio` cards batch one VizQL query per datasource. Returns a list
    of {label, value} in the same order as the config."""
    example = get_example(key)
    if not example:
        raise HTTPException(status_code=404, detail=f"No example '{key}'")
    stats = example.get("stats", [])

    # Which VDS aggregates does each datasource need? Collect (field, agg) pairs.
    needed: dict[str, set] = {}
    for s in stats:
        src = s.get("source")
        cu = s.get("datasource")
        if src == "vds" and cu:
            needed.setdefault(cu, set()).add((s.get("field"), s.get("agg", "SUM")))
        elif src == "vds_ratio" and cu:
            for part in ("numerator", "denominator"):
                p = s.get(part) or {}
                if p.get("field"):
                    needed.setdefault(cu, set()).add((p["field"], p.get("agg", "SUM")))

    # Run one query per datasource; map results by the "AGG(Field)" response key.
    results: dict[str, dict] = {}
    if needed:
        ok, missing = is_configured()
        if not ok:
            raise HTTPException(status_code=400,
                                detail=f"Tableau not configured. Missing: {', '.join(missing)}")
        signing = get_signing_material()
        for cu, pairs in needed.items():
            luid = _ds_luid(cu)
            if not luid:
                raise HTTPException(status_code=404,
                                    detail=f"Datasource '{cu}' not in catalog. Sync from Settings first.")
            fields = [{"fieldCaption": f, "function": a} for (f, a) in pairs]
            try:
                rows = vds_query(signing, luid, fields)
            except Exception as exc:
                logger.error(f"VDS query failed for {cu}: {exc}", exc_info=True)
                raise HTTPException(status_code=502, detail=f"VDS query failed: {exc}")
            results[cu] = rows[0] if rows else {}

    def agg_val(cu: str, field: str, agg: str):
        return (results.get(cu) or {}).get(f"{agg}({field})")

    out = []
    for s in stats:
        label = s.get("label", "")
        src = s.get("source")
        fmt = s.get("format", "int")
        if src == "vds":
            val = agg_val(s.get("datasource"), s.get("field"), s.get("agg", "SUM"))
            out.append({"label": label, "value": _format_stat(val, fmt)})
        elif src == "vds_ratio":
            cu = s.get("datasource")
            num = s.get("numerator") or {}
            den = s.get("denominator") or {}
            n = agg_val(cu, num.get("field"), num.get("agg", "SUM"))
            d = agg_val(cu, den.get("field"), den.get("agg", "SUM"))
            ratio = (n / d) if (n is not None and d) else None
            out.append({"label": label, "value": _format_stat(ratio, fmt)})
        else:  # static
            out.append({"label": label, "value": s.get("value", "—")})
    return {"stats": out}


@app.get("/api/vds/fields")
async def api_vds_fields(datasource: str):
    """List a published datasource's field captions (for the example builder).
    `datasource` is a content_url; resolved to LUID via the catalog."""
    luid = _ds_luid(datasource)
    if not luid:
        raise HTTPException(status_code=404,
                            detail=f"Datasource '{datasource}' not in catalog. Sync first.")
    ok, missing = is_configured()
    if not ok:
        raise HTTPException(status_code=400,
                            detail=f"Tableau not configured. Missing: {', '.join(missing)}")
    try:
        md = vds_read_metadata(get_signing_material(), luid)
    except Exception as exc:
        logger.error(f"VDS read-metadata failed for {datasource}: {exc}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"VDS metadata failed: {exc}")
    fields = [
        {"caption": f.get("fieldCaption"), "dataType": f.get("dataType")}
        for f in (md or []) if f.get("fieldCaption")
    ]
    return {"fields": fields}


# Entity-like dimension keywords → suggest a COUNTD card ("Distinct States").
_ENTITY_HINTS = ("state", "county", "region", "name", "id", "program", "agency", "provider")
_MAX_SUGGESTED_MEASURES = 4
_MAX_SUGGESTED_FILTERS = 5
_FILTER_MAX_CARDINALITY = 25


def _resolve_viz_datasources(viz_url: str):
    """Map a view URL → its catalog workbook → published datasources (by name).

    Returns (workbook_dict|None, [datasource_dict, ...]). Datasources are the
    catalog entries (with content_url + LUID) the workbook connects to.
    """
    m = re.search(r"/views/([^/?]+)/", viz_url or "")
    if not m:
        return None, []
    wb_seg = m.group(1)
    catalog = get_catalog()
    wb = next(
        (w for w in catalog.get("workbooks", [])
         for v in w.get("views", [])
         if (v.get("content_url", "").split("/sheets/")[0] == wb_seg)),
        None,
    )
    if not wb or not wb.get("id"):
        return None, []
    try:
        names = fetch_workbook_connection_names(get_signing_material(), wb["id"])
    except Exception as exc:
        logger.warning("Could not fetch workbook connections: %s", exc)
        names = []
    by_key = {}
    for d in catalog.get("datasources", []):
        for k in (d.get("content_url"), d.get("name")):
            if k:
                by_key.setdefault(k, d)
    out, seen = [], set()
    for n in names:
        d = by_key.get(n)
        if d and d.get("id") and d["id"] not in seen:
            seen.add(d["id"])
            out.append(d)
    return wb, out


@app.post("/api/example/suggest")
async def api_example_suggest(request: Request):
    """Suggest stat cards + filters for an example, derived from its viz URL.

    Resolves the workbook's published datasource, reads its VDS fields, and
    proposes: numeric measures as SUM cards, an entity dimension as a COUNTD
    card, and low-cardinality string dimensions as filters (with their values).
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON")
    viz_url = (body or {}).get("viz_url", "").strip()
    if not viz_url:
        raise HTTPException(status_code=400, detail="viz_url is required")

    ok, missing = is_configured()
    if not ok:
        raise HTTPException(status_code=400,
                            detail=f"Tableau not configured. Missing: {', '.join(missing)}")

    wb, dss = _resolve_viz_datasources(viz_url)
    if not wb:
        raise HTTPException(status_code=404,
                            detail="Couldn't match this viz URL to a synced workbook. Sync the catalog first.")
    if not dss:
        raise HTTPException(status_code=404,
                            detail="This workbook's data isn't a published datasource, so VDS can't introspect it.")

    signing = get_signing_material()
    ds = dss[0]
    luid = ds["id"]
    try:
        md = vds_read_metadata(signing, luid)
    except Exception as exc:
        logger.error(f"Suggest read-metadata failed: {exc}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"VDS metadata failed: {exc}")

    # Only introspect real columns (not calculations/aggregates) so VDS won't
    # reject "COUNTD of an already-aggregated field". Dimensions → filters/COUNTD,
    # measures → SUM cards.
    def _is_dim(f):
        return (f.get("dataType") == "STRING" and f.get("fieldRole") == "DIMENSION"
                and f.get("columnClass") == "COLUMN" and f.get("fieldCaption"))

    def _is_measure(f):
        return (f.get("dataType") in ("REAL", "INTEGER") and f.get("fieldRole") == "MEASURE"
                and f.get("columnClass") == "COLUMN" and f.get("fieldCaption"))

    dims = [f["fieldCaption"] for f in md if _is_dim(f)]
    measures = [f["fieldCaption"] for f in md if _is_measure(f)]

    stats = []
    entity = next((f for f in dims if any(k in f.lower() for k in _ENTITY_HINTS)), None)
    if entity:
        stats.append({"label": f"Distinct {entity}", "source": "vds", "datasource": ds["content_url"],
                      "field": entity, "agg": "COUNTD", "format": "int"})
    for f in measures[:_MAX_SUGGESTED_MEASURES]:
        stats.append({"label": f, "source": "vds", "datasource": ds["content_url"],
                      "field": f, "agg": "SUM", "format": "int"})

    # Filters: low-cardinality string dimensions with their distinct values.
    filters = []
    if dims:
        card = {}
        try:
            rows = vds_query(signing, luid, [{"fieldCaption": f, "function": "COUNTD"} for f in dims])
            card = rows[0] if rows else {}
        except Exception:
            # A single bad field kills the batch; fall back to per-field, skipping failures.
            for f in dims:
                try:
                    r = vds_query(signing, luid, [{"fieldCaption": f, "function": "COUNTD"}])
                    card[f"COUNTD({f})"] = (r[0] if r else {}).get(f"COUNTD({f})")
                except Exception:
                    pass
        candidates = [f for f in dims
                      if 2 <= (card.get(f"COUNTD({f})") or 0) <= _FILTER_MAX_CARDINALITY]
        for f in candidates[:_MAX_SUGGESTED_FILTERS]:
            try:
                values = vds_distinct_values(signing, luid, f, _FILTER_MAX_CARDINALITY)
            except Exception:
                values = []
            fid = "flt-" + re.sub(r"[^a-z0-9]+", "_", f.lower()).strip("_")
            filters.append({"id": fid, "label": f, "field": f, "options": values})

    return {
        "datasource": ds["content_url"],
        "datasource_name": ds.get("name"),
        "all_datasources": [d["content_url"] for d in dss],
        "stats": stats,
        "filters": filters,
    }


@app.get("/settings")
def settings_page():
    """Serve the Tableau connection / embedding settings page."""
    return _static_html_response("settings.html")


@app.get("/widget")
def widget_page():
    """Serve the compact chat UI embedded by the floating Tabby widget."""
    return _static_html_response("widget.html")


# ── Tableau embedding: API endpoints ───────────────────────────────────────
@app.get("/api/settings")
async def api_get_settings():
    """Return current settings with the connected-app secret value masked."""
    return get_public_settings()


@app.post("/api/settings")
async def api_save_settings(request: Request):
    """Persist settings. Accepts a free-form dict (portal groups are open-ended)."""
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Settings payload must be an object")
    try:
        return save_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error(f"Failed to save settings: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to save settings")


@app.get("/api/portal-config")
async def api_portal_config():
    """Public portal content (curated projection) + embedding endpoints. No secrets."""
    settings = load_settings()
    server_url = settings["tableau"]["server_url"]
    projection = build_portal_projection()
    return {
        "groups": projection["groups"],
        "datasources": projection["datasources"],
        "brand": projection["brand"],
        "server_url": server_url,
        "site_content_url": settings["tableau"]["site_content_url"],
        "embedding_api_url": derive_embedding_api_url(server_url),
    }


@app.get("/api/catalog")
async def api_catalog():
    """Return the full synced Tableau inventory for the settings group-builder.

    Browser-safe (no secrets) — this is the superset the user curates from.
    """
    return get_catalog()


@app.get("/api/view-thumbnail/{view_id}")
async def api_view_thumbnail(view_id: str):
    """Proxy the Tableau REST previewImage (PNG thumbnail) for a view.

    Maps view_id → its workbook_id via the synced catalog, then fetches the
    thumbnail with a cached REST session. Used by the portal welcome gallery.
    """
    catalog = get_catalog()
    workbook_id = None
    for w in catalog.get("workbooks", []):
        if any(v.get("id") == view_id for v in w.get("views", [])):
            workbook_id = w.get("id")
            break
    if not workbook_id:
        raise HTTPException(status_code=404, detail="View not found in catalog")

    ok, _ = is_configured()
    if not ok:
        raise HTTPException(status_code=400, detail="Tableau connection not configured")
    try:
        png = fetch_view_preview(get_signing_material(), view_id, workbook_id)
    except Exception as exc:
        logger.warning("Thumbnail fetch failed for view %s: %s", view_id, exc)
        raise HTTPException(status_code=502, detail="Could not fetch thumbnail")
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=1800"},
    )


@app.post("/api/catalog/sync")
async def api_catalog_sync():
    """Fetch the full inventory (workbooks/views + datasources) from the Tableau
    REST API and store it as the catalog. Does NOT alter curated portal groups.
    Reuses the connected-app secret (REST-scoped JWT)."""
    ok, missing = is_configured()
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"Tableau connection not configured. Missing: {', '.join(missing)}",
        )
    try:
        signing = get_signing_material()
        content = fetch_catalog(signing)
    except Exception as exc:
        logger.error(f"Failed to sync catalog from Tableau REST: {exc}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Tableau REST sync failed: {exc}")

    # No reliable wall clock without Date.now(); stamp with the REST session time.
    from datetime import datetime, timezone
    synced_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    catalog = save_catalog(
        content["workbooks"], content["datasources"], content["projects"], synced_at
    )
    view_count = sum(len(w.get("views", [])) for w in catalog["workbooks"])
    return {
        "catalog": catalog,
        "workbook_count": len(catalog["workbooks"]),
        "view_count": view_count,
        "datasource_count": len(catalog["datasources"]),
        "project_count": len(catalog["projects"]),
        "synced_at": synced_at,
    }


def _match_published_workbook(workbooks: list, workbook_name: str, new_url: str) -> dict | None:
    """Resolve which catalog workbook a publish event refers to.

    The publish event reliably carries only `newUrl`; the display name may be
    absent. We try, in order: (A) exact display-name match, (B) workbook LUID
    present in the URL, (C) the workbook's contentUrl token (derived from a
    view's contentUrl, the part before "/sheets/") present in the URL. This
    survives the various URL shapes Tableau returns after publish.
    """
    from urllib.parse import unquote
    if workbook_name:
        named = [w for w in workbooks if (w.get("name") or "") == workbook_name]
        if named:
            return named[-1]

    if new_url:
        decoded = unquote(new_url).lower()
        # (B) LUID in the URL.
        for w in workbooks:
            wid = (w.get("id") or "").lower()
            if wid and wid in decoded:
                return w
        # (C) workbook contentUrl token (from any view's contentUrl prefix).
        for w in workbooks:
            for v in w.get("views", []):
                cu = (v.get("content_url") or "")
                prefix = cu.split("/sheets/")[0].strip("/").lower()
                if prefix and prefix in decoded:
                    return w
    return None


@app.post("/api/portal-config/add-published")
async def api_add_published(request: Request):
    """Add sheets from a just-published workbook to a portal group.

    Called by the portal when the embedded Web Authoring viz fires a publish
    event. Re-syncs the catalog via REST (so the new workbook is present), finds
    the workbook by name, and appends its views (optionally filtered to
    `sheet_names`) as dashboards to the target group.

    Body: { group_id?, group_name?, workbook_name (required), sheet_names? }
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON")
    workbook_name = (body.get("workbook_name") or "").strip()
    new_url = (body.get("new_url") or "").strip()
    if not workbook_name and not new_url:
        raise HTTPException(status_code=400, detail="workbook_name or new_url is required")

    ok, missing = is_configured()
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"Tableau connection not configured. Missing: {', '.join(missing)}",
        )

    # Refresh the catalog so the freshly-published workbook is present.
    try:
        signing = get_signing_material()
        content = fetch_catalog(signing)
    except Exception as exc:
        logger.error(f"Failed to sync catalog for add-published: {exc}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Tableau REST sync failed: {exc}")

    from datetime import datetime, timezone
    synced_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_catalog(content["workbooks"], content["datasources"], content["projects"], synced_at)

    workbook = _match_published_workbook(content["workbooks"], workbook_name, new_url)
    logger.info(
        "add-published: workbook_name=%r new_url=%r catalog_workbooks=%d matched=%r",
        workbook_name, new_url, len(content["workbooks"]),
        (workbook or {}).get("name"),
    )
    if not workbook:
        # Log the catalog names so we can see why matching missed.
        logger.info("add-published NO MATCH; catalog names: %s",
                    [w.get("name") for w in content["workbooks"]][:60])
        hint = workbook_name or new_url
        raise HTTPException(
            status_code=404,
            detail=f"Couldn't match the published workbook ({hint}) in the catalog yet — try again in a moment.",
        )
    workbook_name = workbook.get("name") or workbook_name

    views = workbook.get("views", [])
    sheet_names = body.get("sheet_names")
    if isinstance(sheet_names, list) and sheet_names:
        wanted = set(sheet_names)
        filtered = [v for v in views if v.get("name") in wanted]
        views = filtered or views  # fall back to all if names didn't match

    # Auto-link the data source the workbook was authored on: map the authoring
    # content_url (what the portal launched authoring with) back to a catalog
    # datasource LUID, so the new dashboards are linked without manual setup.
    ds_content_url = (body.get("datasource_content_url") or "").strip()
    datasource_id = ""
    if ds_content_url:
        match = next(
            (d for d in content["datasources"] if (d.get("content_url") or "") == ds_content_url),
            None,
        )
        datasource_id = (match or {}).get("id", "")

    dashboards = [
        {
            "id": v.get("id"),
            "name": v.get("name") or v.get("id"),
            "viz_url": v.get("viz_url", ""),
            "toolbar": "hidden",
            "icon": "fa-chart-column",
            "datasource_id": datasource_id,
            "self_published": True,  # authored & published from the portal → editable
        }
        for v in views if v.get("id") and v.get("viz_url")
    ]
    if not dashboards:
        raise HTTPException(status_code=404, detail="No embeddable views found in the published workbook.")

    group_id, added = add_dashboards_to_group(
        body.get("group_id"), dashboards, body.get("group_name")
    )
    return {
        "group_id": group_id,
        "workbook": workbook_name,
        "added": added,
        "added_count": len(added),
    }


@app.get("/api/embed-token")
async def api_embed_token():
    """Mint a fresh connected-app JWT for embedding. Fully public by design."""
    ok, missing = is_configured()
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"Embedding not configured. Missing: {', '.join(missing)}",
        )
    try:
        signing = get_signing_material()
        token, exp = mint_embed_token(signing)
    except Exception as exc:
        logger.error(f"Failed to mint embed token: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to mint embed token")
    return {
        "token": token,
        "exp": exp,
        "server_url": signing["server_url"],
        "site_content_url": signing["site_content_url"],
    }


@app.get("/session")
async def init_session(request: Request):
    """Mint a chat thread for the signed-in user. Requires an authenticated
    session (OAuth); returns 401 login_required otherwise so the frontend can
    start the sign-in flow."""
    if OAUTH_MODE:
        sid = _resolve_sid(request)
        access = await ensure_fresh_token(sid) if sid else None
        if not access:
            return _login_required_response()
    else:
        sid = None  # local mode: no auth, no sign-in

    thread_id = f"chat_session_{uuid.uuid4()}"
    logger.info(f"New session created: {thread_id} (total sessions: {len(SESSION_STORE)})")
    # owner_sid binds this thread to the current browser session (isolation).
    SESSION_STORE[thread_id] = {
        "owner_sid": sid,
        "state": {},          # LangGraph state (checkpointer will populate it)
    }
    return {"thread_id": thread_id}

@app.get("/debug/sessions")
async def debug_sessions():
    """Debug endpoint to check active sessions"""
    return {
        "active_sessions": len(SESSION_STORE),
        "session_ids": list(SESSION_STORE.keys())
    }

# LEGACY/TESTING: Non-streaming chat endpoint (currently not used by frontend)
# Uncomment if you need a non-streaming endpoint for testing purposes
# @app.post("/chat")
# async def chat(request: ChatRequest) -> ChatResponse:
#     """Handle chat messages - this is where the AI magic happens"""
#     global agent
#     
#     if agent is None:
#         logger.error("Agent not initialized")
#         raise HTTPException(status_code=500, detail="Agent not initialized. Please restart the server.")
#     
#     # Bring in the chat thread id
#     thread_id = request.thread_id
# 
#     if thread_id not in SESSION_STORE:
#         raise HTTPException(status_code=400, detail="Unknown thread_id")
# 
#     try:   
#         # Create proper message format for LangGraph
#         messages = [HumanMessage(content=request.message)]
# 
#         # Get response from agent
#         response_text = await format_agent_response(agent, messages, langfuse_handler, thread_id)
#         
#         return ChatResponse(response=response_text)
#         
#     # Error Handling
#     except Exception as e:
#         logger.error(f"Error processing chat request: {str(e)}", exc_info=True)
#         raise HTTPException(status_code=500, detail=f"Error processing request: {str(e)}")

@app.post("/chat/stream")
async def chat_stream(payload: ChatRequest, request: Request):
    """Handle streaming chat messages with intermediate steps.

    Resolves the signed-in user from the session cookie, ensures a fresh OAuth
    token, verifies the user owns the requested thread, then opens a per-user MCP
    connection (bound to that user's bearer token) for the duration of the stream.
    """
    if OAUTH_MODE:
        sid = _resolve_sid(request)
        access = await ensure_fresh_token(sid) if sid else None
        if not access:
            return _login_required_response()
    else:
        sid = None  # local mode: no auth, no sign-in

    if SHARED_LLM is None or SHARED_SAVER is None:
        logger.error("Server not initialized")
        raise HTTPException(status_code=500, detail="Server not initialized. Please restart.")

    thread_id = payload.thread_id
    logger.info(f"[{thread_id}] Received streaming request: {payload.message[:50]}...")

    entry = SESSION_STORE.get(thread_id)
    if not entry:
        logger.warning(f"[{thread_id}] Unknown thread_id")
        return JSONResponse(status_code=400, content={"error": "unknown_thread"})
    if entry.get("owner_sid") != sid:
        logger.warning(f"[{thread_id}] Thread not owned by this session")
        return JSONResponse(status_code=403, content={"error": "forbidden"})

    messages = [HumanMessage(content=payload.message)]
    logger.info(f"[{thread_id}] Starting agent stream, active threads: {len(SESSION_STORE)}")

    # Hosted MCP + per-user bearer token, or local self-hosted MCP with no auth.
    if OAUTH_MODE:
        mcp_url, auth = MCP_URL, PerUserBearerAuth(sid)
    else:
        mcp_url, auth = LOCAL_MCP_URL, None

    async def generate_stream():
        try:
            # Open the MCP connection for the life of this stream only.
            async with open_agent(mcp_url, SHARED_LLM, SHARED_SAVER, auth) as agent:
                async for chunk in stream_agent_response(agent, messages, callback_handler, thread_id):
                    try:
                        json_str = json.dumps(chunk, ensure_ascii=False)
                        yield f"data: {json_str}\n\n"
                    except Exception as json_error:
                        logger.error(f"[{thread_id}] Error encoding chunk to JSON: {str(json_error)}")
                        yield f"data: {json.dumps({'type': 'final', 'content': 'Error encoding response', 'is_final': True})}\n\n"
                        break
            logger.info(f"[{thread_id}] Stream completed successfully")
        except Exception as e:
            detail = _unwrap_exc(e)
            logger.error(f"[{thread_id}] Error during streaming: {detail}", exc_info=True)
            try:
                yield f"data: {json.dumps({'type': 'final', 'content': f'Error: {detail}', 'is_final': True})}\n\n"
            except Exception:
                yield f"data: {json.dumps({'type': 'final', 'content': 'An error occurred', 'is_final': True})}\n\n"

    return StreamingResponse(
        generate_stream(),
        media_type="text/plain",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Content-Type": "text/event-stream",
        },
    )

# Run the app
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)