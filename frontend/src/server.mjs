// DSSA Node.js frontend (0.5.0). The browser talks only to this server.
// Ported screens are rendered here from the bridge's JSON API (Unix socket);
// all browser pages are rendered here; the Python reference pages are not
// exposed through this frontend (docs/design/nodejs-frontend.md).
// No npm dependencies: Node 22 built-ins only.

import http from "node:http";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { bridgeClient, BridgeError } from "./bridge.mjs";
import * as pages from "./pages.mjs";
import * as workspace from "./workspace.mjs";
import * as plans from "./plans.mjs";
import * as reports from "./reports.mjs";
import * as batches from "./batches.mjs";
import * as servers from "./servers.mjs";

const COOKIE = "dssa_session";
const MAX_FORM = 64 * 1024;
const STATIC_TYPES = { "style.css": "text/css; charset=utf-8", "app.js": "text/javascript; charset=utf-8" };
const TARGET_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const PLAN_ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const JOB_ID_RE = /^[0-9a-f]{16}$/;
const PLAN_ACTIONS = new Set(["approve", "apply", "report", "resume", "share", "access"]);

// Native plan/run routes; unknown paths are rejected by the frontend.
function runScreen(method, parts) {
  if (parts[1] === "plans" && PLAN_ID_RE.test(parts[2] || "")) {
    return (method === "GET" && parts.length === 3) ||
      (method === "POST" && parts.length === 4 && PLAN_ACTIONS.has(parts[3]));
  }
  if (parts[1] === "jobs" && parts.length >= 3 && parts[2] !== "") {
    return (method === "GET" && parts.length === 3) || (method === "GET" && parts.length === 4 && parts[3] === "poll") ||
      (method === "POST" && parts.length === 4 && ["input", "stop"].includes(parts[3]));
  }
  return false;
}

export function securityHeaders(secure) {
  const headers = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; " +
      "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
  };
  if (secure) headers["Strict-Transport-Security"] = "max-age=31536000";
  return headers;
}

function tokenOf(req) {
  for (const part of (req.headers.cookie || "").split(";")) {
    const [name, ...rest] = part.trim().split("=");
    if (name === COOKIE) return rest.join("=") || null;
  }
  return null;
}

function readBody(req, limit = MAX_FORM) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    let tooLarge = false;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > limit) {
        // Keep reading (and dropping) the rest, so the client gets the 413.
        if (!tooLarge) reject(Object.assign(new Error("Request too large."), { status: 413 }));
        tooLarge = true;
        chunks.length = 0;
      } else {
        chunks.push(chunk);
      }
    });
    req.on("end", () => { if (!tooLarge) resolve(Buffer.concat(chunks)); });
    req.on("error", reject);
  });
}

export function createFrontend(config) {
  const call = bridgeClient(config.bridgeSocket);
  const version = config.version;
  const secure = config.secure !== false;
  // Accept old deployment settings, but no browser page is proxied there.
  if (config.pagesUrl) {
    const legacyPagesUrl = new URL(config.pagesUrl);
    if (legacyPagesUrl.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(legacyPagesUrl.hostname)) {
      throw new Error("The Python reference pages must be on a loopback http:// address.");
    }
  }
  const staticFiles = Object.fromEntries(Object.keys(STATIC_TYPES).map(
    (name) => [name, readFileSync(path.join(config.staticDir, name))]));

  // Every browser page is now rendered by this frontend.
  function send(res, status, body, extra = {}) {
    const data = Buffer.from(String(body));
    res.writeHead(status, { "Content-Type": "text/html; charset=utf-8", "Content-Length": data.length,
      "X-DSSA-Served-By": "frontend", ...securityHeaders(secure), ...extra });
    res.end(data);
  }

  function redirect(res, where, extra = {}) {
    res.writeHead(303, { Location: where, "Content-Length": 0, "X-DSSA-Served-By": "frontend",
      ...securityHeaders(secure), ...extra });
    res.end();
  }

  function cookie(value, expire = false) {
    const parts = [`${COOKIE}=${value}`, "Path=/", "HttpOnly", "SameSite=Strict"];
    if (secure) parts.push("Secure");
    if (expire) parts.push("Max-Age=0");
    return parts.join("; ");
  }

  async function session(req) {
    const token = tokenOf(req);
    if (!token) return { token: null, me: null };
    try {
      return { token, me: await call("GET", "/api/me", { token }) };
    } catch (error) {
      if (error instanceof BridgeError && error.status === 401) return { token: null, me: null };
      throw error;
    }
  }

  async function form(req) {
    return new URLSearchParams((await readBody(req)).toString("utf8"));
  }

  // --- ported screens ---------------------------------------------------------
  async function handle(req, res) {
    const url = new URL(req.url, "http://frontend.invalid");
    const route = `${req.method} ${url.pathname}`;
    const parts = url.pathname.split("/");

    if (req.method === "GET" && parts[1] === "static" && parts.length === 3) {
      const name = parts[2];
      if (!Object.hasOwn(staticFiles, name)) return send(res, 404, "");
      return send(res, 200, staticFiles[name], { "Content-Type": STATIC_TYPES[name] });
    }
    if (route === "GET /login") {
      const { me } = await session(req);
      return me ? redirect(res, "/") : send(res, 200, pages.loginPage(version));
    }
    if (route === "POST /login") {
      const fields = await form(req);
      try {
        const answer = await call("POST", "/api/login", { body: { user: fields.get("user") || "", password: fields.get("password") || "" } });
        return redirect(res, answer.must_change ? "/account/password" : "/", { "Set-Cookie": cookie(answer.token) });
      } catch (error) {
        if (error instanceof BridgeError && error.status < 500) {
          return send(res, error.status === 401 ? 401 : 400, pages.loginPage(version, error.message));
        }
        throw error;
      }
    }
    if (route === "POST /logout") {
      const fields = await form(req);
      const token = tokenOf(req);
      if (token) {
        try {
          await call("POST", "/api/logout", { token, csrf: fields.get("csrf") || "", body: {} });
        } catch (error) {
          if (!(error instanceof BridgeError) || error.status >= 500) throw error;
          if (error.status === 403) return send(res, 403, pages.errorPage(null, version, "Refused", "The form expired; reload the page."));
        }
      }
      return redirect(res, "/login", { "Set-Cookie": cookie("", true) });
    }

    const serverScreen = parts.length === 4 && parts[1] === "servers" &&
      ((req.method === "GET" && parts[3] === "apps") || (req.method === "POST" && parts[3] === "plan"));
    const runPath = runScreen(req.method, parts);
    // Step 6: Add server, host-key scan, enrolment, End access, cleanup retry.
    const addPath = route === "GET /servers/add" || route === "POST /servers/scan" || route === "POST /servers/enrol" ||
      (req.method === "POST" && parts[1] === "servers" &&
        ((parts.length === 4 && parts[3] === "end") || (parts.length === 5 && parts[3] === "cleanup" && parts[4] === "retry")));
    const batchPath = route === "GET /batch" || route === "POST /plan" ||
      (parts[1] === "batches" && /^[0-9a-f]{16}$/.test(parts[2] || "") &&
       ((req.method === "GET" && parts.length === 3) ||
        (req.method === "POST" && parts.length === 4 && ["approve", "apply"].includes(parts[3]))));
    const removePath = parts.length === 4 && parts[1] === "servers" && parts[3] === "remove" &&
      (req.method === "GET" || req.method === "POST");
    const native = removePath || batchPath || runPath || addPath || route === "GET /" || route === "GET /account/password" || route === "POST /account/password" ||
      route === "GET /servers" || route === "GET /jobs" || serverScreen ||
      (req.method === "GET" && parts.length === 3 && parts[1] === "servers" && parts[2] !== "add");
    if (!native) {
      return send(res, 404, pages.errorPage(null, version, "Not found", "No such page."));
    }

    const { token, me } = await session(req);
    if (!me) return redirect(res, "/login");
    if (me.must_change && !url.pathname.startsWith("/account/password")) return redirect(res, "/account/password");

    if (route === "GET /account/password") return send(res, 200, pages.passwordPage(me, version));
    if (route === "POST /account/password") {
      const fields = await form(req);
      try {
        const answer = await call("POST", "/api/account/password", { token, csrf: fields.get("csrf") || "",
          body: { current: fields.get("current") || "", new: fields.get("new") || "", again: fields.get("again") || "" } });
        return redirect(res, "/", { "Set-Cookie": cookie(answer.token) });
      } catch (error) {
        if (error instanceof BridgeError && error.status === 403) {
          return send(res, 403, pages.errorPage(me, version, "Refused", "The form expired; reload the page."));
        }
        if (error instanceof BridgeError && error.status === 400) {
          return send(res, 400, pages.passwordPage(me, version, error.message));
        }
        throw error;
      }
    }
    if (batchPath) return batchScreen(req, res, route, parts, token, me);
    if (serverScreen) return applications(req, res, url, parts, token, me);
    if (runPath) return runs(req, res, url, parts, token, me);
    if (addPath) return addServer(req, res, parts, token, me);
    try {
      if (route === "GET /") {
        const answer = await call("GET", "/api/workspace", { token });
        return send(res, 200, workspace.workspacePage(me, version, answer));
      }
      if (removePath) {
        const target = decodeURIComponent(parts[2]);
        if (!TARGET_RE.test(target)) return send(res, 400, pages.errorPage(me, version, "Not done", "Invalid server.", "/servers"));
        if (req.method === "GET") return send(res, 200, pages.removeServerPage(me, version, target));
        const fields = await form(req);
        try {
          await call("POST", `/api/servers/${target}/remove`, { token, csrf: fields.get("csrf") || "",
            body: { confirm: fields.get("confirm") || "" } });
        } catch (error) {
          if (error instanceof BridgeError && error.code === "csrf") return send(res, 403, plans.refusedPage(me, version));
          if (error instanceof BridgeError && error.status < 500) {
            return send(res, error.status === 404 ? 404 : 400, pages.removeServerPage(me, version, target, error.message));
          }
          throw error;
        }
        return redirect(res, "/servers");
      }
      if (route === "GET /servers") {
        const answer = await call("GET", "/api/servers", { token });
        return send(res, 200, pages.serversPage(me, version, answer.servers, me.mode === "testing"));
      }
      if (route === "GET /jobs") {
        const answer = await call("GET", "/api/jobs", { token });
        return send(res, 200, pages.runsPage(me, version, answer.jobs));
      }
      const target = decodeURIComponent(parts[2]);
      if (!TARGET_RE.test(target)) return send(res, 400, pages.errorPage(me, version, "Not done", "Invalid server.", "/servers"));
      const server = await call("GET", `/api/servers/${encodeURIComponent(target)}`, { token });
      return send(res, 200, pages.serverPage(me, version, server));
    } catch (error) {
      if (error instanceof BridgeError && error.status < 500) {
        return send(res, error.status, pages.errorPage(me, version, "Not done", error.message, "/servers"));
      }
      throw error;
    }
  }

  // Applications (GET) and plan creation (POST) for one server (step 4).
  async function applications(req, res, url, parts, token, me) {
    let target;
    try {
      target = decodeURIComponent(parts[2]);
    } catch {
      target = "";
    }
    const back = TARGET_RE.test(target) ? `/servers/${target}/apps` : "/";
    if (!TARGET_RE.test(target)) return send(res, 400, workspace.notDonePage(me, version, "Invalid server.", [], "/"));
    try {
      if (req.method === "GET") {
        const view = await call("GET", `/api/servers/${target}/apps`, { token });
        return send(res, 200, workspace.appsPage(me, version, view, url.searchParams));
      }
      const fields = await form(req);
      const answer = await call("POST", `/api/servers/${target}/plan`, { token, csrf: fields.get("csrf") || "",
        body: { components: fields.getAll("component"), operations: fields.getAll("operation"),
          allow_draft: fields.get("allow_draft") === "1" } });
      return redirect(res, `/plans/${encodeURIComponent(answer.plan_id)}`);
    } catch (error) {
      if (error instanceof BridgeError && error.code === "csrf") {
        return send(res, 403, pages.errorPage(me, version, "Refused", "The form expired; reload the page."));
      }
      if (error instanceof BridgeError && error.status < 500) {
        // As the Python pages: a refused plan is 400 with Back to the catalog.
        const status = req.method === "GET" ? error.status : 400;
        return send(res, status, workspace.notDonePage(me, version, error.message, error.issues || [],
          req.method === "GET" ? "/" : back));
      }
      throw error;
    }
  }

  async function addServer(req, res, parts, token, me) {
    const testing = me.mode === "testing";
    if (req.method === "GET") return send(res, 200, servers.addPage(me, version, testing));
    const fields = await form(req);
    const csrf = fields.get("csrf") || "";
    try {
      if (parts[2] === "scan") {
        const shown = await call("POST", "/api/servers/scan", { token, csrf, body: {
          name: fields.get("name") || "", host: fields.get("host") || "", port: fields.get("port") || "",
          user: fields.get("user") || "", lab: fields.get("lab") === "1", save: fields.get("save") === "1" } });
        return send(res, 200, servers.scanPage(me, version, shown));
      }
      if (parts[2] === "enrol") {
        const result = await call("POST", "/api/servers/enrol", { token, csrf, body: {
          pending: fields.get("pending") || "", password: fields.get("password") || "",
          fingerprint: fields.get("fingerprint") || "" } });
        const target = encodeURIComponent(result.target_id);
        return redirect(res, result.temporary ? `/servers/${target}/apps` : `/servers/${target}`);
      }
      const target = encodeURIComponent(decodeURIComponent(parts[2]));
      const what = parts[3] === "end" ? "end" : "cleanup/retry";
      await call("POST", `/api/servers/${target}/${what}`, { token, csrf, body: { connection: fields.get("connection") || "" } });
      return redirect(res, "/");
    } catch (error) {
      if (!(error instanceof BridgeError) || error.status >= 500) throw error;
      if (error.code === "csrf") return send(res, 403, plans.refusedPage(me, version));
      if (error.code === "name_refused") {
        return send(res, error.status, servers.addPage(me, version, testing, error.detail.values, error.detail.segments));
      }
      return send(res, 400, workspace.notDonePage(me, version, error.message, error.issues || [], "/"));
    }
  }

  async function batchScreen(req, res, route, parts, token, me) {
    try {
      if (route === "GET /batch") return send(res, 200, batches.formPage(me, version, await call("GET", "/api/batch", { token })));
      if (req.method === "GET") return send(res, 200, batches.batchPage(me, version, await call("GET", `/api/batches/${parts[2]}`, { token })));
      const fields = await form(req);
      const csrf = fields.get("csrf") || "";
      if (route === "POST /plan") {
        const answer = await call("POST", "/api/plan", { token, csrf, body: {
          targets: fields.getAll("targets"), components: fields.getAll("components"),
          operation: fields.get("operation") || "install", all_or_nothing: fields.get("all_or_nothing") === "1",
          allow_draft: fields.get("allow_draft") === "1" } });
        return redirect(res, answer.plan_id ? `/plans/${answer.plan_id}` : `/batches/${answer.batch_id}`);
      }
      const names = {};
      for (const [key, value] of fields) if (key.startsWith("name_")) names[key.slice(5)] = value;
      await call("POST", `/api/batches/${parts[2]}/${parts[3]}`, { token, csrf,
        body: { names, reviewed: fields.get("reviewed") === "1" } });
      return redirect(res, `/batches/${parts[2]}`);
    } catch (error) {
      if (!(error instanceof BridgeError) || error.status >= 500) throw error;
      return send(res, error.status, workspace.notDonePage(me, version, error.message, error.issues || [], "/batch"));
    }
  }

  function sendJson(res, status, value) {
    const data = Buffer.from(JSON.stringify(value));
    res.writeHead(status, { "Content-Type": "application/json", "Content-Length": data.length,
      "X-DSSA-Served-By": "frontend", ...securityHeaders(secure) });
    res.end(data);
  }

  // Plan page, approve/apply/report/resume, the run page, its polling and
  // terminal input (step 5). A historical plan's read-only page (saved
  // report, Secret Share) is still the Python page's (step 7).
  async function runs(req, res, url, parts, token, me) {
    const [kind, id, action] = [parts[1], parts[2], parts[3]];
    const fields = req.method === "POST" ? await form(req) : null;
    const csrf = fields ? fields.get("csrf") || "" : undefined;
    try {
      if (kind === "plans" && req.method === "GET") {
        const view = await call("GET", `/api/plans/${id}`, { token });
        // A plan that has run shows its saved report, the panel login and the
        // owner's password link: still the Python page's until step 7.
        if (view.report || view.historical) return send(res, 200, reports.planReportPage(me, version, view));
        return send(res, 200, plans.planPage(me, version, view));
      }
      if (kind === "plans" && action === "approve") {
        const names = {};
        for (const [key, value] of fields) if (key.startsWith("name_")) names[key.slice(5)] = value;
        await call("POST", `/api/plans/${id}/approve`, { token, csrf,
          body: { names, reviewed: fields.get("reviewed") === "1" } });
        return redirect(res, `/plans/${id}`);
      }
      if (kind === "plans") {
        const body = action === "share" || action === "access" ? { connection: fields.get("connection") || "" } : {};
        const answer = await call("POST", `/api/plans/${id}/${action}`, { token, csrf, body });
        return redirect(res, `/jobs/${encodeURIComponent(answer.job_id)}`);
      }
      if (!JOB_ID_RE.test(id)) throw new BridgeError(404, "not_found", "No such run.");
      if (action === "poll") {
        const offset = url.searchParams.get("offset") ?? "0";
        return sendJson(res, 200, await call("GET", `/api/jobs/${id}/poll?offset=${encodeURIComponent(offset)}`, { token }));
      }
      if (action === "stop") {
        await call("POST", `/api/jobs/${id}/stop`, { token, csrf, body: {} });
        return redirect(res, `/jobs/${id}`);
      }
      if (action === "input") {
        return sendJson(res, 200, await call("POST", `/api/jobs/${id}/input`, { token, csrf,
          body: { line: fields.get("line") || "" } }));
      }
      return send(res, 200, plans.jobPage(me, version, await call("GET", `/api/jobs/${id}`, { token })));
    } catch (error) {
      if (!(error instanceof BridgeError) || error.status >= 500) throw error;
      if (error.code === "csrf") return send(res, 403, plans.refusedPage(me, version));
      if (action === "poll") return sendJson(res, 404, { error: "No such run." });
      // As the Python pages: a refused change is 400; a missing page 404/400.
      const status = req.method === "POST" ? 400 : error.status;
      return send(res, status, workspace.notDonePage(me, version, error.message, error.issues || [], "/"));
    }
  }

  return http.createServer((req, res) => {
    handle(req, res).catch((error) => {
      if (error?.status === 413) {
        return send(res, 413, pages.errorPage(null, version, "Not done", "Request too large."), { Connection: "close" });
      }
      const status = error instanceof BridgeError ? (error.status >= 500 ? error.status : 502) : 500;
      if (!(error instanceof BridgeError)) console.error(error);
      if (!res.headersSent) send(res, status, pages.errorPage(null, version, "Not available", "DSSA could not answer; try again."));
      else res.destroy();
    });
  });
}

export function configFromEnv(env = process.env) {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const root = path.resolve(here, "..", "..");
  const versionFile = env.DSSA_VERSION_FILE || path.join(root, "VERSION");
  let version = "unknown";
  try {
    version = readFileSync(versionFile, "utf8").trim() || "unknown";
  } catch { /* keep "unknown" */ }
  const host = env.DSSA_FRONTEND_HOST || "127.0.0.1";
  if (!["127.0.0.1", "::1", "localhost"].includes(host)) {
    throw new Error("The frontend listens on loopback only; put the HTTPS proxy (nginx/aaPanel) in front of it.");
  }
  if (!env.DSSA_BRIDGE_SOCKET) {
    throw new Error("Set DSSA_BRIDGE_SOCKET.");
  }
  return {
    host,
    port: Number(env.DSSA_FRONTEND_PORT || 18446),
    bridgeSocket: env.DSSA_BRIDGE_SOCKET,
    pagesUrl: env.DSSA_PAGES_URL,
    staticDir: env.DSSA_STATIC_DIR || path.join(root, "bridge", "webui", "static"),
    secure: env.DSSA_FRONTEND_SECURE !== "0",
    version,
  };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  const config = configFromEnv();
  createFrontend(config).listen(config.port, config.host, () => {
    console.log(`DSSA frontend ${config.version} on http://${config.host}:${config.port}/ (bridge ${config.bridgeSocket})`);
  });
}
