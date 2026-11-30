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
  if (!$('#settingsForm').reportValidity()) throw new Error('请完善模型连接配置。');
  const settings = Object.fromEntries(settingFields.map(key => [key, $('#' + key).value]));
  await send({ type: 'SAVE', settings });
  $('#connectionState').textContent = '配置已保存 · 尚未测试';
}
function updateConnectionFields() {
  const apiType = $('#apiType').value;
  $('#connectionHint').textContent = connectionHints[apiType];
  $('#apiKey').required = apiType !== 'ollama';
  $('#apiKey').placeholder = apiType === 'ollama' ? '本机 Ollama 通常不需要 API Key' : '输入当前模型服务的 API Key';
}
$('#apiType').addEventListener('change', updateConnectionFields);
$('#settingsForm').onsubmit = event => {
  event.preventDefault();
  action(event.submitter, async () => { await save(); toast('配置已保存'); });
};
$('#showKey').onclick = () => {
  const input = $('#apiKey');
  input.type = input.type === 'password' ? 'text' : 'password';
  $('#showKey').textContent = input.type === 'password' ? '显示' : '隐藏';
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
  try {
    await save();
    $('#resultSource').textContent = '翻译中…';
    const result = await send({ type: 'TRANSLATE', text: $('#source').value.trim() });
    $('#result').value = result.translation;
    $('#resultSource').textContent = '翻译完成';
  } catch (error) { $('#resultSource').textContent = '翻译失败'; throw error; }
});
function nav() {
  document.querySelectorAll('nav a').forEach(link => link.classList.toggle('active', link.hash === (location.hash || '#overview')));
}
window.addEventListener('hashchange', nav);
nav();
const controls = [...document.querySelectorAll('form button, #translate')];
controls.forEach(button => button.disabled = true);
send({ type: 'STATE' }).then(data => {
  for (const key of settingFields) $('#' + key).value = data.settings[key];
  updateConnectionFields();
}).catch(error => toast(error.message)).finally(() => controls.forEach(button => button.disabled = false));
