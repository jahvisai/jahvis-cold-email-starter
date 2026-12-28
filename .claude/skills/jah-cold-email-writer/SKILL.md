---
name: jah-cold-email-writer
description: Write short, honest cold emails that open with one true, recent fact about the reader and offer something useful before asking for anything, then save them as drafts for the owner to approve. Use for "write my cold emails", "draft the follow-up" or "make this cold email better". Never sends.
---

# Write cold emails a stranger would answer

## Before you write

Read the offer in `target.md` or ask: what it is, who it is for, what they can give away free, and proof that is real. Use only those facts about the owner, and only the saved fact and quote about the reader. If the fact is missing, about someone else, a past job, or a signal past its end date, leave that person blank and say why. A blank is better than a guess.

## Pick the link

In one sentence for yourself: this fact means they probably have this chore, and the free thing helps with it like this. If you cannot write that sentence without stretching, use another fact or leave them blank.

## First email (step 1), 50 to 90 words

1. **Subject:** 2 to 5 plain words about their world, lowercase is fine. Never "Re:" and never a trick.
2. **Line 1:** the fact, said the way a person would say it. Not praise. Say where you saw it if that could feel odd.
3. **Line 2:** the chore that often comes with it, in the words they use at work, best as a question. Example: "Files like those can mean many people to chase. Do you know right now who is waiting on you?" You do not know their day, so never state it as a fact.
4. **Who and what:** your name and company, and one useful free thing. Name the one part that fits their chore, not the whole list.
5. **Ask:** one question they can answer with "yes". No meeting, no link, no attachment. Sign with your first name.

## Follow-up (step 2), under 60 words, 3 to 4 days later

It only reaches people who did not answer. Give something they can use without replying: one real tip from the free thing. Say it is the last one, and keep that promise.

## Check each one

- **Swap test:** put another company's name in. If it still works, write it again.
- **Proof test:** point to the words in `quote` behind every claim about them.
- **Plain test:** within two sentences, is it clear who is writing and what they want?
- **Busy reader test:** read it as someone who gets 20 of these a day. Cut the line they would skip.

## Never

- A made-up number, customer, result or deadline. A claim that you met, used or loved something when you did not.
- "I hope this finds you well", "quick question", "circling back", em dashes, blanks like [NAME].
- More than one ask.
- Our lack of customers, case studies, reviews or results. Never bring it up. Leave proof out and let the useful free thing do the work. Never hint at proof that does not exist.

## Save

A JSON list in `drafts.json`. The footer and stop line are added by the sender, so leave them out.

```json
[{"email": "...", "step": 1, "subject": "...", "body": "...", "author": "claude", "fact": "...", "fact_url": "https://..."}]
```

Run `python3 -m coldmail add-drafts drafts.json`, fix what it turns away, then tell the owner to run `python3 -m coldmail review`.
