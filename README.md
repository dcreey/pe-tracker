# Who Owns It? — data pipeline and site

**Live: [who-owns-it.usefulailab.org](https://who-owns-it.usefulailab.org)** · Part of [Useful AI Lab](https://usefulailab.org/projects/pe-tracker) · [Report a mistake](https://github.com/dcreey/pe-tracker/issues/new?template=mistake.yml)

Shows which local businesses are independent, corporate-chain, or private-equity-backed, by industry, from public records. Low cost: a simple website and data files stored online for a small fee, nothing else to run ([docs/costs.md](docs/costs.md)). Pilot: **Illinois and Ohio**. Live at https://who-owns-it.usefulailab.org. See [CONTEXT.md](CONTEXT.md) for the product and [docs/rough-draft.md](docs/rough-draft.md) for the original proposal.

```sh
mise install                          # Python 3.13 + uv + terraform + gcloud
mise exec -- uv run pipeline all      # fetch -> geocode -> classify -> build (region: il)
mise exec -- uv run pipeline serve    # preview at http://localhost:8080
mise exec -- uv run pipeline push     # upload staged data, site JSON and web/ to GCS
mise exec -- uv run pipeline pull     # fresh machine: restore staged data from GCS
```

| Step | What it does | Output |
| --- | --- | --- |
| `fetch` | Facility lists into one schema: CMS Provider Data (nursing homes + ownership disclosures, dialysis, hospice, home health) and Overture Maps Places for dentists and vets (one S3 scan, ~4 min, cached) | `data/staged/il/facilities.parquet` |
| `geocode` | Census batch geocoder (street level), ZIP centroid fallback; cached across runs | adds `lat`, `lon`, `geo_precision` |
| `scrape` | Fetches practice websites (`--limit`, default 100; `--limit 0` = all): homepage, then privacy, terms and about pages (found via links, off-host legal links included, then standard paths like `/privacy-policy`); falls back to the Internet Archive when a site is down. robots.txt honored, cached in `data/raw/web/`. Extracts ownership signals (copyright holders, "part of / managed by" sentences, outbound link domains) and records per-site page coverage. No paid API or LLM | `data/staged/il/web_signals.parquet` |
| `classify` | Assigns `pe` / `possible_pe` / `corporate` / `independent` / `nonprofit` / `unknown` with a plain-language `evidence` string | adds `status`, `parent`, `pe_sponsor`, `evidence`, `confidence` |
| `build` | Writes the static site data | `data/out/data/facilities.json`, `owners.json` (one entry per owner/operator with counts by industry and status), `meta.json` |

Config:
- `config/regions/*.yaml`: a region (state + initial map view). Add one and pass `--region`.
- `config/industries.yaml`: every industry the site filters by. `active` ones have a pipeline source; `planned` ones show as "soon" in the UI.
- `config/pe_firms.yaml`: curated owner-name → PE sponsor matches (needs human review), plus the weak "possible PE" name heuristics and exclusions.
- `config/source_dates.json`: when each source was last copied, and the date the source gives its own file. The download steps write it; commit it after a refresh.

**Dates (lab rule 38).** Every place, owner and chain shows its own date: "Updated" (the day a script copied the source, named beside it) and, for a known chain, "Reviewed" (`review.date` in `pe_firms.yaml`); with neither, "Not checked yet". `build` puts the dates in `meta.json` (`dates`; `pipeline/dates.py`) and `web/app.js` works out each entry's from its evidence sentence. `pipeline dates` refreshes only that part of an already built `meta.json`; use it only when nothing was downloaded since the build. `push` refuses data without dates.

Adding an industry = a loader in `pipeline/cms.py` (or a new source module) that returns rows in the facility schema, an entry in `industries.yaml`, and any matching rules in `pe_firms.yaml`. The classifier, build step and UI are industry-agnostic.

Cloud resources (GCS buckets, Cloud Run, service accounts) are Terraform in `infra/terraform`; see [docs/infrastructure.md](docs/infrastructure.md).

Full IL scrape: 3,738 sites; 2,973 loaded live, 58 via the Internet Archive, 545 failed (mostly dead domains) and 162 blocked by robots.txt (not fetched). Of the 3,031 loaded: privacy page found on 62%, terms on 39%, about on 84% (up from 58/36/82 after re-fetching 320 JavaScript-rendered sites in a headless browser, `scrape --render`). Most remaining misses are sites with no such link at all. Copyright lines often name the website vendor, not the owner.

Nursing-home owners come from CMS with role, ownership % (when CMS gives one) and start date; only organizations are kept, not individuals.

**Unseen owners (`possible_parent`).** The chain list only knows names we have seen, so classify also reads the saved legal/about page text (`web_texts.parquet`) and extracts *candidate* outside owners with ownership wording ("owned/operated/managed by", "subsidiary/division/affiliate of", "part of", "Contact X" + an out-of-state address). A candidate that is not a known vendor, association, product brand or ubiquitous name flags the practice as "Possible outside owner (review)" with the quote it came from. Everything found is kept in `web_candidates.parquet` (name, quote, strength, vendor/common flags, how many practices name it) so it can be validated, de-duplicated and added to `config/pe_firms.yaml` or `config/web_vendors.yaml` later. It is deliberately recall-biased: expect noise, and treat it as a worklist, not a finding.

**NPI registry (dentists).** `data/raw/nppes/` holds the monthly NPPES archive (download.cms.gov/nppes, ~1.2 GB; unpack `npidata_pfile_*.csv`, ~12 GB, then delete it). `pipeline/nppes.py` filters it to Illinois dental records (`_shared/nppes_il_dental.parquet`, ~17k NPIs) and matches them to our dentist places by phone / street address. It adds, without needing a website: the practice's NPI, its **parent organization** if the registry names one, an **out-of-state mailing address** (a possible corporate office), and a **shared authorized official** (the same person signing for many practices; shown only as a count and title, never the name). Standalone matches resolve many no-website places to "independent (low confidence)". Veterinarians are not in NPPES. Owners who run 3-9 offices and sign as owner are treated as local groups, not flagged.

**Site data is split by area** (like healthcare-map): `build` writes `data/out/data/overview.json` (counts per 3-digit ZIP prefix, draws the zoomed-out map), `z3/{zip3}.json` (the full facility rows for one prefix, fetched only for the area on screen), `owners.json` (loaded the first time an owner or chain is needed, with mini facility rows so its panel needs no area files), `zips.json` (ZIP centers for the ZIP filter) and `meta.json`. First page load is about 50 KB of data. Zoomed out (below zoom 8) the map shows one circle per ZIP area; zoomed in it shows facilities. The search box finds owners and chains everywhere and places in the areas loaded.

**Tests.** `mise exec -- uv run python -m unittest tests.test_smoke tests.test_sitemap` runs the whole pipeline, fetch to built site files, on a small invented dataset (`tests/smoke_fixtures.py`) and checks the answers. It contacts none of the real sources and never touches `data/`. CI runs it as `Smoke tests` on every push and pull request.

**Copy for AI.** The results list, each business card and each owner panel have a "Copy for AI" row: it copies that view's data as plain text (the page link, a small Markdown table, the site's status definitions and caveats, a suggested question) and has Ask Claude / ChatGPT / Grok / Perplexity links. Built only from data already loaded; the site sends nothing. Ownership wording is the site's own ("Possible PE (review)" stays a lead), with the evidence sentence and confidence. Up to 100 rows or 20,000 characters, saying how many were left out; the Ask links carry the data only when the link stays under 6,000 characters, otherwise they copy it first and open with a short "I'll paste it" prompt. The builders are in `web/app.js`; tests: `node --test tests/*.test.js`. Screenshots: `docs/screenshots/`.

**Self-hosted basemap.** `pipeline basemap` (needs the `pmtiles` CLI from `mise install`) extracts vector tiles for the loaded states from Protomaps' build of OpenStreetMap into `data/out/_basemap_full/usa.pmtiles` (a padded rectangle per state, zoom 13, ~360 MB for Illinois + Ohio, several GB nationwide), cuts it into 128 MB content-named pieces in `data/out/_basemap/tiles/` (listed in `basemap/usa.json`, so a CDN can cache them), plus fonts and icons, and `push` uploads them to the site bucket under `basemap/`. The site reads the pieces with HTTP range requests; there is no tile server and no third-party map service. It rebuilds on its own when a state is added (`--force` to refresh the OSM build; monthly is plenty). `pipeline serve` answers range requests locally too.
