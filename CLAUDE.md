# Who Owns It? (repo: pe-tracker)

Pipeline + static site mapping private-equity / corporate ownership of local businesses. Pilot regions: Illinois and Ohio. Live at https://who-owns-it.usefulailab.org. GCP project `pe-tracker-prod`.

- `healthcare-map` (../healthcare-map) is a design reference only. Never modify it.
- Run things through `mise exec -- uv run pipeline ...`. Cloud resources are Terraform only (docs/infrastructure.md); the one exception is the `redeploy`-label restart after an nginx change.
- Never state that a company is PE-owned unless it is a reviewed entry in `config/pe_firms.yaml`. Heuristic flags are `possible_pe`.
- Cost rule: no paid APIs for the pilot. Free sources only; validate on small subsets before scaling.
- No file published to the site bucket may be over 128 MiB (`MAX_FILE` in `pipeline/storage.py`; `push` refuses). CDNs only cache files up to a size. Split bigger outputs into content-named pieces, as `pipeline/basemap.py` does.
- Caching: content-named files (`basemap/tiles/`) and any `?v=` request (`app.js`, `styles.css`, `data/` files) are cached forever; map fonts and icons (`basemap/assets/`) for a year at the CDN; everything else for 60 seconds. `push` stamps `index.html` with `app.js?v=<hash>` and `styles.css?v=<hash>`, so publish `web/` only through `push`. Keep `pipeline/storage.py` and `web/_config/nginx.conf` in step (docs/cdn.md).
- Hosting: Cloudflare (free plan) → Cloud Run `web` (nginx) → private site bucket. Much of it lives in the Cloudflare dashboard and at Porkbun, not here. Read docs/cdn.md, "Live configuration", before changing nginx, Terraform, DNS, domains or caching, and update it after.
- No CDN purge after `pipeline push`. Purge only after `pipeline basemap --force` or a file uploaded outside `push`.
- Origin secret: nginx answers 403 unless Cloudflare's Transform Rule header matches `_config/origin-auth.conf` in the site bucket. That file must exist (nginx won't start without it), must keep `map_hash_bucket_size 128;`, and must never be committed or printed. `/_config/` must never be served. Check the `run.app` URL with the header (docs/cdn.md).
- Every nginx `location` repeats the security headers and the `$origin_denied` check. Keep the script allow-list in the Content-Security-Policy, and never allow `static.cloudflareinsights.com` (Cloudflare's injected analytics; the site promises no tracking).
- Keep `web_public = true` and Cloudflare SSL mode Full, not Full (strict). A new hostname needs both Cloudflare rules (cache, origin secret). HSTS covers every subdomain: HTTPS only.
- nginx changes: upload the config, restart with a `redeploy` label (docs/cdn.md). If the new revision fails, revert the bucket file first: it would also break the old revision's next start.
- Before turning DNSSEC off or moving DNS off Cloudflare, delete the DS record at Porkbun first. The domain has no email (null MX, SPF and DMARC reject).

<!-- lab-rules:start -->
## Useful AI Lab rules

This repository is part of the Useful AI Lab (usefulailab.org). The full rules, and the script that checks them, are in the lab's site repo: `docs/lab-rules.md` and `tools/audit-repos.js` in github.com/dcreey/useful-ai-lab. In short:

- No running cost: no paid servers or paid/metered APIs, AI included. No tracking, ads or third-party scripts.
- No secrets in the repo, ever. No private tooling blocks (such as `rtk-instructions`) in committed files.
- Pin everything: actions by commit SHA with the version as a comment, containers by digest, dependencies in a lock file or `==`, tools a workflow installs by version, downloaded binaries by sha256.
- Workflows: top-level `permissions:`, `persist-credentials: false` on checkout, values reach `run:` scripts through `env:`. Keep the Security workflow, CI and Dependabot green.
- Every search, filter, selection and other user action is kept in the URL's query parameters (a site's pages, and an app's web pages and deep links), so reload, back/forward and shared links restore it. Never anything personal (income, usage, copays, names, addresses, health details).
- Where it makes sense, every search result, record or page view has a "Copy for AI" button and Ask Claude / ChatGPT / Grok / Perplexity links, so a person can take what's on screen to their own AI. The site sends nothing itself; personal inputs only by the person's choice, never in a link.
- Every site keeps `sitemap.xml`, `llms.txt` and `robots.txt` current and consistent with the other lab sites, and updates them in the same change as its pages, data files or description. robots.txt allows everyone, AI crawlers included.
- Commit freely; push to main only when the owner says so (main is live).
<!-- lab-rules:end -->
