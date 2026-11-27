"""Daily check of public sources. Updates events.yaml where the rule is mechanical,
and appends anything that needs judgment to review/queue.md for the weekly pass.

Sources: Finnhub (earnings calendar + company news; needs FINNHUB_API_KEY),
SEC EDGAR submissions, ClinicalTrials.gov v2 (for events with an `nct` field).
Every source is wrapped so one failure never blocks the rest.
"""
import datetime as dt
import html
import json
import os
import pathlib
import re
import time
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
EV_PATH = ROOT / "events.yaml"
STATE = ROOT / "state"
QUEUE = ROOT / "review" / "queue.md"
TICKERS = ("WVE BIIB STOK VRTX DNLI MDGL ANNX ACIU AMLX DYN MAZE PRQR PRTA MTVA GPCR "
           "ALEC IBIO PEPG IVA VTVT JSPR PYC KRSA KLRA SABS").split()
UA = "biotech-catalysts research feed markadelgad@gmail.com"
TOKEN = os.environ.get("FINNHUB_API_KEY", "")
TODAY = dt.date.today()
FILING_FORMS = {"8-K", "10-Q", "10-K", "6-K", "20-F", "S-1", "S-3", "424B5"}

events = yaml.safe_load(EV_PATH.read_text(encoding="utf-8")) or []
changed = False
queue_items = []
log = []


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def load_state(name, default):
    p = STATE / name
    return json.loads(p.read_text()) if p.exists() else default


def save_state(name, obj):
    STATE.mkdir(exist_ok=True)
    (STATE / name).write_text(json.dumps(obj, indent=1, sort_keys=True))


URGENT_RE = re.compile(r"PDUFA|complete response|\bCRL\b|approv|extend|extension|topline|top-line|"
                       r"clinical hold|delay|discontinu|terminat|refuse to file", re.I)
urgent_items = []


def queue(ticker, text, check_urgent=True):
    line = f"- [ ] {TODAY} | {ticker} | {text}"
    queue_items.append(line)
    if check_urgent and URGENT_RE.search(text):
        urgent_items.append(line)


def earnings_for(ticker):
    return [e for e in events if e["ticker"] == ticker and e["type"] == "earnings"]


def nearest(ticker, date, window=30):
    best = None
    for e in earnings_for(ticker):
        gap = abs((dt.date.fromisoformat(str(e["date"])) - date).days)
        if gap <= window and (best is None or gap < best[0]):
            best = (gap, e)
    return best[1] if best else None


def touch(e, **kw):
    global changed
    diff = False
    for k, v in kw.items():
        if e.get(k) != v:
            e[k] = v
            diff = True
    if diff:
        e["updated"] = str(TODAY)
        changed = True


# ---------- 1. Finnhub earnings calendar (moves ESTIMATED dates only) ----------
def finnhub_calendar():
    if not TOKEN:
        log.append("Finnhub: no key, skipped")
        return
    q = urllib.parse.urlencode({"from": str(TODAY), "to": str(TODAY + dt.timedelta(days=150)), "token": TOKEN})
    rows = get_json(f"https://finnhub.io/api/v1/calendar/earnings?{q}").get("earningsCalendar", [])
    n = 0
    for r in rows:
        t = r.get("symbol")
        if t not in TICKERS or not r.get("date"):
            continue
        fd = dt.date.fromisoformat(r["date"])
        if fd > TODAY + dt.timedelta(days=45):
            continue  # far-out Finnhub small-cap dates are placeholders; keep pattern estimate
        e = nearest(t, fd, window=35)
        if e and e["status"] == "estimated" and str(e["date"]) != r["date"]:
            old = e["date"]
            touch(e, date=r["date"], source=f"Finnhub earnings calendar (estimate), moved from {old}")
            n += 1
    log.append(f"Finnhub calendar: {len(rows)} rows scanned, {n} estimated dates moved")


# ---------- 2. Finnhub company news (confirms earnings dates, flags catalysts) ----------
MONTHS = "january february march april may june july august september october november december".split()
DATE_RE = re.compile(r"\b(" + "|".join(m[:3] for m in MONTHS) + r")[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)", re.I)
TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\s*(?:ET|EST|EDT|Eastern)", re.I)
EARN_RE = re.compile(r"(to|will)\s+(report|announce|host|hold).{0,80}(results|financial|earnings|conference call|webcast)", re.I)
CAT_RE = re.compile(r"topline|top-line|PDUFA|approv|FDA|BLA|NDA|MAA|CHMP|Phase\s*[123]|interim|readout|data|"
                    r"clinical hold|complete response|breakthrough|fast track|priority review|offering|financing", re.I)


NAMES = {"WVE": "Wave Life", "BIIB": "Biogen", "STOK": "Stoke", "VRTX": "Vertex", "DNLI": "Denali",
         "MDGL": "Madrigal", "ANNX": "Annexon", "ACIU": "AC Immune", "AMLX": "Amylyx", "DYN": "Dyne",
         "MAZE": "Maze", "PRQR": "ProQR", "PRTA": "Prothena", "MTVA": "MetaVia", "GPCR": "Structure Therapeutics",
         "ALEC": "Alector", "IBIO": "iBio", "PEPG": "PepGen", "IVA": "Inventiva", "VTVT": "vTv",
         "JSPR": "Jasper", "PYC": "PYC", "KRSA": "Korsana", "KLRA": "Kailera", "SABS": "SAB Bio"}
NOISE_RE = re.compile(r"reiterat|maintains|assumes|initiates coverage|price target|upgrade|downgrade|"
                      r"stocks? (is|are|looks?|moving|to watch|slides|tumbles|soars|gains|rises)|"
                      r"business report|market (size|report)|has the market", re.I)


def about(t, headline):
    return NAMES[t].lower() in headline.lower() or re.search(rf"\b{t}\b", headline)


def finnhub_news():
    if not TOKEN:
        return
    seen = set(load_state("seen_news.json", []))
    frm = str(TODAY - dt.timedelta(days=7))
    confirmed = flagged = 0
    for t in TICKERS:
        q = urllib.parse.urlencode({"symbol": t, "from": frm, "to": str(TODAY), "token": TOKEN})
        try:
            items = get_json(f"https://finnhub.io/api/v1/company-news?{q}")
        except Exception as ex:  # noqa: BLE001
            log.append(f"Finnhub news {t}: {ex}")
            continue
        time.sleep(1.1)  # free tier: 60 calls/min
        for it in items:
            key = str(it.get("id") or it.get("url"))
            if key in seen:
                continue
            seen.add(key)
            headline = it.get("headline", "")
            if not about(t, headline) or NOISE_RE.search(headline):
                continue
            text = f"{headline} {it.get('summary', '')}"
            url = it.get("url", "")
            if EARN_RE.search(text):
                m = DATE_RE.search(text)
                if m:
                    mon = [x[:3] for x in MONTHS].index(m.group(1)[:3].lower()) + 1
                    try:
                        cd = dt.date(int(m.group(3)), mon, int(m.group(2)))
                    except ValueError:
                        cd = None
                    e = nearest(t, cd, window=30) if cd and cd >= TODAY else None
                    if e:
                        tm = TIME_RE.search(text)
                        hhmm = None
                        if tm:
                            h = int(tm.group(1)) % 12 + (12 if tm.group(3).lower() == "p" else 0)
                            hhmm = f"{h:02d}:{tm.group(2)}"
                        kw = dict(date=str(cd), status="confirmed", source=f"Company press release: {url}")
                        if hhmm:
                            kw["time"] = hhmm
                        touch(e, **kw)
                        confirmed += 1
                        queue(t, f"Earnings date auto-confirmed as {cd}{' ' + hhmm + ' ET' if hhmm else ''} "
                                 f"from: {it.get('headline')} {url} (verify)")
                        continue
                queue(t, f"Possible earnings-date release, could not auto-parse: {it.get('headline')} {url}")
                flagged += 1
            elif CAT_RE.search(text) and it.get("source", "").lower() not in ("seekingalpha", "seeking alpha"):
                queue(t, f"News: {it.get('headline')} ({it.get('source')}) {url}")
                flagged += 1
    save_state("seen_news.json", sorted(seen)[-5000:])
    log.append(f"Finnhub news: {confirmed} earnings dates confirmed, {flagged} items queued")


# ---------- 3. SEC EDGAR new filings (+ milestone guidance extraction) ----------
GUIDE_RE = re.compile(
    r"(expect|anticipat|plan|on track|intend|remain|guid|target)\w*[^.;]{0,220}?"
    r"\b(Q[1-4]|[12]H|first quarter|second quarter|third quarter|fourth quarter|first half|second half|"
    r"mid-|year-end|end of|early|late|by the end)[^.;]{0,40}?20\d\d", re.I)


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode("utf-8", "ignore")
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def guidance_sentences(base, doc, form, limit=15):
    docs = [doc]
    if form in ("8-K", "6-K"):  # the press release usually sits in exhibit 99
        idx = get_json(f"{base}/index.json")
        docs += [i["name"] for i in idx["directory"]["item"]
                 if re.search(r"ex-?99|ex99|dex99", i["name"], re.I) and i["name"].endswith((".htm", ".html"))]
        time.sleep(0.2)
    out = []
    for d in docs:
        text = fetch_text(f"{base}/{d}")
        time.sleep(0.2)
        for s in re.split(r"(?<=[.;])\s+", text):
            if len(s) < 400 and GUIDE_RE.search(s) and "forward-looking" not in s.lower():
                s = s.strip()
                if s not in out:
                    out.append(s)
            if len(out) >= limit:
                return out
    return out


# ---------- 3b. EDGAR filing scan ----------
def edgar():
    ciks = load_state("ciks.json", {})
    if any(t not in ciks for t in TICKERS if t != "PYC"):
        data = get_json("https://www.sec.gov/files/company_tickers.json")
        for row in data.values():
            if row["ticker"] in TICKERS:
                ciks[row["ticker"]] = row["cik_str"]
        save_state("ciks.json", ciks)
    last = load_state("edgar_last.json", {})
    n = 0
    for t, cik in sorted(ciks.items()):
        try:
            sub = get_json(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
        except Exception as ex:  # noqa: BLE001
            log.append(f"EDGAR {t}: {ex}")
            continue
        time.sleep(0.2)  # SEC asks for <10 req/s
        rec = sub["filings"]["recent"]
        since = last.get(t, str(TODAY - dt.timedelta(days=3)))
        newest = since
        for form, fdate, acc, doc, items in zip(rec["form"], rec["filingDate"], rec["accessionNumber"],
                                                 rec["primaryDocument"], rec.get("items", [""] * len(rec["form"]))):
            if fdate <= since:
                break
            newest = max(newest, fdate)
            if form in FILING_FORMS:
                base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
                queue(t, f"{form} filed {fdate}{' (items ' + items + ')' if items else ''}: {base}/{doc}",
                      check_urgent=False)
                n += 1
                if form in ("8-K", "6-K", "10-Q", "10-K", "20-F"):
                    try:
                        for s in guidance_sentences(base, doc, form):
                            queue(t, f"Guidance in {form} {fdate}: \"{s}\"", check_urgent=False)
                    except Exception as ex:  # noqa: BLE001
                        log.append(f"EDGAR guidance {t}: {ex}")
        last[t] = newest
    save_state("edgar_last.json", last)
    missing = [t for t in TICKERS if t not in ciks]
    log.append(f"EDGAR: {n} new filings queued" + (f"; not on EDGAR: {', '.join(missing)}" if missing else ""))


# ---------- 4. ClinicalTrials.gov primary completion dates ----------
def ctgov():
    n = 0
    for e in events:
        nct = e.get("nct")
        if not nct:
            continue
        try:
            s = get_json(f"https://clinicaltrials.gov/api/v2/studies/{nct}?fields=protocolSection.statusModule")
        except Exception as ex:  # noqa: BLE001
            log.append(f"CT.gov {nct}: {ex}")
            continue
        sm = s.get("protocolSection", {}).get("statusModule", {})
        pcd = sm.get("primaryCompletionDateStruct", {}).get("date")
        status = sm.get("overallStatus")
        prev = e.get("ct_primary_completion")
        if pcd and pcd != prev:
            if prev:
                queue(e["ticker"], f"{nct} primary completion moved {prev} -> {pcd} (status {status}); "
                                   f"check event `{e['id']}`")
                n += 1
            touch(e, ct_primary_completion=pcd)
    log.append(f"ClinicalTrials.gov: {n} completion-date changes queued")


# ---------- 5. Roll earnings forward so the feed always covers ~13 months ----------
MONS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def bump(s):
    s = re.sub(r"20\d\d", lambda m: str(int(m.group(0)) + 1), s)
    s = re.sub(r"(?i)(fy)(\d\d)\b", lambda m: f"{m.group(1)}{int(m.group(2)) + 1:02d}", s)
    s = re.sub(r"(?<=-)(" + "|".join(MONS) + r")(\d\d)\b", lambda m: f"{m.group(1)}{int(m.group(2)) + 1:02d}", s)
    return s


def roll_forward():
    global changed
    horizon = TODAY + dt.timedelta(days=400)
    ids = {e["id"] for e in events}
    n = 0
    for e in list(events):
        if e["type"] != "earnings":
            continue
        nd = dt.date.fromisoformat(str(e["date"])) + dt.timedelta(days=364)  # same weekday next year
        nid = bump(e["id"])
        if nd < TODAY or nd > horizon or nid == e["id"] or nid in ids or nearest(e["ticker"], nd, 20):
            continue
        events.append(dict(id=nid, ticker=e["ticker"], type="earnings", title=bump(e["title"]), date=str(nd),
                           status="estimated", source=f"Projected +52 weeks from {e['id']} ({e['date']})",
                           updated=str(TODAY)))
        ids.add(nid)
        n += 1
        changed = True
    log.append(f"Roll-forward: {n} future earnings dates projected")


# ---------- 6. Catalysts whose date or window has passed with no outcome ----------
def overdue():
    flagged = set(load_state("overdue_flagged.json", []))
    n = 0
    for e in events:
        if e["type"] != "catalyst" or e["id"] in flagged:
            continue
        if e.get("date"):
            end = dt.date.fromisoformat(str(e["date"]))
        else:
            y, m = map(int, str(e["due_by"]).split("-"))
            end = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
        if end < TODAY:
            queue(e["ticker"], f"Date/window passed for `{e['id']}` ({e['title']}). Record outcome or move it.",
                  check_urgent=False)
            flagged.add(e["id"])
            n += 1
    save_state("overdue_flagged.json", sorted(flagged))
    log.append(f"Overdue catalysts: {n} queued")


def open_issue():
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (tok and repo and urgent_items):
        return
    body = ("Possible date-moving news found by the daily check. The calendar has NOT been changed for these; "
            "edit `events.yaml` or wait for the weekly pass.\n\n" + "\n".join(urgent_items) + "\n\ncc @gadmark")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues",
        data=json.dumps({"title": f"Catalyst alert {TODAY}: {len(urgent_items)} item(s)", "body": body}).encode(),
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "User-Agent": UA},
        method="POST")
    urllib.request.urlopen(req, timeout=30)
    log.append(f"Opened alert issue with {len(urgent_items)} item(s)")


for fn in (finnhub_calendar, finnhub_news, edgar, ctgov, roll_forward, overdue, open_issue):
    try:
        fn()
    except Exception as ex:  # noqa: BLE001
        log.append(f"{fn.__name__} failed: {ex}")
        if fn is finnhub_calendar and ("401" in str(ex) or "403" in str(ex)):
            urgent_items.append(f"- [ ] {TODAY} | ALL | Finnhub API key rejected ({ex}). Make a new key at "
                                "finnhub.io and update the FINNHUB_API_KEY repo secret.")
            try:
                open_issue()
            except Exception:  # noqa: BLE001
                pass

if changed:
    EV_PATH.write_text(yaml.safe_dump(events, sort_keys=False, allow_unicode=True, width=1000), encoding="utf-8")
if queue_items:
    QUEUE.parent.mkdir(exist_ok=True)
    with QUEUE.open("a", encoding="utf-8") as f:
        f.write("\n".join(queue_items) + "\n")

report = "\n".join(f"- {x}" for x in log)
print(report)
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
        f.write(f"### Daily check {TODAY}\n{report}\n")
