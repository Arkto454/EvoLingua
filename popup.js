const status = document.querySelector('#status');
const selectionButton = document.querySelector('#enableSelection');
const floatingBall = document.querySelector('#floatingBall');
let selectionEnabled = false;

async function activePageTarget() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab?.id == null || !/^https?:/.test(tab.url || '')) {
    throw new Error('请先打开普通 HTTP/HTTPS 网页。Edge 内部页和 PDF 暂不支持。');
  }
  return { tabId: tab.id };
}

async function runPageAction(action) {
  status.textContent = '';
  try {
    await action(await activePageTarget());
    window.close();
  } catch (error) {
    status.textContent = error.message.includes('Cannot access')
      ? '此页面不允许扩展运行，请换一个普通网页。'
      : error.message;
  }
}

async function refreshSelectionButton() {
  try {
    const [state] = await chrome.scripting.executeScript({
      target: await activePageTarget(),
      func: () => Boolean(globalThis.__evolinguaSelection)
    });
    selectionEnabled = state?.result === true;
    selectionButton.textContent = selectionEnabled ? '关闭划词翻译' : '启用划词翻译';
  } catch {
    // 如果此页无法检查状态，点击入口时会通过同一套页面检查显示原因。
  } finally {
    selectionButton.disabled = false;
  }
}

document.querySelector('#translate').onclick = () => runPageAction(async target => {
  await chrome.scripting.executeScript({ target, files: ['content.js'] });
  await chrome.scripting.executeScript({ target, func: () => globalThis.__evolingua.start() });
});
selectionButton.onclick = async () => {
  selectionButton.disabled = true;
  await runPageAction(target => chrome.scripting.executeScript(selectionEnabled
    ? { target, func: () => globalThis.__evolinguaSelection?.disable() }
    : { target, files: ['selection.js'] }));
  selectionButton.disabled = false;
};
document.querySelector('#dashboard').onclick = () => chrome.runtime.openOptionsPage();
refreshSelectionButton();

async function updateFloatingBall(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (!result?.ok) throw new Error(result?.error || '无法读取悬浮球设置。');
  floatingBall.checked = result.enabled;
}
updateFloatingBall({ type: 'FLOATING_BALL_GET' }).then(() => {
  floatingBall.disabled = false;
}).catch(error => { status.textContent = error.message; });
floatingBall.onchange = async () => {
  const enabled = floatingBall.checked;
  floatingBall.disabled = true;
  try {
    await updateFloatingBall({ type: 'FLOATING_BALL_SET', enabled });
  } catch (error) {
    floatingBall.checked = !enabled;
    status.textContent = error.message;
  } finally {
    floatingBall.disabled = false;
  }
};
