import { DEFAULTS } from './core.js';

// Only connection settings are persisted. Translation requests are serialized.
let queue = chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
async function settings() {
  const data = await chrome.storage.local.get('settings');
  // Missing fields in older installations keep their original DeepSeek connection.
  return Object.fromEntries(Object.keys(DEFAULTS).map(key => [key, data.settings?.[key] ?? DEFAULTS[key]]));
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
        page_scope: meta.pageScope ?? null
      })
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      throw new Error(typeof data?.detail === 'string' ? data.detail : `本机翻译服务请求失败（HTTP ${response.status}）。`);
    }
    if (typeof data?.translation !== 'string' || !data.translation.trim()) throw new Error('本机服务未返回译文。');
    return { translation: data.translation };
  } catch (error) {
    if (error.name === 'AbortError') throw new Error(`请求超过 ${timeoutMs / 1000} 秒，已取消。请稍后重试。`);
    if (error instanceof TypeError) throw new Error('无法连接本机翻译服务，请先启动 EvoLingua 后端。');
    throw error;
  } finally { clearTimeout(timer); }
}
// 看message.type，决定这条消息该怎么处理
async function dispatch(message, sender) {
  // 先看请求是否来自自己的扩展页面
  const trusted = sender.url?.startsWith(chrome.runtime.getURL(''));//拿到根网址本身
  if (!trusted && message.type !== 'TRANSLATE') throw new Error('该操作仅允许从扩展管理页面发起。');
  if (message.type === 'STATE') return { settings: await settings() }; //拿到当前的设置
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
  if (!['TRANSLATE', 'TEST'].includes(message.type)) throw new Error('未知操作。');
  const text = message.type === 'TEST' ? 'A reliable agent needs clear context.' : String(message.text || '').trim();
  if (!text || text.length > 5000) throw new Error('请输入 1–5000 字符的文本。');
  const context = message.type === 'TEST' ? '' : (message.context ?? '');
  if (typeof context !== 'string' || context.length > 5000) {
    throw new Error('上下文必须是最多 5000 字符的文本。');
  }
  const meta = {
    operation: message.type === 'TEST' ? 'test' : 'translate',
    pageScope: await getPageScope(sender)
  };
  return translate(await settings(), text, context, meta);
}
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const work = queue.then(() => dispatch(message, sender), () => dispatch(message, sender));
  queue = work.catch(() => {});
  work.then(data => reply({ ok: true, ...data }), error => reply({ ok: false, error: error.message }));
  return true;
});
