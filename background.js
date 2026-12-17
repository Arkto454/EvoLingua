import { DEFAULTS } from './core.js';

// Only connection settings are persisted. Translation requests are serialized.
let queue = chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
let managementQueue = queue;
const cacheRequests = new Map([
  ['CACHE_GET_SETTINGS', { method: 'GET', path: '/cache/settings' }],
  ['CACHE_SET_ENABLED', { method: 'PUT', path: '/cache/settings', field: 'enabled' }],
  ['CACHE_CLEAR', { method: 'DELETE', path: '/cache' }],
  ['CACHE_LIST_ENTRIES', { method: 'POST', path: '/cache/entries/query', field: 'page' }],
  ['CACHE_GET_ENTRY', { method: 'POST', path: '/cache/entries/detail', field: 'id' }],
  ['CACHE_MARK_INACCURATE', { method: 'POST', path: '/cache/entries/inaccurate' }]
]);
const preferenceMethods = new Map([
  ['PREFERENCES_LIST', 'POST'], ['PREFERENCES_CREATE', 'POST'],
  ['PREFERENCES_UPDATE', 'PUT'], ['PREFERENCES_DELETE', 'DELETE']
]);
const learningMethods = new Map([
  ['LEARNING_LIST', 'POST'], ['LEARNING_SET_ENABLED', 'PUT'], ['LEARNING_DELETE', 'DELETE']
]);
const feedbackRequests = new Map([
  ['FEEDBACK_LIST', 'POST'], ['FEEDBACK_DETAIL', 'POST'],
  ['FEEDBACK_REVIEW', 'POST'], ['FEEDBACK_DELETE', 'DELETE']
]);
async function settings() {
  const data = await chrome.storage.local.get('settings');
  // Missing fields in older installations keep their original DeepSeek connection.
  return Object.fromEntries(Object.keys(DEFAULTS).map(key => [key, data.settings?.[key] ?? DEFAULTS[key]]));
}
async function setFloatingBall(enabled) {
  await chrome.storage.local.set({ floatingBallEnabled: enabled });
  const tabs = await chrome.tabs.query({});
  await Promise.allSettled(tabs.filter(tab => tab.id != null && /^https?:\/\//.test(tab.url || '')).map(async tab => {
    try {
      await chrome.tabs.sendMessage(tab.id, { type: 'FLOATING_BALL_CHANGED', enabled }, { frameId: 0 });
    } catch {
      if (enabled) await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['content.js'] });
    }
  }));
  return { enabled };
}
async function getPageScope(sender) {
  if (!sender.tab || sender.frameId !== 0) return null;

  try {
    const tab = await chrome.tabs.get(sender.tab.id);
    const url = new URL(tab.url);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}
async function translate(config, text, context = '', meta = {}) {
  if (config.apiType !== 'ollama' && !config.apiKey) throw new Error('请先在 Dashboard 中保存翻译服务的 API Key。');
  const controller = new AbortController();
  // Match backend/model_provider.py network budgets, plus time for local handling and replies.
  const timeoutMs = (config.apiType === 'ollama' ? 120000 : 25000) + 10000;
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch('http://127.0.0.1:8765/translate', {
      method: 'POST', signal: controller.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        api_type: config.apiType,
        base_url: config.baseUrl,
        api_key: config.apiKey || null,
        model: config.model,
        target: config.target,
        text,
        context,
        operation: meta.operation ?? 'translate',
        page_scope: meta.pageScope ?? null,
        document: meta.document
      })
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(typeof data?.detail === 'string' ? data.detail : `本机翻译服务请求失败（HTTP ${response.status}）。`);
      error.status = response.status;
      throw error;
    }
    if (typeof data?.translation !== 'string' || !data.translation.trim()) throw new Error('本机服务未返回译文。');
    return { translation: data.translation, ...(data.feedback && { feedback: data.feedback }) };
  } catch (error) {
    if (error.name === 'AbortError') throw new Error(`请求超过 ${timeoutMs / 1000} 秒，已取消。请稍后重试。`);
    if (error instanceof TypeError) throw new Error('无法连接本机翻译服务，请先启动 EvoLingua 后端。');
    throw error;
  } finally { clearTimeout(timer); }
}
async function requestManagement(method, path, body, label) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const options = { method, signal: controller.signal, cache: 'no-store', redirect: 'error' };
    if (body !== undefined) {
      options.headers = { 'Content-Type': 'application/json' };
      options.body = JSON.stringify(body);
    }
    const response = await fetch('http://127.0.0.1:8765' + path, options);
    if (response.status === 204) return;
    const data = await response.json().catch(error => {
      // 响应正文也可能等待超时，取消异常需继续交给外层处理。
      if (error.name === 'AbortError') throw error;
      return null;
    });
    if (!response.ok) {
      throw new Error(typeof data?.detail === 'string' ? data.detail : `${label}服务请求失败（HTTP ${response.status}）。`);
    }
    return data;
  } catch (error) {
    if (error.name === 'AbortError') throw new Error(`${label}操作超时，请刷新后再试。`);
    if (error instanceof TypeError) throw new Error(`无法连接本机${label}服务，请先启动 EvoLingua 后端。`);
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

async function requestCache(message) {
  const { method, path, field } = cacheRequests.get(message.type);
  if (method === 'PUT' && typeof message.enabled !== 'boolean') {
    throw new Error('缓存开关必须是布尔值。');
  }
  const marking = message.type === 'CACHE_MARK_INACCURATE';
  let body;
  if (marking) body = { id: message.id, translation: message.translation };
  else if (field) body = { [field]: message[field] };
  const data = await requestManagement(method, path, body, '缓存');
  if (marking) {
    if (data !== undefined) throw new Error('缓存服务未确认移除成功。');
    return {};
  }
  if (method === 'DELETE') {
    if (data !== undefined) throw new Error('缓存服务未确认清空成功。');
    return {};
  }
  if (message.type === 'CACHE_LIST_ENTRIES') {
    if (!Array.isArray(data?.items) || !Number.isInteger(data.total) || data.total < 0 ||
        !Number.isInteger(data.page) || data.page < 1 ||
        !Number.isInteger(data.pages) || data.pages < data.page) {
      throw new Error('缓存服务返回的列表格式无效。');
    }
    return { total: data.total, page: data.page, pages: data.pages, items: data.items };
  }
  if (message.type === 'CACHE_GET_ENTRY') {
    if (typeof data?.translation !== 'string' || !data.translation.trim()) {
      throw new Error('缓存服务未返回译文。');
    }
    return {
      translation: data.translation,
      original_text: typeof data.original_text === 'string' ? data.original_text : null
    };
  }
  if (typeof data?.enabled !== 'boolean') {
    throw new Error('缓存服务返回的状态格式无效。');
  }
  return { enabled: data.enabled };
}

function validPreference(item) {
  return Number.isSafeInteger(item?.id) && item.id > 0 &&
    typeof item.source === 'string' && typeof item.target === 'string' && typeof item.translation === 'string';
}

async function requestPreferences(message) {
  const method = preferenceMethods.get(message.type);
  const listing = message.type === 'PREFERENCES_LIST';
  let path = listing ? '/preferences/query' : '/preferences';
  if (method === 'PUT' || method === 'DELETE') {
    if (!Number.isSafeInteger(message.id) || message.id <= 0) throw new Error('术语编号无效。');
    path += '/' + message.id;
  }
  const { source, target, translation } = message;
  let body;
  if (listing) body = {};
  else if (method !== 'DELETE') body = { source, target, translation };
  const data = await requestManagement(method, path, body, '术语');
  if (method === 'DELETE' && data === undefined) return {};
  if (listing && Array.isArray(data?.items) && data.items.every(validPreference)) {
    return { items: data.items };
  }
  if (!listing && (method === 'POST' || method === 'PUT') && validPreference(data?.item)) {
    return { item: data.item };
  }
  throw new Error('术语服务未返回有效结果，请刷新列表确认。');
}

async function requestLearning(message) {
  const method = learningMethods.get(message.type);
  const label = '自动记忆';
  if (method === 'DELETE') {
    if (!Number.isSafeInteger(message.id) || message.id <= 0) throw new Error('记忆编号无效。');
    const data = await requestManagement(method, '/learning/' + message.id, undefined, label);
    if (data !== undefined) throw new Error('记忆服务未确认删除成功。');
    return {};
  }
  if (method === 'PUT' && typeof message.enabled !== 'boolean') throw new Error('记忆开关无效。');
  const listing = method === 'POST';
  const data = await requestManagement(
    method, listing ? '/learning/query' : '/learning/settings', listing ? {} : { enabled: message.enabled }, label
  );
  if (typeof data?.enabled !== 'boolean' || !Array.isArray(data.items)) {
    throw new Error('记忆服务返回的状态无效，请刷新后重试。');
  }
  return { enabled: data.enabled, items: data.items };
}

// 看message.type，决定这条消息该怎么处理
async function dispatch(message, sender) {
  // 先看请求是否来自自己的扩展页面
  const trusted = sender.url?.startsWith(chrome.runtime.getURL(''));//拿到根网址本身
  const selectionRequest = message.type === 'TRANSLATE_SELECTION';
  const webDocument = sender.tab && sender.frameId === 0 &&
    /^https?:\/\//.test(sender.url || '') && sender.url.length <= 4096;
  if (message.type === 'FLOATING_BALL_GET' && (trusted || webDocument)) {
    const { floatingBallEnabled } = await chrome.storage.local.get('floatingBallEnabled');
    return { enabled: floatingBallEnabled === true };
  }
  if (message.type === 'TRANSLATION_MARK_INACCURATE') {
    if (!webDocument) throw new Error('请从网页译文提交反馈。');
    const data = await requestManagement('POST', '/feedback/inaccurate', {
      id: message.feedback?.id,
      cache_id: message.feedback?.cache_id,
      kind: message.kind,
      page_url: sender.url,
      text: message.text,
      translation: message.translation
    }, '译文反馈');
    if (data !== undefined) throw new Error('本机服务未确认反馈已保存。');
    return {};
  }
  if (!trusted && message.type !== 'TRANSLATE' && !selectionRequest) {
    throw new Error('该操作仅允许从扩展管理页面发起。');
  }
  if (selectionRequest && (!sender.tab || sender.frameId !== 0 || !/^https?:/.test(sender.url || ''))) {
    throw new Error('请从普通网页的划词按钮发起翻译。');
  }
  if (cacheRequests.has(message.type)) return requestCache(message);
  if (preferenceMethods.has(message.type)) return requestPreferences(message);
  if (learningMethods.has(message.type)) return requestLearning(message);
  if (feedbackRequests.has(message.type)) {
    const list = message.type === 'FEEDBACK_LIST';
    const review = message.type === 'FEEDBACK_REVIEW';
    const detail = message.type === 'FEEDBACK_DETAIL';
    const path = list ? '/feedback/query' : '/feedback/' + encodeURIComponent(message.id) +
      (review ? '/reviews' : detail ? '/detail' : '');
    const data = await requestManagement(feedbackRequests.get(message.type), path,
      list ? { page: message.page } : review ? message.review : detail ? {} : undefined, '译文反馈');
    return { data };
  }
  if (message.type === 'STATE') return { settings: await settings() }; //拿到当前的设置
  if (message.type === 'FLOATING_BALL_SET') {
    if (typeof message.enabled !== 'boolean') throw new Error('悬浮球开关状态无效。');
    return setFloatingBall(message.enabled);
  }
  if (message.type === 'SAVE') {
    const value = message.settings;
    const apiType = value?.apiType ?? DEFAULTS.apiType;
    const baseUrl = value?.baseUrl ?? DEFAULTS.baseUrl;
    if (!['openai', 'anthropic', 'gemini', 'ollama'].includes(apiType)) throw new Error('请选择支持的接口类型。');
    if (typeof baseUrl !== 'string' || !baseUrl.trim() || baseUrl.trim().length > 2048) throw new Error('请填写有效的模型服务地址。');
    let serviceUrl;
    try { serviceUrl = new URL(baseUrl.trim()); }
    catch { throw new Error('模型服务地址必须是完整的 HTTP 或 HTTPS URL。'); }
    if (!['http:', 'https:'].includes(serviceUrl.protocol) || serviceUrl.username || serviceUrl.password || serviceUrl.search || serviceUrl.hash) throw new Error('模型服务地址须使用 HTTP 或 HTTPS，且不包含账号、密码、查询参数或片段。');
    if (typeof value?.apiKey !== 'string' || typeof value.model !== 'string' || !value.model.trim() || value.model.trim().length > 100 || !['简体中文', '繁體中文', 'English', '日本語'].includes(value.target)) throw new Error('配置格式无效。');
    await chrome.storage.local.set({ settings: {
      apiType, baseUrl: baseUrl.trim(), apiKey: value.apiKey.trim(),
      model: value.model.trim(), target: value.target
    } });
    return {};
  }
  if (!selectionRequest && !['TRANSLATE', 'TEST'].includes(message.type)) throw new Error('未知操作。');
  if (selectionRequest && typeof message.text !== 'string') throw new Error('选中文本格式无效。');
  const text = message.type === 'TEST' ? 'A reliable agent needs clear context.' : String(message.text || '').trim();
  if (!text || text.length > 5000) throw new Error('请输入 1–5000 字符的文本。');
  const context = message.type === 'TEST' ? '' : (message.context ?? '');
  const contextLimit = selectionRequest ? 600 : 5000;
  if (typeof context !== 'string' || context.length > contextLimit) {
    throw new Error(`上下文必须是最多 ${contextLimit} 字符的文本。`);
  }
  const meta = {
    operation: message.type === 'TEST' ? 'test' : 'translate',
    pageScope: selectionRequest ? null : await getPageScope(sender)
  };
  if (message.type !== 'TEST' && webDocument) {
    meta.document = {
      url: sender.url,
      kind: selectionRequest ? 'selection' : message.prose === true ? 'prose' : 'interface'
    };
  }
  return translate(await settings(), text, context, meta);
}
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const isManagementRequest = cacheRequests.has(message?.type) ||
    preferenceMethods.has(message?.type) || learningMethods.has(message?.type) || feedbackRequests.has(message?.type) ||
    ['TRANSLATION_MARK_INACCURATE', 'FLOATING_BALL_GET', 'FLOATING_BALL_SET'].includes(message?.type);
  const run = () => dispatch(message, sender);
  const work = (isManagementRequest ? managementQueue : queue).then(run, run);
  if (isManagementRequest) {
    managementQueue = work.catch(() => {});
  } else {
    queue = work.catch(() => {});
  }
  work.then(data => reply({ ok: true, ...data }), error => {
    reply({ ok: false, error: error.message, ...(error.status === 409 ? { status: 409 } : {}) });
  });
  return true;
});
