#!/usr/bin/env python3
"""One consolidated bioRxiv Bioinformatics and Biophysics email, scheduled at 17:00 UK time.

Standard-library-only Python 3.10+ script. The accompanying GitHub Actions
workflow supplies SMTP credentials and commits state.json after sending.
"""

import argparse
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import smtplib
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo


HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "state.json"
LONDON = ZoneInfo("Europe/London")
API = "https://api.biorxiv.org/details/biorxiv"
CROSSREF = "https://api.crossref.org/works/"
LOOKUP_BUDGET_SECONDS = 15 * 60
RECHECK_DAYS = 14
HISTORY_CHUNK_DAYS = 7
PAGE_SIZE = 30
MAX_EMAIL_BYTES = 22_000_000

# Every paper in these categories is emailed.
CATEGORIES = ("bioinformatics", "biophysics")
# There is no official bioRxiv cross-list; this is an approximate extra section.
RELATED = ("genomics", "genetics", "systems_biology")
RELATED_WORDS = (
    "bioinformatic", "computational biology", "sequence alignment",
    "genome assembly", "genomic prediction", "machine learning",
    "deep learning", "single-cell analysis", "single cell analysis",
)

INSTITUTIONS = {
    "Cambridge": (r"\buniversity\s+of\s+cambridge\b", r"\bcambridge\s+university\b"),
    "Oxford": (r"\buniversity\s+of\s+oxford\b", r"\boxford\s+university\b"),
    "Harvard": (r"\bharvard\s+(?:university|medical\s+school|college|school\s+of|t\.?h\.?\s+chan)\b",),
    "MIT": (r"\bmassachusetts\s+institute\s+of\s+technology\b", r"\bMIT\b"),
    "Yale": (r"\byale\s+(?:university|school\s+of|college|medicine)\b",),
    "Princeton": (r"\bprinceton\s+(?:university|neuroscience\s+institute)\b",),
    "Stanford": (r"\bstanford\s+(?:university|medicine|school\s+of|health\s+care|healthcare)\b",),
    "Caltech": (r"\bcaltech\b", r"\bcalifornia\s+institute\s+of\s+technology\b"),
    "Broad Institute": (r"\bbroad\s+institute\b",),
    "Kempner Institute": (r"\bkempner\s+institute\b",),
    # "Swiss Federal Institute of Technology" is also EPFL's name, so it needs Zurich after it.
    "ETH Zurich": (r"\bETH\b[^;]{0,50}?\bz(?:u|ü|ue)rich\b", r"\bsingapore[\s-]+ETH[\s-]+cent(?:re|er)\b",
                   r"\bswiss\s+federal\s+institute\s+of\s+technology\b(?:(?!lausanne|epfl)[^;])*\bz(?:u|ü|ue)rich\b"),
    "EMBL": (r"\bEMBL\b", r"\beuropean\s+molecular\s+biology\s+laboratory\b",
             r"\beuropean\s+bioinformatics\s+institute\b"),
    # Any Max Planck institute or centre, but not a street such as Max-Planck-Straße.
    "Max Planck": (r"\bmax[\s-]+planck\b(?![\s-]*(?:stra(?:ß|ss)e|str\b|ring\b|weg\b|platz\b|allee\b))",),
    "Weizmann Institute": (r"\bweizmann\s+institute\b",),
    "Sanger Institute": (r"\bsanger\s+institute\b",),
    "MRC LMB": (r"\b(?:MRC|medical\s+research\s+council(?:\s+\(MRC\))?)\s+laboratory\s+of\s+molecular\s+biology\b",
                r"\bMRC[\s-]+LMB\b"),
    # Not "Francis Crick Avenue", the MRC LMB's street address.
    "Francis Crick Institute": (r"\b(?:francis\s+)?crick\s+institute\b",),
    "DeepMind": (r"\bdeepmind\b",),
    "Isomorphic Labs": (r"\bisomorphic\s+labs?\b",),
}
BROAD_NAME = re.compile(r"\bbroad\s+institute\s+of\s+(?:mit\s+and\s+harvard|harvard\s+and\s+mit)\b", re.I)
DEPARTMENTS = {
    "Mathematics": r"\b(?:mathematics|maths|mathematical\s+sciences?)\b",
    "Statistics": r"\b(?:statistics|statistical\s+sciences?|biostatistics)\b",
    "Computer Science": r"\b(?:computer\s+sciences?|computing|informatics|computer\s+and\s+information\s+sciences?)\b",
    "Physics": r"\b(?:physics|astrophysics)\b",
}
# The trailing unit word is only looked ahead at, not consumed, so that
# "X and Department of Y" still reaches Y.
UNIT = re.compile(
    r"\b(?:department|dept\.?|school|faculty|division)\s+(?:of|for)\s+([^,;\n]{1,120})"
    r"|\b([^,;\n]{1,100}?)\s+(?=(?:department|dept\.?|school|faculty|division)\b)",
    re.I,
)


def http_bytes(url, timeout=40, max_size=12_000_000):
    """Retried, size-bounded HTTPS fetch. Failure aborts the full API check."""
    if urlparse(url).scheme != "https":
        raise ValueError("Only HTTPS endpoints are allowed")
    for attempt in range(4):
        try:
            req = Request(url, headers={"User-Agent": "biorxiv-personal-digest/2.0",
                                        "Accept": "application/json, application/xml, text/xml"})
            with urlopen(req, timeout=timeout) as response:
                data = response.read(max_size + 1)
            if len(data) > max_size:
                raise ValueError("Remote document exceeds size limit")
            return data
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise RuntimeError(f"Couldn't retrieve {url}") from exc
            time.sleep(2 ** attempt)
    raise RuntimeError("Unreachable retry state")


def api_records(start, end, category):
    """Read every page; fail rather than silently accept an incomplete result."""
    offset, records, expected, previous = 0, {}, None, None
    while True:
        url = f"{API}/{start}/{end}/{offset}?{urlencode({'category': category})}"
        try:
            payload = json.loads(http_bytes(url))
        except (ValueError, TypeError) as exc:
            raise RuntimeError(f"Malformed API JSON for {category} {start}..{end}") from exc
        page = payload.get("collection")
        messages = payload.get("messages")
        if not isinstance(page, list) or not isinstance(messages, list) or not messages:
            raise RuntimeError(f"Unexpected API response structure: {url}")
        reported = messages[0].get("total")
        if reported is not None:
            reported = int(reported)
            if expected is None:
                expected = reported
            elif expected != reported:
                raise RuntimeError("API total changed during pagination; retry next run")
        if not page:
            if expected is not None and offset < expected:
                raise RuntimeError("API returned an empty page before its reported total")
            break
        ids = [version_id(p) for p in page]
        # Detect repeated pages, which could otherwise look like complete coverage.
        if ids == previous:
            raise RuntimeError(f"API repeated a page at offset {offset}; retry next run")
        previous = ids
        # bioRxiv sometimes lists one DOI/version twice and counts both rows in its
        # total, so keep the first copy but check every row against the total.
        for ident, paper in zip(ids, page):
            records.setdefault(ident, paper)
        offset += len(page)
        if expected is not None and offset >= expected:
            break
        if expected is None and len(page) < PAGE_SIZE:
            break
        if offset > 100000:
            raise RuntimeError("Unexpectedly large API result")
        time.sleep(0.1)
    if expected is not None and offset != expected:
        raise RuntimeError(f"Expected {expected} records; fetched {offset}")
    if offset > len(records):
        print(f"Ignored {offset - len(records)} duplicate {category} record(s) "
              f"listed by bioRxiv for {start}..{end}")
    return list(records.values())


def version_id(p):
    doi, version = str(p.get("doi") or "").strip(), str(p.get("version") or "").strip()
    if not doi or not version:
        raise RuntimeError("API paper record missing DOI or version")
    return f"{doi}@v{version}"


def article_link(p):
    return "https://www.biorxiv.org/content/" + quote(str(p["doi"]), safe="/") + "v" + quote(str(p["version"]), safe="")


def category_name(category):
    """A bioRxiv category as a label, e.g. 'systems biology' or 'systems_biology' -> 'Systems Biology'."""
    return str(category or "").replace("_", " ").title()


def intervals(begin, finish, days=HISTORY_CHUNK_DAYS):
    current = begin
    while current <= finish:
        end = min(finish, current + timedelta(days=days - 1))
        yield current, end
        current = end + timedelta(days=1)


def related_match(p):
    text = f"{p.get('title', '')} {p.get('abstract', '')}".lower()
    return any(phrase in text for phrase in RELATED_WORDS)


def get_candidates(begin, finish, full_history=False):
    main, extra = {}, {}
    windows = intervals(begin, finish) if full_history else [(begin, finish)]
    for first, last in windows:
        for category in CATEGORIES + RELATED:
            records = api_records(first.isoformat(), last.isoformat(), category)
            for paper in records:
                ident = version_id(paper)
                if category in CATEGORIES:
                    main[ident] = paper
                elif related_match(paper) and str(paper.get("category", "")).lower().replace(" ", "_") not in CATEGORIES:
                    extra[ident] = paper
    for ident in main:
        extra.pop(ident, None)
    return main, extra


def state_read():
    if not STATE_PATH.exists():
        return {"delivered": {}}
    loaded = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    if not isinstance(loaded.get("delivered"), dict):
        raise ValueError("State file has invalid 'delivered' field; refusing to reset history")
    return loaded


def state_write(state):
    temporary = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(STATE_PATH)


def range_start(today, state, sunday):
    """Check dates missed by prior runs; Sunday scans all monitored history."""
    last = state.get("last_successful_date")
    first = state.get("monitoring_start_date") or last or today.isoformat()
    first_date = date.fromisoformat(first)
    if sunday:
        return min(first_date, today), first_date
    lookback = today - timedelta(days=RECHECK_DAYS - 1)
    if last:
        lookback = min(lookback, date.fromisoformat(last) - timedelta(days=1))
    return max(first_date, lookback), first_date


def institution_labels(strings):
    found = []
    for name, patterns in INSTITUTIONS.items():
        for text in strings:
            text = " ".join(str(text or "").split())
            # MIT is an acronym; don't match lowercase 'mit' embedded in German text, or the
            # Broad Institute's own name, which isn't an MIT affiliation.
            if name == "MIT":
                text = BROAD_NAME.sub("", text)
                valid = bool(re.search(r"\bMIT\b", text) or re.search(patterns[0], text, re.I))
            else:
                valid = any(re.search(pattern, text, re.I) for pattern in patterns)
            if valid:
                found.append(name)
                break
    return found


def department_labels(strings, explicit_units=()):
    units = list(explicit_units)
    for text in strings:
        for found in UNIT.finditer(" ".join(str(text or "").split())):
            units.append(found.group(1) or found.group(2) or "")
    return [name for name, pattern in DEPARTMENTS.items()
            if any(re.search(pattern, unit, re.I) for unit in units)]


def jats_affiliations(xml_document):
    """Get affiliations in article metadata, never unrelated body/references."""
    root = ET.fromstring(xml_document)
    affiliations, explicit = [], []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "article-meta":
            continue
        for aff in node.iter():
            if aff.tag.rsplit("}", 1)[-1] != "aff":
                continue
            text = " ".join(" ".join(aff.itertext()).split())
            if text:
                affiliations.append(text)
            for part in aff.iter():
                typ = (part.get("content-type") or part.get("institution-type") or "").lower()
                if "department" in typ or typ in ("dept", "school", "faculty"):
                    explicit.append(" ".join(" ".join(part.itertext()).split()))
    return affiliations, explicit


def crossref_affiliations(paper):
    """Author affiliations that bioRxiv registered with Crossref for this DOI."""
    record = json.loads(http_bytes(CROSSREF + quote(str(paper["doi"]), safe="/"), timeout=15))
    authors = record.get("message", {}).get("author") or []
    return [str(a["name"]) for author in authors for a in author.get("affiliation") or [] if a.get("name")], []


def biorxiv_affiliations(paper):
    """Author affiliations from bioRxiv's JATS XML, fetched only from bioRxiv over HTTPS."""
    url = str(paper.get("jatsxml") or "")
    target = urlparse(url)
    if (target.scheme != "https" or not target.hostname or
            (target.hostname != "biorxiv.org" and not target.hostname.endswith(".biorxiv.org"))):
        return [], []
    return jats_affiliations(http_bytes(url, timeout=12, max_size=8_000_000))


def affiliation_lookup(paper, online=True):
    corresponding = str(paper.get("author_corresponding_institution") or "")
    # bioRxiv rate-limits its XML heavily, so it is only asked when Crossref has nothing.
    for source in (crossref_affiliations, biorxiv_affiliations) if online else ():
        try:
            affiliations, explicit = source(paper)
        except (ET.ParseError, HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError,
                AttributeError, TypeError):
            continue
        if affiliations:
            all_text = affiliations + [corresponding]
            return institution_labels(all_text), department_labels(all_text, explicit), "full"
    institutions = institution_labels([corresponding])
    departments = department_labels([corresponding])
    status = "corresponding_only" if institutions or departments else "unavailable"
    return institutions, departments, status


def annotate(papers):
    # One lookup at a time, at most 5 a second, as Crossref asks of clients without an API key.
    # Once the time budget is spent only the corresponding-author institution is checked, so
    # an outage can't hold up the email.
    deadline, offline = time.monotonic() + LOOKUP_BUDGET_SECONDS, 0
    for paper in papers:
        online = time.monotonic() < deadline
        offline += not online
        try:
            uni, dept, status = affiliation_lookup(paper, online)
        except Exception:
            uni, dept, status = [], [], "unavailable"
        paper["_uni"], paper["_dept"], paper["_aff_status"] = uni, dept, status
        if online:
            time.sleep(0.2)
    if offline:
        print(f"Affiliation lookups hit the {LOOKUP_BUDGET_SECONDS // 60}-minute limit; "
              f"{offline} paper(s) were checked against the corresponding author only")


class StripMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "div", "li", "section"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li", "section"}:
            self.parts.append("\n")

    def handle_data(self, text):
        self.parts.append(text)


def abstract(p):
    raw = str(p.get("abstract") or "").strip()
    if not raw:
        return "Abstract unavailable in bioRxiv metadata."
    parser = StripMarkup()
    parser.feed(raw)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n\n".join(line for line in lines if line) or "Abstract unavailable in bioRxiv metadata."


def plain_entry(p, number):
    result = [f"{number}. [{category_name(p.get('category'))}] {p.get('title', '(Untitled)')} (v{p['version']})",
              f"{p.get('authors', '')} | posted {p.get('date', '')}"]
    if p.get("_uni"):
        result.append("★ Matching institutions: " + ", ".join(p["_uni"]))
    if p.get("_dept"):
        result.append("◆ Matching departments: " + ", ".join(p["_dept"]))
    if p.get("_aff_status") == "corresponding_only":
        result.append("(Only corresponding-author affiliation could be checked.)")
    elif p.get("_aff_status") == "unavailable":
        result.append("(? Full author affiliations could not be checked.)")
    return "\n".join(result + ["Abstract: " + abstract(p), article_link(p)])


def html_entry(p):
    title = escape(str(p.get("title") or "(Untitled)"))
    link = escape(article_link(p), quote=True)
    meta = escape(f"{p.get('authors', '')} · {p.get('date', '')}")
    label = ('<span style="display:inline-block;background:#e8e8e8;padding:1px 6px;border-radius:4px;'
             'margin-right:6px;font-size:12px">' + escape(category_name(p.get("category"))) + "</span>")
    badges = []
    for name in p.get("_uni", []):
        badges.append('<span style="display:inline-block;background:#ffebaa;padding:3px 7px;'
                      'border-radius:4px;margin:2px;">★ ' + escape(name) + "</span>")
    for name in p.get("_dept", []):
        badges.append('<span style="display:inline-block;background:#dceaff;padding:3px 7px;'
                      'border-radius:4px;margin:2px;">◆ ' + escape(name) + "</span>")
    note = ""
    if p.get("_aff_status") == "corresponding_only":
        note = "<div style='color:#666;font-size:12px'>Only corresponding-author affiliation checked</div>"
    elif p.get("_aff_status") == "unavailable":
        note = "<div style='color:#666;font-size:12px'>Full author affiliations unavailable</div>"
    abs_html = escape(abstract(p)).replace("\n\n", "<br><br>")
    return (f'<li style="margin-bottom:22px">{label}<a href="{link}"><b>{title}</b></a> '
            f'(v{escape(str(p["version"]))})<div style="color:#555">{meta}</div>'
            f'<div>{" ".join(badges)}</div>{note}'
            f'<p style="line-height:1.45"><b>Abstract:</b> {abs_html}</p></li>')


def digest_message(today, start, new, revised, related, older, checked_at, sunday):
    # All groups are newly unreported DOI/version pairs, including historical additions.
    all_papers = new + revised + related + older
    # Papers with a matching institution or department move into their own first section.
    flagged = [p for p in all_papers if p.get("_uni") or p.get("_dept")]
    new, revised, related, older = ([p for p in group if p not in flagged]
                                    for group in (new, revised, related, older))
    n = len(all_papers)
    name = "bioRxiv " + " & ".join(category_name(c) for c in CATEGORIES)
    heading = (f"{name} — {today} — {len(flagged)} flagged, "
               f"{len(new)} new, {len(revised)} revised, {len(related)} related, {len(older)} catch-up")
    if n == 0:
        heading = f"{name} — {today} — No new papers"
    groups = [("Flagged: matching institution or department", flagged), ("New submissions", new),
              ("Revisions", revised),
              ("Related from other categories (approximate keyword matches)", related),
              ("Late / previously missed papers", older)]
    marked_uni = sum(bool(p.get("_uni")) for p in all_papers)
    marked_dept = sum(bool(p.get("_dept")) for p in all_papers)
    unsure = sum(p.get("_aff_status") == "unavailable" for p in all_papers)
    header = [
        heading,
        "",
        f"Checked at: {checked_at.strftime('%Y-%m-%d %H:%M %Z')}",
        f"Posting dates checked: {start.isoformat()} to {today.isoformat()}",
        "Sunday full-history reconciliation: " + ("yes" if sunday else "no"),
        f"★ {marked_uni} papers with matching institutional affiliations ({', '.join(INSTITUTIONS)}).",
        f"◆ {marked_dept} papers with matching author departments ({', '.join(DEPARTMENTS)}).",
        f"? {unsure} paper(s) did not have complete affiliation metadata available.",
        "",
    ]
    if n == 0:
        header.extend(["No new papers to email today.",
                       "The API check completed but no previously unreported paper versions were found.", ""])
    plain = header[:]
    html = ["<html><body style='font-family:Arial,sans-serif'>", f"<h2>{escape(heading)}</h2>",
            f"<p>Checked at {escape(checked_at.strftime('%Y-%m-%d %H:%M %Z'))}. "
            f"Posting date range: {start} to {today}. "
            f"Sunday full-history reconciliation: {'yes' if sunday else 'no'}.</p>",
            f"<p><b>★ {marked_uni}</b> papers with matching institutional affiliations "
            f"({escape(', '.join(INSTITUTIONS))}).<br>"
            f"<b>◆ {marked_dept}</b> papers with matching author departments "
            f"({escape(', '.join(DEPARTMENTS))}).<br>"
            f"? {unsure} papers with unavailable full affiliations.</p>"]
    if n == 0:
        html.append("<p><b>No new papers to email today.</b> The check succeeded, "
                    "but there were no previously unreported paper versions.</p>")
    for label, items in groups:
        plain += [label + f" ({len(items)})", "=" * 30]
        plain += ["\n\n".join(plain_entry(p, i) for i, p in enumerate(items, 1)) if items else "None", ""]
        html += [f"<h3>{escape(label)} ({len(items)})</h3>",
                 "<ol>" + "".join(html_entry(p) for p in items) + "</ol>" if items else "<p>None</p>"]
    plain += ["", "Notes: bioRxiv does not provide arXiv-style formal cross-listings; related items are keyword matches.",
              "Full author affiliation retrieval sometimes fails; an unmarked paper is not proof of no match.",
              "bioRxiv gives a posting DATE, not a guaranteed 17:00 timestamp cutoff."]
    html.append("<p style='font-size:12px;color:#555'>Related papers are keyword matches, not official "
                "cross-listings. Unavailable affiliations are not verified non-matches. "
                "The API supplies posting dates, not exact 17:00 cutoffs.</p></body></html>")
    msg = EmailMessage()
    msg["Subject"] = heading
    msg.set_content("\n".join(plain))
    msg.add_alternative("\n".join(html), subtype="html")
    return msg


def send(msg):
    username = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    recipients = [item.strip() for item in os.environ["EMAIL_TO"].split(",") if item.strip()]
    if not recipients:
        raise ValueError("EMAIL_TO must contain a recipient")
    msg["From"] = os.getenv("EMAIL_FROM", username)
    msg["To"] = ", ".join(recipients)
    if len(msg.as_bytes()) > MAX_EMAIL_BYTES:
        raise RuntimeError("Combined digest too large for one email; none of its versions were marked sent")
    server = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "465"))
    if port == 465:
        with smtplib.SMTP_SSL(server, port, timeout=60, context=ssl.create_default_context()) as smtp:
            smtp.login(username, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(server, port, timeout=60) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(username, password)
            smtp.send_message(msg)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--dry-run", action="store_true", help="Print email; do not send or modify state")
    cli.add_argument("--no-affiliations", action="store_true", help="Do not fetch paper XML")
    cli.add_argument("--start", help="Optional earlier posting date for manual backfill (YYYY-MM-DD)")
    args = cli.parse_args(argv)

    checked_at = datetime.now(LONDON)
    today = checked_at.date()
    state = state_read()
    weekly = today.weekday() == 6  # Sundays reconcile full monitoring history.
    begin, monitoring_start = range_start(today, state, weekly)
    if args.start:
        begin = date.fromisoformat(args.start)
        monitoring_start = min(monitoring_start, begin)
    print(f"Checking bioRxiv {begin} through {today}; Sunday full history={weekly}")
    primary, related_records = get_candidates(begin, today, full_history=weekly)
    delivered = state["delivered"]
    primary = {ident: p for ident, p in primary.items() if ident not in delivered}
    related_records = {ident: p for ident, p in related_records.items() if ident not in delivered}

    groups = {name: [] for name in ("new", "revised", "related", "older")}
    for p in primary.values():
        if p.get("date") != today.isoformat():
            groups["older"].append(p)
        elif int(p["version"]) == 1:
            groups["new"].append(p)
        else:
            groups["revised"].append(p)
    for p in related_records.values():
        groups["related" if p.get("date") == today.isoformat() else "older"].append(p)
    for papers in groups.values():
        papers.sort(key=lambda p: (p.get("date", ""), str(p.get("title", "")).casefold()))
    announced = sum((groups[name] for name in ("new", "revised", "related", "older")), [])
    if not args.no_affiliations:
        annotate(announced)
    print("Found:", {group: len(items) for group, items in groups.items()})
    msg = digest_message(today, begin, groups["new"], groups["revised"],
                         groups["related"], groups["older"], checked_at, weekly)
    if args.dry_run:
        print(msg.get_body(preferencelist=("plain",)).get_content())
        return

    # Exactly one SMTP message per *successful* scheduled run. No other scheduled
    # jobs are present. SMTP acceptance and Git commit cannot be atomic; a crash
    # between the two may result in a duplicate, and outages may suppress an email.
    send(msg)
    for paper in announced:
        delivered[version_id(paper)] = paper.get("date") or today.isoformat()
    state["last_successful_date"] = today.isoformat()
    state["monitoring_start_date"] = monitoring_start.isoformat()
    state["last_check_uk"] = checked_at.isoformat()
    state_write(state)
    print(f"One email accepted by SMTP. Permanently recorded {len(announced)} new DOI/version IDs.")


if __name__ == "__main__":
    main()
