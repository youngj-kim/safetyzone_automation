const test = require("node:test");
const assert = require("node:assert/strict");
const { summarize, render } = require("../dashboard/monitor-status.js");
const now = Date.parse("2026-12-23T08:00:00Z");
const date = new Date(now - 3600000).toISOString();
const attempt = (conclusion, status = "completed") => ({
  id: 123, status, conclusion, updated_at: date, started_at: date,
  failed_stages: ["database_audit", "history_export"],
});
const feed = (runs, generated_at = date) => ({schema_version: 1, available: true, runs, generated_at});
test("six DB failures surface even when database export is absent", () => {
  const result = summarize(feed(Array(6).fill(attempt("failure"))), now);
  assert.equal(result.kind, "failed");
  assert.deepEqual(result.counts, {success: 0, failed: 6, pending: 0});
});
test("pending jobs, recovery and unknown/stale status are distinct", () => {
  assert.equal(summarize(feed([attempt(null, "queued")]), now).kind, "pending");
  assert.equal(summarize(feed([attempt("success")]), now).kind, "success");
  assert.equal(summarize(feed([]), now).kind, "unknown");
  assert.equal(summarize(null, now).kind, "unknown");
  assert.equal(summarize(feed([attempt("success")], "2026-12-20T00:00:00Z"), now).kind, "stale");
  assert.equal(summarize(feed([{...attempt("success"), updated_at: "2026-12-20T00:00:00Z"}]), now).kind, "stale");
});
test("render displays failure stages and uses the fixed GitHub link", () => {
  const doc = {createElement: tag => ({tag})};
  const node = {ownerDocument: doc, dataset: {}, children: [],
    replaceChildren() { this.children = []; }, append(e) { this.children.push(e); }};
  render(node, feed([attempt("failure")]), "ko", now);
  assert.equal(node.dataset.health, "failed");
  assert(node.children.map(c => c.textContent).join(" ").includes("DB 연결·점검 · 이력 내보내기"));
  assert(node.children.some(c => c.href === "https://github.com/youngj-kim/safetyzone_automation/actions/runs/123"));
  render(node, feed([attempt("failure")]), "en", now);
  assert(node.children.map(c => c.textContent).join(" ").includes("DB connectivity/audit"));
  render(node, null, "ko", now);
  assert.equal(node.dataset.health, "unknown");
  assert(node.children.map(c => c.textContent).join(" ").includes("확인 불가"));
});
