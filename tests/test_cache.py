"""精确缓存回归：真实临时 SQLite、FastAPI 路由与模拟模型，不调用真实模型服务。"""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import cache as cache_module, service
from backend.cache import SQLiteCache, make_cache_key
from backend.model_provider import make_openai_completer
from backend.preferences import make_preferences_fingerprint


ROOT = Path(cache_module.__file__).resolve().parents[1]


def message_preferences(messages):
    marker = "本次用户确认的术语表：\n"
    if marker not in messages[0]["content"]:
        return []
    return json.loads(messages[0]["content"].split(marker, 1)[1])


KEY_INPUT = {
    "page_scope": "https://docs.example.invalid/article",
    "text": "Water the seedlings gently.",
    "context": "Garden care.",
    "target": "简体中文", "api_type": "openai",
    "base_url": "https://model.example.invalid/v1",
    "model": "mock-model", "prompt_version": service.PROMPT_VERSION,
}


class TemporaryCacheCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="evolingua-cache-regression-")
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "cache.sqlite3"
        self.cache = SQLiteCache(self.db_path)
        self.cache.initialize()

    def rows(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            return connection.execute(
                "SELECT cache_key, translation FROM translation_cache ORDER BY cache_key"
            ).fetchall()

    def enable(self):
        return self.cache.set_enabled(True)["generation"]

    def save(self, key, text="模拟译文", *, generation=None, ttl=60):
        if generation is None:
            generation = self.cache.get_settings()["generation"]
        return self.cache.put_translation(key, text, ttl_seconds=ttl,
                                          expected_generation=generation)


class CacheKeyTests(unittest.TestCase):
    def test_key_is_stable_and_isolates_every_effective_condition(self):
        original = make_cache_key(**KEY_INPUT)
        self.assertEqual(original, make_cache_key(**dict(reversed(list(KEY_INPUT.items())))))
        self.assertEqual(len(original), 64)
        changes = {
            "page_scope": KEY_INPUT["page_scope"] + "?section=2#part",
            "text": "Check the soil before watering.", "context": "Different context.",
            "target": "日本語", "api_type": "anthropic",
            "base_url": "https://other.example.invalid/v1", "model": "another-model",
            "prompt_version": "future-prompt", "preferences_fingerprint": "confirmed-preference",
        }
        changed_keys = set()
        for field, value in changes.items():
            with self.subTest(field=field):
                changed = make_cache_key(**(KEY_INPUT | {field: value}))
                self.assertNotEqual(original, changed)
                changed_keys.add(changed)
        self.assertEqual(len(changed_keys), len(changes))

    def test_empty_context_is_valid_and_key_does_not_contain_source(self):
        key = make_cache_key(**(KEY_INPUT | {"context": ""}))
        self.assertEqual(key, make_cache_key(**(KEY_INPUT | {"context": ""})))
        self.assertNotEqual(key, make_cache_key(**KEY_INPUT))
        self.assertNotIn(KEY_INPUT["text"], key)
        self.assertNotIn(KEY_INPUT["page_scope"], key)


class CacheStorageTests(TemporaryCacheCase):
    def test_legacy_database_upgrade_preserves_translation_and_expiry(self):
        old_cache = SQLiteCache(self.db_path.with_name("legacy.sqlite3"))
        now = int(cache_module.time.time())
        with closing(sqlite3.connect(old_cache.db_path)) as connection, connection:
            connection.execute("""
                CREATE TABLE translation_cache (
                    cache_key TEXT PRIMARY KEY NOT NULL, translation TEXT NOT NULL,
                    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
                )
            """)
            connection.execute("INSERT INTO translation_cache VALUES (?, ?, ?, ?)",
                               ("9" * 64, "旧版译文", now - 60, now + 300))

        old_cache.initialize()
        old_cache.initialize()
        self.assertEqual(old_cache.get_translation("9" * 64), "旧版译文")
        self.assertEqual(old_cache.get_entry("9" * 64), {"translation": "旧版译文", "original_text": None})
        listing = old_cache.list_translations(1)
        self.assertEqual(listing["total"], 1)
        self.assertEqual((listing["items"][0]["created_at"], listing["items"][0]["expires_at"]),
                         (now - 60, now + 300))

    def test_default_is_disabled_and_initialization_preserves_existing_settings(self):
        self.assertEqual(self.cache.get_settings(), {"enabled": False, "generation": 0})
        self.enable()
        self.cache.initialize()
        reopened = SQLiteCache(self.db_path)
        self.assertEqual(reopened.get_settings(), {"enabled": True, "generation": 0})

    def test_save_lookup_and_reopen_use_real_sqlite(self):
        self.assertIsNone(self.cache.get_translation("missing"))
        self.enable()
        self.assertTrue(self.save("key"))
        self.assertEqual(SQLiteCache(self.db_path).get_translation("key"), "模拟译文")

    def test_disabled_writes_and_stale_generations_are_rejected(self):
        self.assertFalse(self.save("disabled", generation=0))
        generation = self.enable()
        self.assertTrue(self.save("retained", generation=generation))
        disabled = self.cache.set_enabled(False)
        self.assertEqual(disabled, {"enabled": False, "generation": generation + 1})
        self.assertFalse(self.save("blocked", generation=disabled["generation"]))
        reopened = self.cache.set_enabled(True)
        self.assertEqual(reopened["generation"], disabled["generation"])
        self.assertFalse(self.save("stale", generation=generation))
        self.assertTrue(self.save("fresh", generation=reopened["generation"]))
        self.assertEqual(self.cache.get_translation("retained"), "模拟译文")
        self.assertEqual({key for key, _ in self.rows()}, {"retained", "fresh"})

    def test_clear_preserves_switch_and_invalidates_old_writes(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                generation = self.enable()
                self.assertTrue(self.save("key", generation=generation))
                if not enabled:
                    self.cache.set_enabled(False)
                before = self.cache.get_settings()
                after = self.cache.clear()
                self.assertEqual(after, {"enabled": enabled, "generation": before["generation"] + 1})
                self.assertEqual(self.rows(), [])
                self.cache.set_enabled(True)
                self.assertFalse(self.save("late", generation=generation))

    def test_expiry_boundary_and_reads_do_not_extend_lifetime(self):
        self.enable()
        with patch.object(cache_module.time, "time", return_value=1000):
            self.assertTrue(self.save("key", ttl=10))
        with patch.object(cache_module.time, "time", return_value=1009):
            self.assertEqual(self.cache.get_translation("key"), "模拟译文")
        with patch.object(cache_module.time, "time", return_value=1010):
            self.assertIsNone(self.cache.get_translation("key"))
            self.assertEqual(self.cache.cleanup(max_entries=5000), 1)
        self.assertEqual(self.rows(), [])

    def test_cleanup_removes_expired_then_oldest_to_the_5000_limit(self):
        # 批量准备边界数据，避免用 5000 次单条事务拖慢回归。
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                connection.executemany(
                    "INSERT INTO translation_cache (cache_key, translation, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    [(f"key-{i:04d}", "模拟译文", i, 20000) for i in range(5003)]
                    + [("expired-a", "旧译文", 9000, 9999), ("expired-b", "旧译文", 9001, 10000)],
                )
        with patch.object(cache_module.time, "time", return_value=10000):
            self.assertEqual(self.cache.cleanup(max_entries=5000), 5)
            self.assertEqual(self.cache.cleanup(max_entries=5000), 0)
        self.assertEqual([key for key, _ in self.rows()], [f"key-{i:04d}" for i in range(3, 5003)])

    def test_cleanup_ties_are_deterministic(self):
        self.enable()
        with patch.object(cache_module.time, "time", return_value=1000):
            for key in ("b", "a", "c"):
                self.save(key)
            self.assertEqual(self.cache.cleanup(max_entries=2), 1)
        self.assertEqual([key for key, _ in self.rows()], ["b", "c"])

    def test_invalid_output_ttl_and_capacity_do_not_write(self):
        self.enable()
        for text in (None, "", " \t", 123):
            with self.subTest(text=repr(text)), self.assertRaises(ValueError):
                self.save("invalid", text)
        for value in (0, -1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.save("invalid", ttl=value)
                with self.assertRaises(ValueError):
                    self.cache.cleanup(max_entries=value)
        self.assertEqual(self.rows(), [])

    def test_settings_and_translation_persist_across_independent_processes(self):
        writer = """import json,sys
from backend.cache import SQLiteCache
c=SQLiteCache(sys.argv[1]);c.initialize();s=c.set_enabled(True)
c.put_translation('persisted','process translation',ttl_seconds=60,expected_generation=s['generation'])
print(json.dumps(c.get_settings()))
"""
        reader = """import json,sys
from backend.cache import SQLiteCache
c=SQLiteCache(sys.argv[1]);c.initialize()
print(json.dumps({'settings':c.get_settings(),'translation':c.get_translation('persisted')}))
"""
        def run(code):
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code, str(self.db_path)],
                                    cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                    timeout=10, check=True)
            return json.loads(result.stdout)
        self.assertEqual(run(writer), {"enabled": True, "generation": 0})
        self.assertEqual(run(reader), {"settings": {"enabled": True, "generation": 0},
                                       "translation": "process translation"})


class CacheRouteTests(TemporaryCacheCase):
    def setUp(self):
        super().setUp()
        self.enable()
        for target, name, value in ((service, "cache", self.cache),
                                    (service.app.state, "cache_ready", True)):
            patcher = patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.complete = Mock(return_value="模拟模型译文")
        self.factory = Mock(return_value=self.complete)
        patcher = patch.object(service, "make_completer", self.factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(service.app, base_url=service.LOCAL_ORIGIN)
        self.addCleanup(self.client.close)
        self.payload = {key: value for key, value in KEY_INPUT.items() if key != "prompt_version"}
        self.payload["api_key"] = "mock-key-cache-test"
        self.headers = {"Origin": service.LOCAL_ORIGIN}

    def post(self, changes=None):
        return self.client.post("/translate", json=self.payload | (changes or {}), headers=self.headers)

    def assert_source(self, response, source):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"translation": "模拟模型译文", "source": source})

    def test_first_model_then_cache_does_not_create_another_client(self):
        self.assert_source(self.post(), "model")
        self.factory.side_effect = AssertionError("Cache hit must not create a model client")
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.factory.call_count, 1)
        self.assertEqual(self.complete.call_count, 1)

    def test_openai_incomplete_output_is_rejected_before_caching(self):
        choice = SimpleNamespace(finish_reason=None, message=SimpleNamespace(content="部分译文"))
        client = Mock()
        complete = client.chat.completions.create
        complete.return_value = SimpleNamespace(choices=[choice])
        with patch("openai.OpenAI", return_value=client):
            self.factory.return_value = make_openai_completer(
                base_url=self.payload["base_url"], model=self.payload["model"], api_key="mock-key",
            )

        for reason, detail in (
            ("content_filter", "模型未正常完成翻译，请重试。"),
            ("tool_calls", "模型未正常完成翻译，请重试。"),
            ("length", "译文被截断，请缩短文本后重试。"),
        ):
            with self.subTest(reason=reason), self.assertLogs(service.logger, level="WARNING"):
                choice.finish_reason = reason
                response = self.post()
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["detail"], detail)
                self.assertEqual(self.rows(), [])

        choice.finish_reason = "stop"
        choice.message.content = "模拟模型译文"
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")
        self.assertEqual(complete.call_count, 4)

    def test_prompt_upgrade_recomputes_translation_without_removing_previous_cache(self):
        previous_key = make_cache_key(**(KEY_INPUT | {"prompt_version": "2"}))
        self.save(previous_key, "旧版提示词的译文")
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.cache.get_translation(previous_key), "旧版提示词的译文")
        self.assertEqual(self.complete.call_count, 1)

    def test_selection_context_reaches_distinct_prompt_without_using_page_cache(self):
        context = "So FastAPI gives you data validation."
        payload = {"text": "you data validation.", "context": context}
        self.assert_source(self.post(payload | {
            "document": {"kind": "prose", "url": self.payload["page_scope"]},
        }), "model")
        general = self.complete.call_args.args[0]
        self.assert_source(self.post(payload | {
            "document": {"kind": "selection", "url": self.payload["page_scope"]},
        }), "model")
        selection = self.complete.call_args.args[0]
        self.assertEqual(selection[1], general[1])
        self.assertNotIn("受益对象", general[0]["content"])
        self.assertIn("受益对象", selection[0]["content"])
        self.assertEqual(len(self.rows()), 1)

    def test_preference_management_requires_authorized_origin_and_preserves_records_on_conflict(self):
        origin = "chrome-extension://" + "a" * 32
        headers = {"Origin": origin}
        term = {"source": "Seedlings", "target": "简体中文", "translation": "幼苗"}
        with patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", origin):
            for blocked in ({}, {"Origin": "https://example.invalid"},
                            {"Origin": "chrome-extension://" + "b" * 32}):
                self.assertEqual(self.client.post("/preferences/query", headers=blocked, json={}).status_code, 403)
                self.assertEqual(self.client.post("/preferences", headers=blocked, json=term).status_code, 403)
                self.assertEqual(self.client.put("/preferences/1", headers=blocked, json=term).status_code, 403)
                self.assertEqual(self.client.delete("/preferences/1", headers=blocked).status_code, 403)
            created = self.client.post("/preferences", headers=headers, json=term)
            self.assertEqual(created.status_code, 201, created.text)
            item = created.json()["item"]
            path = f"/preferences/{item['id']}"
            duplicate = self.client.post("/preferences", headers=headers, json=term | {"source": "SEEDLINGS"})
            self.assertEqual(duplicate.status_code, 409)
            self.assertEqual(self.client.put(path, headers=headers, json=term | {"source": " "}).status_code, 400)
            self.assertEqual(self.client.post("/preferences/query", headers=headers, json={}).json(), {"items": [item]})
            saved = self.client.put(path, headers=headers, json=term | {"translation": "秧苗"})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["item"]["translation"], "秧苗")
            self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
            self.assertEqual(self.client.put(path, headers=headers, json=term).status_code, 404)
            self.assertEqual(self.client.delete(path, headers=headers).status_code, 404)

    def test_matched_terms_reach_model_and_change_only_the_relevant_cache_key(self):
        self.cache.create_preference(source="Garden", target="简体中文", translation="庭院")
        self.cache.create_preference(source="seedlings", target="日本語", translation="苗")
        self.assert_source(self.post(), "model")
        messages = self.complete.call_args.args[0]
        self.assertEqual(json.loads(messages[1]["content"]),
                         {"text": self.payload["text"], "context": self.payload["context"]})
        term = self.cache.create_preference(source="Seedlings", target="简体中文", translation="幼苗")
        self.assert_source(self.post(), "model")
        messages = self.complete.call_args.args[0]
        self.assertEqual(json.loads(messages[1]["content"]), {
            "text": self.payload["text"], "context": self.payload["context"],
        })
        self.assertEqual(message_preferences(messages), [{"source": "seedlings", "translation": "幼苗"}])
        self.cache.create_preference(source="Tree", target="简体中文", translation="树")
        self.assert_source(self.post(), "cache")
        self.cache.update_preference(term["id"], source="Seedlings", target="简体中文", translation="秧苗")
        self.assert_source(self.post(), "model")
        messages = self.complete.call_args.args[0]
        self.assertEqual(message_preferences(messages),
                         [{"source": "seedlings", "translation": "秧苗"}])
        self.cache.delete_preference(term["id"])
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.complete.call_count, 3)

    def test_preferences_apply_when_cache_is_disabled_or_has_no_page_scope(self):
        self.cache.create_preference(source="Seedlings", target="简体中文", translation="幼苗")
        for enabled, changes in ((True, {"page_scope": None}), (False, {})):
            with self.subTest(enabled=enabled):
                self.cache.set_enabled(enabled)
                self.assert_source(self.post(changes), "model")
                messages = self.complete.call_args.args[0]
                self.assertEqual(message_preferences(messages),
                                 [{"source": "seedlings", "translation": "幼苗"}])
        with patch.object(self.cache, "list_preferences", side_effect=AssertionError("Connection test reads terms")):
            self.assert_source(self.post({"operation": "test"}), "model")
        self.assertEqual(self.rows(), [])

    def test_in_flight_preferences_are_rechecked_even_without_translation_cache(self):
        for action, enabled, changes in (
            ("add", True, {}), ("edit", True, {}), ("delete", True, {}),
            ("edit", False, {}), ("edit", True, {"page_scope": None}), ("unrelated", True, {}),
        ):
            with self.subTest(action=action, enabled=enabled, changes=changes):
                self.cache.clear()
                for existing in self.cache.list_preferences():
                    self.cache.delete_preference(existing["id"])
                self.cache.set_enabled(enabled)
                term = None
                if action != "add":
                    term = self.cache.create_preference(source="Seedlings", target="简体中文", translation="幼苗")
                started, release = Event(), Event()

                def wait_for_edit(_messages):
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Test did not release the simulated model")
                    return "模拟模型译文"

                self.complete.side_effect = wait_for_edit
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(self.post, changes)
                    try:
                        self.assertTrue(started.wait(5))
                        if action == "add":
                            changed = self.client.post("/preferences", headers=self.headers, json={
                                "source": "Seedlings", "target": "简体中文", "translation": "秧苗",
                            })
                            self.assertEqual(changed.status_code, 201, changed.text)
                        elif action == "delete":
                            changed = self.client.delete(f"/preferences/{term['id']}", headers=self.headers)
                            self.assertEqual(changed.status_code, 204, changed.text)
                        elif action == "edit":
                            changed = self.client.put(
                                f"/preferences/{term['id']}", headers=self.headers, json={
                                    "source": "Seedlings", "target": "简体中文", "translation": "秧苗",
                                },
                            )
                            self.assertEqual(changed.status_code, 200, changed.text)
                        else:
                            self.cache.create_preference(source="Tree", target="简体中文", translation="树")
                    finally:
                        release.set()
                    response = pending.result(timeout=5)
                self.complete.side_effect = None
                if action == "unrelated":
                    self.assert_source(response, "model")
                else:
                    self.assertEqual(response.status_code, 409, response.text)
                    self.assertIn("重新翻译", response.json()["detail"])
                    self.assertNotIn("translation", response.json())
                    self.assertEqual(self.rows(), [])
                self.assert_source(self.post(changes), "cache" if action == "unrelated" else "model")
                latest = message_preferences(self.complete.call_args.args[0])
                if action == "delete":
                    self.assertEqual(latest, [])
                else:
                    self.assertEqual(latest, [{
                        "source": "seedlings", "translation": "幼苗" if action == "unrelated" else "秧苗",
                    }])
                if enabled and not changes:
                    self.assert_source(self.post(changes), "cache")
                else:
                    self.assertEqual(self.rows(), [])

    def test_cache_hit_is_rechecked_after_read(self):
        term = self.cache.create_preference(source="Seedlings", target="简体中文", translation="幼苗")
        self.assert_source(self.post(), "model")
        lookup = self.cache.get_translation

        def lookup_then_edit(key):
            value = lookup(key)
            self.cache.update_preference(term["id"], source="Seedlings", target="简体中文", translation="秧苗")
            return value

        with patch.object(self.cache, "get_translation", side_effect=lookup_then_edit):
            response = self.post()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertNotIn("translation", response.json())
        self.assertEqual(self.complete.call_count, 1)
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")

    def test_term_prompt_revision_skips_legacy_term_cache_and_preserves_plain_cache(self):
        self.cache.create_preference(source="seedlings", target="简体中文", translation="幼苗")
        terms = [{"source": "seedlings", "translation": "幼苗"}]
        legacy_key = make_cache_key(
            **KEY_INPUT, preferences_fingerprint=make_preferences_fingerprint(terms),
        )
        self.save(legacy_key, "旧术语提示词的译文")
        plain = KEY_INPUT | {"text": "Water flowers gently."}
        self.save(make_cache_key(**plain), "模拟模型译文")
        self.assert_source(self.post({"text": plain["text"]}), "cache")
        self.complete.assert_not_called()
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")
        with patch.object(service, "PREFERENCES_PROMPT_VERSION", "future-rule"):
            self.assert_source(self.post(), "model")
            self.assert_source(self.post(), "cache")
            self.assert_source(self.post({"text": plain["text"]}), "cache")
        self.assertEqual(self.cache.get_translation(legacy_key), "旧术语提示词的译文")
        self.assertEqual(self.complete.call_count, 2)

    def test_preference_read_or_final_check_failure_does_not_return_translation(self):
        read = self.cache._read_preferences
        for failure in ([sqlite3.DatabaseError("cannot read terms")],
                        [read, sqlite3.DatabaseError("cannot recheck terms")]):
            with self.subTest(recheck=len(failure) == 2):
                outcomes = iter(failure)

                def read_or_fail(*args):
                    outcome = next(outcomes)
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome(*args)

                self.complete.reset_mock()
                with patch.object(self.cache, "_read_preferences", side_effect=read_or_fail), \
                        self.assertLogs(service.logger, level="WARNING"):
                    response = self.post()
                self.assertEqual(response.status_code, 503, response.text)
                self.assertNotIn("translation", response.json())
                self.assertEqual(self.complete.call_count, len(failure) - 1)
                self.assertEqual(self.rows(), [])

    def test_trimmed_inputs_empty_context_and_key_rotation_share_effective_key(self):
        self.assert_source(self.post({"context": ""}), "model")
        changes = {key: "  " + self.payload[key] + "  " for key in ("text", "model", "base_url")}
        changes.update(context=" \t\n", api_key="another-mock-key")
        self.assert_source(self.post(changes), "cache")
        self.assertEqual(self.factory.call_count, 1)
        self.assertEqual(len(self.rows()), 1)

    def test_effective_conditions_and_prompt_version_are_isolated(self):
        self.assert_source(self.post(), "model")
        changes = [
            {"text": "Check the soil before watering."}, {"context": "Another context."},
            {"page_scope": self.payload["page_scope"] + "?part=2#heading"},
            {"target": "日本語"}, {"api_type": "anthropic"},
            {"base_url": "https://other.example.invalid/v1"}, {"model": "other-model"},
        ]
        for change in changes:
            with self.subTest(change=change):
                before = self.factory.call_count
                self.assert_source(self.post(change), "model")
                self.assert_source(self.post(change), "cache")
                self.assertEqual(self.factory.call_count, before + 1)
        with patch.object(service, "PROMPT_VERSION", "another-rule-version"):
            self.assert_source(self.post(), "model")
            self.assert_source(self.post(), "cache")
        self.assert_source(self.post(), "cache")

    def test_test_operation_invalid_scope_and_unknown_address_skip_all_cache_io(self):
        changes = [{"operation": "test"}, {"page_scope": None}, {"page_scope": "file:///private.txt"},
                   {"page_scope": "https://"}, {"base_url": None}]
        for change in changes:
            with self.subTest(change=change), ExitStack() as stack:
                guards = [stack.enter_context(patch.object(self.cache, name,
                          side_effect=AssertionError("Unexpected cache access")))
                          for name in ("get_settings", "get_translation", "put_translation", "cleanup")]
                self.assert_source(self.post(change), "model")
                self.assert_source(self.post(change), "model")
                for guard in guards:
                    guard.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_disabled_or_unready_cache_does_not_read_or_write_translations(self):
        for disabled in (True, False):
            with self.subTest(disabled=disabled), ExitStack() as stack:
                self.cache.set_enabled(not disabled)
                stack.enter_context(patch.object(service.app.state, "cache_ready", disabled))
                guards = [stack.enter_context(patch.object(self.cache, name,
                          side_effect=AssertionError("Unexpected translation cache access")))
                          for name in ("get_translation", "put_translation", "cleanup")]
                self.assert_source(self.post(), "model")
                self.assert_source(self.post(), "model")
                for guard in guards:
                    guard.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_ollama_default_and_explicit_address_share_cache(self):
        self.assert_source(self.post({"api_type": "ollama", "api_key": None, "base_url": None}), "model")
        self.assertEqual(self.factory.call_args.kwargs["base_url"], "http://127.0.0.1:11434")
        self.assert_source(self.post({"api_type": "ollama", "api_key": None,
                                      "base_url": "http://127.0.0.1:11434"}), "cache")
        self.assertEqual(self.factory.call_count, 1)

    def test_expired_record_calls_model_and_can_be_cached_again(self):
        expires = 1000 + 7 * 24 * 60 * 60
        with patch.object(cache_module.time, "time", return_value=1000):
            self.assert_source(self.post(), "model")
        with patch.object(cache_module.time, "time", return_value=expires - 1):
            self.assert_source(self.post(), "cache")
        with patch.object(cache_module.time, "time", return_value=expires):
            self.assert_source(self.post(), "model")
            self.assert_source(self.post(), "cache")
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(len(self.rows()), 1)

    def test_route_write_enforces_the_5000_entry_cleanup_limit(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                connection.executemany(
                    "INSERT INTO translation_cache (cache_key, translation, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    [(f"old-{i:04d}", "旧译文", i, 20000) for i in range(5000)],
                )
        with patch.object(cache_module.time, "time", return_value=10000):
            self.assert_source(self.post(), "model")
            self.assert_source(self.post(), "cache")
            self.assertIsNone(self.cache.get_translation("old-0000"))
            self.assertEqual(self.cache.get_translation("old-0001"), "旧译文")
        self.assertEqual(len(self.rows()), 5000)
        self.assertEqual(self.factory.call_count, 1)

    def test_invalid_or_failed_model_results_are_not_cached(self):
        for result in (None, "", " \t", '{"text":"模拟模型译文"}', RuntimeError("simulated model failure"),
                       ValueError("译文被截断，请缩短文本后重试。")):
            with self.subTest(result=repr(result)):
                self.complete.reset_mock()
                self.complete.side_effect = result if isinstance(result, Exception) else None
                self.complete.return_value = result
                with self.assertLogs(service.logger, level="WARNING"):
                    response = self.post()
                self.assertEqual(response.status_code, 502)
                self.assertEqual(self.complete.call_count, 1 if isinstance(result, Exception) else 2)
                self.assertEqual(self.rows(), [])
        self.complete.side_effect = None
        self.complete.return_value = "模拟模型译文"
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")

    def test_invalid_cached_and_model_output_are_replaced_only_after_a_valid_retry(self):
        key = make_cache_key(**KEY_INPUT)
        invalid = '{"text":"模拟模型译文"}'
        self.save(key, invalid)
        self.complete.side_effect = [invalid, "模拟模型译文"]

        self.assert_source(self.post(), "model")
        self.assertEqual(self.complete.call_count, 2)
        self.assertEqual(self.factory.call_args.kwargs["timeout_seconds"], service.TRANSLATION_RETRY_TIMEOUT_SECONDS)
        self.assertEqual(self.cache.get_translation(key), "模拟模型译文")
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.complete.call_count, 2)

    def test_connection_retry_returns_and_caches_a_valid_translation(self):
        self.complete.side_effect = [ConnectionResetError("disconnected"), "模拟模型译文"]
        self.assert_source(self.post(), "model")
        self.assertEqual(self.complete.call_count, 2)
        self.assertEqual(self.complete.call_args_list[0], self.complete.call_args_list[1])
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.complete.call_count, 2)

    def test_model_connection_and_format_failures_share_one_retry(self):
        invalid = '{"text":"模拟模型译文"}'
        for attempts, expected_detail in (
            ([ConnectionResetError("disconnected"), invalid], "译文被包在 JSON 对象里"),
            ([invalid, ConnectionResetError("disconnected")], "无法连接模型服务"),
        ):
            with self.subTest(expected_detail=expected_detail):
                self.complete.reset_mock()
                self.complete.side_effect = attempts
                with self.assertLogs(service.logger, level="WARNING"):
                    response = self.post()
                self.assertEqual(response.status_code, 502)
                self.assertIn(expected_detail, response.json()["detail"])
                self.assertEqual(self.complete.call_count, 2)
                self.assertEqual(self.rows(), [])

    def test_cache_read_failures_fall_back_without_attempting_write(self):
        for method, failure in (("get_settings", sqlite3.DatabaseError("simulated")),
                                ("get_translation", OSError("simulated"))):
            with self.subTest(method=method), patch.object(self.cache, method, side_effect=failure), \
                    patch.object(self.cache, "put_translation") as write, \
                    self.assertLogs(service.logger, level="WARNING"):
                self.assert_source(self.post(), "model")
                write.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_write_and_cleanup_failures_preserve_successful_model_output(self):
        for method in ("put_translation", "cleanup"):
            self.cache.clear()
            with self.subTest(method=method), patch.object(self.cache, method,
                    side_effect=sqlite3.DatabaseError("simulated")), \
                    self.assertLogs(service.logger, level="WARNING"):
                self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")

    def test_startup_failure_skips_cache_and_management_returns_503(self):
        for method in ("initialize", "cleanup"):
            with self.subTest(method=method), patch.object(self.cache, method, side_effect=OSError("simulated")), \
                    self.assertLogs(service.logger, level="WARNING"):
                with TestClient(service.app, base_url=service.LOCAL_ORIGIN) as client:
                    self.assertFalse(service.app.state.cache_ready)
                    self.assert_source(client.post("/translate", json=self.payload, headers=self.headers), "model")
                    self.assertEqual(client.get("/cache/settings", headers=self.headers).status_code, 503)

    def test_management_origin_host_and_strict_boolean_boundaries(self):
        for origin in (None, service.LOCAL_ORIGIN, "chrome-extension://" + "a" * 32):
            with self.subTest(get_origin=origin):
                headers = {"Origin": origin} if origin else {}
                self.assertEqual(self.client.get("/cache/settings", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/cache/settings", headers={"Origin": "https://evil.invalid"}).status_code, 403)
        before = self.cache.get_settings()
        for origin in (None, "https://evil.invalid", "chrome-extension://" + "a" * 32):
            headers = {"Origin": origin} if origin else {}
            self.assertEqual(self.client.put("/cache/settings", json={"enabled": False}, headers=headers).status_code, 403)
            self.assertEqual(self.client.delete("/cache", headers=headers).status_code, 403)
        for value in ("true", 1, None):
            self.assertEqual(self.client.put("/cache/settings", json={"enabled": value}, headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get("/cache/settings", headers={"Host": "evil.invalid"}).status_code, 400)
        self.assertEqual(self.cache.get_settings(), before)

    def test_only_configured_extension_origin_can_manage_cache(self):
        configured = "chrome-extension://" + "a" * 32
        other_extension = "chrome-extension://" + "b" * 32
        with patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", configured):
            for origin in (None, other_extension, "https://example.invalid"):
                with self.subTest(origin=origin):
                    headers = {"Origin": origin} if origin else {}
                    response = self.client.put("/cache/settings", json={"enabled": False}, headers=headers)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(self.client.delete("/cache", headers=headers).status_code, 403)

            headers = {"Origin": configured}
            response = self.client.put("/cache/settings", json={"enabled": True}, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"enabled": True})
            self.assertEqual(self.client.delete("/cache", headers=headers).status_code, 204)
            self.assertEqual(self.cache.get_settings()["enabled"], True)

    def test_cache_list_and_detail_filter_expired_entries_and_keep_full_text_on_demand(self):
        now = 1_000
        full_translation = "译" * 130 + chr(10) + "<em>完整译文</em>"
        newest_id = f"{20:064x}"
        expired_id = f"{21:064x}"
        self.cache.set_enabled(False)
        with closing(sqlite3.connect(self.cache.db_path)) as connection, connection:
            connection.executemany(
                "INSERT INTO translation_cache (cache_key, translation, created_at, expires_at) VALUES (?, ?, ?, ?)",
                [
                    (f"{i:064x}", full_translation if i == 20 else f"译文 {i}", i, now + 1)
                    for i in range(21)
                ] + [(expired_id, "已过期", 22, now)],
            )

        self.assertFalse(self.cache.get_settings()["enabled"])
        with patch.object(cache_module.time, "time", return_value=now):
            response = self.client.post("/cache/entries/query", json={"page": 1}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            first = response.json()
            self.assertEqual((first["total"], first["page"], first["pages"]), (21, 1, 2))
            self.assertEqual(len(first["items"]), 20)
            self.assertEqual(first["items"][0], {
                "id": newest_id,
                "preview": "译" * 100,
                "truncated": True,
                "created_at": 20,
                "expires_at": now + 1,
            })
            second = self.client.post("/cache/entries/query", json={"page": 99}, headers=self.headers).json()
            self.assertEqual(second["page"], 2)
            self.assertEqual([item["id"] for item in second["items"]], [f"{0:064x}"])
            detail = self.client.post("/cache/entries/detail", json={"id": newest_id}, headers=self.headers)
            self.assertEqual(detail.json(), {"translation": full_translation, "original_text": None})
            expired = self.client.post("/cache/entries/detail", json={"id": expired_id}, headers=self.headers)
            self.assertEqual(expired.status_code, 404)

            self.assertEqual(self.client.delete("/cache", headers=self.headers).status_code, 204)
            empty = self.client.post("/cache/entries/query", json={"page": 1}, headers=self.headers).json()
            self.assertEqual(empty, {"total": 0, "page": 1, "pages": 1, "items": []})

    def test_cache_browser_only_exposes_translations_to_trusted_origins(self):
        configured = "chrome-extension://" + "a" * 32
        other = "chrome-extension://" + "b" * 32
        entry_id = "3" * 64
        with patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", configured):
            for endpoint, payload in (
                ("/cache/entries/query", {"page": 1}),
                ("/cache/entries/detail", {"id": entry_id}),
            ):
                for origin in (None, other, "https://example.invalid"):
                    with self.subTest(endpoint=endpoint, origin=origin):
                        headers = {"Origin": origin} if origin else {}
                        self.assertEqual(self.client.post(endpoint, json=payload, headers=headers).status_code, 403)
            headers = {"Origin": configured}
            self.assertEqual(self.client.post("/cache/entries/query", json={"page": 1}, headers=headers).status_code, 200)
            self.assertEqual(self.client.post("/cache/entries/detail", json={"id": entry_id}, headers=headers).status_code, 404)
            self.assertEqual(self.client.post("/cache/entries/query", json={"page": 0}, headers=headers).status_code, 422)
            self.assertEqual(self.client.post("/cache/entries/detail", json={"id": "invalid"}, headers=headers).status_code, 422)

    def test_management_clear_preserves_switch_and_returns_empty_204(self):
        self.assert_source(self.post(), "model")
        changed = self.client.put("/cache/settings", json={"enabled": False}, headers=self.headers)
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json(), {"enabled": False})
        before = self.cache.get_settings()
        response = self.client.delete("/cache", headers=self.headers)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.cache.get_settings(), {"enabled": False, "generation": before["generation"] + 1})

    def test_management_database_failures_return_503_without_success(self):
        for method, verb, path, kwargs in (
            ("get_settings", "get", "/cache/settings", {}),
            ("set_enabled", "put", "/cache/settings", {"json": {"enabled": False}}),
            ("clear", "delete", "/cache", {}),
        ):
            with self.subTest(method=method), patch.object(self.cache, method,
                    side_effect=sqlite3.DatabaseError("simulated")), \
                    self.assertLogs(service.logger, level="WARNING"):
                response = getattr(self.client, verb)(path, headers=self.headers, **kwargs)
                self.assertEqual(response.status_code, 503)

    def test_mark_inaccurate_removes_only_reviewed_result_and_forces_retranslation(self):
        target_id = make_cache_key(**KEY_INPUT)
        other = {"text": "Open the garden gate."}
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(other), "model")
        term = self.cache.create_preference(source="orchard", target="简体中文", translation="果园")
        endpoint = "/cache/entries/inaccurate"
        marked = {"id": target_id, "translation": "模拟模型译文"}
        settings = self.cache.get_settings()
        before = self.rows()

        self.assertEqual(self.client.post(endpoint, json=marked).status_code, 403)
        self.assertEqual(self.client.post(
            endpoint, json=marked | {"translation": "页面上已经过期的译文"}, headers=self.headers,
        ).status_code, 409)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.cache.get_settings(), settings)

        self.assertEqual(self.client.post(endpoint, json=marked, headers=self.headers).status_code, 204)
        self.assertIsNone(self.cache.get_entry(target_id))
        with closing(sqlite3.connect(self.cache.db_path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT kind, original_text, translation FROM translation_feedback",
            ).fetchall(), [("cache", KEY_INPUT["text"], marked["translation"])])
        self.assertEqual(self.cache.list_preferences(), [term])
        self.assertEqual(self.cache.get_settings()["enabled"], settings["enabled"])
        self.assert_source(self.post(other), "cache")
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")
        self.assertEqual(self.complete.call_count, 3)

    def test_reading_feedback_records_cached_prose_and_uncached_selection(self):
        origin = "chrome-extension://" + "a" * 32
        headers = {"Origin": origin}
        url = self.payload["page_scope"] + "?private=secret#position"
        endpoint = "/feedback/inaccurate"
        with patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", origin):
            def read(kind):
                response = self.client.post("/translate", headers=headers, json=self.payload | {
                    "document": {"kind": kind, "url": url},
                })
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            key = make_cache_key(**KEY_INPUT)
            self.assertEqual(read("prose")["feedback"]["cache_id"], key)
            cached = read("prose")
            self.assertEqual(cached["source"], "cache")
            marked = cached["feedback"] | {"kind": "prose", "page_url": url,
                                          "text": self.payload["text"], "translation": cached["translation"]}
            self.assertEqual(self.client.post(endpoint, json=marked).status_code, 403)
            self.assertEqual(self.client.post(endpoint, json=marked, headers=headers).status_code, 204)
            self.assertIsNone(self.cache.get_entry(key))
            self.assertEqual(read("prose")["source"], "model")
            self.assertEqual(self.client.post(endpoint, json=marked, headers=headers).status_code, 204)
            self.assertIsNotNone(self.cache.get_entry(key))

            stale = marked | read("prose")["feedback"] | {"translation": "旧译文"}
            self.assertEqual(self.client.post(endpoint, json=stale, headers=headers).status_code, 204)
            self.assertEqual(read("prose")["source"], "cache")

            self.cache.set_enabled(False)
            selection = read("selection")
            self.assertIsNone(selection["feedback"]["cache_id"])
            marked_selection = marked | selection["feedback"] | {"kind": "selection"}
            self.assertEqual(self.client.post(endpoint, json=marked_selection, headers=headers).status_code, 204)
            self.cache.clear()

        with closing(sqlite3.connect(self.cache.db_path)) as connection:
            rows = connection.execute(
                "SELECT kind, page_url, original_text, translation FROM translation_feedback ORDER BY id",
            ).fetchall()
        self.assertEqual(rows, [
            (kind, self.payload["page_scope"], self.payload["text"], translation)
            for kind, translation in [("prose", marked["translation"]), ("prose", "旧译文"),
                                      ("selection", selection["translation"])]
        ])

    def test_feedback_management_reviews_compare_heldout_samples_and_delete_together(self):
        endpoint = "/feedback"
        reviewed_id = str(uuid4())
        report = {"kind": "prose", "page_url": "https://docs.example.invalid/guide?token=private#cell",
                  "text": "Translate the whole phrase.", "translation": "留下一半。"}
        for row in range(21):
            request_id = reviewed_id if row == 0 else str(uuid4())
            response = self.client.post(endpoint + "/inaccurate", headers=self.headers,
                                        json=report | {"id": request_id})
            self.assertEqual(response.status_code, 204, response.text)

        self.assertEqual(self.client.post(endpoint + "/query", json={"page": 1}).status_code, 403)
        first = self.client.post(endpoint + "/query", headers=self.headers, json={"page": 1}).json()
        last = self.client.post(endpoint + "/query", headers=self.headers, json={"page": 2}).json()
        self.assertEqual((first["total"], first["pages"], len(first["items"])), (21, 2, 20))
        self.assertEqual([row["id"] for row in last["items"]], [reviewed_id])
        self.assertNotIn("translation", last["items"][0])
        record_path = f"{endpoint}/{reviewed_id}"
        detail_path = record_path + "/detail"
        self.assertEqual(self.client.post(detail_path).status_code, 403)
        detail = self.client.post(detail_path, headers=self.headers).json()
        self.assertEqual(detail["page_url"], "https://docs.example.invalid/guide")
        self.assertEqual(detail["original_text"], report["text"])
        self.assertEqual(detail["translation"], report["translation"])

        samples = [{"text": text, "before": "修改前", "after": "修改后", "before_ok": before, "after_ok": after}
                   for text, before, after in [("A new recovery case.", False, True), ("A new regression case.", True, False),
                                              ("A new stable case.", True, True)]]
        review = {"request_id": str(uuid4()), "issue": "漏译", "strategy": "细化正文规则",
                  "candidate": "翻译整个短语。", "fixed": True, "samples": samples}
        path = record_path + "/reviews"
        reused = samples[0] | {"text": " translate   the whole phrase. "}
        self.assertEqual(self.client.post(path, headers=self.headers, json=review | {"samples": [reused]}).status_code, 400)
        for _ in range(2):
            response = self.client.post(path, headers=self.headers, json=review)
            self.assertEqual(response.status_code, 204, response.text)
        saved = self.client.post(detail_path, headers=self.headers).json()["reviews"]
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0]["fixed"])
        self.assertEqual(saved[0]["samples"], samples)
        self.assertEqual(saved[0]["metrics"], {
            "recovered": 1, "baseline_errors": 1, "new_errors": 1, "baseline_correct": 2,
        })
        self.assertEqual(self.client.delete(record_path, headers=self.headers).status_code, 204)
        self.assertEqual(self.client.post(detail_path, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.post(path, headers=self.headers, json=review).status_code, 404)
        with closing(sqlite3.connect(self.cache.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM feedback_reviews").fetchone(), (0,))

    def test_existing_dashboard_feedback_gets_a_stable_id_on_upgrade(self):
        with closing(sqlite3.connect(self.cache.db_path)) as connection, connection:
            connection.execute("""
                INSERT INTO translation_feedback (kind, translation, created_at) VALUES ('cache', '旧译文', 100)
            """)
        self.cache.initialize()
        entry, = self.cache.list_feedback(1)["items"]
        self.assertIsNone(self.cache.get_feedback(entry["id"])["original_text"])
        self.cache.initialize()
        self.assertEqual(self.cache.list_feedback(1)["items"], [entry])
        self.assertEqual(self.client.post(f"/feedback/{entry['id']}/detail", headers=self.headers).status_code, 200)

    def test_mark_inaccurate_prevents_an_older_in_flight_translation_from_refilling(self):
        started, release = Event(), Event()
        target_id = make_cache_key(**KEY_INPUT)
        settings = self.cache.get_settings()

        def slow_model(_messages):
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test did not release the simulated model")
            return "模拟模型译文"

        self.complete.side_effect = slow_model
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post)
            try:
                self.assertTrue(started.wait(5))
                # Another request can save a result for the same key while this request waits.
                self.assertTrue(self.save(target_id, "已展示的错误译文", generation=settings["generation"]))
                self.assertEqual(self.client.post(
                    "/cache/entries/inaccurate",
                    json={"id": target_id, "translation": "已展示的错误译文"},
                    headers=self.headers,
                ).status_code, 204)
            finally:
                release.set()
            self.assert_source(future.result(timeout=5), "model")
        self.assertIsNone(self.cache.get_entry(target_id))
        self.complete.side_effect = None
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")

    def test_in_flight_result_cannot_refill_after_clear_or_disable_reenable(self):
        for action in ("clear", "disable-reenable"):
            with self.subTest(action=action):
                self.cache.clear()
                started, release = Event(), Event()

                def slow_model(_messages):
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Test did not release the simulated model")
                    return "模拟模型译文"

                self.complete.side_effect = slow_model
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.post)
                    try:
                        self.assertTrue(started.wait(5))
                        if action == "clear":
                            self.assertEqual(self.client.delete("/cache", headers=self.headers).status_code, 204)
                        else:
                            for enabled in (False, True):
                                self.assertEqual(self.client.put("/cache/settings", json={"enabled": enabled},
                                                                headers=self.headers).status_code, 200)
                    finally:
                        release.set()
                    self.assert_source(future.result(timeout=5), "model")
                self.assertEqual(self.rows(), [])
                self.complete.side_effect = None
                self.assert_source(self.post(), "model")
                self.assert_source(self.post(), "cache")

    def test_database_persists_original_for_detail_without_context_or_api_key(self):
        self.assert_source(self.post(), "model")
        self.assert_source(self.post(), "cache")
        listing = self.client.post("/cache/entries/query", json={"page": 1}, headers=self.headers).json()
        self.assertEqual(listing["total"], 1)
        entry = listing["items"][0]
        self.assertNotIn("original_text", entry)
        detail = self.client.post("/cache/entries/detail", json={"id": entry["id"]}, headers=self.headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["original_text"], self.payload["text"])
        data = self.db_path.read_bytes()
        for value in (self.payload["context"], self.payload["api_key"], self.payload["page_scope"]):
            self.assertNotIn(value.encode("utf-8"), data)


if __name__ == "__main__":
    unittest.main()
