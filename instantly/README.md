# The Instantly version

Use this when you need about 100 or more new people a day, or you run it for a client. Below that, the sender in this repo costs less.

**Who owns what:** the business that sends owns the Instantly account, the domains and the mailboxes. If you set it up for a client, they sign up and pay, and they add you as a user.

## Before you pay

1. Check the current plan and price on Instantly's own page, and write down the date.
2. Read its rules for your type of business. Lenders and some other fields need to ask its sales team first.
3. Plan the mailboxes. Every email to a person counts, so: new people a day x emails per person / daily limit = mailboxes. 100 people x 2 emails / 30 a day is 7 mailboxes. 100 people x 8 emails / 50 a day is 16.

## Set up

1. Buy 3 to 4 new domains. Never use your main one. Give each 2 to 3 mailboxes.
2. Check every domain: `python3 -m coldmail check-domain the-domain.com --dkim selector`.
3. Connect the mailboxes in Instantly and do the same first 30 days as in the main README: a test both ways, a few real emails, one early inbox check. Leave Instantly's warm-up off (it is a network, see the main README).
4. Connect the stop lists. In Instantly: **Settings**, **API Keys**, make a key with scopes for leads and block list. Type it into `.env` as `INSTANTLY_API_KEY` and set `stop_sync` to `"instantly": "api"`. No key? Use `"file"`, and upload `data/do-not-contact.csv` to the block list by hand.
   Fill in `providers.instantly` too. The export refuses until both are done.
5. Write and approve with this repo as usual, then run `python3 -m coldmail export-instantly instantly.csv`. It pulls in new stops first, and it leaves out anyone whose check is old or whose text changed. This sender then leaves those people alone, so nobody hears from you twice.
6. In Instantly, make a campaign and upload the file. Pick `Subject_line` as the subject and `Email_body` as the text from the list of variables. Add a second step 4 business days later with an empty subject and `Follow_up_body`, and only for people who have one. Open the preview and read three people before you go on: the line breaks must look right.
7. Add your postal address, the line that says it is a business offer, and an unsubscribe line. Turn on "stop on reply" and "text only". Turn off open and link tracking.
8. Test it first: make a second campaign with the same emails and only 10 of your own inboxes in it, and start that one. Start the real campaign only if 8 or more land in the main inbox.

## Move from the starter

You keep the domain, the DNS records, the mailboxes, their age and your stop list. The MX, SPF, DKIM and DMARC records stay as they are, because Instantly signs in to your mailbox and sends through it.

**When:** you want more people each day than your mailboxes can reach, and you answer replies the same day.

**What stops it:** a mailbox company without SMTP and IMAP logins, or a domain that somebody else owns. Check both before you buy.

| Step | Command | What happens |
|---|---|---|
| 1. Look | `python3 -m coldmail to-instantly` | What is missing, and the daily limits for each week |
| 2. Stop new people here | `to-instantly start --yes` | Open follow-ups still go out from here. Instantly cannot continue an old conversation |
| 3. Add the mailboxes | `to-instantly connect`, then with `--yes` | The same mailboxes in Instantly, with today's limit. No campaign starts. The passwords go straight from `.env` to Instantly |
| 4. Hand over | `to-instantly finish --yes` | Only when no follow-up is open. From now on only Instantly sends |
| 5. Leave out old contacts | `to-instantly history already-emailed.csv` | Upload it as a lead list. Keep "Check for duplicates" on |
| 6. New people | `export-instantly instantly.csv` | People you approved, as in "Set up" above |

Step 3 needs an Instantly key with the scopes accounts:read, accounts:create, leads:read, block_list_entries:read and block_list_entries:create. No key? In Instantly go to **Email Accounts**, **Add**, **Connect existing**, **IMAP/SMTP**, and type the same servers and logins that are in `config.json`.

Changed your mind? Pause the campaigns in Instantly, then run `to-instantly back --yes`.

Steps 3 and 6 were tested against a stand-in for Instantly, built from its API pages of December 28, 2026. Read the plan line by line the first time you do it for real.

### The daily limit after the move

Start where you were. Then go up by 5 a week to 30 per mailbox, which is what Instantly advises. After that 40 and 50, one step a week, only after 2 good weeks: fewer than 2 in 100 bounce, no complaint, and 8 of 10 in the inbox test. 50 is the most, follow-ups included. 1 complaint or 3 bounces in a week: go back one step.

## Longer sequences: up to 10 emails

More follow-ups catch people who were busy. They also bring more complaints when they say nothing new. So start with 2, and make it longer when 200 people got both and nobody complained.

- Emails 1 and 2 are personal and come from the export.
- Emails 3 to 10 are the same for everyone. Each one gives something: a tip, an example, words to copy, a free check. Change the point, not the wording.
- Wait 3 days or more, and longer near the end. The last one says that it is the last one.
- Never "did you get my last email?", never a made-up price or gift.
- A link is fine from email 3 on, one at most. A call link belongs in a late email.

Write them in `sequence.json`, like `examples/sequence.example.json`, and check them: `python3 -m coldmail check-sequence sequence.json`.

## Let Claude build the campaign

Instantly has its own connection for Claude. In a terminal:

```
claude mcp add --transport http --scope user instantly https://mcp.instantly.ai
```

Start Claude Code, type `/mcp`, pick **instantly**, then **Authenticate**. Sign in and click **Allow**. Then paste:

```
Build a paused campaign in Instantly. Never start it, and never turn on warm-up.

1. Read instantly.csv and sequence.json here. Show no email addresses.
2. Show me the plan first: the name, my sending hours, the mailboxes, the daily limit, each step with its wait days.
3. Wait for my yes. Then make the campaign: text only, stop on reply, open and link tracking off, unsubscribe line on, my postal address and the business offer line under each email.
4. Step 1 is Subject_line and Email_body. Step 2 has an empty subject and Follow_up_body. The rest comes from sequence.json. People with an empty Follow_up_body go in a second campaign that has only step 1, or they would get an empty email. In Instantly, a step's delay is the wait before the NEXT email.
5. Add the people, and skip anyone who is already in the workspace.
6. Read the campaign back and show me the 3 first emails as they will look.
```

You press start in Instantly yourself, after the inbox test.

## Every week

- Answer in Instantly's inbox (Unibox), from the mailbox that got the reply. Do not forward it to your main address first.
- With a key, stops and bounces go both ways each time `run` or `export-instantly` runs, so run `python3 -m coldmail run` every day. Without one, export them from Instantly each day and run `python3 -m coldmail block-file instantly-stops.csv --from-instantly`.
- Spam complaints are not in the API. Look at them in Instantly and block each with `block`.
- Pause when bounces go over 3 in 100 or two people mark you as spam.
- Count good replies and meetings held. Opens are not a goal.
