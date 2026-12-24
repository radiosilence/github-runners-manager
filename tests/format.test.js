import { test } from "node:test";
import assert from "node:assert/strict";
import { duration, groups, interval, reason } from "../mods/runners/format.js";

test("durations", () => {
  assert.deepEqual([-5, 59, 60, 3900, 90000].map(duration), ["<1m", "<1m", "1m", "1h 5m", "1d 1h"]);
});

test("groups name the repositories holding each system, busiest first", () => {
  const job = (repo, system, running) => ({ repo: `o/${repo}`, system, running });
  const found = groups([job("sando", "Linux", true), job("sando", "macOS", false), job("koan", "macOS", true), job("koan", "macOS", false)]);
  assert.deepEqual(
    found.map(({ jobs, ...rest }) => ({ ...rest, jobs: jobs.length })),
    [
      {
        system: "macOS",
        running: 1,
        queued: 2,
        repos: [
          { repo: "koan", count: 2 },
          { repo: "sando", count: 1 },
        ],
        jobs: 3,
      },
      { system: "Linux", running: 1, queued: 0, repos: [{ repo: "sando", count: 1 }], jobs: 1 },
    ],
  );
});

test("the reason for a queue", () => {
  assert.match(reason({ macos: { used: 5, slots: 5 }, starved: false }), /All 5 slots/);
  assert.match(reason({ macos: { used: 1, slots: 5 }, starved: true }), /4 of 5 slots are free/);
  assert.equal(reason({ macos: { used: 1, slots: 5 }, starved: false }), null);
});

test("checks are spaced out when the rate limit runs low", () => {
  assert.deepEqual([undefined, { left: null }, { left: 4000 }, { left: 999 }].map(interval), [30, 30, 30, 120]);
});
