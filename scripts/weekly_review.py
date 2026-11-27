"""Weekly judgment pass using the Claude API (Haiku by default).

For each ticker with queued items (plus a rotating set so every ticker gets a full
guidance check at least every 4 weeks, or all tickers when FULL=true), ask the model
to verify events against current company guidance and return JSON changes.
Changes pass hard guardrails before they touch events.yaml.

Env: ANTHROPIC_API_KEY (required), MODEL (default claude-haiku-5-5), FULL ("true"
to review every ticker), GITHUB_TOKEN + GITHUB_REPOSITORY (summary issue, alerts).
"""
import datetime as dt
import json
import os
import pathlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
EV_PATH = ROOT / "events.yaml"
QUEUE = ROOT / "review" / "queue.md"
STATE = ROOT / "state" / "last_reviewed.json"
API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL = os.environ.get("MODEL") or "claude-haiku-5-5"
FULL = os.environ.get("FULL", "").lower() == "true"
TODAY = dt.date.today()
ROTATE_DAYS = 28
MAX_SEARCHES = 6

events = yaml.safe_load(EV_PATH.read_text(encoding="utf-8")) or []
TICKERS = sorted({e["ticker"] for e in events if e["ticker"] != "ALL"})
queue_lines = QUEUE.read_text(encoding="utf-8").splitlines() if QUEUE.exists() else []
last = json.loads(STATE.read_text()) if STATE.exists() else {}
summary, applied, rejected = [], [], []

SYSTEM = f"""You maintain a biotech catalyst calendar used by a sell-side equity research associate.
Today is {TODAY}. Accuracy matters more than coverage. Use web search to check the company's own
sources (press releases, IR site, SEC filings, ASX for PYC) for current guidance.

Your job for ONE ticker:
1. Process each review-queue item: decide if it changes an event.
2. Check every upcoming catalyst event against the company's latest guidance (latest earnings
   release, 10-Q/10-K, corporate deck). Find milestones the calendar is missing.
3. For earnings events: only change a date if the company has ANNOUNCED the date.

Rules:
- status "confirmed" only when the company stated an exact date. Guided windows (Q3 2027,
  mid-2027, 2H 2027, year-end) use "due_by": "YYYY-MM" = last month of window, status "guided",
  and keep the window wording in the title.
- Never downgrade confirmed to estimated. Never change a confirmed date without a company source.
- When a catalyst has happened, keep it: set "date" to the day it happened, "status" to "confirmed",
  and "notes" to a one-line outcome. (This moves it off the end of its old window.)
- When guidance slipped, move date/due_by and put old timing in notes, e.g.
  "Moved from Q3 to Q4 2027 per 10-Q (2027-08-05)".
- Every change needs a "source" URL from the company, SEC, FDA, or a newswire.
- Titles short: drug, indication, event, window. No em dashes anywhere.
- Only add UPCOMING events (date today or later, or a window not yet ended). Record outcomes of past
  events only as notes on events already in the calendar.
- Every source must be the specific page (press release, filing), never a homepage or news index.
- If nothing needs changing, return an empty changes list. Do not invent milestones.

Reply with ONLY a JSON object in a ```json fence:
{{"changes": [
  {{"op": "update", "id": "<existing id>", "fields": {{"date"|"due_by"|"status"|"title"|"notes"|"time"|"nct": ...}},
    "reason": "<one line>", "source": "<url>"}},
  {{"op": "add", "event": {{"ticker": "...", "type": "catalyst"|"earnings", "title": "...",
    "date": "YYYY-MM-DD" or "due_by": "YYYY-MM", "status": "...", "notes": "..."}},
    "reason": "<one line>", "source": "<url>"}}
]}}"""


def fix_json(bad_text, err):
    """Cheap no-tools call that repairs malformed JSON (e.g. unescaped quotes)."""
    body = {"model": MODEL, "max_tokens": 4096,
            "messages": [{"role": "user", "content":
                          f"This JSON failed to parse ({err}). Return it corrected, same content, inside a "
                          f"```json fence and nothing else. Escape any double quotes inside strings.\n\n{bad_text}"}]}
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
        headers={"x-api-key": API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        resp = json.loads(r.read())
    return "".join(b.get("text", "") for b in resp["content"] if b.get("type") == "text")


def parse_changes(text):
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return json.loads(m.group(1)).get("changes", [])


class FatalAPI(Exception):
    pass


def call_claude(prompt):
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES}
    messages = [{"role": "user", "content": prompt}]
    for attempt_tool in (dict(tool, allowed_callers=["direct"]), tool):
        try:
            for _ in range(6):  # continue through pause_turn
                body = {"model": MODEL, "max_tokens": 4096, "system": SYSTEM,
                        "messages": messages, "tools": [attempt_tool]}
                req = urllib.request.Request(
                    "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                    headers={"x-api-key": API_KEY, "anthropic-version": "2023-06-01",
                             "content-type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=300) as r:
                    resp = json.loads(r.read())
                if resp.get("stop_reason") == "pause_turn":
                    messages = messages + [{"role": "assistant", "content": resp["content"]}]
                    continue
                return "".join(b.get("text", "") for b in resp["content"] if b.get("type") == "text")
            return ""
        except urllib.error.HTTPError as ex:
            err = ex.read().decode()
            if ex.code == 400 and "allowed_callers" in err and "allowed_callers" in attempt_tool:
                continue  # model doesn't take that field; retry without it
            if ex.code in (401, 403) or "credit balance" in err.lower() or "billing" in err.lower() \
                    or "spend limit" in err.lower():
                raise FatalAPI(f"API {ex.code}: {err[:300]}") from None
            if ex.code in (429, 529):
                time.sleep(60)
                continue
            raise RuntimeError(f"API {ex.code}: {err[:300]}") from None
    return ""


DATE = re.compile(r"^20\d\d-\d\d-\d\d$")
MONTH = re.compile(r"^20\d\d-\d\d$")
ALLOWED = {"date", "due_by", "status", "title", "notes", "time", "nct", "end"}


def clean(v):
    return re.sub(r"\s*\u2014\s*", ", ", v).replace("\u2013", "-").strip() if isinstance(v, str) else v


def valid_fields(f):
    if "date" in f and not DATE.match(str(f["date"])):
        return "bad date"
    if "due_by" in f and not MONTH.match(str(f["due_by"])):
        return "bad due_by"
    if "status" in f and f["status"] not in ("confirmed", "estimated", "guided"):
        return "bad status"
    if "time" in f and f["time"] and not re.match(r"^\d\d:\d\d$", str(f["time"])):
        return "bad time"
    return None


def apply(t, ch):
    src = str(ch.get("source") or "")
    reason = clean(ch.get("reason") or "")
    if not src.startswith("http") or len(urllib.parse.urlparse(src).path.strip("/")) < 12:
        return f"source URL missing or too generic: {src or 'none'}"
    if ch.get("op") == "update":
        e = next((x for x in events if x["id"] == ch.get("id") and x["ticker"] == t), None)
        if not e:
            return f"unknown id {ch.get('id')}"
        f = {k: clean(v) for k, v in (ch.get("fields") or {}).items() if k in ALLOWED}
        if not f:
            return "no allowed fields"
        bad = valid_fields(f)
        if bad:
            return bad
        if e["status"] == "confirmed" and f.get("status") == "estimated":
            return "tried to downgrade confirmed to estimated"
        if e["type"] == "earnings" and "date" in f and f.get("status", e["status"]) == "confirmed" \
                and not re.search(r"report|announce|results|conference call", reason, re.I):
            return "earnings date confirmed without announcement reason"
        new = {**e, **f}
        if new.get("date") and new.get("due_by"):
            new.pop("due_by" if "date" in f else "date")
        if new.get("status") == "guided" and not new.get("due_by"):
            return "guided without due_by"
        if new == e:
            return None
        e.clear()
        e.update(new, source=src, updated=str(TODAY))
        applied.append(f"{t}: {reason} [{e['id']}]")
        return None
    if ch.get("op") == "add":
        ev = {k: clean(v) for k, v in (ch.get("event") or {}).items()}
        if ev.get("ticker") != t or ev.get("type") not in ("catalyst", "earnings") or not ev.get("title"):
            return "bad new event"
        bad = valid_fields(ev)
        if bad or not (ev.get("date") or ev.get("due_by")):
            return bad or "new event needs date or due_by"
        if str(ev.get("date") or "9999") < str(TODAY) or str(ev.get("due_by") or "9999") < str(TODAY)[:7]:
            return "new event is already in the past (calendar tracks upcoming events only)"
        if ev.get("due_by"):
            ev.pop("date", None)
            ev["status"] = "guided"
        base = f"{t.lower()}-" + "-".join(re.sub(r"[^a-z0-9 ]+", " ", ev["title"].lower()).split()[:6])
        nid, i = base, 2
        ids = {x["id"] for x in events}
        while nid in ids:
            nid, i = f"{base}-{i}", i + 1
        out = {"id": nid, "ticker": t, "type": ev["type"], "title": ev["title"]}
        for k in ("date", "due_by", "end", "time", "nct"):
            if ev.get(k):
                out[k] = ev[k]
        out["status"] = ev.get("status", "guided")
        if ev.get("notes"):
            out["notes"] = ev["notes"]
        out.update(source=src, updated=str(TODAY))
        events.append(out)
        applied.append(f"{t}: ADDED {out['title']} [{nid}] ({reason})")
        return None
    return "unknown op"


def open_issues(prefix):
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (tok and repo):
        return []
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues?state=open&per_page=50",
                                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return [i for i in json.loads(r.read()) if i["title"].startswith(prefix) and "pull_request" not in i]


def gh(method, path, body):
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (tok and repo):
        return
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/{path}", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                                 method=method)
    urllib.request.urlopen(req, timeout=30)


# ---- pick tickers ----
alerts = []
try:
    alerts = open_issues("Catalyst alert")
except Exception as ex:  # noqa: BLE001
    summary.append(f"Could not read alert issues: {ex}")
alert_text = "\n".join(i.get("body") or "" for i in alerts)
pending = {t: [l for l in queue_lines if l.startswith("- [ ]") and f"| {t} |" in l] for t in TICKERS}
for t in TICKERS:
    pending[t] += [l for l in alert_text.splitlines() if l.startswith("- [ ]") and f"| {t} |" in l]
stale = sorted(TICKERS, key=lambda t: last.get(t, "2000-01-01"))
due = [t for t in stale if last.get(t, "2000-01-01") <= str(TODAY - dt.timedelta(days=ROTATE_DAYS))][:8]
todo = TICKERS if FULL else sorted({t for t in TICKERS if pending[t]} | set(due))

# ---- review ----
fatal = None if API_KEY else "ANTHROPIC_API_KEY secret is missing"
if fatal:
    todo = []
for t in todo:
    mine = [e for e in events if e["ticker"] == t]
    upcoming = [e for e in mine if str(e.get("date") or e.get("due_by")) >= str(TODAY - dt.timedelta(days=60))[:7]]
    prompt = (f"Ticker: {t}\n\nCurrent calendar events for {t} (YAML):\n"
              f"{yaml.safe_dump(upcoming, sort_keys=False, allow_unicode=True, width=1000)}\n"
              f"Review-queue items for {t}:\n" + ("\n".join(pending[t][:40]) or "(none)") +
              "\n\nVerify these events against current company guidance and process the queue items.")
    try:
        text = call_claude(prompt)
    except FatalAPI as ex:
        fatal = str(ex)
        break
    if "{" not in text:  # model answered in prose; ask once more for JSON only
        try:
            text = call_claude(prompt + "\n\nIMPORTANT: reply with ONLY the ```json fenced object, nothing else.")
        except FatalAPI as ex:
            fatal = str(ex)
            break
    try:
        try:
            changes = parse_changes(text)
        except json.JSONDecodeError as jerr:
            changes = parse_changes(fix_json(text, jerr))
    except Exception as ex:  # noqa: BLE001
        summary.append(f"{t}: review failed ({ex}); queue items left open")
        continue
    for ch in changes:
        why = apply(t, ch)
        if why:
            rejected.append(f"{t}: rejected change ({why}): {json.dumps(ch)[:300]}")
    queue_lines = [l.replace("- [ ]", "- [x]", 1) if l.startswith("- [ ]") and f"| {t} |" in l else l
                   for l in queue_lines]
    last[t] = str(TODAY)
    time.sleep(5)

# ---- tidy queue: drop checked items older than 30 days ----
cutoff = str(TODAY - dt.timedelta(days=30))
kept = []
for l in queue_lines:
    m = re.match(r"- \[x\] (\d{4}-\d\d-\d\d) ", l)
    if m and m.group(1) < cutoff:
        continue
    kept.append(l)

EV_PATH.write_text(yaml.safe_dump(events, sort_keys=False, allow_unicode=True, width=1000), encoding="utf-8")
QUEUE.write_text("\n".join(kept) + "\n", encoding="utf-8")
STATE.parent.mkdir(exist_ok=True)
STATE.write_text(json.dumps(last, indent=1, sort_keys=True))

# ---- report ----
if fatal:
    summary.insert(0, f"STOPPED EARLY: Claude API problem: {fatal}. Likely causes: API key revoked or deleted, "
                      "credit balance empty, or monthly spend limit hit. Fix it in the Claude Platform console, "
                      "update the ANTHROPIC_API_KEY repo secret if you made a new key, then re-run Actions > Weekly review.")
report = (f"Model: {MODEL}. Reviewed {len(todo)} tickers: {', '.join(todo) or 'none'}.\n\n"
          f"**Changes ({len(applied)})**\n" + ("\n".join(f"- {a}" for a in applied) or "- none") +
          (f"\n\n**Rejected by guardrails ({len(rejected)})**\n" + "\n".join(f"- {r}" for r in rejected) if rejected else "") +
          ("\n\n**Notes**\n" + "\n".join(f"- {s}" for s in summary) if summary else ""))
print(report)
pathlib.Path(ROOT / "review" / "last_commit_msg.txt").write_text(
    f"Weekly review {TODAY} ({MODEL})\n\n" + ("\n".join(applied) or "No event changes") + "\n")
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
        f.write(f"### Weekly review {TODAY}\n{report}\n")
try:
    for i in open_issues("Weekly review"):  # keep only the latest summary open
        gh("PATCH", f"issues/{i['number']}", {"state": "closed", "state_reason": "completed"})
    title = f"API problem: weekly review stopped {TODAY}" if fatal else f"Weekly review {TODAY}: {len(applied)} change(s)"
    gh("POST", "issues", {"title": title,
                          "body": report + "\n\ncc @gadmark"})
    for i in alerts:
        gh("POST", f"issues/{i['number']}/comments", {"body": f"Processed in weekly review {TODAY}."})
        gh("PATCH", f"issues/{i['number']}", {"state": "closed", "state_reason": "completed"})
except Exception as ex:  # noqa: BLE001
    print(f"GitHub issue update failed: {ex}")
