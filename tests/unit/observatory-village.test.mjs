import assert from "node:assert/strict";
import { test } from "node:test";

import { levelFor, measureMetrics, metricRegistry } from "../../frontend/assets/js/metric-registry.js";
import { buildVillage, chooseSide, diffMetric, switchThreshold } from "../../frontend/assets/js/village-model.js";
import { allocateSlots, layoutVillage } from "../../frontend/assets/js/village-layout.js";

const mib = 1024 * 1024;

test("等级含边界值，未知不参与等级，体能须同时满足两项阈值", () => {
  assert.equal(levelFor(null, "higher", [.60, .80, .95]), null);
  assert.equal(levelFor(0, "higher", [.60, .80, .95]), 1);
  assert.equal(levelFor(.80, "higher", [.60, .80, .95]), 3);
  assert.equal(levelFor(1, "lower", [5, 2, 1]), 4);
  assert.equal(levelFor([.75, 80], "lower", [[3, 256], [1.5, 128], [.75, 64]]), 3);
  assert.equal(levelFor([.75, null], "lower", [[3, 256], [1.5, 128], [.75, 64]]), null);
});

test("报告聚合区分零值和缺失，并按逻辑请求去重重试次数", () => {
  const measured = measureMetrics({ source: "dev001", outcome: { selected: 1, passed: 1 }, report: {
    model: { attempts: [
      { request_id: "a", retry_count: 0, first_content_seconds: null, cached_tokens: null, prompt_tokens: 10 },
      { request_id: "a", retry_count: 1, first_content_seconds: 4, cached_tokens: 0, prompt_tokens: 20 },
      { request_id: "a", retry_count: 2, first_content_seconds: 2, cached_tokens: 4, prompt_tokens: 10 },
      { request_id: "b", retry_count: 0, cached_tokens: 0, prompt_tokens: 0 },
    ] },
    tools: { calls: [
      { status: "denied", execution_error_type: null },
      { status: "succeeded" },
      { status: "succeeded", execution_error_type: null },
      { status: "failed", execution_error_type: "ExampleError" },
      { status: "failed", execution_error_type: null },
    ] },
    resources: [
      { cpu_seconds_known: .3, rss_bytes_sampled_peak: 128 * mib },
      { cpu_seconds_known: .5, rss_bytes_sampled_peak: 64 * mib, partial_intervals: 1 },
    ],
  } });
  const metric = (id) => measured.find(item => item.id === id);
  assert.equal(metric("pass").level, null);
  assert.equal(metric("first").value, 3);
  assert.equal(metric("cache").value, 4 / 30);
  assert.equal(metric("tools").value, .5);
  assert.equal(metric("tools").coverage, "已返回 4 次，2 次返回错误，1 次拒绝");
  assert.equal(metric("retries").value, 1);
  assert.equal(metric("retries").retriesCount, 2);
  assert.equal(metric("resources").level, null);
  assert.equal(metric("resources").measured, true);
  assert.match(metric("resources").display, /0.8 秒 \/ 128 MiB/);
  assert.equal(metric("stability").measured, false);
  assert.equal(diffMetric({ measured: false, level: null }, metric("resources")), "build");
  assert.equal(diffMetric({ measured: true, level: 3 }, metric("resources")), "same");
  assert.equal(diffMetric(metric("resources"), { measured: false, level: null }), "unmeasured");
});

test("同口径比较生成建造、升级与下降，单次运行无动画差异", () => {
  const tasks = [{ id: "T01", a: { status: "setup_error" }, b: { status: "passed" } }];
  const scope = { source: "benchmark", fixture: true, dataset_version: "draft", results: [{ task_id: "T01" }] };
  const before = { ...scope, run_id: "a", outcome: { selected: 1, passed: 0 }, report: { model: { attempts: [
    { first_content_seconds: .2 },
  ] } } };
  const after = { ...scope, run_id: "b", outcome: { selected: 1, passed: 1 }, report: { model: { attempts: [
    { first_content_seconds: 3, cached_tokens: 0, prompt_tokens: 8 },
  ] } } };
  const pair = buildVillage(tasks, before, after);
  const find = (id) => pair.metrics.find(item => item.id === id);
  assert.equal(find("cache").change, "build");
  assert.equal(find("cache").b.value, 0);
  assert.equal(find("pass").change, "upgrade");
  assert.equal(find("first").change, "decline");
  assert.equal(chooseSide(find("first"), find("first").threshold), "b");
  assert.equal(chooseSide(find("first"), find("first").threshold - .001), "a");
  assert.equal(find("first").threshold, switchThreshold("metric:first"));
  assert.notEqual(find("first").threshold, find("cache").threshold);
  assert.equal(pair.trees[0].threshold, switchThreshold("T01"));

  const single = buildVillage(tasks, null, after);
  assert.equal(single.compare, false);
  assert.ok(single.metrics.every(({ a, b, change }) => a === b && change === "same"));
  assert.equal(buildVillage(tasks, before, { ...after, fixture: false }).comparable, false);
});

test("追加至少 52 项指标时扩容，并保留原有指标槽位", () => {
  const ids = metricRegistry.map(item => item.id);
  const initial = layoutVillage(ids);
  const extra = Array.from({ length: 52 - ids.length }, (_, index) => `metric-${index}`);
  const tasks = Array.from({ length: 52 }, (_, index) => `T${index}`);
  const extended = layoutVillage([...ids, ...extra], tasks);
  for (const id of ids) assert.deepEqual(extended.metrics.get(id), initial.metrics.get(id));
  assert.equal(initial.width, 1);
  assert.equal(extended.width, 4);
  assert.equal(extended.metrics.size, 52);
  assert.equal(extended.trees.size, 52);
  assert.equal(layoutVillage(ids, tasks).width, 1);
  const collision = allocateSlots(["same", "different", "third"], 2);
  assert.equal(new Set(collision.values()).size, 3);
  assert.equal(collision.get("third"), 2 + allocateSlots(["third"], 2).get("third"));
});
