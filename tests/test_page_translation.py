"""Displayed-page translation checks with isolated Edge and a mock HTTP response.

Run: python -B -m unittest discover -s tests -p test_page_translation.py -v
Requires Python Playwright and an installed Microsoft Edge. No real model is used.
"""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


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
          await chrome.storage.local.set({settings:{apiType:'openai',
            baseUrl:'https://model.example.invalid/v1',apiKey:'mock-key-not-real',
            model:'mock-model',target:'简体中文'}});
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
          await chrome.scripting.executeScript({target:{tabId:tab.id},files:['content.js']});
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
