# Public site: who-owns-it.usefulailab.org through Bunny CDN

The public site is the site bucket (`pe-tracker-prod-site`) served through a [bunny.net](https://bunny.net) pull zone. The Cloud Run service stays as it is, for private previews.

Visitors → Bunny CDN (caches at the edge) → `https://storage.googleapis.com/pe-tracker-prod-site/...`

## Why Bunny

The lowest cost we found that isn't Cloudflare, with no monthly fee:

| Option | Fixed cost | Per GB served |
| --- | --- | --- |
| **Bunny CDN, Standard network** | none (prepaid credit) | $0.01 North America and Europe, $0.03 Asia, $0.045 South America |
| Google Cloud CDN | ~$18/month for the load balancer | ~$0.08 |
| Firebase Hosting → Cloud Run | none | first 10 GB free, then $0.15 |
| Serving straight from the bucket | none | ~$0.12 (Cloud Storage internet egress) |

Bunny also fully supports HTTP range requests, which the map depends on (`basemap/usa.pmtiles` is read in pieces).

Google only bills when Bunny fetches a file it doesn't have yet (a cache fill), at Cloud Storage's internet egress rate.

## One-time setup

### 1. Make the site bucket readable

Bunny reads the bucket anonymously. In `infra/terraform`, create a `terraform.tfvars` containing `site_public = true`, then plan and apply (see [infrastructure.md](infrastructure.md)). This gives `allUsers` read access to the **site bucket only**; raw and staged stay private.

This step makes the published data public. Check first that every PE label comes from a reviewed entry in `config/pe_firms.yaml`.

Anyone who learns the bucket name can also download straight from Google, which skips the CDN and is billed at Google's rate. The $50 budget alert covers this.

### 2. Create the pull zone (bunny.net dashboard)

1. **CDN → Add Pull Zone**
   - Name: `who-owns-it` (gives `who-owns-it.b-cdn.net`)
   - Origin URL: `https://storage.googleapis.com/pe-tracker-prod-site`
   - Tier: **Standard**
   - Pricing zones: all on. To keep costs down you can turn off the expensive zones (Middle East & Africa, South America); visitors there are then served from the nearest enabled zone.
2. **Origin**
   - **Forward Host Header: off.** Google needs `Host: storage.googleapis.com`; with it on, every request fails.
3. **Caching → General**
   - Cache expiration time: **Respect origin Cache-Control**. `pipeline push` sets it per file (see `pipeline/storage.py`).
   - **Smart Cache: off.** It never caches JSON, which is most of the data.
   - Browser cache expiration: **match server cache expiration**.
   - Turn on **Optimize for large object delivery** (labelled "Optimize for video delivery" in some places). It caches `usa.pmtiles` in chunks, so a range request doesn't pull the whole file.
4. **Caching → Compression:** make sure gzip/Brotli compression is on. The bucket stores files uncompressed, and the JSON shrinks a lot.
5. **Edge rules**
   - **Home page.**
     - Action: *Change Origin URL* to `https://storage.googleapis.com/pe-tracker-prod-site/index.html`
     - Condition: *Request URL* matches `https://who-owns-it.usefulailab.org/` and `https://who-owns-it.b-cdn.net/`
     - The bucket has no "index page" setting, so without this rule `/` returns an error.
     - If `/` still errors after the step 7 checks, use a *Redirect* to `/index.html` instead.
   - **Web app.**
     - Action: *Override Cache Time* = 300 seconds
     - Condition: *Request URL* matches `*/`, `*.html`, `*.js` and `*.css`
     - `push` marks the web files `no-cache`, so without this rule every visit would go back to Google for them. With it, the edge refreshes them every 5 minutes; browsers still check every time.
6. **Hostnames:**
   - Add `who-owns-it.usefulailab.org`.
   - After the DNS record below resolves, click **Activate SSL** (free certificate) and turn on **Force SSL**.

### 3. DNS (Porkbun)

| Type | Host | Answer |
| --- | --- | --- |
| CNAME | `who-owns-it` | `who-owns-it.b-cdn.net` |

### 4. Check it

```sh
curl -sI https://who-owns-it.usefulailab.org/ | head -5                    # 200, text/html
curl -sI https://who-owns-it.usefulailab.org/data/overview.json | grep -i -E 'cache-control|cdn-cache'
curl -s -r 0-99 -o /dev/null -w '%{http_code}\n' https://who-owns-it.usefulailab.org/basemap/usa.pmtiles   # 206
```

Run the second command twice. The second response should show `CDN-Cache: HIT`.

## After each `pipeline push`

The web app is never cached for more than 5 minutes. The `data/*.json` files (including `meta.json`, which the page reads first) can be up to an hour stale at the edge. After a data update, use **Purge Cache** on the pull zone in the dashboard so the new data shows at once. A purge is free.

## Costs

Cache fills are billed by Google at Cloud Storage's internet egress rate; edge traffic is billed by Bunny at $0.01/GB in North America and Europe. Example: 1,000 visitors a month, each loading ~10 MB of map tiles and data, is 10 GB, which is **about $0.10 a month** from Bunny, plus a few GB of cache fills from Google. Bunny is prepaid: add credit and it is drawn down.
