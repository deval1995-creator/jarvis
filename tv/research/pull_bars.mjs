// Pull as much bar history as TradingView Desktop will load for the chart already showing a symbol,
// for offline strategy research. Read-only apart from the chart's timeframe, which is put back after.
// It never changes a chart's symbol.
//
//   node tv/research/pull_bars.mjs <SYMBOL> <timeframe> <out.json> [maxBars]
//   e.g. node tv/research/pull_bars.mjs NASDAQ:QQQ 1 qqq_1m.json 400000

const BRIDGE = (process.env.JARVIS_TV_MCP || 'C:/Users/deval/OneDrive/Desktop/Tempo_Automation/tradingview-mcp-main').split('\\').join('/');
const { createRequire } = await import('node:module');
const CDP = createRequire(`${BRIDGE}/package.json`)('chrome-remote-interface');
const fs = await import('node:fs');

const [symbol, timeframe, out, maxBars = '400000'] = process.argv.slice(2);
const tabs = (await (await fetch('http://127.0.0.1:9222/json/list')).json())
  .filter((t) => t.type === 'page' && /tradingview\.com\/chart\//.test(t.url));

async function inPage(c, fn, arg) {
  const r = await c.Runtime.evaluate({ expression: `(${fn})(${JSON.stringify(arg)})`, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(String(r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
}

async function pull({ symbol, timeframe, maxBars }) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const a = window.TradingViewApi;
  let idx = -1;
  for (let i = 0; i < a.chartsCount(); i++) { try { if (a.chart(i).symbol() === symbol) { idx = i; break; } } catch {} }
  if (idx < 0) return { error: `no chart shows ${symbol}` };
  const c = a.chart(idx), was = c.resolution();
  if (was !== timeframe) await new Promise((r) => { c.setResolution(timeframe, r); setTimeout(r, 15000); });
  const s = c._chartWidget.model().mainSeries();
  const loading = () => { try { const v = s.isLoading(); return v && typeof v === 'object' && 'value' in v ? !!v.value() : !!v; } catch { return false; } };
  for (let i = 0; i < 60 && (loading() || s.bars().size() === 0); i++) await sleep(250);
  await sleep(1500);
  let stale = 0;
  for (let k = 0; k < 400 && s.bars().size() < maxBars && stale < 4; k++) {
    const before = s.bars().size();
    try { s.requestMoreData(5000); } catch { break; }
    for (let i = 0; i < 60; i++) { await sleep(250); if (s.bars().size() > before && !loading()) break; }
    stale = s.bars().size() === before ? stale + 1 : 0;
  }
  const l = s.bars(), bars = [];
  for (let i = l.firstIndex(); i <= l.lastIndex(); i++) { const v = l.valueAt(i); if (v) bars.push(v.slice(0, 6)); }
  if (was !== timeframe) await new Promise((r) => { c.setResolution(was, r); setTimeout(r, 15000); });
  return { symbol, timeframe, restored: was, bars };
}

let result = { error: 'no TradingView chart tab' };
for (const t of tabs) {
  const c = await CDP({ host: '127.0.0.1', port: 9222, target: t.id });
  await c.Runtime.enable();
  try {
    result = await inPage(c, pull.toString(), { symbol, timeframe, maxBars: Number(maxBars) });
  } finally { await c.close(); }
  if (!result.error) break;
}
fs.writeFileSync(out, JSON.stringify(result));
console.log(result.error || `${result.bars.length} bars, ${new Date(result.bars[0][0] * 1000).toISOString()} .. ${new Date(result.bars.at(-1)[0] * 1000).toISOString()}`);
process.exit(0);
