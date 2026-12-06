import os
import sqlite3
from pathlib import Path


def get_data_dir() -> Path:
    data_dir = Path(os.environ.get("RYADOM_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data")))
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "media").mkdir(parents=True, exist_ok=True)
    return data_dir


def get_db_path() -> Path:
    return get_data_dir() / "ryadom.db"


def get_media_dir() -> Path:
    return get_data_dir() / "media"


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_db_path()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_columns(conn: sqlite3.Connection, table: str, columns_ddl: dict[str, str]) -> None:
    existing = {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for col_name, col_type in columns_ddl.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")


def init_db() -> None:
    conn = get_connection()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                avatar_emoji TEXT NOT NULL DEFAULT '🤍',
                plan TEXT NOT NULL DEFAULT 'free' CHECK (plan IN ('free', 'plus')),
                session_token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS friends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                relation TEXT NOT NULL DEFAULT 'Близкий друг',
                orbit INTEGER NOT NULL DEFAULT 2 CHECK (orbit IN (1, 2, 3)),
                avatar_emoji TEXT NOT NULL DEFAULT '✨',
                invite_token TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS moments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                mood_level TEXT NOT NULL CHECK (mood_level IN ('hug', 'voices', 'sos')),
                note TEXT NOT NULL DEFAULT '',
                target_orbit INTEGER NOT NULL DEFAULT 2 CHECK (target_orbit IN (1, 2, 3)),
                share_token TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS moment_recipients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                moment_id INTEGER NOT NULL REFERENCES moments(id) ON DELETE CASCADE,
                recipient_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                seen_at TEXT,
                replied_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(moment_id, recipient_user_id)
            );

            CREATE TABLE IF NOT EXISTS replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                moment_id INTEGER NOT NULL REFERENCES moments(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                friend_name TEXT NOT NULL,
                friend_emoji TEXT NOT NULL DEFAULT '🤍',
                kind TEXT NOT NULL CHECK (kind IN ('text', 'voice', 'video_circle', 'photo')),
                text_content TEXT NOT NULL DEFAULT '',
                media_filename TEXT,
                media_mime TEXT,
                duration_sec INTEGER DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS tg_login_codes (
                code TEXT PRIMARY KEY,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                created_at INTEGER NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            """
        )

        _ensure_columns(
            conn,
            "users",
            {
                "telegram_id": "INTEGER",
                "telegram_username": "TEXT",
                "avatar_url": "TEXT",
                "phone_hash": "TEXT",
                "login_key": "TEXT",
                "password_hash": "TEXT",
                "invite_code": "TEXT",
            },
        )
        _ensure_columns(
            conn,
            "friends",
            {
                "telegram_username": "TEXT",
                "phone_hash": "TEXT",
                "status": "TEXT NOT NULL DEFAULT 'invited'",
                "friend_user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
            },
        )
        _ensure_columns(
            conn,
            "replies",
            {
                "sender_user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
            },
        )

        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_friends_user ON friends(user_id);
            CREATE INDEX IF NOT EXISTS idx_friends_linked_user ON friends(friend_user_id);
            CREATE INDEX IF NOT EXISTS idx_moments_user ON moments(user_id);
            CREATE INDEX IF NOT EXISTS idx_moments_share ON moments(share_token);
            CREATE INDEX IF NOT EXISTS idx_mr_recipient ON moment_recipients(recipient_user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_mr_moment ON moment_recipients(moment_id);
            CREATE INDEX IF NOT EXISTS idx_replies_user ON replies(user_id);
            CREATE INDEX IF NOT EXISTS idx_replies_moment ON replies(moment_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_telegram_id ON users(telegram_id) WHERE telegram_id IS NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_login_key ON users(login_key) WHERE login_key IS NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_invite_code ON users(invite_code) WHERE invite_code IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_users_phone_hash ON users(phone_hash);
            """
        )
        conn.commit()
    finally:
        conn.close()
