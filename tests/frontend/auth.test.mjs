import test from "node:test";
import assert from "node:assert/strict";
import { AuthSession, tokenClaims } from "../../backend/app/static/auth.js";

const config = { issuer: "http://127.0.0.1:8080/realms/test", client_id: "web" };
const token = (claims = {}) => `header.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 300, preferred_username: "alice", ...claims })).toString("base64url")}.signature`;
const workspaces = ["/", "/erp/", "/mes/"].map(path => ({ path }));
const workspaceConfig = path => ({ ...config, workspaces, base_path: path.slice(0, -1), client_id: path.split("/")[1] || "web" });

function browser() {
  const values = new Map();
  globalThis.sessionStorage = { setItem: (key, value) => values.set(key, value), getItem: key => values.get(key) || null, removeItem: key => values.delete(key) };
  globalThis.location = { origin: "http://127.0.0.1:8000", search: "", assign: url => { location.destination = url; } };
  globalThis.history = { replaceState: () => { location.search = ""; } };
  return values;
}

test("reject expired and malformed tokens; accept Unicode display names", () => {
  assert.throws(() => tokenClaims("placeholder"));
  assert.throws(() => tokenClaims(token({ exp: 1 })));
  assert.equal(tokenClaims(token({ name: "技术部用户" })).name, "技术部用户");
});

test("manual token login does not persist credentials", () => {
  const values = browser(), auth = new AuthSession(config);
  auth.useToken(`Bearer ${token()}`);
  assert.equal(auth.name, "alice");
  assert.equal(values.size, 0);
  auth.clear();
  assert.equal(auth.authenticated, false);
});

test("PKCE redirect uses S256 and callback consumes verifier once", async () => {
  const values = browser(), auth = new AuthSession(config);
  await auth.login();
  const url = new URL(location.destination);
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  assert.equal(url.searchParams.get("redirect_uri"), `${location.origin}/`);
  assert.ok(url.searchParams.get("code_challenge"));
  const pending = JSON.parse(values.get("knowledge-workspace-pkce"));
  auth.exchange = async fields => { assert.equal(fields.code_verifier, pending.verifier); return { access_token: token(), refresh_token: "refresh" }; };
  location.search = `?code=one-time-code&state=${pending.state}`;
  assert.equal(await auth.callback(), true);
  assert.equal(values.size, 0);
  location.search = `?code=one-time-code&state=${pending.state}`;
  await assert.rejects(() => auth.callback(), /登录校验失败/);
});

test("reject mismatched state and issuer before token exchange", async () => {
  for (const invalid of ["state=wrong", `iss=${encodeURIComponent("http://attacker/realm")}`]) {
    const values = browser(), auth = new AuthSession(config);
    await auth.login();
    const pending = JSON.parse(values.get("knowledge-workspace-pkce"));
    const params = new URLSearchParams({ code: "code", state: pending.state });
    const override = new URLSearchParams(invalid);
    for (const [key, value] of override) params.set(key, value);
    location.search = `?${params}`;
    auth.exchange = () => { assert.fail("must not exchange invalid callback"); };
    await assert.rejects(() => auth.callback(), /登录校验失败/);
  }
});

test("concurrent requests share one refresh", async () => {
  browser();
  const auth = new AuthSession(config);
  auth.applyTokens({ access_token: token({ exp: Math.floor(Date.now() / 1000) + 10 }), refresh_token: "refresh" });
  let calls = 0;
  auth.exchange = async () => { calls += 1; return { access_token: token(), refresh_token: "rotated" }; };
  const results = await Promise.all([auth.token(), auth.token()]);
  assert.equal(calls, 1);
  assert.equal(results[0], results[1]);
  assert.equal(auth.refreshToken, "rotated");
});

test("logout during refresh cannot restore previous session", async () => {
  browser();
  const auth = new AuthSession(config);
  auth.applyTokens({ access_token: token({ exp: Math.floor(Date.now() / 1000) + 10 }), refresh_token: "refresh" });
  let resolve;
  auth.exchange = () => new Promise(done => { resolve = done; });
  const pending = auth.token();
  auth.clear();
  resolve({ access_token: token() });
  await assert.rejects(() => pending, /登录状态已改变/);
  assert.equal(auth.authenticated, false);
});

test("expired PKCE callback clears redirect and verifier without exchange", async () => {
  const values = browser(), auth = new AuthSession(config);
  await auth.login();
  const pending = JSON.parse(values.get("knowledge-workspace-pkce"));
  pending.created = Date.now() - 600001;
  values.set("knowledge-workspace-pkce", JSON.stringify(pending));
  location.search = `?code=expired-code&state=${pending.state}`;
  auth.exchange = () => assert.fail("must not exchange expired callback");
  await assert.rejects(() => auth.callback(), /登录校验失败/);
  assert.equal(values.size, 0);
  assert.equal(location.search, "");
  assert.equal(auth.authenticated, false);
});

test("cancelled login consumes callback without retaining credentials", async () => {
  const values = browser(), auth = new AuthSession(config);
  await auth.login();
  const pending = JSON.parse(values.get("knowledge-workspace-pkce"));
  location.search = `?error=access_denied&state=${pending.state}`;
  auth.exchange = () => assert.fail("must not exchange cancelled login");
  await assert.rejects(() => auth.callback(), /已取消或被拒绝/);
  assert.equal(values.size, 0);
  assert.equal(location.search, "");
  assert.equal(auth.authenticated, false);
});

test("failed refresh clears credentials and allows a new login", async () => {
  browser();
  const auth = new AuthSession(config);
  auth.applyTokens({ access_token: token({ exp: Math.floor(Date.now() / 1000) + 10 }), refresh_token: "refresh", id_token: "id-token" });
  auth.exchange = async () => { throw new Error("refresh rejected"); };
  await assert.rejects(() => auth.token(), /refresh rejected/);
  assert.equal(auth.authenticated, false);
  assert.equal(auth.refreshToken, null);
  assert.equal(auth.idToken, null);
  assert.equal(auth.refreshing, null);
  auth.useToken(token());
  assert.equal(await auth.token(), auth.accessToken);
});

test("workspace callbacks, logout and PKCE remain within their own prefix", async () => {
  const values = browser();
  const erp = new AuthSession({ ...config, client_id: "erp-web", base_path: "/erp" });
  const mes = new AuthSession({ ...config, client_id: "mes-web", base_path: "/mes" });
  await erp.login();
  const erpRequest = new URL(location.destination);
  assert.equal(erpRequest.searchParams.get("redirect_uri"), `${location.origin}/erp/`);
  await mes.login();
  assert.equal(values.size, 2);
  const pending = JSON.parse(values.get("knowledge-workspace-pkce/erp"));
  history.replaceState = (_state, _title, path) => { location.search = ""; location.path = path; };
  erp.exchange = async fields => {
    assert.equal(fields.redirect_uri, `${location.origin}/erp/`);
    return { access_token: token(), id_token: "erp-id" };
  };
  location.search = `?code=erp-code&state=${pending.state}`;
  assert.equal(await erp.callback(), true);
  assert.equal(location.path, "/erp/");
  assert.ok(values.has("knowledge-workspace-pkce/mes"));
  erp.logout();
  assert.equal(new URL(location.destination).searchParams.get("post_logout_redirect_uri"), `${location.origin}/erp/`);
  assert.ok(values.has("knowledge-workspace-pkce/mes"));
});

test("all workspace pairs use one silent request and exchange PKCE with the target client", async t => {
  for (const { path: from } of workspaces) {
    for (const { path: to } of workspaces.filter(workspace => workspace.path !== from)) {
      const values = browser();
      const source = new AuthSession(workspaceConfig(from)), target = new AuthSession(workspaceConfig(to));
      const sourceToken = token({ preferred_username: "source" }), targetToken = token({ preferred_username: "target" });
      source.applyTokens({ access_token: sourceToken, refresh_token: "source-refresh", id_token: "source-id" });
      let assignments = 0, reads = 0, exchanges = 0;
      location.assign = url => { assignments += 1; location.destination = url; };
      const fetchConfig = t.mock.method(globalThis, "fetch", async (url, options) => {
        assert.equal(url.href, location.origin + to + "ui/config");
        assert.equal(options.headers, undefined);
        reads += 1;
        return { ok: true, json: async () => workspaceConfig(to) };
      });
      try {
        await source.switchWorkspace(to);
      } finally {
        fetchConfig.mock.restore();
      }
      const url = new URL(location.destination);
      assert.equal(url.searchParams.get("prompt"), "none");
      assert.equal(url.searchParams.get("client_id"), target.config.client_id);
      assert.equal(url.searchParams.get("redirect_uri"), location.origin + to);
      assert.equal(url.searchParams.get("code_challenge_method"), "S256");
      assert.equal(values.size, 1);
      assert.doesNotMatch(values.get(target.pendingKey), /source-refresh|source-id/);
      assert.ok(!values.has(source.pendingKey));
      const pending = JSON.parse(values.get(target.pendingKey));
      target.exchange = async fields => {
        exchanges += 1;
        assert.deepEqual(fields, { grant_type: "authorization_code", code: "target-code", redirect_uri: location.origin + to, code_verifier: pending.verifier });
        return { access_token: targetToken };
      };
      location.search = `?code=target-code&state=${pending.state}`;
      assert.equal(await target.callback(), true);
      assert.equal(target.accessToken, targetToken);
      assert.equal(source.accessToken, sourceToken);
      assert.equal(values.size, 0);
      assert.equal(assignments, 1);
      assert.equal(reads, 1);
      assert.equal(exchanges, 1);
    }
  }
});

test("expired SSO falls back to explicit login and consumes the silent request", async t => {
  const values = browser();
  const erp = new AuthSession(workspaceConfig("/erp/")), mes = new AuthSession(workspaceConfig("/mes/"));
  erp.useToken(token());
  t.mock.method(globalThis, "fetch", async () => ({ ok: true, json: async () => mes.config }));
  await erp.switchWorkspace("/mes/");
  const silent = location.destination;
  const pending = JSON.parse(values.get(mes.pendingKey));
  mes.exchange = () => assert.fail("must not exchange a login_required callback");
  location.search = `?error=login_required&state=${pending.state}`;
  assert.equal(await mes.callback(), false);
  assert.equal(mes.authenticated, false);
  assert.equal(values.size, 0);
  assert.equal(location.search, "");
  assert.equal(location.destination, silent);
  assert.equal(await mes.callback(), false);
  await mes.login();
  const explicit = new URL(location.destination);
  assert.equal(explicit.searchParams.get("prompt"), null);
  assert.notEqual(explicit.searchParams.get("state"), pending.state);
});

test("logout cancels a pending workspace switch and later switches stay signed out", async t => {
  const values = browser();
  const erp = new AuthSession(workspaceConfig("/erp/"));
  erp.applyTokens({ access_token: token(), refresh_token: "refresh", id_token: "id" });
  let resolve;
  const fetchConfig = t.mock.method(globalThis, "fetch", () => new Promise(done => { resolve = done; }));
  const switching = erp.switchWorkspace("/mes/");
  erp.logout();
  const logout = location.destination;
  assert.equal(new URL(logout).searchParams.get("post_logout_redirect_uri"), location.origin + "/erp/");
  resolve({ ok: true, json: async () => workspaceConfig("/mes/") });
  await switching;
  assert.equal(location.destination, logout);
  assert.equal(values.size, 0);
  assert.equal(await erp.callback(), false);
  await erp.switchWorkspace("/mes/");
  assert.equal(location.destination, "/mes/");
  assert.equal(fetchConfig.mock.callCount(), 1);
  assert.equal(erp.authenticated, false);
});

test("a failed or mismatched target configuration opens the existing login page", async t => {
  const values = browser(), erp = new AuthSession(workspaceConfig("/erp/"));
  erp.useToken(token());
  const fetchConfig = t.mock.method(globalThis, "fetch", async () => ({ ok: true, json: async () => workspaceConfig("/") }));
  await erp.switchWorkspace("https://other.example/erp/");
  assert.equal(fetchConfig.mock.callCount(), 0);
  await erp.switchWorkspace("/mes/");
  assert.equal(location.destination, "/mes/");
  assert.equal(values.size, 0);
  fetchConfig.mock.mockImplementation(async () => { throw new Error("network failure"); });
  await erp.switchWorkspace("/");
  assert.equal(location.destination, "/");
  assert.equal(values.size, 0);
});
