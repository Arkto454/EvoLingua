import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
import time


EMPTY_PREFERENCES_FINGERPRINT = hashlib.sha256(b"[]").hexdigest()


def make_cache_key(
    *,
    page_scope: str,
    text: str,
    context: str,
    target: str,
    api_type: str,
    base_url: str,
    model: str,
    prompt_version: str,
    preferences_fingerprint: str = EMPTY_PREFERENCES_FINGERPRINT,
) -> str:
    """根据已整理的有效翻译条件生成缓存键，不再修改输入内容。"""
    conditions = {
        "page_scope": page_scope,
        "text": text,
        "context": context,
        "target": target,
        "api_type": api_type,
        "base_url": base_url,
        "model": model,
        "prompt_version": prompt_version,
        "preferences_fingerprint": preferences_fingerprint,
    }

    serialized = json.dumps(
        conditions,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class SQLiteCache:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            local_data = Path(
                os.environ.get("LOCALAPPDATA")
                or Path.home() / "AppData" / "Local"
            )
            db_path = local_data / "EvoLingua" / "cache.sqlite3"

        self.db_path = Path(db_path)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS translation_cache (
                        cache_key TEXT PRIMARY KEY NOT NULL,
                        translation TEXT NOT NULL
                            CHECK(length(translation) > 0),
                        created_at INTEGER NOT NULL,
                        expires_at INTEGER NOT NULL
                    )
                """)

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS cache_settings (
                        id INTEGER PRIMARY KEY CHECK(id = 1),
                        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                        generation INTEGER NOT NULL CHECK(generation >= 0)
                    )
                """)

                connection.execute("""
                    INSERT OR IGNORE INTO cache_settings (
                        id, enabled, generation
                    ) VALUES (1, 0, 0)
                """)

    def get_settings(self) -> dict:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            row = connection.execute(
                "SELECT enabled, generation FROM cache_settings WHERE id = 1"
            ).fetchone()

        if row is None:
            raise sqlite3.DatabaseError("缓存设置缺失，请先初始化缓存数据库。")

        return {
            "enabled": bool(row[0]),
            "generation": row[1],
        }

    def get_translation(self, cache_key: str) -> str | None:
        now = int(time.time())

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            row = connection.execute(
                """
                SELECT translation
                FROM translation_cache
                WHERE cache_key = ? AND expires_at > ?
                """,
                (cache_key, now),
            ).fetchone()

        if row is None:
            return None

        translation = row[0]
        if not isinstance(translation, str) or not translation.strip():
            return None

        return translation

    def put_translation(
        self,
        cache_key: str,
        translation: str,
        *,
        ttl_seconds: int,
        expected_generation: int,
    ) -> bool:
        if not isinstance(translation, str) or not translation.strip():
            raise ValueError("缓存译文不能为空。")
        if ttl_seconds <= 0:
            raise ValueError("缓存有效期必须大于 0。")

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")

                settings = connection.execute(
                    """
                    SELECT enabled, generation
                    FROM cache_settings
                    WHERE id = 1
                    """
                ).fetchone()

                if settings is None:
                    raise sqlite3.DatabaseError("缓存设置缺失，请先初始化缓存数据库。")

                if settings[0] != 1 or settings[1] != expected_generation:
                    return False

                now = int(time.time())
                connection.execute(
                    """
                    INSERT INTO translation_cache (
                        cache_key, translation, created_at, expires_at
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        translation = excluded.translation,
                        created_at = excluded.created_at,
                        expires_at = excluded.expires_at
                    """,
                    (cache_key, translation, now, now + ttl_seconds),
                )

        return True

    def set_enabled(self, enabled: bool) -> dict:
        generation_step = 0 if enabled else 1

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")

                connection.execute(
                    """
                    UPDATE cache_settings
                    SET enabled = ?, generation = generation + ?
                    WHERE id = 1
                    """,
                    (int(enabled), generation_step),
                )

                row = connection.execute(
                    """
                    SELECT enabled, generation
                    FROM cache_settings
                    WHERE id = 1
                    """
                ).fetchone()

                if row is None:
                    raise sqlite3.DatabaseError("缓存设置缺失，请先初始化缓存数据库。")

        return {
            "enabled": bool(row[0]),
            "generation": row[1],
        }

    def clear(self) -> dict:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")

                connection.execute("DELETE FROM translation_cache")

                connection.execute(
                    """
                    UPDATE cache_settings
                    SET generation = generation + 1
                    WHERE id = 1
                    """
                )

                row = connection.execute(
                    """
                    SELECT enabled, generation
                    FROM cache_settings
                    WHERE id = 1
                    """
                ).fetchone()

                if row is None:
                    raise sqlite3.DatabaseError("缓存设置缺失，请先初始化缓存数据库。")

        return {
            "enabled": bool(row[0]),
            "generation": row[1],
        }

    def cleanup(self, *, max_entries: int) -> int:
        if max_entries <= 0:
            raise ValueError("缓存条数上限必须大于 0。")

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                now = int(time.time())

                cursor = connection.execute(
                    "DELETE FROM translation_cache WHERE expires_at <= ?",
                    (now,),
                )
                deleted = cursor.rowcount

                row = connection.execute(
                    "SELECT COUNT(*) FROM translation_cache"
                ).fetchone()
                excess = row[0] - max_entries

                if excess > 0:
                    cursor = connection.execute(
                        """
                        DELETE FROM translation_cache
                        WHERE cache_key IN (
                            SELECT cache_key
                            FROM translation_cache
                            ORDER BY created_at ASC, cache_key ASC
                            LIMIT ?
                        )
                        """,
                        (excess,),
                    )
                    deleted += cursor.rowcount

        return deleted
