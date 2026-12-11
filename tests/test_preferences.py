"""术语基础层回归：纯匹配函数与真实临时 SQLite，不访问正式数据库或模型。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend.cache import EMPTY_PREFERENCES_FINGERPRINT, SQLiteCache, make_cache_key
from backend.preferences import (
    make_preferences_fingerprint, normalize_preference, resolve_preferences,
)


def preference(source, translation, target="简体中文", **metadata):
    return {**normalize_preference(source, target, translation), "scope": "global", **metadata}


class PreferenceStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="evolingua-preferences-")
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "cache.sqlite3"
        self.cache = SQLiteCache(self.db_path)
        self.cache.initialize()

    def create(self, source="agent", translation="智能体", target="简体中文"):
        return self.cache.create_preference(source=source, target=target, translation=translation)

    def test_create_normalizes_and_persists_after_reopen_and_initialize(self):
        with patch("backend.cache.time.time", return_value=100):
            saved = self.create("  Coding\tAgent  ", "  编程智能体  ")
        self.assertEqual(saved, {
            "id": saved["id"], "source": "Coding Agent", "source_key": "coding agent",
            "target": "简体中文", "translation": "编程智能体", "scope": "global", "updated_at": 100,
        })
        reopened = SQLiteCache(self.db_path)
        reopened.initialize()
        reopened.initialize()
        self.assertEqual(reopened.list_preferences(), [saved])

    def test_duplicate_normalized_word_is_rejected_without_overwriting(self):
        saved = self.create("Coding Agent", "编程智能体")
        with self.assertRaises(sqlite3.IntegrityError):
            self.create("  CODING\nagent  ", "另一个译法")
        self.assertEqual(self.cache.list_preferences(), [saved])
        other_target = self.create("Coding Agent", "程式代理", "繁體中文")
        self.assertEqual(len(self.cache.list_preferences()), 2)
        self.assertNotEqual(saved["id"], other_target["id"])

    def test_update_changes_word_target_and_translation_but_preserves_id(self):
        saved = self.create()
        with patch("backend.cache.time.time", return_value=saved["updated_at"] + 10):
            updated = self.cache.update_preference(
                saved["id"], source=" Schema ", target="繁體中文", translation=" 結構描述 ",
            )
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(updated["source_key"], "schema")
        self.assertEqual(updated["target"], "繁體中文")
        self.assertEqual(updated["translation"], "結構描述")
        self.assertEqual(updated["updated_at"], saved["updated_at"] + 10)
        self.assertEqual(self.cache.list_preferences(), [updated])

    def test_conflicting_update_rolls_back_original_record(self):
        first = self.create()
        second = self.create("schema", "模式")
        before = self.cache.list_preferences()
        with self.assertRaises(sqlite3.IntegrityError):
            self.cache.update_preference(
                second["id"], source="AGENT", target=first["target"], translation="冲突译法",
            )
        self.assertEqual(self.cache.list_preferences(), before)

    def test_delete_and_missing_update_do_not_create_records_or_reuse_ids(self):
        saved = self.create()
        self.assertTrue(self.cache.delete_preference(saved["id"]))
        self.assertFalse(self.cache.delete_preference(saved["id"]))
        self.assertIsNone(self.cache.update_preference(
            saved["id"], source="agent", target="简体中文", translation="代理",
        ))
        self.assertEqual(self.cache.list_preferences(), [])
        self.assertGreater(self.create()["id"], saved["id"])

    def test_invalid_input_cannot_create_or_modify_records(self):
        saved = self.create()
        invalid = [
            {"source": " \t "}, {"source": None}, {"source": "a" * 201},
            {"source": "agent\x00"}, {"translation": " "}, {"translation": 7},
            {"translation": "译" * 501}, {"translation": "译\x00文"},
            {"target": "zh-CN"}, {"target": None},
        ]
        for changed in invalid:
            values = {"source": "schema", "target": "简体中文", "translation": "模式", **changed}
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError):
                    self.cache.create_preference(**values)
                with self.assertRaises(ValueError):
                    self.cache.update_preference(saved["id"], **values)
                self.assertEqual(self.cache.list_preferences(), [saved])
        for invalid_id in (0, -1, True, "1", None):
            with self.subTest(id=invalid_id):
                with self.assertRaises(ValueError):
                    self.cache.delete_preference(invalid_id)
                with self.assertRaises(ValueError):
                    self.cache.update_preference(
                        invalid_id, source="agent", target="简体中文", translation="代理",
                    )

    def test_preferences_do_not_change_cache_settings_generation_or_translation(self):
        settings = self.cache.set_enabled(True)
        self.assertTrue(self.cache.put_translation(
            "key", "原有译文", ttl_seconds=60, expected_generation=settings["generation"],
        ))
        with closing(sqlite3.connect(self.db_path)) as connection:
            before = connection.execute("SELECT * FROM translation_cache").fetchall()
        saved = self.create()
        updated = self.cache.update_preference(
            saved["id"], source="agent", target="简体中文", translation="代理",
        )
        self.assertEqual(resolve_preferences("agent", "简体中文", [updated]),
                         [{"source": "agent", "translation": "代理"}])
        self.cache.delete_preference(saved["id"])
        self.assertEqual(self.cache.get_settings(), settings)
        with closing(sqlite3.connect(self.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM translation_cache").fetchall(), before)
        disabled = self.cache.set_enabled(False)
        saved = self.create()
        self.assertEqual(self.cache.list_preferences(), [saved])
        self.assertEqual(self.cache.get_settings(), disabled)
        self.assertEqual(resolve_preferences("Agent", "简体中文", self.cache.list_preferences()),
                         [{"source": "agent", "translation": "智能体"}])

    def test_cache_clear_expiry_and_capacity_cleanup_preserve_preferences(self):
        saved = self.create()
        settings = self.cache.set_enabled(True)
        with patch("backend.cache.time.time", return_value=100):
            for key, ttl in (("expired", 1), ("first", 100), ("second", 100)):
                self.cache.put_translation(key, "译文", ttl_seconds=ttl,
                                           expected_generation=settings["generation"])
        with patch("backend.cache.time.time", return_value=102):
            self.assertEqual(self.cache.cleanup(max_entries=1), 2)
        self.assertEqual(self.cache.list_preferences(), [saved])
        self.cache.clear()
        self.assertEqual(self.cache.list_preferences(), [saved])

    def test_upgrade_adds_terms_without_changing_old_cache_or_settings(self):
        legacy = SQLiteCache(self.db_path.with_name("legacy.sqlite3"))
        with closing(sqlite3.connect(legacy.db_path)) as connection, connection:
            connection.execute("""CREATE TABLE translation_cache (
                cache_key TEXT PRIMARY KEY, translation TEXT NOT NULL,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL)""")
            connection.execute("INSERT INTO translation_cache VALUES ('old', '旧译文', 100, 200)")
            connection.execute("""CREATE TABLE cache_settings (
                id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL, generation INTEGER NOT NULL)""")
            connection.execute("INSERT INTO cache_settings VALUES (1, 1, 7)")
        legacy.initialize()
        legacy.initialize()
        self.assertEqual(legacy.list_preferences(), [])
        self.assertEqual(legacy.get_settings(), {"enabled": True, "generation": 7})
        with closing(sqlite3.connect(legacy.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM translation_cache").fetchall(),
                             [("old", "旧译文", 100, 200, None)])


class PreferenceMatchingTests(unittest.TestCase):
    def test_only_current_target_and_global_scope_are_selected(self):
        terms = [preference("agent", "智能体"), preference("agent", "代理", "日本語"),
                 preference("cache", "站点译法", scope="https://example.invalid")]
        self.assertEqual(resolve_preferences("Agent cache", "简体中文", terms),
                         [{"source": "agent", "translation": "智能体"}])
        self.assertEqual(resolve_preferences("agent", "日本語", terms),
                         [{"source": "agent", "translation": "代理"}])
        self.assertEqual(resolve_preferences("agent", "English", terms), [])

    def test_word_boundaries_do_not_match_inflections_or_identifiers(self):
        terms = [preference("agent", "智能体")]
        for text in ("agents", "agentic", "agent_name", "myagent", "agent2", "agent模型"):
            with self.subTest(text=text):
                self.assertEqual(resolve_preferences(text, "简体中文", terms), [])
        self.assertEqual(resolve_preferences("An AGENT, an agent. (Agent)", "简体中文", terms),
                         [{"source": "agent", "translation": "智能体"}])

    def test_phrases_normalize_whitespace_without_changing_source_text(self):
        text = "A Coding\n\tAgent can help."
        terms = [preference("Coding   Agent", "编程智能体")]
        self.assertEqual(resolve_preferences(text, "简体中文", terms),
                         [{"source": "coding agent", "translation": "编程智能体"}])
        self.assertEqual(text, "A Coding\n\tAgent can help.")

    def test_leftmost_longest_match_suppresses_only_overlapping_shorter_terms(self):
        terms = [preference("agent", "智能体"), preference("coding agent", "编程智能体")]
        self.assertEqual(resolve_preferences("A coding agent can help.", "简体中文", terms),
                         [{"source": "coding agent", "translation": "编程智能体"}])
        self.assertEqual(resolve_preferences("A coding agent delegates to another agent.", "简体中文", terms),
                         [{"source": "agent", "translation": "智能体"},
                          {"source": "coding agent", "translation": "编程智能体"}])
        terms = [preference("machine learning", "机器学习"), preference("learning rate", "学习率")]
        self.assertEqual(resolve_preferences("machine learning rate", "简体中文", terms),
                         [{"source": "machine learning", "translation": "机器学习"}])

    def test_punctuation_in_terms_is_literal_and_empty_text_has_no_matches(self):
        terms = [preference("C++", "C++语言"), preference("node.js", "Node.js运行时")]
        self.assertEqual(resolve_preferences("C++ and node.js", "简体中文", terms),
                         [{"source": "c++", "translation": "C++语言"},
                          {"source": "node.js", "translation": "Node.js运行时"}])
        for text in ("C++17 nodeXjs", "", " \n "):
            self.assertEqual(resolve_preferences(text, "简体中文", terms), [])

    def test_order_and_repetitions_do_not_change_sorted_effective_list(self):
        terms = [preference("cache", "缓存"), preference("agent", "智能体")]
        expected = [{"source": "agent", "translation": "智能体"},
                    {"source": "cache", "translation": "缓存"}]
        self.assertEqual(resolve_preferences("cache agent agent cache", "简体中文", terms), expected)
        self.assertEqual(resolve_preferences("cache agent", "简体中文", reversed(terms)), expected)

    def test_invalid_target_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_preferences("agent", "zh-CN", [])


class PreferenceFingerprintTests(unittest.TestCase):
    def fingerprint(self, terms):
        return make_preferences_fingerprint(resolve_preferences("The agent uses a cache.", "简体中文", terms))

    def test_empty_fingerprint_matches_existing_cache_default(self):
        self.assertEqual(make_preferences_fingerprint([]), EMPTY_PREFERENCES_FINGERPRINT)
        self.assertEqual(self.fingerprint([preference("database", "数据库")]), EMPTY_PREFERENCES_FINGERPRINT)

    def test_only_effective_pairs_affect_fingerprint(self):
        terms = [preference("Agent", "智能体", id=1, updated_at=100), preference("cache", "缓存")]
        before = self.fingerprint(terms)
        self.assertEqual(before, self.fingerprint(reversed(terms)))
        self.assertEqual(before, self.fingerprint([
            preference("AGENT", "智能体", id=99, updated_at=900), terms[1],
            preference("database", "数据库"), preference("agent", "代理", "日本語"),
        ]))
        self.assertNotEqual(before, self.fingerprint([preference("agent", "代理"), terms[1]]))
        self.assertNotEqual(before, self.fingerprint([terms[1]]))

    def test_effective_changes_isolate_cache_keys_and_deletion_restores_empty_key(self):
        conditions = {
            "page_scope": "https://docs.example.invalid/", "text": "The agent uses a cache.",
            "context": "", "target": "简体中文", "api_type": "openai",
            "base_url": "https://model.example.invalid/v1", "model": "mock", "prompt_version": "2",
        }
        old_key = make_cache_key(**conditions)
        confirmed_key = make_cache_key(**conditions, preferences_fingerprint=self.fingerprint([
            preference("agent", "智能体"),
        ]))
        self.assertNotEqual(old_key, confirmed_key)
        self.assertEqual(old_key, make_cache_key(**conditions, preferences_fingerprint=self.fingerprint([])))


if __name__ == "__main__":
    unittest.main()
