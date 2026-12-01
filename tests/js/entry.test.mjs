// Tests for the order commands and snapshot in tv/trades.mjs, run against a fake TradingView broker.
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

const LEGS3 = [{ tp: 2.91, stop: 2.24 }, { tp: 3.17, stop: 2.24 }, { tp: null, stop: 2.24 }];
const enter = (extra = {}) => ({ cmd: 'enter', req: 'r1', symbol: SYM, side: 1, legs: LEGS3, test_symbol: null, ...extra });

const tests = {
  async enter_places_one_bracket_per_leg() {
    const b = fakeBroker();
    const r = plain(await exec(page(b), enter()));
    assert.deepEqual(r, { ok: true, ids: ['n1', 'n2', 'n3'], errors: [null, null, null] });
    assert.equal(b.placed.length, 3);
    for (const p of b.placed) {
      assert.equal(p.symbol, SYM); assert.equal(p.side, 1); assert.equal(p.qty, 1); assert.equal(p.type, 2);
      assert.equal(p.duration.type, 'DAY'); assert.equal(p.stopLoss, 2.24);
    }
    assert.equal(b.placed[0].takeProfit, 2.91);
    assert.equal(b.placed[1].takeProfit, 3.17);
    assert.ok(!('takeProfit' in b.placed[2]), 'the runner has no take-profit');
  },

  async enter_refuses_tradingview_paper() {
    const b = fakeBroker({ id: 'Paper' });
    const r = plain(await exec(page(b), enter()));
    assert.equal(r.ok, false); assert.match(r.error, /merges brackets/); assert.equal(b.placed.length, 0);
  },

  async enter_finds_ids_the_broker_did_not_return() {
    // placeOrder succeeds but returns nothing (as TradingView Paper did on 1 Dec 2026); the orders show up in the list
    const b = fakeBroker({ orders: [{ id: 'old', symbol: SYM, side: 1, type: 2, qty: 1, status: 2 }] });
    b.placeOrder = async (pre) => {
      b.placed.push(pre);
      b.orders_ = [...b.orders_, { id: 'x' + b.placed.length, symbol: SYM, side: 1, type: 2, qty: 1, status: 2,
                                   takeProfit: pre.takeProfit, stopLoss: pre.stopLoss }];
      return undefined;
    };
    const r = plain(await exec(page(b), enter()));
    assert.deepEqual(r, { ok: true, ids: ['x1', 'x2', 'x3'], errors: [null, null, null] });  // matched by take-profit
  },

  async enter_reports_each_leg_rejected_separately() {
    const b = fakeBroker();
    let n = 0;
    b.placeOrder = async (pre) => { n++; if (n === 2) return false; b.placed.push(pre); return { orderId: 'n' + n }; };
    const r = plain(await exec(page(b), enter()));
    assert.deepEqual(r, { ok: true, ids: ['n1', null, 'n3'], errors: [null, 'rejected by the broker', null] });
  },

  async enter_refuses_when_in_position() {
    const b = fakeBroker({ positions: [{ id: 'p', symbol: SYM, qty: 1, side: 1 }] });
    const r = await exec(page(b), enter());
    assert.equal(r.ok, false); assert.match(r.error, /position/);
    assert.equal(b.placed.length, 0);
  },

  async enter_refuses_when_a_buy_is_working() {
    for (const status of [6, 4]) {
      const b = fakeBroker({ orders: [{ id: 'o', symbol: SYM, side: 1, type: 2, qty: 1, status }] });
      const r = await exec(page(b), enter());
      assert.equal(r.ok, false); assert.match(r.error, /working/);
      assert.equal(b.placed.length, 0);
    }
  },

  async enter_refuses_any_qqq_option_already_held_or_being_bought() {
    const other = 'OPRA:QQQ261130P655.0';
    const cases = [{ positions: [{ id: 'p', symbol: other, qty: 2, side: 1 }] },
                   { orders: [{ id: 'o', symbol: other, side: 1, type: 2, qty: 1, status: 6 }] },
                   { orders: [{ id: 'o', symbol: 'OPRA:QQQ261201C660.0', side: 1, type: 2, qty: 1, status: 4 }] }];
    for (const c of cases) {
      const b = fakeBroker(c);
      const r = await exec(page(b), enter());
      assert.equal(r.ok, false, JSON.stringify(c)); assert.match(r.error, /QQQ option/);
      assert.equal(b.placed.length, 0);
    }
    const sol = 'COINBASE:SOLUSD';  // on paper the test symbol counts as the same trade
    const b = fakeBroker({ id: 'Paper', positions: [{ id: 'p', symbol: sol, qty: 1, side: 1 }] });
    const r = await exec(page(b), enter({ test_symbol: sol }));
    assert.equal(r.ok, false); assert.equal(b.placed.length, 0);
  },

  async enter_refuses_any_expiry_but_today() {
    for (const symbol of ['OPRA:QQQ261127C656.0', 'OPRA:QQQ261201C656.0']) {
      const b = fakeBroker();
      const r = await exec(page(b), enter({ symbol }));
      assert.equal(r.ok, false, symbol); assert.match(r.error, /today/);
      assert.equal(b.placed.length, 0);
    }
    // the day is New York's: 03:00 UTC on 1 Dec is still 30 Nov (22:00) there, so the expiry
    // matches and only the 15:30 cutoff refuses
    const b = fakeBroker();
    const r = await exec(page(b, Date.parse('2026-12-01T03:00:00Z')), enter());
    assert.equal(r.ok, false); assert.match(r.error, /15:30/);
  },

  async enter_refuses_from_1530_new_york() {
    for (const [at, ok] of [['2026-11-30T20:29:00Z', true], ['2026-11-30T20:30:00Z', false], ['2026-11-30T20:45:00Z', false]]) {
      const b = fakeBroker();
      const r = plain(await exec(page(b, Date.parse(at)), enter()));
      assert.equal(r.ok, ok, at); assert.equal(b.placed.length, ok ? 3 : 0, at);
    }
    const sol = 'COINBASE:SOLUSD';  // the paper test symbol has no expiry, but the clock still applies
    const b = fakeBroker({ id: 'Paper' });
    const r = await exec(page(b, Date.parse('2026-11-30T20:30:00Z')), enter({ symbol: sol, test_symbol: sol }));
    assert.equal(r.ok, false); assert.equal(b.placed.length, 0);
  },

  async enter_refuses_before_0930_new_york() {
    for (const [at, ok] of [['2026-11-30T14:29:00Z', false], ['2026-11-30T14:30:00Z', true]]) {
      const b = fakeBroker();
      const r = plain(await exec(page(b, Date.parse(at)), enter()));
      assert.equal(r.ok, ok, at); assert.equal(b.placed.length, ok ? 3 : 0, at);
      if (!ok) assert.match(r.error, /09:30/);
    }
    const sol = 'COINBASE:SOLUSD';  // the paper test symbol has no expiry, but the clock still applies
    const b = fakeBroker({ id: 'Paper' });
    const r = await exec(page(b, Date.parse('2026-11-30T14:29:00Z')), enter({ symbol: sol, test_symbol: sol }));
    assert.equal(r.ok, false); assert.equal(b.placed.length, 0);
  },

  async enter_refuses_at_or_after_exit_by() {
    for (const [exit_by, ok] of [[NOW - 1, false], [NOW, false], [NOW + 60000, true], [null, true]]) {
      const b = fakeBroker();
      const r = plain(await exec(page(b), enter({ exit_by })));
      assert.equal(r.ok, ok, String(exit_by)); assert.equal(b.placed.length, ok ? 3 : 0);
    }
  },

  async enter_refuses_bad_symbol() {
    for (const symbol of ['NASDAQ:QQQ', 'OPRA:SPY261130C600.0', 'OPRA:QQQ261130X656.0', 'COINBASE:SOLUSD']) {
      const b = fakeBroker();
      const r = await exec(page(b), enter({ symbol }));
      assert.equal(r.ok, false, symbol); assert.equal(b.placed.length, 0);
    }
  },

  async enter_refuses_four_legs() {
    for (const legs of [[{ tp: null, stop: 2 }], [...LEGS3, { tp: null, stop: 2.24 }]]) {
      const b = fakeBroker();
      const r = await exec(page(b), enter({ legs }));
      assert.equal(r.ok, false); assert.equal(b.placed.length, 0);
    }
  },

  async enter_refuses_bad_prices_and_sells() {
    for (const extra of [{ side: -1 }, { legs: [{ tp: 2.9, stop: 0 }, { tp: null, stop: 2 }] },
                         { legs: [{ tp: 1.9, stop: 2 }, { tp: null, stop: 2 }] }]) {
      const b = fakeBroker();
      const r = await exec(page(b), enter(extra));
      assert.equal(r.ok, false, JSON.stringify(extra)); assert.equal(b.placed.length, 0);
    }
  },

  async enter_refuses_a_broker_not_allowed() {
    const b = fakeBroker({ id: 'IBKR' });
    const r = await exec(page(b), enter(), ['paper']);
    assert.equal(r.ok, false); assert.match(r.error, /not allowed/);
    assert.equal(b.placed.length, 0);
  },

  async test_symbol_only_on_paper() {
    const sol = 'COINBASE:SOLUSD';
    const paper = fakeBroker({ id: 'Paper' });
    const r1 = plain(await exec(page(paper), enter({ symbol: sol, test_symbol: sol })));  // Paper merges brackets: refused
    assert.equal(r1.ok, false); assert.match(r1.error, /merges brackets/); assert.equal(paper.placed.length, 0);
    const ibkr = fakeBroker({ id: 'IBKR' });
    const r2 = await exec(page(ibkr), enter({ symbol: sol, test_symbol: sol }));
    assert.equal(r2.ok, false); assert.equal(ibkr.placed.length, 0);
    const paper2 = fakeBroker({ id: 'Paper' });  // the test symbol never lets a different symbol through
    const r3 = await exec(page(paper2), enter({ symbol: 'COINBASE:BTCUSD', test_symbol: sol }));
    assert.equal(r3.ok, false); assert.equal(paper2.placed.length, 0);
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

  async cancel_takes_a_buy_only_when_it_is_one_of_my_entry_orders() {
    const orders = [{ id: 'e1', symbol: SYM, side: 1, type: 2, qty: 1, status: 6 },
                    { id: 'his', symbol: SYM, side: 1, type: 1, qty: 1, limitPrice: 2, status: 6 }];
    const b = fakeBroker({ orders });
    const cancelled = [];
    b.cancelOrder = async (id) => { cancelled.push(id); return true; };
    const ctx = page(b);
    const ok = plain(await exec(ctx, { cmd: 'cancel', req: 'c1', id: 'e1', symbol: SYM, entry_ids: ['e1', 'e2'] }));
    assert.equal(ok.ok, true);
    for (const cmd of [{ id: 'his', entry_ids: ['e1', 'e2'] }, { id: 'e1' }, { id: 'e1', entry_ids: 'e1' },
                       { id: 'e1', entry_ids: ['e1'], symbol: 'OPRA:QQQ261130P655.0' }]) {
      const r = await exec(ctx, { cmd: 'cancel', req: 'c2', symbol: SYM, ...cmd });
      assert.equal(r.ok, false, JSON.stringify(cmd));
    }
    assert.deepEqual(cancelled, ['e1']);
  },

  async transport_failure_on_enter_is_unsure() {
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
    assert.equal(r.ok, false); assert.ok(!r.unsure); assert.match(r.error, /position/);
    assert.equal(b.placed.length, 0);
    const ok = await run({ Runtime: { evaluate: async ({ expression }) => ({ result: { value: plain(await vm.runInContext(expression, page(fakeBroker()))) } }) } }, enter(), ['ibkr']);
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
