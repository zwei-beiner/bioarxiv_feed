#!/usr/bin/env python3
"""Email an arXiv-style daily announcement for bioRxiv Bioinformatics.

Python 3.10+, standard library only. Read README.md before running.
"""
import argparse
from datetime import date, datetime, timedelta, timezone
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
from concurrent.futures import ThreadPoolExecutor, as_completed
import xml.etree.ElementTree as ET
from urllib.request import Request, urlopen

API_ROOT = "https://api.biorxiv.org/details/biorxiv"
STATE_FILE = Path(__file__).resolve().parent / "state.json"
PAGE_SIZE = 30  # Current bioRxiv details API documentation
LOOKBACK_DAYS = 7  # Recheck previously monitored dates for late API indexing.
# A first/legacy run is anchored to its first successful posting date so the
# SECOND run does not unexpectedly email an entire older week.

# bioRxiv has ONE category per preprint, not arXiv-style cross-listings.
# These categories are searched separately for relevant keyword matches.
RELATED_CATEGORIES = ("genomics", "genetics", "systems_biology")
RELATED_TERMS = (
    "bioinformatic", "computational biology", "sequence alignment",
    "genome assembly", "genomic prediction", "machine learning",
    "deep learning", "single-cell analysis", "single cell analysis",
)

# University matching is deliberately institution-specific, not city-name matching.
# For example, "Cambridge, MA" alone must NOT trigger a Cambridge badge.
INSTITUTION_PATTERNS = (
    ("Cambridge", (r"\buniversity\s+of\s+cambridge\b", r"\bcambridge\s+university\b")),
    ("Oxford", (r"\buniversity\s+of\s+oxford\b", r"\boxford\s+university\b")),
    ("Harvard", (r"\bharvard\s+(?:university|medical\s+school|college|school\s+of|t\.?h\.?\s+chan|kennedy\s+school|divinity\s+school|business\s+school)\b",)),
    ("MIT", (r"\bmassachusetts\s+institute\s+of\s+technology\b", r"\bMIT\b")),
    ("Yale", (r"\byale\s+(?:university|school\s+of|college|medicine)\b",)),
    ("Princeton", (r"\bprinceton\s+(?:university|neuroscience\s+institute)\b",)),
    ("Stanford", (r"\bstanford\s+(?:university|medicine|health\s+care|healthcare|school\s+of|university\s+school)\b",)),
    ("Caltech", (r"\bcaltech\b", r"\bcalifornia\s+institute\s+of\s+technology\b")),
)
INSTITUTION_LIST = ", ".join(name for name, _ in INSTITUTION_PATTERNS)
INSTITUTION_REGEX = [
    (name, [re.compile(pattern, re.I) for pattern in patterns])
    for name, patterns in INSTITUTION_PATTERNS
]
# Departments are matched only in author affiliation strings, never against
# paper titles, abstracts or publication subject categories. These are broad
# labels: an affiliation may contain an abbreviated, local department name.
DEPARTMENT_PATTERNS = (
    ("Mathematics", r"\b(?:mathematics|maths|math|mathematical\s+sciences?)\b"),
    ("Statistics", r"\b(?:statistics|statistical\s+sciences?|biostatistics|bio-statistics)\b"),
    ("Computer Science", r"\b(?:computer\s+sciences?|computing|informatics|computer\s+and\s+information\s+sciences?|information\s+and\s+computer\s+sciences?)\b"),
    ("Physics", r"\b(?:physics|astrophysics)\b"),
)
DEPARTMENT_LIST = ", ".join(name for name, _ in DEPARTMENT_PATTERNS)
DEPARTMENT_REGEX = [(name, re.compile(regex, re.I)) for name, regex in DEPARTMENT_PATTERNS]
# Require an actual academic unit ('Department of Physics', 'School of
# Computing', 'Mathematics Department', etc.), rather than a stray mention.
ACADEMIC_UNIT_RE = re.compile(
    r"\b(?:department|dept\.?|school|faculty|division)\s+(?:of|for)\s+([^,;\n]{1,120})"
    r"|\b([^,;\n]{1,100}?)\s+(?:department|dept\.?|school|faculty|division)\b",
    re.I,
)
MAX_JATS_BYTES = 8_000_000


def institution_matches(texts):
    """Return stable, deduplicated institution labels from actual affiliation text."""
    matches = set()
    for raw in texts:
        value = " ".join(str(raw or "").split())
        for name, patterns in INSTITUTION_REGEX:
            if any(pattern.search(value) for pattern in patterns):
                # A stray "MIT" might occur as a lowercase three-letter token;
                # require uppercase MIT or its full institutional name.
                if name == "MIT" and not (
                    re.search(r"\bMIT\b", value) or
                    re.search(r"\bmassachusetts\s+institute\s+of\s+technology\b", value, re.I)
                ):
                    continue
                matches.add(name)
    return [name for name, _ in INSTITUTION_PATTERNS if name in matches]



def department_matches(texts, explicitly_tagged_units=()):
    """Return department labels justified by author affiliation metadata.

    Only match academic unit names, not discipline mentions elsewhere in an
    affiliation (e.g. the phrase 'Center for Computational Biology' does NOT
    imply that an author is in a Computer Science department). A JATS element
    explicitly tagged as a department is also accepted even if it does not
    spell out the word 'department'.
    """
    found = set()
    units = list(explicitly_tagged_units)
    for raw in texts:
        value = " ".join(str(raw or "").split())
        for match in ACADEMIC_UNIT_RE.finditer(value):
            unit = (match.group(1) or match.group(2) or "").strip()
            if unit:
                units.append(unit)
    for unit in units:
        for name, pattern in DEPARTMENT_REGEX:
            if pattern.search(unit):
                found.add(name)
    return [name for name, _ in DEPARTMENT_PATTERNS if name in found]


def xml_explicit_departments(document):
    """Department names in explicitly typed JATS institution elements."""
    root = ET.fromstring(document)
    units = []
    for meta in root.iter():
        if meta.tag.rsplit("}", 1)[-1] != "article-meta":
            continue
        for aff in meta.iter():
            if aff.tag.rsplit("}", 1)[-1] != "aff":
                continue
            for node in aff.iter():
                local = node.tag.rsplit("}", 1)[-1]
                content_type = (node.get("content-type") or node.get("institution-type") or "").lower()
                if local in {"institution", "institution-wrap", "named-content"} and (
                    "department" in content_type or content_type in {"dept", "school", "faculty"}
                ):
                    value = " ".join(" ".join(node.itertext()).split())
                    if value:
                        units.append(value)
    return units

def xml_affiliations(document):
    """Read affiliation nodes in article metadata; not body text or references.

    Namespace-agnostic because bioRxiv JATS versions vary in their XML markup.
    """
    root = ET.fromstring(document)
    out = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "article-meta":
            continue
        for part in node.iter():
            if part.tag.rsplit("}", 1)[-1] == "aff":
                text = " ".join(" ".join(part.itertext()).split())
                if text:
                    out.append(text)
    return out


def xml_urls(p):
    urls = []
    from_api = str(p.get("jatsxml") or "").strip()
    if from_api:
        urls.append(from_api)
    # Fallback is the documented bioRxiv article XML link; use exact version.
    urls.append(paper_url(p) + ".full.xml")
    safe_urls = []
    for url in urls:
        parsed = urlparse(url)
        if (parsed.scheme == "https" and (parsed.hostname == "biorxiv.org" or
                (parsed.hostname or "").endswith(".biorxiv.org")) and
                url not in safe_urls):
            safe_urls.append(url)
    return safe_urls


def fetch_jats(url):
    req = Request(url, headers={
        "User-Agent": "biorxiv-daily-email/1.1 (personal research digest)",
        "Accept": "application/xml, text/xml;q=0.9, */*;q=0.5",
    })
    with urlopen(req, timeout=12) as resp:
        contents = resp.read(MAX_JATS_BYTES + 1)
    if len(contents) > MAX_JATS_BYTES:
        raise ValueError("JATS response is unexpectedly large")
    return contents


def check_affiliation_details(p):
    """Return (institutions, departments, level) for all author affiliations.

    'full' means usable JATS <aff> metadata was read; 'corresponding_only'
    means only the API corresponding-author institution was available and it
    matched at least one target; 'unavailable' means affiliations could not
    be checked comprehensively. No matching department does NOT prove that
    the author is in none of the four academic disciplines.
    """
    corresponding_text = p.get("author_corresponding_institution", "")
    corresponding_institutions = institution_matches([corresponding_text])
    corresponding_departments = department_matches([corresponding_text])
    for url in xml_urls(p):
        try:
            document = fetch_jats(url)
            affiliations = xml_affiliations(document)
            tagged_departments = xml_explicit_departments(document)
        except (HTTPError, URLError, TimeoutError, ValueError, ET.ParseError, OSError):
            continue
        if affiliations:
            # The corresponding author field can supplement incomplete JATS.
            texts = affiliations + [corresponding_text]
            return (institution_matches(texts),
                    department_matches(texts, tagged_departments), "full")
    if corresponding_institutions or corresponding_departments:
        return corresponding_institutions, corresponding_departments, "corresponding_only"
    return [], [], "unavailable"


def check_affiliations(p):
    """Backward-compatible institution-only interface for existing tests."""
    institutions, _departments, status = check_affiliation_details(p)
    return institutions, status


def add_affiliation_flags(papers):
    """Check institutional and department matches for every announced paper."""
    if not papers:
        return
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(check_affiliation_details, p): p for p in papers}
        for job in as_completed(jobs):
            p = jobs[job]
            try:
                institutions, departments, check = job.result()
            except Exception as exc:
                # Failed XML retrieval must not be mistaken for a non-match.
                print(f"Affiliation check failed for {key(p)}: {exc}")
                corresponding = [p.get("author_corresponding_institution", "")]
                institutions = institution_matches(corresponding)
                departments = department_matches(corresponding)
                check = "corresponding_only" if (institutions or departments) else "unavailable"
            p["_affiliations"] = institutions
            p["_departments"] = departments
            p["_affiliation_check"] = check


def read_json(url):
    for attempt in range(4):
        try:
            req = Request(url, headers={"User-Agent": "biorxiv-daily-email/1.0 (personal research digest)",
                                        "Accept": "application/json"})
            with urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise RuntimeError(f"Failed to load API page: {url}") from exc
            time.sleep(2 ** attempt)
    raise RuntimeError("Unreachable")


def fetch_all(start, end, category):
    """Return ALL dated versions in the date range; never truncate at page 1."""
    cursor = 0
    results = []
    while True:
        params = urlencode({"category": category})
        url = f"{API_ROOT}/{start}/{end}/{cursor}?{params}"
        data = read_json(url)
        page = data.get("collection", [])
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected API response: {url}")
        meta = (data.get("messages") or [{}])[0]
        total = meta.get("total")
        if not page:
            if total is not None and cursor < int(total):
                raise RuntimeError(f"Page missing before reported total of {total}: {url}")
            break
        results.extend(page)
        cursor += len(page)  # increment by actual page length, not an assumed size
        if total is not None:
            if cursor >= int(total):
                break
        elif len(page) < PAGE_SIZE:
            break
        time.sleep(0.25)
    return results


def norm_category(s):
    return re.sub(r"[\s-]+", "_", (s or "").strip().lower())


def key(p):
    return f"{p['doi']}@v{p['version']}"


def paper_url(p):
    doi = quote(str(p["doi"]), safe="/")
    ver = quote(str(p["version"]), safe="")
    return f"https://www.biorxiv.org/content/{doi}v{ver}"


def related_match(p):
    content = f"{p.get('title', '')} {p.get('abstract', '')}".lower()
    return any(term in content for term in RELATED_TERMS)


def load_state():
    """Return (last successful date, delivered version IDs, monitoring start).

    The extra monitoring_start_date field fixes an old behaviour: existing
    installations used to scan seven days BEFORE the first monitored day on
    their second run, turning one daily email into a surprise weekly backlog.
    For an older state.json without the field, anchor it to last_successful_date
    instead. This preserves the existing delivered list and prevents resends.
    """
    if STATE_FILE.exists():
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        last = data.get("last_successful_date")
        return last, data.get("delivered", {}), (data.get("monitoring_start_date") or last)
    return None, {}, None


class AbstractTextParser(HTMLParser):
    """Turn HTML/JATS-style abstract markup into readable plain text.

    The text is escaped again for HTML email, so untrusted API markup is never
    inserted directly into the message HTML.
    """
    BLOCK_TAGS = {"p", "br", "div", "li", "section", "title", "h1", "h2", "h3"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.rsplit(":", 1)[-1].lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.rsplit(":", 1)[-1].lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def abstract_text(p):
    """Preserve the entire abstract, removing markup but not shortening it."""
    raw = str(p.get("abstract") or "").strip()
    if not raw:
        return "Abstract not available in bioRxiv metadata."
    parser = AbstractTextParser()
    parser.feed(raw)
    parser.close()
    # Collapse runs of horizontal whitespace, preserving paragraph boundaries.
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    cleaned = "\n\n".join(line for line in lines if line)
    return cleaned or "Abstract not available in bioRxiv metadata."


def affiliation_plain(p):
    names = p.get("_affiliations", [])
    status = p.get("_affiliation_check", "unavailable")
    if names:
        suffix = " (corresponding author only; other affiliations unchecked)" if status == "corresponding_only" else ""
        return f"★ [{', '.join(names)}]{suffix}"
    if status == "unavailable":
        return "? Full author affiliations unavailable — not a verified non-match"
    return ""


def department_plain(p):
    departments = p.get("_departments", [])
    if not departments:
        return ""
    status = p.get("_affiliation_check", "unavailable")
    suffix = " (corresponding author only; other authors unchecked)" if status == "corresponding_only" else ""
    return f"◆ Departments: {', '.join(departments)}{suffix}"


def lines_for(papers):
    lines = []
    for p in papers:
        marker = affiliation_plain(p)
        dept_marker = department_plain(p)
        if p.get("_digest_label"):
            lines.append(f"[{p['_digest_label']}]")
        lines += [(marker + " " if marker.startswith("★") else "") +
                  f"{p.get('title', '(Untitled)')}  [v{p['version']}]",
                  f"{p.get('authors', '')} | {p.get('date', '')} | {p.get('category', '')}"]
        if marker and not marker.startswith("★"):
            lines.append(marker)
        if dept_marker:
            lines.append(dept_marker)
        lines += ["Abstract:", abstract_text(p), paper_url(p), ""]
    return lines


def html_for(papers):
    parts = ["<ol>"]
    for p in papers:
        title = escape(str(p.get("title", "(Untitled)")))
        authors = escape(str(p.get("authors", "")))
        date_str = escape(str(p.get("date", "")))
        cat = escape(str(p.get("category", "")))
        ver = escape(str(p["version"]))
        url = escape(paper_url(p), quote=True)
        names = p.get("_affiliations", [])
        status = p.get("_affiliation_check", "unavailable")
        if names:
            # Inline styles are intentional: most mail clients strip CSS classes.
            badges = " ".join(
                '<span style="background-color:#fff0af;color:#4a3500;'
                'padding:2px 5px;border-radius:4px;font-weight:bold;">'
                + escape(name) + '</span>' for name in names)
            note = ("<small>Corresponding-author match only; other affiliations not checked.</small><br>"
                    if status == "corresponding_only" else "")
            badge_line = f'<div style="margin:4px 0;">★ {badges}</div>{note}'
        elif status == "unavailable":
            badge_line = '<small style="color:#666">? Full author affiliations unavailable</small><br>'
        else:
            badge_line = ""
        departments = p.get("_departments", [])
        if departments:
            dept_badges = " ".join(
                '<span style="background-color:#dbeafe;color:#173b70;'
                'padding:2px 5px;border-radius:4px;font-weight:bold;">'
                + escape(name) + '</span>' for name in departments)
            dept_note = (" <small>(corresponding author only; other authors unchecked)</small>"
                         if status == "corresponding_only" else "")
            dept_line = f'<div style="margin:4px 0;">◆ Departments: {dept_badges}{dept_note}</div>'
        else:
            dept_line = ""
        abstract = escape(abstract_text(p)).replace("\n\n", "<br><br>")
        earlier_label = (f'<div style="color:#804600;font-weight:bold">'
                         f'{escape(str(p["_digest_label"]))}</div>'
                         if p.get("_digest_label") else "")
        parts.append(f'<li style="margin-bottom:22px">{earlier_label}'
                     f'<a href="{url}"><b>{title}</b></a> '
                     f'(v{ver})<br>{badge_line}{dept_line}{authors}<br><small>{date_str} · {cat}</small>'
                     f'<div style="margin-top:8px;line-height:1.45;">'
                     f'<b>Abstract:</b> {abstract}</div></li>')
    parts.append("</ol>")
    return "\n".join(parts)


def make_message(start, end, new, revised, related, late=None):
    """Show normal daily submissions separately from earlier-date arrivals."""
    late = late or []
    title = f"bioRxiv Bioinformatics: {end} — {len(new)} new, {len(revised)} revised"
    if related:
        title += f", {len(related)} related"
    if late:
        title += f" + {len(late)} earlier-date additions"
    all_papers = new + revised + related + late
    marked = sum(bool(p.get("_affiliations")) for p in all_papers)
    marked_dept = sum(bool(p.get("_departments")) for p in all_papers)
    unavailable = sum(p.get("_affiliation_check") == "unavailable" for p in all_papers)
    paper_word = "paper" if marked == 1 else "papers"
    text_sections = [title, "", f"Daily posting date: {end} (UTC).",
                     f"Recheck window: {start} through {end}; earlier dates appear in a separate section.",
                     f"★ {marked} {paper_word} with matching institutional affiliations ({INSTITUTION_LIST}); "
                     f"◆ {marked_dept} papers with matching author departments ({DEPARTMENT_LIST}).",
                     f"? {unavailable} unchecked full-affiliation lists.", ""]
    html_sections = ["<html><body>", f"<h2>{escape(title)}</h2>",
                     f"<p>Daily posting date: {end} (UTC).<br>"
                     f"Recheck window: {start} through {end}; earlier dates appear separately.<br>"
                     f"<b>★ {marked} {paper_word}</b> with matching institutional affiliations "
                     f"({escape(INSTITUTION_LIST)}).<br>"
                     f"<b>◆ {marked_dept} paper(s)</b> with matching author departments "
                     f"({escape(DEPARTMENT_LIST)}).<br>"
                     f"? {unavailable} paper(s) could not be checked fully.</p>"]
    groups = [("New submissions", new), ("Revisions", revised),
              ("Related from other categories (keyword matches, NOT official cross-lists)", related)]
    if late:
        groups.append(("Earlier-date additions / missed-day catch-up", late))
    for name, items in groups:
        text_sections += [f"{name} ({len(items)})", "=" * (len(name) + 5)]
        text_sections += lines_for(items) if items else ["None", ""]
        html_sections += [f"<h3>{escape(name)} ({len(items)})</h3>",
                          html_for(items) if items else "<p>None</p>"]
    text_sections += ["★ = Cambridge, Oxford, Harvard, MIT, Yale, Princeton, Stanford or Caltech affiliation.",
                      "◆ = explicitly named Mathematics, Statistics, Computer Science or Physics academic department/school.",
                      "A corresponding-author-only label means other authors could not be checked.",
                      "? means missing/unreachable full-affiliation metadata, NOT a confirmed non-match.",
                      "bioRxiv's related-category matches are approximate, not official cross-lists."]
    html_sections += ["<p><small>★ = affiliation with Cambridge, Oxford, Harvard, MIT, Yale, Princeton, Stanford or Caltech. "
                      "◆ = Mathematics, Statistics, Computer Science or Physics academic department/school. "
                      "Corresponding-author-only matches do not check other authors. "
                      "? = full affiliations unavailable (not a verified non-match). "
                      "Other-category matches are approximate, not official cross-lists.</small></p>",
                      "</body></html>"]
    msg = EmailMessage()
    msg["Subject"] = title
    msg.set_content("\n".join(text_sections))
    msg.add_alternative("\n".join(html_sections), subtype="html")
    return msg


def send_email(msg):
    username = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    sender = os.getenv("EMAIL_FROM", username)
    recipients = [e.strip() for e in os.environ["EMAIL_TO"].split(",") if e.strip()]
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "465"))
    if not recipients:
        raise ValueError("EMAIL_TO is empty")
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=45) as s:
            s.login(username, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=45) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(username, password)
            s.send_message(msg)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", help="Override earliest posting date, YYYY-MM-DD")
    ap.add_argument("--end", help="Override latest posting date, YYYY-MM-DD (default: yesterday UTC)")
    ap.add_argument("--no-related", action="store_true", help="Skip keyword matches in other categories")
    ap.add_argument("--no-affiliations", action="store_true", help="Skip full-text author-affiliation lookups")
    ap.add_argument("--dry-run", action="store_true", help="Print digest, do not email or update state")
    args = ap.parse_args()

    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    end = date.fromisoformat(args.end) if args.end else yesterday
    last_success, delivered, monitoring_start = load_state()
    if args.start:
        # Explicit historic backfill is opt-in, never automatic on second run.
        start = date.fromisoformat(args.start)
    elif last_success:
        # Recheck up to seven days before the last successful date, BUT never
        # before we began monitoring. Include missed days after last_success.
        start = max(
            date.fromisoformat(monitoring_start or last_success),
            min(end, date.fromisoformat(last_success) - timedelta(days=LOOKBACK_DAYS)),
        )
    else:
        start = end  # First run: yesterday only
    monitoring_start = monitoring_start or (last_success or end.isoformat())
    if start > end:
        raise ValueError("Start date is after end date")

    primary = fetch_all(start.isoformat(), end.isoformat(), "bioinformatics")
    primary = {key(p): p for p in primary if p.get("doi") and p.get("version")}
    new = [p for k, p in primary.items() if k not in delivered and int(p["version"]) == 1]
    revised = [p for k, p in primary.items() if k not in delivered and int(p["version"]) > 1]

    related = {}
    if not args.no_related:
        for cat in RELATED_CATEGORIES:
            for p in fetch_all(start.isoformat(), end.isoformat(), cat):
                if p.get("doi") and p.get("version") and norm_category(p.get("category")) != "bioinformatics" and related_match(p):
                    k = key(p)
                    if k not in primary and k not in delivered:
                        related[k] = p

    sorter = lambda p: (p.get("date", ""), p.get("title", "").casefold())
    new.sort(key=sorter)
    revised.sort(key=sorter)
    related_list = sorted(related.values(), key=sorter)

    # In regular daily mode, only papers dated END count as today's new/revised.
    # Newly seen items from older days remain visible, but in a CLEARLY LABELED
    # catch-up section instead of inflating the daily numbers.
    daily_new = [p for p in new if p.get("date") == end.isoformat()]
    daily_revised = [p for p in revised if p.get("date") == end.isoformat()]
    daily_related = [p for p in related_list if p.get("date") == end.isoformat()]
    late = []
    for papers, label in ((new, "New submission"),
                          (revised, "Revision"),
                          (related_list, "Related-category paper")):
        for p in papers:
            if p.get("date") != end.isoformat():
                p["_digest_label"] = f"{label} — posted {p.get('date', 'unknown date')}"
                late.append(p)
    late.sort(key=sorter)

    all_unsent = daily_new + daily_revised + daily_related + late
    if not args.no_affiliations:
        add_affiliation_flags(all_unsent)
    msg = make_message(start, end, daily_new, daily_revised, daily_related, late)
    summary = (f"Daily {end}: {len(daily_new)} new; {len(daily_revised)} revisions; "
               f"{len(daily_related)} related; {len(late)} earlier-date additions "
               f"(checked {start} through {end})")
    print(summary)
    if args.dry_run:
        print(msg.get_body(preferencelist=("plain",)).get_content())
        return

    # Don't send an empty email. Still record a successful check.
    if all_unsent:
        send_email(msg)
        print("Email sent")
    else:
        print("No previously unreported papers; no email sent")

    for p in all_unsent:
        delivered[key(p)] = p.get("date", end.isoformat())
    # Keep the identifiers that will be needed for future overlapping checks.
    cutoff = (end - timedelta(days=LOOKBACK_DAYS * 2 + 2)).isoformat()
    delivered = {k: v for k, v in delivered.items() if v >= cutoff}
    state = {"last_successful_date": max(end.isoformat(), last_success or ""),
             "monitoring_start_date": monitoring_start, "delivered": delivered}
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(STATE_FILE)
    print(f"Updated {STATE_FILE}")


if __name__ == "__main__":
    main()
