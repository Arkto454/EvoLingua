import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

// Exercise the real background request code with virtual time and a simulated backend.
const source = readFileSync(new URL('../background.js', import.meta.url), 'utf8')
  .replace(/^import[^\n]*\n/, '');

function request(apiType, responseDelay) {
  let now = 0, nextId = 0;
  const timers = new Map();
  const schedule = (callback, delay) => {
    const id = ++nextId;
    timers.set(id, { at: now + delay, callback });
    return id;
  };
  const context = vm.createContext({
    DEFAULTS: {}, AbortController, URL,
    chrome: {
      storage: { local: { setAccessLevel: async () => {} } },
      runtime: { onMessage: { addListener() {} } }
    },
    setTimeout: schedule, clearTimeout: id => timers.delete(id),
    fetch: async (_url, { signal }) => new Promise((resolve, reject) => {
      const id = schedule(() => resolve({ ok: true, json: async () => ({ translation: '模拟译文' }) }), responseDelay);
      signal.addEventListener('abort', () => {
        timers.delete(id);
        const error = new Error('aborted');
        error.name = 'AbortError';
        reject(error);
      }, { once: true });
    })
  });
  vm.runInContext(source + '\nglobalThis.translateRequest = translate;', context);
  const result = context.translateRequest({ apiType, apiKey: 'mock-key', model: 'mock-model' }, 'Mock source')
    .then(value => ({ ok: true, translation: value.translation }), error => ({ ok: false, error: error.message }));
  return {
    result,
    async advance(duration) {
      const until = now + duration;
      for (;;) {
        const due = [...timers].filter(([, timer]) => timer.at <= until).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        now = due[1].at;
        timers.delete(due[0]);
        due[1].callback();
        await new Promise(resolve => setImmediate(resolve));
      }
      now = until;
    },
    remainingTimers: () => timers.size
  };
}

for (const apiType of ['openai', 'anthropic', 'gemini']) {
  test(`${apiType}: 接受超过旧 25 秒边界的后端成功响应`, async () => {
    const call = request(apiType, 30000);
    await call.advance(30000);
    assert.deepEqual(await call.result, { ok: true, translation: '模拟译文' });
    assert.equal(call.remainingTimers(), 0);
  });
}

test('Ollama: 等待后端 120 秒模型预算内的成功响应', async () => {
  const call = request('ollama', 115000);
  await call.advance(115000);
  assert.deepEqual(await call.result, { ok: true, translation: '模拟译文' });
  assert.equal(call.remainingTimers(), 0);
});

for (const [apiType, timeout] of [['openai', 35000], ['ollama', 130000]]) {
  test(`${apiType}: 超出等待预算仍取消并显示准确时限`, async () => {
    const call = request(apiType, timeout + 10000);
    await call.advance(timeout);
    assert.deepEqual(await call.result, { ok: false, error: `请求超过 ${timeout / 1000} 秒，已取消。请稍后重试。` });
    assert.equal(call.remainingTimers(), 0);
  });
}
