// The unsubscribe page. A Cloudflare Worker with one KV store named STOPS.
// It never sees an email address, only a random id with a signature.
// Settings: KV binding STOPS, secrets SIGNING_KEY and EXPORT_KEY.

const PAGE = (title, body) =>
  new Response(
    `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><meta name="robots" content="noindex"><title>${title}</title><style>body{font:18px/1.5 system-ui;max-width:34em;margin:15vh auto;padding:0 20px;color-scheme:light dark}button{font:inherit;padding:12px 20px}</style><h1>${title}</h1>${body}</html>`,
    { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "referrer-policy": "no-referrer" } },
  );

const enc = new TextEncoder();

async function sign(id, key) {
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode(id)));
  return [...mac].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
}

function same(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export default {
  async fetch(request, env) {
    if (!env.SIGNING_KEY || !env.EXPORT_KEY || !env.STOPS) return new Response("Not set up", { status: 503 });
    const path = new URL(request.url).pathname;

    if (path === "/export") {
      const given = request.headers.get("authorization") || "";
      if (!same(given, `Bearer ${env.EXPORT_KEY}`)) return new Response("No", { status: 401 });
      const ids = [];
      let cursor;
      do {
        const part = await env.STOPS.list({ prefix: "u:", cursor });
        ids.push(...part.keys.map((k) => k.name.slice(2)));
        cursor = part.list_complete ? undefined : part.cursor;
      } while (cursor);
      return Response.json({ ok: true, ids }, { headers: { "cache-control": "no-store" } });
    }

    const match = path.match(/^\/u\/([0-9a-f]{24})\.([0-9a-f]{32})$/);
    if (!match || !same(match[2], await sign(match[1], env.SIGNING_KEY))) {
      return new Response("This link is not right. Reply stop to the email instead.", { status: 404 });
    }
    // Only a POST counts. Link scanners open links with GET, and they must not unsubscribe anyone.
    if (request.method === "POST") {
      await env.STOPS.put(`u:${match[1]}`, new Date().toISOString());
      return PAGE("Done", "<p>You will not get another email from us.</p>");
    }
    if (request.method !== "GET" && request.method !== "HEAD") return new Response("No", { status: 405 });
    return PAGE("Stop these emails?", '<form method="post"><button>Yes, stop them</button></form>');
  },
};
