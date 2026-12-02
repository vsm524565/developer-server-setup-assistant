import { test } from "node:test";
import assert from "node:assert/strict";
import { batchPage, formPage } from "../src/batches.mjs";

const me = { user: "alice", csrf: "test-csrf" };
const plan = { plan_id: "plan", target_id: "web1", package_manager: "apt", operation: "install",
  host_key: "SHA256:test", created_at: "now", all_or_nothing: false, plan_hash: "sha256:bound",
  steps: [{ component: "panel", action: "INSTALL", variant: "apt", reasons: ["<script>unsafe</script>"] }] };
const batch = { batch_id: "0123456789abcdef", state: "planned", plans: [plan],
  confirm: [{ name: "panel", verb: "install this control panel", warnings: ["Not reversible"] }],
  release_refused: false, jobs: [] };

test("release batch form has native form submission and no draft opt-in", () => {
  const result = String(formPage(me, "0.5.0", { testing: false, servers: [{target_id: "web1", host: "<host>"}],
    components: [{id: "nginx", name: "Nginx"}], operations: ["install"] }));
  assert.match(result, /action="\/plan"/);
  assert.match(result, /name="csrf" value="test-csrf"/);
  assert.match(result, /&lt;host&gt;/);
  assert.doesNotMatch(result, /name="allow_draft"/);
});

test("planned batch keeps per-plan hash, typed confirmation and escaping", () => {
  const result = String(batchPage(me, "0.5.0", batch));
  assert.match(result, /sha256:bound/);
  assert.match(result, /name="name_panel"/);
  assert.match(result, /name="reviewed"/);
  assert.match(result, /&lt;script&gt;unsafe&lt;\/script&gt;/);
  assert.doesNotMatch(result, /<script>unsafe/);
  assert.doesNotMatch(result, /Apply server by server/);
});

test("release-refused batch offers neither approval nor apply", () => {
  const result = String(batchPage(me, "0.5.0", { ...batch, release_refused: true, refusal: "Testing plan refused" }));
  assert.match(result, /Testing plan refused/);
  assert.doesNotMatch(result, /Approve batch|Apply server by server/);
});

test("approved batch offers sequential apply and completed batch does not", () => {
  assert.match(String(batchPage(me, "0.5.0", { ...batch, state: "approved" })), /Apply server by server/);
  assert.doesNotMatch(String(batchPage(me, "0.5.0", { ...batch, state: "finished", jobs: ["run1"] })), /Approve batch|Apply server by server/);
  assert.match(String(batchPage(me, "0.5.0", { ...batch, state: "finished", jobs: ["run1"] })), /href="\/jobs\/run1"/);
});
