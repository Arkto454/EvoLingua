"""Integration coverage for document memory with real HTTP routes and temporary SQLite."""

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend import service
from backend.cache import SQLiteCache
from backend.learning import observe, resolve_document


ORIGIN = "chrome-extension://" + "a" * 32
SPREADSHEET = "https://help.example.test/tutorial/spreadsheet/v2/"
NOTEBOOK = "https://help.example.test/tutorial/notebook/v2/"
GUIDE = "https://streaming.readthedocs.io/en/stable/"
DEFINITION = "The transport uses Server-Sent Events (SSE). The editor supports MCP (Model Context Protocol)."
SHEET_BLOCKS = (
    "Each cell belongs to a row and a column in the spreadsheet.",
    "A formula in a cell can use values from other columns of the worksheet.",
)
NOTEBOOK_BLOCKS = (
    "Run a code cell in the notebook to execute code in the kernel.",
    "A markdown cell in the notebook documents the next code sample.",
)


class LearningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "cache.sqlite3"
        self.store = SQLiteCache(self.db)
        self.store.initialize()
        self.store.set_enabled(True)
        self.complete = Mock(return_value="模拟译文")
        patchers = (
            patch.object(service, "cache", self.store),
            patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", ORIGIN),
            patch.object(service.app.state, "cache_ready", True, create=True),
            patch.object(service, "make_completer", return_value=self.complete),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(service.app, base_url=service.LOCAL_ORIGIN)
        self.addCleanup(self.client.close)

    def post(self, url, text, *, kind="prose", context="", origin=ORIGIN, scoped=None):
        if scoped is None:
            scoped = kind != "selection"
        return self.client.post("/translate", headers={"Origin": origin}, json={
            "api_type": "ollama", "model": "fake", "target": "简体中文", "text": text,
            "document": {"url": url, "kind": kind} if url else None,
            "page_scope": url if scoped else None, "context": context,
        })

    def learning(self):
        response = self.client.post("/learning/query", json={}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def toggle(self, enabled):
        response = self.client.put("/learning/settings", json={"enabled": enabled}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def delete(self, memory_id):
        return self.client.delete(f"/learning/{memory_id}", headers={"Origin": ORIGIN})

    def train(self, family=SPREADSHEET, blocks=SHEET_BLOCKS):
        for index, text in enumerate(blocks):
            response = self.post(f"{family}source{index}?private=yes#note", text)
            self.assertEqual(response.status_code, 200, response.text)

    def model_input(self):
        return json.loads(self.complete.call_args.args[0][-1]["content"])

    def test_disabled_by_default_and_only_authorized_prose_provides_evidence(self):
        self.assertEqual(self.learning(), {"enabled": False, "items": []})
        self.train()
        self.assertEqual(self.learning()["items"], [])
        self.assertEqual(self.toggle(True)["enabled"], True)
        for kind in ("selection", "interface"):
            self.assertEqual(self.post(SPREADSHEET + "source", SHEET_BLOCKS[0], kind=kind).status_code, 200)
        stranger = "chrome-extension://" + "b" * 32
        self.assertEqual(self.post(SPREADSHEET + "source", SHEET_BLOCKS[0], origin=stranger).status_code, 200)
        self.assertEqual(self.client.post("/learning/query", headers={"Origin": stranger}).status_code, 403)
        self.assertEqual(self.post(None, SHEET_BLOCKS[0]).status_code, 200)
        self.assertEqual(self.post("https://docs.google.com/spreadsheets/d/example/edit", SHEET_BLOCKS[0]).status_code,
                         200)
        self.assertEqual(self.learning()["items"], [])
        # Learning is independent of cache; two repetitions of the same prose give one vote.
        self.store.set_enabled(False)
        for suffix in ("a", "b"):
            self.post(SPREADSHEET + suffix, SHEET_BLOCKS[0])
        item, = self.learning()["items"]
        self.assertEqual(item["status"], "candidate")
        self.assertEqual(len(item["evidence"]), 1)
        self.post(SPREADSHEET + "other", SHEET_BLOCKS[1])
        self.assertEqual(self.learning()["items"][0]["status"], "active")

    def test_restart_cross_page_scope_and_relevant_cache_only(self):
        unseen = SPREADSHEET + "unseen"
        source = "Clear the cell."
        self.assertEqual(self.post(unseen, source).json()["source"], "model")
        self.assertNotIn("sense_hints", self.model_input())
        self.toggle(True)
        self.train()
        item, = self.learning()["items"]
        self.assertEqual(item["status"], "active")
        self.assertEqual({e["url"] for e in item["evidence"]},
                         {SPREADSHEET + "source0", SPREADSHEET + "source1"})

        reopened = SQLiteCache(self.db)
        reopened.initialize()
        with patch.object(service, "cache", reopened):
            self.assertEqual(self.post(unseen, source).json()["source"], "model")
            self.assertEqual(self.model_input()["sense_hints"][0]["sense"], "an individual box in a spreadsheet")
            self.assertEqual(self.post(unseen, source).json()["source"], "cache")
            self.train(NOTEBOOK, NOTEBOOK_BLOCKS)
            self.assertEqual(self.post(unseen, source).json()["source"], "cache")
            self.assertEqual(self.post(NOTEBOOK + "unseen", source).json()["source"], "model")
            self.assertIn("computational notebook", self.model_input()["sense_hints"][0]["sense"])
            self.assertEqual(self.post(SPREADSHEET.replace("/v2/", "/v3/") + "unseen", source).status_code, 200)
            self.assertNotIn("sense_hints", self.model_input())
            self.assertEqual(self.delete(item["id"]).status_code, 204)
            self.assertEqual(self.post(unseen, source).json()["source"], "cache")

    def test_selection_recall_uses_no_cache_and_defers_to_current_context_and_terms(self):
        self.toggle(True)
        self.train()
        url = SPREADSHEET + "selection"
        count = self.store.list_translations(1)["total"]
        for _ in range(2):
            self.assertEqual(self.post(url, "Clear the cell.", kind="selection", scoped=True).json()["source"], "model")
            self.assertIn("sense_hints", self.model_input())
        self.assertEqual(self.store.list_translations(1)["total"], count)
        for context in ("Execute the code cell.", "Examine the nucleus before the cell divides."):
            self.post(url, "Clear the cell.", kind="selection", context=context)
            self.assertNotIn("sense_hints", self.model_input())
        self.store.create_preference(source="cell", target="简体中文", translation="指定词")
        self.post(url, "Clear the cell.", kind="selection")
        self.assertNotIn("sense_hints", self.model_input())
        self.assertIn("指定词", self.complete.call_args.args[0][0]["content"])
        self.toggle(False)
        self.assertEqual(self.learning()["items"][0]["status"], "active")

    def test_conflicting_evidence_suspends_recall_and_stale_jobs_do_not_recreate_it(self):
        self.toggle(True)
        self.train()
        snapshot = self.store.learning_snapshot(SPREADSHEET, ("cell",))
        document = resolve_document(SPREADSHEET + "queued")
        observation = observe(SHEET_BLOCKS[0])
        self.post(SPREADSHEET + "conflict", NOTEBOOK_BLOCKS[0])
        item, = self.learning()["items"]
        self.assertEqual(item["status"], "conflicted")
        self.post(SPREADSHEET + "later", "Choose a cell.", kind="selection")
        self.assertNotIn("sense_hints", self.model_input())
        self.assertEqual(self.delete(item["id"]).status_code, 204)
        self.store.record_learning(document, (observation,), snapshot.revision)
        self.assertEqual(self.learning()["items"], [])
        revision = self.store.learning_snapshot(SPREADSHEET, ()).revision
        self.toggle(False)
        self.toggle(True)
        self.store.record_learning(document, (observation,), revision)
        self.assertEqual(self.learning()["items"], [])

    def test_in_flight_delete_refuses_old_result_with_and_without_cache(self):
        for kind in ("prose", "selection"):
            with self.subTest(kind=kind):
                self.toggle(True)
                self.train()
                memory_id = next(item["id"] for item in self.learning()["items"] if item["scope"] == SPREADSHEET)
                self.train(NOTEBOOK, NOTEBOOK_BLOCKS)
                other = next(item["id"] for item in self.learning()["items"] if item["scope"] == NOTEBOOK)
                for deleting, expected in ((other, 200), (memory_id, 409)):
                    before = self.store.list_translations(1)["total"]
                    started, release = threading.Event(), threading.Event()

                    def paused(messages):
                        self.assertIn("sense_hints", json.loads(messages[-1]["content"]))
                        started.set()
                        self.assertTrue(release.wait(10))
                        return "旧译文"

                    url = SPREADSHEET + f"pending-{kind}-{deleting}"
                    with patch.object(service, "make_completer", return_value=paused), ThreadPoolExecutor(1) as pool:
                        pending = pool.submit(self.post, url, "Clear the cell.", kind=kind)
                        try:
                            self.assertTrue(started.wait(5))
                            self.assertEqual(self.delete(deleting).status_code, 204)
                        finally:
                            release.set()
                        response = pending.result(timeout=10)
                    self.assertEqual(response.status_code, expected, response.text)
                    if expected == 409:
                        self.assertNotIn("translation", response.json())
                        self.assertEqual(self.store.list_translations(1)["total"], before)
                        self.assertEqual(self.post(url, "Clear the cell.", kind=kind).status_code, 200)
                        self.assertNotIn("sense_hints", self.model_input())

    def test_explicit_definitions_are_recalled_after_reopen_and_keep_correct_cache_keys(self):
        self.toggle(True)
        new_page = GUIDE + "recovery"
        plain = self.post(new_page, "Reconnect the SSE stream.")
        self.assertEqual(plain.json()["source"], "model")
        self.assertNotIn("sense_hints", self.model_input())

        self.assertEqual(self.post(GUIDE + "reference?private=yes#connection", DEFINITION).status_code, 200)
        items = {item["source"]: item for item in self.learning()["items"]}
        self.assertEqual({term: item["status"] for term, item in items.items()}, {"SSE":"active", "MCP":"active"})
        self.assertEqual(items["SSE"]["evidence"], [
            {"url":GUIDE + "reference", "markers":"server-sent events"},
        ])

        reopened = SQLiteCache(self.db)
        reopened.initialize()
        with patch.object(service, "cache", reopened):
            first = self.post(new_page, "Reconnect the SSE stream.")
            self.assertEqual(first.json()["source"], "model")
            self.assertEqual(self.model_input()["sense_hints"], [
                {"source":"SSE", "sense":"abbreviation for server-sent events"},
            ])
            self.assertEqual(self.delete(items["MCP"]["id"]).status_code, 204)
            self.assertEqual(self.post(new_page, "Reconnect the SSE stream.").json()["source"], "cache")
            self.assertEqual(self.delete(items["SSE"]["id"]).status_code, 204)
            self.assertEqual(self.post(new_page, "Reconnect the SSE stream.").json()["source"], "cache")

    def test_acronym_scope_evidence_and_current_context(self):
        self.toggle(True)
        for text in ("The transport uses Fast Network Transport (SSE).", "The connection uses UDP."):
            self.assertEqual(self.post(GUIDE + "usage", text).status_code, 200)
        self.assertEqual(self.learning()["items"], [])
        self.assertEqual(self.post(GUIDE + "selection", DEFINITION, kind="selection").status_code, 200)
        self.assertEqual(self.learning()["items"], [])
        self.assertEqual(self.post(GUIDE + "learning", DEFINITION).status_code, 200)
        for url, context in (
            (GUIDE.replace("/stable/", "/v2/") + "usage", ""),
            (GUIDE.replace("streaming.", "another.") + "usage", ""),
            (GUIDE + "usage", "Server Sent Events come from the server."),
            (GUIDE + "usage", "SSE (Streaming Signal Engine) is inside this runtime."),
        ):
            self.assertEqual(self.post(url, "Check the SSE.", kind="selection", context=context).status_code, 200)
            self.assertNotIn("sense_hints", self.model_input())
        self.post(GUIDE + "usage", "Check the sse.", kind="selection")
        self.assertNotIn("sense_hints", self.model_input())
        self.store.create_preference(source="SSE", target="简体中文", translation="用户定义")
        self.post(GUIDE + "usage", "Check the SSE and MCP.", kind="selection")
        self.assertEqual(self.model_input()["sense_hints"], [
            {"source":"MCP", "sense":"abbreviation for model context protocol"},
        ])

    def test_competing_definition_in_same_scope_only_suspends_the_affected_acronym(self):
        self.toggle(True)
        self.assertEqual(self.post(GUIDE + "learning", DEFINITION).status_code, 200)
        self.assertEqual(self.post(GUIDE + "variant", "The transport uses Server Sent Events (SSE).").status_code,
                         200)
        rows = {item["source"]: item for item in self.learning()["items"]}
        self.assertEqual(rows["SSE"]["status"], "active")
        self.assertEqual(self.post(GUIDE + "conflict", "The Streaming Signal Engine (SSE) runs here.").status_code,
                         200)
        rows = {item["source"]: item for item in self.learning()["items"]}
        self.assertEqual(rows["SSE"]["status"], "conflicted")
        self.assertEqual(len(rows["SSE"]["evidence"]), 2)
        self.assertEqual(rows["MCP"]["status"], "active")
        self.post(GUIDE + "usage", "Check the SSE and MCP.", kind="selection")
        self.assertEqual(self.model_input()["sense_hints"], [
            {"source":"MCP", "sense":"abbreviation for model context protocol"},
        ])

    def test_old_cell_memory_upgrade_preserves_evidence_and_never_reuses_deleted_id(self):
        legacy_path = self.db.with_name("legacy-learning.sqlite3")
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.executescript("""
                CREATE TABLE document_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT UNIQUE, sense TEXT, status TEXT
                );
                CREATE TABLE learning_evidence (
                    memory_id INTEGER, sense TEXT, block_hash TEXT, source_url TEXT, markers TEXT,
                    PRIMARY KEY (memory_id, sense, block_hash)
                );
                INSERT INTO document_memory VALUES (40, 'removed', 'notebook', 'active');
                DELETE FROM document_memory WHERE id = 40;
            """)
            db.execute("INSERT INTO document_memory VALUES (7, ?, 'spreadsheet', 'active')", (SPREADSHEET,))
            db.execute("INSERT INTO learning_evidence VALUES (7, 'spreadsheet', 'old', ?, 'row, column')",
                       (SPREADSHEET + "old",))
        store = SQLiteCache(legacy_path)
        store.initialize()
        store.initialize()
        store.set_learning_enabled(True)
        with patch.object(service, "cache", store):
            self.assertEqual(self.post(SPREADSHEET + "acronym", DEFINITION).status_code, 200)
            items = {row["source"]: row for row in self.learning()["items"]}
            self.assertEqual(items["cell"]["id"], 7)
            self.assertEqual(items["cell"]["evidence"][0]["url"], SPREADSHEET + "old")
            self.assertGreater(items["SSE"]["id"], 40)
            self.post(SPREADSHEET + "elsewhere", "Check the cell and SSE.", kind="selection")
            self.assertEqual({hint["source"] for hint in self.model_input()["sense_hints"]}, {"SSE", "cell"})

    def test_relevant_acronym_conflict_during_model_wait_prevents_old_cache_write(self):
        self.toggle(True)
        self.assertEqual(self.post(GUIDE + "learning", DEFINITION).status_code, 200)
        started, release = threading.Event(), threading.Event()

        def paused(messages):
            payload = json.loads(messages[-1]["content"])
            if payload["text"] == "Close the SSE.":
                self.assertEqual(payload["sense_hints"][0]["source"], "SSE")
                started.set()
                self.assertTrue(release.wait(10))
            return "模拟译文"

        with patch.object(service, "make_completer", return_value=paused), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.post, GUIDE + "next", "Close the SSE.")
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.post(GUIDE + "conflict", "The Streaming Signal Engine (SSE) is active.")
                                 .status_code, 200)
                before = self.store.list_translations(1)["total"]
            finally:
                release.set()
            result = pending.result(timeout=10)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.store.list_translations(1)["total"], before)
        self.post(GUIDE + "next", "Close the SSE.")
        self.assertNotIn("sense_hints", self.model_input())


if __name__ == "__main__":
    unittest.main()
