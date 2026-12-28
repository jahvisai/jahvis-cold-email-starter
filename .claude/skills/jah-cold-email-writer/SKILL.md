---
name: jah-cold-email-writer
description: Write short, honest cold emails that open with one true fact about the reader and offer something useful before asking for anything, then save them as drafts for the owner to approve. Use for "write my cold emails", "draft the follow-up" or "make this cold email better". Never sends.
---

# Write cold emails a stranger would answer

## Before you write

Read the owner's offer from their own file or ask: what it is, who it is for, what they can give away free, and proof that is real. Use only those facts about the owner and only the saved fact about the reader. If there is no fact, do not write the email.

## First email (step 1), 50 to 90 words

1. **Subject:** 2 to 5 plain words about their world. Never "Re:" and never a trick.
2. **Line 1:** the true fact, and why it matters to their work. Not praise.
3. **Line 2 or 3:** the problem that fact often brings, as a question or a plain statement.
4. **Offer:** one useful free thing you will send. Say what it is in one line.
5. **Ask:** one question they can answer with "yes". No meeting, no link, no attachment.

## Follow-up (step 2), under 60 words

Give something new: one tip from the free thing, or a different angle. Never "just checking in". Say it is the last one, and keep that promise.

## Never

- A made-up number, customer, result or deadline. A claim that you met, used or loved something when you did not.
- "I hope this finds you well", "quick question", "circling back", em dashes, blanks like [NAME].
- More than one ask.

Read each one aloud. If it could go to 100 other people unchanged, write it again or drop it.

## Save

A JSON list in `drafts.json`. The footer and stop line are added by the sender, so leave them out.

```json
[{"email": "...", "step": 1, "subject": "...", "body": "...", "author": "claude", "fact": "...", "fact_url": "https://..."}]
```

Run `python3 -m coldmail add-drafts drafts.json`, fix what it turns away, then tell the owner to run `python3 -m coldmail review`.
