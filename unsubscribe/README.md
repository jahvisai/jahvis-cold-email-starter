# The stop link page (optional)

You need this only when you want a link in each email, or your mailbox company asks for one. It is a small free page on Cloudflare. It never sees an email address, only a random id.

You need a free Cloudflare account and [Node.js](https://nodejs.org). About 20 minutes. Paste this to Claude Code:

```
Set up the stop link page in unsubscribe/ with me, one step at a time. Wait for my yes before anything goes online.

1. Check that Node.js is installed. If not, tell me how to install it.
2. In the unsubscribe folder run npx wrangler login. I sign in to Cloudflare in the browser.
3. Copy wrangler.example.toml to wrangler.toml. Run npx wrangler kv namespace create STOPS and put the id it prints in wrangler.toml.
4. Make two long random keys and add them to .env as COLDMAIL_SIGNING_KEY and COLDMAIL_EXPORT_KEY. Never print them.
5. After my yes, run npx wrangler deploy. Then give the page the same two keys with npx wrangler secret put SIGNING_KEY and EXPORT_KEY, straight from .env and without showing them.
6. In config.json, under unsubscribe, set mode to link and url to the address of my page. Keep signing_key_env and export_key_env as the names of the two keys.
7. Run python3 -m coldmail doctor and tell me if anything about the page is still missing.
```

Test it: open the link in your own inbox test, press the button, then run `python3 -m coldmail run`. It should say it blocked one person.

Keep the page online for at least 30 days after your last email.
