# JAHVIS Cold Email Starter

Send a small number of careful cold emails from your own mailbox. You read and approve every one. The sender does the boring safety jobs: it stops when someone says stop, reads bounces, keeps a do-not-contact list, and holds you to a daily limit.

Built for about 10 new people a day. It has no monthly fee. You pay for a domain and a mailbox. If you need 100 or more new people a day, use the Instantly version in `instantly/`. You can start here and move the same domain and mailboxes there later.

**This is not legal advice.** The footer and stop handling follow the main points of the US CAN-SPAM law. Other countries are stricter. Ask a lawyer about your case, and read your mailbox company's rules before you buy. Many do not allow cold email.

## What you need

- A Mac or Linux computer that is on during your sending hours, with Python 3.9 or newer
- A new domain, never your main one, and 1 to 3 mailboxes at a company that allows lawful cold email
- To be able to move later: buy the domain in your own name, and pick a mailbox company that gives you SMTP and IMAP logins
- On Windows, use the Instantly version or Linux inside Windows (WSL). The sender itself needs Mac or Linux
- [Claude Code](https://code.claude.com/docs/en/overview), to help you set up and write

## Set up

1. Install the tools below if you do not have them yet. Then fork this repo if you want your own copy online, or just clone it:

   ```
   git clone https://github.com/jahvisai/jahvis-cold-email-starter.git
   cd jahvis-cold-email-starter
   python3 -m coldmail init
   ```

2. Open the folder in Claude Code and say: **"Read AGENTS.md and help me set this up."**
3. Fill in `config.json`. Passwords never go in it. Copy `.env.example` to `.env` and type the mailbox password there. Git ignores that file.
4. Add the mail records. See "Let Claude add the DNS records" below. Then run `python3 -m coldmail check-domain your-sending-domain.com --dkim your-selector`. You should see four lines that say PASS.
5. Run `python3 -m coldmail doctor`. It lists everything that still blocks real sending.

### Tools to install and connect

| Tool | Why | How to check or connect it | Needed? |
|---|---|---|---|
| Git and Python 3.9+ | Download and run the sender | `git --version` and `python3 --version`. On a Mac, `xcode-select --install` gives you both. On Ubuntu or WSL, `sudo apt install git python3` | Yes |
| Claude Code | Sets things up and writes with you | Install it from the page linked above, open this folder in it, and sign in | Yes |
| The 5 `jah-cold-*` skills | Find, list, write, answer | Nothing to install. They are in `.claude/skills/` and work when Claude Code is open in this folder. Type `/jah-cold` to see them | Yes |
| Mailbox company | Sends and gets your mail | Type its mail server names in `config.json` and each password in `.env` | Yes, to send |
| Cloudflare sign-in | Lets Claude add the DNS records | Run the two `claude mcp` lines in "Let Claude add the DNS records" | No |
| Cloudflare token | The stricter way: Claude can reach only one domain | `CLOUDFLARE_DNS_TOKEN` in `.env` | No |
| Address checker | Finds dead addresses before you send | Upload the file from `to-check`, download the result | Yes, to send |
| Instantly API key | Shares stops with Instantly | `INSTANTLY_API_KEY` in `.env` | Only with Instantly |
| Cloudflare Worker | A stop link in each email | `unsubscribe/README.md` | No |

You type passwords and keys in `.env` yourself. Never paste one in a chat.

## Let Claude add the DNS records

Four records prove that your email is real: MX, SPF, DKIM and DMARC. If your mailbox company adds them for you, only run the check. If your domain's DNS is at Cloudflare (the free plan works), Claude can add them. There are two ways.

### The quick way: sign in

Run these two lines in a terminal. A browser opens. Sign in to Cloudflare and allow DNS editing. Then restart Claude Code.

```
claude mcp add --scope user --transport http cloudflare https://mcp.cloudflare.com/mcp
claude mcp login cloudflare
```

Copy this to Claude Code:

```
Add the mail records for my cold email domain in Cloudflare.
Sending domain: [SENDING DOMAIN]. Main domain, never touch it: [MAIN DOMAIN]. DMARC reports go to [NAME]@[SENDING DOMAIN].
1. Read the records that are there now.
2. Show me a table: record, value, and "already there", "will add" or "in the way".
3. Use only the values I paste below. Do not guess or fix a value.
4. If there is no DMARC record, plan a TXT record named _dmarc with v=DMARC1; p=none; rua=mailto: and my report address.
5. There may be only 1 SPF record. Never delete or change a record. If one is in the way, stop and ask me.
6. Wait for my yes. Then add only the "will add" lines, with the proxy off, and run check-domain.
Values from my mailbox company: [PASTE THEM HERE]
```

This sign-in can reach every domain in your Cloudflare account. Read the table before you say yes.

### The strict way: a token for one domain

With this way the program itself refuses to touch your main domain.

1. Put your main domain in `never_send_from` in `config.json`. This tool then refuses to touch it.
2. In Cloudflare: **My Profile**, **API Tokens**, **Create Token**, template **Edit zone DNS**. Under Zone Resources pick only your sending domain. Type the token into `.env` as `CLOUDFLARE_DNS_TOKEN`. Never paste it in a chat.
3. Give Claude the records page of your mailbox company (a file, or the text). Claude saves them as `dns-records.json`, in the shape of `examples/dns-records.example.json`.
4. See the plan, then add them:

   ```
   python3 -m coldmail dns-setup your-sending-domain.com dns-records.json --reports-to you@your-sending-domain.com
   python3 -m coldmail dns-setup your-sending-domain.com dns-records.json --reports-to you@your-sending-domain.com --yes
   ```

It never deletes or replaces a record. If one clashes, it stops and changes nothing.

Copy this to Claude Code, with your own domains filled in:

```
My sending domain is [SENDING DOMAIN]. My main domain is [MAIN DOMAIN]. Never touch the main one.
1. Check that my main domain is in never_send_from in config.json. Add it if it is missing.
2. I will paste the DNS records from my mailbox company. Save them as dns-records.json, in the shape of examples/dns-records.example.json. Do not guess a value.
3. Run dns-setup without --yes and show me the plan in plain words.
4. Wait for my yes. Then run it with --yes.
5. Run check-domain. If a line says FAIL, wait 10 minutes and try again. Then tell me what to fix.
My Cloudflare token is in .env. Never open or print that file.
```

**Your domain is at another company?** Pick one:

- **Move only the DNS to Cloudflare (free).** Turn DNSSEC off at the company where you bought the domain, add the domain to a free Cloudflare account, and change the nameservers to the two Cloudflare shows you. Then use the prompt above.
- **Let Claude click for you.** With the Claude in Chrome extension, sign in to your domain company yourself, open the DNS page of the sending domain, and say:

  ```
  Look at the DNS records on this page for [SENDING DOMAIN]. Compare them with dns-records.json. Show me a table: already there, missing, and in the way. Change nothing yet. After my yes, add only the missing ones. Never delete or change a record. Stop before any page that asks for money or a password.
  ```
- **By hand.** Ask Claude: "Give me the missing records one at a time, with the exact text for each box."

DMARC starts at `p=none`, which only watches. After two weeks, read the reports. If all your real email passes, run `python3 -m coldmail dns-dmarc your-sending-domain.com quarantine`, look at the plan, and add `--yes`. Quarantine asks inboxes to put fakes in spam. If your own mail starts landing in spam, run it again with `none`.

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

Stops can land in the spam folder, so the sender finds that folder and reads it too. `python3 -m coldmail folders` shows which one it found. If it finds none, add the name to `spam_folders`, or set `no_spam_folder` to `true` when there really is none. Until then nothing is sent.

A stop can also come from an address you never wrote to, such as an assistant. That address is blocked at once. If the sender sees who it could be about, that person waits. If it cannot tell, all follow-ups from that mailbox wait. Run `python3 -m coldmail stops`, then `link-stop 12 34` (stop 12 is about person 34) or `link-stop 12 nobody`. A normal answer from another address, such as "sure, send it" from a private one, waits in the same list.

Writing to people who read Spanish? Set `spanish_stop_line` to `true` under `sender`.

Keep your mailbox and unsubscribe page open for at least 30 days after your last email. US law asks for that. It gives you 10 business days to honor a stop. This sender does it at once.

## One stop list for every tool

A person who says stop to one tool must not hear from another. Fill in `stop_sync` in `config.json`:

- **Nothing else sends for you:** `"only_sender": true`.
- **A newsletter or CRM sends too:** it can't write our shared list. Save its stops as a CSV file, put that file in `dnc_files`, and keep `only_sender` on `true` if nothing else sends. Save a new copy each day before you send. The sender blocks everyone in the file, but it can't tell if the file is old.
- **Another bot or program sends too:** put a private folder both can reach in `folder`, and the other tool's name in `others`. Each tool keeps its own file there. Before it sends, the other tool runs this, and sends nothing if it fails:

  ```
  python3 -m coldmail stop-list --folder SHARED_FOLDER --name mybot --others coldmail --add mybot-stops.csv --out everyone.csv
  ```

- **You use Instantly:** `"instantly": "api"` with `INSTANTLY_API_KEY` in `.env`. Without a key use `"instantly": "file"`, and each day run `block-file instantly-stops.csv --from-instantly` and upload `data/do-not-contact.csv` to Instantly's block list. Spam complaints are not in Instantly's API, so block those by hand.

The lists are read again right before each email and each export. A list that is missing, damaged or older than 24 hours stops all sending. Stops are only ever added. Keep the folder private and out of git.

No cold email is sent until `live` is `true`, the inbox test has passed, and you run with `--send`. Warm-up notes and inbox tests are the exception: they go only to people who said yes and to your own inboxes, and only when you ask for it.

## Good emails, checked as a group

- `add-drafts` and the review page compare all waiting emails after taking out names, companies and numbers. When more than 3 in 10 share almost the same subject, opening, second line or closing question, each one gets a note. Rewrite it, or tick the box to keep it.
- They also flag a follow-up that repeats the first email, a long pasted job title, an old fact written as news, and a claim that needs proof.
- When more than 1 in 4 people on a list were left blank, you see that too.
- `check-reply 7 answer.txt` runs the same kind of check on an answer you wrote. You send it yourself.
- `holdout "my list" --percent 20` leaves some people out by chance before you start. `results` shows bounces, replies, meetings, stops and complaints, also for each `pattern`. Under 200 people it says "too few to judge".

## Before you pay a mailbox company

Read its rules page and fill in `providers.mailbox`: the name, the page, the date, and if it allows cold email. Set `needs_unsubscribe_link` when it asks for a link in each email. Set `regulated_audience` to `true` when you write to a field like lending, insurance or health. Then the sender waits until you have a yes in writing (`written_yes_on`). For Instantly, add the same block as `providers.instantly`. A check older than 180 days no longer counts.

## The first weeks of a new mailbox

A new domain needs age and a little real mail. It should not sit silent, and it should not fake chats.

| When | What you do | Command |
|---|---|---|
| Week 1 | Add the 4 records. Send a test to your own inbox, answer it, and see the answer arrive | `warm-up record two-way --mailbox 1` |
| Weeks 2 to 4 | Real notes to people who said yes: 1, then 2, then 3 each weekday per mailbox. Claude writes, you read, the sender sends | `warm-up today`, then `warm-up send notes.json` |
| Week 2 or 3 | A small inbox check with 3 or more of your own inboxes | `inbox-test send --early`, then `inbox-test record --in-inbox 3 --total 3` |
| After day 30 | The final test: at least 8 of 10 of your own inboxes show it in the main inbox | `inbox-test send`, then `inbox-test record` |
| Week 1 of sending | At most 5 a day per mailbox, 10 in total | |
| Weeks 2 to 4 of sending | 10, then 15, then 20 per mailbox, still 10 in total. Each step needs your yes | `raise-limit --mailbox 1` |

### The automatic warm-up

1. Ask 10 to 20 people you know: "Can I send you a few short emails from my new address, and will you answer them?" Friends, suppliers and people in your trade are fine.
2. Put those who said yes in a CSV: `email,first_name,how_i_know_them,said_yes`. Load it with `python3 -m coldmail warm-up people friends.csv`.
3. Each weekday, tell Claude: **"Do today's warm-up notes."** It runs `warm-up today`, asks you for one true thing for each person, and writes `notes.json`. You read the notes, and after your yes they go out.

The sender keeps the pace, gives each person 5 days of rest, and leaves someone alone after 2 notes without an answer. It counts the answers by itself. A no or a stop ends it for good. Is a stop from an address it does not know? Then notes wait until you say who it was: run `warm-up list`, take that person off with `warm-up remove 3`, and run `warm-up remove nobody` to go on. Wrote one by hand? Use `warm-up record real-mail`.

Once a day, before it sends, it also looks up your domain on the Spamhaus blocklist. If the domain is on it, everything stops. `warm-up lists` does it now. Once a week, look at [Validity's list](https://lookup.validity.tools/heatwave) by hand too.

**Why not a warm-up network?** Those tools let strangers' mailboxes chat with each other by themselves. Spamhaus says that using one gets the domain listed, and Validity keeps a list of domains that did it. We found no independent test that shows they help.

- Follow-ups, inbox tests and the real mail you write down all use up the mailbox's limit. The total counts cold emails and follow-ups.
- More than 10 a day in total needs a higher `daily_total` and `raise-limit --total 20`.
- One complaint, or 3 bounces in a week, cuts each mailbox to 2 a day for a week. 2 complaints, 6 bounces or 1 missed stop halt everything.
- After more than 14 days without sending, the slow start begins again.
- `doctor` shows how far each mailbox is.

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
- The stop lists of your other tools are missing or old
- A stop came in and nobody has said yet who it is from
- The mailbox reached its daily limit
- 6 bounces, 2 spam complaints, or 1 email sent after a stop. These need `resume --fixed "what you fixed"`

If the connection drops in the middle of sending, that email is marked "not sure" and is never sent again.

## What it does not do

- It does not find addresses, and it does not guess them.
- It does not fake opens, clicks or conversations. Its warm-up sends real notes to people who said yes.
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
