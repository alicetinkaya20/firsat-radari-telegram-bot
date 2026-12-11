"""SQLite veritabanı katmanı (aiosqlite)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import aiosqlite

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT UNIQUE NOT NULL,
    platform TEXT,
    title TEXT,
    price REAL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS pending_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT,
    kind TEXT,
    platform TEXT,
    title TEXT,
    text TEXT NOT NULL,
    image TEXT,
    button_text TEXT,
    button_url TEXT,
    meta TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT,
    status TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS short_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT,
    platform TEXT,
    title TEXT,
    original_url TEXT,
    short_url TEXT,
    provider TEXT,
    external_id TEXT,
    clicks INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat()


class Database:
    def __init__(self, path=config.DB_PATH):
        self.path = str(path)
        self.conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()
        # varsayılan ayarlar
        if await self.get_setting("publish_mode") is None:
            await self.set_setting("publish_mode", config.PUBLISH_MODE)
        if config.FORCE_PUBLISH_MODE in ("auto", "approval"):
            await self.set_setting("publish_mode", config.FORCE_PUBLISH_MODE)
        if await self.get_setting("is_paused") is None:
            await self.set_setting("is_paused", "0")
        if await self.get_setting("shortener_enabled") is None:
            await self.set_setting(
                "shortener_enabled", "0" if config.SHORTENER_PROVIDER == "none" else "1"
            )
        for ch in config.DEFAULT_SOURCE_CHANNELS:
            await self.add_source(ch)

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ---------------- settings ----------------
    async def get_setting(self, key: str) -> str | None:
        async with self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)) as cur:
            row = await cur.fetchone()
        return row["value"] if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await self.conn.commit()

    # ---------------- sources ----------------
    async def add_source(self, username: str) -> bool:
        username = username.strip().lstrip("@").lower()
        if not username:
            return False
        await self.conn.execute(
            "INSERT INTO source_channels(username,is_active,added_at) VALUES(?,1,?) "
            "ON CONFLICT(username) DO UPDATE SET is_active=1",
            (username, iso()),
        )
        await self.conn.commit()
        return True

    async def remove_source(self, username: str) -> bool:
        username = username.strip().lstrip("@").lower()
        cur = await self.conn.execute(
            "UPDATE source_channels SET is_active=0 WHERE username=?", (username,)
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def active_sources(self) -> list[str]:
        async with self.conn.execute(
            "SELECT username FROM source_channels WHERE is_active=1 ORDER BY id"
        ) as cur:
            return [r["username"] for r in await cur.fetchall()]

    # ---------------- dedup ----------------
    async def is_seen(self, item_key: str) -> bool:
        cutoff = iso(now() - timedelta(hours=config.DEDUP_HOURS))
        async with self.conn.execute(
            "SELECT created_at FROM seen_items WHERE item_key=?", (item_key,)
        ) as cur:
            row = await cur.fetchone()
        return bool(row and row["created_at"] >= cutoff)

    async def mark_seen(self, item_key: str, platform: str = "", title: str = "", price=None) -> None:
        await self.conn.execute(
            "INSERT INTO seen_items(item_key,platform,title,price,created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(item_key) DO UPDATE SET created_at=excluded.created_at, "
            "title=excluded.title, price=excluded.price",
            (item_key, platform, (title or "")[:300], price, iso()),
        )
        await self.conn.commit()

    # ---------------- pending ----------------
    async def add_pending(self, post: dict[str, Any]) -> int:
        cur = await self.conn.execute(
            "INSERT INTO pending_posts(item_key,kind,platform,title,text,image,button_text,"
            "button_url,meta,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,'pending',?)",
            (
                post.get("item_key"),
                post.get("kind"),
                post.get("platform"),
                post.get("title"),
                post["text"],
                post.get("image"),
                post.get("button_text"),
                post.get("button_url"),
                json.dumps(post.get("meta") or {}, ensure_ascii=False),
                iso(),
            ),
        )
        await self.conn.commit()
        return cur.lastrowid

    async def get_pending(self, pid: int) -> dict | None:
        async with self.conn.execute("SELECT * FROM pending_posts WHERE id=?", (pid,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["meta"] = json.loads(d.get("meta") or "{}")
        return d

    async def set_pending_status(self, pid: int, status: str) -> None:
        await self.conn.execute("UPDATE pending_posts SET status=? WHERE id=?", (status, pid))
        await self.conn.commit()

    # ---------------- events / stats ----------------
    async def log_event(self, kind: str, status: str) -> None:
        await self.conn.execute(
            "INSERT INTO events(kind,status,created_at) VALUES(?,?,?)", (kind, status, iso())
        )
        await self.conn.commit()

    async def today_counts(self) -> dict[str, int]:
        cutoff = iso(now() - timedelta(hours=24))
        async with self.conn.execute(
            "SELECT kind, status, COUNT(*) c FROM events WHERE created_at>=? GROUP BY kind,status",
            (cutoff,),
        ) as cur:
            rows = await cur.fetchall()
        return {f"{r['kind']}:{r['status']}": r["c"] for r in rows}

    # ---------------- short links ----------------
    async def add_short_link(self, **kw) -> None:
        await self.conn.execute(
            "INSERT INTO short_links(item_key,platform,title,original_url,short_url,provider,"
            "external_id,clicks,created_at) VALUES(?,?,?,?,?,?,?,0,?)",
            (
                kw.get("item_key"),
                kw.get("platform"),
                (kw.get("title") or "")[:300],
                kw.get("original_url"),
                kw.get("short_url"),
                kw.get("provider"),
                kw.get("external_id"),
                iso(),
            ),
        )
        await self.conn.commit()

    async def recent_short_links(self, hours: int = 24) -> list[dict]:
        cutoff = iso(now() - timedelta(hours=hours))
        async with self.conn.execute(
            "SELECT * FROM short_links WHERE created_at>=? ORDER BY id DESC", (cutoff,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def update_clicks(self, link_id: int, clicks: int) -> None:
        await self.conn.execute("UPDATE short_links SET clicks=? WHERE id=?", (clicks, link_id))
        await self.conn.commit()


db = Database()
