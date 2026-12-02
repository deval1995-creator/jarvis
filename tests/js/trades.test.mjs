// Tests for the order commands and snapshot in tv/trades.mjs (entries are refused: they go through IBKR), run against a fake TradingView broker.
// The page-side code (EXEC, SNAPSHOT) is read out of trades.mjs as text and run in a node:vm context;
// no TradingView is needed.   node tests/js/entry.test.mjs   (exits non-zero on any failure)

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const SRC = readFileSync(new URL('../../tv/trades.mjs', import.meta.url), 'utf8');
const between = (start) => {
  const i = SRC.indexOf(start);
  assert.ok(i >= 0, 'not found in trades.mjs: ' + start);
  const rest = SRC.slice(i + start.length);
  return rest.slice(0, rest.search(/`;\r?\n/));
};
const EXEC = new Function('cmd', 'allowed', 'return `' + between('const EXEC = (cmd, allowed) => `') + '`;');
const SNAPSHOT = between('const SNAPSHOT = `');
// execOn(c, cmd, allowed): runs one command over CDP; read out as text and run with EXEC in scope.
const fnText = (start) => {
  const i = SRC.indexOf(start);
  assert.ok(i >= 0, 'not found in trades.mjs: ' + start);
  const rest = SRC.slice(i);
  return rest.slice(0, rest.search(/\r?\n}\r?\n/) + 3);
};
const execOn = () => new Function('EXEC', fnText('async function execOn(') + '\nreturn execOn;')(EXEC);

const SYM = 'OPRA:QQQ261130C656.0';

function fakeBroker({ id = 'IBKR', positions = [], orders = [] } = {}) {
  const b = {
    positions_: positions, orders_: orders, placed: [], modified: [], subs: {},
    metainfo: () => ({ id, title: id }),
    connectionStatus: () => 1,
    positions: async () => b.positions_,
    orders: async () => b.orders_,
    placeOrder: async (pre) => { b.placed.push(pre); return { orderId: 'n' + b.placed.length }; },
    modifyOrder: async (o) => { b.modified.push(o); return true; },
    cancelOrder: async () => true,
    subscribeRealtime: (sym, fn) => { b.subs[sym] = fn; },
    unsubscribeRealtime: (sym) => { delete b.subs[sym]; },
  };
  return b;
}

const NOW = Date.parse('2026-11-30T15:00:00Z');  // 10:00 in New York (EST), the day SYM expires

// A clock for the page: Date.now() and new Date() read `now` (other Date uses pass through).
function fakeDate(now) {
  class D extends Date { constructor(...a) { if (a.length) super(...a); else super(now); } }
  D.now = () => now;
  return D;
}

function page(b, now = NOW) {
  const window = { TradingViewApi: { trading: () => ({ _activeBroker: b, _positionService: { find: () => null } }) } };
  window.__jarvisTrades = { quotes: {}, subs: new Map(), timer: 0, ping() {} };  // as LISTEN leaves it
  return vm.createContext({ window, setTimeout, Date: fakeDate(now) });
}
const exec = (ctx, cmd, allowed = ['ibkr', 'paper']) => vm.runInContext(EXEC(cmd, allowed), ctx);
const snapshot = (ctx) => vm.runInContext(SNAPSHOT, ctx);
const plain = (x) => JSON.parse(JSON.stringify(x));  // vm objects have another realm's prototypes

const enter = (extra = {}) => ({ cmd: 'enter', req: 'r1', symbol: SYM, side: 1, legs: [], ...extra });

const tests = {
  async enter_is_refused_entries_go_through_ibkr() {
    // since 1 Dec 2026 the ticket buys through the IBKR API (core/ibkr.py); TradingView never buys
    for (const id of ['IBKR', 'paper']) {
      const b = fakeBroker({ id });
      const r = plain(await exec(page(b), enter()));
      assert.equal(r.ok, false); assert.match(r.error, /IBKR/);
      assert.equal(b.placed.length, 0);
    }
  },

  async cancel_never_takes_a_buy() {
    const orders = [{ id: 'e1', symbol: SYM, side: 1, type: 2, qty: 1, status: 6 },
                    { id: 's1', symbol: SYM, side: -1, type: 3, qty: 1, stopPrice: 2, status: 6 }];
    const b = fakeBroker({ orders });
    const cancelled = [];
    b.cancelOrder = async (id) => { cancelled.push(id); return true; };
    const ctx = page(b);
    assert.equal((await exec(ctx, { cmd: 'cancel', req: 'c1', id: 'e1', symbol: SYM, entry_ids: ['e1'] })).ok, false);
    assert.equal((await exec(ctx, { cmd: 'cancel', req: 'c2', id: 's1', symbol: SYM })).ok, true);
    assert.deepEqual(cancelled, ['s1']);
  },

  async modify_moves_a_bracket_tp() {
    // three filled entries, each with its bracket: a stop on every contract, TPs on the first two
    const kids = [];
    for (const p of ['e1', 'e2', 'e3']) kids.push({ id: 's' + p, symbol: SYM, side: -1, type: 3, qty: 1, stopPrice: 2.24, status: 6, parentId: p, parentType: 1 });
    kids.push({ id: 'te1', symbol: SYM, side: -1, type: 1, qty: 1, limitPrice: 2.91, status: 6, parentId: 'e1', parentType: 1 });
    kids.push({ id: 'te2', symbol: SYM, side: -1, type: 1, qty: 1, limitPrice: 3.17, status: 6, parentId: 'e2', parentType: 1 });
    kids.push({ id: 'plain', symbol: SYM, side: -1, type: 1, qty: 1, limitPrice: 4, status: 6 });
    const b = fakeBroker({ positions: [{ id: 'p', symbol: SYM, qty: 3, side: 1 }], orders: kids.filter((o) => o.id !== 'plain') });
    const ctx = page(b);
    const r = plain(await exec(ctx, { cmd: 'modify', req: 'm', id: 'te1', symbol: SYM, qty: 1, price: 2.95, kind: 'limit' }));
    assert.deepEqual(r, { ok: true, id: 'te1' });
    assert.equal(b.modified.length, 1); assert.equal(b.modified[0].limitPrice, 2.95); assert.equal(b.modified[0].id, 'te1');
    // a bracket's stop can still be moved: its own TP is the other side of the same bracket, not extra exposure
    const r2 = plain(await exec(ctx, { cmd: 'modify', req: 'm2', id: 'se1', symbol: SYM, qty: 1, price: 2.3 }));
    assert.equal(r2.ok, true); assert.equal(b.modified[1].stopPrice, 2.3);
    // a limit that is not a bracket TP, or a stop asked to move as a limit, is refused
    b.orders_ = kids;
    for (const id of ['plain', 'se1']) {
      const r3 = await exec(ctx, { cmd: 'modify', req: 'm3', id, symbol: SYM, qty: 1, price: 3, kind: 'limit' });
      assert.equal(r3.ok, false, id);
    }
    assert.equal(b.modified.length, 2);
  },

  async plain_sells_still_may_not_exceed_the_position() {
    const orders = [{ id: 's', symbol: SYM, side: -1, type: 3, qty: 1, stopPrice: 2, status: 6 },
                    { id: 't', symbol: SYM, side: -1, type: 1, qty: 1, limitPrice: 3, status: 6 }];
    const b = fakeBroker({ positions: [{ id: 'p', symbol: SYM, qty: 1, side: 1 }], orders });
    const r = await exec(page(b), { cmd: 'modify', req: 'm', id: 's', symbol: SYM, qty: 1, price: 2.1 });
    assert.equal(r.ok, false); assert.match(r.error, /more than/);
    assert.equal(b.modified.length, 0);
  },

  async transport_failure_is_unsure() {
    // the command went to the page but no answer came back (CDP dropped or timed out): it may have bought
    const run = execOn();
    const dropped = { Runtime: { evaluate: async () => { throw new Error('WebSocket is not open'); } } };
    const r1 = await run(dropped, enter(), ['ibkr']);
    assert.equal(r1.ok, false); assert.equal(r1.unsure, true); assert.match(r1.error, /WebSocket/);
    const threw = { Runtime: { evaluate: async () => ({ exceptionDetails: { text: 'Uncaught', exception: { description: 'TypeError: x' } } }) } };
    const r2 = await run(threw, enter(), ['ibkr']);
    assert.equal(r2.ok, false); assert.equal(r2.unsure, true);
    const empty = { Runtime: { evaluate: async () => ({ result: {} }) } };
    assert.equal((await run(empty, enter(), ['ibkr'])).unsure, true);
    // not connected at all: nothing went out, so it's a plain refusal
    const r3 = await run(null, enter(), ['ibkr']);
    assert.equal(r3.ok, false); assert.ok(!r3.unsure); assert.match(r3.error, /not connected/);
  },

  async refusal_by_the_page_is_not_unsure() {
    // EXEC's own checks refuse before anything is placed: a plain refusal
    const run = execOn();
    const b = fakeBroker({ positions: [{ id: 'p', symbol: SYM, qty: 1, side: 1 }] });
    const ctx = page(b);
    const c = { Runtime: { evaluate: async ({ expression }) => ({ result: { value: plain(await vm.runInContext(expression, ctx)) } }) } };
    const r = await run(c, enter(), ['ibkr']);
    assert.equal(r.ok, false); assert.ok(!r.unsure); assert.match(r.error, /IBKR/);
    assert.equal(b.placed.length, 0);
    const watch = { cmd: 'watch', req: 'w', symbols: [SYM] };
    const ok = await run({ Runtime: { evaluate: async ({ expression }) => ({ result: { value: plain(await vm.runInContext(expression, page(fakeBroker()))) } }) } }, watch, ['ibkr']);
    assert.equal(ok.ok, true); assert.ok(!ok.unsure);
  },

  async watch_adds_quotes_to_snapshot() {
    const b = fakeBroker();
    const ctx = page(b);
    const before = plain(await snapshot(ctx));
    assert.deepEqual(before.quotes, {});
    assert.deepEqual(Object.keys(b.subs), []);
    const r = plain(await exec(ctx, { cmd: 'watch', req: 'w', symbols: [SYM] }));
    assert.equal(r.ok, true);
    await snapshot(ctx);  // the snapshot loop subscribes
    assert.deepEqual(Object.keys(b.subs).sort(), ['NASDAQ:QQQ', SYM]);
    b.subs[SYM](SYM, { bid: 2.6, ask: 2.64 });
    b.subs['NASDAQ:QQQ']('NASDAQ:QQQ', { trade: 655.8, bid: 655.79, ask: 655.81 });
    const s = plain(await snapshot(ctx));
    assert.deepEqual(s.quotes, { [SYM]: { bid: 2.6, ask: 2.64, last: null }, 'NASDAQ:QQQ': { bid: 655.79, ask: 655.81, last: 655.8 } });
    // a new watch replaces the set; QQQ stays
    await exec(ctx, { cmd: 'watch', req: 'w2', symbols: ['OPRA:QQQ261130P655.0'] });
    const s2 = plain(await snapshot(ctx));
    assert.deepEqual(Object.keys(b.subs).sort(), ['NASDAQ:QQQ', 'OPRA:QQQ261130P655.0']);
    assert.deepEqual(Object.keys(s2.quotes).sort(), ['NASDAQ:QQQ', 'OPRA:QQQ261130P655.0']);
  },
};

let failed = 0;
for (const [name, fn] of Object.entries(tests)) {
  try { await fn(); console.log('ok   ' + name); }
  catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + String(e.message).split('\n').join('\n     ')); }
}
console.log(failed ? failed + ' failed' : 'all passed');
process.exit(failed ? 1 : 0);
