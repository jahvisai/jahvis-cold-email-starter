# The Instantly version

Use this when you need about 100 or more new people a day, or you run it for a client. Below that, the sender in this repo costs less.

**Who owns what:** the business that sends owns the Instantly account, the domains and the mailboxes. If you set it up for a client, they sign up and pay, and they add you as a user.

## Before you pay

1. Check the current plan and price on Instantly's own page, and write down the date.
2. Read its rules for your type of business. Lenders and some other fields need to ask its sales team first.
3. Plan for 20 to 30 emails a day per mailbox at most, follow-ups included. 100 new people a day with one follow-up is about 200 emails a day, so 7 to 10 mailboxes.

## Set up

1. Buy 3 to 4 new domains. Never use your main one. Give each 2 to 3 mailboxes.
2. Check every domain: `python3 -m coldmail check-domain the-domain.com --dkim selector`.
3. Connect the mailboxes in Instantly and do the same first 30 days as in the main README: a test both ways, a few real emails, one early inbox check. Leave Instantly's warm-up network off.
4. Connect the stop lists. In Instantly: **Settings**, **API Keys**, make a key with scopes for leads and block list. Type it into `.env` as `INSTANTLY_API_KEY` and set `stop_sync` to `"instantly": "api"`. No key? Use `"file"`, and upload `data/do-not-contact.csv` to the block list by hand.
   Fill in `providers.instantly` too. The export refuses until both are done.
5. Write and approve with this repo as usual, then run `python3 -m coldmail export-instantly instantly.csv`. It pulls in new stops first, and it leaves out anyone whose check is old or whose text changed. This sender then leaves those people alone, so nobody hears from you twice.
6. In Instantly, make a campaign and upload the file. Use `{{subject_line}}` as the subject and `{{email_body}}` as the text. Add a second step 4 business days later with an empty subject and `{{follow_up_body}}`, and only for people who have one. Open the preview and read three people before you go on: the line breaks must look right.
7. Add your postal address, the line that says it is a business offer, and an unsubscribe line. Turn on "stop on reply" and "text only". Turn off open and link tracking.
8. Send the campaign to 10 of your own inboxes. Start only if 8 or more land in the main inbox.

## Every week

- Answer in Instantly's inbox (Unibox), from the mailbox that got the reply. Do not forward it to your main address first.
- With a key, stops and bounces go both ways each time `run` or `export-instantly` runs, so run `python3 -m coldmail run` every day. Without one, export them from Instantly each day and run `python3 -m coldmail block-file instantly-stops.csv --from-instantly`.
- Spam complaints are not in the API. Look at them in Instantly and block each with `block`.
- Pause when bounces go over 3 in 100 or two people mark you as spam.
- Count good replies and meetings held. Opens are not a goal.
