import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
import time
from uuid import uuid4

from .learning import (
    MAX_SENSE_HINTS, DocumentSource, LearningSnapshot, Observation, SENSE_LABELS, expansion_is_visible,
)
from .preferences import PreferenceSnapshot, normalize_preference, resolve_preferences


EMPTY_PREFERENCES_FINGERPRINT = hashlib.sha256(b"[]").hexdigest()


class PreferencesChanged(Exception):
    pass


class PreferencesUnavailable(Exception):
    pass


class LearningChanged(Exception):
    pass


class LearningUnavailable(Exception):
    pass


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
                        expires_at INTEGER NOT NULL,
                        original_text TEXT
                    )
                """)
                columns = connection.execute("PRAGMA table_info(translation_cache)").fetchall()
                if not any(column[1] == "original_text" for column in columns):
                    connection.execute("ALTER TABLE translation_cache ADD COLUMN original_text TEXT")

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

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS translation_preferences (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL CHECK(length(source) > 0),
                        source_key TEXT NOT NULL CHECK(length(source_key) > 0),
                        target TEXT NOT NULL,
                        translation TEXT NOT NULL CHECK(length(translation) > 0),
                        scope TEXT NOT NULL DEFAULT 'global',
                        updated_at INTEGER NOT NULL,
                        UNIQUE(scope, target, source_key)
                    )
                """)

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS learning_settings (
                        id INTEGER PRIMARY KEY CHECK(id = 1),
                        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                        revision INTEGER NOT NULL
                    )
                """)
                connection.execute("INSERT OR IGNORE INTO learning_settings VALUES (1, 0, 0)")
                self._initialize_document_memory(connection)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS learning_evidence (
                        memory_id INTEGER NOT NULL,
                        sense TEXT NOT NULL,
                        block_hash TEXT NOT NULL,
                        source_url TEXT NOT NULL,
                        markers TEXT NOT NULL,
                        PRIMARY KEY (memory_id, sense, block_hash)
                    )
                """)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS translation_feedback (
                        id INTEGER PRIMARY KEY,
                        request_id TEXT UNIQUE,
                        kind TEXT NOT NULL CHECK(kind IN ('prose', 'selection', 'cache')),
                        page_url TEXT,
                        original_text TEXT,
                        translation TEXT NOT NULL,
                        created_at INTEGER NOT NULL
                    )
                """)
                for (feedback_id,) in connection.execute(
                    "SELECT id FROM translation_feedback WHERE request_id IS NULL",
                ).fetchall():
                    connection.execute("UPDATE translation_feedback SET request_id = ? WHERE id = ?",
                                       (str(uuid4()), feedback_id))
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS feedback_reviews (
                        id INTEGER PRIMARY KEY,
                        request_id TEXT NOT NULL UNIQUE,
                        feedback_id TEXT NOT NULL,
                        issue TEXT NOT NULL,
                        strategy TEXT NOT NULL,
                        candidate TEXT NOT NULL,
                        fixed INTEGER NOT NULL CHECK(fixed IN (0, 1)),
                        samples TEXT NOT NULL,
                        created_at INTEGER NOT NULL
                    )
                """)
                connection.execute("CREATE INDEX IF NOT EXISTS feedback_review_case ON feedback_reviews(feedback_id, id)")

    @staticmethod
    def _initialize_document_memory(connection: sqlite3.Connection) -> None:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(document_memory)")}
        legacy = bool(columns) and "source" not in columns
        if legacy:
            sequence = connection.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'document_memory'"
            ).fetchone()
            connection.execute("ALTER TABLE document_memory RENAME TO legacy_document_memory")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS document_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL,
                source TEXT NOT NULL,
                sense TEXT,
                status TEXT NOT NULL DEFAULT 'candidate'
                    CHECK(status IN ('candidate', 'active', 'conflicted')),
                UNIQUE(scope, source)
            )
        """)
        if legacy:
            connection.execute("""
                INSERT INTO document_memory (id, scope, source, sense, status)
                SELECT id, scope, 'cell', sense, status FROM legacy_document_memory
            """)
            connection.execute("DROP TABLE legacy_document_memory")
            if sequence is not None:
                connection.execute("DELETE FROM sqlite_sequence WHERE name = 'document_memory'")
                connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('document_memory', ?)",
                                   sequence)

    @staticmethod
    def _read_learning(
        connection: sqlite3.Connection, scope: str, sources: tuple[str, ...], visible: str,
    ) -> LearningSnapshot:
        placeholders = ",".join("?" for _ in sources) or "NULL"
        rows = connection.execute(f"""
            SELECT settings.enabled, settings.revision, memory.source, memory.sense
            FROM learning_settings AS settings
            LEFT JOIN document_memory AS memory ON settings.enabled = 1 AND memory.scope = ?
                AND memory.status = 'active' AND memory.source IN ({placeholders})
            WHERE settings.id = 1
            ORDER BY memory.source <> 'cell', memory.source
        """, (scope, *sources)).fetchall()
        enabled, revision, _, _ = rows[0]
        senses = tuple((source, sense) for _, _, source, sense in rows if sense is not None
                       and (source == "cell" or not expansion_is_visible(sense, visible)))[:MAX_SENSE_HINTS]
        return LearningSnapshot(scope, sources, visible, senses, revision if enabled else None)

    def learning_snapshot(self, scope: str, sources: tuple[str, ...], visible: str = "") -> LearningSnapshot:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            return self._read_learning(connection, scope, sources, visible)

    def ensure_learning_current(
        self, snapshot: LearningSnapshot | None, *, connection: sqlite3.Connection | None = None,
    ) -> None:
        if snapshot is None or not snapshot.sources:
            return
        try:
            if connection is None:
                current = self.learning_snapshot(snapshot.scope, snapshot.sources, snapshot.visible)
            else:
                current = self._read_learning(connection, snapshot.scope, snapshot.sources, snapshot.visible)
        except (sqlite3.Error, OSError) as error:
            raise LearningUnavailable from error
        if current.senses != snapshot.senses:
            raise LearningChanged

    def record_learning(
        self, document: DocumentSource, observations: tuple[Observation, ...], revision: int,
    ) -> None:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._read_learning(connection, document.scope, (), "").revision != revision:
                return
            for evidence in observations:
                self._record_evidence(connection, document, evidence)

    @staticmethod
    def _record_evidence(connection: sqlite3.Connection, document: DocumentSource, evidence: Observation) -> None:
        row = connection.execute("SELECT id, status, sense FROM document_memory WHERE scope = ? AND source = ?",
                                 (document.scope, evidence.source)).fetchone()
        if row is None:
            memory_id = connection.execute("INSERT INTO document_memory (scope, source) VALUES (?, ?)",
                                           (document.scope, evidence.source)).lastrowid
        else:
            memory_id, status, previous = row
            if status == "conflicted":
                return
            if evidence.source != "cell" and previous is not None:
                # A hyphen can be optional in different occurrences of the same expansion.
                if previous.replace("-", " ") == evidence.sense.replace("-", " "):
                    return
        required = 2 if evidence.source == "cell" else 1
        inserted = connection.execute("""
            INSERT OR IGNORE INTO learning_evidence (memory_id, sense, block_hash, source_url, markers)
            SELECT ?, ?, ?, ?, ? WHERE (
                SELECT COUNT(*) FROM learning_evidence WHERE memory_id = ? AND sense = ?
            ) < ?
        """, (memory_id, evidence.sense, evidence.block_hash, document.url,
              ", ".join(evidence.markers), memory_id, evidence.sense, required))
        if inserted.rowcount == 0:
            return
        votes = connection.execute("""
            SELECT sense, COUNT(*) FROM learning_evidence WHERE memory_id = ? GROUP BY sense
        """, (memory_id,)).fetchall()
        sense, count = votes[0]
        status = "conflicted" if len(votes) > 1 else "active" if count >= required else "candidate"
        connection.execute("UPDATE document_memory SET sense = ?, status = ? WHERE id = ?",
                           (None if status == "conflicted" else sense, status, memory_id))

    def list_learning(self) -> dict:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            rows = connection.execute("""
                SELECT settings.enabled, memory.id, memory.scope, memory.source, memory.sense, memory.status,
                       evidence.source_url, evidence.markers
                FROM learning_settings AS settings
                LEFT JOIN document_memory AS memory ON 1 = 1
                LEFT JOIN learning_evidence AS evidence ON evidence.memory_id = memory.id
                WHERE settings.id = 1
                ORDER BY memory.id DESC, evidence.source_url, evidence.block_hash
            """).fetchall()
        items = {}
        for _, memory_id, scope, source, sense, status, url, markers in rows:
            if memory_id is None:
                continue
            item = items.setdefault(memory_id, {
                "id": memory_id, "scope": scope, "source": source,
                "sense": SENSE_LABELS.get(sense) if source == "cell" else sense,
                "status": status, "evidence": [],
            })
            item["evidence"].append({"url": url, "markers": markers})
        return {"enabled": bool(rows[0][0]), "items": list(items.values())}

    def set_learning_enabled(self, enabled: bool) -> None:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("""
                UPDATE learning_settings SET enabled = ?, revision = revision + 1
                WHERE id = 1 AND enabled <> ?
            """, (int(enabled), int(enabled)))

    def delete_learning(self, memory_id: int) -> bool:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            deleted = connection.execute("DELETE FROM document_memory WHERE id = ?", (memory_id,))
            if deleted.rowcount == 0:
                return False
            connection.execute("DELETE FROM learning_evidence WHERE memory_id = ?", (memory_id,))
            connection.execute("UPDATE learning_settings SET revision = revision + 1 WHERE id = 1")
            return True

    def list_preferences(self, *, target: str | None = None) -> list[dict]:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            return self._read_preferences(connection, target)

    @staticmethod
    def _read_preferences(connection: sqlite3.Connection, target: str | None) -> list[dict]:
        cursor = connection.cursor()
        cursor.row_factory = sqlite3.Row
        query = """
            SELECT id, source, source_key, target, translation, scope, updated_at
            FROM translation_preferences WHERE scope = 'global'
        """
        parameters = ()
        if target is not None:
            query += " AND target = ?"
            parameters = (target,)
        rows = cursor.execute(query + " ORDER BY target, source_key, id", parameters)
        return [dict(row) for row in rows]

    def ensure_preferences_current(
        self, snapshot: PreferenceSnapshot, *, connection: sqlite3.Connection | None = None,
    ) -> None:
        try:
            if connection is None:
                rows = self.list_preferences(target=snapshot.target)
            else:
                rows = self._read_preferences(connection, snapshot.target)
        except (sqlite3.Error, OSError) as error:
            raise PreferencesUnavailable from error
        if resolve_preferences(snapshot.text, snapshot.target, rows) != snapshot.terms:
            raise PreferencesChanged

    def create_preference(self, *, source: str, target: str, translation: str) -> dict:
        values = normalize_preference(source, target, translation)
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                now = int(time.time())
                cursor = connection.execute("""
                    INSERT INTO translation_preferences
                        (source, source_key, target, translation, scope, updated_at)
                    VALUES (?, ?, ?, ?, 'global', ?)
                """, (values["source"], values["source_key"], values["target"],
                      values["translation"], now))
                preference_id = cursor.lastrowid
        return {"id": preference_id, **values, "scope": "global", "updated_at": now}

    def update_preference(
        self, preference_id: int, *, source: str, target: str, translation: str,
    ) -> dict | None:
        if type(preference_id) is not int or preference_id <= 0:
            raise ValueError("术语 ID 须为正整数。")
        values = normalize_preference(source, target, translation)
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                now = int(time.time())
                cursor = connection.execute("""
                    UPDATE translation_preferences
                    SET source = ?, source_key = ?, target = ?, translation = ?, updated_at = ?
                    WHERE id = ? AND scope = 'global'
                """, (values["source"], values["source_key"], values["target"],
                      values["translation"], now, preference_id))
                if cursor.rowcount == 0:
                    return None
        return {"id": preference_id, **values, "scope": "global", "updated_at": now}

    def delete_preference(self, preference_id: int) -> bool:
        if type(preference_id) is not int or preference_id <= 0:
            raise ValueError("术语 ID 须为正整数。")
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    "DELETE FROM translation_preferences WHERE id = ? AND scope = 'global'",
                    (preference_id,),
                )
        return cursor.rowcount > 0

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
        entry = self.get_entry(cache_key)
        return entry["translation"] if entry is not None else None

    def get_entry(self, cache_key: str) -> dict | None:
        now = int(time.time())

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            row = connection.execute(
                """
                SELECT translation, original_text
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

        return {"translation": translation, "original_text": row[1]}

    def list_translations(self, page: int) -> dict:
        page_size = 20
        preview_length = 100
        now = int(time.time())
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            # 计数和列表使用同一个快照，避免两个查询之间的写入改变页数。
            connection.execute("BEGIN")
            total, = connection.execute(
                "SELECT COUNT(*) FROM translation_cache WHERE expires_at > ?", (now,)
            ).fetchone()
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            rows = connection.execute(
                """
                SELECT cache_key, substr(translation, 1, ?), created_at, expires_at
                FROM translation_cache
                WHERE expires_at > ?
                ORDER BY created_at DESC, cache_key ASC
                LIMIT ? OFFSET ?
                """,
                (preview_length + 1, now, page_size, (page - 1) * page_size),
            ).fetchall()

        return {
            "total": total,
            "page": page,
            "pages": pages,
            "items": [
                {
                    "id": key,
                    "preview": preview[:preview_length],
                    "truncated": len(preview) > preview_length,
                    "created_at": created,
                    "expires_at": expires,
                }
                for key, preview, created, expires in rows
            ],
        }

    def put_translation(
        self,
        cache_key: str,
        translation: str,
        *,
        ttl_seconds: int,
        expected_generation: int,
        original_text: str | None = None,
        preference_snapshot: PreferenceSnapshot | None = None,
        learning_snapshot: LearningSnapshot | None = None,
    ) -> bool:
        if not isinstance(translation, str) or not translation.strip():
            raise ValueError("缓存译文不能为空。")
        if ttl_seconds <= 0:
            raise ValueError("缓存有效期必须大于 0。")

        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if preference_snapshot is not None:
                    self.ensure_preferences_current(preference_snapshot, connection=connection)
                self.ensure_learning_current(learning_snapshot, connection=connection)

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
                        cache_key, translation, created_at, expires_at, original_text
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        translation = excluded.translation,
                        created_at = excluded.created_at,
                        expires_at = excluded.expires_at,
                        original_text = excluded.original_text
                    """,
                    (cache_key, translation, now, now + ttl_seconds, original_text),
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

    @staticmethod
    def _remove_reviewed_translation(connection, cache_key, expected_translation):
        row = connection.execute(
            """SELECT original_text FROM translation_cache
               WHERE cache_key = ? AND translation = ? AND expires_at > ?""",
            (cache_key, expected_translation, int(time.time())),
        ).fetchone()
        if row is None:
            return None
        connection.execute("DELETE FROM translation_cache WHERE cache_key = ?", (cache_key,))
        # Prevent requests that started before removal from refilling the cache.
        updated = connection.execute(
            "UPDATE cache_settings SET generation = generation + 1 WHERE id = 1",
        ).rowcount
        if updated != 1:
            raise sqlite3.DatabaseError("缓存设置缺失，请先初始化缓存数据库。")
        return row

    @staticmethod
    def _insert_feedback(connection, *, kind, translation, original_text, page_url=None, request_id=None):
        return connection.execute(
            """INSERT INTO translation_feedback (request_id, kind, page_url, original_text, translation, created_at)
               VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(request_id) DO NOTHING""",
            (request_id or str(uuid4()), kind, page_url, original_text, translation, int(time.time())),
        ).rowcount == 1

    def record_feedback(self, *, request_id, kind, page_url, original_text, translation, cache_key=None):
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            inserted = self._insert_feedback(connection, request_id=request_id, kind=kind, page_url=page_url,
                                             original_text=original_text, translation=translation)
            if inserted and cache_key is not None:
                self._remove_reviewed_translation(connection, cache_key, translation)

    def list_feedback(self, page: int) -> dict:
        size = 20
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN")
            total, = connection.execute("SELECT COUNT(*) FROM translation_feedback").fetchone()
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            connection.row_factory = sqlite3.Row
            rows = connection.execute("""
                SELECT request_id AS id, kind, created_at,
                       substr(COALESCE(original_text, translation), 1, 100) AS preview,
                       length(COALESCE(original_text, translation)) > 100 AS truncated
                FROM translation_feedback ORDER BY created_at DESC, translation_feedback.id DESC LIMIT ? OFFSET ?
            """, (size, (page - 1) * size)).fetchall()
        return {"items": [dict(row) for row in rows], "page": page, "pages": pages, "total": total}

    def get_feedback(self, feedback_id: str) -> dict | None:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            row = connection.execute("""
                SELECT request_id AS id, kind, page_url, original_text, translation, created_at
                FROM translation_feedback WHERE request_id = ?
            """, (feedback_id,)).fetchone()
            if row is None:
                return None
            records = connection.execute("""
                SELECT issue, strategy, candidate, fixed, samples, created_at
                FROM feedback_reviews WHERE feedback_id = ? ORDER BY id DESC
            """, (feedback_id,)).fetchall()
        reviews = []
        for record in records:
            review = dict(record)
            samples = json.loads(review["samples"])
            review["samples"] = samples
            review["metrics"] = {
                "recovered": sum(not item["before_ok"] and item["after_ok"] for item in samples),
                "baseline_errors": sum(not item["before_ok"] for item in samples),
                "new_errors": sum(item["before_ok"] and not item["after_ok"] for item in samples),
                "baseline_correct": sum(item["before_ok"] for item in samples),
            }
            reviews.append(review)
        return dict(row) | {"reviews": reviews}

    def save_feedback_review(self, feedback_id: str, *, request_id, issue, strategy, candidate, fixed, samples) -> bool:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT original_text FROM translation_feedback WHERE request_id = ?",
                                     (feedback_id,)).fetchone()
            if row is None:
                return False
            if row[0] is None:
                raise ValueError("这条旧反馈没有保存原文，无法作为复核样本。")
            originals = {" ".join(item["text"].split()).casefold() for item in samples}
            if " ".join(row[0].split()).casefold() in originals or len(originals) != len(samples):
                raise ValueError("同类新样本不能与原错例或本轮其他样本重复。")
            connection.execute("""
                INSERT INTO feedback_reviews (request_id, feedback_id, issue, strategy, candidate, fixed, samples, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(request_id) DO NOTHING
            """, (request_id, feedback_id, issue, strategy, candidate, int(fixed),
                  json.dumps(samples, ensure_ascii=False), int(time.time())))
        return True

    def delete_feedback(self, feedback_id: str) -> bool:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            deleted = connection.execute("DELETE FROM translation_feedback WHERE request_id = ?", (feedback_id,))
            connection.execute("DELETE FROM feedback_reviews WHERE feedback_id = ?", (feedback_id,))
            return deleted.rowcount > 0

    def invalidate_translation(self, cache_key: str, expected_translation: str) -> bool:
        with closing(sqlite3.connect(self.db_path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._remove_reviewed_translation(connection, cache_key, expected_translation)
            if row is None:
                return False
            self._insert_feedback(connection, kind="cache", original_text=row[0], translation=expected_translation)
            return True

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
