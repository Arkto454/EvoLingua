(() => {
  if (globalThis.__evolinguaSelection) {
    globalThis.__evolinguaSelection.refresh();
    return;
  }

  const excluded = 'input, textarea, select, button, [contenteditable]:not([contenteditable="false"]), [data-evolingua], #evolingua-toolbar';
  const contextBlock = 'p, li, dd, dt, blockquote, td, th, h1, h2, h3, h4, h5, h6';
  const contextLimit = 600;
  const gap = 8;
  const host = document.createElement('div');
  host.dataset.evolingua = 'selection';
  Object.assign(host.style, { display: 'none', position: 'fixed', zIndex: '2147483647' });

  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  style.textContent = `
    [hidden] { display: none !important; }
    button {
      padding: 9px 15px; border: 0; border-radius: 99px;
      background: #0071e3; color: white; cursor: pointer;
      font: 500 13px/1.5 -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif;
    }
    button:focus-visible { outline: 3px solid #0071e3; outline-offset: 3px; }
    button:disabled { opacity: .55; cursor: default; }
    .entry { white-space: nowrap; box-shadow: 0 4px 16px #1d1d1f20; }
    section {
      box-sizing: border-box; width: min(360px, calc(100vw - 16px));
      max-height: min(440px, calc(100vh - 16px)); overflow: auto;
      padding: 20px; border: 1px solid #dedee4; border-radius: 20px;
      background: #fff; color: #1d1d1f; color-scheme: light; box-shadow: 0 12px 40px #1d1d1f20;
      font: 14px/1.8 -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif;
    }
    header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .close { padding: 6px 12px; background: #f5f5f7; color: #515158; }
    h3 { margin: 18px 0 7px; font-size: 11px; font-weight: 400; color: #68686e; }
    p { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
    .translation { border-left: 2px solid #0071e3; padding-left: 12px; }
    .result-action { margin-top: 14px; }
    @media (pointer: coarse) { button { min-height: 44px; } }
  `;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'entry';
  button.textContent = '翻译';
  button.setAttribute('aria-label', '翻译选中文字');

  const card = document.createElement('section');
  card.hidden = true;
  card.setAttribute('aria-label', '划词翻译结果');
  const heading = document.createElement('header');
  const title = document.createElement('strong');
  title.textContent = '划词翻译';
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'close';
  close.textContent = '关闭';
  heading.append(title, close);
  const originalTitle = document.createElement('h3');
  originalTitle.textContent = '原文';
  const original = document.createElement('p');
  original.className = 'original';
  const translationTitle = document.createElement('h3');
  translationTitle.textContent = '译文';
  const translation = document.createElement('p');
  translation.className = 'translation';
  translation.setAttribute('role', 'status');
  const retry = document.createElement('button');
  retry.type = 'button';
  retry.className = 'result-action';
  retry.textContent = '重试';
  retry.hidden = true;
  const mark = document.createElement('button');
  mark.type = 'button';
  mark.className = 'result-action close';
  mark.textContent = '标记不准确';
  mark.hidden = true;
  const feedbackStatus = document.createElement('p');
  feedbackStatus.setAttribute('role', 'status');
  feedbackStatus.hidden = true;
  card.append(heading, originalTitle, original, translationTitle, translation, mark, retry, feedbackStatus);
  shadow.append(style, button, card);
  document.body.append(host);

  let currentSelection = null;
  let activeRequest = null;
  let dismissedSelection = null;

  function elementOf(node) {
    return node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
  }

  function isExcluded(node) {
    const element = elementOf(node);
    return !element || element.isContentEditable || Boolean(element.closest(excluded));
  }

  function sameSelection(first, second) {
    return Boolean(first && second && first.text === second.text &&
      first.range.startContainer === second.range.startContainer &&
      first.range.startOffset === second.range.startOffset &&
      first.range.endContainer === second.range.endContainer &&
      first.range.endOffset === second.range.endOffset);
  }

  function visibleRect(range, width, height) {
    return Array.from(range.getClientRects()).findLast(rect =>
      rect.width > 0 && rect.height > 0 &&
      rect.right > 0 && rect.left < width && rect.bottom > 0 && rect.top < height
    );
  }

  function selectedTextAndPosition(width, height) {
    const selection = document.getSelection();
    if (!selection?.rangeCount || selection.isCollapsed) return null;
    if (isExcluded(selection.anchorNode) || isExcluded(selection.focusNode)) return null;
    const text = selection.toString().trim();
    if (!text) return null;

    const range = selection.getRangeAt(0).cloneRange();
    const rect = visibleRect(range, width, height);
    return rect ? { text, range, rect } : null;
  }

  function nearbyContext({ range, text }) {
    const block = elementOf(range.startContainer)?.closest(contextBlock);
    if (!block || block !== elementOf(range.endContainer)?.closest(contextBlock)) return '';
    if (isExcluded(block) || block.querySelector(excluded + ', ' + contextBlock)) return '';

    const displayed = block.innerText.replace(/\s+/g, ' ').trim();
    const selected = text.replace(/\s+/g, ' ').trim();
    const start = displayed.indexOf(selected);
    if (start < 0 || displayed === selected) return '';
    if (displayed.length <= contextLimit) return displayed;
    if (selected.length >= contextLimit || displayed.indexOf(selected, start + 1) !== -1) return '';

    // 长段落只取选区周围的窗口，另一侧不足时把剩余预算分给这一侧。
    const end = start + selected.length;
    const budget = contextLimit - selected.length;
    const before = Math.min(start, Math.floor(budget / 2));
    const after = Math.min(displayed.length - end, budget - before);
    return displayed.slice(start - Math.min(start, budget - after), end + after).trim();
  }

  function position(rect, width, height) {
    host.style.display = 'block';
    const { width: boxWidth, height: boxHeight } = host.getBoundingClientRect();
    const left = rect.left + (rect.width - boxWidth) / 2;
    const below = rect.bottom + gap;
    const top = below + boxHeight + gap <= height ? below : rect.top - boxHeight - gap;
    host.style.left = Math.max(gap, Math.min(left, width - boxWidth - gap)) + 'px';
    host.style.top = Math.max(gap, Math.min(top, height - boxHeight - gap)) + 'px';
  }

  function refresh() {
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    const selection = selectedTextAndPosition(width, height);
    if (activeRequest) {
      if (!selection || sameSelection(selection, activeRequest.selection)) {
        const rect = visibleRect(activeRequest.selection.range, width, height) ?? activeRequest.selection.rect;
        position(rect, width, height);
        return;
      }
      activeRequest = null;
      card.hidden = true;
    }
    if (!selection) dismissedSelection = null;
    currentSelection = sameSelection(selection, dismissedSelection) ? null : selection;
    if (!currentSelection) {
      host.style.display = 'none';
      return;
    }
    dismissedSelection = null;
    button.hidden = false;
    position(currentSelection.rect, width, height);
  }

  async function translateSelection(selection, context) {
    const request = { selection, context };
    activeRequest = request;
    currentSelection = null;
    original.textContent = selection.text;
    translation.textContent = '翻译中…';
    retry.hidden = true;
    retry.textContent = '重试';
    mark.hidden = true;
    mark.disabled = false;
    feedbackStatus.hidden = true;
    button.hidden = true;
    card.hidden = false;
    position(selection.rect, document.documentElement.clientWidth, document.documentElement.clientHeight);
    try {
      const container = elementOf(selection.range.commonAncestorContainer);
      if (container && Array.from(container.querySelectorAll(excluded)).some(node => selection.range.intersectsNode(node))) {
        throw new Error('请选中不含编辑区或扩展控件的网页文字。');
      }
      const reply = await chrome.runtime.sendMessage({
        type: 'TRANSLATE_SELECTION',
        text: selection.text,
        context
      });
      if (request !== activeRequest) return;
      if (!reply?.ok || typeof reply.translation !== 'string' || !reply.translation.trim()) {
        throw new Error(reply?.error || '未收到译文，请重试。');
      }
      translation.textContent = reply.translation;
      request.feedback = reply.feedback;
      request.translation = reply.translation;
      mark.hidden = !request.feedback;
    } catch (error) {
      if (request !== activeRequest) return;
      translation.textContent = error.message || '划词翻译失败，请重试。';
      retry.hidden = false;
    }
    if (request === activeRequest) refresh();
  }

  function dismiss() {
    dismissedSelection = activeRequest?.selection ?? null;
    activeRequest = null;
    currentSelection = null;
    card.hidden = true;
    host.style.display = 'none';
  }

  // 按钮获得焦点时可能收起浏览器选区，点击使用显示按钮时存下的选区。
  button.addEventListener('pointerdown', event => {
    if (event.button === 0) event.preventDefault();
  });
  button.addEventListener('click', () => {
    const selection = currentSelection;
    if (selection) translateSelection(selection, nearbyContext(selection));
  });
  retry.addEventListener('click', () => {
    const request = activeRequest;
    if (request) translateSelection(request.selection, request.context);
  });
  mark.addEventListener('click', async event => {
    const request = activeRequest;
    if (!event.isTrusted || !request?.feedback) return;
    mark.disabled = true;
    feedbackStatus.hidden = true;
    try {
      const reply = await chrome.runtime.sendMessage({
        type: 'TRANSLATION_MARK_INACCURATE', kind: 'selection', feedback: request.feedback,
        text: request.selection.text, translation: request.translation
      });
      if (request !== activeRequest) return;
      if (!reply?.ok) throw new Error(reply?.error || '反馈保存失败，请重试。');
      mark.hidden = true;
      retry.textContent = '重新翻译';
      retry.hidden = false;
      feedbackStatus.textContent = '已标记不准确';
    } catch (error) {
      if (request !== activeRequest) return;
      mark.disabled = false;
      feedbackStatus.textContent = error.message || '反馈保存失败，请重试。';
    }
    feedbackStatus.hidden = false;
  });
  close.addEventListener('click', dismiss);
  function closeOnEscape(event) {
    if (event.key === 'Escape' && activeRequest) dismiss();
  }
  document.addEventListener('keydown', closeOnEscape);

  let timer;
  function scheduleRefresh() {
    clearTimeout(timer);
    timer = setTimeout(refresh, 90);
  }

  document.addEventListener('selectionchange', scheduleRefresh);
  window.addEventListener('scroll', scheduleRefresh, { capture: true, passive: true });
  window.addEventListener('resize', scheduleRefresh);
  function disable() {
    clearTimeout(timer);
    activeRequest = null;
    document.removeEventListener('selectionchange', scheduleRefresh);
    window.removeEventListener('scroll', scheduleRefresh, true);
    window.removeEventListener('resize', scheduleRefresh);
    document.removeEventListener('keydown', closeOnEscape);
    host.remove();
    delete globalThis.__evolinguaSelection;
  }

  globalThis.__evolinguaSelection = { refresh, disable };
  refresh();
})();
