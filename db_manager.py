"""SQLite data layer and writable application paths."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import jieba.analyse
import pandas as pd


APP_FOLDER_NAME = "XHSHotCollector"


def datetime_now_sql() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _application_data_dir() -> Path:
    """Return a per-user writable directory on Windows/macOS/Linux."""
    if os.environ.get("XHS_PORTABLE") == "1":
        return Path.cwd() / "data"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / APP_FOLDER_NAME


DATA_DIR = _application_data_dir()
DOWNLOAD_DIR = DATA_DIR / "downloads"
COVER_DIR = DOWNLOAD_DIR / "covers"
SESSION_PATH = DATA_DIR / "session.json"
DB_PATH = DATA_DIR / "xhs_data.db"
TIKHUB_CONFIG_PATH = DATA_DIR / "tikhub_config.json"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"  # ✅ 真实浏览器数据文件夹


def prepare_app_directories() -> None:
    """Create writable folders and migrate legacy local files once."""
    COVER_DIR.mkdir(parents=True, exist_ok=True)
    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    legacy_dir = Path.cwd()
    for filename, destination in (("session.json", SESSION_PATH), ("xhs_data.db", DB_PATH)):
        legacy = legacy_dir / filename
        if legacy.is_file() and not destination.exists():
            try:
                shutil.copy2(legacy, destination)
            except OSError:
                pass


prepare_app_directories()


class DBManager:
    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        self.init_db()

    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=20000")
        return conn

    @staticmethod
    def _add_missing_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    def init_db(self) -> None:
        """Create or upgrade the local database without deleting old data."""
        with self.get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    note_id TEXT PRIMARY KEY,
                    keyword TEXT,
                    title TEXT,
                    content TEXT,
                    author TEXT,
                    author_avatar TEXT,
                    cover_url TEXT,
                    local_cover_path TEXT,
                    liked_count INTEGER DEFAULT 0,
                    collected_count INTEGER DEFAULT 0,
                    comment_count INTEGER DEFAULT 0,
                    share_count INTEGER DEFAULT 0,
                    crawl_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            self._add_missing_columns(
                conn,
                "notes",
                {
                    "xsec_token": "TEXT DEFAULT ''",
                    "note_url": "TEXT DEFAULT ''",
                    "post_time": "TEXT DEFAULT ''",
                    "interaction_complete": "INTEGER DEFAULT 0",
                    "last_seen_time": "TIMESTAMP",
                    "author_user_id": "TEXT DEFAULT ''",
                    "author_profile_url": "TEXT DEFAULT ''",
                    "author_follower_count": "INTEGER DEFAULT -1",
                    "author_is_blue_v": "INTEGER DEFAULT -1",
                    "author_verification": "TEXT DEFAULT ''",
                    "author_profile_checked_at": "TEXT DEFAULT ''",
                },
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS author_profiles (
                    user_id TEXT PRIMARY KEY,
                    nickname TEXT DEFAULT '',
                    profile_url TEXT DEFAULT '',
                    follower_count INTEGER DEFAULT -1,
                    is_blue_v INTEGER DEFAULT -1,
                    verification_name TEXT DEFAULT '',
                    checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS note_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id TEXT NOT NULL,
                    keyword TEXT,
                    liked_count INTEGER DEFAULT 0,
                    collected_count INTEGER DEFAULT 0,
                    comment_count INTEGER DEFAULT 0,
                    share_count INTEGER DEFAULT 0,
                    captured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS note_keywords (
                    note_id TEXT NOT NULL,
                    keyword TEXT NOT NULL,
                    first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (note_id, keyword)
                )
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO note_keywords (note_id, keyword, first_seen, last_seen)
                SELECT note_id, TRIM(keyword),
                       COALESCE(crawl_time, CURRENT_TIMESTAMP),
                       COALESCE(last_seen_time, crawl_time, CURRENT_TIMESTAMP)
                FROM notes
                WHERE keyword IS NOT NULL AND TRIM(keyword) <> ''
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_keyword ON notes(keyword)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_note_time ON note_snapshots(note_id, captured_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_note_keywords_keyword ON note_keywords(keyword)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_author_user ON notes(author_user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_blue_v ON notes(author_is_blue_v)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_followers ON notes(author_follower_count)")

    def save_note(self, note_data: dict) -> None:
        """Insert/update a note and retain an interaction snapshot."""
        values = (
            note_data.get("note_id"), note_data.get("keyword", ""),
            note_data.get("title", ""), note_data.get("content", ""),
            note_data.get("author", ""), note_data.get("author_avatar", ""),
            note_data.get("cover_url", ""), note_data.get("local_cover_path", ""),
            int(note_data.get("liked_count", 0) or 0),
            int(note_data.get("collected_count", 0) or 0),
            int(note_data.get("comment_count", 0) or 0),
            int(note_data.get("share_count", 0) or 0),
            note_data.get("xsec_token", ""), note_data.get("note_url", ""),
            note_data.get("post_time", ""),
            1 if note_data.get("interaction_complete", False) else 0,
            note_data.get("author_user_id", ""),
            note_data.get("author_profile_url", ""),
            int(note_data.get("author_follower_count", -1) if note_data.get("author_follower_count") is not None else -1),
            int(note_data.get("author_is_blue_v", -1) if note_data.get("author_is_blue_v") is not None else -1),
            note_data.get("author_verification", ""),
            note_data.get("author_profile_checked_at", ""),
        )
        if not values[0]:
            return
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO notes (
                    note_id, keyword, title, content, author, author_avatar,
                    cover_url, local_cover_path, liked_count, collected_count,
                    comment_count, share_count, xsec_token, note_url, post_time,
                    interaction_complete, author_user_id, author_profile_url,
                    author_follower_count, author_is_blue_v, author_verification,
                    author_profile_checked_at, last_seen_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(note_id) DO UPDATE SET
                    keyword=excluded.keyword,
                    title=excluded.title,
                    content=CASE WHEN excluded.content <> '' THEN excluded.content ELSE notes.content END,
                    author=excluded.author,
                    author_avatar=excluded.author_avatar,
                    cover_url=excluded.cover_url,
                    local_cover_path=CASE WHEN excluded.local_cover_path <> '' THEN excluded.local_cover_path ELSE notes.local_cover_path END,
                    liked_count=excluded.liked_count,
                    collected_count=CASE WHEN excluded.interaction_complete = 1 THEN excluded.collected_count ELSE notes.collected_count END,
                    comment_count=CASE WHEN excluded.interaction_complete = 1 THEN excluded.comment_count ELSE notes.comment_count END,
                    share_count=CASE WHEN excluded.interaction_complete = 1 THEN excluded.share_count ELSE notes.share_count END,
                    xsec_token=CASE WHEN excluded.xsec_token <> '' THEN excluded.xsec_token ELSE notes.xsec_token END,
                    note_url=CASE WHEN excluded.note_url <> '' THEN excluded.note_url ELSE notes.note_url END,
                    post_time=CASE WHEN excluded.post_time <> '' THEN excluded.post_time ELSE notes.post_time END,
                    interaction_complete=MAX(notes.interaction_complete, excluded.interaction_complete),
                    author_user_id=CASE WHEN excluded.author_user_id <> '' THEN excluded.author_user_id ELSE notes.author_user_id END,
                    author_profile_url=CASE WHEN excluded.author_profile_url <> '' THEN excluded.author_profile_url ELSE notes.author_profile_url END,
                    author_follower_count=CASE WHEN excluded.author_follower_count >= 0 THEN excluded.author_follower_count ELSE notes.author_follower_count END,
                    author_is_blue_v=CASE WHEN excluded.author_is_blue_v >= 0 THEN excluded.author_is_blue_v ELSE notes.author_is_blue_v END,
                    author_verification=CASE WHEN excluded.author_verification <> '' THEN excluded.author_verification ELSE notes.author_verification END,
                    author_profile_checked_at=CASE WHEN excluded.author_profile_checked_at <> '' THEN excluded.author_profile_checked_at ELSE notes.author_profile_checked_at END,
                    last_seen_time=CURRENT_TIMESTAMP
                """,
                values,
            )
            conn.execute(
                """
                INSERT INTO note_snapshots (
                    note_id, keyword, liked_count, collected_count, comment_count, share_count
                )
                SELECT note_id, keyword, liked_count, collected_count, comment_count, share_count
                FROM notes WHERE note_id = ?
                """,
                (values[0],),
            )
            keyword = str(values[1] or "").strip()
            if keyword:
                conn.execute(
                    """
                    INSERT INTO note_keywords (note_id, keyword, first_seen, last_seen)
                    VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(note_id, keyword) DO UPDATE SET
                        last_seen=CURRENT_TIMESTAMP
                    """,
                    (values[0], keyword),
                )

    def save_author_profile(self, profile: dict) -> None:
        """Cache public author metadata and propagate it to every matching note."""
        user_id = str(profile.get("user_id") or "").strip()
        if not user_id:
            return
        follower_count = int(
            profile.get("follower_count", -1)
            if profile.get("follower_count") is not None else -1
        )
        is_blue_v = int(
            profile.get("is_blue_v", -1)
            if profile.get("is_blue_v") is not None else -1
        )
        checked_at = str(profile.get("checked_at") or datetime_now_sql())
        values = (
            user_id,
            str(profile.get("nickname") or ""),
            str(profile.get("profile_url") or ""),
            follower_count,
            is_blue_v,
            str(profile.get("verification_name") or ""),
            checked_at,
        )
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO author_profiles (
                    user_id, nickname, profile_url, follower_count,
                    is_blue_v, verification_name, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    nickname=CASE WHEN excluded.nickname <> '' THEN excluded.nickname ELSE author_profiles.nickname END,
                    profile_url=CASE WHEN excluded.profile_url <> '' THEN excluded.profile_url ELSE author_profiles.profile_url END,
                    follower_count=CASE WHEN excluded.follower_count >= 0 THEN excluded.follower_count ELSE author_profiles.follower_count END,
                    is_blue_v=CASE WHEN excluded.is_blue_v >= 0 THEN excluded.is_blue_v ELSE author_profiles.is_blue_v END,
                    verification_name=CASE WHEN excluded.verification_name <> '' THEN excluded.verification_name ELSE author_profiles.verification_name END,
                    checked_at=excluded.checked_at
                """,
                values,
            )
            conn.execute(
                """
                UPDATE notes SET
                    author_profile_url=CASE WHEN ? <> '' THEN ? ELSE author_profile_url END,
                    author_follower_count=CASE WHEN ? >= 0 THEN ? ELSE author_follower_count END,
                    author_is_blue_v=CASE WHEN ? >= 0 THEN ? ELSE author_is_blue_v END,
                    author_verification=CASE WHEN ? <> '' THEN ? ELSE author_verification END,
                    author_profile_checked_at=?
                WHERE author_user_id=?
                """,
                (
                    values[2], values[2], follower_count, follower_count,
                    is_blue_v, is_blue_v, values[5], values[5], checked_at, user_id,
                ),
            )

    def get_author_profile(self, user_id: str) -> dict | None:
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM author_profiles WHERE user_id = ?", (str(user_id),)
            ).fetchone()
        return dict(row) if row else None

    def get_all_notes(self, keyword: str | None = None) -> pd.DataFrame:
        query = "SELECT n.* FROM notes AS n"
        params: tuple = ()
        if keyword:
            query += " INNER JOIN note_keywords AS nk ON nk.note_id = n.note_id WHERE nk.keyword = ?"
            params = (keyword,)
        query += " ORDER BY COALESCE(n.last_seen_time, n.crawl_time) DESC"
        with self.get_connection() as conn:
            frame = pd.read_sql_query(query, conn, params=params)
        if keyword and not frame.empty:
            frame["keyword"] = keyword
        return frame

    def get_keyword_counts(self) -> list[tuple[str, int]]:
        """Return independent search-term categories ordered by recent use."""
        with self.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT keyword, COUNT(*) AS note_count
                FROM note_keywords
                WHERE TRIM(keyword) <> ''
                GROUP BY keyword
                ORDER BY MAX(last_seen) DESC, keyword COLLATE NOCASE
                """
            ).fetchall()
        return [(str(row["keyword"]), int(row["note_count"])) for row in rows]

    def get_note(self, note_id: str) -> dict | None:
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM notes WHERE note_id = ?", (note_id,)).fetchone()
            return dict(row) if row else None

    def get_trend_analysis(self, keyword: str | None = None) -> tuple[dict, list]:
        df = self.get_all_notes(keyword)
        if df.empty:
            return {}, []
        for column in ("liked_count", "collected_count", "comment_count"):
            df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0)
        summary = {
            "total_notes": len(df),
            "avg_likes": int(df["liked_count"].mean()),
            "avg_collected": int(df["collected_count"].mean()),
            "avg_comments": int(df["comment_count"].mean()),
            "max_likes": int(df["liked_count"].max()),
        }
        text_corpus = " ".join(
            df["title"].fillna("").astype(str).tolist()
            + df["content"].fillna("").astype(str).tolist()
        ).strip()
        top_tags = jieba.analyse.extract_tags(text_corpus, topK=15, withWeight=True) if text_corpus else []
        return summary, top_tags