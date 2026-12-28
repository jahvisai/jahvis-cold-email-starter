import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import test from "node:test";
import worker from "../unsubscribe/worker.js";

const id = "a".repeat(24);
const link = (i, key = "k") => `https://x.test/u/${i}.${createHmac("sha256", key).update(i).digest("hex").slice(0, 32)}`;
function setup() {
  const kv = new Map();
  return { kv, env: { SIGNING_KEY: "k", EXPORT_KEY: "e", STOPS: {
    put: async (k, v) => void kv.set(k, v),
    list: async ({ cursor }) => { const all = [...kv.keys()], at = Number(cursor || 0); return { keys: all.slice(at, at + 2).map((name) => ({ name })), list_complete: at + 2 >= all.length, cursor: String(at + 2) }; } } } };
}
const call = (env, url, init) => worker.fetch(new Request(url, init), env);

test("opening the link does not unsubscribe, pressing does", async () => {
  const { env, kv } = setup();
  assert.equal((await call(env, link(id))).status, 200);
  assert.equal(kv.size, 0);
  assert.equal((await call(env, link(id), { method: "POST", body: "List-Unsubscribe=One-Click" })).status, 200);
  assert.equal(kv.size, 1);
});
test("a wrong signature is refused", async () => {
  const { env, kv } = setup();
  assert.equal((await call(env, link(id, "other"), { method: "POST" })).status, 404);
  assert.equal(kv.size, 0);
});
test("export needs the key and returns every page", async () => {
  const { env, kv } = setup();
  for (let i = 0; i < 5; i++) kv.set("u:" + i, "x");
  assert.equal((await call(env, "https://x.test/export")).status, 401);
  const res = await call(env, "https://x.test/export", { headers: { authorization: "Bearer e" } });
  assert.equal((await res.json()).ids.length, 5);
});
test("missing settings fail closed", async () => assert.equal((await call({}, link(id))).status, 503));
