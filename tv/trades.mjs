// Jarvis's trade watcher: reads your broker positions and orders from TradingView Desktop.
//
// TradingView keeps its broker connection (Interactive Brokers) in the page, whether or not
// the trading panel is open. This listens to TradingView's own live feeds: the position
// service (fires on every P&L tick from the broker) and the quote stream for each open
// contract (the same last price TradingView shows). Any change is pushed out within ~150 ms;
// it also reads every 1 s as a backstop (every 300 ms while in a trade). One JSON line goes to
// stdout per change, plus a heartbeat every 20 s. It never clicks in TradingView.
//
// ORDERS: only when Deval has armed his trade rules (core/trade_rules.py) does the Core send
// commands on stdin, one JSON line each. Every command is checked here again, against the live
// account, before it goes to the broker: only the brokers in JARVIS_TRADES_BROKERS (default:
// paper), only SELL orders against a LONG position he holds, never more than he holds, stops
// and limits only (plus closing the position at market for the time exit). The one buy is `enter`
// (sent only after he confirms the HUD ticket): 2 or 3 single-contract market orders on a QQQ
// option expiring today, each with its own stop (and target), before 15:30 New York, and only
// when he holds no QQQ option and no QQQ option buy is working. Nothing else that buys, adds or reverses can pass. `watch` only streams quotes.
//
//   node tv/trades.mjs            watch (the Core runs this and reads the lines)
//   node tv/trades.mjs once       one snapshot, then exit

const BRIDGE = (process.env.JARVIS_TV_MCP || 'C:/Users/deval/OneDrive/Desktop/Tempo_Automation/tradingview-mcp-main').split('\\').join('/');
const { createRequire } = await import('node:module');
const CDP = createRequire(`${BRIDGE}/package.json`)('chrome-remote-interface');
const HOST = '127.0.0.1', PORT = Number(process.env.JARVIS_TV_PORT || 9222);
const IDLE_MS = 1000, IN_TRADE_MS = 300, HEARTBEAT_MS = 20000, RETRY_MS = 10000;
const BINDING = '__jarvisTradesPush';
const ALLOWED = (process.env.JARVIS_TRADES_BROKERS || 'paper').toLowerCase().split(',').map((x) => x.trim()).filter(Boolean);

// Runs inside TradingView: hooks TradingView's live feeds (idempotent). Listeners only record
// quotes and ping us (throttled); they never act on the account.
const LISTEN = `(() => {
  const api = window.TradingViewApi;
  const t = api && typeof api.trading === 'function' ? api.trading() : null;
  const ab = t && t._activeBroker;
  const b = ab && typeof ab.value === 'function' ? ab.value() : ab;
  const svc = t && t._positionService;
  if (!b || !svc) return false;
  const J = window.__jarvisTrades || (window.__jarvisTrades = { quotes: {}, subs: new Map(), timer: 0 });
  J.ping = () => { if (J.timer) return; J.timer = setTimeout(() => { J.timer = 0; try { window.${BINDING} && window.${BINDING}('1'); } catch {} }, 120); };
  if (J.svc !== svc) {
    try { J.svc && J.svc.positionUpdate().unsubscribe(J, J.onPos); J.svc && J.svc.positionsRemoved().unsubscribe(J, J.onPos); } catch {}
    J.onPos = () => J.ping();
    svc.positionUpdate().subscribe(J, J.onPos);
    svc.positionsRemoved().subscribe(J, J.onPos);
    J.svc = svc;
  }
  if (J.broker !== b) { J.subs.clear(); J.quotes = {}; J.broker = b; }
  return true;
})()`;

// Runs inside TradingView. Returns plain data only.
const SNAPSHOT = `(async () => {
  const api = window.TradingViewApi;
  const t = api && typeof api.trading === 'function' ? api.trading() : null;
  if (!t) return { status: 'loading' };
  const ab = t._activeBroker;
  const b = ab && typeof ab.value === 'function' ? ab.value() : ab;
  if (!b) return { status: 'no_broker' };
  let meta = {}; try { meta = b.metainfo() || {}; } catch {}
  const broker = meta.title || meta.id || 'broker';
  const st = b.connectionStatus();
  if (st !== 1) return { status: st === 2 ? 'connecting' : 'disconnected', broker };
  const num = (x) => (typeof x === 'number' && isFinite(x) ? x : null);
  const [positions, orders] = await Promise.all([b.positions(), b.orders()]);
  const svc = t._positionService;
  const J = window.__jarvisTrades;
  const live = (sym) => {  // the quote TradingView streams for this contract: last trade, else mid
    const q = J && J.quotes[sym];
    if (!q) return null;
    if (num(q.trade) !== null) return q.trade;
    return num(q.bid) !== null && num(q.ask) !== null ? +((q.bid + q.ask) / 2).toFixed(4) : null;
  };
  const open = (positions || []).filter((p) => p && p.qty).map((p) => {
    let pl = null;
    try { pl = num(svc.find(String(p.id))?.pl); } catch {}  // the P&L TradingView's own panel shows, live from the broker
    if (pl === null) pl = num(p.pl);
    return { id: String(p.id), symbol: p.symbol, name: p.symbolDisplayName || p.symbol, qty: Math.abs(p.qty),
             side: p.side === -1 ? 'short' : 'long', avg: num(p.avgPrice), pl, last: live(p.symbol) ?? num(p.last),
             bid: J && J.quotes[p.symbol] ? num(J.quotes[p.symbol].bid) : null };  // what he could sell at now: the trail follows it
  });
  const held = new Set(open.map((p) => p.symbol));
  const watched = J && J.watch ? new Set([...J.watch, 'NASDAQ:QQQ']) : new Set();  // the entry ticket's contracts
  if (J) {  // stream quotes for open contracts and watched ones only
    J.held = held;
    const want = new Set([...held, ...watched]);
    for (const sym of want) if (!J.subs.has(sym)) {
      // a tick on a held contract pushes a reading at once; watched ones are read on the next poll (1 s)
      const fn = (s, d) => { J.quotes[sym] = Object.assign(J.quotes[sym] || {}, d); if (J.held && J.held.has(sym)) J.ping(); };
      J.subs.set(sym, fn);
      try { b.subscribeRealtime(sym, fn); } catch {}
    }
    for (const [sym, fn] of [...J.subs]) if (!want.has(sym)) {
      try { b.unsubscribeRealtime(sym, fn); } catch {}
      J.subs.delete(sym); delete J.quotes[sym];
    }
  }
  const quotes = {};
  for (const sym of watched) {
    const q = (J && J.quotes[sym]) || {};
    quotes[sym] = { bid: num(q.bid), ask: num(q.ask), last: num(q.trade) };
  }
  const TYPE = { 1: 'limit', 2: 'market', 3: 'stop', 4: 'stop_limit' };
  const o = (orders || []).map((x) => ({
    id: String(x.id), symbol: x.symbol, name: x.symbolDisplayName || x.symbol, type: TYPE[x.type] || String(x.type),
    side: x.side === -1 ? 'sell' : 'buy', qty: num(x.qty), filled: num(x.filledQty), status: x.status,
    limit: num(x.limitPrice), stop: num(x.stopPrice), avg: num(x.avgPrice), parent: x.parentId ? String(x.parentId) : null,
    time: num(x.extra && x.extra.lastExecutionTime) }));
  const summary = {};
  try {
    for (const s of b.accountManagerInfo().summary || []) {
      const v = s.wValue && typeof s.wValue.value === 'function' ? s.wValue.value() : null;
      if (/daily/i.test(s.text)) summary.daily_pnl = num(v);
      else if (/unrealized/i.test(s.text)) summary.unrealized_pnl = num(v);
      else if (/net liq/i.test(s.text)) summary.net_liq = num(v);
    }
  } catch {}
  let account = null; try { account = b.currentAccount(); } catch {}
  return { status: 'ok', broker, broker_id: String(meta.id || ''), account, positions: open, quotes,
           working: o.filter((x) => x.status === 6 || x.status === 4),   // working or being placed
           fills: o.filter((x) => x.status === 2).sort((a, z) => (a.time || 0) - (z.time || 0)), ...summary };
})()`;

// Runs inside TradingView: one order command, checked against the live account first.
const EXEC = (cmd, allowed) => `(async (cmd, allowed) => {
  const api = window.TradingViewApi;
  const t = api && api.trading();
  const ab = t && t._activeBroker;
  const b = ab && typeof ab.value === 'function' ? ab.value() : ab;
  if (!b) return { ok: false, error: 'no broker' };
  if (cmd.cmd === 'watch') {  // quotes only: the snapshot streams these (plus QQQ) from now on
    const J = window.__jarvisTrades || (window.__jarvisTrades = { quotes: {}, subs: new Map(), timer: 0 });
    J.watch = (Array.isArray(cmd.symbols) ? cmd.symbols : []).filter((s) => typeof s === 'string' && s).slice(0, 10);
    return { ok: true };
  }
  const id = String((b.metainfo() || {}).id || '').toLowerCase();
  if (!allowed.some((a) => id.includes(a))) return { ok: false, error: 'broker ' + id + ' is not allowed for the rules' };
  if (b.connectionStatus() !== 1) return { ok: false, error: 'broker not connected' };
  const orders = await b.orders();
  const find = (oid) => orders.find((o) => String(o.id) === String(oid));
  if (cmd.cmd === 'cancel') {  // cancelling a sell order only ever reduces risk; allowed with or without a position
    const o = find(cmd.id);
    if (!o) return { ok: true, note: 'already gone' };
    // a BUY only when it's one of the rules' own unfilled entry orders (ids from the enter result)
    const entry = o.side === 1 && Array.isArray(cmd.entry_ids) && cmd.entry_ids.map(String).includes(String(o.id));
    if (o.symbol !== cmd.symbol || (o.side !== -1 && !entry)) return { ok: false, error: 'not a sell order or my entry on ' + cmd.symbol };
    const r = await b.cancelOrder(o.id);
    return { ok: r !== false };
  }
  const positions = await b.positions();
  if (cmd.cmd === 'enter') {  // the only BUY: 2-3 market orders of 1 contract, each with its own stop (and TP)
    const test = id.includes('paper') && typeof cmd.test_symbol === 'string' && cmd.test_symbol !== '' ? cmd.test_symbol : null;
    const opt = /^OPRA:QQQ(\\d{6})[CP]\\d+(\\.\\d+)?$/.exec(String(cmd.symbol));
    if (!opt && !(test !== null && cmd.symbol === test)) return { ok: false, error: 'entries are for QQQ options only, not ' + cmd.symbol };
    if (cmd.side !== 1) return { ok: false, error: 'entries are long only' };
    // TradingView Paper keeps ONE bracket per position (each new order's bracket replaces the last and covers the
    // whole position), so one-bracket-per-contract entries can't work there (seen live, 1 Dec 2026)
    if (id.includes('paper')) return { ok: false, error: 'TradingView Paper merges brackets into one per position, so split entries need IBKR' };
    // today's expiry only (the paper test symbol has none), never before 09:30 and never at or after 15:30 New York time
    // or the earlier exit time Python sends on an early-close day
    const now = Date.now();
    const ny = {};
    for (const p of new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: '2-digit', month: '2-digit',
      day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(now))) ny[p.type] = p.value;
    if (opt && opt[1] !== ny.year + ny.month + ny.day) return { ok: false, error: 'only an option expiring today can be entered' };
    if (Number(ny.hour) * 60 + Number(ny.minute) < 9 * 60 + 30) return { ok: false, error: 'too early to enter: before 09:30 New York' };
    if (Number(ny.hour) * 60 + Number(ny.minute) >= 15 * 60 + 30) return { ok: false, error: 'too late to enter: past 15:30 New York' };
    if (cmd.exit_by !== undefined && cmd.exit_by !== null && !(now < Number(cmd.exit_by))) return { ok: false, error: 'too late to enter: past the exit time' };
    const legs = cmd.legs;
    if (!Array.isArray(legs) || legs.length < 2 || legs.length > 3) return { ok: false, error: 'an entry is 2 or 3 contracts' };
    const price = (x) => typeof x === 'number' && isFinite(x) && x > 0;
    for (const l of legs) {
      if (!l || !price(l.stop) || !(l.tp === null || (price(l.tp) && l.tp > l.stop))) return { ok: false, error: 'bad stop or target' };
    }
    // one QQQ option trade at a time: any strike or expiry counts (and, on paper, the test symbol)
    const family = (s) => /^OPRA:QQQ/.test(String(s)) || (test !== null && s === test);
    if (positions.some((p) => family(p.symbol) && p.qty)) return { ok: false, error: 'already in a QQQ option position' };
    if (orders.some((o) => family(o.symbol) && o.side === 1 && (o.status === 6 || o.status === 4))) return { ok: false, error: 'a QQQ option buy is already working' };
    const before = new Set(orders.map((o) => String(o.id)));
    const results = await Promise.all(legs.map(async (l) => {
      const pre = { symbol: cmd.symbol, side: 1, qty: 1, type: 2, duration: { type: 'DAY' }, stopLoss: l.stop };
      if (l.tp !== null) pre.takeProfit = l.tp;
      try {
        const r = await b.placeOrder(pre);
        if (r === false) return { id: null, error: 'rejected by the broker' };
        const oid = r && (r.orderId || r.id);
        return { id: oid ? String(oid) : null, error: null };
      } catch (e) { return { id: null, error: String((e && e.message) || e).slice(0, 200) }; }
    }));
    // the broker accepted an order but didn't return its id: find it in the order list (a new market BUY on this
    // symbol), matched to its leg by the take-profit it carries (none for the runner)
    for (let k = 0; k < 30 && results.some((x) => !x.id && !x.error); k++) {
      await new Promise((res) => setTimeout(res, 100));
      const fresh = (await b.orders()).filter((o) => !before.has(String(o.id)) && o.symbol === cmd.symbol && o.side === 1 && o.type === 2);
      const taken = new Set(results.map((x) => x.id).filter(Boolean));
      legs.forEach((l, n) => {
        if (results[n].id || results[n].error) return;
        const m = fresh.find((o) => !taken.has(String(o.id)) &&
          (l.tp === null ? !(Number(o.takeProfit) > 0) : Math.abs(Number(o.takeProfit) - l.tp) < 0.005));
        if (m) { results[n].id = String(m.id); taken.add(String(m.id)); }
      });
    }
    const errors = results.map((x) => x.error);
    return { ok: errors.some((e) => e === null), ids: results.map((x) => x.id), errors };
  }
  const pos = positions.find((p) => p.symbol === cmd.symbol && p.qty);
  if (!pos) return { ok: false, error: 'no open position in ' + cmd.symbol };
  if (pos.side !== 1) return { ok: false, error: 'only long positions are managed' };
  const held = Math.abs(pos.qty);
  const q = Number(cmd.qty);
  if (!(q > 0) || q > held + 1e-9) return { ok: false, error: 'quantity ' + cmd.qty + ' vs ' + held + ' held' };
  const px = Number(cmd.price);
  // IBKR adds up every working sell order and rejects any that could leave him short, so never ask:
  // sell orders (other than the one being changed) plus this one must fit in what he holds.
  // A bracket's stop and TP (same parentId) cancel each other, so a bracket counts once, at its larger leg.
  const sells = orders.filter((o) => o.symbol === cmd.symbol && o.side === -1 && o.status === 6);
  // covered(): what the working sells add up to; covered(id, q): the same with order id changed to q.
  const covered = (id, q) => {
    const groups = new Map();
    for (const o of sells) {
      const left = String(o.id) === String(id) ? q : Math.abs(Number(o.qty) - Number(o.filledQty || 0));
      const key = o.parentId ? 'p' + o.parentId : 'o' + o.id;
      groups.set(key, Math.max(groups.get(key) || 0, left));
    }
    return [...groups.values()].reduce((n, v) => n + v, 0);
  };
  if (cmd.cmd === 'place') {
    if (!['limit', 'stop', 'market'].includes(cmd.kind)) return { ok: false, error: 'only limit, stop and market orders' };
    if (cmd.kind !== 'market' && !(px > 0)) return { ok: false, error: 'bad price' };
    if (covered() + q > held + 1e-9) return { ok: false, error: 'sell orders would add up to more than the ' + held + ' held' };
    const before = new Set(orders.map((o) => String(o.id)));
    const type = { limit: 1, market: 2, stop: 3 }[cmd.kind];
    const pre = { symbol: cmd.symbol, side: -1, qty: q, type, duration: { type: 'DAY' } };
    if (cmd.kind === 'limit') pre.limitPrice = px;
    if (cmd.kind === 'stop') pre.stopPrice = px;
    const r = await b.placeOrder(pre);
    if (r === false) return { ok: false, error: 'rejected by the broker' };
    let oid = r && (r.orderId || r.id);
    for (let i = 0; !oid && i < 30; i++) {  // find the new order if the broker didn't say
      await new Promise((res) => setTimeout(res, 100));
      const n = (await b.orders()).find((o) => !before.has(String(o.id)) && o.symbol === cmd.symbol && o.side === -1 && o.type === pre.type && o.qty === q);
      if (n) oid = n.id;
    }
    return { ok: true, id: oid ? String(oid) : null };
  }
  if (cmd.cmd === 'modify' && cmd.kind === 'limit') {  // a bracket's TP only
    const o = find(cmd.id);
    if (!o || o.status !== 6) return { ok: false, error: 'target order not working' };
    if (o.symbol !== cmd.symbol || o.side !== -1 || o.type !== 1 || !o.parentId) return { ok: false, error: 'only my bracket targets can be modified' };
    if (!(px > 0)) return { ok: false, error: 'bad price' };
    if (covered(o.id, q) > held + 1e-9) return { ok: false, error: 'sell orders would add up to more than the ' + held + ' held' };
    const r = await b.modifyOrder({ ...o, qty: q, limitPrice: px });
    return r === false ? { ok: false, error: 'rejected by the broker' } : { ok: true, id: String(o.id) };
  }
  if (cmd.cmd === 'modify') {
    const o = find(cmd.id);
    if (!o || o.status !== 6) return { ok: false, error: 'stop order not working' };
    if (o.symbol !== cmd.symbol || o.side !== -1 || (o.type !== 3 && o.type !== 4)) return { ok: false, error: 'only my sell stops can be modified' };
    if (!(px > 0)) return { ok: false, error: 'bad price' };
    if (covered(o.id, q) > held + 1e-9) return { ok: false, error: 'sell orders would add up to more than the ' + held + ' held' };
    const r = await b.modifyOrder({ ...o, qty: q, stopPrice: px });
    return r === false ? { ok: false, error: 'rejected by the broker' } : { ok: true, id: String(o.id) };
  }
  if (cmd.cmd === 'close') {
    if (covered() > 1e-9) return { ok: false, error: 'a stop is still working; cancel it first' };
    const r = await b.closePosition(pos.id, q < held ? q : undefined);
    return { ok: r !== false };
  }
  return { ok: false, error: 'unknown command' };
})(${JSON.stringify(cmd)}, ${JSON.stringify(allowed)})`;

let current = null;          // the live connection to TradingView
let pushNow = () => {};      // ask the watch loop for an immediate reading
let queue = Promise.resolve();

// One command on the page over connection `c`. EXEC's own answer (done, or refused by its checks before anything
// was placed) comes back as is. Once the command has gone to the page, a failure with no answer (CDP dropped or
// timed out, the page threw) is marked `unsure: true`: orders may have gone out, so an `enter` must not be read as
// refused (the Core keeps watching for its fills).
async function execOn(c, cmd, allowed) {
  if (!c) return { ok: false, error: 'not connected to TradingView' };  // nothing was sent
  try {
    const r = await c.Runtime.evaluate({ expression: EXEC(cmd, allowed), returnByValue: true, awaitPromise: true, timeout: 15000 });
    if (r.exceptionDetails) return { ok: false, unsure: true, error: String(r.exceptionDetails.exception?.description || r.exceptionDetails.text).split('\n')[0].slice(0, 300) };
    const v = r.result && r.result.value;
    if (!v || typeof v !== 'object') return { ok: false, unsure: true, error: 'no answer from TradingView' };
    return v;
  } catch (e) { return { ok: false, unsure: true, error: String((e && e.message) || e).slice(0, 300) }; }
}

function runCommand(cmd) {
  queue = queue.then(async () => {
    out({ ...(await execOn(current, cmd, ALLOWED)), type: 'result', req: cmd.req });
    pushNow();
  });
}

const out = (obj) => process.stdout.write(JSON.stringify({ at: Date.now(), ...obj }) + '\n');

async function connect() {
  const tabs = (await CDP.List({ host: HOST, port: PORT })).filter((t) => t.type === 'page' && /tradingview\.com\/chart/.test(t.url));
  if (!tabs.length) throw Object.assign(new Error('no chart tab'), { code: 'no_chart' });
  return CDP({ host: HOST, port: PORT, target: tabs[0].id });
}

async function listen(c, onPush) {
  try { await c.Runtime.addBinding({ name: BINDING }); } catch {}
  c.on('Runtime.bindingCalled', (e) => { if (e.name === BINDING) { if (process.env.JARVIS_TRADES_DEBUG) process.stderr.write('push\n'); onPush(); } });
  return c.Runtime.evaluate({ expression: LISTEN, returnByValue: true }).then((r) => r.result?.value === true).catch(() => false);
}

async function snapshot(c) {
  const r = await c.Runtime.evaluate({ expression: SNAPSHOT, returnByValue: true, awaitPromise: true, timeout: 10000 });
  if (r.exceptionDetails) return { status: 'error', error: String(r.exceptionDetails.exception?.description || r.exceptionDetails.text).slice(0, 300) };
  return r.result.value;
}

async function once() {
  let c;
  try { c = await connect(); out(await snapshot(c)); }
  catch (e) { out({ status: 'no_tv', error: e.message }); }
  finally { try { await c?.close(); } catch {} }
}

async function watch() {
  let last = '', lastAt = 0;
  for (;;) {
    let c;
    try {
      c = await connect();
      current = c;
      let closed = false, wake = null, pushed = false, hooked = false;
      c.on('disconnect', () => { closed = true; wake?.(); });
      await c.Runtime.enable();
      hooked = await listen(c, () => { pushed = true; wake?.(); });
      pushNow = () => { pushed = true; wake?.(); };
      while (!closed) {
        if (!hooked) hooked = (await c.Runtime.evaluate({ expression: LISTEN, returnByValue: true })).result?.value === true;
        else await c.Runtime.evaluate({ expression: LISTEN, returnByValue: true });  // re-hook if TradingView swapped the broker
        pushed = false;
        const s = await snapshot(c);
        const key = JSON.stringify(s);
        if (key !== last || Date.now() - lastAt > HEARTBEAT_MS) { out(s); last = key; lastAt = Date.now(); }
        const wait = s.positions && s.positions.length ? IN_TRADE_MS : IDLE_MS;
        if (!pushed) await new Promise((r) => { wake = r; setTimeout(r, wait); });
        wake = null;
      }
    } catch (e) {
      const s = { status: 'no_tv', error: e.code === 'no_chart' ? 'no chart open' : e.message };
      const key = JSON.stringify(s);
      if (key !== last || Date.now() - lastAt > HEARTBEAT_MS) { out(s); last = key; lastAt = Date.now(); }
    } finally { current = null; try { await c?.close(); } catch {} }
    await new Promise((r) => setTimeout(r, RETRY_MS));
  }
}

// Run by the Core: when the Core goes away (even killed), its end of the pipes closes; stop then.
process.stdout.on('error', () => process.exit(0));
if (process.argv[2] !== 'once' && !process.stdin.isTTY) {
  process.stdin.on('end', () => process.exit(0)); process.stdin.on('error', () => process.exit(0));
  const { createInterface } = await import('node:readline');
  createInterface({ input: process.stdin }).on('line', (line) => {  // order commands from the Core
    let cmd; try { cmd = JSON.parse(line); } catch { return; }
    if (cmd && cmd.req && cmd.cmd) runCommand(cmd);
  });
}

if (process.argv[2] === 'once') await once(); else await watch();
