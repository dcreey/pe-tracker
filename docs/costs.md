# What it costs to run: all 50 states, one year

An estimate, made December 2026, for running the full site: every state, data refreshed once a month, with modest traffic, served through the Bunny CDN described in [cdn.md](cdn.md). The industries are the active ones today: nursing homes, dialysis, hospice, home health, dentists and vets. The same numbers are shown on the project's page at usefulailab.org, and the one-year funding goal comes from them.

It covers running costs only. **It does not include anyone's time.**

## Result

| Item | Per month | One year |
| --- | --- | --- |
| Monthly update (cloud machine for about 2 days) | $5 | $60 |
| Storage (site files, working data, saved web pages) | $1 | $12 |
| Refilling the CDN after each update | $1 | $12 |
| Serving visitors through the CDN | $3 | $36 |
| Low-cost AI sorting of new and changed practice websites | $2 | $24 |
| **Running total** | **$12** | **$144** |
| First national run: gather and check every practice website once | | $10 |
| First AI sorting pass for every dentist and vet (about 100,000 websites) | | $20 |
| Buffer for failed runs and busy months (about 25%) | | $45 |
| Subtotal | | $219 |
| Margin for error (25% of the subtotal) | | $55 |
| **Estimated total** | | **$274** |
| **Funding goal, one year (rounded up)** | | **$300** |

## Assumptions and working

**Scale.** The pilot covers Illinois and Ohio, about 7% of the US population. Measured in December 2026: site files 392 MB (370 MB of base map at zoom 13, 22 MB of data), working data 34 MB. Illinois has about 4,200 dentist and vet places, 3,700 of them with websites.
- Scaled to the whole country: about 110,000 dentist and vet places, 100,000 of them with websites.
- Site data about 0.3 GB, plus a national base map of 3–5 GB.
- Working data about 1 GB.
- Saved web pages several GB (the raw bucket deletes them after 30 days).

**Monthly update: $5.** Federal (CMS) data, Overture Maps places and the NPI registry are free to download. Websites are re-checked only when they are new or have changed. Assumed: 2 days on an e2-standard-8 Spot machine, about $0.08 an hour × 48 hours ≈ $4, plus about $1 for a 100 GB disk while it exists.

Website checking is the slow part. The pilot measured about 2.5 minutes per 100 sites with 8 workers, so a full pass of 100,000 sites is about 40 hours on one machine. A standard (non-Spot) machine costs about 3× as much.

**Storage: $1.** About 15 GB in Standard storage at $0.020 per GB-month.

**Refilling the CDN: $1.** After each update the data files change (about 0.3 GB). The base map changes only when it is rebuilt. Google bills the refill at about $0.12/GB.

**Serving visitors: $3.** "Modest traffic" means 50,000 visits a month. A visit loads about 5 MB, mostly map tiles; the data is small (about 50 KB on first load), so 250 GB a month in total. Bunny charges $0.01/GB in North America.

**AI sorting: $2 a month, $20 for the first pass.** Planned for dentists and vets, which have no official ownership list: a low-cost model reads each practice's saved legal and about pages and sorts it. Assumed Claude Haiku 5.5 ($0.10 per million input tokens, $0.50 per million output), run through the Batch API at half price. About 3,000 tokens in and 200 out per site:
- **Full pass:** 100,000 sites is 300 million tokens in ($30) and 20 million out ($10). At half price, about $20.
- **Later months:** only new or changed sites, assumed 10%, about $2.

The pilot rule is still free tools only (see CLAUDE.md). This line is for after the free method has been checked by hand on the Illinois sample.

**Buffer: $45.** About 25% of the running total plus the one-time items, for re-runs and busy months.

**Margin for error: $55.** A further 25% on the subtotal, because everything is scaled up from 2 states.

## Not included

- **The domain (usefulailab.org):** about $11 a year, shared by every project on the site.
- **People's time:** reviewing owners in `config/pe_firms.yaml` and answering corrections.
- **More industries:** doctors' practices, home services and funeral homes are planned. Home services alone could be several hundred thousand businesses, which would roughly double or triple the website-checking and AI lines.

## Prices used

- Google Cloud (us-central1): Spot e2-standard-8, balanced persistent disk, Standard storage, internet egress.
- Bunny CDN: Standard network pricing.
- Anthropic: Claude Haiku 5.5 price list and the Batch API discount.

Check all three again before quoting these numbers anywhere. They change.
