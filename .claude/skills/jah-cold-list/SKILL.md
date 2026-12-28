---
name: jah-cold-list
description: Build a small list of the right people for cold email from public records, maps or company sites, with a true fact and a source page for each. Use for "find leads", "build my cold email list" or "who should I email". Not for writing the emails.
---

# Build a small, checked list

Goal: 20 good people beat 500 weak ones. Every row must be a real person who still works there, with a page that proves it.

1. **Ask for the target** if AGENTS.md or config does not say: business type, area, size, job title.
2. **Start from a source anyone may use:** state licence files, a public register, Google Maps, or a trade group's public member page. Skip pages that say the list may not be used for selling, and pages behind a login.
3. **For each company, find** the person, their own work address as published by them or their company, or given by a paid finder the owner already has, and one true fact with its page address. The fact should be about their work and less than a year old.
4. **Never guess an address** from a pattern. If you find none, leave the person out.
5. **Save** a CSV: `email,first_name,last_name,company,title,city,source_url`. Keep the fact and its page in `facts.json` for the writer.
6. Add them: `python3 -m coldmail add-people list.csv --source "where it came from"`.
7. **Check the addresses.** Run `to-check to-check.csv`, let the owner upload it to an address checker, save the results as `results.csv`, then run `add-checks results.csv`. Only `ok`, `safe`, `valid` and `deliverable` pass. A catch-all or unknown result does not.

Tell the owner how many you looked at, how many had an address and how many passed. Do not print the addresses.
