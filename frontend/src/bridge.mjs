// The Python bridge's JSON API over its Unix socket. The frontend keeps no
// session state: it forwards the browser's session token and CSRF token.

import http from "node:http";

export class BridgeError extends Error {
  constructor(status, code, message, issues = [], detail = null) {
    super(message || code);
    this.status = status;
    this.code = code;
    this.issues = issues;
    this.detail = detail; // the bridge's whole answer, for structured refusals
  }
}

export function bridgeClient(socketPath, { timeoutMs = 30000 } = {}) {
  return function call(method, path, { token, csrf, body } = {}) {
    return new Promise((resolve, reject) => {
      const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
      const headers = { "Content-Type": "application/json" };
      if (token) headers.Authorization = `Bearer ${token}`;
      if (csrf) headers["X-DSSA-CSRF"] = csrf;
      if (data) headers["Content-Length"] = String(data.length);
      const request = http.request({ socketPath, method, path, headers, timeout: timeoutMs }, (response) => {
        const chunks = [];
        response.on("data", (c) => chunks.push(c));
        response.on("end", () => {
          let value = null;
          try {
            value = JSON.parse(Buffer.concat(chunks).toString() || "null");
          } catch {
            return reject(new BridgeError(502, "bad_bridge_answer", "The bridge gave an unreadable answer."));
          }
          if (response.statusCode >= 400) {
            return reject(new BridgeError(response.statusCode, value?.error || "error", value?.message,
              Array.isArray(value?.issues) ? value.issues.map(String) : [], value));
          }
          resolve(value);
        });
      });
      request.on("timeout", () => request.destroy(new BridgeError(504, "bridge_timeout", "The bridge did not answer in time.")));
      request.on("error", (error) =>
        reject(error instanceof BridgeError ? error : new BridgeError(502, "bridge_unavailable", "The bridge is not reachable.")));
      if (data) request.write(data);
      request.end();
    });
  };
}
