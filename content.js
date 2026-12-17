// 这个文件主要负责：读取网页文字、发送翻译请求、把译文显示回网页。
((createToolbar) => {
  if (globalThis.__evolingua) return;
  let toolbar;
  let notified = false;
  function setFloatingBall(enabled) {
    if (enabled) toolbar ??= createToolbar();
    else if (toolbar?.disposeIfIdle()) toolbar = undefined;
  }
  globalThis.__evolingua = { start() { (toolbar ??= createToolbar()).start(); } };
  chrome.runtime.onMessage.addListener(message => {
    if (message?.type !== 'FLOATING_BALL_CHANGED') return;
    notified = true;
    setFloatingBall(message.enabled);
  });
  chrome.runtime.sendMessage({ type: 'FLOATING_BALL_GET' }).then(reply => {
    if (!notified && reply?.ok) setFloatingBall(reply.enabled);
  }).catch(() => {});
})(function createToolbar() {

  const CANDIDATES = 'p,h1,h2,h3,h4,h5,h6,li,blockquote,td,th,figcaption,dt,dd,div';
  const BLOCKS = 'p,h1,h2,h3,h4,h5,h6,li,blockquote,td,th,div,section,article,ul,ol,dl,table';
  const NON_CONTENT = [
    '[data-evolingua]', '#evolingua-toolbar', 'script', 'style', 'noscript', 'template',
    'iframe', 'svg', 'math', 'canvas', 'pre', 'code', 'form', 'fieldset', 'label',
    'input', 'textarea', 'select', 'option', 'optgroup', 'datalist', 'button',
    'nav', 'header', 'footer', 'aside', '[hidden]', '[inert]', '[aria-hidden="true"]',
    '[translate="no"]', '.notranslate', '[contenteditable]:not([contenteditable="false"])',
    '[role="navigation"]', '[role="menu"]', '[role="menubar"]', '[role="menuitem"]',
    '[role="listbox"]', '[role="option"]', '[role="combobox"]', '[role="textbox"]',
    '[role="tooltip"]', '[role="dialog"]', '[role="alertdialog"]', '[role="tablist"]',
    '[role="button"]', '[role="switch"]', '[role="checkbox"]', '[role="slider"]'
  ].join(',');
  const CONTROLS = 'form,fieldset,label,input,textarea,select,option,optgroup,datalist,button,[contenteditable]:not([contenteditable="false"]),[role="listbox"],[role="combobox"],[role="button"],[role="checkbox"]';
  // UI text is translated in place; editable values and hidden option lists are never read.
  const UI_NON_CONTENT = '[data-evolingua],#evolingua-toolbar,script,style,noscript,template,iframe,svg,math,canvas,pre,code,[hidden],[inert],[aria-hidden="true"],[translate="no"],.notranslate,[contenteditable]:not([contenteditable="false"])';
  const uiEntries = new Map();
  let uiPending = [];
  const host = document.createElement('div');
  host.id = 'evolingua-toolbar';
  host.dataset.evolingua = 'toolbar';
  const shadow = host.attachShadow({ mode: 'open' });
  shadow.innerHTML = `<style>
    :host{all:initial;color-scheme:light}*{box-sizing:border-box}
    aside{position:fixed;z-index:2147483647;right:22px;bottom:84px;width:330px;max-width:calc(100vw - 24px);max-height:calc(100dvh - 108px);overflow:auto;background:#f5f5f7;color:#1d1d1f;border:1px solid #dedee4;border-radius:20px;padding:19px 20px;box-shadow:0 12px 40px #1d1d1f18;font:13px/1.7 -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif}
    header{display:flex;justify-content:space-between;gap:12px;align-items:center;font-weight:600;font-size:15px}
    small{display:block;color:#68686e;font-size:11px;font-weight:400;margin-top:1px}button{font:inherit;cursor:pointer;border:0;border-radius:99px;background:#fff;color:#1d1d1f;padding:8px 14px;margin:5px 5px 0 0;min-height:36px}
    button:hover{background:#e5e5ea}button:focus-visible{outline:3px solid #0071e3;outline-offset:3px}p{margin:13px 0 10px;color:#68686e;font-size:12px;overflow-wrap:anywhere}
    #close{margin:0;padding:2px;min-height:30px;width:30px;border-radius:50%;background:transparent;color:#68686e;font-size:22px;font-weight:400;line-height:1}
    #toggle{background:#0071e3;color:#fff}#toggle:hover{background:#0067ce}
    #launcher{position:fixed;z-index:2147483647;right:22px;bottom:22px;width:48px;height:48px;margin:0;padding:0;border-radius:50%;border:0;background:#0071e3;color:#fff;box-shadow:0 5px 20px #1d1d1f26;font:500 19px system-ui;touch-action:none;cursor:grab;user-select:none}
    #launcher:active{cursor:grabbing}[hidden]{display:none!important}
    @media(pointer:coarse){button{min-height:44px}#close{min-height:44px;width:44px}}
  </style><aside hidden aria-label="EvoLingua 阅读控制"><header><span>EvoLingua <small>双语阅读</small></span><button id="close" type="button" aria-label="收起翻译面板">×</button></header><p id="status" role="status">正在查找页面内容…</p><button id="pause" type="button">暂停</button><button id="retry" type="button" hidden>重试失败</button><button id="toggle" type="button">仅译文</button><button id="restore" type="button">恢复原文</button></aside><button id="launcher" type="button" aria-label="开始整页翻译" aria-expanded="false" title="点击开始整页翻译，拖动调整位置">译</button>`;
  document.documentElement.append(host);
  const $ = selector => shadow.querySelector(selector);
  const sheet = document.createElement('style');
  sheet.dataset.evolingua = 'style';
  // Layout properties are fixed so host-page flex/grid rules cannot stretch the translation.
  sheet.textContent = '[data-evolingua="translation"]{display:block!important;position:static!important;float:none!important;clear:both!important;width:auto!important;min-width:0!important;max-width:100%!important;height:auto!important;min-height:0!important;max-height:none!important;flex:0 0 auto!important;grid-area:auto!important;margin:8px 0 12px!important;padding:5px 0 5px 12px!important;border:0!important;border-left:2px solid #0071e3!important;color:inherit!important;background:transparent!important;white-space:pre-wrap!important;overflow-wrap:anywhere!important;writing-mode:horizontal-tb!important;font:inherit!important;line-height:1.75!important;text-align:start!important}[data-evolingua-hidden="true"]{display:none!important}';
  let session;
  let paused = false, only = false, running = false;
  let consecutiveErrors = 0, scanTimer;
  const entries = new Map();
  const failedProse = new Map();
  const failedUi = new Map();
  const observed = new Set();
  let pending = [];

  function hiddenByPage(element, ui = false) {
    for (let current = element; current; current = current.parentElement) {
      if (current.matches(ui ? UI_NON_CONTENT : NON_CONTENT)) return true;
      if (current.matches('details:not([open])')) {
        const summary = [...current.children].find(child => child.tagName === 'SUMMARY');
        if (!summary?.contains(element)) return true;
      }
      const css = getComputedStyle(current);
      const ownHidden = current.dataset.evolinguaHidden === 'true';
      if ((!ownHidden && css.display === 'none') || css.contentVisibility === 'hidden' ||
          css.visibility === 'hidden' || css.visibility === 'collapse' || Number(css.opacity) === 0) return true;
    }
    return false;
  }

  function intersect(a, b, x = true, y = true) {
    return { left: x ? Math.max(a.left, b.left) : a.left,
      right: x ? Math.min(a.right, b.right) : a.right,
      top: y ? Math.max(a.top, b.top) : a.top,
      bottom: y ? Math.min(a.bottom, b.bottom) : a.bottom };
  }

  function clippedRect(rect, element, viewport) {
    let result = { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    if (viewport) result = intersect(result, { left: 0, top: 0, right: innerWidth, bottom: innerHeight });
    for (let parent = element; parent; parent = parent.parentElement) {
      const css = getComputedStyle(parent);
      const clipX = /hidden|clip|scroll|auto/.test(css.overflowX);
      const clipY = /hidden|clip|scroll|auto/.test(css.overflowY);
      if (clipX || clipY) result = intersect(result, parent.getBoundingClientRect(), clipX, clipY);
    }
    return result;
  }
  const hasArea = rect => rect.right - rect.left > 1 && rect.bottom - rect.top > 1;

  // Scrollable ancestors can expose their content; fixed clipping cannot.
  function reachableRect(rect, element) {
    let result = { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    for (let parent = element; parent; parent = parent.parentElement) {
      const css = getComputedStyle(parent);
      // Root rectangles already include document scrolling; do not subtract it twice.
      if (parent === document.scrollingElement) {
        const clipX = /hidden|clip/.test(css.overflowX);
        const clipY = /hidden|clip/.test(css.overflowY);
        return intersect(result, {
          left: clipX ? 0 : -scrollX,
          right: clipX ? innerWidth : -scrollX + Math.max(parent.scrollWidth, innerWidth),
          top: clipY ? 0 : -scrollY,
          bottom: clipY ? innerHeight : -scrollY + Math.max(parent.scrollHeight, innerHeight)
        });
      }
      const bounds = parent.getBoundingClientRect();
      const box = { left: bounds.left + parent.clientLeft, top: bounds.top + parent.clientTop };
      box.right = box.left + parent.clientWidth;
      box.bottom = box.top + parent.clientHeight;
      for (const [axis, start, end, offset, extent, size] of [
        ['X', 'left', 'right', 'scrollLeft', 'scrollWidth', 'clientWidth'],
        ['Y', 'top', 'bottom', 'scrollTop', 'scrollHeight', 'clientHeight']
      ]) {
        const overflow = css['overflow' + axis];
        if (/auto|scroll/.test(overflow) && parent[extent] > parent[size]) {
          const contentStart = box[start] - parent[offset];
          result[start] = Math.max(result[start], contentStart);
          result[end] = Math.min(result[end], contentStart + parent[extent]);
          if (!hasArea(result)) return result;
          // Any surviving part can be scrolled into this ancestor's window.
          result[start] = box[start]; result[end] = box[end];
        } else if (/hidden|clip|auto|scroll/.test(overflow)) {
          result[start] = Math.max(result[start], box[start]);
          result[end] = Math.min(result[end], box[end]);
        }
      }
      if (!hasArea(result)) return result;
      if (css.position === 'fixed') {
        return intersect(result, { left: 0, top: 0, right: innerWidth, bottom: innerHeight });
      }
    }
    // Normal document scrolling exposes content below/right of the viewport.
    const scrolling = document.scrollingElement;
    return intersect(result, { left: -scrollX, top: -scrollY,
      right: -scrollX + Math.max(scrolling.scrollWidth, innerWidth),
      bottom: -scrollY + Math.max(scrolling.scrollHeight, innerHeight) });
  }

  function isDisplayed(element, ui = false) {
    if (!element.isConnected || hiddenByPage(element, ui)) return false;
    return [...element.getClientRects()].some(rect => hasArea(reachableRect(rect, element)));
  }

  function onScreen(element, ui = false) {
    if (!element.isConnected || document.hidden || hiddenByPage(element, ui)) return false;
    return [...element.getClientRects()].some(rect => {
      const visible = clippedRect(rect, element, true);
      if (!hasArea(visible)) return false;
      // A rectangle behind an overlay is not visible prose. Sample several points.
      for (const fraction of [0.2, 0.5, 0.8]) {
        const x = visible.left + (visible.right - visible.left) * fraction;
        const y = visible.top + (visible.bottom - visible.top) * fraction;
        const top = document.elementFromPoint(x, y);
        if (top && (top === element || element.contains(top))) return true;
      }
      return false;
    });
  }

  function sourceText(element) {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    const parts = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const parent = node.parentElement;
      if (!node.nodeValue.trim()) { parts.push(' '); continue; }
      if (!parent || hiddenByPage(parent)) continue;
      // Own source wrappers are hidden only in translation-only mode, not by the page.
      if (!parent.closest('[data-evolingua-hidden="true"]')) {
        const range = document.createRange();
        range.selectNodeContents(node);
        if (![...range.getClientRects()].some(rect => hasArea(reachableRect(rect, parent)))) continue;
      }
      parts.push(node.nodeValue);
    }
    return parts.join('').replace(/\s+/g, ' ').trim();
  }

  function buildProseContext(element) {
    const headings = 'h1,h2,h3,h4,h5,h6';
    if (element.matches(headings)) return '';

    const regions = 'section,article,main';
    const region = element.closest(regions) || document.body;
    let heading = null;
    for (const candidate of region.querySelectorAll(headings)) {
      if (candidate.closest('[data-evolingua],#evolingua-toolbar')) continue;
      const candidateRegion = candidate.closest(regions) || document.body;
      if (candidateRegion !== region) continue;
      const position = candidate.compareDocumentPosition(element);
      if (position & Node.DOCUMENT_POSITION_FOLLOWING) heading = candidate;
    }

    let context = '';
    // Keep the structural boundary even when the heading is hidden.
    if (heading && isDisplayed(heading) && !heading.querySelector(CONTROLS)) {
      context = sourceText(heading).slice(0, 600);
    }
    const remaining = 600 - context.length - (context ? 1 : 0);
    if (remaining <= 0) return context;

    let previousText = '';
    for (const candidate of region.querySelectorAll(CANDIDATES)) {
      if (candidate === element || candidate.contains(element) || element.contains(candidate) ||
          candidate.matches(headings)) continue;
      const candidateRegion = candidate.closest(regions) || document.body;
      if (candidateRegion !== region) continue;
      if (!(candidate.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      if (heading && !(heading.compareDocumentPosition(candidate) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      if (!isProseBlock(candidate) || !isDisplayed(candidate)) continue;
      const text = sourceText(candidate);
      if (text) previousText = text;
    }

    // The end of the preceding paragraph is closest to the current paragraph.
    const previous = previousText.slice(-remaining);
    return context && previous ? context + '\n' + previous : context || previous;
  }

  function isProseBlock(element) {
    for (const record of uiEntries.values()) if (element.contains(record.target)) return false;
    if (hiddenByPage(element) || element.querySelector(CONTROLS)) return false;
    if (element.querySelector(BLOCKS)) return false;
    // Only insert into ordinary prose blocks. Never coerce flex/grid/contents containers.
    return ['block', 'list-item', 'table-cell', 'flow-root'].includes(getComputedStyle(element).display);
  }

  function eligible(element) {
    if (!isProseBlock(element)) return false;
    const text = sourceText(element);
    return text.length >= 12 && text.length <= 4500 && /[a-zA-Z]{3}/.test(text);
  }


  function uiTask(target, owner, attribute = '') {
    return { target, owner, attribute,
      read: () => attribute ? target.getAttribute(attribute) : target.nodeType === Node.TEXT_NODE ? target.nodeValue : target.textContent,
      write: value => { if (attribute) target.setAttribute(attribute, value); else if (target.nodeType === Node.TEXT_NODE) target.nodeValue = value; else target.textContent = value; }
    };
  }
  function validUi(task) {
    if (!task.target.isConnected || !isDisplayed(task.owner, true)) return false;
    if (task.target instanceof HTMLOptionElement) return task.owner.selectedOptions[0] === task.target;
    if (task.attribute === 'placeholder') return !task.owner.value;
    const range = document.createRange();
    range.selectNodeContents(task.target);
    return [...range.getClientRects()].some(rect => hasArea(reachableRect(rect, task.owner)));
  }
  function restoreUi(record) {
    if (record.read() === record.translation) record.write(record.original);
    if (record.addedValue && record.target.getAttribute('value') === record.originalValue) record.target.removeAttribute('value');
    uiEntries.delete(record.target);
  }
  function scanUi(proseHosts) {
    uiPending = [];
    for (const [target, record] of failedUi) {
      if (record.pageUrl !== location.href || !validUi(record.task) ||
          record.task.read() !== record.original) failedUi.delete(target);
    }
    for (const record of uiEntries.values()) {
      if (!record.target.isConnected || record.read() !== record.translation ||
          (record.target instanceof HTMLOptionElement && record.owner.selectedOptions[0] !== record.target)) restoreUi(record);
    }
    const add = task => {
      const text = (task.read() || '').trim();
      if (!uiEntries.has(task.target) && !failedUi.has(task.target) && text.length > 0 && text.length <= 4500 && /[a-zA-Z]/.test(text) && validUi(task)) uiPending.push(task);
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const target = walker.currentNode, owner = target.parentElement;
      if (!owner || owner.closest('input,textarea,select,option,optgroup,datalist') || hiddenByPage(owner, true)) continue;
      let covered = false;
      for (let ancestor = owner; ancestor; ancestor = ancestor.parentElement) {
        if (entries.has(ancestor) || proseHosts.has(ancestor)) { covered = true; break; }
      }
      if (!covered) add(uiTask(target, owner));
    }
    for (const select of document.querySelectorAll('select:not([multiple])')) {
      if (select.size > 1) continue;
      const option = select.selectedOptions[0];
      if (option) add(uiTask(option, select, option.hasAttribute('label') ? 'label' : ''));
    }
    for (const input of document.querySelectorAll('input[placeholder],textarea[placeholder]')) {
      if (!input.value) add(uiTask(input, input, 'placeholder'));
    }
  }
  async function translateUi(task, activeSession) {
    if (uiEntries.has(task.target) || failedUi.has(task.target) || !validUi(task)) return;
    const original = task.read();
    const result = await chrome.runtime.sendMessage({ type: 'TRANSLATE', text: original.trim() });
    if (session !== activeSession) return;
    if (!result?.ok) {
      throw Object.assign(new Error(result?.error || '翻译请求失败'), { status: result?.status });
    }
    if (!validUi(task) || task.read() !== original) return;
    const record = { ...task, original, translation: original.match(/^\s*/)[0] + result.translation + original.match(/\s*$/)[0] };
    // For options without a value attribute, text is also the submitted value: preserve it.
    if (task.target instanceof HTMLOptionElement && !task.target.hasAttribute('value')) {
      record.addedValue = true; record.originalValue = task.target.value;
      task.target.setAttribute('value', record.originalValue);
    }
    uiEntries.set(task.target, record);
    task.write(record.translation);
    consecutiveErrors = 0; progress();
  }

  function progress(message) {
    const failures = failedProse.size + failedUi.size;
    const changed = failures && (paused || !running) &&
      [...failedProse.values(), ...failedUi.values()].find(record => record.changed)?.changed;
    const waiting = document.hidden ? '等待回到页面后继续' : '等待继续处理';
    const state = paused ? '已暂停' : running ? '翻译中' : pending.length || uiPending.length
      ? waiting : failures ? '部分内容翻译失败，点击“重试失败”'
      : '当前已展示内容处理完成（展开或加载后继续）';
    $('#status').textContent = message || (changed && changed + ' 点击“重试失败”。') ||
      ('已翻译 ' + (entries.size + uiEntries.size) + ' 处' +
      (failures ? ' · 失败 ' + failures + ' 段' : '') +
      ' · ' + state);
    $('#pause').textContent = paused ? '继续' : '暂停';
    $('#retry').hidden = failures === 0;
  }

  function reveal(record) {
    for (const node of record.hidden) node.removeAttribute('data-evolingua-hidden');
    for (const wrapper of record.wrappers) if (wrapper.parentNode) wrapper.replaceWith(...wrapper.childNodes);
    record.hidden = []; record.wrappers = [];
  }
  function hideSource(element, record) {
    for (const node of [...element.childNodes]) {
      if (node === record.box) continue;
      if (node.nodeType === Node.TEXT_NODE) {
        if (!node.nodeValue) continue;
        const wrapper = document.createElement('span');
        node.replaceWith(wrapper); wrapper.append(node);
        wrapper.dataset.evolinguaHidden = 'true';
        record.hidden.push(wrapper); record.wrappers.push(wrapper);
      } else if (node.nodeType === Node.ELEMENT_NODE && !hiddenByPage(node)) {
        node.dataset.evolinguaHidden = 'true'; record.hidden.push(node);
      }
    }
  }
  function forget(element, record) {
    reveal(record); record.box.remove(); entries.delete(element);
  }
  function prosePageUrl() {
    return location.href.split('#', 1)[0];
  }
  function addFeedback(element, record, translation, feedback) {
    const controls = record.box.attachShadow({ mode: 'open' });
    controls.innerHTML = `<style>
      button{margin-inline-start:.75em;padding:1px 5px;font:12px/1.5 system-ui;color:inherit;background:transparent;border:1px solid currentColor;border-radius:4px;cursor:pointer}
      button:focus-visible{outline:2px solid #0071e3;outline-offset:2px}
      button:disabled{opacity:.55;cursor:default}span{margin-inline-start:.5em;font:12px/1.5 system-ui}
    </style><slot></slot><button type="button">标记不准确</button><span role="status" hidden></span>`;
    const button = controls.querySelector('button');
    const status = controls.querySelector('[role="status"]');
    let marked = false;
    button.addEventListener('click', async event => {
      if (!event.isTrusted || !session || prosePageUrl() !== record.pageUrl ||
          entries.get(element) !== record || sourceText(element) !== record.text) return;
      if (marked) {
        forget(element, record);
        schedule();
        return;
      }
      button.disabled = true;
      status.hidden = true;
      try {
        const reply = await chrome.runtime.sendMessage({
          type: 'TRANSLATION_MARK_INACCURATE', kind: 'prose', feedback, text: record.text, translation
        });
        if (!reply?.ok) throw new Error(reply?.error || '反馈保存失败，请重试。');
        marked = true;
        button.textContent = '重译本段';
        status.textContent = '已标记不准确';
      } catch (error) {
        status.textContent = error.message || '反馈保存失败，请重试。';
      } finally {
        status.hidden = false;
        button.disabled = false;
      }
    });
  }
  function render(element, text, { translation, feedback }, pageUrl) {
    const record = { text, pageUrl, hidden: [], wrappers: [], box: document.createElement('span') };
    record.box.dataset.evolingua = 'translation';
    record.box.className = 'evolingua-translation';
    record.box.textContent = translation;
    if (feedback) addFeedback(element, record, translation, feedback);
    element.append(record.box); entries.set(element, record);
    if (only) hideSource(element, record);
  }

  function schedule() {
    if (!session) return;
    clearTimeout(scanTimer); scanTimer = setTimeout(scan, 120);
  }
  const viewportObserver = new IntersectionObserver(schedule, { rootMargin: '0px', threshold: 0 });
  function scan() {
    if (!session) return;
    const pageUrl = prosePageUrl();
    for (const element of observed) if (!element.isConnected) {
      viewportObserver.unobserve(element); observed.delete(element);
    }
    for (const [element, record] of entries) {
      if (!element.isConnected) { forget(element, record); continue; }
      if (record.pageUrl !== pageUrl || sourceText(element) !== record.text) {
        forget(element, record); continue;
      }
      if (record.box.parentNode !== element) {
        reveal(record); element.append(record.box);
        if (only) hideSource(element, record);
      }
    }
    for (const [element, record] of failedProse) {
      if (record.pageUrl !== pageUrl || !isDisplayed(element) || !eligible(element) ||
          sourceText(element) !== record.text || buildProseContext(element) !== record.context) failedProse.delete(element);
    }
    pending = [];
    const proseHosts = new Set();
    for (const element of document.querySelectorAll(CANDIDATES)) {
      if (element.closest('[data-evolingua],#evolingua-toolbar')) continue;
      if (!observed.has(element)) { observed.add(element); viewportObserver.observe(element); }
      if (isDisplayed(element) && eligible(element) && !entries.has(element)) {
        // Failed prose still owns its text; do not let UI translation bypass retry.
        proseHosts.add(element);
        if (!failedProse.has(element)) pending.push(element);
      }
    }
    const visible = new Set(pending.filter(element => onScreen(element)));
    pending.sort((a, b) => Number(visible.has(b)) - Number(visible.has(a)) ||
      a.getBoundingClientRect().top - b.getBoundingClientRect().top);
    scanUi(proseHosts);
    run();
  }

  async function run() {
    if (running || paused || !session || document.hidden) return;
    const activeSession = session;
    running = true; progress();
    while (session === activeSession && (pending.length || uiPending.length) && !paused && !document.hidden) {
      if (!pending.length) {
        const task = uiPending.shift();
        const original = task.read(), pageUrl = location.href;
        try { await translateUi(task, activeSession); }
        catch (error) {
          if (session !== activeSession) return;
          if (location.href !== pageUrl || !validUi(task) || task.read() !== original) { schedule(); continue; }
          failedUi.set(task.target, { task, original, pageUrl, changed: error.status === 409 && error.message });
          consecutiveErrors++;
          if (consecutiveErrors >= 2 || /Key|余额|配置/.test(error.message)) paused = true;
          progress(error.message + (paused ? ' 点击继续可重试。' : ''));
        }
        continue;
      }
      const element = pending.shift();
      // Recheck display state; scrolling alone does not invalidate the queue.
      if (!isDisplayed(element) || !eligible(element) || entries.has(element) || failedProse.has(element)) continue;
      const pageUrl = prosePageUrl();
      const text = sourceText(element);
      const context = buildProseContext(element);
      try {
        const result = await chrome.runtime.sendMessage({ type: 'TRANSLATE', text, context, prose: true });
        if (!result?.ok) {
          throw Object.assign(new Error(result?.error || '扩展连接中断，请重新加载扩展并刷新网页。'),
            { status: result?.status });
        }
        if (session !== activeSession) return;
        // Off-screen replies are usable; hidden/folded or changed content is not.
        if (!isDisplayed(element) || !eligible(element)) continue;
        if (prosePageUrl() !== pageUrl || sourceText(element) !== text ||
            buildProseContext(element) !== context) {
          // Re-scan even when only the SPA URL changed, without a DOM mutation.
          schedule();
          continue;
        }
        render(element, text, result, pageUrl);
        consecutiveErrors = 0; progress();
      } catch (error) {
        if (session !== activeSession) return;
        if (prosePageUrl() !== pageUrl || !isDisplayed(element) || !eligible(element) ||
            sourceText(element) !== text || buildProseContext(element) !== context) { schedule(); continue; }
        failedProse.set(element, { text, context, pageUrl, changed: error.status === 409 && error.message });
        consecutiveErrors++;
        if (consecutiveErrors >= 2 || /Key|余额|配置/.test(error.message)) paused = true;
        progress(error.message + (paused ? ' 点击继续可重试。' : ''));
      }
    }
    if (session !== activeSession) return;
    running = false;
    if (!paused) progress();
  }

  function owned(node) {
    const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    return !!element?.closest('[data-evolingua],#evolingua-toolbar');
  }
  const mutations = new MutationObserver(records => {
    if (records.some(record => !owned(record.target) &&
      (record.type !== 'childList' || [...record.addedNodes, ...record.removedNodes].some(node => !owned(node)) ||
       (entries.has(record.target) && entries.get(record.target).box.parentNode !== record.target)))) schedule();
  });
  function retryFailures() {
    failedProse.clear(); failedUi.clear(); consecutiveErrors = 0;
    paused = false; clearTimeout(scanTimer); scan(); progress();
  }
  $('#retry').onclick = retryFailures;
  $('#pause').onclick = () => { if (paused) retryFailures(); else { paused = true; progress(); } };
  $('#toggle').onclick = () => {
    only = !only;
    for (const [element, record] of entries) only ? hideSource(element, record) : reveal(record);
    $('#toggle').textContent = only ? '双语对照' : '仅译文';
  };
  const panel = shadow.querySelector('aside');
  const launcher = $('#launcher');
  function setPanel(open) {
    panel.hidden = !open;
    launcher.setAttribute('aria-expanded', String(open));
  }
  function positionBall(left, top) {
    const x = Math.max(8, Math.min(innerWidth - 56, left));
    const y = Math.max(8, Math.min(innerHeight - 56, top));
    launcher.style.right = 'auto'; launcher.style.bottom = 'auto';
    launcher.style.left = x + 'px'; launcher.style.top = y + 'px';
    panel.style.right = 'auto'; panel.style.bottom = 'auto';
    panel.style.left = Math.max(8, Math.min(innerWidth - panel.offsetWidth - 8, x + 48 - panel.offsetWidth)) + 'px';
    panel.style.top = Math.max(8, Math.min(innerHeight - panel.offsetHeight - 8, y - panel.offsetHeight - 12)) + 'px';
  }
  let drag = null, wasDragged = false;
  launcher.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    const rect = launcher.getBoundingClientRect();
    drag = { x: event.clientX, y: event.clientY, left: rect.left, top: rect.top };
    wasDragged = false; launcher.setPointerCapture(event.pointerId);
  });
  launcher.addEventListener('pointermove', event => {
    if (!drag) return;
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (Math.hypot(dx, dy) > 4) wasDragged = true;
    if (wasDragged) positionBall(drag.left + dx, drag.top + dy);
  });
  launcher.addEventListener('pointerup', () => { drag = null; });
  launcher.addEventListener('pointercancel', () => { drag = null; wasDragged = true; });
  launcher.addEventListener('click', event => {
    if (!event.isTrusted) return;
    if (wasDragged) { wasDragged = false; return; }
    if (!session) { start(); return; }
    setPanel(panel.hidden);
    if (launcher.style.left) { const rect = launcher.getBoundingClientRect(); positionBall(rect.left, rect.top); }
  });
  function keepBallInBounds() {
    if (launcher.style.left) { const rect = launcher.getBoundingClientRect(); positionBall(rect.left, rect.top); }
  }
  window.addEventListener('resize', keepBallInBounds);
  $('#close').onclick = () => { setPanel(false); };
  $('#restore').onclick = () => {
    session = null;
    running = paused = only = false;
    consecutiveErrors = 0;
    clearTimeout(scanTimer); mutations.disconnect(); viewportObserver.disconnect();
    document.removeEventListener('scroll', schedule, true);
    document.removeEventListener('toggle', schedule, true);
    document.removeEventListener('change', schedule, true);
    document.removeEventListener('input', schedule, true);
    document.removeEventListener('visibilitychange', schedule);
    window.removeEventListener('resize', schedule);
    window.navigation?.removeEventListener('currententrychange', schedule);
    for (const [element, record] of entries) forget(element, record);
    for (const record of uiEntries.values()) restoreUi(record);
    observed.clear(); failedProse.clear(); failedUi.clear(); pending = []; uiPending = [];
    sheet.remove();
    $('#toggle').textContent = '仅译文';
    launcher.setAttribute('aria-label', '开始整页翻译');
    launcher.title = '点击开始整页翻译，拖动调整位置';
    setPanel(false);
  };
  function start() {
    setPanel(true); keepBallInBounds();
    if (session) { schedule(); return; }
    session = {};
    launcher.setAttribute('aria-label', '展开或收起翻译面板');
    launcher.title = '点击展开或收起，拖动调整位置';
    document.documentElement.append(sheet);
    mutations.observe(document.body, { subtree: true, childList: true, characterData: true,
      attributes: true, attributeFilter: ['hidden', 'open', 'class', 'style', 'aria-hidden', 'aria-expanded'] });
    document.addEventListener('scroll', schedule, { passive: true, capture: true });
    document.addEventListener('toggle', schedule, true);
    document.addEventListener('change', schedule, true);
    document.addEventListener('input', schedule, true);
    document.addEventListener('visibilitychange', schedule);
    window.addEventListener('resize', schedule);
    window.navigation?.addEventListener('currententrychange', schedule);
    scan();
  }
  return {
    start,
    disposeIfIdle() {
      if (session) return false;
      window.removeEventListener('resize', keepBallInBounds);
      host.remove();
      return true;
    }
  };
});
