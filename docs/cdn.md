# Public site: who-owns-it.usefulailab.org through Cloudflare

Visitors → Cloudflare (free plan; caches at the edge) → Cloud Run `web` (nginx, public) → site bucket `pe-tracker-prod-site` (private, mounted read-only).

The other map, medical-costs.usefulailab.org, is set up the same way from the healthcare-map repo. Steps marked **(once)** are shared by both: do them only the first time.

## Live configuration, and what breaks if it changes

Much of the setup lives in the Cloudflare dashboard (domain `usefulailab.org`), the Porkbun registrar and the site bucket, not in this repo. This is how it is set as of 2026-12-17. Change any of it only on purpose, and update this section.

**Request path:** visitor → Cloudflare (proxied CNAME `who-owns-it` → `ghs.googlehosted.com`) → Cloud Run domain mapping (`custom_domain` in Terraform) → service `web` (stock nginx, `web/_config/nginx.conf`) → private site bucket mounted read-only.

| Setting | Where | Value | If it changes |
| --- | --- | --- | --- |
| SSL/TLS mode | Cloudflare → SSL/TLS | **Full**, not Full (strict) | Google can't renew the domain mapping's certificate while Cloudflare proxies the record. Under Full (strict) the map breaks the day it expires. |
| Always Use HTTPS, minimum TLS 1.2 | SSL/TLS → Edge Certificates | on, 1.2 | — |
| HSTS | SSL/TLS → Edge Certificates | 6 months, includeSubDomains, no preload | Browsers refuse plain HTTP on every subdomain for 6 months. Never add an HTTP-only subdomain. |
| Cache Rule (maps) | Caching → Cache Rules | both map hostnames: eligible for cache, edge TTL from `Cache-Control`, browser TTL from origin | Without it HTML, JSON and fonts aren't cached and every visit hits Cloud Run. |
| Tiered Cache | Caching → Tiered Cache | Smart Tiered Caching **on** | Without it every Cloudflare location re-checks the page and small index files with Cloud Run every minute, instead of one central location: free at today's traffic, roughly $40–60 a month per map at millions of visits. |
| Transform Rule "origin secret" | Rules → Transform Rules → request headers | both map hostnames: set `X-Origin-Auth` to the secret | Without it every request gets **403** (see "Origin secret"). |
| Redirect Rule | Rules → Redirect Rules | `www.usefulailab.org/*` → `https://usefulailab.org/${1}`, 301 | — |
| Bots | Security settings, "Bot traffic" | Bot Fight Mode off; AI Crawler and Agent policies all **Allow**; Bot Preference Sync off; AI Labyrinth off; Browser Integrity Check off; lowest Security Level; managed ruleset **on** | Visitors on VPNs, headless browsers and AI tools get challenged or blocked. The managed ruleset only blocks attacks. |
| Cloudflare analytics (RUM) | automatic on the free plan; no working off switch | injected into every page | Blocked by the page's `Content-Security-Policy`. Never allow `static.cloudflareinsights.com`: the site promises no tracking. |
| DNSSEC | Cloudflare → DNS → Settings, plus a DS record at **Porkbun** (key tag 2371, algorithm 13, digest type 2) | on | Before moving DNS off Cloudflare or turning DNSSEC off, **delete the DS record at Porkbun first** and wait a day, or the whole domain stops resolving. |
| Email records | DNS | null MX (`.`), `v=spf1 -all`, `_dmarc` `v=DMARC1; p=reject;` | The domain can't send or receive email. Replace all three before setting up email. |
| `google-site-verification` TXT | DNS | keep | Proves domain ownership to Google; the Cloud Run domain mappings depend on it. |
| `web_public` | Terraform | `true` | Cloudflare can't sign in to Google. The origin secret is the access control. |

**Rules for changes in this repo:**

- **No purge after `pipeline push`:** visitors get the new version within a minute (see "After each `pipeline push`"). **Purge only after `pipeline basemap --force`** (map fonts and icons keep a year-long CDN lifetime) or after uploading a file outside `push`. Publish `web/` only with `push`: it stamps `index.html` with the scripts' versions, and a hand-uploaded `app.js` stays hidden behind the old stamp.
- **A new hostname for this site** must be added to both the Cache Rule and the Transform Rule, or it gets 403s.
- **Every nginx `location`** repeats the security headers and `if ($origin_denied) { return 403; }`: a location's own `add_header` replaces the server's. A new location must copy both.
- **Scripts:** the Content-Security-Policy allows scripts only from this site, `cdnjs.cloudflare.com/ajax/libs/maplibre-gl/` and `cdn.jsdelivr.net/npm/`. A script from anywhere else fails to load until the policy allows it.
- **`/_config/` is never served.** The whole bucket is nginx's web root, and `_config/` holds the origin secret.
- **nginx changes need a restart.** Upload `web/_config/nginx.conf` to the bucket's `_config/`, then `gcloud run services update web --region us-central1 --update-labels redeploy=$(date +%s)`. If the new revision fails to start, Cloud Run keeps the old one serving, but the bad file in the bucket also breaks the old revision's next cold start: **revert the bucket file first**, then read the logs.
- **To check the site directly** (the `run.app` URL), send the secret: `curl -H "X-Origin-Auth: $(cat ~/.config/usefulailab/origin-secret.txt)" <url>`. Without it you get 403, which is correct.

## Why this setup

- **Cloudflare's free plan** has no charge for traffic. It only caches files up to 512 MB, which is why no published file may be over 128 MiB (`MAX_FILE` in `pipeline/storage.py`) and the base map is published in pieces.
- **Cloud Run as the origin**, not the bucket: nginx already serves `/` as `index.html`, compresses the JSON and sets every file's caching. The bucket stays private.
- **HTTP/2 end to end** between Cloud Run and nginx (the `h2c` port): over HTTP/1, Cloud Run refuses any response over 32 MiB, and Cloudflare fetches whole files to cache them.
- **A Cloud Run domain mapping** (free): Cloud Run picks the service by the requested hostname, and Cloudflare's free plan can't change it (that's Enterprise-only), so who-owns-it.usefulailab.org is mapped to the service.
- Google bills only when Cloudflare fetches a file it doesn't have yet (Cloud Run requests and internet egress, about $0.12/GB). Content-named files are cached for a year at the edge; the page and small index files are re-checked every 60 seconds, which costs a tiny "not modified" reply when nothing changed.

## One-time setup

### 1. Add the domain to Cloudflare (once)

1. Create a free account at [cloudflare.com](https://dash.cloudflare.com/sign-up) and **Add a domain**: `usefulailab.org`, **Free** plan.
2. When it offers to **block AI crawlers** or manage `robots.txt`, say no: the site publishes `llms.txt` for them.
3. Check the imported DNS records. As of December 2026 there are just these two, both for Netlify. Set both to **DNS only** (grey cloud), so the main site keeps going straight to Netlify:

   | Type | Name | Content | Proxy |
   | --- | --- | --- | --- |
   | A | `@` | `75.2.60.5` | DNS only |
   | CNAME | `www` | `usefulailab.netlify.app` | DNS only |

   There is no email (MX), DNSSEC or CAA record to carry over.
4. Cloudflare shows two nameservers (like `xxx.ns.cloudflare.com`). At **Porkbun → Domain Management → usefulailab.org → Authoritative Nameservers**, replace Porkbun's four with those two.
5. Wait for Cloudflare to email that the domain is **Active** (minutes, at most a day). The main site stays up throughout.

To undo: put Porkbun's nameservers back (`curitiba`, `fortaleza`, `maceio`, `salvador`.ns.porkbun.com).

### 2. Prove to Google you own the domain (once)

1. Run `gcloud domains verify usefulailab.org`. It opens Google Search Console. Choose the **Domain** property type.
2. It gives a `TXT` record (`google-site-verification=…`). Add it in Cloudflare DNS: type `TXT`, name `@`.
3. Click **Verify** in Search Console. Use the same Google account as `gcloud`.

### 3. Map who-owns-it.usefulailab.org to the Cloud Run service

1. In `infra/terraform/variables.tf`, set the `custom_domain` default to `"who-owns-it.usefulailab.org"`.
2. `cd infra/terraform && ./tf plan`. It should add only `google_cloud_run_domain_mapping.web`. Then `./tf apply`.
3. In Cloudflare DNS, add:

   | Type | Name | Content | Proxy |
   | --- | --- | --- | --- |
   | CNAME | `who-owns-it` | `ghs.googlehosted.com` | **DNS only for now** |

   (`./tf output domain_mapping_records` shows the same record.)
4. Wait until Google's certificate is issued: usually 15 minutes, up to a day. It's done when `curl -sI https://who-owns-it.usefulailab.org/ | head -1` answers `HTTP/2 200` (before that it fails with a certificate error). Google can only issue it while the record is DNS only.
5. Switch the record to **Proxied** (orange cloud).

If the certificate is still pending after a day, delete and re-create the mapping (`./tf apply -replace=google_cloud_run_domain_mapping.web[0]`).

### 4. Cloudflare settings

**SSL/TLS → Overview (once):** mode **Full**, not Full (strict). Cloudflare still connects over HTTPS but won't fail if Google can't renew its certificate behind the proxy. Then **SSL/TLS → Edge Certificates → Always Use HTTPS**: on.

**Caching → Cache Rules → Create rule** (one rule can cover both maps):
- Name: `Maps: cache everything, as the origin says`
- When: **Hostname** is in `medical-costs.usefulailab.org`, `who-owns-it.usefulailab.org`
- Cache eligibility: **Eligible for cache**
- Edge TTL: **Use cache-control header if present, bypass cache if not**
- Browser TTL: **Respect origin TTL**

Without it, Cloudflare doesn't cache HTML, JSON or the map's font files.

**Security (once), so no visitor is challenged:**
- **Security → Bots:** Bot Fight Mode **off**; AI Scrapers and Crawlers **off** (allow).
- **Security → Settings:** Browser Integrity Check **off**; Security Level **Essentially Off** (or the lowest offered); Challenge Passage as is.
- **Overview → Managed robots.txt:** off.

Cloudflare's always-on DDoS protection can't be turned off. It acts on floods, not normal visitors.

### 5. Check it

```sh
curl -sI https://who-owns-it.usefulailab.org/ | grep -iE '^HTTP|cf-cache-status|cache-control'    # 200
curl -sI https://who-owns-it.usefulailab.org/basemap/usa.json | grep -iE 'cf-cache-status|age'      # run twice: HIT the second time
P=$(curl -s https://who-owns-it.usefulailab.org/basemap/usa.json | jq -r '.parts[0]')
curl -s -r 0-99 -o /dev/null -w '%{http_code}\n' https://who-owns-it.usefulailab.org/basemap/$P       # 206
```

Open who-owns-it.usefulailab.org in a private window, zoom around the map, and check nothing is challenged or blocked.

## After each `pipeline push`

Nothing: no purge. Visitors get the new version within a minute.

**Purge only** after `pipeline basemap --force` (new map fonts and icons) or after uploading a file outside `push`. In Cloudflare: **Caching → Configuration → Custom Purge → Hostname** `who-owns-it.usefulailab.org`. If hostname purge isn't offered on the free plan, use **Purge Everything**: it also empties the other map's cache (refilled from Google as visitors come back; a small cost) and doesn't affect the main site, which isn't proxied. A purge is free.

Caching is set by `web/_config/nginx.conf` (the Cloud Run service ignores the object metadata `push` also sets). A request with `?v=` names one version of a file, so it can be kept forever:

| Files | Cache-Control | Edge | Browser |
| --- | --- | --- | --- |
| Content-named: `basemap/tiles/` | `public, max-age=31536000, immutable` | 1 year | 1 year |
| Any request with `?v=`: `app.js` and `styles.css` (`push` stamps their content hash into `index.html`), and the files in `data/` (the app adds the build version from `data/meta.json`) | `public, max-age=31536000, immutable` | 1 year | 1 year |
| Map fonts and icons, `basemap/assets/` | `public, max-age=300, s-maxage=31536000` | 1 year, until purged | 5 minutes |
| Everything else: the page, `data/meta.json`, `basemap/usa.json` | `public, max-age=60, s-maxage=60` | 60 seconds | 60 seconds |

After 60 seconds Cloudflare asks Cloud Run whether the file changed (with Smart Tiered Caching, one central Cloudflare location asks for all of them) and gets a few-hundred-byte "not modified" reply if it didn't. Content-named files never need purging: a new build has new names, and the previous build's files stay for pages still open on it.

## Costs

Cloudflare's free plan: $0, whatever the traffic. Google: Cloud Run requests and internet egress only for cache fills (each content-named file once per Cloudflare location, plus the 60-second re-checks of the page and small index files: under 0.5 million requests a month with Smart Tiered Caching, inside Cloud Run's free allowance), plus storage. See [costs.md](costs.md).

## Origin secret

Only Cloudflare may use the Cloud Run service. A Cloudflare **Transform Rule** (Rules → Transform Rules → Modify Request Header) adds `X-Origin-Auth: <secret>` to every request for the map hostnames, and nginx answers `403` to anything without it, so the `run.app` address and anyone pointing the domain straight at Google get nothing. `/.well-known/` stays open for Google's certificate checks, and `/_config/` is never served.

- The secret is in `_config/origin-auth.conf` in the site bucket only (gitignored; never commit it). Off: `map $http_x_origin_auth $origin_denied { default 0; }`. On: `map_hash_bucket_size 128;` then `map $http_x_origin_auth $origin_denied { default 1; "<secret>" 0; }` (without the bucket size, a 64-character secret stops nginx from starting).
- The maintainer's copy is in `~/.config/usefulailab/` (`origin-secret.txt`, `origin-auth-on.conf`).
- nginx reads it at start, so after changing it: `gcloud run services update web --region us-central1 --update-labels redeploy=$(date +%s)`.
- To rotate: add the new value as a second `"<new>" 0;` line, restart, change the Cloudflare rule, then remove the old line and restart again.
- Checking the site directly: `curl -H "X-Origin-Auth: $(cat ~/.config/usefulailab/origin-secret.txt)" <run.app URL>`.
