# PE Tracker — data pipeline and site

Shows which local businesses are independent, corporate-chain, or private-equity-backed, by industry, from public records. Pilot: **Illinois**. See [CONTEXT.md](CONTEXT.md) for the product and [docs/rough-draft.md](docs/rough-draft.md) for the original proposal.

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
| `scrape` | Pilot: fetches a sample (`--limit`, default 100, split dentists/vets, robots.txt honored, cached in `data/raw/web/`) of practice websites and extracts ownership signals (copyright holders, "part of / managed by" sentences, outbound link domains). No paid API or LLM | `data/staged/il/web_signals.parquet` |
| `classify` | Assigns `pe` / `possible_pe` / `corporate` / `independent` / `nonprofit` / `unknown` with a plain-language `evidence` string | adds `status`, `parent`, `pe_sponsor`, `evidence`, `confidence` |
| `build` | Writes the static site data | `data/out/data/facilities.json`, `meta.json` |

Config:
- `config/regions/*.yaml`: a region (state + initial map view). Add one and pass `--region`.
- `config/industries.yaml`: every industry the site filters by. `active` ones have a pipeline source; `planned` ones show as "soon" in the UI.
- `config/pe_firms.yaml`: curated owner-name → PE sponsor matches (needs human review), plus the weak "possible PE" name heuristics and exclusions.

Adding an industry = a loader in `pipeline/cms.py` (or a new source module) that returns rows in the facility schema, an entry in `industries.yaml`, and any matching rules in `pe_firms.yaml`. The classifier, build step and UI are industry-agnostic.

Cloud resources (GCS buckets, Cloud Run, service accounts) are Terraform in `infra/terraform`; see [docs/infrastructure.md](docs/infrastructure.md).

Scrape pilot findings (100 IL sites): 75 fetched, 20 failed, 5 blocked by robots.txt. Name matching alone catches branded chains (Aspen, Banfield, VCA); the scrape's added value is practices that keep their own name but say "owned by Heartland Dental" on their site (2 found). Known weak spot: copyright lines often name the website vendor, not the owner.
