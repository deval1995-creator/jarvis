// Tests for core/static/ticketlogic.js: the entry ticket's arithmetic (stop choices, dollar legs, the price bar,
// the 10 s countdown, the spread).   node tests/js/ticketlogic.test.mjs   (exits non-zero on any failure)

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const ctx = {};
vm.runInNewContext(readFileSync(new URL('../../core/static/ticketlogic.js', import.meta.url), 'utf8'), ctx);
const T = ctx.JarvisTicketLogic;
assert.ok(T, 'ticketlogic.js must set globalThis.JarvisTicketLogic');

let n = 0;
const test = (name, fn) => { fn(); n++; };
const plain = (x) => JSON.parse(JSON.stringify(x));

test('stop choices', () => {
  assert.deepEqual(plain(T.stopChoices(15)), [10, 15, 20]);
  assert.deepEqual(plain(T.stopChoices(12)), [10, 12, 15, 20]);
  assert.deepEqual(plain(T.stopChoices(null)), [10, 15, 20]);
});

test('dollar legs from a preview', () => {
  const l = T.legs({ ask: 3.16, stop: 2.69, pt1: 3.80, pt2: 4.43, risk: 94 });
  assert.equal(l.stop.usd, -94); assert.equal(l.a.usd, 64); assert.equal(l.b.usd, 127); assert.equal(l.entry.px, 3.16);
  assert.equal(l.stop.px, 2.69); assert.equal(l.a.px, 3.80); assert.equal(l.b.px, 4.43);
  assert.equal(T.legs({ ask: null, stop: null, pt1: null, pt2: null, risk: null }).a.usd, null);
});

test('bar positions', () => {
  const p = T.barPos({ ask: 3.16, stop: 2.69, pt1: 3.80, pt2: 4.43 });
  assert.equal(p.stop, 0); assert.equal(p.b, 1); assert.ok(p.entry > 0.26 && p.entry < 0.28, String(p.entry));
  assert.ok(p.a > p.entry && p.a < 1);
  assert.equal(T.barPos({ ask: 3, stop: 3, pt1: 3, pt2: 3 }), null);
  assert.equal(T.barPos({ ask: null, stop: 2.69, pt1: 3.8, pt2: 4.43 }), null);
});

test('countdown', () => {
  assert.deepEqual(plain(T.countdown(0, 0)), { left: 10, frac: 1 });
  assert.deepEqual(plain(T.countdown(0, 2500)), { left: 8, frac: 0.75 });
  assert.deepEqual(plain(T.countdown(0, 12000)), { left: 0, frac: 0 });
});

test('spread', () => {
  assert.equal(T.spread({ bid: 3.12, ask: 3.16 }), 0.04);
  assert.equal(T.spread({ bid: null, ask: 3.16 }), null);
  assert.equal(T.spread(null), null);
});

console.log(`ticketlogic: ${n} tests passed`);
