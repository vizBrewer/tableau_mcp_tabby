"""
Server-side session + OAuth token storage for the per-user MCP chat flow.

A signed, HttpOnly cookie (`tabby_sid`) carries only an opaque session id. All
tokens live server-side, keyed by that sid. This keeps bearer tokens out of the
browser and lets us bind each chat `thread_id` to its owning session so one user
can never drive another user's conversation.

Tokens are persisted to a gitignored JSON file (config/oauth_tokens.json by
default, override with TOKEN_STORE_PATH) so sign-ins survive app restarts —
otherwise every restart would force all users to re-authenticate. Login (PKCE)
state stays in memory only: it's single-use and lives ~1 minute, so losing it on
a restart just means restarting that one sign-in.

IMPORTANT: this file store is per-process, so run a SINGLE worker (uvicorn
without --workers). On an ephemeral filesystem (e.g. Heroku dynos) the file does
NOT survive restarts — use a shared/DB-backed store there instead.
"""

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

COOKIE_NAME = "tabby_sid"
# Access tokens are refreshed when within this many seconds of expiry.
REFRESH_SKEW_SECONDS = 60
# Login (PKCE) state is single-use and short-lived.
LOGIN_STATE_TTL_SECONDS = 600

_lock = threading.Lock()
_tokens: dict[str, "TokenRecord"] = {}        # sid -> TokenRecord
_login_states: dict[str, "LoginState"] = {}   # state -> LoginState (in-memory only)

# Where token records persist across restarts (gitignored).
TOKEN_STORE_PATH = Path(os.getenv("TOKEN_STORE_PATH", "config/oauth_tokens.json"))


@dataclass
class TokenRecord:
    sid: str
    access_token: str
    refresh_token: str
    expires_at: float               # epoch seconds
    scope: str = ""
    user_key: Optional[str] = None  # display only; ownership is bound to sid
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)

    def needs_refresh(self) -> bool:
        return time.time() >= (self.expires_at - REFRESH_SKEW_SECONDS)


@dataclass
class LoginState:
    state: str
    code_verifier: str
    sid: str
    redirect_after: str = "/"
    created_at: float = field(default_factory=time.time)


# ── Cookie signing (stdlib hmac; no extra dependency) ───────────────────────

def _secret() -> bytes:
    secret = os.getenv("SESSION_COOKIE_SECRET", "")
    if not secret:
        # Dev fallback: ephemeral per-process secret. Cookies won't survive a
        # restart, which is acceptable for local dev but NOT for production.
        secret = _dev_secret()
    return secret.encode("utf-8")


_dev_secret_value: Optional[str] = None


def _dev_secret() -> str:
    global _dev_secret_value
    if _dev_secret_value is None:
        import secrets as _secrets
        _dev_secret_value = _secrets.token_urlsafe(32)
        logger.warning("SESSION_COOKIE_SECRET not set; using an ephemeral dev secret "
                       "(sessions reset on restart; set SESSION_COOKIE_SECRET in prod).")
    return _dev_secret_value


def new_sid() -> str:
    import secrets as _secrets
    return _secrets.token_urlsafe(24)


def sign_sid(sid: str) -> str:
    """Return `sid.hexsig` for the cookie value."""
    sig = hmac.new(_secret(), sid.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{sid}.{sig}"


def verify_cookie(value: Optional[str]) -> Optional[str]:
    """Return the sid if the signed cookie value is valid, else None."""
    if not value or "." not in value:
        return None
    sid, _, sig = value.rpartition(".")
    expected = hmac.new(_secret(), sid.encode("utf-8"), hashlib.sha256).hexdigest()
    if sid and hmac.compare_digest(sig, expected):
        return sid
    return None


# ── Token records (persisted to disk) ────────────────────────────────────────

def _persist_tokens_locked() -> None:
    """Write all token records to disk atomically. Caller must hold _lock."""
    try:
        TOKEN_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = TOKEN_STORE_PATH.with_name(TOKEN_STORE_PATH.name + ".tmp")
        tmp.write_text(
            json.dumps({sid: asdict(rec) for sid, rec in _tokens.items()}, indent=2),
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        os.replace(tmp, TOKEN_STORE_PATH)
    except OSError as exc:
        logger.warning("Could not persist token store (%s); tokens remain in memory only", exc)


def _load_tokens_from_disk() -> None:
    """Load persisted token records at import time (best-effort)."""
    if not TOKEN_STORE_PATH.exists():
        return
    try:
        raw = json.loads(TOKEN_STORE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read token store (%s); starting with none", exc)
        return
    if not isinstance(raw, dict):
        return
    loaded = 0
    for sid, data in raw.items():
        if not isinstance(data, dict):
            continue
        try:
            _tokens[sid] = TokenRecord(**data)
            loaded += 1
        except TypeError:
            continue  # record shape changed; skip incompatible entries
    if loaded:
        logger.info("Loaded %d persisted OAuth session(s) from %s", loaded, TOKEN_STORE_PATH)


def put_tokens(record: TokenRecord) -> None:
    with _lock:
        _tokens[record.sid] = record
        _persist_tokens_locked()


def get_tokens(sid: Optional[str]) -> Optional[TokenRecord]:
    if not sid:
        return None
    with _lock:
        rec = _tokens.get(sid)
        if rec:
            rec.last_used = time.time()
        return rec


def delete_tokens(sid: Optional[str]) -> None:
    if not sid:
        return
    with _lock:
        if _tokens.pop(sid, None) is not None:
            _persist_tokens_locked()


# ── Login (PKCE) state ──────────────────────────────────────────────────────

def put_login_state(state: LoginState) -> None:
    with _lock:
        _prune_login_states_locked()
        _login_states[state.state] = state


def pop_login_state(state: Optional[str]) -> Optional[LoginState]:
    """Single-use retrieval: removes and returns the state if present and fresh."""
    if not state:
        return None
    with _lock:
        _prune_login_states_locked()
        return _login_states.pop(state, None)


def _prune_login_states_locked() -> None:
    cutoff = time.time() - LOGIN_STATE_TTL_SECONDS
    stale = [s for s, v in _login_states.items() if v.created_at < cutoff]
    for s in stale:
        _login_states.pop(s, None)


# Load any persisted sessions on startup so sign-ins survive restarts.
_load_tokens_from_disk()
