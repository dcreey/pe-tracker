# System Design: Private Equity (PE) Ownership Tracker

## 1. Project Overview
A public, free-to-use web application and data pipeline designed to determine if local US businesses (dentists, veterinarians, and nursing homes) are genuinely independently owned or backed by private equity firms and corporate roll-ups.

## 2. Data Acquisition (Zero-Cost Public Sources)
Instead of purchasing B2B lead lists, the system will pull initial entity data (Name, Address, Website) from free federal and open-source databases. Total target volume is roughly 243,000 facilities.

*   **Dentists (~178,000):** CMS NPPES Bulk Download (NPI Registry). Filter the monthly CSV by Healthcare Provider Taxonomy Code `1223` (Dentists).
*   **Nursing Facilities (~15,000):** CMS Skilled Nursing Facility Ownership Data. This dataset already includes mandatory federal disclosures of PE and REIT ownership, bypassing the need for scraping entirely.
*   **Veterinarians (~50,000):** Overture Maps Foundation. Query the free "Places" dataset via Amazon Athena/Google BigQuery, filtering for the "Veterinarian" or "Animal Hospital" categories to extract business names and URLs.

## 3. Pipeline Architecture
For entities requiring web scraping (Dentists and Vets), the pipeline consists of four main phases:

### Phase 1: Targeted Web Scraping
*   **Target Pages:** Homepage, About Us, Privacy Policy, Terms of Service, and Footer.
*   **Tooling:** Managed scraping API (e.g., Firecrawl, Apify, Zyte) with headless browser rendering. Respect robots.txt and skip sites that refuse automated access.
*   **Volume:** ~228,000 sites × 4 pages = ~1,000,000 URLs.

### Phase 2: LLM Classification & Extraction
*   **Process:** Pass the scraped text into a fast, low-cost LLM (e.g., Gemini 1.5 Flash, Claude 3 Haiku).
*   **Prompting:** Instruct the model to analyze legal disclosures and footers for holding company names.
*   **Output:** Strict JSON schema format: `{"is_independent": false, "parent_company": "Great Lakes Dental Partners", "confidence_score": 0.95}`.

### Phase 3: Parent Company Verification
*   **Process:** If a parent company is flagged, verify its PE status.
*   **Tooling:** OpenCorporates API (to check if newly appointed board directors belong to out-of-state investment firms) and SEC EDGAR database (to cross-reference holding companies against registered investment advisers).

### Phase 4: Frontend Hosting & Storage
*   **Database:** Supabase (PostgreSQL) for fast, structured querying of the final dataset.
*   **Frontend:** Next.js or React hosted on Vercel/Netlify for low-latency search.
*   **Compute:** Google Cloud Run or AWS Lambda for serverless execution of the scraping cron jobs.

## 4. Cost Estimates

### Initial Build & Execution
*   **Data Acquisition:** $0 (Using public datasets)
*   **Scraping Costs:** ~$3,000 - $5,000 (Based on standard commercial rates of $3–$5 per 1,000 successful scrapes)
*   **LLM Inference:** ~$150 (~1.2 billion input tokens at current small-model pricing)
*   **Total Initial Cost:** < $5,000

### Ongoing Maintenance
*   **Strategy:** Implement a rolling update cron job. Rescrape 1/12th of the database monthly to keep data fresh, prioritizing businesses previously flagged as "Independent" (since PE acquisitions rarely revert).
*   **Monthly API/Scraping Cost:** ~$200 - $250
*   **Hosting/DB Cost:** ~$50
*   **Total Monthly Cost:** ~$300