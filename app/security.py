import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from urllib.parse import parse_qsl

MAX_MEDIA_BYTES = 15 * 1024 * 1024  # 15 MB

SAFE_MEDIA_FILENAME_RE = re.compile(
    r"^[a-f0-9]{32}\.(webm|mp4|m4a|ogg|mp3|jpg|jpeg|png|webp)$"
)

ALLOWED_MEDIA_EXTENSIONS: dict[str, str] = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/mp4": "mp4",
    "video/mp4": "mp4",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/aac": "m4a",
    "audio/ogg": "ogg",
    "video/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


def generate_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 200_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not password or not stored or not stored.startswith("pbkdf2_sha256$"):
        return False
    parts = stored.split("$")
    if len(parts) != 4:
        return False
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    salt, expected_hex = parts[2], parts[3]
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    return hmac.compare_digest(dk.hex(), expected_hex)


def normalize_login(raw: str) -> str:
    """Normalize phone or @handle/email login key into a canonical unique identifier."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    phone = normalize_phone(cleaned)
    if phone and not re.search(r"[A-Za-zА-Яа-яЁё@]", cleaned):
        return f"tel:{phone}"
    handle = cleaned.lstrip("@").strip().lower()
    if len(handle) < 3 or len(handle) > 64 or re.search(r"\s", handle):
        return ""
    return f"id:{handle}"


def normalize_phone(raw: str) -> str:
    """Normalize a phone string to 10-15 digits (Russian 8XXXXXXXXXX -> 7XXXXXXXXXX)."""
    digits = re.sub(r"\D+", "", raw or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if len(digits) == 10 and digits.startswith("9"):
        digits = "7" + digits
    if not (10 <= len(digits) <= 15):
        return ""
    return digits


def hash_phone(raw: str) -> str:
    normalized = normalize_phone(raw)
    if not normalized:
        return ""
    salt = os.environ.get("RYADOM_PHONE_SALT", "ryadom-contact-salt-v1")
    return hashlib.sha256(f"{salt}:{normalized}".encode("utf-8")).hexdigest()


def normalize_telegram_username(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = raw.strip().lstrip("@").strip()
    if not cleaned:
        return ""
    return cleaned[:64]


def verify_telegram_login_data(data: dict, bot_token: str, max_age_sec: int = 86400) -> bool:
    """Verify Telegram Login Widget payload using official HMAC-SHA256 algorithm."""
    if not bot_token or not isinstance(data, dict):
        return False
    received_hash = str(data.get("hash") or "").lower()
    if not received_hash:
        return False
    try:
        auth_date = int(data.get("auth_date") or 0)
    except (TypeError, ValueError):
        return False
    if auth_date <= 0 or abs(int(time.time()) - auth_date) > max_age_sec:
        return False

    pairs = []
    for key in sorted(data.keys()):
        if key == "hash" or data[key] is None or data[key] == "":
            continue
        pairs.append(f"{key}={data[key]}")
    data_check_string = "\n".join(pairs)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected_hash, received_hash)


def verify_telegram_webapp_init_data(init_data: str, bot_token: str, max_age_sec: int = 86400) -> dict | None:
    """Verify Telegram Mini App initData string and return parsed user dict if valid."""
    if not bot_token or not init_data:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", "").lower()
    if not received_hash:
        return None
    try:
        auth_date = int(parsed.get("auth_date") or 0)
    except (TypeError, ValueError):
        return None
    if auth_date <= 0 or abs(int(time.time()) - auth_date) > max_age_sec:
        return None

    data_check_string = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        return None

    user_raw = parsed.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(user_obj, dict) or not user_obj.get("id"):
        return None
    return user_obj


def normalize_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";")[0].strip().lower()


def validate_media_upload(content_type: str | None, size_bytes: int, kind: str) -> tuple[str, str]:
    """Validate uploaded media MIME type and size, returning (normalized_mime, ext)."""
    if size_bytes <= 0:
        raise ValueError("Пустой медиафайл.")
    if size_bytes > MAX_MEDIA_BYTES:
        raise ValueError("Файл больше 15 МБ.")

    mime = normalize_content_type(content_type)
    if mime not in ALLOWED_MEDIA_EXTENSIONS:
        raise ValueError("Неподдерживаемый формат файла.")

    if kind == "voice" and not (mime.startswith("audio/") or mime == "video/webm"):
        raise ValueError("Для голосового требуется аудиофайл.")
    if kind == "video_circle" and not mime.startswith("video/"):
        raise ValueError("Для кружочка требуется видеофайл.")
    if kind == "photo" and not mime.startswith("image/"):
        raise ValueError("Для фото требуется изображение.")

    return mime, ALLOWED_MEDIA_EXTENSIONS[mime]


def is_safe_media_filename(filename: str) -> bool:
    return bool(SAFE_MEDIA_FILENAME_RE.match(filename))


class SlidingWindowRateLimiter:
    """Thread-safe in-memory rate limiter for public reply endpoint."""

    def __init__(self, max_requests: int = 20, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._hits[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
