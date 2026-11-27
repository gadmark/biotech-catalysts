# Biotech Catalysts

Subscribable calendar of earnings and clinical/regulatory catalysts for 25 biotech tickers.

## Subscribe

| Feed | URL |
|---|---|
| Everything | `https://gadmark.github.io/biotech-catalysts/all.ics` |
| Earnings only | `https://gadmark.github.io/biotech-catalysts/earnings.ics` |
| Clinical & regulatory only | `https://gadmark.github.io/biotech-catalysts/catalysts.ics` |

Browse as a list: https://gadmark.github.io/biotech-catalysts/

## How it updates

- **Daily (GitHub Action, `.github/workflows/update.yml`)**: `scripts/check_updates.py` checks Finnhub's earnings calendar and company news, SEC EDGAR filings, and ClinicalTrials.gov. It moves estimated earnings dates, confirms earnings dates from press releases, projects earnings 52 weeks forward so the feed always runs about 13 months ahead, and queues everything else in `review/queue.md`. News that looks date-moving (PDUFA extension, CRL, approval, topline, clinical hold) also opens a GitHub issue, which emails you. Then `scripts/build_ics.py` rebuilds `docs/`.
- **Weekly (GitHub Action, `.github/workflows/weekly.yml`, Sunday ~7pm ET)**: `scripts/weekly_review.py` sends each flagged ticker (plus a rotation so every ticker gets a full check at least every 4 weeks) to Claude Haiku via the API with web search. Claude returns proposed changes as JSON; guardrails reject anything without a source URL, any downgrade of a confirmed date, and unannounced earnings confirmations. Results post as a "Weekly review" issue (emails you). Run it by hand from the Actions tab with **full** checked to review every ticker, or set **model** to e.g. `claude-sonnet-5-5` for a deeper pass. Needs the `ANTHROPIC_API_KEY` repo secret.
- **By hand**: edit `events.yaml` on GitHub. Saving the file rebuilds the feeds automatically.

## Event fields (`events.yaml`)

| Field | Meaning |
|---|---|
| `id` | Stable unique ID. Never change it; calendars use it to update events in place. |
| `ticker` | Ticker, or `ALL` for conferences |
| `type` | `earnings`, `catalyst`, or `conference` |
| `title` | Event description |
| `date` | Exact date `YYYY-MM-DD` (use this or `due_by`) |
| `due_by` | Guided window end `YYYY-MM`; shown on the last day of that month |
| `end` | Optional last day for multi-day events |
| `time` | Optional `HH:MM` ET, makes it a timed event |
| `status` | `confirmed`, `estimated`, or `guided` |
| `nct` | Optional ClinicalTrials.gov ID; enables completion-date tracking |
| `notes`, `source`, `updated` | Context, where it came from, last change date |

Not investment advice. Catalyst timing comes from company guidance and often slips.
