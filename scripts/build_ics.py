"""Build ICS feeds and an HTML list from events.yaml into docs/.

Output is deterministic (no build timestamps), so the daily job only commits
when an event actually changed.
"""
import calendar
import datetime as dt
import html
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
EVENTS = yaml.safe_load((ROOT / "events.yaml").read_text(encoding="utf-8")) or []
DOMAIN = "gadmark.github.io"
MON = calendar.month_abbr

VTIMEZONE = """BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:DAYLIGHT
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
TZNAME:EDT
DTSTART:19700308T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
BEGIN:STANDARD
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
TZNAME:EST
DTSTART:19701101T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
END:VTIMEZONE"""


def d(s):
    return dt.date.fromisoformat(str(s))


def start_date(e):
    if e.get("date"):
        return d(e["date"])
    y, m = map(int, str(e["due_by"]).split("-"))
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def summary(e):
    tk = "" if e["ticker"] == "ALL" else f"{e['ticker']}: "
    s = f"{tk}{e['title']}"
    if e["status"] == "estimated":
        s += " (est.)"
    elif e["status"] == "guided":
        y, m = map(int, str(e["due_by"]).split("-"))
        s += f" [due by {MON[m]} {y}]"
    return s


def description(e):
    lines = {
        "confirmed": "Status: company-confirmed date",
        "estimated": "Status: ESTIMATED date (not yet announced by company)",
        "guided": "Status: company-guided window, no exact date; shown on last day of window",
    }
    out = [lines[e["status"]]]
    if e.get("time"):
        out.append(f"Time: {e['time']} ET")
    if e.get("notes"):
        out.append(str(e["notes"]))
    if e.get("nct"):
        out.append(f"Trial: https://clinicaltrials.gov/study/{e['nct']}")
    if e.get("source"):
        out.append(f"Source: {e['source']}")
    out.append(f"Last updated: {e['updated']}")
    return "\n".join(out)


def esc(s):
    return str(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def fold(line):
    b = line.encode("utf-8")
    if len(b) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        c = ch.encode("utf-8")
        if len(cur) + len(c) > (75 if not parts else 74):
            parts.append(cur.decode("utf-8"))
            cur = b""
        cur += c
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


def vevent(e):
    sd = start_date(e)
    stamp = d(e["updated"]).strftime("%Y%m%dT000000Z")
    L = ["BEGIN:VEVENT", f"UID:{e['id']}@{DOMAIN}", f"DTSTAMP:{stamp}", f"LAST-MODIFIED:{stamp}"]
    if e.get("time"):
        h, m = map(int, str(e["time"]).split(":"))
        t0 = dt.datetime.combine(sd, dt.time(h, m))
        L += [f"DTSTART;TZID=America/New_York:{t0:%Y%m%dT%H%M%S}", "DURATION:PT1H"]
    else:
        ed = d(e["end"]) if e.get("end") else sd
        L += [f"DTSTART;VALUE=DATE:{sd:%Y%m%d}", f"DTEND;VALUE=DATE:{ed + dt.timedelta(days=1):%Y%m%d}"]
    cats = [e["type"]] + ([e["ticker"]] if e["ticker"] != "ALL" else [])
    L += [
        f"SUMMARY:{esc(summary(e))}",
        f"DESCRIPTION:{esc(description(e))}",
        f"CATEGORIES:{','.join(esc(c) for c in cats)}",
        "TRANSP:TRANSPARENT",
        "X-MICROSOFT-CDO-BUSYSTATUS:FREE",
        "END:VEVENT",
    ]
    return L


def calendar_text(name, evs):
    L = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//gadmark//biotech-catalysts//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{esc(name)}",
        "X-WR-TIMEZONE:America/New_York",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    L += VTIMEZONE.split("\n")
    for e in evs:
        L += vevent(e)
    L.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in L) + "\r\n"


def html_page(evs):
    today = dt.date.today()
    rows = []
    for e in sorted(evs, key=lambda e: (start_date(e), e["ticker"])):
        sd = start_date(e)
        if sd < today - dt.timedelta(days=14):
            continue
        when = f"by {MON[sd.month]} {sd.year}" if e["status"] == "guided" else f"{sd:%a %b %-d, %Y}"
        if e.get("time"):
            when += f", {e['time']} ET"
        rows.append(
            f"<tr class='{e['status']}'><td>{html.escape(when)}</td><td><b>{html.escape(e['ticker'])}</b></td>"
            f"<td>{html.escape(e['title'])}</td><td>{e['status']}</td></tr>"
        )
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Biotech Catalysts</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1d1d1b}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:6px 8px;border-bottom:1px solid #e2e0d8;text-align:left;vertical-align:top}}
th{{font-size:12px;color:#6b6a64}}tr.estimated td,tr.guided td{{color:#6b6a64}}td:first-child{{white-space:nowrap}}
code{{background:#f0eee8;padding:2px 5px;border-radius:4px}}</style></head><body>
<h1>Biotech Catalysts</h1>
<p>Subscribe: <code>webcal://{DOMAIN}/biotech-catalysts/all.ics</code> (also <code>earnings.ics</code>, <code>catalysts.ics</code>)</p>
<table><tr><th>When</th><th>Ticker</th><th>Event</th><th>Status</th></tr>{''.join(rows)}</table>
<p style="color:#6b6a64;font-size:12px">Not investment advice. Estimated dates are projections; guided windows come from company guidance and often slip.</p>
</body></html>"""


def main():
    DOCS.mkdir(exist_ok=True)
    ids = [e["id"] for e in EVENTS]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise SystemExit(f"Duplicate ids: {sorted(dupes)}")
    for e in EVENTS:
        if e["status"] not in ("confirmed", "estimated", "guided"):
            raise SystemExit(f"{e['id']}: bad status {e['status']}")
        if not (e.get("date") or e.get("due_by")):
            raise SystemExit(f"{e['id']}: needs date or due_by")
    evs = sorted(EVENTS, key=lambda e: (start_date(e), e["id"]))
    earn = [e for e in evs if e["type"] == "earnings"]
    other = [e for e in evs if e["type"] != "earnings"]
    (DOCS / "all.ics").write_bytes(calendar_text("Biotech Catalysts", evs).encode())
    (DOCS / "earnings.ics").write_bytes(calendar_text("Biotech Earnings", earn).encode())
    (DOCS / "catalysts.ics").write_bytes(calendar_text("Biotech Clinical & Regulatory", other).encode())
    (DOCS / "index.html").write_text(html_page(evs), encoding="utf-8")
    (DOCS / ".nojekyll").write_text("")
    print(f"Built {len(evs)} events ({len(earn)} earnings, {len(other)} other)")


if __name__ == "__main__":
    main()
