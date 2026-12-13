const test = require('node:test');
const assert = require('node:assert/strict');
const { scorecardGroups, scorecardOutcome } = require('../static/assets/scorecard-ui.js');

test('momentum tracks best ball, ties, and incomplete holes with offline values', () => {
  const groups = scorecardGroups([11, 12, 13, 14, 15], { 11: 'B', 12: 'A', 13: 'A', 14: 'B' });
  assert.deepEqual(groups, [{ code: 'A', players: [12, 13] },
    { code: 'B', players: [11, 14] }, { code: 'NONE', players: [15] }]);
  const queued = new Map();
  const saved = { 11: 4, 12: 3, 13: 3 };
  const getScore = (id, hole) => queued.get(`${id}:${hole}`) ?? (hole === 1 ? saved[id] : null) ?? null;
  assert.deepEqual(scorecardOutcome(groups, getScore, 1), { hole: 1, a: 3, b: null, outcome: 'PENDING' });
  queued.set('14:1', 4);
  assert.deepEqual(scorecardOutcome(groups, getScore, 1), { hole: 1, a: 3, b: 4, outcome: 'A' });
  queued.set('11:1', 3);
  assert.equal(scorecardOutcome(groups, getScore, 1).outcome, 'PUSH');
  queued.set('14:1', 2);
  assert.equal(scorecardOutcome(groups, getScore, 1).outcome, 'B');
  assert.equal(scorecardOutcome(groups, getScore, 2).outcome, 'PENDING');
  assert.equal(scorecardOutcome(scorecardGroups([15]), getScore, 1).outcome, 'PENDING');
});
