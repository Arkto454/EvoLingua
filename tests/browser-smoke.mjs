import {createRequire} from 'node:module';import {fileURLToPath} from 'node:url';import fs from 'node:fs/promises';import os from 'node:os';import path from 'node:path';import http from 'node:http';import assert from 'node:assert/strict';
const require=createRequire(import.meta.url);const automation=require(process.env.PLAYWRIGHT_MODULE||'playwright');const {chromium}=automation;const root=fileURLToPath(new URL('../',import.meta.url));const artifacts=process.env.ARTIFACTS_DIR||path.join(root,'artifacts');const profile=await fs.mkdtemp(path.join(os.tmpdir(),'evolingua-test-'));let context;const server=http.createServer(async(req,res)=>{if(req.url==='/visibility'){res.setHeader('Content-Type','text/html; charset=utf-8');res.end(await fs.readFile(path.join(root,'tests/fixtures/visibility.html')));return;}res.setHeader('Content-Type','text/html; charset=utf-8');res.end('<!doctype html><html><head><title>Agent Reading Fixture</title></head><body style="max-width:720px;margin:60px auto;font:18px/1.8 system-ui"><h1>Reading about reliable agents</h1><p>A reliable agent needs clear context and a well-defined tool contract.</p><p>Preserve the <strong>original structure</strong> and keep links <a href="#test">readable for everyone</a>.</p><pre>const original = true;</pre><input value="Do not translate this input"><div id="dynamic"></div></body></html>');});await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port;

async function browserLocation() {
  if (process.env.BROWSER_EXECUTABLE) return { executablePath: process.env.BROWSER_EXECUTABLE };
  const channel = process.env.BROWSER_CHANNEL || 'msedge';
  if (channel === 'msedge' && process.platform === 'win32') {
    const driveRoot = path.parse(os.homedir()).root;
    const directories = [process.env['PROGRAMFILES(X86)'], process.env.PROGRAMFILES,
      path.join(driveRoot, 'Program Files (x86)'), path.join(driveRoot, 'Program Files'),
      process.env.LOCALAPPDATA, path.join(os.homedir(), 'AppData', 'Local')].filter(Boolean);
    for (const directory of new Set(directories)) {
      const executablePath = path.join(directory, 'Microsoft', 'Edge', 'Application', 'msedge.exe');
      try { await fs.access(executablePath); return { executablePath }; } catch {}
    }
  }
  return { channel };
}

try{context=await chromium.launchPersistentContext(profile,{...await browserLocation(),headless:true,args:['--disable-extensions-except='+root,'--load-extension='+root],viewport:{width:1440,height:1000}});console.log('Browser launched');context.setDefaultTimeout(12000);const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');console.log('Worker ready');const extensionId=new URL(worker.url()).host;await worker.evaluate(() => {
  globalThis.__mockCalls = 0;
  globalThis.__sources = [];
  globalThis.__delay = 0;
  globalThis.__cacheEnabled = false;
  globalThis.__cacheMethods = [];
  globalThis.__cacheDetailCalls = 0;
  globalThis.__inaccurateMarks = [];
  globalThis.__cacheEntries = Array.from({ length: 21 }, (_, index) => ({
    id: String(index + 1),
    preview: '译文预览 ' + (index + 1),
    truncated: index === 0,
    created_at: 1764500000,
    expires_at: 1765100000,
    translation: '第一行' + String.fromCharCode(10) + '<em>第二行</em>',
    original_text: index === 0 ? 'Original text <em>as plain text</em>' : null
  }));
  globalThis.fetch = async (url, options) => {
    if (url === 'http://127.0.0.1:8765/cache/settings') {
      globalThis.__cacheMethods.push(options.method);
      if (options.method === 'PUT') {
        globalThis.__cacheEnabled = JSON.parse(options.body).enabled;
      } else if (options.method !== 'GET') {
        throw new Error('Unexpected cache settings method');
      }
      return Response.json({ enabled: globalThis.__cacheEnabled });
    }
    if (url === 'http://127.0.0.1:8765/cache' && options.method === 'DELETE') {
      globalThis.__cacheMethods.push('DELETE');
      globalThis.__cacheEntries = [];
      return new Response(null, { status: 204 });
    }
    if (url === 'http://127.0.0.1:8765/cache/entries/query' && options.method === 'POST') {
      const entries = globalThis.__cacheEntries;
      const pages = Math.max(1, Math.ceil(entries.length / 20));
      const page = Math.min(JSON.parse(options.body).page, pages);
      const items = entries.slice((page - 1) * 20, page * 20)
        .map(({ id, preview, truncated, created_at, expires_at }) => ({ id, preview, truncated, created_at, expires_at }));
      return Response.json({ total: entries.length, pages, page, items });
    }
    if (url === 'http://127.0.0.1:8765/cache/entries/detail' && options.method === 'POST') {
      globalThis.__cacheDetailCalls++;
      const id = JSON.parse(options.body).id;
      const entry = globalThis.__cacheEntries.find(entry => entry.id === id);
      return entry
        ? Response.json({ translation: entry.translation, original_text: entry.original_text })
        : new Response(null, { status: 404 });
    }
    if (url === 'http://127.0.0.1:8765/cache/entries/inaccurate' && options.method === 'POST') {
      const { id, translation } = JSON.parse(options.body);
      const entry = globalThis.__cacheEntries.find(item => item.id === id);
      if (!entry || entry.translation !== translation) {
        return Response.json({ detail: '这条译文已更新或不再有效，请刷新后核对。' }, { status: 409 });
      }
      globalThis.__inaccurateMarks.push(id);
      globalThis.__cacheEntries = globalThis.__cacheEntries.filter(item => item.id !== id);
      return new Response(null, { status: 204 });
    }
    if (url !== 'http://127.0.0.1:8765/translate') throw new Error('Unexpected translation endpoint');
    globalThis.__mockCalls++;
    const source = JSON.parse(options.body).text;
    globalThis.__sources.push(source);
    if (globalThis.__delay) await new Promise(resolve => setTimeout(resolve, globalThis.__delay));
    return Response.json({ translation: '测试译文：' + source });
  };
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', error => errors.push(error.message));
const dashboardUrl = 'chrome-extension://' + extensionId + '/dashboard.html';
let backendOnline = false;
await page.route('http://127.0.0.1:8765/health', route => route.fulfill({
  status: backendOnline ? 200 : 503,
  json: backendOnline ? { service: 'EvoLingua', ready: true } : {}
}));
await page.goto(dashboardUrl);
await page.waitForFunction(() => !document.querySelector('#translate').disabled);
const visiblePage = async name => {
  await page.locator('[data-page="' + name + '"]').waitFor({ state: 'visible' });
  assert.equal(await page.locator('[data-page]:visible').count(), 1);
  assert.equal(await page.locator('nav a[aria-current="page"]').count(), 1);
};
const navigate = async (hash, name) => {
  await page.locator('nav a[href="' + hash + '"]').click();
  await visiblePage(name);
};
const savedSettings = () => worker.evaluate(async () => (await chrome.storage.local.get('settings')).settings);
await visiblePage('home');
assert.equal(await page.locator('#pageTitle').textContent(), '阅读概览');

// 试译遇到隐藏配置中的无效字段时，切页并聚焦，不能发出模型请求。
await navigate('#lab', 'lab');
await page.locator('#source').fill('Check unsaved configuration.');
await page.locator('#translate').click();
await visiblePage('connection');
assert.equal(await page.locator('#apiKey').evaluate(el => el === document.activeElement), true);
assert.equal(await worker.evaluate(() => globalThis.__mockCalls), 0);
await page.waitForFunction(() => document.querySelector('#backendSetup').open);
assert.equal(await page.locator('#backendExtensionId').inputValue(), extensionId);
await page.locator('#copyExtensionId').click();
await page.getByText('扩展 ID 已复制，请粘贴到设置窗口。', { exact: true }).waitFor();
await page.evaluate(() => {
  navigator.clipboard.writeText = async () => { throw new Error('Clipboard unavailable'); };
});
await page.locator('#copyExtensionId').click();
await page.getByText('请按 Ctrl+C 复制已选中的扩展 ID，再粘贴到设置窗口。', { exact: true }).waitFor();
assert.deepEqual(await page.locator('#backendExtensionId').evaluate(input => [
  input.selectionStart, input.selectionEnd
]), [0, extensionId.length]);
backendOnline = true;
await page.locator('#refreshBackend').click();
await page.getByText('本机后端已连接。', { exact: true }).waitFor();
backendOnline = false;
const backendStart = page.locator('#startBackend');
const launchHref = await backendStart.getAttribute('href');
// Exercise the timeout UI without opening a registered Windows application.
await backendStart.evaluate(link => { link.href = '#connection'; });
await backendStart.click();
await page.getByText('本机后端未响应。请检查下方的首次设置步骤或启动排查。', { exact: true })
  .waitFor({ timeout: 20000 });
assert.equal(await page.locator('#backendTroubleshooting').isVisible(), true);
assert.equal(await page.locator('#backendTroubleshooting').evaluate(details => details.open), true);
assert.equal(await backendStart.getAttribute('aria-disabled'), null);
await backendStart.evaluate((link, href) => { link.href = href; }, launchHref);
backendOnline = true;
await page.locator('#refreshBackend').click();
await page.getByText('本机后端已连接。', { exact: true }).waitFor();
assert.equal(await page.locator('#backendTroubleshooting').isVisible(), false);
backendOnline = false;
await page.locator('#apiKey').fill('test-key-not-real');
await page.locator('#test').click();
await page.getByText('连接测试通过', { exact: true }).waitFor();
await page.waitForFunction(() => !document.querySelector('#test').disabled);
const saved = await savedSettings();

// 切页保留草稿，且不保存配置、不调用模型，摘要仍使用已保存值。
if (!(await page.locator('#connectionAdvanced').evaluate(details => details.open))) {
  await page.locator('#connectionAdvanced > summary').click();
}
await page.locator('#model').fill('draft-model');
await page.locator('#apiKey').fill('draft-key-not-real');
const navigationCalls = await worker.evaluate(() => globalThis.__mockCalls);
await navigate('#overview', 'home');
assert.equal(await page.locator('#summaryModel').textContent(), saved.model);
await navigate('#lab', 'lab');
await page.locator('#source').fill('A draft remains in this browser session.');
await navigate('#cache', 'cache');
await page.getByText('缓存已关闭', { exact: true }).waitFor();
assert.equal(await page.locator('#cacheSwitch').isChecked(), false);
assert.equal(await page.locator('#clearCache').isEnabled(), true);
await page.getByText('有效缓存 21 条', { exact: true }).waitFor();
assert.equal(await page.locator('#cacheEntries > li').count(), 20);
assert.equal(await worker.evaluate(() => globalThis.__cacheDetailCalls), 0);
const cacheEntry = page.locator('#cacheEntries details').first();
await cacheEntry.locator('summary').click();
await page.getByText('<em>第二行</em>', { exact: false }).waitFor();
assert.equal(await cacheEntry.locator('.cache-entry-translation').textContent(),
  '第一行' + String.fromCharCode(10) + '<em>第二行</em>');
assert.equal(await cacheEntry.locator('.cache-entry-original').textContent(), 'Original text <em>as plain text</em>');
assert.equal(await cacheEntry.locator('em').count(), 0);
assert.equal(await worker.evaluate(() => globalThis.__cacheDetailCalls), 1);
const oldEntry = page.locator('#cacheEntries details').nth(1);
await oldEntry.locator('summary').click();
await oldEntry.getByText('原文尚未保存。', { exact: true }).waitFor();
await page.locator('#nextCachePage').click();
await page.getByText('第 2 页，共 2 页', { exact: true }).waitFor();
assert.equal(await page.locator('#cacheEntries > li').count(), 1);
await page.locator('#previousCachePage').click();
await page.getByText('第 1 页，共 2 页', { exact: true }).waitFor();
await cacheEntry.locator('summary').click();
await cacheEntry.getByRole('button', { name: '标记不准确', exact: true }).click();
await page.getByText('缓存已关闭 已移除这条缓存，下次翻译会重新请求模型。', { exact: true }).waitFor();
await page.getByText('有效缓存 20 条', { exact: true }).waitFor();
assert.deepEqual(await worker.evaluate(() => globalThis.__inaccurateMarks), ['1']);
assert.equal(await cacheEntry.locator('summary span').textContent(), '译文预览 2');
await page.locator('#cacheSwitch').click();
await page.getByText('缓存已开启', { exact: true }).waitFor();
assert.equal(await page.locator('#cacheSwitch').isChecked(), true);
await page.locator('#refreshCache').click();
await page.getByText('缓存已开启', { exact: true }).waitFor();
await page.locator('#cacheSwitch').click();
await page.getByText('缓存已关闭', { exact: true }).waitFor();
page.once('dialog', dialog => dialog.accept());
await page.locator('#clearCache').click();
await page.getByText('缓存已关闭 缓存已清空。', { exact: true }).waitFor();
assert.equal(await page.locator('#cacheEntryCount').textContent(), '有效缓存 0 条');
assert.equal(await page.locator('#cacheEntries > li').count(), 0);
assert.deepEqual(await worker.evaluate(() => globalThis.__cacheMethods), ['GET', 'PUT', 'GET', 'PUT', 'DELETE']);
await page.goBack();
await visiblePage('lab');
assert.equal(await page.locator('#source').inputValue(), 'A draft remains in this browser session.');
await page.goForward();
await visiblePage('cache');
await navigate('#connection', 'connection');
assert.equal(await page.locator('#model').inputValue(), 'draft-model');
assert.equal(await page.locator('#apiKey').inputValue(), 'draft-key-not-real');
assert.deepEqual(await savedSettings(), saved);
assert.equal(await worker.evaluate(() => globalThis.__mockCalls), navigationCalls);

// 保留原有表单提交行为；仅保存时不调用模型，成功后更新首页摘要。
await page.locator('#model').press('Enter');
await page.waitForFunction(() => !document.querySelector('button[type="submit"]').disabled);
assert.equal((await savedSettings()).model, 'draft-model');
assert.equal(await worker.evaluate(() => globalThis.__mockCalls), navigationCalls);
await navigate('#overview', 'home');
assert.equal(await page.locator('#summaryModel').textContent(), 'draft-model');
await navigate('#lab', 'lab');
await page.locator('#translate').click();
await page.getByText('翻译完成', { exact: true }).waitFor();
await page.waitForFunction(() => !document.querySelector('#translate').disabled);
assert.equal(await page.locator('#result').inputValue(), '测试译文：A draft remains in this browser session.');
const before = await worker.evaluate(() => globalThis.__mockCalls);
await page.locator('#translate').click();
await page.waitForFunction(() => !document.querySelector('#translate').disabled);
assert.equal(await worker.evaluate(() => globalThis.__mockCalls), before + 1);

// 请求期间切页，结果应仍写入原有工作台；切回后结果保持。
await worker.evaluate(() => { globalThis.__delay = 500; });
await page.locator('#source').fill('Translation can finish while another view is open.');
await page.locator('#translate').click();
await page.waitForFunction(() => document.querySelector('#resultSource').textContent === '翻译中…');
await navigate('#cache', 'cache');
await page.waitForFunction(() => document.querySelector('#resultSource').textContent === '翻译完成');
await navigate('#lab', 'lab');
assert.equal(await page.locator('#result').inputValue(), '测试译文：Translation can finish while another view is open.');
await worker.evaluate(() => { globalThis.__delay = 0; });

// 首次打开深链接、旧工作台链接和未知片段均可进入有效视图。
for (const [hash, name] of [['#connection', 'connection'], ['#cache', 'cache'], ['#lab', 'lab'], ['#toString', 'home']]) {
  await page.goto(dashboardUrl + hash);
  await visiblePage(name);
  await page.waitForFunction(() => !document.querySelector('#translate').disabled);
}
assert.equal(await page.locator('#memory,#data,#correct').count(), 0);
await fs.mkdir(artifacts, { recursive: true });
await page.locator('#toast').evaluate(el => { el.hidden = true; });
for (const [hash, name] of [['#overview', 'home'], ['#lab', 'lab'], ['#connection', 'connection'], ['#cache', 'cache']]) {
  await navigate(hash, name);
  assert.equal(await page.locator('.app-header').evaluate(el => el.getBoundingClientRect().top), 0);
  await page.screenshot({ path: path.join(artifacts, 'dashboard-' + name + '-desktop.png'), fullPage: true });
}
await navigate('#overview', 'home');
await page.screenshot({ path: path.join(artifacts, 'dashboard-desktop.png'), fullPage: true });
await page.setViewportSize({ width: 390, height: 844 });
for (const [hash, name] of [['#overview', 'home'], ['#lab', 'lab'], ['#connection', 'connection'], ['#cache', 'cache']]) {
  await navigate(hash, name);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name + ' must fit a narrow viewport');
  await page.screenshot({ path: path.join(artifacts, 'dashboard-' + name + '-mobile.png'), fullPage: true });
}
await navigate('#overview', 'home');
await page.screenshot({ path: path.join(artifacts, 'dashboard-mobile.png'), fullPage: true });
await page.setViewportSize({ width: 1440, height: 1000 });
assert.deepEqual(errors, []);
console.log('PASS: Dashboard deep links, history, draft/result retention, no save or API calls on navigation, hidden form validation, save/test/translate, saved summary, cache read/toggle/clear, paged previews and full-text display, and responsive layout.');
console.log('Dashboard checks passed');
if (!process.argv.includes('--dashboard-only')) {
const article=await context.newPage();article.on('pageerror',e=>errors.push(e.message));await article.goto(base);await article.bringToFront();const cdp=await context.browser().newBrowserCDPSession();const {targetInfos}=await cdp.send('Target.getTargets',{filter:[{}]});const target=targetInfos.find(t=>t.type==='tab'&&t.url.startsWith(base))||targetInfos.find(t=>t.type==='page'&&t.url.startsWith(base));await cdp.send('Extensions.triggerAction',{id:extensionId,targetId:target.targetId});await article.bringToFront();const inject=(url=base+'/')=>worker.evaluate(async url=>{const tabs=await chrome.tabs.query({});const tab=tabs.find(t=>t.url===url);const target={tabId:tab.id};await chrome.scripting.executeScript({target,files:['content.js']});await chrome.scripting.executeScript({target,func:()=>globalThis.__evolingua.start()});},url);await inject();await article.waitForFunction(()=>document.querySelectorAll('.evolingua-translation').length===3);assert.equal(await article.locator('p a').count(),1);
const controls=article.locator('#evolingua-toolbar');
const ball=controls.getByRole('button',{name:'展开或收起翻译面板',exact:true});
await ball.click();assert.equal(await controls.locator('aside').isHidden(),true);
await ball.click();assert.equal(await controls.locator('aside').isVisible(),true);
await controls.getByRole('button',{name:'收起翻译面板',exact:true}).click();
assert.equal(await ball.isVisible(),true);assert.equal(await controls.locator('aside').isHidden(),true);
await ball.click();
const oldBall=await ball.boundingBox();
await article.mouse.move(oldBall.x+24,oldBall.y+24);await article.mouse.down();
await article.mouse.move(oldBall.x-76,oldBall.y-56,{steps:8});await article.mouse.up();
const movedBall=await ball.boundingBox();
assert.ok(movedBall.x<oldBall.x-40&&movedBall.y<oldBall.y-40,'ball should drag');
assert.equal(await controls.locator('aside').isVisible(),true,'drag must not collapse panel');
await ball.focus();await ball.press('Enter');assert.equal(await controls.locator('aside').isHidden(),true);
await ball.press('Enter');assert.equal(await controls.locator('aside').isVisible(),true);

await article.setViewportSize({width:390,height:844});
const smallBall=await ball.boundingBox();
assert.ok(smallBall.x>=0&&smallBall.y>=0&&smallBall.x+smallBall.width<=390&&smallBall.y+smallBall.height<=844,'ball must stay in viewport');
await article.setViewportSize({width:1440,height:1000});
const resizedBall=await ball.boundingBox();
await article.mouse.move(resizedBall.x+24,resizedBall.y+24);await article.mouse.down();
await article.mouse.move(oldBall.x+24,oldBall.y+24,{steps:8});await article.mouse.up();
console.log('PASS: floating ball click, close, drag, keyboard controls and resize bounds.');

assert.equal(await article.locator('pre').textContent(),'const original = true;');assert.equal(await article.locator('input').inputValue(),'Do not translate this input');await article.locator('#evolingua-toolbar').getByRole('button',{name:'仅译文',exact:true}).click();assert.ok(await article.locator('[data-evolingua-hidden]').count()>0);await article.locator('#evolingua-toolbar').getByRole('button',{name:'双语对照',exact:true}).click();assert.equal(await article.locator('[data-evolingua-hidden]').count(),0);await article.evaluate(()=>{const p=document.createElement('p');p.id='new-p';p.textContent='New dynamic content should also be translated.';document.querySelector('#dynamic').append(p);});await article.locator('#new-p').scrollIntoViewIfNeeded();await article.waitForFunction(()=>document.querySelectorAll('.evolingua-translation').length===4);await article.locator('#new-p').evaluate(el=>{el.firstChild.textContent='Updated dynamic content has a different meaning.';});await article.waitForFunction(()=>document.querySelector('#new-p .evolingua-translation')?.textContent.includes('Updated dynamic'));await article.screenshot({path:path.join(artifacts,'bilingual-reading.png'),fullPage:true});await article.locator('#evolingua-toolbar').getByRole('button',{name:'恢复原文',exact:true}).click();assert.equal(await article.locator('.evolingua-translation').count(),0);assert.equal(await article.getByRole('button',{name:'开始整页翻译',exact:true}).isVisible(),true);assert.equal(await article.locator('p a').count(),1);await article.evaluate(()=>scrollTo(0,0));await inject();await article.locator('#new-p').scrollIntoViewIfNeeded();await article.waitForFunction(()=>document.querySelectorAll('.evolingua-translation').length===4);
// Regression: a profile form must not expose options or grow to thousands of pixels.
await article.goto(base+'/visibility');
await article.bringToFront();
const baselineHeight=await article.evaluate(()=>document.documentElement.scrollHeight);
const baselineForm=await article.locator('#settings').evaluate(el=>el.outerHTML.replaceAll(' style=""',''));
await worker.evaluate(()=>{globalThis.__sources=[];});
await inject(base+'/visibility');
await article.waitForFunction(()=>document.querySelector('#mixed .evolingua-translation'));
await article.waitForTimeout(500);
let sources=await worker.evaluate(()=>globalThis.__sources);
assert.ok(sources.some(text=>text.includes('VISIBLE_PROSE')));
assert.ok(sources.some(text=>text.includes('MIXED_VISIBLE')));
assert.ok(sources.every(text=>!/(SECRET|PRIVATE_INPUT|PRIVATE_TEXTAREA|EDITABLE_PRIVATE|TIMEZONE_PRIVATE_BETA|TIMEZONE_PRIVATE_GAMMA|COLLAPSED_PROSE|REVEALED_PROSE)/.test(text)),JSON.stringify(sources));
assert.ok(sources.some(text=>text.includes('CLIPPED_PROSE')),'scrollable-container content should translate without scrolling');
assert.ok(sources.some(text=>text.includes('OFFSCREEN_PROSE')),'off-screen document content should translate without scrolling');
assert.ok(sources.some(text=>text.includes('QUEUED_PROSE')),'off-screen queue should finish without scrolling');
assert.ok(sources.includes('Choose a timezone'));
assert.ok(sources.includes('Navigation home'));
assert.ok(sources.includes('Bio'));
assert.ok(sources.includes('Account settings'));
assert.ok(sources.includes('Search documentation'));
assert.ok(sources.includes('Public visibility'));
assert.ok((await article.locator('#nav-link').textContent()).includes('测试译文'));
assert.equal(await article.locator('#nav-link').getAttribute('href'),'#help');
assert.equal(await article.locator('#empty-search').inputValue(),'');
assert.equal(await article.locator('#label-option').inputValue(),'public');
assert.equal(await article.locator('#label-option option').textContent(),'OPTION_LABEL_SECRET');
assert.ok(sources.includes('FORM_PRIVATE_HEADING'));
assert.ok(sources.includes('Save profile settings'));
assert.ok(sources.includes('TIMEZONE_PRIVATE_ALPHA'));
assert.equal(await article.locator('#timezone').inputValue(),'TIMEZONE_PRIVATE_ALPHA','translation must preserve implicit option value');
assert.equal(await article.locator('#profile-name').inputValue(),'PRIVATE_INPUT_VALUE');
assert.equal(await article.locator('#form textarea').inputValue(),'PRIVATE_TEXTAREA_VALUE');
assert.equal(await article.locator('#timezone option').count(),3);
assert.equal(await article.locator('#settings .evolingua-translation').count(),0,'form layout must not receive prose containers');
await article.screenshot({path:path.join(artifacts,'visible-prose-regression.png'),fullPage:true});
await article.locator('#timezone').selectOption({index:1});
await article.waitForFunction(()=>document.querySelector('#timezone').selectedOptions[0].textContent.startsWith('测试译文'));
assert.equal(await article.locator('#timezone').inputValue(),'TIMEZONE_PRIVATE_BETA');
assert.equal(await article.locator('#timezone option').first().textContent(),'TIMEZONE_PRIVATE_ALPHA');
assert.ok(!(await worker.evaluate(()=>globalThis.__sources)).includes('TIMEZONE_PRIVATE_GAMMA'));
await article.evaluate(()=>{window.__submits=0;document.querySelector('#form').addEventListener('submit',e=>{e.preventDefault();window.__submits++;});});
await article.locator('#form button').click();assert.equal(await article.evaluate(()=>window.__submits),1,'translated button remains functional');
await article.locator('#collapsed summary').click();
await article.waitForFunction(()=>document.querySelector('#detail .evolingua-translation'));
await article.evaluate(()=>{document.querySelector('#delayed').style.display='block';});
await article.locator('#delayed').scrollIntoViewIfNeeded();await article.waitForFunction(()=>document.querySelector('#delayed .evolingua-translation'));
// Content was translated before its scrollable container was moved.
await article.locator('#scroller').scrollIntoViewIfNeeded();await article.locator('#scroller').evaluate(el=>el.scrollTop=el.scrollHeight);
await article.waitForFunction(()=>document.querySelector('#clipped .evolingua-translation'));
// Scrolling alone must not cancel queued content or discard valid replies.
await worker.evaluate(()=>{globalThis.__delay=800;});
await article.locator('#offscreen').evaluate(el=>{el.firstChild.textContent='OFFSCREEN_UPDATED: This reply remains useful after scrolling away.';});
await article.locator('#queued').evaluate(el=>{el.firstChild.textContent='QUEUED_UPDATED: This displayed paragraph should still be sent.';});
await article.locator('#offscreen').scrollIntoViewIfNeeded();
for(let i=0;i<30;i++){if(await worker.evaluate(()=>globalThis.__sources.some(text=>text.includes('OFFSCREEN_UPDATED'))))break;await article.waitForTimeout(30);}
await article.evaluate(()=>scrollTo(0,0));
await article.waitForTimeout(1100);
assert.ok((await worker.evaluate(()=>globalThis.__sources)).some(text=>text.includes('QUEUED_UPDATED')),'scrolling must not cancel the displayed-content queue');
assert.equal(await article.locator('#offscreen .evolingua-translation').count(),1,'valid off-screen response should render');
await worker.evaluate(()=>{globalThis.__delay=0;});
await article.locator('#offscreen').scrollIntoViewIfNeeded();
await article.waitForFunction(()=>document.querySelector('#offscreen .evolingua-translation'));
assert.ok((await worker.evaluate(()=>globalThis.__sources)).some(text=>text.includes('OFFSCREEN_PROSE')));
await worker.evaluate(()=>{globalThis.__delay=0;});
await article.locator('#evolingua-toolbar').getByRole('button',{name:'恢复原文',exact:true}).click();
assert.equal(await article.locator('.evolingua-translation').count(),0);
assert.equal(await article.locator('#settings').evaluate(el=>el.outerHTML.replaceAll(' style=""','')),baselineForm);
assert.equal(await article.locator('#nav-link').textContent(),'Navigation home');
assert.equal(await article.locator('#tiny-label').textContent(),'Bio');
assert.equal(await article.locator('#empty-search').getAttribute('placeholder'),'Search documentation');
assert.equal(await article.locator('#label-option option').getAttribute('label'),'Public visibility');
assert.ok(await article.evaluate(()=>document.documentElement.scrollHeight)<baselineHeight+400);assert.equal(await article.locator('[data-evolingua-hidden]').count(),0);
sources=await worker.evaluate(()=>globalThis.__sources);
assert.ok(sources.every(text=>!/(SECRET|PRIVATE_INPUT|PRIVATE_TEXTAREA|EDITABLE_PRIVATE|TIMEZONE_PRIVATE_GAMMA)/.test(text)),JSON.stringify(sources));
console.log('PASS: scroll-reachable prose, hidden descendants, selected option value preservation, form labels/buttons, clipped areas, expansion and DOM restoration.');
assert.deepEqual(errors,[]);console.log('PASS: real MV3 load; Dashboard save/test/translate; repeated requests bypass old cache; responsive layout; page bilingual DOM preservation; dynamic insertion and text update; original-only toggle; restore and reinject; no page errors.');console.log('Mock API requests:',await worker.evaluate(()=>globalThis.__mockCalls));
}
}catch(error){await fs.mkdir(artifacts,{recursive:true});await fs.writeFile(path.join(artifacts,'browser-test-result.log'),String(error));console.error('FAIL',error);if(context){for(const p of context.pages()){console.error('PAGE',p.url(),await p.locator('body').innerText().catch(()=>''));}await fs.mkdir(artifacts,{recursive:true});await context.pages().at(-1)?.screenshot({path:path.join(artifacts,'failure.png'),fullPage:true}).catch(()=>{});}throw error;}finally{if(context)await Promise.race([context.close(),new Promise(r=>setTimeout(r,5000))]);await new Promise(r=>server.close(r));if(path.dirname(path.resolve(profile))===path.resolve(os.tmpdir())&&path.basename(profile).startsWith('evolingua-test-'))await fs.rm(profile,{recursive:true,force:true});}
