# Startups & scaleups — a Tommos module

Funded software companies for a Tommos workspace — the well-funded startups and scaleups PFLB
sells performance / load testing to. Each record is a **company** (a prospect, by its domain)
that has just announced a funding round; it lands on the board **Prospects** with the round as
evidence.

Built on the [Tommos module template](https://github.com/TommosCRM/tommos-module-template):
one function, `find`, run by Tommos on a schedule, in a sandbox, checked record by record.

## How it works

1. **Reads public funding-news feeds** (RSS): fintech.global, TechCrunch (venture / fintech /
   security), EU-Startups, tech.eu, techfundingnews. No key.
2. **Keeps real company rounds.** A rules-only filter drops the junk the pond learned to drop:
   VC-fund closes, rumoured ("in talks to raise") rounds, cancelled / withdrawn raises, and
   accelerator-cohort listicles ("X's startups raise €2bn"). Reasons go to the log.
3. **Resolves the company's own domain** from the article's outbound links — the domain is the
   identity, because names collide and domains do not. A round whose domain cannot be resolved is
   skipped with its reason rather than guessed at (a wrong domain silently merges two companies).
4. **Gives back a prospect**: `domain`, `name`, the round as `evidence` (headline, link, date,
   verbatim quote), `segment` = "Startups & scaleups", and `score` = the round size in USD.

No model, no key, deterministic. It reads only the feeds and the articles they link to — **never a
company's own website**, so the host list stays fixed and small.

## What it deliberately does not do

- **Qualification scoring.** The pond reads each company's own site for four signals (does it run
  software at scale, etc.). A sandbox module cannot reach an arbitrary host, and that scoring is the
  workspace's job downstream, not the finder's. The module's job is to find the funded company and
  prove the round.
- **History.** It accumulates from the day it starts; there is no bulk back-catalogue of private
  rounds. A named company's past round is recoverable by search, a full history is not.

## Knobs (top of `find.py`)

| Constant | Default | Meaning |
| --- | --- | --- |
| `FIRST_RUN_DAYS` | `10` | how far back the very first run (no cursor) looks |
| `MAX_ARTICLES` | `25` | article fetches per run, so a run stays inside the time limit |
| `SEEN_KEPT` | `400` | article links remembered in the cursor, so old stories are not re-read |

## Develop

```sh
npm install
pip install -r requirements.txt
npx tommos-module check . --entry find.py
```

The example `examples/a-day-of-funding/` is a real snapshot of the fintech.global feed (the other
feeds empty): five funded companies are found and resolved to their domains, each with its round as
evidence.

## Give it to the workspace

Push a tag (`git tag v0.1.0 && git push origin v0.1.0`), then in Tommos **Settings → Sources →
Add a module** give the repository link and the tag. The source starts in **Trial**; promote it to
**Live** after reading its trial report. No secrets to fill.
