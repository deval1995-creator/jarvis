// Tests for core/static/hudlogic.js: the HUD's rules that need no page (layout switching, panel clamping,
// the morning check, the systems summary, the nearest zones, which panel an event brings forward).
//   node tests/js/hudlogic.test.mjs   (exits non-zero on any failure)

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const ctx = {};
vm.runInNewContext(readFileSync(new URL('../../core/static/hudlogic.js', import.meta.url), 'utf8'), ctx);
const L = ctx.JarvisLogic;
assert.ok(L, 'hudlogic.js must set globalThis.JarvisLogic');

let n = 0;
const test = (name, fn) => { fn(); n++; };
const D = '2026-12-08', at = (hm, date = D) => ({ date, hm });
const plain = (x) => JSON.parse(JSON.stringify(x));  // objects made in the vm context compare structurally

// ---------- etNow ----------
test('etNow gives the New York date and time', () => {
  assert.deepEqual(plain(L.etNow(new Date('2026-12-08T14:20:00Z'))), { date: '2026-12-08', hm: '09:20' });
  assert.deepEqual(plain(L.etNow(new Date('2026-12-09T03:30:00Z'))), { date: '2026-12-08', hm: '22:30' });
});

// ---------- layoutFor ----------
test('market layout starts at 09:20 on a market day', () => {
  assert.equal(L.layoutFor(at('09:19'), true, false, null), 'day');
  assert.equal(L.layoutFor(at('09:20'), true, false, null), 'market');
});
test('back to day at 10:45 when flat, but not while holding', () => {
  assert.equal(L.layoutFor(at('10:44'), true, false, null), 'market');
  assert.equal(L.layoutFor(at('10:45'), true, false, null), 'day');
  assert.equal(L.layoutFor(at('11:30'), true, true, null), 'market');
});
test('never automatic on a non-market day', () => {
  assert.equal(L.layoutFor(at('09:30'), false, false, null), 'day');
});
test('a manual choice holds until the next switch time, even while holding', () => {
  const o = { layout: 'day', date: D, hm: '09:22' };
  assert.equal(L.layoutFor(at('09:40'), true, true, o), 'day');
  assert.equal(L.layoutFor(at('10:46'), true, false, o), 'day');
  assert.equal(L.layoutFor(at('10:46'), true, true, o), 'market');  // expired at 10:45
});
test('a manual choice made before 09:20 ends at 09:20', () => {
  const o = { layout: 'market', date: D, hm: '08:00' };
  assert.equal(L.layoutFor(at('09:00'), true, false, o), 'market');
  assert.equal(L.layoutFor(at('09:20'), true, false, { layout: 'day', date: D, hm: '08:00' }), 'market');
});
test('a manual choice made at 09:21 survives the 09:20 boundary already passed', () => {
  assert.equal(L.layoutFor(at('09:30'), true, false, { layout: 'day', date: D, hm: '09:21' }), 'day');
});
test("yesterday's manual choice is ignored", () => {
  assert.equal(L.layoutFor(at('09:30'), true, false, { layout: 'day', date: '2026-12-07', hm: '11:00' }), 'market');
});

// ---------- clampPos ----------
test('panels are kept in view', () => {
  assert.deepEqual(plain(L.clampPos({ x: 1500, y: 900 }, { w: 300, h: 200 }, { W: 1280, H: 720 })), { x: 980, y: 680 });
  assert.deepEqual(plain(L.clampPos({ x: -20, y: 0 }, { w: 300, h: 200 }, { W: 1280, H: 720 })), { x: 0, y: 56 });
  assert.equal(L.clampPos({ x: 50, y: 100 }, { w: 2000, h: 200 }, { W: 1280, H: 720 }).x, 0);
});

// ---------- isHidden ----------
test('a closed panel stays closed for the rest of the day only', () => {
  assert.equal(L.isHidden({ today: D }, 'today', D), true);
  assert.equal(L.isHidden({ today: '2026-12-07' }, 'today', D), false);
  assert.equal(L.isHidden({}, 'today', D), false);
});

// ---------- morningCheck ----------
const routine = (name, title, atHm, last = null, running = false) => ({ name, title, at: atHm, running, last });
const done = (fin) => ({ run_date: D, status: 'done', finished_at: `${D}T${fin}:05-05:00`, summary: '', error: null });
const up = { ibkr: { link: { state: 'up', account_ok: true, why: '' } }, rules: { state: 'off' } };
const routines = (news, zones) => [routine('premarket_news', 'Red-folder news brief', '08:00', ...news),
  routine('premarket_zones', 'QQQ zones in TradingView', '09:27', ...zones)];

test('all good at 09:28', () => {
  const c = L.morningCheck(routines([done('08:00')], [done('09:27')]), up, at('09:28'));
  assert.deepEqual(plain(c.map((x) => x.key)), ['news', 'zones', 'tws', 'rules']);
  assert.deepEqual(plain(c.map((x) => x.mark)), ['ok', 'ok', 'ok', 'wait']);
  assert.equal(c[0].label, 'Red-folder news brief');
  assert.equal(c[1].detail, '09:27');
  assert.equal(c[3].detail, 'arms with a position');
});
test("a routine that didn't run is a failure once its time has passed", () => {
  const c = L.morningCheck(routines([done('08:00')], [null]), up, at('09:28'));
  assert.equal(c[1].mark, 'bad'); assert.equal(c[1].detail, "didn't run");
  const early = L.morningCheck(routines([done('08:00')], [null]), up, at('09:00'));
  assert.equal(early[1].mark, 'wait'); assert.equal(early[1].detail, '09:27');
});
test("yesterday's run doesn't count for today", () => {
  const c = L.morningCheck(routines([{ ...done('08:00'), run_date: '2026-12-07' }], [null]), up, at('09:28'));
  assert.equal(c[0].mark, 'bad');
});
test('failed, missed and running routines', () => {
  const failed = { run_date: D, status: 'failed', finished_at: `${D}T08:00:09`, error: 'feed down' };
  const missed = { run_date: D, status: 'missed', finished_at: null, error: null };
  let c = L.morningCheck(routines([failed], [missed]), up, at('09:28'));
  assert.equal(c[0].mark, 'bad'); assert.equal(c[0].detail, 'feed down');
  assert.equal(c[1].mark, 'bad'); assert.equal(c[1].detail, 'missed');
  c = L.morningCheck(routines([done('08:00')], [null, true]), up, at('09:27'));
  assert.equal(c[1].mark, 'run');
});
test('manual runs count for today, and finish times are shown in New York time', () => {
  const manual = { run_date: `${D} manual 09:33:16`, status: 'done', finished_at: `${D}T14:33:16.218+00:00`, error: null };
  const c = L.morningCheck(routines([manual], [manual]), up, at('09:40'));
  assert.equal(c[0].mark, 'ok'); assert.equal(c[0].detail, '09:33');
  assert.equal(L.ranToday(manual, D), true);
  assert.equal(L.ranToday({ ...manual, run_date: '2026-12-07' }, D), false);
  assert.equal(L.ranToday(null, D), false);
});
test('TWS down shows why', () => {
  const down = { ibkr: { link: { state: 'down', account_ok: false, why: 'refused' } }, rules: { state: 'off' } };
  const c = L.morningCheck(routines([done('08:00')], [done('09:27')]), down, at('09:28'));
  assert.equal(c[2].mark, 'bad'); assert.equal(c[2].detail, 'refused');
  const none = L.morningCheck(routines([done('08:00')], [done('09:27')]), {}, at('09:28'));
  assert.equal(none[2].mark, 'bad'); assert.equal(none[2].detail, 'not connected');
});
test('trade rules armed and offered', () => {
  const r = (state) => L.morningCheck(routines([done('08:00')], [done('09:27')]), { ...up, rules: { state } }, at('09:40'))[3];
  assert.equal(r('armed').mark, 'ok'); assert.equal(r('armed').detail, 'armed');
  assert.equal(r('offered').mark, 'wait'); assert.equal(r('offered').detail, 'offered: arm it');
});
test('missing routines still give four items', () => {
  const c = L.morningCheck([], up, at('09:28'));
  assert.equal(c.length, 4);
  assert.equal(c[0].mark, 'bad');
});

// ---------- systemsSummary ----------
const conns = (over = {}) => ({ 'claude.ai Gmail': 'connected', 'claude.ai Google Calendar': 'connected',
  'claude.ai Interactive Brokers (IBKR)': 'connected', ...over });
test('all systems online', () => {
  const s = L.systemsSummary({ busy: false, untrusted: false, connectors: conns() }, true, 12, 'ptt');
  assert.equal(s.ok, true); assert.equal(s.problems.length, 0);
  assert.deepEqual(plain(s.rows.map((r) => r[0])), ['CORE', 'CLAUDE', 'GMAIL', 'CALENDAR', 'IBKR', 'MEMORY', 'VOICE', 'CONVERSATION']);
});
test('problems are listed; Claude working and mic off are not problems', () => {
  const s = L.systemsSummary({ busy: true, untrusted: false, connectors: conns({ 'claude.ai Gmail': 'failed' }) }, true, 3, 'off');
  assert.equal(s.ok, false);
  assert.deepEqual([...s.problems], ['GMAIL: FAILED']);
});
test('core down and outside content are problems', () => {
  const s = L.systemsSummary(null, false, 0, 'ptt');
  assert.ok(s.problems.includes('CORE: OFFLINE'));
  const u = L.systemsSummary({ busy: false, untrusted: true, connectors: conns() }, true, 0, 'ptt');
  assert.ok(u.problems.includes('CONVERSATION: READ OUTSIDE MAIL'));
});

// ---------- nearestZones ----------
test('nearest resistance above and support below', () => {
  const z = L.nearestZones({ resistance: [{ lo: 652.1, hi: 652.6 }, { lo: 650.37, hi: 650.9 }],
    support: [{ lo: 643.5, hi: 644.0 }, { lo: 645.8, hi: 646.16 }] });
  assert.equal(z.above.lo, 650.37); assert.equal(z.below.hi, 646.16);
  assert.deepEqual(plain(L.nearestZones({})), { above: null, below: null });
  assert.deepEqual(plain(L.nearestZones(null)), { above: null, below: null });
});

// ---------- forwardFor ----------
test('which panel an event brings forward', () => {
  assert.equal(L.forwardFor({ type: 'routine', status: 'failed' }), 'routines');
  assert.equal(L.forwardFor({ type: 'routine', status: 'missed' }), 'routines');
  assert.equal(L.forwardFor({ type: 'routine', status: 'done' }), null);
  assert.equal(L.forwardFor({ type: 'position', status: 'ok', positions: [{}], ibkr: { link: { state: 'up' } } }), 'position');
  assert.equal(L.forwardFor({ type: 'position', status: 'ok', positions: [], ibkr: { link: { state: 'down' } } }), 'position');
  assert.equal(L.forwardFor({ type: 'position', status: 'ok', positions: [], ibkr: { link: { state: 'up' } } }), null);
  assert.equal(L.forwardFor({ type: 'memory_proposal' }), 'inbox');
  assert.equal(L.forwardFor({ type: 'delta' }), null);
});

// ---------- holdingFrom (I1: unknown is not flat) ----------
test('only an ok reading changes whether he is holding', () => {
  const pos = (status, positions) => ({ status, positions });
  assert.equal(L.holdingFrom(null, pos('ok', [{}])), true);
  assert.equal(L.holdingFrom(true, pos('ok', [])), false);
  for (const s of ['error', 'starting', 'connecting', 'loading', 'disconnected', 'stale'])
    assert.equal(L.holdingFrom(true, pos(s, [])), true, s);
  assert.equal(L.holdingFrom(false, pos('connecting', [{}])), false);
  assert.equal(L.holdingFrom(true, null), true);
  assert.equal(L.holdingFrom(null, pos('error', [])), null);
});

// ---------- stackOrder (I2: forced panels go below a layout's own) ----------
test('panels brought in from the other layout stack below the native ones', () => {
  const list = [
    { id: 'routines', order: 2, forced: true },
    { id: 'position', order: 1, forced: false },
    { id: 'ticket', order: 2, forced: false },
  ];
  assert.deepEqual(plain(L.stackOrder(list)), ['position', 'ticket', 'routines']);
  assert.deepEqual(plain(L.stackOrder([{ id: 'a', order: 2 }, { id: 'b', order: 1 }, { id: 'c', order: 2 }])), ['b', 'a', 'c']);
});

console.log(`hudlogic: ${n} tests passed`);

// ---------- the Jobs tab ----------
test('a Jobs choice holds like any manual choice until the next switch time', () => {
  assert.equal(L.layoutFor(at('11:30'), true, false, { layout: 'jobs', ...at('11:00') }), 'jobs');
  assert.equal(L.layoutFor(at('09:25'), true, false, { layout: 'jobs', ...at('09:00') }), 'market');
});
test('jobRows: new within 24 h, else the New York date; unclear places and unstated terms say so', () => {
  const now = new Date('2026-12-23T16:30:00Z');
  const rows = plain(L.jobRows([
    { company: 'Mackenzie Investments', title: 'Data Engineer Intern', url: 'https://x.test/1', location: 'Toronto, ON',
      place: 'Ontario', term: 'Summer 2027', term_said: 'summer term position (May to August 2027)', first_seen: '2026-12-23T16:23:25+00:00' },
    { company: 'Canadian Solar', title: 'Data Engineer Intern', url: '', location: 'Remote', place: 'location unclear',
      term: 'not stated', term_said: '', first_seen: '2026-12-11T13:05:00+00:00' },
    { company: 'Acme', title: 'ETL Co-op', url: 'file:///c:/x', location: '', place: '', term: null, first_seen: null },
  ], now));
  assert.deepEqual(rows[0], { company: 'Mackenzie Investments', title: 'Data Engineer Intern', url: 'https://x.test/1',
    where: 'Toronto, ON', term: 'Summer 2027', said: 'summer term position (May to August 2027)', when: 'new', fresh: true });
  assert.equal(rows[1].when, 'Dec 11'); assert.equal(rows[1].fresh, false);
  assert.equal(rows[1].where, 'Remote (location unclear)'); assert.equal(rows[1].term, 'term not stated');
  assert.equal(rows[2].url, '', 'only web links are kept');
  assert.equal(rows[2].where, 'location not given'); assert.equal(rows[2].when, '');
});
test('jobsNote: when the last scan ran, and how many feeds failed', () => {
  assert.equal(L.jobsNote('2026-12-23T16:23:25+00:00', {}), 'last scan 11:23 ET');
  assert.equal(L.jobsNote('2026-12-23T16:23:25+00:00', { a: 'x', b: 'y' }), 'last scan 11:23 ET · 2 feeds failed');
  assert.equal(L.jobsNote(null, {}), 'not scanned yet');
});
