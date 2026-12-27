// Regression tests for 401 handling in lib/api.ts (node --test).
//
// Covers the smoke-test bug where a wrong password at login showed
// "Session expired": credential endpoints (/auth/login, /auth/signup,
// /auth/google) must surface the backend's message, must not trigger a
// token-refresh retry, and must not clear an existing stored session,
// while 401s on authenticated endpoints keep the old session-expired
// behavior.
//
// Run: npm run build:test-401 && node --test lib/__tests__/api-401.test.mjs
// (build:test-401 transpiles lib/api.ts with tsc; see package.json)

import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);

function makeLocalStorage() {
  const store = new Map();
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => void store.set(k, String(v)),
    removeItem: (k) => void store.delete(k),
    _store: store,
  };
}

let api;
let localStorageStub;
let fetchCalls;

beforeEach(async () => {
  localStorageStub = makeLocalStorage();
  fetchCalls = [];
  globalThis.window = { localStorage: localStorageStub, location: { hostname: "localhost" } };
  globalThis.localStorage = localStorageStub;
  globalThis.fetch = async (url, options = {}) => {
    fetchCalls.push({ url: String(url), options });
    return fetchCalls.response;
  };
  delete require.cache[require.resolve("./api-compiled/api.js")];
  api = require("./api-compiled/api.js").api;
});

function res(status, body, statusText = "") {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    headers: { get: () => null },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

test("login 401 surfaces the backend credential error, not 'Session expired'", async () => {
  fetchCalls.response = res(401, { detail: "Invalid email or password" });
  await assert.rejects(
    () => api.login("sahil@example.com", "wrong-password"),
    (err) => {
      assert.match(err.message, /Invalid email or password/);
      assert.doesNotMatch(err.message, /Session expired/);
      return true;
    }
  );
});

test("login 401 does not clear an existing stored session and does not attempt refresh", async () => {
  localStorageStub.setItem("miryn_token", "existing-access");
  localStorageStub.setItem("miryn_refresh_token", "existing-refresh");
  fetchCalls.response = res(401, { detail: "Invalid email or password" });
  await assert.rejects(() => api.login("sahil@example.com", "wrong-password"));
  assert.equal(localStorageStub.getItem("miryn_token"), "existing-access");
  assert.equal(localStorageStub.getItem("miryn_refresh_token"), "existing-refresh");
  assert.equal(fetchCalls.length, 1);
  assert.ok(fetchCalls[0].url.includes("/auth/login"));
  assert.ok(!fetchCalls.some((c) => c.url.includes("/auth/refresh")), "no refresh retry on credential endpoints");
});

test("signup 401 keeps its own message", async () => {
  fetchCalls.response = res(401, { detail: "Signup unavailable" });
  await assert.rejects(
    () => api.signup("sahil@example.com", "pw"),
    (err) => {
      assert.match(err.message, /Signup unavailable/);
      assert.doesNotMatch(err.message, /Session expired/);
      return true;
    }
  );
});

test("google login 401 keeps its own message", async () => {
  fetchCalls.response = res(401, { detail: "Google token rejected" });
  await assert.rejects(
    () => api.googleLogin("bad-token"),
    (err) => {
      assert.match(err.message, /Google token rejected/);
      assert.doesNotMatch(err.message, /Session expired/);
      return true;
    }
  );
});

test("authenticated endpoint 401 with no refresh token still clears session and reports expiry", async () => {
  localStorageStub.setItem("miryn_token", "existing-access");
  fetchCalls.response = res(401, { detail: "token expired" });
  await assert.rejects(
    () => api.getAuthConfig(),
    (err) => {
      assert.match(err.message, /Session expired/);
      return true;
    }
  );
  assert.equal(localStorageStub.getItem("miryn_token"), null);
});

test("authenticated endpoint 401 with failing refresh clears session", async () => {
  localStorageStub.setItem("miryn_token", "existing-access");
  localStorageStub.setItem("miryn_refresh_token", "existing-refresh");
  globalThis.fetch = async (url) => {
    fetchCalls.push({ url: String(url) });
    return res(401, { detail: "expired" });
  };
  await assert.rejects(
    () => api.getAuthConfig(),
    (err) => {
      assert.match(err.message, /Session expired/);
      return true;
    }
  );
  assert.equal(localStorageStub.getItem("miryn_token"), null);
  assert.equal(localStorageStub.getItem("miryn_refresh_token"), null);
  assert.ok(fetchCalls.some((c) => c.url.includes("/auth/refresh")), "refresh was attempted for non-credential endpoint");
});

function setTestSession() {
  api.setSession({ access_token: "test-access", refresh_token: "test-refresh" });
}

function checkSession() {
  assert.equal(localStorageStub.getItem("miryn_token"), "test-access");
  assert.equal(localStorageStub.getItem("miryn_refresh_token"), "test-refresh");
}

test("429 JSON and HTML result in rate-limit messages and keep the session", async () => {
  setTestSession();
  for (const contentType of ["application/json", "text/html"]) {
    fetchCalls.response = new Response(contentType === "text/html" ? "<html>busy</html>" : '{"detail":"limited"}', {
      status: 429, headers: { "Content-Type": contentType, "Retry-After": "60" },
    });
    await assert.rejects(() => api.getMemory(), (err) => {
      assert.equal(err.kind, "rate_limit");
      assert.equal(err.status, 429);
      assert.equal(err.retryAfterMs, 60000);
      assert.match(err.message, /60 seconds/);
      return true;
    });
    checkSession();
  }
  assert.equal(fetchCalls.length, 2);
});

test("Cloudflare challenge on an event or chat stream does not refresh or clear tokens", async () => {
  setTestSession();
  for (const stream of [() => api.chatEvents(), () => api.streamMessage("fictional test")]) {
    fetchCalls.response = new Response("<html>challenge</html>", {
      status: 403, headers: { "Content-Type": "text/html", "cf-mitigated": "challenge" },
    });
    await assert.rejects(() => stream().next(), (err) => {
      assert.equal(err.kind, "challenge");
      assert.equal(err.retryAfterMs, 30000);
      assert.doesNotMatch(err.message, /Session expired/);
      return true;
    });
    checkSession();
  }
  assert.equal(fetchCalls.length, 2);
});

test("403 without challenge header is not token expiry", async () => {
  setTestSession();
  fetchCalls.response = new Response('{"detail":"Forbidden"}', { status: 403 });
  await assert.rejects(() => api.chatEvents().next(), { kind: "forbidden" });
  checkSession();
  assert.equal(fetchCalls.length, 1);
});

test("temporary failure during refresh preserves tokens and retry guidance", async () => {
  setTestSession();
  globalThis.fetch = async (url) => {
    fetchCalls.push({ url: String(url) });
    return String(url).endsWith("/auth/refresh")
      ? new Response("<html>unavailable</html>", { status: 503, headers: { "Retry-After": "20" } })
      : new Response('{"detail":"expired"}', { status: 401 });
  };
  await assert.rejects(() => api.listConversations(), { kind: "unavailable", retryAfterMs: 20000 });
  checkSession();
  assert.equal(fetchCalls.length, 2);
});

test("stream retry after successful refresh may fail without clearing the new session", async () => {
  setTestSession();
  let calls = 0;
  globalThis.fetch = async (url) => {
    calls++;
    if (String(url).endsWith("/auth/refresh")) return Response.json({ access_token: "new-access", refresh_token: "new-refresh" });
    if (calls === 1) return new Response('{"detail":"expired"}', { status: 401 });
    return new Response("<html>busy</html>", { status: 429 });
  };
  await assert.rejects(() => api.streamMessage("fictional test").next(), { kind: "rate_limit" });
  assert.equal(localStorageStub.getItem("miryn_token"), "new-access");
  assert.equal(localStorageStub.getItem("miryn_refresh_token"), "new-refresh");
  assert.equal(calls, 3);
});

test("HTTP-date Retry-After is honored", async () => {
  setTestSession();
  fetchCalls.response = new Response(null, { status: 503, headers: { "Retry-After": new Date(Date.now() + 60000).toUTCString() } });
  await assert.rejects(() => api.getMemory(), (err) => {
    assert.equal(err.kind, "unavailable");
    assert.ok(err.retryAfterMs > 58000 && err.retryAfterMs <= 60000);
    return true;
  });
});
