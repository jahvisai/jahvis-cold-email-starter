# JAHVIS Cold Email Starter

Send a small number of careful cold emails from your own mailbox. You read and approve every one. The sender does the boring safety jobs: it stops when someone says stop, reads bounces, keeps a do-not-contact list, and holds you to a daily limit.

Built for about 10 new people a day. It has no monthly fee. You pay for a domain and a mailbox. If you need 100 or more new people a day, use the Instantly version in `instantly/`.

**This is not legal advice.** The footer and stop handling follow the main points of the US CAN-SPAM law. Other countries are stricter. Ask a lawyer about your case, and read your mailbox company's rules before you buy. Many do not allow cold email.

## What you need

- A Mac or Linux computer that is on during your sending hours, with Python 3.9 or newer
- A new domain, never your main one, and 1 to 3 mailboxes at a company that allows lawful cold email
- A free Cloudflare account for the unsubscribe page
- [Claude Code](https://code.claude.com/docs/en/overview), to help you set up and write

## Set up

1. Fork this repo if you want your own copy online, or just clone it:

   ```
   git clone https://github.com/jahvisai/jahvis-cold-email-starter.git
   cd jahvis-cold-email-starter
   python3 -m coldmail init
   ```

2. Open the folder in Claude Code and say: **"Read AGENTS.md and help me set this up."**
3. Fill in `config.json`. Passwords never go in it. It holds the names of the settings that hold them.
4. Run `python3 -m coldmail check-domain your-sending-domain.com --dkim your-selector`. You should see four lines that say PASS.
5. Run `python3 -m coldmail doctor`. It lists everything that still blocks real sending.

Try it with made-up people first. Nothing is sent until `live` is `true`, the inbox test has passed, and you run with `--send`.

## A normal day

| Step | Command | What happens |
|---|---|---|
| 1 | `python3 -m coldmail add-drafts drafts.json` | Claude's drafts go in. Broken ones are turned away with the reason |
| 2 | `python3 -m coldmail review` | A page opens on your computer. Approve, change or skip each email |
| 3 | `python3 -m coldmail run --send` | Reads replies first, then sends at most one email per mailbox. Run it every 15 minutes with a scheduler |
| 4 | `python3 -m coldmail replies` | Shows who wrote back. You answer them yourself |
| 5 | `python3 -m coldmail report` | The counts |

`python3 -m coldmail stop` is the off switch. Replies are still read while it is on.

## When it refuses to send

- Any inbox, the unsubscribe page or a shared do-not-contact list cannot be read
- The text is not the exact text you approved
- The address was not checked in the last 30 days
- A mailbox has not passed the inbox test in the last 30 days (at least 10 inboxes you own)
- The mailbox reached its daily limit: 5 a day in week 1, then 10, 15 and 20
- 6 bounces, 2 spam complaints, or 1 email sent after a stop. These need `resume --fixed "what you fixed"`

If the connection drops in the middle of sending, that email is marked "not sure" and is never sent again.

## What it does not do

- It does not find addresses, and it does not guess them.
- It does not fake opens, clicks or conversations to look popular. Most people call that a warm-up network. This sender starts slowly instead.
- It does not answer replies for you.
- It cannot promise the inbox. Test with your own accounts before you start and every month.

## The skills, in the order you use them

| Say this in Claude Code | Skill | What you get |
|---|---|---|
| "Find buying signals for my offer" | `jah-cold-signals` | 5 to 8 reasons a company may need you now, each with a free way to check it and an end date |
| "Build my cold email list" | `jah-cold-list` | People with a true fact, a source page and a checked address. Works free. Clay is optional |
| "Write my cold emails" | `jah-cold-email-writer` | Drafts for you to approve, and blanks where there is no good fact |
| "Run today's cold email" | `jah-cold-email-day` | Replies sorted and the day's counts |
| "Build me a campaign" | `jah-cold-campaign` | The first three in one go, with a count of who was dropped and why |

## Customize it

- Words: `.claude/skills/jah-cold-email-writer/SKILL.md`
- Hours, limits, follow-up delay: `config.json`
- Rules for a draft: `coldmail/drafts.py`

Run the tests after a change: `python3 -m unittest discover -s tests -t .` and `node --test tests/worker.test.mjs`

MIT licence. Made by [JAHVIS](https://jahvis.ai).
