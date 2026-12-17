"""Displayed-page translation checks with isolated Edge and a mock HTTP response.

Run: python -B -m unittest discover -s tests -p test_page_translation.py -v
Requires Python Playwright and an installed Microsoft Edge. No real model is used.
"""

import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend import service
from backend.cache import SQLiteCache


ROOT = Path(__file__).resolve().parents[1]
HTML = """<!doctype html><meta charset="utf-8"><title>Garden reading</title>
<style>body{margin:30px 70px;font:18px/1.5 sans-serif}
#scroller{height:80px;overflow:auto}#scroller p{margin-top:350px}
#fixed-clip{height:20px;overflow:hidden}#fixed-clip p{margin-top:100px}
#far{margin-top:1600px}.tiny{position:absolute;width:1px;height:1px;overflow:hidden}
</style><nav><a href="#garden">Garden navigation</a></nav>
<main><section><h2 id="heading">花园养护</h2>
<p id="top">Water the seedlings gently after transplanting.</p>
<p id="far">Keep the young plants away from strong wind.</p>
<div id="scroller"><p id="inner">Check the soil before watering again.</p></div>
<div id="fixed-clip"><p>FIXED_CLIP_SECRET cannot be reached by scrolling.</p></div>
<details id="fold"><summary>More garden advice</summary>
<p id="folded">FOLDED_ADVICE becomes available after expanding.</p></details>
<div hidden><p>HIDDEN_SECRET should stay private.</p></div>
<p style="display:none">DISPLAY_SECRET should stay private.</p>
<p style="visibility:hidden">VISIBILITY_SECRET should stay private.</p>
<p style="opacity:0">OPACITY_SECRET should stay private.</p>
<span class="tiny">CLIPPED_SECRET should stay private.</span>
<div contenteditable><p>EDITABLE_SECRET should stay private.</p></div>
<pre>CODE_SECRET = "never translate"</pre>
<input id="input" value="INPUT_SECRET"><textarea>TEXTAREA_SECRET</textarea>
<select id="select"><option value="one">Selected garden</option>
<option value="two">UNSELECTED_SECRET</option></select>
<div id="lazy" hidden><p id="loaded">LAZY_ADVICE is ready after loading.</p></div>
</section></main>"""


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(HTML.encode("utf-8"))

    def log_message(self, *_):
        pass


class DisplayedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Some Python Playwright installations lack their bundled Node binary.
        from playwright._impl._driver import compute_driver_executable

        node, _ = compute_driver_executable()
        if not Path(node).exists() and shutil.which("node"):
            os.environ.setdefault("PLAYWRIGHT_NODEJS_PATH", shutil.which("node"))
        cls.temporary = tempfile.TemporaryDirectory(prefix="evolingua-page-tests-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_server)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        candidates = [Path(os.environ.get(key, "")) / "Microsoft/Edge/Application/msedge.exe"
                      for key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        edge = next((path for path in candidates if path.is_file()), None)
        if edge is None:
            raise unittest.SkipTest("Microsoft Edge is not installed")
        cls.context = cls.playwright.chromium.launch_persistent_context(
            str(Path(cls.temporary.name) / "profile"), executable_path=str(edge),
            headless=True, viewport={"width": 1280, "height": 900},
            args=[f"--disable-extensions-except={ROOT}", f"--load-extension={ROOT}"],
        )
        cls.addClassCleanup(cls.context.close)
        cls.context.set_default_timeout(10000)
        cls.worker = cls.context.service_workers[0] if cls.context.service_workers else cls.context.wait_for_event("serviceworker")

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(5)

    def setUp(self):
        self.worker.evaluate("""async () => {
          await chrome.storage.local.remove('floatingBallEnabled');
          await chrome.storage.local.set({settings:{apiType:'openai',
            baseUrl:'https://model.example.invalid/v1',apiKey:'mock-key-not-real',
            model:'mock-model',target:'简体中文'}});
          globalThis.__learningNativeFetch ??= fetch.bind(globalThis);
          globalThis.__calls=[];globalThis.__delayText='';globalThis.__delay=0;globalThis.__failures={};
          globalThis.fetch=async(url,options)=>{
            if(url!=='http://127.0.0.1:8765/translate')throw Error('Unexpected endpoint');
            const body=JSON.parse(options.body);__calls.push(body);
            const delay=body.text===__delayText?__delay:0;
            if(delay)await new Promise(r=>setTimeout(r,delay));
            if(__failures[body.text]>0){
              __failures[body.text]--;
              return new Response(JSON.stringify({detail:'模型服务响应超时，请稍后重试。'}),
                {status:502,headers:{'Content-Type':'application/json'}});
            }
            return new Response(JSON.stringify({translation:'译文：'+body.text}),
              {status:200,headers:{'Content-Type':'application/json'}});
          };
        }""")
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.base + self.id().split(".")[-1])
        self.page.bring_to_front()

    def tearDown(self):
        self.page.close()
        self.assertEqual(self.errors, [])

    def inject(self):
        self.worker.evaluate("""async url => {
          const tabs=await chrome.tabs.query({});const tab=tabs.find(t=>t.url===url);
          const target = {tabId: tab.id};
          await chrome.scripting.executeScript({target,files:['content.js']});
          await chrome.scripting.executeScript({target,func: () => globalThis.__evolingua.start()});
        }""", self.page.url)

    def calls(self):
        return self.worker.evaluate("globalThis.__calls")

    def wait_sent(self, text):
        deadline = time.monotonic() + 5
        while not any(call["text"] == text for call in self.calls()):
            self.assertLess(time.monotonic(), deadline, "Expected request was not sent")
            self.page.wait_for_timeout(20)

    def done(self):
        self.page.wait_for_function("document.querySelector('#evolingua-toolbar').shadowRoot.querySelector('#status').textContent.includes('处理完成')")

    def restore(self):
        self.page.locator("#evolingua-toolbar").get_by_role("button", name="恢复原文", exact=True).click()

    def test_floating_ball_setting_applies_to_existing_and_new_pages_without_translating(self):
        popup = self.context.new_page()
        self.addCleanup(popup.close)
        extension = self.worker.url.split("/")[2]
        popup.goto(f"chrome-extension://{extension}/popup.html")
        setting = popup.get_by_role("checkbox", name="在网页上保持悬浮球")
        expect(setting).not_to_be_checked()
        expect(self.page.locator("#evolingua-toolbar")).to_have_count(0)
        setting.check()
        launcher = self.page.get_by_role("button", name="开始整页翻译")
        expect(launcher).to_be_visible()
        self.page.goto(self.base + "floating-ball-next-page")
        expect(launcher).to_be_visible()
        self.assertEqual(self.calls(), [])
        popup.reload()
        expect(setting).to_be_checked()
        setting.uncheck()
        expect(launcher).to_have_count(0)

    def test_restore_keeps_the_ball_and_discards_an_old_response_after_restart(self):
        text = self.page.locator("#top").inner_text()
        self.worker.evaluate("""text => {
            const translate = fetch;
            let count = 0;
            globalThis.fetch = async (url, options) => {
                if (JSON.parse(options.body).text !== text) return translate(url, options);
                const number = ++count;
                const response = translate(url, options);
                if (number === 1) await new Promise(resolve => { globalThis.__releaseOldResult = resolve; });
                const data = await (await response).json();
                data.translation = number === 1 ? '上一轮译文' : '新一轮译文';
                return new Response(JSON.stringify(data), {
                    status: 200, headers: {'Content-Type': 'application/json'}
                });
            };
        }""", text)
        self.inject()
        try:
            self.wait_sent(text)
            self.page.locator("#evolingua-toolbar #launcher").evaluate("el => { window.savedBall = el; }")
            self.restore()
            self.assertEqual(self.page.locator("#top").inner_text(), text)
            ball = self.page.get_by_role("button", name="开始整页翻译")
            self.assertTrue(ball.evaluate("el => el === window.savedBall"))
            ball.click()
        finally:
            self.worker.evaluate("globalThis.__releaseOldResult?.()")
        expect(self.page.locator("#top .evolingua-translation")).to_have_text("新一轮译文")
        self.assertEqual(sum(call["text"] == text for call in self.calls()), 2)

    def test_reading_feedback_marks_then_retranslates_only_the_selected_result(self):
        self.worker.evaluate("""() => {
            const translate = fetch;
            globalThis.__feedbacks = [];
            globalThis.fetch = async (url, options) => {
                if (url.endsWith('/feedback/inaccurate')) {
                    __feedbacks.push(JSON.parse(options.body));
                    return new Response(null, {status: 204});
                }
                const response = await translate(url, options);
                const data = await response.json();
                if (response.ok) data.feedback = {id: crypto.randomUUID(), cache_id: null};
                return new Response(JSON.stringify(data), {
                    status: response.status, headers: {'Content-Type': 'application/json'}
                });
            };
        }""")
        text = self.page.locator("#top").inner_text()
        self.inject()
        self.done()
        translated = self.page.locator("#top .evolingua-translation")
        translated.evaluate("element => { window.savedTranslation = element; }")
        self.page.evaluate("location.hash = '#top'")
        translated.get_by_role("button", name="标记不准确").click()
        expect(translated.get_by_role("status")).to_have_text("已标记不准确")
        self.assertTrue(translated.evaluate("element => element === window.savedTranslation"))
        before = len(self.calls())
        translated.get_by_role("button", name="重译本段").click()
        expect(translated.get_by_role("button", name="标记不准确")).to_be_visible()
        self.assertEqual([call["text"] for call in self.calls()[before:]], [text])
        self.restore()

        self.worker.evaluate("""async url => {
            const tab = (await chrome.tabs.query({})).find(tab => tab.url === url);
            await chrome.scripting.executeScript({target:{tabId:tab.id},files:['selection.js']});
        }""", self.page.url)
        self.page.locator("#top").evaluate("""element => {
            const range = document.createRange();
            range.selectNodeContents(element);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
        }""")
        self.page.get_by_role("button", name="翻译选中文字").click()
        result = self.page.get_by_role("region", name="划词翻译结果")
        result.get_by_role("button", name="标记不准确").click()
        expect(result.get_by_text("已标记不准确", exact=True)).to_be_visible()
        result.get_by_role("button", name="重新翻译").click()
        expect(result.get_by_role("button", name="标记不准确")).to_be_visible()
        self.assertIsNone(self.calls()[-1]["page_scope"])
        feedbacks = self.worker.evaluate("__feedbacks")
        self.assertEqual([(row["kind"], row["text"], row["page_url"].split("#", 1)[0]) for row in feedbacks],
                         [(kind, text, self.page.url.split("#", 1)[0]) for kind in ("prose", "selection")])

    def test_spa_navigation_refreshes_existing_prose_without_dom_changes(self):
        text = self.page.locator("#top").inner_text()
        self.inject()
        self.done()
        translation = self.page.locator("#top .evolingua-translation")
        translation.evaluate("element => { window.savedTranslation = element; }")
        before = sum(call["text"] == text for call in self.calls())
        self.page.evaluate("history.pushState({}, '', '/next-prose-route')")
        self.page.wait_for_function("""() => {
            const current = document.querySelector('#top .evolingua-translation');
            return current && current !== window.savedTranslation;
        }""")
        self.assertEqual(sum(call["text"] == text for call in self.calls()), before + 1)

    def test_dashboard_feedback_review_and_delete(self):
        extension = self.worker.url.split("/")[2]
        store = SQLiteCache(Path(self.temporary.name) / "feedback-dashboard.sqlite3")
        with socket.socket() as listener, patch.object(service, "cache", store), \
                patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", "chrome-extension://" + extension):
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(service.app, log_config=None, access_log=False))
            server_thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            server_thread.start()
            try:
                deadline = time.monotonic() + 5
                while not server.started:
                    self.assertTrue(server_thread.is_alive())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.025)
                store.record_feedback(request_id="d9d0ea42-a110-41c3-a85c-2d9c39bf3b69", kind="selection",
                                      page_url="https://docs.example.invalid/read", original_text="Read a file.",
                                      translation="读。")
                self.worker.evaluate("""port => {
                    globalThis.fetch = (url, options) =>
                        globalThis.__learningNativeFetch(url.replace('127.0.0.1:8765', '127.0.0.1:' + port), options);
                }""", port)
                self.page.goto(f"chrome-extension://{extension}/dashboard.html#feedback")
                self.page.locator("#feedbackEntries > li > details > summary").click()
                expect(self.page.get_by_role("link", name="https://docs.example.invalid/read")).to_be_visible()
                expect(self.page.get_by_text("读。", exact=True)).to_be_visible()
                self.page.get_by_label("错误类型").select_option("漏译")
                self.page.get_by_label("改进方案").fill("明确动作对象")
                self.page.get_by_label("原错例的候选译文").fill("读取文件。")
                self.page.get_by_label("原错例结论").select_option("true")
                self.page.get_by_role("button", name="添加同类样本").click()
                samples = self.page.get_by_role("group", name="同类新样本")
                for sample, source, before, after in (
                    (samples.nth(0), "Write the result.", "false", "true"),
                    (samples.nth(1), "Save the log.", "true", "false"),
                ):
                    sample.get_by_label("新样本原文").fill(source)
                    sample.get_by_label("原策略译文").fill("旧译文")
                    sample.get_by_label("改进后译文").fill("候选译文")
                    sample.get_by_label("原策略结论").select_option(before)
                    sample.get_by_label("改进后结论").select_option(after)
                self.page.get_by_role("button", name="保存复核").click()
                self.page.get_by_text("漏译 · 明确动作对象 · 原错例已修复", exact=True).click()
                expect(self.page.get_by_text("错误恢复 1/1（100.0%）", exact=False)).to_contain_text("新增错误 1/1")
                self.page.reload()
                self.page.locator("#feedbackEntries > li > details > summary").click()
                expect(self.page.get_by_text("漏译 · 明确动作对象 · 原错例已修复", exact=True)).to_be_visible()
                self.page.once("dialog", lambda dialog: dialog.accept())
                self.page.get_by_role("button", name="删除这条反馈").click()
                expect(self.page.get_by_text("暂无译文反馈。", exact=True)).to_be_visible()
            finally:
                server.should_exit = True
                server_thread.join(5)

    def test_learning_dashboard_prose_selection_and_stale_reply(self):
        self.check_learning_in_edge("cell", "表格单元格", "Clear the cell.", [
            "Each cell belongs to a row and a column in the spreadsheet.",
            "A formula in a cell can use values from other columns of the worksheet.",
        ])

    def test_learning_acronym_dashboard_and_retranslation(self):
        self.check_learning_in_edge("SSE", "server-sent events", "Reconnect the SSE stream.", [
            "The transport uses Server-Sent Events (SSE).",
        ])

    def check_learning_in_edge(self, source, sense, query, training):
        extension = self.worker.url.split("/")[2]
        store = SQLiteCache(Path(self.temporary.name) / f"learning-{source}.sqlite3")
        dashboard = self.context.new_page()
        started, release = threading.Event(), threading.Event()
        messages = []

        def show_fixture(paragraphs):
            self.page.evaluate("""paragraphs => {
                const main = document.createElement('main');
                for (const text of paragraphs) {
                    const p = document.createElement('p');
                    p.textContent = text;
                    main.append(p);
                }
                document.body.replaceChildren(main);
            }""", paragraphs)

        def train_in_edge():
            self.page.goto(self.base + "spreadsheet/v2/learn")
            show_fixture(training)
            self.page.bring_to_front()
            self.inject()
            self.done()
            deadline = time.monotonic() + 5
            while not any(item["status"] == "active" for item in store.list_learning()["items"]):
                self.assertLess(time.monotonic(), deadline, "Learning task did not activate the sense")
                self.page.wait_for_timeout(20)

        def complete(prompt):
            payload = json.loads(prompt[-1]["content"])
            if payload["text"] == query:
                messages.append(payload)
                if payload.get("sense_hints"):
                    started.set()
                    if not release.wait(15):
                        raise TimeoutError("Dashboard did not release the waiting model")
                    return "旧选区译文"
                return "当前选区译文"
            return "模拟正文译文"

        with socket.socket() as listener, \
                patch.object(service, "cache", store), \
                patch.object(service, "CACHE_WRITE_EXTENSION_ORIGIN", "chrome-extension://" + extension), \
                patch.object(service, "make_completer", return_value=complete):
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(service.app, log_config=None, access_log=False))
            server_thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            server_thread.start()
            try:
                deadline = time.monotonic() + 5
                while not server.started:
                    self.assertTrue(server_thread.is_alive())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.025)
                self.worker.evaluate("""port => {
                  globalThis.fetch = (url, options) =>
                    globalThis.__learningNativeFetch(url.replace('127.0.0.1:8765', '127.0.0.1:' + port), options);
                }""", port)
                dashboard.goto(f"chrome-extension://{extension}/dashboard.html#learning")
                switch = dashboard.get_by_role("switch", name="启用自动记忆")
                expect(switch).to_be_enabled()
                expect(switch).not_to_be_checked()
                switch.check()
                expect(switch).to_be_enabled()
                expect(switch).to_be_checked()

                train_in_edge()

                self.page.goto(self.base + "spreadsheet/v2/unseen")
                show_fixture([query])
                self.worker.evaluate("""async url => {
                  const tab = (await chrome.tabs.query({})).find(tab => tab.url === url);
                  await chrome.scripting.executeScript({target:{tabId:tab.id},files:['selection.js']});
                }""", self.page.url)
                self.page.locator("main p").evaluate("""element => {
                  const range = document.createRange();
                  range.selectNodeContents(element);
                  getSelection().removeAllRanges();
                  getSelection().addRange(range);
                }""")
                self.page.get_by_role("button", name="翻译选中文字").click()
                self.assertTrue(started.wait(5), "Selection did not reach the model with a recalled hint")

                dashboard.get_by_role("button", name="刷新", exact=True).click()
                expect(dashboard.get_by_text(f"{source} · {sense} · 已生效")).to_be_visible()
                expect(dashboard.get_by_role("link", name="/spreadsheet/v2/learn").first).to_be_visible()
                dashboard.get_by_role("button", name=f"删除 {source} 记忆", exact=False).click()
                expect(dashboard.get_by_text("暂无文档记忆。")).to_be_visible()
                release.set()
                result = self.page.get_by_role("region", name="划词翻译结果")
                expect(result.get_by_role("status")).to_have_text("本次翻译使用的文档记忆已改变，请重新翻译。")
                self.page.bring_to_front()
                result.get_by_role("button", name="重试").click()
                expect(result.get_by_role("status")).to_have_text("当前选区译文")
                self.assertTrue(messages[0]["sense_hints"])
                self.assertNotIn("sense_hints", messages[-1])
                self.assertEqual(store.list_translations(1)["total"], 0)

                train_in_edge()
                started.clear()
                release.clear()
                self.page.goto(self.base + "spreadsheet/v2/whole-page")
                show_fixture([query])
                self.inject()
                self.assertTrue(started.wait(5), "Whole-page request did not use the recalled hint")
                dashboard.get_by_role("button", name="刷新", exact=True).click()
                dashboard.get_by_role("button", name=f"删除 {source} 记忆", exact=False).click()
                expect(dashboard.get_by_text("暂无文档记忆。")).to_be_visible()
                release.set()
                toolbar = self.page.locator("#evolingua-toolbar")
                expect(toolbar.get_by_role("status")).to_contain_text("文档记忆已改变")
                expect(self.page.get_by_text("旧选区译文")).to_have_count(0)
                self.page.bring_to_front()
                toolbar.get_by_role("button", name="重试失败").click()
                expect(self.page.get_by_text("当前选区译文")).to_be_visible()
            finally:
                release.set()
                dashboard.close()
                server.should_exit = True
                server_thread.join(5)

    def test_scroll_reachable_content_without_scrolling(self):
        self.inject()
        self.done()
        self.assertEqual(self.page.evaluate("scrollY"), 0)
        self.assertEqual(self.page.locator("#scroller").evaluate("el=>el.scrollTop"), 0)
        for selector in ("#top", "#far", "#inner"):
            self.assertEqual(self.page.locator(selector + " .evolingua-translation").count(), 1)
        calls = self.calls()
        self.assertTrue(calls[0]["text"].startswith("Water the seedlings"))
        self.assertTrue(all(not any(secret in call["text"] + call["context"]
                                   for secret in ("SECRET", "FOLDED_ADVICE", "LAZY_ADVICE")) for call in calls))
        self.assertEqual(self.page.locator("#input").input_value(), "INPUT_SECRET")
        self.assertEqual(self.page.locator("#select").input_value(), "one")
        self.restore()
        self.assertEqual(self.page.locator(".evolingua-translation").count(), 0)
        self.assertEqual(self.page.locator("#top").inner_text(), "Water the seedlings gently after transplanting.")
        self.assertEqual(self.page.locator("nav a").inner_text(), "Garden navigation")

    def test_root_overflow_scroll_keeps_translations(self):
        self.page.add_style_tag(content="html{overflow-x:hidden}")
        self.inject(); self.done()
        calls = self.calls()
        status = self.page.locator("#evolingua-toolbar #status")
        initial_status = status.inner_text()
        for selector in ("#top", "#far", "#inner"):
            self.assertEqual(self.page.locator(selector + " .evolingua-translation").count(), 1)

        self.page.locator("#far").scroll_into_view_if_needed()
        self.assertGreater(self.page.evaluate("scrollY"), 0)
        self.page.wait_for_timeout(350); self.done()
        for selector in ("#top", "#far", "#inner"):
            self.assertEqual(self.page.locator(selector + " .evolingua-translation").count(), 1)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(status.inner_text(), initial_status)

        self.page.evaluate("scrollTo(0, 0)")
        self.page.wait_for_timeout(350); self.done()
        self.assertEqual(self.page.evaluate("scrollY"), 0)
        for selector in ("#top", "#far", "#inner"):
            self.assertEqual(self.page.locator(selector + " .evolingua-translation").count(), 1)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(status.inner_text(), initial_status)

    def test_progress_counts_retained_prose_and_ui(self):
        self.inject(); self.done()
        calls = self.calls()
        initial_count = len(calls)
        status = self.page.locator("#evolingua-toolbar #status")
        self.assertTrue(status.inner_text().startswith(f"已翻译 {initial_count} 处"))
        self.assertEqual(self.page.locator("#far .evolingua-translation").count(), 1)
        self.assertEqual(self.page.locator("nav a").inner_text(), "译文：Garden navigation")

        self.page.locator("#far").evaluate("el=>el.remove()")
        self.page.wait_for_timeout(350); self.done()
        self.assertTrue(status.inner_text().startswith(f"已翻译 {initial_count - 1} 处"), status.inner_text())

        self.page.locator("nav a").evaluate("el=>el.remove()")
        self.page.wait_for_timeout(350); self.done()
        self.assertTrue(status.inner_text().startswith(f"已翻译 {initial_count - 2} 处"), status.inner_text())
        self.assertEqual(self.calls(), calls)

    def test_same_source_rerender_restores_existing_translation(self):
        self.inject(); self.done()
        calls = self.calls()
        original = "Water the seedlings gently after transplanting."
        self.page.locator("#top .evolingua-translation").evaluate("el=>window.savedTranslation=el")
        for only in (False, True):
            with self.subTest(translation_only=only):
                if only:
                    self.page.locator("#evolingua-toolbar #toggle").click()
                self.page.locator("#top").evaluate("(el,text)=>el.innerHTML='<span>'+text+'</span>'", original)
                self.page.wait_for_function("document.querySelector('#top .evolingua-translation') === window.savedTranslation")
                self.done()
                self.assertEqual(self.calls(), calls)
                if only:
                    self.assertEqual(self.page.locator("#top").inner_text(), "译文：" + original)
        self.restore()
        self.assertEqual(self.page.locator("#top").inner_text(), original)

    def test_removed_translation_node_is_restored_without_request(self):
        self.inject(); self.done()
        calls = self.calls()
        self.page.locator("#top .evolingua-translation").evaluate("el=>{window.savedTranslation=el;el.remove()}")
        self.page.wait_for_function("document.querySelector('#top .evolingua-translation') === window.savedTranslation")
        self.done()
        self.assertEqual(self.calls(), calls)

    def wait_failed(self):
        self.page.wait_for_function("document.querySelector('#evolingua-toolbar').shadowRoot.querySelector('#status').textContent.includes('部分内容翻译失败')")

    def fail_text(self, text, times=1):
        self.worker.evaluate("([text,times])=>{__failures[text]=times}", [text, times])

    def test_failed_prose_is_retained_until_explicit_retry(self):
        text = self.page.locator("#far").inner_text()
        self.fail_text(text)
        self.inject(); self.wait_failed()
        self.page.evaluate("document.dispatchEvent(new Event('scroll'))")
        self.page.wait_for_timeout(350)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 1)
        self.assertEqual(self.page.locator("#far").inner_text(), text)
        self.assertEqual(self.page.locator("#evolingua-toolbar #pause").inner_text(), "暂停")
        self.page.locator("#evolingua-toolbar #retry").click()
        self.done()
        self.assertEqual(self.page.locator("#far .evolingua-translation").inner_text(), "译文：" + text)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 2)
        self.assertTrue(self.page.locator("#evolingua-toolbar #retry").is_hidden())

    def test_failed_ui_is_retained_until_explicit_retry(self):
        text = "Garden navigation"
        self.fail_text(text)
        self.inject(); self.wait_failed()
        self.page.evaluate("document.dispatchEvent(new Event('scroll'))")
        self.page.wait_for_timeout(350)
        self.assertEqual(self.page.locator("nav a").inner_text(), text)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 1)
        self.page.locator("#evolingua-toolbar #retry").click()
        self.done()
        self.assertEqual(self.page.locator("nav a").inner_text(), "译文：" + text)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 2)

    def test_changed_failed_source_is_processed_without_retrying_old_text(self):
        text = self.page.locator("#far").inner_text()
        self.fail_text(text)
        self.inject(); self.wait_failed()
        replacement = "Protect the seedlings from heavy rain."
        self.page.locator("#far").evaluate("(el,text)=>el.textContent=text", replacement)
        self.page.wait_for_function("!!document.querySelector('#far .evolingua-translation')")
        self.done()
        self.assertEqual(self.page.locator("#far .evolingua-translation").inner_text(), "译文：" + replacement)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 1)
        self.assertTrue(self.page.locator("#evolingua-toolbar #retry").is_hidden())

    def test_repeated_failure_requires_another_explicit_retry(self):
        text = self.page.locator("#far").inner_text()
        self.fail_text(text, times=100)
        self.inject(); self.wait_failed()
        self.page.locator("#evolingua-toolbar #retry").click()
        self.page.wait_for_function("document.querySelector('#evolingua-toolbar').shadowRoot.querySelector('#status').textContent.includes('部分内容翻译失败')")
        self.page.wait_for_timeout(350)
        self.assertEqual(len([c for c in self.calls() if c["text"] == text]), 2)
        self.assertIn("失败 1 段", self.page.locator("#evolingua-toolbar #status").inner_text())
        self.restore()
        count = len(self.calls())
        self.page.evaluate("document.dispatchEvent(new Event('scroll'))")
        self.page.wait_for_timeout(200)
        self.assertEqual(len(self.calls()), count)

    def test_continue_retries_failures_with_a_fresh_error_count(self):
        top = self.page.locator("#top").inner_text()
        far = self.page.locator("#far").inner_text()
        self.fail_text(top); self.fail_text(far)
        self.inject()
        self.page.wait_for_function("document.querySelector('#evolingua-toolbar').shadowRoot.querySelector('#pause').textContent==='继续'")
        self.fail_text(top)
        self.page.locator("#evolingua-toolbar #pause").click()
        self.wait_failed()
        self.assertEqual(self.page.locator("#evolingua-toolbar #pause").inner_text(), "暂停")
        self.assertEqual(self.page.locator("#far .evolingua-translation").count(), 1)
        self.page.locator("#evolingua-toolbar #retry").click()
        self.done()
        self.assertEqual(self.page.locator("#top .evolingua-translation").count(), 1)

    def test_expansion_and_loading_add_content(self):
        self.inject(); self.done()
        self.page.locator("#fold").evaluate("el=>el.open=true")
        self.page.locator("#lazy").evaluate("el=>el.hidden=false")
        self.page.wait_for_function("document.querySelector('#folded .evolingua-translation') && document.querySelector('#loaded .evolingua-translation')")
        self.done()
        self.assertTrue(any("FOLDED_ADVICE" in c["text"] for c in self.calls()))
        self.assertTrue(any("LAZY_ADVICE" in c["text"] for c in self.calls()))

    def test_scroll_during_request_keeps_reply_and_context(self):
        text = self.page.locator("#top").inner_text()
        self.worker.evaluate("text=>{__delayText=text;__delay=400}", text)
        self.inject()
        self.wait_sent(text)
        self.page.locator("#far").scroll_into_view_if_needed()
        self.done()
        calls = [c for c in self.calls() if c["text"] == text]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["context"], "花园养护")
        self.assertEqual(self.page.locator("#top .evolingua-translation").count(), 1)
        far = next(c for c in self.calls() if c["text"].startswith("Keep the young"))
        self.assertEqual(far["context"], "花园养护\n" + text)

    def test_hidden_while_waiting_is_not_rendered(self):
        text = self.page.locator("#top").inner_text()
        self.worker.evaluate("text=>{__delayText=text;__delay=400}", text)
        self.inject(); self.wait_sent(text)
        self.page.locator("#top").evaluate("el=>el.hidden=true")
        self.done()
        self.assertEqual(self.page.locator("#top .evolingua-translation").count(), 0)

    def test_changed_text_is_rescanned(self):
        text = self.page.locator("#top").inner_text()
        self.worker.evaluate("text=>{__delayText=text;__delay=400}", text)
        self.inject(); self.wait_sent(text)
        self.page.locator("#top").evaluate("el=>el.textContent='Protect the seedlings from heavy rain.'")
        self.done()
        self.assertEqual(self.page.locator("#top .evolingua-translation").inner_text(), "译文：Protect the seedlings from heavy rain.")


if __name__ == "__main__":
    unittest.main()
