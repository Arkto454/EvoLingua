const $ = selector => document.querySelector(selector);
const settingFields = ['apiType', 'baseUrl', 'apiKey', 'model', 'target'];
const connectionHints = {
  openai: '适用于 OpenAI 兼容服务，包括 DeepSeek。按服务文档填写 Base URL；不要填写完整的 /chat/completions 路径。',
  anthropic: '使用 Claude / Anthropic Messages 接口。填写该服务的 Base URL 和对应模型名称。',
  gemini: '使用 Gemini 原生接口。填写该服务的 Base URL 和对应模型名称。',
  ollama: '使用 Ollama 原生接口。本机地址通常为 http://127.0.0.1:11434，模型名称须已在服务中安装。'
};
let toastTimer;
async function send(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (!result?.ok) throw new Error(result?.error || '扩展后台连接失败');
  return result;
}
function toast(message) {
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('#toast').hidden = true, 5500);
}
async function action(button, task) {
  button.disabled = true;
  try { await task(); } catch (error) { toast(error.message); }
  finally { button.disabled = false; }
}
async function save() {
  const form = $('#settingsForm');
  if (!form.checkValidity()) {
    // 配置表单可能在另一页，先展示再让浏览器聚焦无效字段。
    location.hash = '#connection';
    nav();
    if ($('#connectionAdvanced :invalid')) $('#connectionAdvanced').open = true;
    form.reportValidity();
    throw new Error('请完善模型连接配置。');
  }
  const settings = Object.fromEntries(settingFields.map(key => [key, $('#' + key).value]));
  await send({ type: 'SAVE', settings });
  updateSummary(settings);
  $('#connectionState').textContent = '配置已保存 · 尚未测试';
}
function updateConnectionFields() {
  const apiType = $('#apiType').value;
  $('#connectionHint').textContent = connectionHints[apiType];
  $('#apiKey').required = apiType !== 'ollama';
  $('#apiKey').placeholder = apiType === 'ollama' ? '本机 Ollama 通常不需要 API Key' : '输入当前模型服务的 API Key';
}

// Invalid fields inside a closed disclosure must become visible before native validation focuses them.
$('#settingsForm').addEventListener('invalid', event => {
  if (event.target.closest('#connectionAdvanced')) $('#connectionAdvanced').open = true;
}, true);
$('#apiType').addEventListener('change', () => { $('#connectionAdvanced').open = true; });
$('#target').addEventListener('change', () => { $('#labTarget').value = $('#target').value; });
$('#labTarget').addEventListener('change', () => {
  $('#target').value = $('#labTarget').value;
  $('#target').dispatchEvent(new Event('input', { bubbles: true }));
});
function updateSourceCount() {
  $('#sourceCount').textContent = `${$('#source').value.length.toLocaleString('en-US')} / 5,000`;
}
$('#source').addEventListener('input', updateSourceCount);
updateSourceCount();
$('#copyResult').onclick = async () => {
  if (!$('#result').value) { toast('先翻译一段文字，再复制译文。'); return; }
  try {
    await navigator.clipboard.writeText($('#result').value);
    toast('译文已复制。');
  } catch {
    $('#result').focus();
    $('#result').select();
    toast('译文已选中，请按 Ctrl+C 复制。');
  }
};

const backendButton = $('#startBackend');
const backendStatus = $('#backendStatus');
const backendSetup = $('#backendSetup');
const backendTroubleshooting = $('#backendTroubleshooting');
const extensionIdInput = $('#backendExtensionId');
extensionIdInput.value = chrome.runtime.id;
let backendStarting = false;

$('#copyExtensionId').onclick = async () => {
  const feedback = $('#backendSetupFeedback');
  try {
    await navigator.clipboard.writeText(extensionIdInput.value);
    feedback.textContent = '扩展 ID 已复制，请粘贴到设置窗口。';
  } catch {
    extensionIdInput.focus();
    extensionIdInput.select();
    feedback.textContent = '请按 Ctrl+C 复制已选中的扩展 ID，再粘贴到设置窗口。';
  }
};

async function backendReady() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 700);
  try {
    const response = await fetch('http://127.0.0.1:8765/health', {
      cache: 'no-store', redirect: 'error', signal: controller.signal
    });
    const data = response.ok ? await response.json() : null;
    return data?.service === 'EvoLingua' && data.ready === true;
  } catch {
    return false;
  } finally {
    clearTimeout(timeout);
  }
}

async function refreshBackendStatus() {
  if (backendStarting) return;
  const ready = await backendReady();
  if (backendStarting) return;
  backendStatus.textContent = ready ? '本机后端已连接。' : '本机后端未连接。首次使用请按下方步骤设置，已设置可点击启动。';
  if (ready) backendTroubleshooting.hidden = true;
  else backendSetup.open = true;
}

$('#refreshBackend').onclick = event => action(event.currentTarget, refreshBackendStatus);

backendButton.onclick = async event => {
  if (backendStarting) {
    event.preventDefault();
    return;
  }
  backendStarting = true;
  backendButton.setAttribute('aria-disabled', 'true');
  backendTroubleshooting.hidden = true;
  backendStatus.textContent = '正在启动本机后端…';
  try {
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline) {
      if (await backendReady()) {
        backendStatus.textContent = '本机后端已连接。';
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 400));
    }
    backendStatus.textContent = '本机后端未响应。请检查下方的首次设置步骤或启动排查。';
    backendSetup.open = true;
    backendTroubleshooting.hidden = false;
    backendTroubleshooting.open = true;
  } finally {
    backendStarting = false;
    backendButton.removeAttribute('aria-disabled');
  }
};

$('#apiType').addEventListener('change', updateConnectionFields);
$('#settingsForm').onsubmit = event => {
  event.preventDefault();
  action(event.submitter, async () => { await save(); toast('配置已保存'); });
};
$('#showKey').onclick = () => {
  const input = $('#apiKey');
  input.type = input.type === 'password' ? 'text' : 'password';
  $('#showKey').textContent = input.type === 'password' ? '显示' : '隐藏';
  $('#showKey').setAttribute('aria-pressed', String(input.type === 'text'));
};
for (const key of settingFields) $('#' + key).addEventListener('input', () => {
  $('#connectionState').textContent = '配置已修改 · 尚未测试';
});
$('#test').onclick = event => action(event.currentTarget, async () => {
  await save();
  $('#connectionState').textContent = '测试中…';
  try { await send({ type: 'TEST' }); $('#connectionState').textContent = '连接测试通过'; toast('连接成功，可以开始翻译。'); }
  catch (error) { $('#connectionState').textContent = '连接测试失败'; throw error; }
});
$('#translate').onclick = event => action(event.currentTarget, async () => {
  const button = event.currentTarget;
  try {
    if (!$('#source').value.trim()) throw new Error('请先输入需要翻译的文字。');
    await save();
    button.textContent = '翻译中…';
    button.setAttribute('aria-busy', 'true');
    $('#result').value = '';
    $('#resultSource').textContent = '翻译中…';
    const result = await send({ type: 'TRANSLATE', text: $('#source').value.trim() });
    $('#result').value = result.translation;
    $('#resultSource').textContent = '翻译完成';
  } catch (error) { $('#resultSource').textContent = '翻译失败'; throw error; }
  finally { button.textContent = '开始翻译'; button.removeAttribute('aria-busy'); }
});
function updateSummary(settings) {
  $('#summaryProvider').textContent = $('#apiType option[value="' + settings.apiType + '"]').textContent;
  $('#summaryModel').textContent = settings.model;
  $('#summaryTarget').textContent = settings.target;
}

const cacheState = {
  enabled: null,
  pending: '',
  feedback: ''
};

const cacheList = { page: 1, version: 0 };
const cacheDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });

function resetCacheList(status) {
  $('#cacheEntryCount').textContent = status;
  $('#cacheEntries').replaceChildren();
  $('#cachePaging').hidden = true;
  return ++cacheList.version;
}

function cacheListItem(entry) {
  const item = document.createElement('li');
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  const preview = document.createElement('span');
  preview.textContent = entry.preview + (entry.truncated ? '…' : '');
  const dates = document.createElement('small');
  dates.className = 'cache-entry-dates';
  dates.textContent = `保存于 ${cacheDate.format(entry.created_at * 1000)} · 到期于 ${cacheDate.format(entry.expires_at * 1000)}`;
  const body = document.createElement('div');
  body.className = 'cache-entry-detail';
  summary.append(preview, dates);
  details.append(summary, body);
  item.append(details);

  let loading = false;
  let loaded = false;
  details.addEventListener('toggle', async () => {
    if (!details.open || loading || loaded) return;
    loading = true;
    body.textContent = '正在读取原文和译文…';
    try {
      const result = await send({ type: 'CACHE_GET_ENTRY', id: entry.id });
      if (!details.isConnected) return;

      const originalTitle = document.createElement('h3');
      originalTitle.textContent = '原文';
      const original = document.createElement('p');
      original.className = 'cache-entry-original';
      original.textContent = result.original_text ?? '原文尚未保存。';
      const translationTitle = document.createElement('h3');
      translationTitle.textContent = '译文';
      const translation = document.createElement('p');
      translation.className = 'cache-entry-translation';
      translation.textContent = result.translation;
      const actions = document.createElement('div');
      actions.className = 'actions';
      const mark = document.createElement('button');
      mark.type = 'button';
      mark.className = 'secondary';
      mark.textContent = '标记不准确';
      mark.title = '移除这条译文的缓存，下次翻译时重新请求模型';
      mark.onclick = () => action(mark, () => runCacheAction({
        type: 'CACHE_MARK_INACCURATE',
        id: entry.id,
        translation: result.translation
      }, '正在移除这条译文缓存…'));
      actions.append(mark);
      body.replaceChildren(originalTitle, original, translationTitle, translation, actions);
      loaded = true;
    } catch (error) {
      if (details.isConnected) body.textContent = error.message;
    } finally {
      loading = false;
    }
  });
  return item;
}

async function loadCacheList(page) {
  const version = resetCacheList('正在读取缓存列表…');
  try {
    const result = await send({ type: 'CACHE_LIST_ENTRIES', page });
    if (version !== cacheList.version) return;

    $('#cacheEntries').replaceChildren(...result.items.map(cacheListItem));
    cacheList.page = result.page;
    $('#cacheEntryCount').textContent = `有效缓存 ${result.total} 条`;
    $('#cachePaging').hidden = result.pages === 1;
    $('#cachePageNumber').textContent = `第 ${result.page} 页，共 ${result.pages} 页`;
    $('#previousCachePage').disabled = result.page === 1;
    $('#nextCachePage').disabled = result.page === result.pages;
  } catch (error) {
    if (version === cacheList.version) resetCacheList(`无法读取缓存列表。${error.message}`);
  }
}

function renderCache() {
  const { enabled, pending, feedback } = cacheState;
  let status = '缓存状态未确认';
  if (enabled !== null) status = enabled ? '缓存已开启' : '缓存已关闭';
  $('#cacheStatus').textContent = pending || [status, feedback].filter(Boolean).join(' ');

  const cacheSwitch = $('#cacheSwitch');
  cacheSwitch.checked = enabled === true;
  cacheSwitch.disabled = Boolean(pending) || enabled === null;
  $('#refreshCache').disabled = Boolean(pending);
  $('#clearCache').disabled = Boolean(pending) || enabled === null;
}

async function runCacheAction(message, pending) {
  if (cacheState.pending) return;

  cacheState.pending = pending;
  cacheState.feedback = '';
  renderCache();

  const clearing = message.type === 'CACHE_CLEAR';
  const refreshing = message.type === 'CACHE_GET_SETTINGS';
  const marking = message.type === 'CACHE_MARK_INACCURATE';
  const page = cacheList.page;
  try {
    const result = await send(message);
    if (clearing) {
      cacheState.feedback = '缓存已清空。';
    } else if (marking) {
      cacheState.feedback = '已移除这条缓存，下次翻译会重新请求模型。';
    } else {
      cacheState.enabled = result.enabled;
    }
    if (clearing || refreshing) await loadCacheList(1);
    if (marking) await loadCacheList(page);
  } catch (error) {
    // 开关请求可能已写入但没有收到回复，刷新后才能确认。
    if (!clearing && !marking) cacheState.enabled = null;
    cacheState.feedback = clearing ? `清空未获确认。${error.message}` : error.message;
    if (clearing || refreshing) resetCacheList('缓存列表未更新，请刷新状态。');
    if (marking) await loadCacheList(page);
  } finally {
    cacheState.pending = '';
    renderCache();
  }
}

function loadCache() {
  return runCacheAction({ type: 'CACHE_GET_SETTINGS' }, '正在读取缓存状态…');
}

const preferenceState = { items: [], editingId: null, pending: false };
const preferenceForm = $('#preferenceForm');

function editPreference(item = null) {
  preferenceState.editingId = item?.id ?? null;
  preferenceForm.reset();
  if (item) {
    $('#preferenceSource').value = item.source;
    $('#preferenceTarget').value = item.target;
    $('#preferenceTranslation').value = item.translation;
    $('#preferenceSource').focus();
  }
  $('#preferenceFormTitle').textContent = item ? '编辑术语' : '新增术语';
  $('#savePreference').textContent = item ? '保存修改' : '添加术语';
  $('#cancelPreference').hidden = !item;
}

function renderPreferences() {
  const entries = preferenceState.items.map(item => {
    const row = document.createElement('li');
    const content = document.createElement('div');
    const original = document.createElement('strong');
    const target = document.createElement('small');
    const translation = document.createElement('div');
    original.textContent = item.source;
    target.textContent = item.target;
    translation.textContent = item.translation;
    content.append(original, target, translation);
    const controls = document.createElement('div');
    controls.className = 'actions';
    const edit = document.createElement('button');
    const remove = document.createElement('button');
    for (const [button, text] of [[edit, '编辑'], [remove, '删除']]) {
      button.type = 'button';
      button.className = 'secondary';
      button.textContent = text;
      button.setAttribute('aria-label', `${text} ${item.source}（${item.target}）`);
    }
    edit.onclick = () => editPreference(item);
    remove.onclick = () => {
      if (!window.confirm(`删除「${item.source}」的${item.target}译法？`)) return;
      runPreferenceAction('正在删除…', async () => {
        await send({ type: 'PREFERENCES_DELETE', id: item.id });
        preferenceState.items = preferenceState.items.filter(entry => entry.id !== item.id);
        if (preferenceState.editingId === item.id) editPreference();
        return '术语已删除。';
      });
    };
    controls.append(edit, remove);
    row.append(content, controls);
    return row;
  });
  $('#preferenceEntries').replaceChildren(...entries);
}

async function runPreferenceAction(pending, task) {
  if (preferenceState.pending) return;
  preferenceState.pending = true;
  const controls = [...preferenceForm.elements, ...document.querySelectorAll('#preferenceEntries button, #refreshPreferences')];
  controls.forEach(control => control.disabled = true);
  const status = $('#preferenceStatus');
  status.textContent = pending;
  try {
    const feedback = await task();
    renderPreferences();
    const count = preferenceState.items.length;
    status.textContent = feedback + (count ? `共 ${count} 条术语。` : '暂无术语。');
  } catch (error) {
    status.textContent = error.message;
    toast(error.message);
  } finally {
    preferenceState.pending = false;
    controls.forEach(control => control.disabled = false);
  }
}

function loadPreferences() {
  return runPreferenceAction('正在读取术语…', async () => {
    const result = await send({ type: 'PREFERENCES_LIST' });
    preferenceState.items = result.items;
    return '';
  });
}

preferenceForm.onsubmit = event => {
  event.preventDefault();
  const id = preferenceState.editingId;
  const source = $('#preferenceSource').value.trim();
  const target = $('#preferenceTarget').value;
  const translation = $('#preferenceTranslation').value.trim();
  if (!source || !translation) {
    toast('请填写原词和指定译法。');
    return;
  }
  runPreferenceAction('正在保存术语…', async () => {
    const { item } = await send({
      type: id === null ? 'PREFERENCES_CREATE' : 'PREFERENCES_UPDATE', id, source, target, translation
    });
    const index = preferenceState.items.findIndex(entry => entry.id === item.id);
    if (index < 0) preferenceState.items.push(item);
    else preferenceState.items[index] = item;
    editPreference();
    return '术语已保存。';
  });
};
$('#cancelPreference').onclick = () => editPreference();
$('#refreshPreferences').onclick = loadPreferences;

const learningSwitch = $('#learningSwitch');
const learningStatus = $('#learningStatus');
const learningEntries = $('#learningEntries');
const learningRefresh = $('#refreshLearning');
let learningBusy = false;

function showLearning({ enabled, items }) {
  learningSwitch.checked = enabled;
  learningStatus.textContent = items.length ? '共 ' + items.length + ' 条记录。' : '暂无文档记忆。';
  learningEntries.replaceChildren();
  const stateLabels = { candidate: '待积累证据', active: '已生效', conflicted: '证据冲突，已停用' };
  for (const item of items) {
    const row = document.createElement('li');
    const details = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = [item.source, item.sense, stateLabels[item.status]].filter(Boolean).join(' · ');
    const scope = document.createElement('p');
    scope.textContent = item.scope;
    scope.className = 'muted';
    details.append(title, scope);
    for (const evidence of item.evidence) {
      const source = document.createElement('p');
      source.className = 'muted';
      const link = document.createElement('a');
      const url = new URL(evidence.url);
      if (!['http:', 'https:'].includes(url.protocol)) continue;
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = url.pathname;
      source.append(link, ' · ' + evidence.markers);
      details.append(source);
    }
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'secondary';
    remove.textContent = '删除';
    remove.setAttribute('aria-label', '删除 ' + item.source + ' 记忆，' + item.scope);
    remove.onclick = () => runLearningAction({ type: 'LEARNING_DELETE', id: item.id });
    row.append(details, remove);
    learningEntries.append(row);
  }
}

async function runLearningAction(message = { type: 'LEARNING_LIST' }) {
  if (learningBusy) return;
  learningBusy = true;
  learningStatus.textContent = '正在读取本机记忆…';
  learningSwitch.disabled = true;
  learningRefresh.disabled = true;
  for (const button of learningEntries.querySelectorAll('button')) button.disabled = true;
  let loaded = false;
  try {
    let result = await send(message);
    if (message.type === 'LEARNING_DELETE') result = await send({ type: 'LEARNING_LIST' });
    showLearning(result);
    loaded = true;
  } catch (error) {
    learningEntries.replaceChildren();
    learningStatus.textContent = error.message;
  } finally {
    learningBusy = false;
    learningSwitch.disabled = !loaded;
    learningRefresh.disabled = false;
  }
}
learningRefresh.onclick = () => runLearningAction();
learningSwitch.onchange = event => runLearningAction({
  type: 'LEARNING_SET_ENABLED', enabled: event.currentTarget.checked
});

const feedbackList = { page: 1, version: 0 };
const feedbackKinds = { prose: '整页正文', selection: '划词', cache: '缓存管理' };

function feedbackNode(tag, text, style) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (style) node.className = style;
  return node;
}

function feedbackText(title, text) {
  return [feedbackNode('h3', title), feedbackNode('p', text, 'cache-entry-original')];
}

function renderReview(review) {
  const section = document.createElement('details');
  const { recovered, baseline_errors, new_errors, baseline_correct } = review.metrics;
  const outcome = review.fixed ? '原错例已修复' : '原错例仍有错误';
  const rate = (count, total) => total ? `${count}/${total}（${(count * 100 / total).toFixed(1)}%）` : '—';
  section.append(
    feedbackNode('summary', `${review.issue} · ${review.strategy} · ${outcome}`),
    feedbackNode('p', `同类样本 ${review.samples.length} 条 · 错误恢复 ${rate(recovered, baseline_errors)} · 新增错误 ${rate(new_errors, baseline_correct)}`),
    ...feedbackText('原错例的候选译文', review.candidate)
  );
  for (const sample of review.samples) {
    const verdict = ok => ok ? '通过' : '有错误';
    section.append(...feedbackText('同类新样本', sample.text),
      ...feedbackText(`原策略 · ${verdict(sample.before_ok)}`, sample.before),
      ...feedbackText(`改进后 · ${verdict(sample.after_ok)}`, sample.after));
  }
  return section;
}

function feedbackReviewForm(id, reload) {
  const form = $('#feedbackReviewTemplate').content.firstElementChild.cloneNode(true);
  const samples = form.querySelector('[data-samples]');
  let lastAttempt;
  function addSample() {
    const sample = $('#feedbackSampleTemplate').content.firstElementChild.cloneNode(true);
    const remove = sample.querySelector('[data-remove-sample]');
    remove.hidden = !samples.childElementCount;
    remove.onclick = () => sample.remove();
    samples.append(sample);
  }
  form.querySelector('[data-add-sample]').onclick = addSample;
  addSample();
  form.onsubmit = event => {
    event.preventDefault();
    const field = name => form.elements.namedItem(name).value.trim();
    const review = {
      issue: field('issue'), strategy: field('strategy'), candidate: field('candidate'), fixed: field('fixed') === 'true',
      samples: [...samples.children].map(sample => {
        const value = name => sample.querySelector(`[name="${name}"]`).value.trim();
        return { text: value('text'), before: value('before'), after: value('after'),
          before_ok: value('before_ok') === 'true', after_ok: value('after_ok') === 'true' };
      })
    };
    const snapshot = JSON.stringify(review);
    if (snapshot !== lastAttempt?.snapshot) lastAttempt = { snapshot, id: crypto.randomUUID() };
    return action(form.querySelector('[type="submit"]'), async () => {
      await send({ type: 'FEEDBACK_REVIEW', id, review: { ...review, request_id: lastAttempt.id } });
      toast('复核已保存。');
      await reload();
    });
  };
  return form;
}

function feedbackListItem(entry) {
  const item = document.createElement('li');
  const details = document.createElement('details');
  const summary = feedbackNode('summary', '');
  const body = feedbackNode('div', '', 'cache-entry-detail');
  summary.append(feedbackNode('span', entry.preview + (entry.truncated ? '…' : '')),
    feedbackNode('small', `${feedbackKinds[entry.kind]} · ${cacheDate.format(entry.created_at * 1000)}`, 'cache-entry-dates'));
  details.append(summary, body);
  item.append(details);
  let loading = false;
  let loaded = false;
  async function readDetail() {
    loading = true;
    try {
      const { data } = await send({ type: 'FEEDBACK_DETAIL', id: entry.id });
      if (!details.isConnected) return;
      const actions = feedbackNode('div', '', 'actions');
      if (data.page_url && /^https?:\/\//.test(data.page_url)) {
        const link = feedbackNode('a', data.page_url);
        link.href = data.page_url;
        link.target = '_blank';
        link.rel = 'noreferrer';
        actions.append(link);
      } else {
        actions.append(feedbackNode('span', '未保存来源页。', 'muted'));
      }
      const remove = feedbackNode('button', '删除这条反馈', 'secondary');
      remove.type = 'button';
      remove.onclick = () => {
        if (!window.confirm('删除这条反馈及其复核记录？')) return;
        return action(remove, async () => {
          await send({ type: 'FEEDBACK_DELETE', id: entry.id });
          await loadFeedback(feedbackList.page);
          toast('反馈及其复核已删除。');
        });
      };
      actions.append(remove);
      const reviews = feedbackNode('div', '', 'feedback-reviews');
      if (data.reviews.length) reviews.append(feedbackNode('h3', '复核历史'), ...data.reviews.map(renderReview));
      body.replaceChildren(...feedbackText('原文', data.original_text ?? '原文尚未保存。'),
        ...feedbackText('标记时的译文', data.translation), actions, reviews,
        data.original_text ? feedbackReviewForm(entry.id, readDetail) :
          feedbackNode('p', '这条旧反馈没有原文，无法作为复核样本。', 'muted'));
      loaded = true;
    } finally {
      loading = false;
    }
  }
  details.ontoggle = async () => {
    if (!details.open || loading || loaded) return;
    body.textContent = '正在读取反馈…';
    try { await readDetail(); } catch (error) { body.textContent = error.message; }
  };
  return item;
}

async function loadFeedback(page = feedbackList.page) {
  const version = ++feedbackList.version;
  const previous = $('#previousFeedbackPage');
  const next = $('#nextFeedbackPage');
  previous.disabled = next.disabled = true;
  $('#feedbackStatus').textContent = '正在读取反馈…';
  try {
    const { data } = await send({ type: 'FEEDBACK_LIST', page });
    if (version !== feedbackList.version) return;
    feedbackList.page = data.page;
    $('#feedbackEntries').replaceChildren(...data.items.map(feedbackListItem));
    $('#feedbackStatus').textContent = data.total ? `共 ${data.total} 条反馈。` : '暂无译文反馈。';
    $('#feedbackPaging').hidden = data.pages === 1;
    $('#feedbackPage').textContent = `第 ${data.page} 页，共 ${data.pages} 页`;
    previous.disabled = data.page === 1;
    next.disabled = data.page === data.pages;
  } catch (error) {
    if (version === feedbackList.version) $('#feedbackStatus').textContent = error.message;
  }
}

$('#refreshFeedback').onclick = () => loadFeedback();
$('#previousFeedbackPage').onclick = () => loadFeedback(feedbackList.page - 1);
$('#nextFeedbackPage').onclick = () => loadFeedback(feedbackList.page + 1);

const routes = {
  '#overview': { page: 'home', title: '阅读概览' },
  '#lab': { page: 'lab', title: '文本试译' },
  '#connection': { page: 'connection', title: '模型连接' },
  '#cache': { page: 'cache', title: '缓存管理' },
  '#preferences': { page: 'preferences', title: '用户术语' },
  '#learning': { page: 'learning', title: '自动记忆' },
  '#feedback': { page: 'feedback', title: '译文反馈' }
};
function nav() {
  const route = Object.hasOwn(routes, location.hash) ? routes[location.hash] : routes['#overview'];
  for (const page of document.querySelectorAll('[data-page]')) {
    page.hidden = page.dataset.page !== route.page;
  }
  for (const link of document.querySelectorAll('nav a')) {
    const active = routes[link.hash]?.page === route.page;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  $('#pageTitle').textContent = route.title;
  document.title = 'EvoLingua · ' + route.title;
  window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
  if (route.page === 'cache') loadCache();
  if (route.page === 'preferences') loadPreferences();
  if (route.page === 'learning') runLearningAction();
  if (route.page === 'feedback') loadFeedback();
  if (route.page === 'connection') refreshBackendStatus();
}
$('#refreshCache').onclick = loadCache;
$('#previousCachePage').onclick = () => loadCacheList(cacheList.page - 1);
$('#nextCachePage').onclick = () => loadCacheList(cacheList.page + 1);
$('#cacheSwitch').onchange = event => {
  const enabled = event.currentTarget.checked;
  return runCacheAction({ type: 'CACHE_SET_ENABLED', enabled }, '正在保存缓存设置…');
};
$('#clearCache').onclick = () => {
  if (window.confirm('清空已保存的网页原文和译文？缓存开关会保留。')) {
    return runCacheAction({ type: 'CACHE_CLEAR' }, '正在清空缓存…');
  }
};
window.addEventListener('hashchange', nav);
nav();
const controls = [...document.querySelectorAll('#settingsForm button, #translate')];
controls.forEach(button => button.disabled = true);
send({ type: 'STATE' }).then(data => {
  for (const key of settingFields) $('#' + key).value = data.settings[key];
  updateConnectionFields();
  $('#labTarget').value = data.settings.target;
  updateSummary(data.settings);
}).catch(error => {
  for (const id of ['summaryProvider', 'summaryModel', 'summaryTarget']) $('#' + id).textContent = '读取失败';
  toast(error.message);
}).finally(() => controls.forEach(button => button.disabled = false));
