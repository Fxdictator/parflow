const test = require('node:test');
const assert = require('node:assert/strict');
const { ScoreJournal } = require('../static/assets/score-journal.js');

function storage() {
  const store = {};
  Object.defineProperties(store, {
    setItem: { value(key, value) { this[key] = value; } },
    getItem: { value(key) { return this[key] ?? null; } },
    removeItem: { value(key) { delete this[key]; } },
  });
  return store;
}

test('pending edits survive reload, have unique IDs, and track versions per cell', () => {
  const device = storage();
  const queue = new ScoreJournal(device, 'tg:1:7');
  const edit = { flight_id: 3, player_id: 4, hole_number: 9, strokes: 4 };
  queue.enqueue(edit, 0);
  queue.enqueue({ ...edit, strokes: 5 }, 0);
  queue.enqueue({ ...edit, hole_number: 10 }, 3);
  const reopened = new ScoreJournal(device, 'tg:1:7');
  const edits = reopened.list();
  assert.deepEqual(edits.map(item => item.data.expected_version), [0, 1, 3]);
  assert.equal(new Set(edits.map(item => item.data.operation_id)).size, 3);
  assert.deepEqual(reopened.forCell(edits[0]).map(item => item.data.strokes), [4, 5]);
  assert.equal(new ScoreJournal(device, 'tg:2:7').list().length, 0);
  reopened.remove(edits[0]);
  assert.equal(queue.list().length, 2);
});

test('the Mini App preserves a failed sync and drains unrelated edits around a conflict', async () => {
  const { readFileSync } = require('node:fs');
  const vm = require('node:vm');
  const device = storage();
  const navigator = { onLine: true };
  const change = { flight_id: 1, player_id: 7, hole_number: 1, strokes: 4 };
  const saved = [];
  let factory;
  let behavior = 'disconnected';
  const sandbox = {
    bettingUI: () => ({}), flightUI: () => ({}), scorecardUI: () => ({}), window: {}, document: { addEventListener(_, callback) { callback(); } }, location: { search: '' },
    Alpine: { data(_, callback) { factory = callback; } }, navigator, URLSearchParams, AbortSignal,
    localStorage: device, ScoreJournal, scoreCell: require('../static/assets/score-journal.js').scoreCell,
    fetch: async (_, request) => {
      const data = JSON.parse(request.body);
      if (behavior === 'disconnected') throw new TypeError('No network');
      if (data.hole_number === 1) return {
        ok: false, status: 409, json: async () => ({ detail: { code: 'score_conflict', current: { ...data, strokes: 6 } } }),
      };
      return { ok: true, json: async () => ({ ...data, version: data.expected_version + 1 }) };
    },
  };
  vm.runInNewContext(readFileSync(require.resolve('../static/assets/app.js'), 'utf8'), sandbox);
  const app = factory();
  app.matchId = 12;
  app.journal = new ScoreJournal(device, 'player:7:12');
  app.applyServerScore = score => saved.push(score);
  app.journal.enqueue(change, 0);
  app.journal.enqueue({ ...change, hole_number: 2 }, 0);
  await app.flush();
  assert.equal(app.syncLabel, 'Offline Queue (2)');
  assert.equal(app.online, false);

  behavior = 'connected';
  app.journal = new ScoreJournal(device, 'player:7:12');
  await app.flush();
  assert.equal(app.queue.length, 1);
  assert.equal(app.conflicts[0].conflict, true);
  assert.deepEqual(saved.map(score => score.strokes), [6, 4]);
  assert.equal(saved[1].hole_number, 2);
  await app.resolve(app.conflicts[0], false);
  assert.equal(app.syncLabel, 'Synced');
});
