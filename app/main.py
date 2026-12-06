import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import struct
import time
import urllib.request
import zlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.db import get_connection, get_media_dir, init_db
from app.security import (
    MAX_MEDIA_BYTES,
    SlidingWindowRateLimiter,
    generate_token,
    hash_password,
    hash_phone,
    hash_token,
    is_safe_media_filename,
    normalize_login,
    normalize_phone,
    normalize_telegram_username,
    validate_media_upload,
    verify_password,
    verify_telegram_login_data,
    verify_telegram_webapp_init_data,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE_NAME = "ryadom_session"


def _get_free_friends_limit() -> int:
    """Return max friends on free plan, or 0 when unlimited (beta testing default)."""
    raw = os.environ.get("RYADOM_FREE_FRIENDS_LIMIT", "0").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0

MOOD_LABELS = {
    "hug": "Просто обнимите",
    "voices": "Нужны голоса",
    "sos": "Очень тяжело",
}

reply_rate_limiter = SlidingWindowRateLimiter(max_requests=25, window_seconds=60)
_DETECTED_BOT_USERNAME: str = ""


def _get_tg_bot_token() -> str:
    return os.environ.get("RYADOM_TG_BOT_TOKEN", "").strip()


def _get_tg_bot_username() -> str:
    env_u = os.environ.get("RYADOM_TG_BOT_USERNAME", "").strip().lstrip("@")
    return env_u or _DETECTED_BOT_USERNAME


def _get_tg_webhook_secret(bot_token: str) -> str:
    return hmac.new(bot_token.encode("utf-8"), b"ryadom-tg-webhook-v1", hashlib.sha256).hexdigest()[:32]


def _sync_telegram_bot_on_startup() -> None:
    global _DETECTED_BOT_USERNAME
    bot_token = _get_tg_bot_token()
    if not bot_token or os.environ.get("RYADOM_DISABLE_WEBHOOK_SYNC") == "1":
        return
    public_url = os.environ.get("RYADOM_PUBLIC_URL", "https://ryadom.example.com").rstrip("/")
    try:
        req = urllib.request.Request(f"https://api.telegram.org/bot{bot_token}/getMe")
        with urllib.request.urlopen(req, timeout=5) as r:
            me_data = json.loads(r.read().decode("utf-8"))
            uname = (me_data.get("result") or {}).get("username") or ""
            if uname:
                _DETECTED_BOT_USERNAME = uname
        wh_secret = _get_tg_webhook_secret(bot_token)
        wh_payload = json.dumps({"url": f"{public_url}/api/telegram/webhook/{wh_secret}"}).encode("utf-8")
        wh_req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/setWebhook",
            data=wh_payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(wh_req, timeout=5).read()
        menu_payload = json.dumps({
            "menu_button": {
                "type": "web_app",
                "text": "Открыть Рядом",
                "web_app": {"url": public_url},
            }
        }).encode("utf-8")
        menu_req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/setChatMenuButton",
            data=menu_payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(menu_req, timeout=5).read()
    except Exception:
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    _sync_telegram_bot_on_startup()
    yield


app = FastAPI(title="Рядом — Круг поддержки", version="0.3.3", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def no_stale_static_cache(request: Request, call_next):
    resp = await call_next(request)
    path = request.url.path
    if path in ("/", "/register", "/sw.js", "/manifest.webmanifest") or path.startswith(("/static/", "/r/", "/join/", "/invite/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


# --- Pydantic Schemas ---


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    login: str = Field(..., min_length=3, max_length=64)
    password: str = Field(..., min_length=4, max_length=128)
    avatar_emoji: str = Field(default="🤍", min_length=1, max_length=8)
    invite_code: str = Field(default="", max_length=64)


class LoginRequest(BaseModel):
    login: str = Field(..., min_length=3, max_length=64)
    password: str = Field(..., min_length=4, max_length=128)


class GuestAuthRequest(BaseModel):
    name: str = Field(default="Саша", min_length=1, max_length=40)
    avatar_emoji: str = Field(default="🤍", min_length=1, max_length=8)
    telegram_username: str = Field(default="", max_length=64)
    invite_code: str = Field(default="", max_length=64)


class TelegramLoginRequest(BaseModel):
    id: int
    first_name: str = Field(default="Друг", max_length=64)
    last_name: str | None = Field(default=None, max_length=64)
    username: str | None = Field(default=None, max_length=64)
    photo_url: str | None = Field(default=None, max_length=512)
    auth_date: int
    hash: str = Field(..., min_length=16, max_length=128)


class TelegramWebAppAuthRequest(BaseModel):
    init_data: str = Field(..., min_length=10, max_length=4096)


class PhoneBindRequest(BaseModel):
    phone: str = Field(..., min_length=6, max_length=32)


class ContactInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    phone: str = Field(default="", max_length=32)


class ContactsMatchRequest(BaseModel):
    contacts: list[ContactInput] = Field(default_factory=list, max_length=500)


class FriendCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    relation: str = Field(default="Близкий друг", min_length=1, max_length=40)
    orbit: Literal[1, 2, 3] = 2
    avatar_emoji: str = Field(default="✨", min_length=1, max_length=8)
    telegram_username: str = Field(default="", max_length=64)
    phone: str = Field(default="", max_length=32)


class FriendFindAddRequest(BaseModel):
    query: str = Field(..., min_length=3, max_length=64)
    relation: str = Field(default="Близкий друг", min_length=1, max_length=40)
    orbit: Literal[1, 2, 3] = 2


class FriendUpdateRequest(BaseModel):
    orbit: Literal[1, 2, 3] | None = None
    relation: str | None = Field(default=None, max_length=40)


class InviteAcceptRequest(BaseModel):
    name: str = Field(default="", max_length=40)
    telegram_username: str = Field(default="", max_length=64)


class MomentCreateRequest(BaseModel):
    mood_level: Literal["hug", "voices", "sos"] = "hug"
    note: str = Field(default="", max_length=280)
    target_orbit: Literal[1, 2, 3] = 2
    friend_ids: list[int] | None = None


# --- Helpers ---


def _set_session_cookie(response: Response, token: str, request: Request) -> None:
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https,
        max_age=60 * 60 * 24 * 180,
        path="/",
    )


def _ensure_user_invite_code(conn: sqlite3.Connection, user_id: int, current_code: str | None) -> str:
    if current_code:
        return current_code
    new_code = generate_token(9)
    conn.execute("UPDATE users SET invite_code = ? WHERE id = ?", (new_code, user_id))
    conn.commit()
    return new_code


def _serialize_user(row) -> dict:
    d = dict(row)
    phone_hash = d.pop("phone_hash", None)
    pwd_hash = d.pop("password_hash", None)
    login_key = d.pop("login_key", None)
    d["has_phone"] = bool(phone_hash)
    d["is_registered"] = bool(pwd_hash or d.get("telegram_id"))
    d["login_hint"] = login_key.split(":", 1)[1] if login_key and ":" in login_key else login_key
    if d.get("invite_code"):
        d["invite_path"] = f"/invite/{d['invite_code']}"
    else:
        d["invite_path"] = None
    return d


def _serialize_friend(row) -> dict:
    d = dict(row)
    d.pop("phone_hash", None)
    d["invite_path"] = f"/join/{d['invite_token']}"
    d["is_app_user"] = bool(d.get("friend_user_id"))
    return d


def _link_mutual_friendship(
    conn: sqlite3.Connection,
    user_a_id: int,
    user_b_id: int,
    orbit_for_a: int = 2,
    relation_for_a: str = "Близкий друг",
) -> None:
    """Ensure user_a and user_b are linked as accepted in-app friends on both sides."""
    if user_a_id == user_b_id:
        return
    ua = conn.execute(
        "SELECT id, name, avatar_emoji, telegram_username, phone_hash FROM users WHERE id = ?",
        (user_a_id,),
    ).fetchone()
    ub = conn.execute(
        "SELECT id, name, avatar_emoji, telegram_username, phone_hash FROM users WHERE id = ?",
        (user_b_id,),
    ).fetchone()
    if not ua or not ub:
        return

    # Side A -> B
    fa = conn.execute(
        "SELECT id FROM friends WHERE user_id = ? AND friend_user_id = ?",
        (user_a_id, user_b_id),
    ).fetchone()
    if fa:
        conn.execute(
            "UPDATE friends SET status = 'accepted', name = ?, avatar_emoji = ? WHERE id = ?",
            (ub["name"], ub["avatar_emoji"] or "🤍", fa["id"]),
        )
    else:
        conn.execute(
            """
            INSERT INTO friends (user_id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'accepted')
            """,
            (
                user_a_id,
                user_b_id,
                ub["name"],
                relation_for_a or "Близкий друг",
                orbit_for_a,
                ub["avatar_emoji"] or "🤍",
                generate_token(16),
                ub["telegram_username"],
                ub["phone_hash"],
            ),
        )

    # Side B -> A
    fb = conn.execute(
        "SELECT id FROM friends WHERE user_id = ? AND friend_user_id = ?",
        (user_b_id, user_a_id),
    ).fetchone()
    if fb:
        conn.execute(
            "UPDATE friends SET status = 'accepted', name = ?, avatar_emoji = ? WHERE id = ?",
            (ua["name"], ua["avatar_emoji"] or "🤍", fb["id"]),
        )
    else:
        conn.execute(
            """
            INSERT INTO friends (user_id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status)
            VALUES (?, ?, ?, 'Близкий друг', 2, ?, ?, ?, ?, 'accepted')
            """,
            (
                user_b_id,
                user_a_id,
                ua["name"],
                ua["avatar_emoji"] or "🤍",
                generate_token(16),
                ua["telegram_username"],
                ua["phone_hash"],
            ),
        )


def _select_user_row(conn: sqlite3.Connection, user_id: int):
    row = conn.execute(
        """
        SELECT id, name, avatar_emoji, plan, telegram_id, telegram_username, avatar_url,
               phone_hash, login_key, password_hash, invite_code, created_at
        FROM users WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    if row and not row["invite_code"]:
        _ensure_user_invite_code(conn, row["id"], None)
        row = conn.execute(
            """
            SELECT id, name, avatar_emoji, plan, telegram_id, telegram_username, avatar_url,
                   phone_hash, login_key, password_hash, invite_code, created_at
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
    return row


def get_current_user(
    ryadom_session: str | None = Cookie(default=None),
) -> dict:
    if not ryadom_session:
        raise HTTPException(status_code=401, detail="Требуется вход в приложение.")
    token_hash = hash_token(ryadom_session)
    conn = get_connection()
    try:
        basic = conn.execute(
            "SELECT id FROM users WHERE session_token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not basic:
            raise HTTPException(status_code=401, detail="Сессия не найдена.")
        row = _select_user_row(conn, basic["id"])
        return _serialize_user(row)
    finally:
        conn.close()


def _upsert_telegram_user(
    tg_id: int,
    first_name: str,
    last_name: str | None,
    username: str | None,
    photo_url: str | None,
) -> tuple[dict, str]:
    full_name = " ".join(part for part in [first_name.strip(), (last_name or "").strip()] if part) or "Друг"
    clean_username = normalize_telegram_username(username)
    raw_token = generate_token(32)
    token_hash = hash_token(raw_token)

    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM users WHERE telegram_id = ?",
            (tg_id,),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE users
                SET name = ?, telegram_username = ?, avatar_url = ?, session_token_hash = ?
                WHERE id = ?
                """,
                (full_name[:40], clean_username or None, photo_url, token_hash, existing["id"]),
            )
            user_id = existing["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO users (name, avatar_emoji, plan, session_token_hash, telegram_id, telegram_username, avatar_url, invite_code)
                VALUES (?, '🤍', 'free', ?, ?, ?, ?, ?)
                """,
                (full_name[:40], token_hash, tg_id, clean_username or None, photo_url, generate_token(9)),
            )
            user_id = cur.lastrowid
        conn.commit()
        row = _select_user_row(conn, user_id)
        return _serialize_user(row), raw_token
    finally:
        conn.close()


def _serialize_reply(row) -> dict:
    item = dict(row)
    filename = item.get("media_filename")
    item["media_url"] = f"/api/media/{filename}" if filename else None
    return item


def _build_warm_postcard_png() -> bytes:
    width, height = 160, 120
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            r = min(255, int(28 + (x / width) * 180 + (y / height) * 35))
            g = min(255, int(22 + (x / width) * 115 + (y / height) * 28))
            b = min(255, int(20 + (y / height) * 45))
            row.extend((r, g, b))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


# --- Pages & Health ---


def _lookup_optional_user(session_token: str | None) -> dict | None:
    if not session_token:
        return None
    token_hash = hash_token(session_token)
    conn = get_connection()
    try:
        basic = conn.execute(
            "SELECT id FROM users WHERE session_token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not basic:
            return None
        row = _select_user_row(conn, basic["id"])
        return _serialize_user(row) if row else None
    finally:
        conn.close()


def _lookup_inviter(invite_code: str) -> dict | None:
    clean = invite_code.strip()
    if not clean:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, avatar_emoji FROM users WHERE invite_code = ?",
            (clean,),
        ).fetchone()
        if not row:
            return None
        return {
            "name": row["name"],
            "avatar_emoji": row["avatar_emoji"] or "🤍",
            "invite_code": clean,
        }
    finally:
        conn.close()


def _render_app_shell(
    request: Request,
    invite_code: str = "",
    force_register: bool = False,
) -> Response:
    if request.method == "HEAD":
        return Response(status_code=200, media_type="text/html; charset=utf-8")

    force_reg = force_register or request.query_params.get("register") == "1"
    session_cookie = None if force_reg else request.cookies.get(SESSION_COOKIE_NAME)
    current_user = _lookup_optional_user(session_cookie)
    inviter = _lookup_inviter(invite_code) if invite_code else None

    raw_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    if inviter:
        og_title = f"{inviter['avatar_emoji']} {inviter['name']} приглашает тебя в «Рядом»"
        og_desc = "Зарегистрируйся по ссылке — вы сразу появитесь друг у друга в друзьях на тёплой карте поддержки."
    else:
        og_title = "Рядом — Тёплый круг поддержки"
        og_desc = "Закрытый круг самых близких людей без лишних слов: карта друзей, тихие сигналы и копилка тепла."

    og_tags = (
        f'<meta property="og:type" content="website" />\n'
        f'  <meta property="og:title" content="{html.escape(og_title, quote=True)}" />\n'
        f'  <meta property="og:description" content="{html.escape(og_desc, quote=True)}" />'
    )
    raw_html = raw_html.replace("<!--RYADOM_OG_META-->", og_tags, 1)

    # Show registration/login immediately in HTML for unauthenticated visitors (zero blank-screen wait)
    if not current_user:
        raw_html = raw_html.replace(
            'id="onboardingView" class="card hidden"',
            'id="onboardingView" class="card"',
            1,
        )
        if inviter:
            banner_title = html.escape(
                f"{inviter['avatar_emoji']} {inviter['name']} приглашает вас в друзья!"
            )
            raw_html = raw_html.replace(
                'id="inviterBanner" class="card-soft hidden"',
                'id="inviterBanner" class="card-soft"',
                1,
            ).replace(
                "Вас пригласили в близкий круг!",
                banner_title,
                1,
            )

    bootstrap = {
        "authenticated": bool(current_user),
        "user": current_user,
        "free_friends_limit": _get_free_friends_limit(),
        "inviter": inviter,
        "pending_invite_code": invite_code.strip() if inviter else "",
        "auth_config": auth_config(),
    }
    safe_json = json.dumps(bootstrap, ensure_ascii=False).replace("<", "\\u003c")
    bootstrap_tag = f'<script id="ryadomBootstrap" type="application/json">{safe_json}</script>'
    raw_html = raw_html.replace("<!--RYADOM_BOOTSTRAP-->", bootstrap_tag, 1)

    resp = HTMLResponse(content=raw_html, status_code=200)
    if force_reg and request.cookies.get(SESSION_COOKIE_NAME):
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@app.api_route("/health", methods=["GET", "HEAD"])
def health() -> dict:
    conn = get_connection()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {"status": "ok", "service": "ryadom", "version": "0.3.3"}


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def index_page(request: Request):
    return _render_app_shell(request)


@app.api_route("/register", methods=["GET", "HEAD"], response_class=HTMLResponse)
def register_page(request: Request):
    return _render_app_shell(request, force_register=True)


@app.api_route("/invite/{invite_code}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def user_invite_page(invite_code: str, request: Request):
    return _render_app_shell(request, invite_code=invite_code)


@app.api_route("/r/{share_token}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def reply_page(share_token: str, request: Request):
    if request.method == "HEAD":
        return Response(status_code=200, media_type="text/html; charset=utf-8")
    return FileResponse(STATIC_DIR / "reply.html", media_type="text/html; charset=utf-8")


@app.api_route("/join/{invite_token}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def join_page(invite_token: str, request: Request):
    if request.method == "HEAD":
        return Response(status_code=200, media_type="text/html; charset=utf-8")
    return FileResponse(STATIC_DIR / "join.html", media_type="text/html; charset=utf-8")


@app.api_route("/manifest.webmanifest", methods=["GET", "HEAD"])
def manifest_file():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.api_route("/sw.js", methods=["GET", "HEAD"])
def service_worker_file():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


# --- Auth & Registration ---


@app.get("/api/auth/config")
def auth_config() -> dict:
    bot_token = _get_tg_bot_token()
    bot_username = _get_tg_bot_username()
    enabled = bool(bot_token and bot_username)
    return {
        "telegram_enabled": enabled,
        "telegram_bot_username": bot_username if enabled else None,
    }


@app.post("/api/auth/register", status_code=201)
def auth_register(payload: RegisterRequest, request: Request, response: Response) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Укажите ваше имя.")
    login_key = normalize_login(payload.login)
    if not login_key:
        raise HTTPException(status_code=422, detail="Укажите корректный телефон (+7...) или логин/@ник (от 3 символов без пробелов).")

    p_hash = hash_phone(payload.login) if login_key.startswith("tel:") else None
    tg_uname = normalize_telegram_username(payload.login) if payload.login.strip().startswith("@") else None
    pwd_hash = hash_password(payload.password)
    raw_token = generate_token(32)
    token_hash = hash_token(raw_token)
    inv_code = generate_token(9)
    emoji = payload.avatar_emoji.strip() or "🤍"

    conn = get_connection()
    try:
        dup = conn.execute("SELECT id FROM users WHERE login_key = ?", (login_key,)).fetchone()
        if dup:
            raise HTTPException(status_code=409, detail="Такой телефон или логин уже зарегистрирован — нажмите «Войти».")

        cur = conn.execute(
            """
            INSERT INTO users (name, avatar_emoji, plan, session_token_hash, login_key, password_hash, phone_hash, telegram_username, invite_code)
            VALUES (?, ?, 'free', ?, ?, ?, ?, ?, ?)
            """,
            (name, emoji, token_hash, login_key, pwd_hash, p_hash, tg_uname, inv_code),
        )
        new_user_id = cur.lastrowid

        # Auto-link friendship if registered through a friend's invite link
        clean_inv = payload.invite_code.strip()
        inviter_name = None
        if clean_inv:
            inviter = conn.execute(
                "SELECT id, name FROM users WHERE invite_code = ?",
                (clean_inv,),
            ).fetchone()
            if inviter and inviter["id"] != new_user_id:
                _link_mutual_friendship(conn, inviter["id"], new_user_id)
                inviter_name = inviter["name"]

        conn.commit()
        user = _serialize_user(_select_user_row(conn, new_user_id))
    finally:
        conn.close()

    _set_session_cookie(response, raw_token, request)
    return {"user": user, "free_friends_limit": _get_free_friends_limit(), "connected_with": inviter_name}


@app.post("/api/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict:
    login_key = normalize_login(payload.login)
    if not login_key:
        raise HTTPException(status_code=422, detail="Некорректный телефон или логин.")

    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE login_key = ?",
            (login_key,),
        ).fetchone()
        if not row or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Неверный телефон/логин или пароль.")

        raw_token = generate_token(32)
        token_hash = hash_token(raw_token)
        conn.execute("UPDATE users SET session_token_hash = ? WHERE id = ?", (token_hash, row["id"]))
        conn.commit()
        user = _serialize_user(_select_user_row(conn, row["id"]))
    finally:
        conn.close()

    _set_session_cookie(response, raw_token, request)
    return {"user": user, "free_friends_limit": _get_free_friends_limit()}


@app.post("/api/auth/logout")
def auth_logout(response: Response) -> dict:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@app.post("/api/auth/guest")
def auth_guest(payload: GuestAuthRequest, request: Request, response: Response) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Укажите имя.")
    emoji = payload.avatar_emoji.strip() or "🤍"
    tg_username = normalize_telegram_username(payload.telegram_username) or None
    raw_token = generate_token(32)
    token_hash = hash_token(raw_token)
    inv_code = generate_token(9)

    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO users (name, avatar_emoji, plan, session_token_hash, telegram_username, invite_code)
            VALUES (?, ?, 'free', ?, ?, ?)
            """,
            (name, emoji, token_hash, tg_username, inv_code),
        )
        user_id = cur.lastrowid
        clean_inv = payload.invite_code.strip()
        if clean_inv:
            inviter = conn.execute("SELECT id FROM users WHERE invite_code = ?", (clean_inv,)).fetchone()
            if inviter and inviter["id"] != user_id:
                _link_mutual_friendship(conn, inviter["id"], user_id)
        conn.commit()
        user = _serialize_user(_select_user_row(conn, user_id))
    finally:
        conn.close()

    _set_session_cookie(response, raw_token, request)
    return {"user": user, "free_friends_limit": _get_free_friends_limit()}


@app.post("/api/auth/telegram")
def auth_telegram(payload: TelegramLoginRequest, request: Request, response: Response) -> dict:
    bot_token = _get_tg_bot_token()
    if not bot_token:
        raise HTTPException(status_code=503, detail="Вход через Telegram ещё не настроен.")

    raw_dict = payload.model_dump()
    if not verify_telegram_login_data(raw_dict, bot_token):
        raise HTTPException(status_code=401, detail="Неверная или устаревшая подпись Telegram.")

    user, raw_token = _upsert_telegram_user(
        tg_id=payload.id,
        first_name=payload.first_name,
        last_name=payload.last_name,
        username=payload.username,
        photo_url=payload.photo_url,
    )
    _set_session_cookie(response, raw_token, request)
    return {"user": user, "free_friends_limit": _get_free_friends_limit()}


@app.post("/api/auth/telegram-webapp")
def auth_telegram_webapp(payload: TelegramWebAppAuthRequest, request: Request, response: Response) -> dict:
    bot_token = _get_tg_bot_token()
    if not bot_token:
        raise HTTPException(status_code=503, detail="Вход через Telegram Mini App не настроен.")

    tg_user = verify_telegram_webapp_init_data(payload.init_data, bot_token)
    if not tg_user:
        raise HTTPException(status_code=401, detail="Неверная подпись Telegram WebApp.")

    user, raw_token = _upsert_telegram_user(
        tg_id=int(tg_user["id"]),
        first_name=str(tg_user.get("first_name") or "Друг"),
        last_name=tg_user.get("last_name"),
        username=tg_user.get("username"),
        photo_url=tg_user.get("photo_url"),
    )
    _set_session_cookie(response, raw_token, request)
    return {"user": user, "free_friends_limit": _get_free_friends_limit()}


@app.post("/api/auth/telegram-deeplink/start")
def start_telegram_deeplink_login() -> dict:
    bot_token = _get_tg_bot_token()
    bot_username = _get_tg_bot_username()
    if not (bot_token and bot_username):
        raise HTTPException(status_code=503, detail="Бот Telegram ещё не подключён на сервере.")
    code = secrets.token_urlsafe(18)
    now = int(time.time())
    conn = get_connection()
    try:
        conn.execute("DELETE FROM tg_login_codes WHERE created_at < ?", (now - 900,))
        conn.execute(
            "INSERT INTO tg_login_codes (code, user_id, created_at, consumed) VALUES (?, NULL, ?, 0)",
            (code, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "code": code,
        "bot_username": bot_username,
        "bot_url": f"https://t.me/{bot_username}?start=login_{code}",
    }


@app.get("/api/auth/telegram-deeplink/poll/{code}")
def poll_telegram_deeplink_login(code: str, request: Request, response: Response) -> dict:
    now = int(time.time())
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT code, user_id, created_at, consumed FROM tg_login_codes WHERE code = ?",
            (code,),
        ).fetchone()
        if not row or row["consumed"] or row["created_at"] < now - 600:
            raise HTTPException(status_code=404, detail="Код входа истёк или уже использован.")
        if row["user_id"] is None:
            return {"status": "pending"}

        raw_token = generate_token(32)
        token_hash = hash_token(raw_token)
        conn.execute("UPDATE tg_login_codes SET consumed = 1 WHERE code = ?", (code,))
        conn.execute("UPDATE users SET session_token_hash = ? WHERE id = ?", (token_hash, row["user_id"]))
        conn.commit()
        user = _serialize_user(_select_user_row(conn, row["user_id"]))
    finally:
        conn.close()

    _set_session_cookie(response, raw_token, request)
    return {"status": "authenticated", "user": user, "free_friends_limit": _get_free_friends_limit()}


@app.post("/api/telegram/webhook/{secret}")
async def telegram_bot_webhook(secret: str, request: Request) -> dict:
    bot_token = _get_tg_bot_token()
    if not bot_token or not hmac.compare_digest(secret, _get_tg_webhook_secret(bot_token)):
        raise HTTPException(status_code=403, detail="Forbidden")

    update = await request.json()
    msg = update.get("message") or {}
    text = str(msg.get("text") or "").strip()
    from_user = msg.get("from") or {}
    chat_id = (msg.get("chat") or {}).get("id")

    if text.startswith("/start login_") and from_user.get("id"):
        code = text.split("login_", 1)[1].strip()
        now = int(time.time())
        conn = get_connection()
        try:
            code_row = conn.execute(
                "SELECT code FROM tg_login_codes WHERE code = ? AND consumed = 0 AND created_at >= ?",
                (code, now - 600),
            ).fetchone()
        finally:
            conn.close()

        if code_row:
            user, _ = _upsert_telegram_user(
                tg_id=int(from_user["id"]),
                first_name=str(from_user.get("first_name") or "Друг"),
                last_name=from_user.get("last_name"),
                username=from_user.get("username"),
                photo_url=None,
            )
            conn = get_connection()
            try:
                conn.execute("UPDATE tg_login_codes SET user_id = ? WHERE code = ?", (user["id"], code))
                conn.commit()
            finally:
                conn.close()

            if chat_id and os.environ.get("RYADOM_DISABLE_WEBHOOK_SYNC") != "1":
                public_url = os.environ.get("RYADOM_PUBLIC_URL", "https://ryadom.example.com").rstrip("/")
                try:
                    reply_body = json.dumps({
                        "chat_id": chat_id,
                        "text": f"🤍 {user['name']}, вход в «Рядом» подтверждён! Вернись на открытую вкладку браузера или нажми кнопку ниже:",
                        "reply_markup": {
                            "inline_keyboard": [[{"text": "Открыть мой круг 🤍", "url": public_url}]]
                        },
                    }).encode("utf-8")
                    req_send = urllib.request.Request(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        data=reply_body,
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    urllib.request.urlopen(req_send, timeout=4).read()
                except Exception:
                    pass

    return {"ok": True}


# --- Profile & User Invites ---


@app.get("/api/me")
def get_me(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        friends_count = conn.execute(
            "SELECT COUNT(*) FROM friends WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        replies_count = conn.execute(
            "SELECT COUNT(*) FROM replies WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        moments_count = conn.execute(
            "SELECT COUNT(*) FROM moments WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        unseen_inbox_count = conn.execute(
            "SELECT COUNT(*) FROM moment_recipients WHERE recipient_user_id = ? AND seen_at IS NULL",
            (user["id"],),
        ).fetchone()[0]
    finally:
        conn.close()
    return {
        "user": user,
        "free_friends_limit": _get_free_friends_limit(),
        "stats": {
            "friends_count": friends_count,
            "replies_count": replies_count,
            "moments_count": moments_count,
            "unseen_inbox_count": unseen_inbox_count,
        },
    }


@app.get("/api/public/user-invite/{invite_code}")
def get_public_user_invite(invite_code: str) -> dict:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, avatar_emoji FROM users WHERE invite_code = ?",
            (invite_code.strip(),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ссылка-приглашение не найдена.")
        return {"inviter": dict(row)}
    finally:
        conn.close()


@app.post("/api/invites/{invite_code}/connect")
def connect_by_user_invite(invite_code: str, user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        inviter = conn.execute(
            "SELECT id, name, avatar_emoji FROM users WHERE invite_code = ?",
            (invite_code.strip(),),
        ).fetchone()
        if not inviter:
            raise HTTPException(status_code=404, detail="Ссылка-приглашение не найдена.")
        if inviter["id"] == user["id"]:
            raise HTTPException(status_code=400, detail="Это ваша собственная ссылка-приглашение.")

        already = conn.execute(
            "SELECT id FROM friends WHERE user_id = ? AND friend_user_id = ?",
            (user["id"], inviter["id"]),
        ).fetchone()
        limit = _get_free_friends_limit()
        if not already and limit > 0:
            count = conn.execute(
                "SELECT COUNT(*) FROM friends WHERE user_id = ?", (user["id"],)
            ).fetchone()[0]
            if user["plan"] == "free" and count >= limit:
                raise HTTPException(
                    status_code=402,
                    detail={
                        "code": "FREE_LIMIT_REACHED",
                        "message": f"В бесплатном круге доступно до {limit} близких. Откройте «Тёплый дом · Plus», чтобы добавить больше друзей.",
                        "limit": limit,
                    },
                )

        _link_mutual_friendship(conn, inviter["id"], user["id"])
        conn.commit()
        return {"ok": True, "inviter_name": inviter["name"]}
    finally:
        conn.close()


@app.post("/api/me/phone")
def bind_my_phone(payload: PhoneBindRequest, user: dict = Depends(get_current_user)) -> dict:
    p_hash = hash_phone(payload.phone)
    if not p_hash:
        raise HTTPException(status_code=422, detail="Укажите корректный номер телефона (от 10 цифр).")
    conn = get_connection()
    try:
        conn.execute("UPDATE users SET phone_hash = ? WHERE id = ?", (p_hash, user["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "has_phone": True}


@app.post("/api/contacts/match")
def match_contacts(payload: ContactsMatchRequest, user: dict = Depends(get_current_user)) -> dict:
    prepared: list[tuple[str, str]] = []
    seen_hashes: set[str] = set()
    for item in payload.contacts:
        clean_name = item.name.strip()
        if not clean_name:
            continue
        p_hash = hash_phone(item.phone) if item.phone else ""
        if p_hash and p_hash in seen_hashes:
            continue
        if p_hash:
            seen_hashes.add(p_hash)
        prepared.append((clean_name, p_hash))

    all_hashes = [h for _, h in prepared if h]
    matched_users: dict[str, dict] = {}
    existing_friend_hashes: set[str] = set()

    conn = get_connection()
    try:
        if all_hashes:
            placeholders = ",".join("?" for _ in all_hashes)
            rows = conn.execute(
                f"SELECT id, name, telegram_username, phone_hash FROM users WHERE phone_hash IN ({placeholders}) AND id != ?",
                (*all_hashes, user["id"]),
            ).fetchall()
            for r in rows:
                matched_users[r["phone_hash"]] = {
                    "id": r["id"],
                    "name": r["name"],
                    "telegram_username": r["telegram_username"],
                }
        f_rows = conn.execute(
            "SELECT phone_hash FROM friends WHERE user_id = ? AND phone_hash IS NOT NULL",
            (user["id"],),
        ).fetchall()
        existing_friend_hashes = {r["phone_hash"] for r in f_rows}
    finally:
        conn.close()

    results = []
    for clean_name, p_hash in prepared:
        match = matched_users.get(p_hash) if p_hash else None
        results.append(
            {
                "name": clean_name,
                "phone_hash": p_hash or None,
                "already_in_ryadom": bool(match),
                "matched_user_id": match["id"] if match else None,
                "matched_user_name": match["name"] if match else None,
                "telegram_username": match["telegram_username"] if match else None,
                "already_in_circle": bool(p_hash and p_hash in existing_friend_hashes),
            }
        )

    results.sort(key=lambda x: (not x["already_in_ryadom"], x["name"].lower()))
    return {"matches": results, "in_ryadom_count": sum(1 for r in results if r["already_in_ryadom"])}


@app.post("/api/me/upgrade-demo")
def upgrade_demo(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        conn.execute("UPDATE users SET plan = 'plus' WHERE id = ?", (user["id"],))
        conn.commit()
        updated = _serialize_user(_select_user_row(conn, user["id"]))
    finally:
        conn.close()
    return {"user": updated, "message": "Подписка «Тёплый дом · Plus» активирована для демонстрации."}


@app.post("/api/me/demo-seed")
def seed_demo_data(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        existing_friends = conn.execute(
            "SELECT COUNT(*) FROM friends WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        demo_user_ids: dict[str, int] = {}

        if existing_friends == 0:
            demo_friends = [
                ("Даша", "Жена", 1, "🤍", "dasha_warm"),
                ("Макс", "Лучший друг", 2, "☕", "maks_bro"),
                ("Алина", "Сестра", 2, "🌿", "alina_sis"),
            ]
            for fname, rel, orbit, emoji, tg_u in demo_friends:
                cur_u = conn.execute(
                    """
                    INSERT INTO users (name, avatar_emoji, plan, session_token_hash, telegram_username, invite_code)
                    VALUES (?, ?, 'free', ?, ?, ?)
                    """,
                    (fname, emoji, hash_token(generate_token(24)), tg_u, generate_token(9)),
                )
                f_uid = cur_u.lastrowid
                demo_user_ids[fname] = f_uid
                conn.execute(
                    """
                    INSERT INTO friends (user_id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'accepted')
                    """,
                    (user["id"], f_uid, fname, rel, orbit, emoji, generate_token(16), tg_u),
                )

        existing_replies = conn.execute(
            "SELECT COUNT(*) FROM replies WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        if existing_replies == 0:
            share_token = generate_token(18)
            cur = conn.execute(
                "INSERT INTO moments (user_id, mood_level, note, target_orbit, share_token, status) VALUES (?, 'hug', ?, 2, ?, 'active')",
                (user["id"], "Просто выдохнуть и услышать своих.", share_token),
            )
            moment_id = cur.lastrowid

            postcard_name = f"{secrets.token_hex(16)}.png"
            (get_media_dir() / postcard_name).write_bytes(_build_warm_postcard_png())

            demo_replies = [
                (
                    "Даша",
                    "🤍",
                    "text",
                    "Когда тебе вдруг станет грустно, просто загляни сюда — тут тепло. Я рядом и очень тебя люблю.",
                    None,
                    None,
                    0,
                ),
                (
                    "Макс",
                    "☕",
                    "text",
                    "Бро, ты не обязан всё тащить в одиночку. Выдыхай, вечером созвонимся или просто помолчим за чаем.",
                    None,
                    None,
                    0,
                ),
                (
                    "Алина",
                    "🌿",
                    "photo",
                    "Солнечная открытка на тяжёлый день — трудности временны, а твои люди с тобой.",
                    postcard_name,
                    "image/png",
                    0,
                ),
            ]
            for rname, remoji, rkind, rtext, mfile, mmime, dur in demo_replies:
                conn.execute(
                    """
                    INSERT INTO replies (moment_id, user_id, sender_user_id, friend_name, friend_emoji, kind, text_content, media_filename, media_mime, duration_sec)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (moment_id, user["id"], demo_user_ids.get(rname), rname, remoji, rkind, rtext, mfile, mmime, dur),
                )

        # Seed 1 incoming signal from Макс so the user sees how in-app Inbox works
        existing_inbox = conn.execute(
            "SELECT COUNT(*) FROM moment_recipients WHERE recipient_user_id = ?", (user["id"],)
        ).fetchone()[0]
        maks_uid = demo_user_ids.get("Макс")
        if existing_inbox == 0 and maks_uid:
            in_cur = conn.execute(
                "INSERT INTO moments (user_id, mood_level, note, target_orbit, share_token, status) VALUES (?, 'voices', ?, 2, ?, 'active')",
                (maks_uid, "Непростая неделя выдалась — скажи пару слов, когда будет минутка.", generate_token(18)),
            )
            conn.execute(
                "INSERT INTO moment_recipients (moment_id, recipient_user_id) VALUES (?, ?)",
                (in_cur.lastrowid, user["id"]),
            )

        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


# --- Friends & Orbits ---


@app.get("/api/friends")
def list_friends(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status, created_at
            FROM friends WHERE user_id = ? ORDER BY orbit ASC, id ASC
            """,
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()
    return {
        "friends": [_serialize_friend(r) for r in rows],
        "plan": user["plan"],
        "free_limit": _get_free_friends_limit(),
    }


@app.post("/api/friends/find-and-add", status_code=201)
def find_and_add_registered_friend(payload: FriendFindAddRequest, user: dict = Depends(get_current_user)) -> dict:
    q = payload.query.strip()
    login_k = normalize_login(q)
    p_hash = hash_phone(q)
    tg_u = normalize_telegram_username(q)

    conn = get_connection()
    try:
        target = None
        if login_k:
            target = conn.execute("SELECT id, name FROM users WHERE login_key = ? AND id != ?", (login_k, user["id"])).fetchone()
        if not target and p_hash:
            target = conn.execute("SELECT id, name FROM users WHERE phone_hash = ? AND id != ?", (p_hash, user["id"])).fetchone()
        if not target and tg_u:
            target = conn.execute(
                "SELECT id, name FROM users WHERE lower(telegram_username) = lower(?) AND id != ?",
                (tg_u, user["id"]),
            ).fetchone()

        if not target:
            raise HTTPException(
                status_code=404,
                detail="Пользователь ещё не зарегистрирован в «Рядом». Отправь ему свою ссылку-приглашение ниже — как только он зарегистрируется, он сразу появится у тебя в друзьях!",
            )

        already = conn.execute(
            "SELECT id FROM friends WHERE user_id = ? AND friend_user_id = ?",
            (user["id"], target["id"]),
        ).fetchone()
        limit = _get_free_friends_limit()
        if not already and limit > 0:
            count = conn.execute("SELECT COUNT(*) FROM friends WHERE user_id = ?", (user["id"],)).fetchone()[0]
            if user["plan"] == "free" and count >= limit:
                raise HTTPException(
                    status_code=402,
                    detail={
                        "code": "FREE_LIMIT_REACHED",
                        "message": f"В бесплатном круге доступно до {limit} близких. Откройте «Тёплый дом · Plus», чтобы добавить больше друзей.",
                        "limit": limit,
                    },
                )

        _link_mutual_friendship(conn, user["id"], target["id"], orbit_for_a=payload.orbit, relation_for_a=payload.relation.strip())
        conn.commit()
        friend_row = conn.execute(
            """
            SELECT id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status, created_at
            FROM friends WHERE user_id = ? AND friend_user_id = ?
            """,
            (user["id"], target["id"]),
        ).fetchone()
        return {"matched": True, "friend": _serialize_friend(friend_row)}
    finally:
        conn.close()


@app.post("/api/friends", status_code=201)
def create_friend(payload: FriendCreateRequest, user: dict = Depends(get_current_user)) -> dict:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Имя друга не может быть пустым.")
    tg_username = normalize_telegram_username(payload.telegram_username) or None
    p_hash = hash_phone(payload.phone) if payload.phone else None

    conn = get_connection()
    try:
        limit = _get_free_friends_limit()
        if limit > 0:
            count = conn.execute(
                "SELECT COUNT(*) FROM friends WHERE user_id = ?", (user["id"],)
            ).fetchone()[0]
            if user["plan"] == "free" and count >= limit:
                raise HTTPException(
                    status_code=402,
                    detail={
                        "code": "FREE_LIMIT_REACHED",
                        "message": f"В бесплатном круге доступно до {limit} близких. Откройте «Тёплый дом · Plus», чтобы добавить больше друзей.",
                        "limit": limit,
                    },
                )

        # Auto-link if this phone or @username already belongs to a registered user
        matched_user = None
        if p_hash:
            matched_user = conn.execute("SELECT id FROM users WHERE phone_hash = ? AND id != ?", (p_hash, user["id"])).fetchone()
        if not matched_user and tg_username:
            matched_user = conn.execute(
                "SELECT id FROM users WHERE lower(telegram_username) = lower(?) AND id != ?",
                (tg_username, user["id"]),
            ).fetchone()

        if matched_user:
            _link_mutual_friendship(conn, user["id"], matched_user["id"], orbit_for_a=payload.orbit, relation_for_a=payload.relation.strip())
            conn.commit()
            row = conn.execute(
                """
                SELECT id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status, created_at
                FROM friends WHERE user_id = ? AND friend_user_id = ?
                """,
                (user["id"], matched_user["id"]),
            ).fetchone()
            return {"friend": _serialize_friend(row)}

        invite_token = generate_token(16)
        cur = conn.execute(
            """
            INSERT INTO friends (user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'invited')
            """,
            (
                user["id"],
                name,
                payload.relation.strip() or "Близкий друг",
                payload.orbit,
                payload.avatar_emoji.strip() or "✨",
                invite_token,
                tg_username,
                p_hash,
            ),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status, created_at
            FROM friends WHERE id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
        friend = _serialize_friend(row)
    finally:
        conn.close()
    return {"friend": friend}


@app.patch("/api/friends/{friend_id}")
def update_friend(friend_id: int, payload: FriendUpdateRequest, user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        existing = conn.execute("SELECT id, orbit, relation FROM friends WHERE id = ? AND user_id = ?", (friend_id, user["id"])).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Друг не найден.")
        new_orbit = payload.orbit if payload.orbit is not None else existing["orbit"]
        new_rel = payload.relation.strip() if payload.relation is not None else existing["relation"]
        conn.execute(
            "UPDATE friends SET orbit = ?, relation = ? WHERE id = ?",
            (new_orbit, new_rel or "Близкий друг", friend_id),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT id, friend_user_id, name, relation, orbit, avatar_emoji, invite_token, telegram_username, phone_hash, status, created_at
            FROM friends WHERE id = ?
            """,
            (friend_id,),
        ).fetchone()
        return {"friend": _serialize_friend(row)}
    finally:
        conn.close()


@app.delete("/api/friends/{friend_id}")
def delete_friend(friend_id: int, user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        cur = conn.execute(
            "DELETE FROM friends WHERE id = ? AND user_id = ?",
            (friend_id, user["id"]),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Друг не найден.")
    finally:
        conn.close()
    return {"deleted": True}


# --- Legacy Public Friend Invite Flow (/join/{invite_token}) ---


@app.get("/api/public/invites/{invite_token}")
def get_public_invite(invite_token: str) -> dict:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT f.id, f.name AS friend_name, f.relation, f.orbit, f.status, f.telegram_username,
                   u.name AS inviter_name, u.avatar_emoji AS inviter_emoji, u.telegram_username AS inviter_tg,
                   u.invite_code AS inviter_code
            FROM friends f
            JOIN users u ON u.id = f.user_id
            WHERE f.invite_token = ?
            """,
            (invite_token,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Приглашение не найдено.")
    finally:
        conn.close()
    return {"invite": dict(row)}


@app.post("/api/public/invites/{invite_token}/accept")
def accept_public_invite(
    invite_token: str,
    payload: InviteAcceptRequest,
    ryadom_session: str | None = Cookie(default=None),
) -> dict:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, user_id, name, telegram_username FROM friends WHERE invite_token = ?",
            (invite_token,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Приглашение не найдено.")

        linked_uid = None
        if ryadom_session:
            sess = conn.execute(
                "SELECT id FROM users WHERE session_token_hash = ?",
                (hash_token(ryadom_session),),
            ).fetchone()
            if sess and sess["id"] != row["user_id"]:
                linked_uid = sess["id"]

        new_name = payload.name.strip() or row["name"]
        new_tg = normalize_telegram_username(payload.telegram_username) or row["telegram_username"]
        conn.execute(
            "UPDATE friends SET name = ?, telegram_username = ?, friend_user_id = COALESCE(?, friend_user_id), status = 'accepted' WHERE id = ?",
            (new_name[:40], new_tg, linked_uid, row["id"]),
        )
        if linked_uid:
            _link_mutual_friendship(conn, row["user_id"], linked_uid)
        conn.commit()
        updated = dict(
            conn.execute(
                "SELECT id, friend_user_id, name, relation, orbit, status, telegram_username FROM friends WHERE id = ?",
                (row["id"],),
            ).fetchone()
        )
    finally:
        conn.close()
    return {"ok": True, "friend": updated}


# --- Support Moments & In-App Delivery ---


@app.get("/api/moments")
def list_moments(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT m.id, m.mood_level, m.note, m.target_orbit, m.share_token, m.status, m.created_at,
                   COUNT(DISTINCT r.id) AS replies_count,
                   COUNT(DISTINCT mr.recipient_user_id) AS delivered_count
            FROM moments m
            LEFT JOIN replies r ON r.moment_id = m.id
            LEFT JOIN moment_recipients mr ON mr.moment_id = m.id
            WHERE m.user_id = ?
            GROUP BY m.id
            ORDER BY m.id DESC
            LIMIT 25
            """,
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        d = dict(row)
        d["mood_label"] = MOOD_LABELS.get(d["mood_level"], "Нужна поддержка")
        d["share_path"] = f"/r/{d['share_token']}"
        items.append(d)
    return {"moments": items}


@app.post("/api/moments", status_code=201)
def create_moment(payload: MomentCreateRequest, request: Request, user: dict = Depends(get_current_user)) -> dict:
    share_token = generate_token(20)
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO moments (user_id, mood_level, note, target_orbit, share_token, status) VALUES (?, ?, ?, ?, ?, 'active')",
            (user["id"], payload.mood_level, payload.note.strip(), payload.target_orbit, share_token),
        )
        moment_id = cur.lastrowid

        # Determine target friends inside the app
        if payload.friend_ids:
            placeholders = ",".join("?" for _ in payload.friend_ids)
            target_friends = conn.execute(
                f"SELECT id, name, friend_user_id FROM friends WHERE user_id = ? AND id IN ({placeholders})",
                (user["id"], *payload.friend_ids),
            ).fetchall()
        else:
            target_friends = conn.execute(
                "SELECT id, name, friend_user_id FROM friends WHERE user_id = ? AND orbit <= ?",
                (user["id"], payload.target_orbit),
            ).fetchall()

        delivered_names: list[str] = []
        pending_names: list[str] = []
        for f in target_friends:
            if f["friend_user_id"]:
                conn.execute(
                    "INSERT OR IGNORE INTO moment_recipients (moment_id, recipient_user_id) VALUES (?, ?)",
                    (moment_id, f["friend_user_id"]),
                )
                delivered_names.append(f["name"])
            else:
                pending_names.append(f["name"])

        conn.commit()
        row = conn.execute(
            "SELECT id, mood_level, note, target_orbit, share_token, status, created_at FROM moments WHERE id = ?",
            (moment_id,),
        ).fetchone()
    finally:
        conn.close()

    moment = dict(row)
    moment["mood_label"] = MOOD_LABELS.get(moment["mood_level"], "Нужна поддержка")
    moment["share_path"] = f"/r/{moment['share_token']}"
    base_url = str(request.base_url).rstrip("/")
    moment["share_url"] = f"{base_url}{moment['share_path']}"
    moment["replies_count"] = 0
    moment["delivered_count"] = len(delivered_names)
    moment["delivered_to"] = delivered_names
    moment["pending_unregistered"] = pending_names
    return {"moment": moment}


# --- In-App Friends Inbox ("Кому я нужен сейчас") ---


@app.get("/api/inbox")
def get_inbox(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT m.id AS moment_id, m.mood_level, m.note, m.created_at,
                   u.id AS author_id, u.name AS author_name, u.avatar_emoji AS author_emoji,
                   mr.seen_at, mr.replied_at,
                   (SELECT COUNT(*) FROM replies r WHERE r.moment_id = m.id AND r.sender_user_id = ?) AS my_replies_count
            FROM moment_recipients mr
            JOIN moments m ON m.id = mr.moment_id
            JOIN users u ON u.id = m.user_id
            WHERE mr.recipient_user_id = ?
            ORDER BY m.id DESC
            LIMIT 50
            """,
            (user["id"], user["id"]),
        ).fetchall()
    finally:
        conn.close()

    items = []
    unseen = 0
    for r in rows:
        d = dict(r)
        d["mood_label"] = MOOD_LABELS.get(d["mood_level"], "Нужна поддержка")
        if not d["seen_at"]:
            unseen += 1
        items.append(d)
    return {"inbox": items, "unseen_count": unseen}


@app.post("/api/inbox/mark-seen")
def mark_inbox_seen(user: dict = Depends(get_current_user)) -> dict:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE moment_recipients SET seen_at = datetime('now') WHERE recipient_user_id = ? AND seen_at IS NULL",
            (user["id"],),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@app.post("/api/inbox/{moment_id}/replies", status_code=201)
async def reply_to_inbox_moment(
    moment_id: int,
    kind: Literal["text", "voice", "video_circle", "photo"] = Form(default="text"),
    text_content: str = Form(default="", max_length=800),
    duration_sec: int = Form(default=0, ge=0, le=300),
    media: UploadFile | None = File(default=None),
    user: dict = Depends(get_current_user),
) -> dict:
    clean_text = text_content.strip()
    conn = get_connection()
    try:
        mr = conn.execute(
            """
            SELECT mr.id, m.user_id AS moment_owner_id
            FROM moment_recipients mr
            JOIN moments m ON m.id = mr.moment_id
            WHERE mr.moment_id = ? AND mr.recipient_user_id = ?
            """,
            (moment_id, user["id"]),
        ).fetchone()
        if not mr:
            raise HTTPException(status_code=404, detail="Сигнал не найден во входящих.")

        saved_filename = None
        saved_mime = None
        if kind == "text":
            if not clean_text:
                raise HTTPException(status_code=422, detail="Напишите пару тёплых слов.")
        else:
            if media is None:
                raise HTTPException(status_code=422, detail="Приложите запись или фото.")
            raw_bytes = await media.read(MAX_MEDIA_BYTES + 1)
            try:
                saved_mime, ext = validate_media_upload(media.content_type, len(raw_bytes), kind)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            saved_filename = f"{secrets.token_hex(16)}.{ext}"
            (get_media_dir() / saved_filename).write_bytes(raw_bytes)

        cur = conn.execute(
            """
            INSERT INTO replies (moment_id, user_id, sender_user_id, friend_name, friend_emoji, kind, text_content, media_filename, media_mime, duration_sec)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                moment_id,
                mr["moment_owner_id"],
                user["id"],
                user["name"],
                user["avatar_emoji"] or "🤍",
                kind,
                clean_text,
                saved_filename,
                saved_mime,
                duration_sec,
            ),
        )
        conn.execute(
            "UPDATE moment_recipients SET seen_at = COALESCE(seen_at, datetime('now')), replied_at = datetime('now') WHERE id = ?",
            (mr["id"],),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, moment_id, friend_name, friend_emoji, kind, text_content, media_filename, media_mime, duration_sec, created_at FROM replies WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    finally:
        conn.close()

    return {"reply": _serialize_reply(row)}


# --- Fallback Guest Reply Flow (/r/{share_token}) ---


@app.get("/api/public/moments/{share_token}")
def get_public_moment(share_token: str) -> dict:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT m.id, m.mood_level, m.note, m.target_orbit, m.share_token, m.created_at,
                   u.name AS author_name, u.avatar_emoji AS author_emoji
            FROM moments m
            JOIN users u ON u.id = m.user_id
            WHERE m.share_token = ?
            """,
            (share_token,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ссылка поддержки не найдена или устарела.")
        replies_count = conn.execute(
            "SELECT COUNT(*) FROM replies WHERE moment_id = ?", (row["id"],)
        ).fetchone()[0]
    finally:
        conn.close()

    data = dict(row)
    data["mood_label"] = MOOD_LABELS.get(data["mood_level"], "Нужна поддержка")
    data["replies_count"] = replies_count
    return {"moment": data}


@app.post("/api/public/moments/{share_token}/replies", status_code=201)
async def create_public_reply(
    share_token: str,
    request: Request,
    friend_name: str = Form(..., min_length=1, max_length=40),
    friend_emoji: str = Form(default="🤍", max_length=8),
    kind: Literal["text", "voice", "video_circle", "photo"] = Form(default="text"),
    text_content: str = Form(default="", max_length=800),
    duration_sec: int = Form(default=0, ge=0, le=300),
    media: UploadFile | None = File(default=None),
) -> dict:
    client_ip = request.client.host if request.client else "unknown"
    if not reply_rate_limiter.allow(f"{client_ip}:{share_token}"):
        raise HTTPException(status_code=429, detail="Слишком много отправок подряд. Попробуйте через минуту.")

    clean_name = friend_name.strip()
    if not clean_name:
        raise HTTPException(status_code=422, detail="Напишите, как вас подписать.")
    clean_text = text_content.strip()

    conn = get_connection()
    try:
        moment = conn.execute(
            "SELECT id, user_id FROM moments WHERE share_token = ?",
            (share_token,),
        ).fetchone()
        if not moment:
            raise HTTPException(status_code=404, detail="Ссылка поддержки не найдена.")

        saved_filename = None
        saved_mime = None

        if kind == "text":
            if not clean_text:
                raise HTTPException(status_code=422, detail="Напишите пару тёплых слов.")
        else:
            if media is None:
                raise HTTPException(status_code=422, detail="Приложите запись или фото.")
            raw_bytes = await media.read(MAX_MEDIA_BYTES + 1)
            try:
                saved_mime, ext = validate_media_upload(media.content_type, len(raw_bytes), kind)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            saved_filename = f"{secrets.token_hex(16)}.{ext}"
            target_path = get_media_dir() / saved_filename
            target_path.write_bytes(raw_bytes)

        cur = conn.execute(
            """
            INSERT INTO replies (moment_id, user_id, friend_name, friend_emoji, kind, text_content, media_filename, media_mime, duration_sec)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                moment["id"],
                moment["user_id"],
                clean_name,
                friend_emoji.strip() or "🤍",
                kind,
                clean_text,
                saved_filename,
                saved_mime,
                duration_sec,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, moment_id, friend_name, friend_emoji, kind, text_content, media_filename, media_mime, duration_sec, created_at FROM replies WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    finally:
        conn.close()

    return {"reply": _serialize_reply(row)}


# --- Warmth Capsule ("Копилка тепла") ---


@app.get("/api/capsule")
def get_capsule(
    friend: str | None = None,
    kind: str | None = None,
    user: dict = Depends(get_current_user),
) -> dict:
    query = """
        SELECT r.id, r.moment_id, r.friend_name, r.friend_emoji, r.kind, r.text_content,
               r.media_filename, r.media_mime, r.duration_sec, r.created_at,
               m.mood_level, m.note AS moment_note
        FROM replies r
        JOIN moments m ON m.id = r.moment_id
        WHERE r.user_id = ?
    """
    params: list = [user["id"]]
    if friend:
        query += " AND r.friend_name = ?"
        params.append(friend)
    if kind in {"text", "voice", "video_circle", "photo"}:
        query += " AND r.kind = ?"
        params.append(kind)
    query += " ORDER BY r.id DESC LIMIT 100"

    conn = get_connection()
    try:
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    return {"replies": [_serialize_reply(r) for r in rows]}


@app.get("/api/media/{filename}")
def get_media(filename: str):
    if not is_safe_media_filename(filename):
        raise HTTPException(status_code=400, detail="Некорректное имя файла.")
    media_dir = get_media_dir().resolve()
    file_path = (media_dir / filename).resolve()
    if file_path.parent != media_dir or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Медиафайл не найден.")
    return FileResponse(file_path, headers={"Cache-Control": "public, max-age=86400"})
