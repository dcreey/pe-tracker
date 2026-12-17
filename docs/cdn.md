# Public site: who-owns-it.usefulailab.org through Cloudflare

Visitors → Cloudflare (free plan; caches at the edge) → Cloud Run `web` (nginx, public) → site bucket `pe-tracker-prod-site` (private, mounted read-only).

The other map, medical-costs.usefulailab.org, is set up the same way from the healthcare-map repo. Steps marked **(once)** are shared by both: do them only the first time.

## Why this setup

- **Cloudflare's free plan** has no charge for traffic. It only caches files up to 512 MB, which is why no published file may be over 128 MiB (`MAX_FILE` in `pipeline/storage.py`) and the base map is published in pieces.
- **Cloud Run as the origin**, not the bucket: nginx already serves `/` as `index.html`, compresses the JSON and sets every file's caching. The bucket stays private.
- **HTTP/2 end to end** between Cloud Run and nginx (the `h2c` port): over HTTP/1, Cloud Run refuses any response over 32 MiB, and Cloudflare fetches whole files to cache them.
- **A Cloud Run domain mapping** (free): Cloud Run picks the service by the requested hostname, and Cloudflare's free plan can't change it (that's Enterprise-only), so who-owns-it.usefulailab.org is mapped to the service.
- Google bills only when Cloudflare fetches a file it doesn't have yet (Cloud Run requests and internet egress, about $0.12/GB). Most files are cached for a year at the edge.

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

**Purge the CDN cache. This is required:** the edge keeps everything except content-named files for a year, so without a purge visitors keep seeing the old site.

In Cloudflare: **Caching → Configuration → Custom Purge → Hostname** `who-owns-it.usefulailab.org`. If hostname purge isn't offered on the free plan, use **Purge Everything**: it also empties the other map's cache (refilled from Google as visitors come back; a small cost) and doesn't affect the main site, which isn't proxied. A purge is free.

`push` sets two kinds of caching (`MAX_FILE`, `FOREVER` and `LONG` in `pipeline/storage.py`; `web/_config/nginx.conf` sets the same for the Cloud Run service):

| Files | Cache-Control | Edge | Browser |
| --- | --- | --- | --- |
| Content-named: `basemap/tiles/` | `public, max-age=31536000, immutable` | 1 year | 1 year |
| Everything else: page, app, `data/`, `basemap/usa.json`, map fonts and icons | `public, max-age=300, s-maxage=31536000` | 1 year, until purged | 5 minutes |

So visitors see a new release at most 5 minutes after the purge. Content-named files never need purging: a new build has new names, and the previous build's base map pieces stay for pages still open on it.

## Costs

Cloudflare's free plan: $0, whatever the traffic. Google: Cloud Run requests and internet egress only for cache fills (each file once per Cloudflare location until it's purged or replaced), plus storage. See [costs.md](costs.md).

## Origin secret

Only Cloudflare may use the Cloud Run service. A Cloudflare **Transform Rule** (Rules → Transform Rules → Modify Request Header) adds `X-Origin-Auth: <secret>` to every request for the map hostnames, and nginx answers `403` to anything without it, so the `run.app` address and anyone pointing the domain straight at Google get nothing. `/.well-known/` stays open for Google's certificate checks, and `/_config/` is never served.

- The secret is in `_config/origin-auth.conf` in the site bucket only (gitignored; never commit it). Off: `map $http_x_origin_auth $origin_denied { default 0; }`. On: `map_hash_bucket_size 128;` then `map $http_x_origin_auth $origin_denied { default 1; "<secret>" 0; }` (without the bucket size, a 64-character secret stops nginx from starting).
- The maintainer's copy is in `~/.config/usefulailab/` (`origin-secret.txt`, `origin-auth-on.conf`).
- nginx reads it at start, so after changing it: `gcloud run services update web --region us-central1 --update-labels redeploy=$(date +%s)`.
- To rotate: add the new value as a second `"<new>" 0;` line, restart, change the Cloudflare rule, then remove the old line and restart again.
- Checking the site directly: `curl -H "X-Origin-Auth: $(cat ~/.config/usefulailab/origin-secret.txt)" <run.app URL>`.
