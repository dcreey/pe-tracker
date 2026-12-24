# What it costs to finish and run: all 50 states, one year

An estimate, made December 2026, for running the full site: every state, data refreshed once a month, with modest traffic, served through Cloudflare's free plan in front of the Cloud Run service ([cdn.md](cdn.md)). The industries are the active ones today: nursing homes, dialysis, hospice, home health, dentists and vets. The same numbers are shown on the project's page at usefulailab.org, and the one-year funding goal comes from them.

It covers running costs, AI, and the one-time cost of finishing the build with AI coding help. **It does not include anyone's time, and this project needs a lot of checking by people** (see the end).

## Result

| Item | Per month | One year |
| --- | --- | --- |
| Monthly update, re-checking every practice website (cloud machine for about 2 days) | $8 | $96 |
| Storage (site files, working data, saved web pages) | $1 | $12 |
| Refilling the CDN after each update | $1 | $12 |
| Serving visitors through the CDN (Cloudflare free plan) | $0 | $0 |
| Low-cost AI sorting new and changed dentist and vet websites | $2 | $24 |
| AI double-checking new chain and private-equity flags | $35 | $420 |
| AI researching newly found owners | $20 | $240 |
| **Running total** | **$67** | **$804** |
| First full run: gather and check every practice website | | $15 |
| First AI sorting of about 100,000 dentist and vet websites | | $20 |
| First AI double-check of about 55,000 flagged businesses | | $360 |
| First AI research of about 3,000 owners and chains | | $450 |
| AI coding help while building the rest: Claude Pro plan for 3 months | | $60 |
| Subtotal | | $1,709 |
| Margin for error (25%) | | $427 |
| **Estimated total** | | **$2,136** |
| **Funding goal, one year (rounded up)** | | **$2,150** |

Most of the money is checking, not hosting. Gathering, storing and serving the data is about $10 a month. The AI double-check and owner research are most of the rest.

## While in beta (until funded)

The data is refreshed **4 times a year** (January, April, July, October), on the owner's Mac rather than the cloud machine. Hosting then costs about **$16 a year** (storage about $12, CDN refills about $4). The AI checking above is part of the funded plan, with monthly refreshes; switch to it once the project is funded. The reminder is in `refresh.yml`.

## Building the rest (one time)

Measured from git history and the Claude Code session logs for this repo:

| | So far | Still to build (estimate) |
| --- | --- | --- |
| Time | about 17 active hours over 5 working days, Oct 1–8, 2026; 52 commits, about 5,000 lines | about 70 hours over 3 months, part-time |
| AI tokens | about 300 million, 98% of them cached re-reads of the code and conversation (Claude Sonnet 5.5) | about 1 billion |
| Value at pay-as-you-go API prices | about $50 | about $200 |
| Actual cost | covered by a Claude Pro plan ($20 a month) | the Pro plan for 3 months, $60 |

More is left here than has been built, relative to the Medical Cost Map:
- Loading every state, not just Illinois and Ohio.
- Finishing the dentist and vet method and checking it by hand.
- Building the AI sorting, double-check and owner-research steps.
- A review queue so people can work through the disagreements.
- The PECOS owner files for hospice and home health.
- Corrections from business owners, the public CDN, and getting ready for launch.

**How the tokens were counted:** each logged response's token usage, counted once per response. Priced at Claude Sonnet 5.5 rates ($2 per million input tokens, $10 per million output, $2.50–4 per million for cache writes, $0.10 per million for cache reads).

Pro plan limits can stretch the calendar time, not the cost. The checking work above is people's time, and it isn't in these hours.

## How much data, compared with the Medical Cost Map

Far less data, but much harder to check.

| | Who Owns It? | Medical Cost Map |
| --- | --- | --- |
| Now | Illinois and Ohio, about 21,700 businesses | 5 states, about 1.23 billion price rows |
| All 50 states (scaled by population) | about 300,000 businesses | about 4 billion price rows |
| Raw downloads per full run | about 100,000 websites plus free federal files | about 2 TB of hospital price files |

Measured in December 2026 in `data/staged/{il,oh}/facilities.parquet`:

| Industry | Illinois + Ohio | Flagged as chain, PE or possible PE |
| --- | --- | --- |
| Dentists | 14,468 | 1,173 |
| Vets | 3,370 | 785 |
| Nursing homes | 1,588 | 1,091 |
| Home health | 1,365 | 183 |
| Dialysis | 650 | 564 |
| Hospice | 318 | 122 |
| **Total** | **21,759** | **3,918 (18%)** |

Illinois and Ohio hold about 7.3% of the US population, so the national figures are about 14× these.

The Medical Cost Map costs more to process and serve, because of billions of rows and several GB of files. This project is cheap to process and serve. The hard part is being right about who owns each business: a wrong label on a small dental practice can hurt a real business. That is why the AI checking lines are large and why people still have to review the results.

## Assumptions and working

**Scale.** Site files today are 392 MB: 370 MB of base map at zoom 13, and 22 MB of data. Nationally that becomes about 0.3 GB of data plus a 3–5 GB base map, and about 1 GB of working data. Saved web pages run to several GB, and the raw bucket deletes them after 30 days.
- In Illinois, about 37% of dentist and vet places have a website.
- Nationally that is about 90,000–100,000 websites.

**Monthly update: $8.** Federal (CMS) data, Overture Maps places and the NPI registry are free to download. Ownership can change without a website changing, so every site is re-checked each month.
- The pilot measured about 2.5 minutes per 100 sites with 8 workers. A full pass of 100,000 sites is about 40 hours, plus extra time for JavaScript-heavy sites that need a headless browser.
- Assumed cost: an e2-standard-8 Spot machine for about 2 days (about $0.08 an hour), plus a 100 GB disk while it exists.
- A standard (non-Spot) machine costs about 3× as much.

**Storage, CDN refill, serving: $2 together.**
- **Storage:** about 15 GB in Standard storage.
- **Refill:** each update has a new build version (and a base map rebuild has new piece names), so Cloudflare fetches the changed data (about 0.3 GB) and the base map (3–5 GB nationally) from Cloud Run again, billed by Google at about $0.12/GB. Cloud Run's own charges fall inside its free allowance.
- **Serving:** 50,000 visits a month at about 5 MB each, mostly map tiles, is 250 GB. Cloudflare's free plan doesn't charge for traffic, so more visitors barely change the cost. The page and small index files are re-checked with Cloud Run every 60 seconds: with Cloudflare's Smart Tiered Caching (free) that stays inside Cloud Run's free allowance at any traffic; without it, millions of visits a month could cost about $40–60 a month.

**AI sorting: $20 first pass, $2 a month.** A low-cost model reads each practice's saved legal and about pages and sorts it. Assumed Claude Haiku 5.5 ($0.10 per million input tokens, $0.50 per million output) through the Batch API at half price, with about 3,000 tokens in and 200 out per site.
- **First pass:** 100,000 sites is about $20.
- **Later months:** only new or changed sites, assumed 10%.

**AI double-check: $360 first pass, $35 a month.** A second opinion from a stronger model on every business flagged as chain, private-equity or possible private-equity: about 18% of businesses, so about 55,000 nationally. It reads the evidence and the source pages and agrees, disagrees, or sends the case to a person.
- Assumed Claude Sonnet 5.5 ($2 per million input tokens, $10 per million output) through the Batch API at half price.
- About 5,000 tokens in and 300 out per business: 275 million tokens in (about $275) and 16.5 million out (about $83).
- **Later months:** new or changed flags, assumed 10%.

**AI owner research: $450 first pass, $20 a month.** Each owner or chain name found (management companies, holding companies, chains) needs to be traced to whoever is behind it, with sources, before it can go into `config/pe_firms.yaml`. Assumed about 3,000 distinct owners nationally.
- Each owner: a capable model with web search, about 5 searches (web search is $10 per 1,000) and about 40,000 tokens. That's about $0.15 per owner.
- **Later months:** newly found owners.
- Only reviewed entries can label a business private-equity owned (see CLAUDE.md). The AI research speeds up that review; it doesn't replace it.

**Margin for error: $436.** 25% on the subtotal. It covers the estimate being off (only Illinois and Ohio have been run, the website checking hasn't been timed at national scale, and the AI checking hasn't been tried at all), as well as re-runs and busy months.

The pilot rule is still free tools only (see CLAUDE.md). The AI lines are for after the free method has been checked by hand on the Illinois sample.

## Not included

- **People checking results.** This is the biggest cost, and it isn't in the table.
  - Review every owner before it goes into `config/pe_firms.yaml`.
  - Hand-check a sample of each industry in each new state.
  - Look into every business where the AI double-check disagrees.
  - Answer corrections from business owners.
  - At even 2 minutes per flagged business, the first national pass is about 1,800 hours. The AI double-check is meant to cut that to the disagreements, but it still needs people.
- **More industries.** Doctors' practices, home services and funeral homes are planned. Home services alone could be several hundred thousand businesses, which would multiply the website-checking and AI lines.
- **The domain (usefulailab.org):** about $11 a year, shared by every project on the site.

## Prices used

- Google Cloud (us-central1): Spot e2-standard-8, balanced persistent disk, Standard storage, internet egress.
- Cloudflare: free plan (no charge for traffic; caches files up to 512 MB).
- Cloud Run: free monthly allowance (2 million requests, 180,000 vCPU-seconds).
- Anthropic:
  - Claude Haiku 5.5 and Claude Sonnet 5.5 prices, and the Batch API discount (half price).
  - Web search at $10 per 1,000 searches.
  - Claude Pro plan at $20 a month, and Claude Sonnet 5.5 prices for the token values.

Check them again before quoting these numbers anywhere. They change.
