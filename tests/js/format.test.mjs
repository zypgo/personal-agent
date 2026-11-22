process.env.TZ = "UTC";

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  agoLabel,
  bytesLabel,
  clip,
  clockTime,
  commandHints,
  dayKey,
  dayLabel,
  durationLabel,
  expiresIn,
  newClientId,
  pageTitle,
  parsePairing,
  parsePairingLink,
} from "../../src/personal_agent/channels/web/static/format.js";

const at = (iso) => Date.parse(iso) / 1000;

test("times are written the way the locale writes them", () => {
  assert.equal(clockTime(at("2026-11-15T14:05:00Z"), "en-GB"), "14:05");
  assert.match(clockTime(at("2026-11-15T14:05:00Z"), "en-US"), /^2:05\s?PM$/);
});

test("days are calendar days in the owner's own time", () => {
  assert.equal(dayKey(at("2026-11-15T23:59:00Z")), "2026-11-15");
  assert.equal(dayKey(at("2026-11-16T00:00:00Z")), "2026-11-16");
});

test("today, yesterday, then a date; the year only when it is not this one", () => {
  const now = at("2026-11-15T10:00:00Z");
  assert.equal(dayLabel(at("2026-11-15T00:01:00Z"), now, "en-GB"), "今天");
  assert.equal(dayLabel(at("2026-11-14T23:59:00Z"), now, "en-GB"), "昨天");
  assert.equal(dayLabel(at("2026-11-10T12:00:00Z"), now, "en-GB"), "Tue 10 Nov");
  // 逗号由 ICU 决定
  assert.match(dayLabel(at("2025-12-24T12:00:00Z"), now, "en-GB"), /^Wed,? 24 Dec 2025$/); // ICU decides the comma
});

test("yesterday is the day before even when the clocks changed", () => {
  // (the machine running the test is in UTC, so this checks the arithmetic, not a zone)
  // （运行测试的机器在 UTC 时区，所以这里检查的是算术，不是某个时区）
  const now = at("2026-03-29T00:30:00Z");
  assert.equal(dayLabel(at("2026-03-28T23:00:00Z"), now, "en-GB"), "昨天");
});

test("lengths of time", () => {
  assert.equal(durationLabel(0), "0:00");
  assert.equal(durationLabel(7.9), "0:07");
  assert.equal(durationLabel(125), "2:05");
  assert.equal(durationLabel(-5), "0:00");
});

test("sizes", () => {
  assert.equal(bytesLabel(900), "900 B");
  assert.equal(bytesLabel(12_345), "12 kB");
  assert.equal(bytesLabel(3_456_789), "3.5 MB");
});

test("how long until something expires", () => {
  assert.equal(expiresIn(100, 100), "已过期");
  assert.equal(expiresIn(90, 100), "已过期");
  assert.equal(expiresIn(145, 100), "45 秒");
  assert.equal(expiresIn(100 + 600, 100), "10 分钟");
  assert.equal(expiresIn(100 + 3 * 3600, 100), "3 小时");
  assert.equal(expiresIn(100 + 3 * 86400, 100), "3 天");
});

test("a pairing code is found in a link, in a fragment, or on its own", () => {
  const code = "Abcdefghijklmnopqrstuvwxyz012345";
  assert.equal(parsePairing(code), code);
  assert.equal(parsePairing(`  ${code}\n`), code);
  assert.equal(parsePairing(`http://127.0.0.1:8765/#pair=${code}`), code);
  assert.equal(parsePairing(`https://mac.tail1234.ts.net/#pair=${code}&x=1`), code);
  assert.equal(parsePairing(`#pair=${code}`), code);
  assert.equal(parsePairing(`Here you go: https://m.ts.net/#pair=${code} (valid 10 minutes)`), null);
  // 不在片段里，也不是单独的代码
  assert.equal(parsePairing(`pair=${code}`), null); // not in a fragment, not a bare code
});

test("pairing links validate the complete token, including terminal line wrapping", () => {
  const origin = "https://example.invalid", code = "x".repeat(43);
  const link = `${origin}/#pair=${code}`;
  assert.equal(parsePairingLink(link, origin), code);
  assert.equal(parsePairingLink(`${origin}/#pair=${code.slice(0,20)}\r\n${code.slice(20)}`, origin), code);
  for (const broken of [
    `${origin}/#pair=${code.slice(0,20)}`,
    `${origin}/#pair=${code.slice(0,20)} ${code.slice(20)}`,
    `${origin}/#pair=${code.slice(0,20)}%0A${code.slice(20)}`,
    `${origin}/#pair=${code.slice(0,20)}%20${code.slice(20)}`,
    `${link}!`, `${link}extra`, `${link}&pair=${"y".repeat(32)}`,
  ]) assert.equal(parsePairingLink(broken, origin), null, broken);
  assert.equal(parsePairingLink(`https://elsewhere.invalid/#pair=${code}`, origin), null);
  assert.equal(parsePairingLink(`https://user@example.invalid/#pair=${code}`, origin), null);
  assert.equal(parsePairingLink(code, origin), null, "a bare recovery code is never guessed to be a device link");
});

test("what is not a pairing code is not taken for one", () => {
  for (const bad of ["", "   ", null, undefined, "short", "has spaces in it, so no", "a".repeat(200), "<script>alert(1)</script>"]) {
    assert.equal(parsePairing(bad), null, String(bad));
  }
});

test("client ids are what the server accepts, and they differ", () => {
  const seen = new Set();
  for (let i = 0; i < 100; i++) {
    const id = newClientId();
    assert.match(id, /^[A-Za-z0-9_-]{8,64}$/);
    seen.add(id);
  }
  assert.equal(seen.size, 100);
  assert.equal(newClientId({ getRandomValues: (b) => b.fill(0xab) }), "ab".repeat(12));
});

test("command hints appear while a command word is being typed, and only then", () => {
  const names = (text) => commandHints(text).map(([name]) => name);
  assert.deepEqual(names("/"), ["/new", "/status", "/approvals", "/approve", "/deny", "/help"]);
  assert.deepEqual(names("/ap"), ["/approvals", "/approve"]);
  assert.deepEqual(names("/APP"), ["/approvals", "/approve"]);
  assert.deepEqual(names("/status"), []); // already typed in full / 已经完整输入
  // 有参数了：不再是一个单词
  assert.deepEqual(names("/approve 3"), []); // arguments: no longer a word
  assert.deepEqual(names("hello /ap"), []);
  assert.deepEqual(names(""), []);
});

test("clipping prefers the end of a word", () => {
  assert.equal(clip("short", 10), "short");
  assert.equal(clip("the quick brown fox jumps", 12), "the quick…");
  assert.equal(clip("abcdefghijklmnopqrstuvwxyz", 10), "abcdefghij…");
});

test("the tab is titled with the product; the agent's own name goes first and unread messages in front", () => {
  assert.equal(pageTitle(""), "栖序");
  assert.equal(pageTitle(undefined), "栖序");
  assert.equal(pageTitle("Sam"), "Sam · 栖序");
  // 以产品命名的智能体，不会说两遍
  assert.equal(pageTitle("栖序"), "栖序"); // an agent named after the product is not said twice
  assert.equal(pageTitle("Sam", 3), "(3) Sam · 栖序");
  assert.equal(pageTitle("", 2), "(2) 栖序");
});

test("how long ago is said in a person's words and only for what is recent", () => {
  const now = 1_000_000;
  assert.equal(agoLabel(now - 5, now), "刚刚");
  assert.equal(agoLabel(now - 59, now), "刚刚");
  assert.equal(agoLabel(now - 60, now), "1 分钟前");
  assert.equal(agoLabel(now - 59 * 60, now), "59 分钟前");
  assert.equal(agoLabel(now - 3600, now), "1 小时前");
  assert.equal(agoLabel(now - 86399, now), "23 小时前");
  assert.equal(agoLabel(now - 86400 * 3, now), "3 天前");
  assert.equal(agoLabel(now - 86400 * 30, now), "30 天前");
  // Too old to matter, from the future, or not a time at all: nothing is better than a wrong word.
  // 太旧而不重要、来自未来、或者根本不是时间：什么都不说，比说错好。
  assert.equal(agoLabel(now - 86400 * 31, now), "");
  assert.equal(agoLabel(now + 3600, now), "");
  // 快了几秒的时钟，不算错
  assert.equal(agoLabel(now + 30, now), "刚刚"); // a clock a few seconds ahead is not a mistake
  for (const odd of [undefined, null, NaN, Infinity, "soon"]) assert.equal(agoLabel(odd, now), "");
  assert.equal(agoLabel(now, NaN), "");
});
