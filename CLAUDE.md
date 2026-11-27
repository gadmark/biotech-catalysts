# Maintaining the catalyst calendar

This repo builds subscribable ICS feeds from `events.yaml`. Mark Gad (equity research associate) subscribes to them in Outlook and Fantastical. Accuracy matters more than coverage.

## Weekly pass

1. Read `review/queue.md`. For each unchecked item, open the linked filing or release (or search the company's IR page and newswires) and decide whether it changes an event.
2. Also check, for every ticker: the latest earnings release or 10-Q/10-K guidance, and any new PDUFA dates, submissions, readouts or conference presentations. PYC is ASX-listed (check ASX announcements); IVA files 6-K/20-F.
3. Update `events.yaml`:
   - Never change an existing `id`. New events get a new lowercase `ticker-short-slug` id.
   - `status`: `confirmed` only when the company has stated an exact date. Guided windows ("Q3 2027", "mid-2027", "2H") use `due_by` set to the last month of the window, `status: guided`, and keep the window wording in `title`.
   - Never downgrade a `confirmed` date to an estimate. Never move a `confirmed` date without a company source.
   - When a catalyst happens, keep the event and add the outcome to `notes` (one line).
   - When guidance slips, move `due_by`/`date` and note the old timing in `notes`, e.g. "Moved from Q3 to Q4 2027 per 10-Q (2027-08-05)".
   - Add `nct` IDs for pivotal readouts when you can find them.
   - Add new guidance whenever it appears, including windows in 2028 and beyond. The daily job only projects earnings forward; catalysts past the current horizon come from this pass.
   - Also read any open GitHub issues titled "Catalyst alert"; apply what they flag and close them.
   - Set `source` to a URL and `updated` to today.
4. Mark processed queue items `[x]` and delete items older than 30 days that are checked.
5. Run `python scripts/build_ics.py` and confirm it succeeds.
6. Commit with a message listing each material change, one per line, e.g. `STOK EMPEROR topline moved Q3 -> Q4 2027 (10-Q)`. Push to `main`.

## Style

No em dashes in titles or notes. Keep titles short: drug, indication, event, window.
