# JAHVIS Cold Email Starter

Send a small number of careful cold emails from your own mailbox. You read and approve every one. The sender does the boring safety jobs: it stops when someone says stop, reads bounces, keeps a do-not-contact list, and holds you to a daily limit.

Built for about 10 new people a day. It has no monthly fee. You pay for a domain and a mailbox. If you need 100 or more new people a day, use the Instantly version in `instantly/`.

**This is not legal advice.** The footer and stop handling follow the main points of the US CAN-SPAM law. Other countries are stricter. Ask a lawyer about your case, and read your mailbox company's rules before you buy. Many do not allow cold email.

## What you need

- A Mac or Linux computer that is on during your sending hours, with Python 3.9 or newer
- A new domain, never your main one, and 1 to 3 mailboxes at a company that allows lawful cold email
- On Windows, use the Instantly version or Linux inside Windows (WSL). The sender itself needs Mac or Linux
- [Claude Code](https://code.claude.com/docs/en/overview), to help you set up and write

## Set up

1. Fork this repo if you want your own copy online, or just clone it:

   ```
   git clone https://github.com/jahvisai/jahvis-cold-email-starter.git
   cd jahvis-cold-email-starter
   python3 -m coldmail init
   ```

2. Open the folder in Claude Code and say: **"Read AGENTS.md and help me set this up."**
3. Fill in `config.json`. Passwords never go in it. Copy `.env.example` to `.env` and type the mailbox password there. Git ignores that file.
4. Run `python3 -m coldmail check-domain your-sending-domain.com --dkim your-selector`. You should see four lines that say PASS.
5. Run `python3 -m coldmail doctor`. It lists everything that still blocks real sending.

## Practice first, with made-up people

This makes a separate `practice` folder, so nobody made up ever mixes with real people. You need no domain and no mailbox.

```
python3 -m coldmail --home practice init
python3 -m coldmail --home practice add-people examples/people.example.csv --source "practice"
python3 -m coldmail --home practice add-drafts examples/drafts.example.json
python3 -m coldmail --home practice review
python3 -m coldmail --home practice doctor
```

`review` opens the approval page. Press Control and C in the terminal to close it. `doctor` lists what is still missing. That list is right: nothing can send yet.

## How people say stop

By default a reader answers "stop" and the sender blocks them (English and Spanish are read by fixed rules, and you label the rest). Want a link too, or does your mailbox company ask for one? Set up the free page in `unsubscribe/` with a Cloudflare account, then change `mode` to `link`.

Stops can land in the spam folder. Run `python3 -m coldmail folders`, then add the spam folder's name to `folders` in `config.json`.

Nothing is sent until `live` is `true`, the inbox test has passed, and you run with `--send`.

## Before the first real email

1. `python3 -m coldmail add-people list.csv --source "where the list came from"`
2. `python3 -m coldmail to-check to-check.csv` writes the addresses that need a check. Upload that file to an address checker.
3. `python3 -m coldmail add-checks results.csv` reads the checker's answer. Only addresses it calls good can get an email.
4. `python3 -m coldmail inbox-test send --help` shows how to test with at least 10 inboxes you own. Then use `inbox-test record`.
5. `python3 -m coldmail doctor` lists what is still missing.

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
