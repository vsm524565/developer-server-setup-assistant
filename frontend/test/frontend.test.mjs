import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { createFrontend, configFromEnv } from "../src/server.mjs";
import { html, raw, escape } from "../src/html.mjs";

const dir = mkdtempSync(path.join(tmpdir(), "dssa-frontend-"));
const socket = path.join(dir, "bridge.sock");
writeFileSync(path.join(dir, "style.css"), "body{}");
writeFileSync(path.join(dir, "app.js"), "// js");

// --- a fake bridge: one user, sessions, CSRF and the forced change ----------
const state = { sessions: new Map(), mustChange: false, password: "correct horse battery", calls: [],
  servers: [{ target_id: "web1", host: "<b>192.0.2.1</b>" }], testing: false,
  workspace: { flash: null, temporary: [], pending: [] }, apps: null };
const PLAN = "0123abcd-0000-4000-8000-00000000beef";
const PLAN_VIEW = {
  historical: false, plan_id: PLAN, target_id: "web1", package_manager: "apt", operation: "install",
  all_or_nothing: false, host_key: "SHA256:k", created_at: "t",
  steps: [{ component: "nginx", action: "INSTALL", variant: "apt-os", reasons: ["<r>"] }],
  runnable: ["nginx"], changes: ["nginx"], skipped: [], held: [], already_run: null, issues: [],
  nothing_runnable: false, release_refused: false, control: "approve", approved_by: null,
  confirm: [{ name: "nginx", what: "install <nginx>", warnings: ["<careful>"] }], started: false,
};
const APPS = {
  target_id: "web1", host: "192.0.2.1", lab: false, temporary: null, testing: false,
  record_known: true, unavailable: null, recorded: { git: "adopted" }, managed: {},
  categories: { tool: "Tools", webserver: "Web servers" },
  operations: [{ id: "install", label: "Install" }, { id: "adopt", label: "Adopt (let DSSA manage it)" },
    { id: "update", label: "Update" }, { id: "remove", label: "Remove" }],
  max_selected: 25,
  catalog: [
    { id: "git", name: "Git", description: "Version control <b>", category: "tool", label: "Tools", draft: false, panels: "any" },
    { id: "nginx", name: "nginx", description: "", category: "webserver", label: "Web servers", draft: false, panels: "any" },
  ],
};
state.apps = APPS;
state.plan = PLAN_VIEW;
function me(token) {
  const s = state.sessions.get(token);
  return { user: "alice", must_change: s.mustChange, csrf: s.csrf, version: "0.5.0",
    mode: state.testing ? "testing" : "release" };
}
const bridge = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    const json = (status, value) => { res.writeHead(status, { "Content-Type": "application/json" }); res.end(JSON.stringify(value)); };
    const value = body ? JSON.parse(body) : {};
    state.calls.push({ method: req.method, url: req.url, headers: req.headers, body: value });
    if (req.method === "POST" && req.url === "/api/login") {
      if (value.password !== state.password) return json(401, { error: "login_failed", message: "Wrong user name or password." });
      const token = `t${state.sessions.size + 1}`;
      state.sessions.set(token, { csrf: `c-${token}`, mustChange: state.mustChange });
      return json(200, { token, ...me(token) });
    }
    const token = (req.headers.authorization || "").replace("Bearer ", "");
    if (!state.sessions.has(token)) return json(401, { error: "session_expired", message: "Sign in again." });
    if (req.method === "POST" && req.headers["x-dssa-csrf"] !== state.sessions.get(token).csrf) {
      return json(403, { error: "csrf", message: "The form expired; reload the page." });
    }
    if (req.url === "/api/me") return json(200, me(token));
    if (req.url === "/api/logout") { state.sessions.delete(token); return json(200, {}); }
    if (req.url === "/api/account/password") {
      if (value.new !== value.again) return json(400, { error: "refused", message: "The new passwords differ." });
      state.sessions.delete(token);
      const fresh = `t${state.sessions.size + 100}`;
      state.sessions.set(fresh, { csrf: `c-${fresh}`, mustChange: false });
      return json(200, { token: fresh, flash: "password_changed", ...me(fresh) });
    }
    if (state.sessions.get(token).mustChange) return json(403, { error: "password_change_required" });
    if (req.url === "/api/servers") return json(200, { servers: state.servers.map((s) => ({ ...s, ...(state.testing ? { lab: true } : {}) })) });
    if (req.url === "/api/jobs") return json(200, { jobs: [{ id: "j1", kind: "apply", target: "web1", user: "alice", plan_id: "p", code: null }] });
    if (req.url === "/api/workspace") return json(200, state.workspace);
    if (req.url === "/api/servers/web1/apps") return json(200, state.apps);
    if (req.url === "/api/servers/web1/plan") {
      if (value.operations.length !== 1) return json(400, { error: "refused", message: "Choose exactly one action.", issues: [] });
      if (value.components.includes("bad")) return json(400, { error: "refused", message: "Plan refused.", issues: ["<i>issue</i>"] });
      return json(200, { plan_id: "p-1" });
    }
    if (req.url === "/api/servers/scan") {
      state.scanned = value;
      if (value.name === "taken") return json(409, { error: "name_refused", values: { ...value, port: value.port }, segments: [["text", "<taken> is reserved. "], ["link", "/#pending-cleanup-heading", "Check cleanup"]] });
      return json(200, { pending: "abcd", host: value.host, port: 22, user: value.user, name: value.name, save: value.save,
        keys: [{ type: "ssh-ed25519", fingerprint: "SHA256:<fp>" }] });
    }
    if (req.url === "/api/servers/enrol") {
      state.enrolled = value;
      if (value.pending === "old") return json(400, { error: "refused", message: "The host key check expired; start again.", issues: [] });
      return json(200, { target_id: "web2", temporary: value.pending === "temp" });
    }
    if (req.url === "/api/servers/tmp1/end" || req.url === "/api/servers/tmp1/cleanup/retry") { state.ended = [req.url, value]; return json(200, {}); }
    if (req.url === "/api/batch") return json(200, {testing:false,servers:state.servers,components:[{id:"git",name:"Git"}],operations:["install"]});
    if (req.url === "/api/plan") {state.batchCreated=value;return json(200,{plan_id:PLAN});}
    if (req.url === `/api/plans/${PLAN}`) return json(200, state.plan);
    if (req.url === `/api/plans/${PLAN}/approve`) { state.approved = value; return json(200, {}); }
    if (req.url === `/api/plans/${PLAN}/apply`) return json(400, { error: "refused", message: "Apply refused: <expired>.", issues: [] });
    if (req.url === `/api/plans/${PLAN}/report`) return json(200, { job_id: "00112233aabbccdd" });
    if (req.url === `/api/plans/${PLAN}/share`) { state.shareBody=value;return json(200, { job_id: "00112233aabbccdd" }); }
    if (req.url === "/api/servers/web1/remove") {
      state.removeBody = value;
      if (value.confirm !== "web1") return json(400, { error: "refused", message: "Type web1 to confirm the removal; nothing was removed." });
      return json(200, {});
    }
    if (req.url === `/api/plans/${PLAN}/access`) { state.accessBody=value;return json(200, { job_id: "00112233aabbccdd" }); }
    if (req.url === "/api/jobs/00112233aabbccdd") return json(200, { id: "00112233aabbccdd", kind: "apply", plan_id: PLAN, target: "web1", user: "alice", can_stop:true });
    if (req.url.startsWith("/api/jobs/00112233aabbccdd/poll")) return json(200, { offset: 3, text: "<a>", running: true, exit_code: null, seen: req.url });
    if (req.url === "/api/jobs/00112233aabbccdd/stop") {state.stopRequested=true;return json(200,{stop_requested:true});}
    if (req.url === "/api/jobs/00112233aabbccdd/input") return json(200, { sent: true, line: value.line });
    if (req.url.startsWith("/api/jobs/")) return json(404, { error: "not_found", message: "No such run." });
    if (req.url === "/api/servers/web1") return json(200, { target_id: "web1", components: [{ id: "git", how: "adopted", recorded_at: "2026-12-01", packages: [{ package: "git", version: "2.43" }] }] });
    if (req.url.startsWith("/api/servers/")) return json(404, { error: "not_found", message: "No saved server named nosuch." });
    return json(404, { error: "not_found" });
  });
});

// --- a fake Python pages upstream ------------------------------------------
const upstreamSeen = [];
const upstream = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    upstreamSeen.push({ method: req.method, url: req.url, cookie: req.headers.cookie, body });
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "X-Upstream": "python",
      "X-Frame-Options": "DENY", "Cache-Control": "no-store" });
    res.end(`<p>python page ${req.url}</p>`);
  });
});

let frontend;
let base;

before(async () => {
  await new Promise((r) => bridge.listen(socket, r));
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  frontend = createFrontend({ bridgeSocket: socket, pagesUrl: `http://127.0.0.1:${upstream.address().port}`,
    staticDir: dir, secure: true, version: "0.5.0" });
  await new Promise((r) => frontend.listen(0, "127.0.0.1", r));
  base = `http://127.0.0.1:${frontend.address().port}`;
});

after(() => {
  frontend.close();
  bridge.close();
  upstream.close();
  rmSync(dir, { recursive: true, force: true });
});

async function get(p, cookie) {
  return fetch(base + p, { redirect: "manual", headers: cookie ? { cookie } : {} });
}
async function post(p, fields, cookie) {
  return fetch(base + p, { method: "POST", redirect: "manual", body: new URLSearchParams(fields).toString(),
    headers: { "content-type": "application/x-www-form-urlencoded", ...(cookie ? { cookie } : {}) } });
}
async function login(password = state.password) {
  const r = await post("/login", { user: "alice", password });
  return { r, cookie: (r.headers.get("set-cookie") || "").split(";")[0] };
}
async function loginWithCsrf() {
  const { cookie } = await login();
  return { cookie, csrf: csrfOf(await (await get("/servers", cookie)).text()) };
}
function csrfOf(page) {
  return /name="csrf" value="([^"]+)"/.exec(page)[1];
}

test("html escapes every value and keeps trusted fragments", () => {
  assert.equal(String(html`<p>${"<script>&\"'"}</p>`), "<p>&lt;script&gt;&amp;&quot;&#x27;</p>");
  assert.equal(String(html`<div>${html`<b>${"x<"}</b>`}${raw("<i>")}</div>`), "<div><b>x&lt;</b><i></div>");
  assert.equal(escape(null), "");
});

test("login sets a secure session cookie and lands on the workspace", async () => {
  const { r, cookie } = await login();
  assert.equal(r.status, 303);
  assert.equal(r.headers.get("location"), "/");
  const set = r.headers.get("set-cookie");
  for (const flag of ["HttpOnly", "SameSite=Strict", "Secure", "Path=/"]) assert.ok(set.includes(flag), flag);
  assert.match(cookie, /^dssa_session=t\d+$/);
});

test("a wrong password shows the bridge's message, 401", async () => {
  const { r } = await login("wrong password!!");
  assert.equal(r.status, 401);
  const page = await r.text();
  assert.ok(page.includes("Wrong user name or password."));
  assert.ok(page.includes("DSSA 0.5.0</footer>"));
});

test("security headers on every answer, including forwarded ones", async () => {
  for (const r of [await get("/login"), await get("/servers/web1/apps", (await login()).cookie)]) {
    assert.equal(r.headers.get("x-frame-options"), "DENY", "exactly one copy");
    assert.equal(r.headers.get("cache-control"), "no-store", "exactly one copy");
    assert.equal(r.headers.get("cache-control"), "no-store");
    assert.equal(r.headers.get("referrer-policy"), "no-referrer");
    assert.ok(r.headers.get("strict-transport-security"));
    assert.ok(!r.headers.get("content-security-policy").includes("unsafe-inline"));
  }
});

test("ported screens need a session", async () => {
  for (const p of ["/servers", "/jobs", "/servers/web1", "/account/password"]) {
    const r = await get(p);
    assert.equal(r.status, 303, p);
    assert.equal(r.headers.get("location"), "/login");
  }
});

test("saved servers, a server record and runs render escaped bridge data", async () => {
  const { cookie } = await login();
  const servers = await (await get("/servers", cookie)).text();
  assert.ok(servers.includes("&lt;b&gt;192.0.2.1&lt;/b&gt;"), "host escaped");
  assert.ok(!servers.includes(">Kind</th>"), "release: no Kind column");
  const record = await (await get("/servers/web1", cookie)).text();
  assert.ok(record.includes("<td>git</td><td>adopted</td>"));
  assert.ok(record.includes("git 2.43"));
  const runs = await (await get("/jobs", cookie)).text();
  assert.ok(runs.includes('<a href="/jobs/j1">j1</a>') && runs.includes("running"));
  const missing = await get("/servers/nosuch", cookie);
  assert.equal(missing.status, 404);
  const bad = await get("/servers/Bad%20Name", cookie);
  assert.equal(bad.status, 400);
});

test("testing mode shows the Kind column", async () => {
  state.testing = true;
  try {
    const { cookie } = await login();
    const page = await (await get("/servers", cookie)).text();
    assert.ok(page.includes(">Kind</th>") && page.includes("<td>lab</td>"));
  } finally {
    state.testing = false;
  }
});

test("a forced change allows only the password page and log out", async () => {
  state.mustChange = true;
  let cookie;
  try {
    const { r, cookie: c } = await login();
    cookie = c;
    assert.equal(r.headers.get("location"), "/account/password");
  } finally {
    state.mustChange = false;
  }
  for (const p of ["/servers", "/jobs", "/servers/web1"]) {
    assert.equal((await get(p, cookie)).headers.get("location"), "/account/password", p);
  }
  const page = await (await get("/account/password", cookie)).text();
  assert.ok(page.includes("Choose your own password before you continue"));
  assert.ok(!page.includes('href="/servers"'), "minimal nav while forced");
  assert.ok(page.includes('action="/logout"'));
});

test("password change forwards CSRF, rotates the cookie and refuses mismatches", async () => {
  const { cookie } = await login();
  const csrf = csrfOf(await (await get("/account/password", cookie)).text());
  const refused = await post("/account/password", { csrf, current: "x", new: "aaaaaaaaaaaaaa", again: "bbbbbbbbbbbbbb" }, cookie);
  assert.equal(refused.status, 400);
  const refusedPage = await refused.text();
  assert.ok(refusedPage.includes("The new passwords differ."));
  assert.ok(!refusedPage.includes("aaaaaaaaaaaaaa"), "never echoes a password");
  const ok = await post("/account/password", { csrf, current: state.password, new: "a brand new passphrase", again: "a brand new passphrase" }, cookie);
  assert.equal(ok.status, 303);
  const fresh = ok.headers.get("set-cookie").split(";")[0];
  assert.notEqual(fresh, cookie);
  assert.equal((await get("/servers", fresh)).status, 200);
  assert.equal((await get("/servers", cookie)).headers.get("location"), "/login", "old session ended");
  const call = state.calls.findLast((c) => c.url === "/api/account/password");
  assert.equal(call.headers["x-dssa-csrf"], csrf);
});

test("a wrong CSRF token is refused 403", async () => {
  const { cookie } = await login();
  const r = await post("/account/password", { csrf: "forged", current: "x", new: "y", again: "y" }, cookie);
  assert.equal(r.status, 403);
});

test("log out ends the bridge session and clears the cookie", async () => {
  const { cookie } = await login();
  const csrf = csrfOf(await (await get("/servers", cookie)).text());
  const r = await post("/logout", { csrf }, cookie);
  assert.equal(r.headers.get("location"), "/login");
  assert.ok(r.headers.get("set-cookie").includes("Max-Age=0"));
  assert.equal((await get("/servers", cookie)).headers.get("location"), "/login");
});

test("batch form and creation are native and forward only structured selections", async () => {
  const {cookie,csrf}=await loginWithCsrf();
  const page=await get("/batch",cookie);
  assert.equal(page.status,200);
  assert.equal(page.headers.get("x-dssa-served-by"),"frontend");
  assert.ok((await page.text()).includes('action="/plan"'));
  const r=await post("/plan",{csrf,targets:"web1",components:"git",operation:"install"},cookie);
  assert.equal(r.status,303);
  assert.equal(r.headers.get("location"),`/plans/${PLAN}`);
  assert.deepEqual(state.batchCreated,{targets:["web1"],components:["git"],operation:"install",all_or_nothing:false,allow_draft:false});
});

test("static files are served locally; others 404", async () => {
  assert.equal(await (await get("/static/style.css")).text(), "body{}");
  assert.equal((await get("/static/app.js")).headers.get("content-type"), "text/javascript; charset=utf-8");
  // A raw traversal path (no URL normalisation) never reads a file.
  const traversal = await new Promise((resolve) => {
    http.get({ host: "127.0.0.1", port: frontend.address().port, path: "/static/../package.json" }, (r) => {
      let body = "";
      r.on("data", (c) => (body += c));
      r.on("end", () => resolve(body));
    });
  });
  assert.ok(!traversal.includes("dssa-frontend"));
  assert.equal((await get("/static/secret.txt")).status, 404);
});

test("an oversized form is refused 413", async () => {
  const r = await post("/login", { user: "alice", password: "x".repeat(70 * 1024) });
  assert.equal(r.status, 413);
});

test("an unreachable bridge is a 502 page, not a crash", async () => {
  const other = createFrontend({ bridgeSocket: path.join(dir, "missing.sock"), pagesUrl: "http://127.0.0.1:9",
    staticDir: dir, secure: true, version: "0.5.0" });
  await new Promise((r) => other.listen(0, "127.0.0.1", r));
  try {
    const r = await fetch(`http://127.0.0.1:${other.address().port}/servers`, { redirect: "manual", headers: { cookie: "dssa_session=t1" } });
    assert.equal(r.status, 502);
    const forwarded = await fetch(`http://127.0.0.1:${other.address().port}/batch`, { redirect: "manual" });
    assert.equal(forwarded.status, 303, "anonymous native page requires login");
  } finally {
    other.close();
  }
});

test("configuration refuses a public listener or a non-loopback pages URL", () => {
  assert.throws(() => configFromEnv({ DSSA_FRONTEND_HOST: "0.0.0.0", DSSA_BRIDGE_SOCKET: "/s", DSSA_PAGES_URL: "http://127.0.0.1:1" }), /loopback/);
  assert.throws(() => configFromEnv({}), /DSSA_BRIDGE_SOCKET/);
  assert.throws(() => createFrontend({ bridgeSocket: socket, pagesUrl: "http://192.0.2.1:80", staticDir: dir, version: "x" }), /loopback/);
  const config = configFromEnv({ DSSA_BRIDGE_SOCKET: "/s", DSSA_PAGES_URL: "http://127.0.0.1:1" });
  assert.equal(config.host, "127.0.0.1");
  assert.equal(config.secure, true);
  assert.equal(configFromEnv({ DSSA_BRIDGE_SOCKET: "/s" }).bridgeSocket, "/s");
});

test("workspace is served by the frontend with the flash, temporary servers and pending cleanups", async () => {
  const { cookie } = await login();
  state.workspace = {
    flash: { css: "notice ok", role: "status", text: "Temporary access to <tmp1> was removed." },
    temporary: [{ target_id: "tmp1", host: "192.0.2.9", tag: "tag-1", expires: "10:00 UTC" }],
    pending: [{ target_id: "old1", host: "192.0.2.8", tone: "warn", chip: "Cleanup pending", text: "Key expires.",
      expiry: "09:00 UTC", tag: "tag-0", retry: true, disabled: false }],
  };
  const r = await get("/", cookie);
  assert.equal(r.headers.get("x-dssa-served-by"), "frontend");
  const page = await r.text();
  assert.ok(page.includes('<p class="notice ok" role="status" id="flash">Temporary access to &lt;tmp1&gt; was removed.</p>'));
  assert.ok(page.includes('action="/servers/tmp1/end"'));
  assert.ok(page.includes('name="connection" value="tag-1"'));
  assert.ok(page.includes('action="/servers/old1/cleanup/retry"'));
  assert.ok(page.includes("Pending access cleanup"));
  state.workspace = { flash: null, temporary: [], pending: [] };
  const plain = await (await get("/", cookie)).text();
  assert.ok(!plain.includes("This setup only") && !plain.includes("Pending access cleanup"));
});

test("applications: selection, filters and installed state from the bridge", async () => {
  const { cookie } = await login();
  const r = await get("/servers/web1/apps?sel=git&sel=nosuch&q=GIT&app=git", cookie);
  assert.equal(r.headers.get("x-dssa-served-by"), "frontend");
  const page = await r.text();
  assert.ok(page.includes('<span class="chip ok">Installed (adopted)</span>'));
  assert.ok(page.includes("Version control &lt;b&gt;"), "descriptions are escaped");
  assert.ok(page.includes('<span id="sel-count" tabindex="-1">1</span>'), "unknown selections dropped");
  assert.ok(page.includes('value="update" data-needs="1" required checked'), "installed selection defaults to update");
  assert.ok(!page.includes('value="nginx" data-id'), "nginx filtered out by the search");
  assert.ok(page.includes('<h2 id="selected-app" tabindex="-1">Git</h2>'));
  assert.ok(page.includes('<div id="draft-choice" hidden></div>'), "release: no draft choice");
  state.apps = { ...APPS, record_known: false, unavailable: "Could not log in..", recorded: {} };
  const down = await (await get("/servers/web1/apps", cookie)).text();
  assert.ok(down.includes("Installed state unavailable: Could not log in. Every action"));
  state.apps = APPS;
state.plan = PLAN_VIEW;
  assert.equal((await get("/servers/Bad%20Name/apps", cookie)).status, 400);
});

test("plan creation posts to the bridge and redirects to the plan", async () => {
  const { cookie, csrf } = await loginWithCsrf();
  let r = await post("/servers/web1/plan", { csrf, component: "git", operation: "install" }, cookie);
  assert.equal(r.status, 303);
  assert.equal(r.headers.get("location"), "/plans/p-1");
  const sent = state.calls.at(-1);
  assert.deepEqual(sent.body, { components: ["git"], operations: ["install"], allow_draft: false });
  r = await post("/servers/web1/plan", { csrf, component: "bad", operation: "install" }, cookie);
  assert.equal(r.status, 400);
  const page = await r.text();
  assert.ok(page.includes("<li>&lt;i&gt;issue&lt;/i&gt;</li>") && page.includes('href="/servers/web1/apps"'));
  r = await post("/servers/web1/plan", { csrf: "wrong", component: "git", operation: "install" }, cookie);
  assert.equal(r.status, 403);
});

test("plan page: the bridge decides, the frontend renders escaped controls", async () => {
  const { cookie, csrf } = await loginWithCsrf();
  const r = await get(`/plans/${PLAN}`, cookie);
  assert.equal(r.headers.get("x-dssa-served-by"), "frontend");
  const page = await r.text();
  assert.ok(page.includes('<p class="warn">&lt;careful&gt;</p><label>Type <b>nginx</b> to install &lt;nginx&gt;: <input name="name_nginx"'));
  assert.ok(page.includes('name="reviewed" value="1" required'));
  assert.ok(page.includes("<li>&lt;r&gt;</li>"));
  let p = await post(`/plans/${PLAN}/approve`, { csrf, name_nginx: "nginx", reviewed: "1", other: "x" }, cookie);
  assert.equal(p.headers.get("location"), `/plans/${PLAN}`);
  assert.deepEqual(state.approved, { names: { nginx: "nginx" }, reviewed: true });
  p = await post(`/plans/${PLAN}/apply`, { csrf }, cookie);
  assert.equal(p.status, 400);
  assert.ok((await p.text()).includes("Apply refused: &lt;expired&gt;."));
  p = await post(`/plans/${PLAN}/report`, { csrf }, cookie);
  assert.equal(p.headers.get("location"), "/jobs/00112233aabbccdd");
  state.plan = { ...PLAN_VIEW, historical: true, legacy: false, report: {state:"missing",rows:[],panels:[]} };
  const historical = await get(`/plans/${PLAN}`, cookie);
  assert.equal(historical.headers.get("x-dssa-served-by"), "frontend", "historical report is rendered natively");
  state.plan = { ...PLAN_VIEW, already_run: { status: "completed", outcomes: "cyberpanel: installed" }, report: {state:"missing",rows:[],panels:[]} };
  const ran = await get(`/plans/${PLAN}`, cookie);
  assert.equal(ran.headers.get("x-dssa-served-by"), "frontend", "completed report is rendered natively");
  p = await post(`/plans/${PLAN}/share`, { csrf, connection:"saved:web1" }, cookie);
  assert.deepEqual(state.shareBody,{connection:"saved:web1"});
  assert.equal(p.headers.get("location"), "/jobs/00112233aabbccdd", "the owner's new password link");
  p = await post(`/plans/${PLAN}/access`, { csrf, connection:"temp:abc" }, cookie);
  assert.equal(p.headers.get("location"), "/jobs/00112233aabbccdd", "the owner's panel access setup");
  assert.deepEqual(state.accessBody, { connection: "temp:abc" });
  state.plan = PLAN_VIEW;
  assert.equal((await get("/plans/not-a-plan", cookie)).headers.get("x-dssa-served-by"), "frontend");
});

test("run page, polling and terminal input", async () => {
  const { cookie, csrf } = await loginWithCsrf();
  const page = await (await get("/jobs/00112233aabbccdd", cookie)).text();
  assert.ok(page.includes('<pre id="terminal" data-job="00112233aabbccdd"></pre>'));
  const poll = await get("/jobs/00112233aabbccdd/poll?offset=7", cookie);
  assert.equal(poll.headers.get("content-type"), "application/json");
  const view = await poll.json();
  assert.equal(view.text, "<a>");
  assert.equal(view.seen, "/api/jobs/00112233aabbccdd/poll?offset=7");
  const missing = await get("/jobs/ffffffffffffffff/poll?offset=0", cookie);
  assert.equal(missing.status, 404);
  assert.deepEqual(await missing.json(), { error: "No such run." });
  assert.equal((await get("/jobs/ffffffffffffffff", cookie)).status, 404);
  const input = await post("/jobs/00112233aabbccdd/input", { csrf, line: "pw" }, cookie);
  assert.deepEqual(await input.json(), { sent: true, line: "pw" });
  assert.equal((await get("/jobs/00112233aabbccdd/poll?offset=0")).headers.get("location"), "/login");
});

test("add server: form, host-key scan, refusals and enrolment", async () => {
  const { cookie, csrf } = await loginWithCsrf();
  const form = await get("/servers/add", cookie);
  assert.equal(form.headers.get("x-dssa-served-by"), "frontend");
  const page = await form.text();
  assert.ok(page.includes('action="/servers/scan"') && !page.includes('name="lab"'), "release: no lab box");
  let r = await post("/servers/scan", { csrf, name: "web2", host: "192.0.2.2", port: "", user: "root", save: "1", lab: "1" }, cookie);
  assert.equal(r.status, 200);
  const scan = await r.text();
  assert.ok(scan.includes("<code>SHA256:&lt;fp&gt;</code>") && scan.includes('name="pending" value="abcd"'));
  assert.ok(scan.includes("Confirm key and save server"));
  assert.deepEqual(state.scanned, { name: "web2", host: "192.0.2.2", port: "", user: "root", lab: true, save: true });
  r = await post("/servers/scan", { csrf, name: "taken", host: "h", user: "u" }, cookie);
  assert.equal(r.status, 409);
  const refused = await r.text();
  assert.ok(refused.includes('<p class="notice error" role="alert" id="name-error">&lt;taken&gt; is reserved. <a href="/#pending-cleanup-heading">Check cleanup</a></p>'));
  assert.ok(refused.includes('value="taken" aria-invalid="true"'));
  r = await post("/servers/enrol", { csrf, pending: "temp", password: "pw", fingerprint: "SHA256:x" }, cookie);
  assert.equal(r.headers.get("location"), "/servers/web2/apps");
  assert.equal(state.enrolled.password, "pw");
  r = await post("/servers/enrol", { csrf, pending: "save", password: "pw", fingerprint: "SHA256:x" }, cookie);
  assert.equal(r.headers.get("location"), "/servers/web2");
  r = await post("/servers/enrol", { csrf, pending: "old", password: "pw", fingerprint: "x" }, cookie);
  assert.equal(r.status, 400);
  const expired = await r.text();
  assert.ok(expired.includes("The host key check expired") && !expired.includes("pw"));
  r = await post("/servers/tmp1/end", { csrf, connection: "tag-1" }, cookie);
  assert.equal(r.headers.get("location"), "/");
  assert.deepEqual(state.ended, ["/api/servers/tmp1/end", { connection: "tag-1" }]);
  r = await post("/servers/tmp1/cleanup/retry", { csrf, connection: "tag-0" }, cookie);
  assert.deepEqual(state.ended, ["/api/servers/tmp1/cleanup/retry", { connection: "tag-0" }]);
  assert.equal((await post("/servers/scan", { csrf: "bad", name: "x" }, cookie)).status, 403);
});

test("owner Stop form posts CSRF and redirects to the same run", async () => {
  const {cookie,csrf}=await loginWithCsrf();
  const p=await get("/jobs/00112233aabbccdd",cookie);
  assert.ok((await p.text()).includes('Stop run'));
  state.stopRequested=false;
  const refused=await post("/jobs/00112233aabbccdd/stop",{csrf:"wrong"},cookie);
  assert.equal(refused.status,403);assert.equal(state.stopRequested,false);
  const answer=await post("/jobs/00112233aabbccdd/stop",{csrf},cookie);
  assert.equal(answer.headers.get("location"),"/jobs/00112233aabbccdd");assert.equal(state.stopRequested,true);
});

test("a saved server can be removed after typing its name", async () => {
  const { cookie, csrf } = await loginWithCsrf();
  const list = await (await get("/servers", cookie)).text();
  assert.ok(list.includes('href="/servers/web1/remove"'));
  const page = await get("/servers/web1/remove", cookie);
  assert.equal(page.headers.get("x-dssa-served-by"), "frontend");
  const body = await page.text();
  assert.ok(body.includes('action="/servers/web1/remove"') && body.includes('name="confirm"'));
  assert.ok(body.includes("Nothing changes on the server itself"));
  let r = await post("/servers/web1/remove", { csrf, confirm: "web" }, cookie);
  assert.equal(r.status, 400);
  assert.ok((await r.text()).includes("Type web1 to confirm the removal"));
  r = await post("/servers/web1/remove", { csrf, confirm: "web1" }, cookie);
  assert.equal(r.headers.get("location"), "/servers");
  assert.deepEqual(state.removeBody, { confirm: "web1" });
  assert.equal((await post("/servers/web1/remove", { csrf: "bad", confirm: "web1" }, cookie)).status, 403);
  assert.equal((await get("/servers/Bad%20Name/remove", cookie)).status, 400);
});
