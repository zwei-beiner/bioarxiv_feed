#!/usr/bin/env python3
"""One consolidated bioRxiv and arXiv email, scheduled at 17:00 UK time.

It covers bioRxiv Bioinformatics and Biophysics, and arXiv's biomolecular and
quantitative-biology papers plus related machine-learning ones. Standard-library-only
Python 3.10+ script. The accompanying GitHub Actions workflow supplies SMTP
credentials and commits state.json after sending.
"""

import argparse
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from html import escape
from html.parser import HTMLParser
import io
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
# bioRxiv's RSS feeds, on a server that still answers scripts while bioRxiv's website challenges them.
BIORXIV_FEED = "https://connect.biorxiv.org/biorxiv_xml.php"
RSS = "{http://purl.org/rss/1.0/}"
CROSSREF = "https://api.crossref.org/works/"
ARXIV_OAI = "https://oaipmh.arxiv.org/oai"
OAI = "{http://www.openarchives.org/OAI/2.0/}"
RAW = "{http://arxiv.org/OAI/arXivRaw/}"
# GitHub stops a job after 6 hours, losing its email; after 5 the run stops checking and sends what it has.
RUN_BUDGET_SECONDS = 5 * 60 * 60
# When bioRxiv's website can't be checked, a paper waits this long after posting, by when nearly all can be opened
# (0 sends them at once).
BIORXIV_WAIT_DAYS = 3
# Why a paper waits in the queue (state.json's "queue") for a later run to check it again, as the email puts it.
QUEUE_REASONS = {
    "not_shown": "not on bioRxiv's website yet",
    "link": f"posted on bioRxiv less than {BIORXIV_WAIT_DAYS} days ago, whose links couldn't be checked",
    "affiliations": "whose affiliations couldn't be looked up",
}
# No paper waits longer than this in the queue: then it goes out with what there is, marked.
QUEUE_MAX_DAYS = 7
BIORXIV_CHECK_ROUNDS = 10
BIORXIV_CHECK_PAUSE = 3
RECHECK_DAYS = 14
ARXIV_RECHECK_DAYS = 7
# arXiv announces most versions within days of submission, though moderation can hold one longer.
ARXIV_ANNOUNCE_DAYS = 14
# Seconds between requests: arxiv.org/robots.txt asks for 15, and arXiv asks API clients for 3.
ARXIV_CRAWL_DELAY = 15
ARXIV_OAI_DELAY = 3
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

# Every paper in these arXiv categories is emailed, including papers cross-listed to them.
ARXIV_CATEGORIES = ("q-bio.BM", "q-bio.QM")
# Papers in these are emailed when ARXIV_WORDS show they're about biomolecules or bioinformatics:
# a term in the title, or two different ones (or one, three times) in the abstract.
ARXIV_RELATED = ("cs.LG", "cs.AI", "stat.ML", "physics.chem-ph", "physics.bio-ph", "q-bio.GN", "q-bio.MN")
ARXIV_WORDS = (
    # Proteins and other biomolecules
    r"prote(?:in|om)\w*", r"(?:poly)?peptides?", r"antibod(?:y|ies)", r"nanobod(?:y|ies)", r"enzym\w*",
    r"amino[- ]acids?", r"antigens?", r"epitopes?", r"T[- ]cell\s+receptors?", r"TCRs?", r"MHC",
    r"co-?folding", r"inverse\s+folding", r"alphafold\w*", r"rosetta\w*", r"rfdiffusion\w*", r"esmfold",
    r"boltz-?\d", r"biomolecul\w*", r"binding\s+affinit(?:y|ies)", r"(?:molecular|protein|ligand|blind)\s+docking",
    r"PPI\s+(?:prediction|networks?|sites?)", r"cryo-?em", r"cryo-electron", r"structural\s+biology",
    r"drug\W{1,2}target", r"drug\s+discovery",
    # Genomics and other bioinformatics; DNA and RNA count only in capitals
    r"\w*genom\w*", r"\w*transcriptom\w*", r"multi-?omics?", r"omics", r"single[- ]cell", r"gene\s+expression",
    r"gene\s+regulat\w*", r"(?-i:[a-z]{0,3}(?:DNA|RNA))", r"\w*RNA-?seq", r"bioinformatic\w*",
    r"computational\s+biology", r"sequencing", r"CRISPR", r"phylogen\w*", r"variant\s+(?:calling|effects?)",
)
ARXIV_TERMS = re.compile(r"\b(?:" + "|".join(ARXIV_WORDS) + r")\b", re.I)
# The email's arXiv sections: new submissions, cross-lists, replacements, related papers and catch-up.
ARXIV_GROUPS = ("new", "cross", "replaced", "related", "older")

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
    "Microsoft Research": (r"\bmicrosoft\s+(?:research|ai\s+for\s+science)\b",),
    "Arc Institute": (r"\barc\s+institute\b",),
    "Institute for Protein Design": (r"\binstitute\s+for\s+protein\s+design\b",),
    # The Simons Foundation's institute, not Flatiron Health, an oncology-data company.
    "Flatiron Institute": (r"\bflatiron\s+institute\b",),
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
# Words showing that an arXiv author list gives affiliations, not only names and email addresses.
AFFILIATION_WORDS = re.compile(r"affiliation|universi|institut|istitut|college|school|hochschule|[ée]cole|"
                               r"department|laborator|cent(?:re|er)|hospital|research|academy|foundation|"
                               r"fondazione|cnrs|inserm|\binc\b|\bltd\b|gmbh|corporation", re.I)
# Every emailed paper gets a badge for each kind of AI method named in its title or abstract.
AI_METHODS = {
    "Language model": r"\b(?:language\s+models?|LLMs?|PLMs?|ESM-?\d\w*|ProtT5|ProtBERT|agentic|AI\s+agents?)\b",
    "Diffusion / flow model": r"\b(?:diffusion\s+models?|denoising\s+diffusion|score-based|flow[- ]matching|"
                              r"normalizing\s+flows?|RFdiffusion\w*)\b",
    "Structure prediction": r"\b(?:AlphaFold\s?\d?|RoseTTAFold\w*|ESMFold|OpenFold\w*|Boltz-?\d|Chai-1|co-?folding)\b",
    "Graph / equivariant network": r"\b(?:graph\s+neural\s+networks?|GNNs?|equivariant|message[- ]passing)\b",
    "Machine learning": r"\b(?:deep[- ]learn\w*|machine[- ]learn\w*|neural\s+networks?|transformers?|"
                        r"foundation\s+models?|generative\s+models?|(?:variational\s+)?autoencoders?|"
                        r"reinforcement\s+learning|self-supervised)\b",
}


def http_bytes(url, timeout=40, max_size=12_000_000, final_url=False, attempts=4):
    """Retried, size-bounded HTTPS fetch. Failure aborts the full API check.

    With final_url, returns the body and the URL it came from after any redirects.
    """
    if urlparse(url).scheme != "https":
        raise ValueError("Only HTTPS endpoints are allowed")
    for attempt in range(attempts):
        try:
            req = Request(url, headers={"User-Agent": "biorxiv-personal-digest/2.0",
                                        "Accept": "application/json, application/xml, text/xml"})
            with urlopen(req, timeout=timeout) as response:
                data = response.read(max_size + 1)
                landed = response.geturl() if final_url else None
            if len(data) > max_size:
                raise ValueError("Remote document exceeds size limit")
            return (data, landed) if final_url else data
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == attempts - 1:
                raise RuntimeError(f"Couldn't retrieve {url}") from exc
            # Wait as long as a busy server asks, as arXiv's OAI-PMH interface does, but never less
            # than the back-off: bioRxiv's website asks for 0 seconds yet keeps refusing for a while.
            wait = exc.headers.get("Retry-After", "") if isinstance(exc, HTTPError) and exc.headers else ""
            time.sleep(min(max(int(wait) if wait.isdigit() else 0, 2 ** attempt), 300))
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


def server_of(p):
    """Which email a paper goes in: "arXiv" or "bioRxiv"."""
    return "arXiv" if p.get("server") == "arXiv" else "bioRxiv"


def arxiv_url(p, page):
    """The arxiv.org page, e.g. 'abs' or 'html', of this version of an arXiv paper."""
    return f"https://arxiv.org/{page}/{quote(str(p['arxiv_id']), safe='/')}v{quote(str(p['version']), safe='')}"


def article_link(p):
    if p.get("server") == "arXiv":
        return arxiv_url(p, "abs")
    return "https://www.biorxiv.org/content/" + quote(str(p["doi"]), safe="/") + "v" + quote(str(p["version"]), safe="")


def category_name(category):
    """A bioRxiv category as a label, e.g. 'systems biology' or 'systems_biology' -> 'Systems Biology'."""
    return str(category or "").replace("_", " ").title()


def paper_label(p):
    """The label before a paper's title: its bioRxiv category, or 'arXiv' and its arXiv categories,
    then what kind of paper it is, e.g. 'Biophysics · revision'."""
    if p.get("server") == "arXiv":
        label = "arXiv " + ", ".join(p.get("categories") or [p.get("category", "")])
    else:
        label = category_name(p.get("category"))
    return label + (f" · {p['_kind']}" if p.get("_kind") else "")


SUPERSCRIPT = str.maketrans("0123456789,", "⁰¹²³⁴⁵⁶⁷⁸⁹˒")


def byline(p):
    """The paper's authors and affiliations as its title page would show them: (authors, affiliations),
    each author a (name, [affiliation numbers]) pair and the affiliations numbered from 1 in order of
    first mention. When the source doesn't say whose affiliation is whose, authors is None."""
    found = p.get("_byline") or {}
    if found.get("authors"):
        numbers = {}
        authors = [(name, [numbers.setdefault(affiliation, len(numbers) + 1) for affiliation in affiliations])
                   for name, affiliations in found["authors"] if name]
        return authors, list(numbers)
    return None, list(found.get("lines") or [])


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


def biorxiv_shows(p):
    """Whether bioRxiv's website shows this paper version yet, or None if one try couldn't tell.

    bioRxiv's API and Crossref can list a paper days before its page appears; until then the
    paper's link redirects to an empty page at /node/. Raises HTTPError 403 when bioRxiv's website
    challenges automated requests altogether, as it has done for every one since about 4 December
    2026, so that the caller can stop asking.
    """
    link = article_link(p)
    try:
        _, landed = http_bytes(link, timeout=30, max_size=8_000_000, final_url=True, attempts=1)
    except HTTPError as exc:
        if exc.code == 403:
            raise
        return False if exc.code == 404 else None
    except (URLError, TimeoutError, OSError, ValueError, RuntimeError):
        return None
    return urlparse(landed).path == urlparse(link).path


def biorxiv_feed_listed(subjects):
    """The version ids of the papers in bioRxiv's RSS feeds for these subjects (e.g. 'systems_biology').

    Each feed lists only the 30 newest new submissions in its subject, a day or two of them, and
    no revisions. A feed that can't be read lists nothing, so its papers wait as usual.
    """
    listed = set()
    for subject in sorted(subjects):
        try:
            root = ET.fromstring(http_bytes(f"{BIORXIV_FEED}?{urlencode({'subject': subject})}", max_size=4_000_000))
        except (ET.ParseError, HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            print(f"bioRxiv's {subject} feed couldn't be read ({type(exc).__name__})")
            continue
        for item in root.iter(f"{RSS}item"):
            link = re.fullmatch(r"https://www\.biorxiv\.org/content/(10\.\d+/\S+?)v(\d+)(?:\?\S*)?",
                                (item.findtext(f"{RSS}link") or "").strip())
            if link:
                listed.add(f"{link[1]}@v{link[2]}")
        time.sleep(1)
    return listed


def biorxiv_held(papers, today, deadline=float("inf")):
    """The bioRxiv papers to queue for a later run, as {version id: QUEUE_REASONS key}, because
    bioRxiv's website doesn't show them yet or couldn't be asked about them this run.

    bioRxiv puts papers on its website one by one, up to several days after its API lists them.
    Its website turns away many requests from GitHub's servers (429), in bursts, so each paper
    gets one try a round, and the rounds repeat, up to BIORXIV_CHECK_ROUNDS of them, until every
    paper is answered or time.monotonic() passes `deadline`. When the website challenges automated
    requests altogether (403), as it has since about 4 December 2026, checking stops at once.
    Papers left unanswered wait until BIORXIV_WAIT_DAYS after posting, by when nearly all can
    be opened, unless bioRxiv's RSS feed for their subject lists them already.
    """
    pending, shown, challenged = list(papers), {}, False
    for _ in range(BIORXIV_CHECK_ROUNDS):
        unanswered = []
        for p in pending:
            answer = None
            if time.monotonic() < deadline and not challenged:
                try:
                    answer = biorxiv_shows(p)
                except HTTPError:
                    challenged = True
                time.sleep(BIORXIV_CHECK_PAUSE)
            if answer is None:
                unanswered.append(p)
            else:
                shown[version_id(p)] = answer
        pending = unanswered
        if not pending or challenged or time.monotonic() >= deadline:
            break
    held = {version_id(p): "not_shown" for p in papers if shown.get(version_id(p)) is False}
    settled = (today - timedelta(days=BIORXIV_WAIT_DAYS)).isoformat()
    young = [p for p in pending if p.get("date", "") > settled]
    subjects = {str(p.get("category", "")).strip().lower().replace(" ", "_") for p in young if str(p["version"]) == "1"}
    listed = biorxiv_feed_listed(subjects) if subjects and time.monotonic() < deadline else set()
    held.update({version_id(p): "link" for p in young if version_id(p) not in listed})
    if challenged:
        print("bioRxiv's website is challenging automated requests (HTTP 403), so links weren't checked")
    if shown or pending:
        print(f"bioRxiv's website shows {sum(shown.values())} of {len(shown) + len(pending)} papers; "
              f"{len(held)} queued for a later run, {len(pending)} couldn't be checked "
              f"({len(pending) - len(young)} posted at least {BIORXIV_WAIT_DAYS} days ago and "
              f"{sum(version_id(p) in listed for p in young)} listed in bioRxiv's feeds, so sent)")
    return held


def arxiv_set(category):
    """The OAI-PMH set of an arXiv category, e.g. 'cs.LG' -> 'cs:cs:LG', 'physics.bio-ph' -> 'physics:physics:bio-ph'."""
    archive, _, subject = category.partition(".")
    group = archive if archive in ("cs", "econ", "eess", "math", "q-bio", "q-fin", "stat") else "physics"
    return ":".join(part for part in (group, archive, subject) if part)


def oai_records(category, start, end):
    """Every arXivRaw record in a category, cross-lists included, whose OAI-PMH datestamp is in start..end.

    Reads every page; fails rather than silently accept an incomplete result.
    """
    query = {"verb": "ListRecords", "metadataPrefix": "arXivRaw", "set": arxiv_set(category),
             "from": start, "until": end}
    records, tokens = [], set()
    while True:
        time.sleep(ARXIV_OAI_DELAY)
        try:
            # Two tries, not four: when arXiv's server stops answering it stays down for an hour or more.
            root = ET.fromstring(http_bytes(f"{ARXIV_OAI}?{urlencode(query)}", timeout=60, attempts=2))
        except ET.ParseError as exc:
            raise RuntimeError(f"Malformed OAI-PMH XML for {category} {start}..{end}") from exc
        error = root.find(OAI + "error")
        if error is not None:
            # An empty date range is reported as an error, but only ever for the first page.
            if error.get("code") == "noRecordsMatch" and not tokens:
                return []
            raise RuntimeError(f"arXiv OAI-PMH error for {category}: {error.get('code')} {error.text}")
        listing = root.find(OAI + "ListRecords")
        if listing is None:
            raise RuntimeError(f"Unexpected OAI-PMH response structure for {category} {start}..{end}")
        records += listing.findall(OAI + "record")
        token = (listing.findtext(OAI + "resumptionToken") or "").strip()
        if not token:
            return records
        # A repeated page could otherwise look like complete coverage.
        if token in tokens:
            raise RuntimeError(f"arXiv OAI-PMH repeated a page of {category}; retry next run")
        tokens.add(token)
        query = {"verb": "ListRecords", "resumptionToken": token}


def arxiv_paper(record):
    """An arXivRaw OAI-PMH record as a dict like a bioRxiv API record, or None for a deleted record."""
    meta = record.find(f"{OAI}metadata/{RAW}arXivRaw")
    if meta is None:
        return None
    ident = (meta.findtext(RAW + "id") or "").strip()
    versions = {int(v.get("version", "").lstrip("v")): v.findtext(RAW + "date")
                for v in meta.findall(RAW + "version") if v.get("version", "").lstrip("v").isdigit()}
    if not ident or not versions:
        raise RuntimeError("arXiv record missing ID or version")
    version = max(versions)
    categories = (meta.findtext(RAW + "categories") or "").split()
    # A new paragraph of an abstract starts with an indented line; other line breaks only wrap it.
    paragraphs = re.split(r"\n\s+", (meta.findtext(RAW + "abstract") or "").strip())
    return {
        "server": "arXiv", "arxiv_id": ident, "doi": "10.48550/arXiv." + ident, "version": str(version),
        # The day arXiv announced the record, or last changed its metadata.
        "date": (record.findtext(f"{OAI}header/{OAI}datestamp") or "").strip(),
        "submitted": parsedate_to_datetime(versions[version]).date().isoformat(),
        "category": categories[0] if categories else "", "categories": categories,
        "title": " ".join((meta.findtext(RAW + "title") or "").split()),
        "authors": " ".join((meta.findtext(RAW + "authors") or "").split()),
        "abstract": "\n".join(" ".join(paragraph.split()) for paragraph in paragraphs),
    }


def arxiv_related_match(p):
    """A term in the title, or two different ones (or one, three times) in the abstract."""
    if ARXIV_TERMS.search(p["title"]):
        return True
    found = [term.group(0).lower() for term in ARXIV_TERMS.finditer(p["abstract"])]
    return len(set(found)) >= 2 or len(found) >= 3


def arxiv_candidates(begin, finish, earliest):
    """arXiv papers announced begin..finish: all of ARXIV_CATEGORIES and keyword matches from ARXIV_RELATED.

    OAI-PMH also re-dates a record whenever its metadata changes, e.g. when a journal reference
    is added years later, so versions submitted before `earliest` are skipped.

    Returns (papers, skipped): a category that fails is skipped, as {category: why}, and the
    others are still checked. When arXiv's server doesn't answer at all, as for about an hour
    from 21:00 UTC on 17 and 18 December 2026, the categories left aren't tried either: each would
    only time out too. Raises only when no category could be checked.
    """
    found, skipped, first_error, unanswered = {}, {}, None, False
    for category in ARXIV_CATEGORIES + ARXIV_RELATED:
        if unanswered:
            skipped[category] = "not tried, since arXiv wasn't answering"
            continue
        try:
            records = list(oai_records(category, begin.isoformat(), finish.isoformat()))
        except Exception as exc:
            first_error = first_error or exc
            # A malformed page fails one category only; a server that doesn't answer fails them all.
            unanswered = any(isinstance(e, (URLError, TimeoutError, OSError)) for e in (exc, exc.__cause__))
            skipped[category] = f"{type(exc).__name__}: {exc}"
            print(f"arXiv check skipped {category}: {skipped[category]}")
            continue
        for record in records:
            paper = arxiv_paper(record)
            if paper is None or paper["submitted"] < earliest.isoformat():
                continue
            if set(paper["categories"]) & set(ARXIV_CATEGORIES) or arxiv_related_match(paper):
                found[version_id(paper)] = paper
    if len(skipped) == len(ARXIV_CATEGORIES + ARXIV_RELATED):
        raise first_error
    return found, skipped


def arxiv_groups(papers, since, queued=()):
    """Sort arXiv papers into the sections of arXiv's own listings; ones announced before `since`
    are catch-up, unless they were waiting in the queue (version ids in `queued`)."""
    groups = {name: [] for name in ARXIV_GROUPS}
    for p in papers:
        if p.get("date", "") < since.isoformat() and not (queued and version_id(p) in queued):
            name = "older"
        elif not set(p["categories"]) & set(ARXIV_CATEGORIES):
            name = "related"
        elif int(p["version"]) > 1:
            name = "replaced"
        else:
            name = "new" if p["category"] in ARXIV_CATEGORIES else "cross"
        groups[name].append(p)
    for items in groups.values():
        items.sort(key=lambda p: (p.get("date", ""), str(p.get("title", "")).casefold()))
    return groups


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


def range_start(today, state, sunday, recheck_days=RECHECK_DAYS):
    """Check dates missed by prior runs; Sunday scans all monitored history."""
    last = state.get("last_successful_date")
    first = state.get("monitoring_start_date") or last or today.isoformat()
    first_date = date.fromisoformat(first)
    if sunday:
        return min(first_date, today), first_date
    lookback = today - timedelta(days=recheck_days - 1)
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
    """Get affiliations in article metadata, never unrelated body/references, with the byline
    they give: each author's affiliations, through the XML's links between them, where it has any."""
    root = ET.fromstring(xml_document)
    affiliations, explicit, authors, labelled = [], [], [], {}

    def local(node):
        return node.tag.rsplit("}", 1)[-1]

    def text(node, skip=()):
        return " ".join(" ".join(t for part in node.iter() if local(part) not in skip
                                 for t in (part.text, part.tail if part is not node else None) if t).split())
    for node in root.iter():
        if local(node) != "article-meta":
            continue
        for aff in node.iter():
            if local(aff) != "aff":
                continue
            full = " ".join(" ".join(aff.itertext()).split())
            if full:
                affiliations.append(full)
                labelled[aff.get("id", "")] = re.sub(r"\s+([,;.])", r"\1", text(aff, skip=("label",)) or full)
            for part in aff.iter():
                typ = (part.get("content-type") or part.get("institution-type") or "").lower()
                if "department" in typ or typ in ("dept", "school", "faculty"):
                    explicit.append(" ".join(" ".join(part.itertext()).split()))
        for contrib in node.iter():
            if local(contrib) != "contrib" or contrib.get("contrib-type", "author") != "author":
                continue
            names = {local(part): text(part) for part in contrib.iter() if local(part) in
                     ("given-names", "surname", "string-name", "collab")}
            name = " ".join(filter(None, (names.get("given-names"), names.get("surname")))) or \
                names.get("string-name") or names.get("collab", "")
            rids = [rid for xref in contrib.iter() if local(xref) == "xref" and xref.get("ref-type") == "aff"
                    for rid in (xref.get("rid") or "").split()]
            authors.append((name, [labelled[rid] for rid in rids if rid in labelled]))
    if any(affs for _, affs in authors):
        byline = {"authors": authors}
    elif authors and len(labelled) == 1:  # one affiliation for everyone needs no links
        byline = {"authors": [(name, list(labelled.values())) for name, _ in authors]}
    else:
        byline = {"lines": list(labelled.values())} if labelled else None
    return affiliations, explicit, byline


def crossref_affiliations(paper):
    """Author affiliations that bioRxiv registered with Crossref for this DOI, with each author's own."""
    record = json.loads(http_bytes(CROSSREF + quote(str(paper["doi"]), safe="/"), timeout=15))
    authors = [(" ".join(str(author.get(part) or "").strip() for part in ("given", "family", "name")).strip(),
                [str(a["name"]) for a in author.get("affiliation") or [] if a.get("name")])
               for author in record.get("message", {}).get("author") or []]
    return [aff for _, affs in authors for aff in affs], [], {"authors": authors}


def biorxiv_affiliations(paper):
    """Author affiliations from bioRxiv's JATS XML, fetched only from bioRxiv over HTTPS."""
    url = str(paper.get("jatsxml") or "")
    target = urlparse(url)
    if (target.scheme != "https" or not target.hostname or
            (target.hostname != "biorxiv.org" and not target.hostname.endswith(".biorxiv.org"))):
        return [], [], None
    return jats_affiliations(http_bytes(url, timeout=12, max_size=8_000_000))


class ArxivAuthors(HTMLParser):
    """The text of the author list at the top of an arXiv HTML paper, which gives their affiliations."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        if not self.depth:
            self.depth = int(tag == "div" and "ltx_authors" in classes)
        elif tag == "section" or "ltx_abstract" in classes:
            self.depth = 0  # unclosed markup; never read on into the abstract or the paper
        else:
            self.depth += tag not in self.VOID
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.depth and tag not in self.VOID:
            self.depth -= 1
            self.parts.append(" ")

    def handle_data(self, text):
        if self.depth:
            self.parts.append(text)


class ArxivByline(HTMLParser):
    """Each author's name and affiliations, where an arXiv HTML author list marks them up as such
    (as about 6 in 10 did in December 2026); others give names and affiliations as plain text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.authors, self.open = [], []  # open: (tag, role) of each element we're inside

    def role(self):
        return next((role for _, role in reversed(self.open) if role), None)

    def handle_starttag(self, tag, attrs):
        if tag in ArxivAuthors.VOID:
            if tag == "br" and self.role() == "affiliation":
                self.authors[-1][1][-1] += "\n"
            elif tag == "br" and self.role() == "name":
                self.authors[-1][0] += "\n"
            return
        classes = set((dict(attrs).get("class") or "").split())
        role = None
        if {"ltx_creator", "ltx_role_author"} <= classes:
            role = "author"
            self.authors.append(["", []])
        elif self.authors and self.role() != "skip":
            if "ltx_personname" in classes:
                role = "name"
            elif "ltx_role_affiliation" in classes:
                role = "affiliation"
                self.authors[-1][1].append("")
            elif tag == "sup" or classes & {"ltx_note", "ltx_sup", "ltx_role_email", "ltx_contact_name"}:
                role = "skip"  # footnote marks, notes, email addresses and "Affiliation:" labels
        self.open.append((tag, role))

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i][0] == tag:
                del self.open[i:]
                return

    def handle_data(self, text):
        role = self.role()
        if role == "name":
            self.authors[-1][0] += text
        elif role == "affiliation":
            self.authors[-1][1][-1] += text

    def byline(self):
        """[(name, [affiliation, ...]), ...], leaving out lines that give contact details."""
        result = []
        for name, affiliations in self.authors:
            # \author{Name \\ Department \\ University} puts the affiliation on the lines after the name.
            name, *rest = name.split("\n")
            cleaned = []
            for affiliation in ["\n".join(rest)] + affiliations:
                # Cut contact details, even when run into the address ("USACorresponding author: ...").
                lines = [re.split(r"[*†]?\s*(?:correspond|\be-?mail)", line, 1, re.I)[0]
                         for line in affiliation.split("\n")]
                lines = [" ".join(word for word in line.split() if "@" not in word).strip(" ,;:") for line in lines]
                kept = ", ".join(line for line in lines if line)
                if kept and kept not in cleaned:
                    cleaned.append(kept)
            result.append((" ".join(name.split()), cleaned))
        return result


def arxiv_affiliations(paper):
    """Author affiliations from the author list of the paper's HTML version on arxiv.org."""
    page = http_bytes(arxiv_url(paper, "html"), timeout=30, max_size=8_000_000).decode("utf-8", "replace")
    parser, structured = ArxivAuthors(), ArxivByline()
    parser.feed(page)
    structured.feed(page)
    text = " ".join("".join(parser.parts).split())
    # Some author lists give only names and email addresses, which leaves nothing to check.
    if not (AFFILIATION_WORDS.search(text) or institution_labels([text])):
        return [], [], None
    # Notes such as "† Corresponding author" can come out as authors of their own.
    authors = [(name, affs) for name, affs in structured.byline()
               if affs or not re.search(r"correspond|contribut|\\", name, re.I)]
    affiliations = list(dict.fromkeys(aff for _, affs in authors for aff in affs))
    # Only when every author has their own affiliations is it clear whose is whose; LaTeX can also
    # leave some authors without any and give theirs to an unnamed entry (arXiv 2612.11642).
    if authors and all(name and affs for name, affs in authors):
        return [text], [], {"authors": authors}
    return [text], [], {"lines": affiliations or [text]}


def pdf_front_matter(text):
    """The title block of a PDF's first page, up to its abstract or introduction, and any footnote
    lines on that page naming affiliations; not the paper's text, which can name other institutions."""
    return " ".join(" ".join(pdf_title_lines(text)).split())


def pdf_title_lines(text):
    """The lines of pdf_front_matter."""
    head = re.split(r"\n\s*(?:abstract|introduction|summary)\b", text, maxsplit=1, flags=re.I)[0][:3000]
    notes = [line for line in text[len(head):].splitlines()
             if re.match(r"\s*[\d*†‡§¶]", line) and AFFILIATION_WORDS.search(line)]
    # PDFs run footnote marks into the next word ("1Department of ..."), which would hide it.
    return [re.sub(r"(?<![\w.])([\d*†‡§¶]+)(?=[A-Za-z])", r"\1 ", line) for line in head.splitlines() + notes]


def arxiv_pdf_affiliations(paper):
    """Author affiliations from the first page of the paper's PDF on arxiv.org.

    For papers without an HTML version (arXiv makes those only from LaTeX, so not for papers
    written in Word, say) or whose HTML author list gives none. Reading PDFs needs pypdf; without
    it this finds nothing.
    """
    try:
        from pypdf import PdfReader
    except ImportError:
        return [], [], None
    time.sleep(ARXIV_CRAWL_DELAY)  # this always follows a request for the HTML version
    pdf = http_bytes(arxiv_url(paper, "pdf"), timeout=60, max_size=50_000_000)
    try:
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text() or ""
    except Exception:  # pypdf has many error types, and a broken PDF just has no affiliations to read
        return [], [], None
    front = pdf_front_matter(text)
    if not (AFFILIATION_WORDS.search(front) or institution_labels([front])):
        return [], [], None
    # A PDF's affiliations can't be told apart from its authors' names reliably, so they're shown as printed.
    lines = [" ".join(line.split()) for line in pdf_title_lines(text)]
    return [front], [], {"lines": [line for line in lines if AFFILIATION_WORDS.search(line) and "@" not in line]}


def affiliation_lookup(paper, online=True):
    """(institutions, departments, status, byline). The status is "full", "corresponding_only" or
    "unavailable", or "retry" when a source that might have had the affiliations couldn't be
    reached (or, offline, wasn't asked), so a later run should look again. With full affiliations
    the byline is {"authors": [(name, [affiliation, ...]), ...]} or, when the source doesn't say
    whose affiliation is whose, {"lines": [affiliation, ...]}; otherwise None."""
    corresponding = str(paper.get("author_corresponding_institution") or "")
    # bioRxiv rate-limits its XML heavily, so it is only asked when Crossref has nothing. arXiv
    # has neither, nor a corresponding institution, but its papers list affiliations in their HTML
    # version or, failing that, on the first page of their PDF.
    sources = ((arxiv_affiliations, arxiv_pdf_affiliations) if paper.get("server") == "arXiv"
               else (crossref_affiliations, biorxiv_affiliations))
    unreached = not online
    for source in sources if online else ():
        try:
            affiliations, explicit, byline = source(paper)
        except (ET.ParseError, HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError,
                AttributeError, TypeError) as exc:
            # A server that didn't answer may next time; a missing or malformed page won't change,
            # except that Crossref can take a while to register a new paper's DOI.
            if isinstance(exc, HTTPError):
                unreached |= exc.code == 404 and source is crossref_affiliations
            else:
                unreached |= isinstance(exc, (URLError, TimeoutError, OSError, RuntimeError))
            continue
        if affiliations:
            all_text = affiliations + [corresponding]
            return institution_labels(all_text), department_labels(all_text, explicit), "full", byline
    institutions = institution_labels([corresponding])
    departments = department_labels([corresponding])
    if unreached:
        return institutions, departments, "retry", None
    status = "corresponding_only" if institutions or departments else "unavailable"
    return institutions, departments, status, None


def annotate(papers, deadline=float("inf")):
    # One lookup at a time: for bioRxiv at most 5 a second, as Crossref asks of clients without an
    # API key, and for arXiv one every 15 seconds, as arxiv.org asks, so a day with many arXiv
    # papers simply takes longer. Once time.monotonic() passes `deadline` (the run's own limit)
    # the papers left aren't looked up, so they wait in the queue for the next run.
    late = 0
    for paper in papers:
        online = time.monotonic() < deadline
        late += not online
        try:
            uni, dept, status, byline = affiliation_lookup(paper, online)
        except Exception:
            uni, dept, status, byline = [], [], "unavailable", None
        paper["_uni"], paper["_dept"], paper["_aff_status"], paper["_byline"] = uni, dept, status, byline
        if online:
            time.sleep(ARXIV_CRAWL_DELAY if paper.get("server") == "arXiv" else 0.2)
    if late:
        print(f"The run reached its {RUN_BUDGET_SECONDS // 3600}-hour limit; "
              f"{late} paper(s) weren't looked up, so they wait in the queue")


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
    missing = f"Abstract unavailable in {p.get('server') or 'bioRxiv'} metadata."
    if not raw:
        return missing
    # arXiv abstracts are plain text, in which '<' is maths rather than markup.
    text = raw
    if p.get("server") != "arXiv":
        parser = StripMarkup()
        parser.feed(raw)
        text = "".join(parser.parts)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n\n".join(line for line in lines if line) or missing


def ai_labels(p):
    text = f"{p.get('title', '')} {p.get('abstract', '')}"
    return [name for name, pattern in AI_METHODS.items() if re.search(pattern, text, re.I)]


def plain_entry(p, number):
    result = [f"{number}. [{paper_label(p)}] {p.get('title', '(Untitled)')} (v{p['version']})"]
    authors, affiliations = byline(p)
    if authors:
        names = ", ".join(name + ",".join(map(str, numbers)).translate(SUPERSCRIPT) for name, numbers in authors)
        result.append(f"{names} | posted {p.get('date', '')}")
        result += [f"{str(n).translate(SUPERSCRIPT)} {affiliation}" for n, affiliation in enumerate(affiliations, 1)]
    else:
        result.append(f"{p.get('authors', '')} | posted {p.get('date', '')}")
        if affiliations:
            result += ["Affiliations, not matched to authors:"] + affiliations
        elif p.get("author_corresponding_institution"):
            result.append(f"Corresponding author: {p['author_corresponding_institution']}")
    if p.get("_uni"):
        result.append("★ Matching institutions: " + ", ".join(p["_uni"]))
    if p.get("_dept"):
        result.append("◆ Matching departments: " + ", ".join(p["_dept"]))
    methods = ai_labels(p)
    if methods:
        result.append("▲ AI methods: " + ", ".join(methods))
    if p.get("_link_unconfirmed"):
        result.append(f"(Waited {QUEUE_MAX_DAYS} days in the queue; bioRxiv's website never confirmed this link works.)")
    if p.get("_aff_status") == "corresponding_only":
        result.append("(Only corresponding-author affiliation could be checked.)")
    elif p.get("_aff_status") == "unavailable":
        result.append("(? Full author affiliations could not be checked.)")
    return "\n".join(result + ["Abstract: " + abstract(p), article_link(p)])


def html_entry(p):
    title = escape(str(p.get("title") or "(Untitled)"))
    link = escape(article_link(p), quote=True)
    authors, affiliations = byline(p)
    small = "<div style='color:#555;font-size:12px;line-height:1.4'>{}</div>"
    if authors:
        meta = ", ".join(escape(name) + (f"<sup>{','.join(map(str, numbers))}</sup>" if numbers else "")
                         for name, numbers in authors) + escape(f" · {p.get('date', '')}")
        meta += small.format("<br>".join(f"<sup>{n}</sup> {escape(affiliation)}"
                                         for n, affiliation in enumerate(affiliations, 1))) if affiliations else ""
    else:
        meta = escape(f"{p.get('authors', '')} · {p.get('date', '')}")
        if affiliations:
            meta += small.format("Affiliations, not matched to authors:<br>" + "<br>".join(map(escape, affiliations)))
        elif p.get("author_corresponding_institution"):
            meta += small.format(escape(f"Corresponding author: {p['author_corresponding_institution']}"))
    label = ('<span style="display:inline-block;background:#e8e8e8;padding:1px 6px;border-radius:4px;'
             'margin-right:6px;font-size:12px">' + escape(paper_label(p)) + "</span>")
    badges = []
    for name in p.get("_uni", []):
        badges.append('<span style="display:inline-block;background:#ffebaa;padding:3px 7px;'
                      'border-radius:4px;margin:2px;">★ ' + escape(name) + "</span>")
    for name in p.get("_dept", []):
        badges.append('<span style="display:inline-block;background:#dceaff;padding:3px 7px;'
                      'border-radius:4px;margin:2px;">◆ ' + escape(name) + "</span>")
    for name in ai_labels(p):
        badges.append('<span style="display:inline-block;background:#dff3e0;padding:3px 7px;'
                      'border-radius:4px;margin:2px;">▲ ' + escape(name) + "</span>")
    note = ""
    if p.get("_link_unconfirmed"):
        note += (f"<div style='color:#666;font-size:12px'>Waited {QUEUE_MAX_DAYS} days in the queue; bioRxiv's "
                 "website never confirmed this link works</div>")
    if p.get("_aff_status") == "corresponding_only":
        note += "<div style='color:#666;font-size:12px'>Only corresponding-author affiliation checked</div>"
    elif p.get("_aff_status") == "unavailable":
        note += "<div style='color:#666;font-size:12px'>Full author affiliations unavailable</div>"
    abs_html = escape(abstract(p)).replace("\n\n", "<br><br>")
    return (f'<li style="margin-bottom:22px">{label}<a href="{link}"><b>{title}</b></a> '
            f'(v{escape(str(p["version"]))})<div style="color:#555">{meta}</div>'
            f'<div>{" ".join(badges)}</div>{note}'
            f'<p style="line-height:1.45"><b>Abstract:</b> {abs_html}</p></li>')


def render_email(heading, checked_at, notes, sections, footnotes, alert=None, empty=None):
    """One email: header lines `notes`, then `sections` as (label, papers) pairs. `alert` is a
    failure to show in red; `empty` is what to say when there are no papers."""
    checked = f"Checked at: {checked_at.strftime('%Y-%m-%d %H:%M %Z')}"
    plain = [heading, "", checked, *notes, ""]
    html = ["<html><body style='font-family:Arial,sans-serif'>", f"<h2>{escape(heading)}</h2>",
            "<p>" + "<br>".join(escape(line) for line in [checked, *notes]) + "</p>"]
    if alert:
        plain += [alert, ""]
        html.append(f"<p style='color:#b00020'><b>{escape(alert)}</b></p>")
    if empty:
        plain += [empty, ""]
        html.append(f"<p><b>{escape(empty)}</b></p>")
    for label, items in sections:
        plain += [label + f" ({len(items)})", "=" * 30]
        plain += ["\n\n".join(plain_entry(p, i) for i, p in enumerate(items, 1)) if items else "None", ""]
        html += [f"<h3>{escape(label)} ({len(items)})</h3>",
                 "<ol>" + "".join(html_entry(p) for p in items) + "</ol>" if items else "<p>None</p>"]
    plain += ["", "Notes: " + footnotes[0], *footnotes[1:]]
    html.append(f"<p style='font-size:12px;color:#555'>{escape(' '.join(footnotes))}</p></body></html>")
    msg = EmailMessage()
    msg["Subject"] = heading
    msg.set_content("\n".join(plain))
    msg.add_alternative("\n".join(html), subtype="html")
    return msg


def digest_messages(today, start, new, revised, related, older, checked_at, sunday,
                    arxiv=None, arxiv_start=None, arxiv_error=None, arxiv_skipped=None, queued=(), out_of_time=False):
    """The bioRxiv email and the arXiv email. `arxiv` maps ARXIV_GROUPS to papers; `arxiv_error` says
    why arXiv couldn't be checked; `arxiv_skipped` maps arXiv categories it couldn't check to why;
    `queued` lists (paper, QUEUE_REASONS key) for papers waiting in the queue for a later run;
    `out_of_time` says the run reached RUN_BUDGET_SECONDS before checking everything."""
    arxiv = {name: list((arxiv or {}).get(name, [])) for name in ARXIV_GROUPS}
    # All groups are newly unreported DOI/version pairs, including historical additions. Each email
    # lists them in three sections, each paper tagged with its kind, freshest kinds first.
    sources = {
        "bioRxiv": [("new", new), ("revision", revised), ("related", related), ("late", older)],
        "arXiv": [("new", arxiv["new"]), ("cross-list", arxiv["cross"]), ("replacement", arxiv["replaced"]),
                  ("related", arxiv["related"]), ("late", arxiv["older"])],
    }
    limit = ([f"This run reached its {RUN_BUDGET_SECONDS // 3600}-hour limit, so it stopped checking and sent "
              "what it had; papers it didn't get to wait in the queue."] if out_of_time else [])
    messages = []
    for server, groups in sources.items():
        papers = [{**p, "_kind": kind} for kind, items in groups for p in items]
        # Papers with a matching institution, or bioRxiv ones with a matching department, move into their
        # own first section. Most arXiv authors work in those departments, so for arXiv they're only badges.
        flagged = [p for p in papers if p.get("_uni") or (p.get("_dept") and server == "bioRxiv")]
        # Then papers naming an AI method get their own section.
        ai = [p for p in papers if p not in flagged and ai_labels(p)]
        top = flagged + ai
        sections = [("Flagged: matching institution" + (" or department" if server == "bioRxiv" else ""), flagged),
                    ("AI methods: papers naming an AI method", ai),
                    ("Other papers", [p for p in papers if p not in top])]
        failed = server == "arXiv" and arxiv_error
        counts = f"{len(flagged)} flagged, {len(papers)} paper{'s' * (len(papers) != 1)}"
        heading = f"{server} — {today} — " + ("check failed" if failed else counts if papers else "No new papers")
        waiting = [QUEUE_REASONS[reason] for p, reason in queued if server_of(p) == server]
        notes = ([f"bioRxiv posting dates checked: {start} to {today}",
                  "bioRxiv Sunday full-history reconciliation: " + ("yes" if sunday else "no")]
                 if server == "bioRxiv" else
                 [] if failed else [f"arXiv announcement dates checked: {arxiv_start or today} to {today}"]
                 + ([f"arXiv couldn't be checked for {', '.join(arxiv_skipped)} "
                     f"({next(iter(arxiv_skipped.values()))}), so "
                     + ("it was skipped; its" if len(arxiv_skipped) == 1 else "they were skipped; their")
                     + " papers will come in a later email."] if arxiv_skipped else []))
        notes += ([f"{len(waiting)} paper(s) wait in the queue to be checked again for a later email: "
                   + ", ".join(f"{waiting.count(r)} {r}" for r in QUEUE_REASONS.values() if r in waiting) + "."]
                  if waiting else [])
        notes += limit
        notes += [f"★ {sum(bool(p.get('_uni')) for p in papers)} papers with matching institutional affiliations "
                  f"({', '.join(INSTITUTIONS)}).",
                  f"◆ {sum(bool(p.get('_dept')) for p in papers)} papers with matching author departments "
                  f"({', '.join(DEPARTMENTS)})" + ("." if server == "bioRxiv" else "; these don't flag arXiv papers."),
                  f"▲ {sum(bool(ai_labels(p)) for p in papers)} papers naming AI methods ({', '.join(AI_METHODS)}).",
                  f"? {sum(p.get('_aff_status') == 'unavailable' for p in papers)} paper(s) did not have complete "
                  "affiliation metadata available."]
        footnotes = (["Tags: new is a first version, revision a later one, related a keyword match from Genomics, "
                      "Genetics or Systems Biology (bioRxiv has no formal cross-listings), and late a paper posted "
                      "before the previous email that wasn't in it.",
                      "Full author affiliation retrieval sometimes fails; an unmarked paper is not proof of no match.",
                      "bioRxiv gives posting dates, not times, so one day's papers can arrive over two emails."]
                     if server == "bioRxiv" else
                     ["Tags follow arXiv's own listings (new, cross-list, replacement); related is a keyword match "
                      "from another category, and late a paper announced before the previous email that wasn't in it.",
                      "arXiv affiliations come from each paper's HTML version or, failing that, the first page of "
                      "its PDF, where they can't always be matched to authors.",
                      "Full author affiliation retrieval sometimes fails; an unmarked paper is not proof of no match."])
        alert = (f"arXiv check FAILED ({arxiv_error}); its papers will come after its next successful check."
                 if failed else None)
        empty = None if papers or failed else ("No new papers to email today. The check completed but no "
                                               "previously unreported paper versions were found.")
        messages.append(render_email(heading, checked_at, notes, [] if failed else sections, footnotes, alert, empty))
    return messages


def send(msg):
    username = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    recipients = [item.strip() for item in os.environ["EMAIL_TO"].split(",") if item.strip()]
    if not recipients:
        raise ValueError("EMAIL_TO must contain a recipient")
    msg["From"] = os.getenv("EMAIL_FROM", username)
    msg["To"] = ", ".join(recipients)
    if len(msg.as_bytes()) > MAX_EMAIL_BYTES:
        raise RuntimeError(f"{msg['Subject']}: too large for one email; none of its versions were marked sent")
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
    cli.add_argument("--no-affiliations", action="store_true", help="Do not look up author affiliations online")
    cli.add_argument("--start", help="Optional earlier posting date for manual backfill (YYYY-MM-DD)")
    args = cli.parse_args(argv)

    # After this the run stops checking and sends what it has, well before GitHub's 6-hour limit.
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    checked_at = datetime.now(LONDON)
    today = checked_at.date()
    state = state_read()
    weekly = today.weekday() == 6  # Sundays reconcile full monitoring history.
    begin, monitoring_start = range_start(today, state, weekly)
    # arXiv keeps its own dates, so that after a failed arXiv check the next run catches up.
    arxiv_begin, arxiv_monitoring_start = range_start(today, state.get("arxiv", {}), False, ARXIV_RECHECK_DAYS)
    if args.start:
        begin = arxiv_begin = date.fromisoformat(args.start)
        monitoring_start = min(monitoring_start, begin)
        arxiv_monitoring_start = min(arxiv_monitoring_start, begin)
    print(f"Checking bioRxiv {begin} through {today}; Sunday full history={weekly}")
    primary, related_records = get_candidates(begin, today, full_history=weekly)
    delivered = state["delivered"]
    # Papers whose checks didn't finish wait in the queue, with everything needed to email them,
    # so that every run checks them again however long ago they were posted.
    queue = state.get("queue", {})
    for ident, entry in queue.items():
        p = dict(entry["paper"])  # a copy, so the queue as saved keeps none of this run's notes
        if p.get("server") != "arXiv":
            main_category = str(p.get("category", "")).lower().replace(" ", "_") in CATEGORIES
            (primary if main_category else related_records).setdefault(ident, p)
    primary = {ident: p for ident, p in primary.items() if ident not in delivered}
    related_records = {ident: p for ident, p in related_records.items() if ident not in delivered}
    # bioRxiv's API can list papers days before its website shows them, so those wait in the
    # queue until their links work, or, when the website can't be checked, for BIORXIV_WAIT_DAYS
    # unless bioRxiv's RSS feeds list them.
    candidates = {**primary, **related_records}
    # A paper queued only for its affiliations passed this check already.
    unchecked = [p for ident, p in candidates.items() if queue.get(ident, {}).get("reason") != "affiliations"]
    waiting = {ident: (candidates[ident], reason) for ident, reason in biorxiv_held(unchecked, today, deadline).items()}
    # No paper waits for ever: after QUEUE_MAX_DAYS in the queue it goes out with what there is, marked.
    expired = (today - timedelta(days=QUEUE_MAX_DAYS)).isoformat()
    overdue = {ident for ident, entry in queue.items() if entry.get("since", today.isoformat()) <= expired}
    for ident in overdue & set(waiting):
        waiting.pop(ident)[0]["_link_unconfirmed"] = True
    primary = {ident: p for ident, p in primary.items() if ident not in waiting}
    related_records = {ident: p for ident, p in related_records.items() if ident not in waiting}

    # Papers posted since the last email, or waiting in the queue, are new to its reader. bioRxiv
    # dates papers by US time, so a day's slack keeps ones posted after a late email new too.
    last = state.get("last_successful_date")
    since = (date.fromisoformat(last) - timedelta(days=1)).isoformat() if last else today.isoformat()
    was_queued = set(queue) | set(state.get("biorxiv_held", ()))
    groups = {name: [] for name in ("new", "revised", "related", "older")}
    for ident, p in primary.items():
        if p.get("date", "") < since and ident not in was_queued:
            groups["older"].append(p)
        elif int(p["version"]) == 1:
            groups["new"].append(p)
        else:
            groups["revised"].append(p)
    for ident, p in related_records.items():
        current = p.get("date", "") >= since or ident in was_queued
        groups["related" if current else "older"].append(p)
    for papers in groups.values():
        papers.sort(key=lambda p: (p.get("date", ""), str(p.get("title", "")).casefold()))
    print(f"Checking arXiv {arxiv_begin} through {today}")
    arxiv_error, arxiv_skipped = None, {}
    try:
        if time.monotonic() >= deadline:
            raise RuntimeError(f"the run reached its {RUN_BUDGET_SECONDS // 3600}-hour limit first")
        found, arxiv_skipped = arxiv_candidates(arxiv_begin, today,
                                                arxiv_monitoring_start - timedelta(days=ARXIV_ANNOUNCE_DAYS))
    except Exception as exc:
        # Don't hold up bioRxiv's papers; arXiv's are caught up after its next successful check.
        found, arxiv_error = {}, f"{type(exc).__name__}: {exc}"
        print(f"arXiv check failed, so this email has no arXiv papers: {arxiv_error}")
    if not arxiv_error:  # when arXiv can't be checked its sections are left out, so its queued papers wait on
        for ident, entry in queue.items():
            if entry["paper"].get("server") == "arXiv":
                found.setdefault(ident, dict(entry["paper"]))
    arxiv_since = date.fromisoformat(state.get("arxiv", {}).get("last_successful_date") or today.isoformat())
    arxiv = arxiv_groups([p for ident, p in found.items() if ident not in delivered], arxiv_since, was_queued)
    announced = sum((groups[name] for name in ("new", "revised", "related", "older")), [])
    announced += sum((arxiv[name] for name in ARXIV_GROUPS), [])
    if not args.no_affiliations:
        annotate(announced, deadline)
        # A paper whose affiliations couldn't be looked up (a server didn't answer, or the run ran
        # out of time) waits in the queue for the next run rather than going out half-checked,
        # up to QUEUE_MAX_DAYS.
        for p in announced:
            if p.get("_aff_status") == "retry" and version_id(p) in overdue:
                p["_aff_status"] = "corresponding_only" if p["_uni"] or p["_dept"] else "unavailable"
            elif p.get("_aff_status") == "retry":
                waiting[version_id(p)] = (p, "affiliations")
        groups = {name: [p for p in items if version_id(p) not in waiting] for name, items in groups.items()}
        arxiv = {name: [p for p in items if version_id(p) not in waiting] for name, items in arxiv.items()}
        announced = [p for p in announced if version_id(p) not in waiting]
    # The new queue: papers whose checks didn't finish this run, keeping when each first joined,
    # and arXiv's own papers carried over when arXiv couldn't be checked.
    new_queue = {ident: entry for ident, entry in queue.items()
                 if arxiv_error and entry["paper"].get("server") == "arXiv"}
    for ident, (p, reason) in waiting.items():
        new_queue[ident] = {"paper": {key: value for key, value in p.items() if not key.startswith("_")},
                            "reason": reason, "since": queue.get(ident, {}).get("since", today.isoformat())}
    print("Found:", {group: len(items) for group, items in groups.items()},
          "arXiv:", {group: len(items) for group, items in arxiv.items()},
          f"queue: {len(new_queue)}")
    messages = digest_messages(today, begin, groups["new"], groups["revised"], groups["related"], groups["older"],
                               checked_at, weekly, arxiv=arxiv, arxiv_start=arxiv_begin, arxiv_error=arxiv_error,
                               arxiv_skipped=arxiv_skipped,
                               queued=[(entry["paper"], entry["reason"]) for entry in new_queue.values()],
                               out_of_time=time.monotonic() >= deadline)
    if args.dry_run:
        for msg in messages:
            print(msg.get_body(preferencelist=("plain",)).get_content())
        return

    # Two SMTP messages per *successful* scheduled run, bioRxiv's and then arXiv's, each recorded
    # as soon as it's sent, so that if the second fails the first isn't sent again. SMTP acceptance
    # and Git commit cannot be atomic; a crash between the two may result in a duplicate, and
    # outages may suppress an email.
    for server, msg in zip(("bioRxiv", "arXiv"), messages):
        send(msg)
        mine = [paper for paper in announced if server_of(paper) == server]
        for paper in mine:
            delivered[version_id(paper)] = paper.get("date") or today.isoformat()
        # This server's part of the queue is replaced; the other's stays until its own email is sent.
        state["queue"] = {**{ident: entry for ident, entry in state.get("queue", {}).items()
                             if server_of(entry["paper"]) != server},
                          **{ident: entry for ident, entry in new_queue.items() if server_of(entry["paper"]) == server}}
        if server == "bioRxiv":
            state["last_successful_date"] = today.isoformat()
            state["monitoring_start_date"] = monitoring_start.isoformat()
            state.pop("biorxiv_held", None)
            state.pop("biorxiv_through", None)
        elif not arxiv_error and not arxiv_skipped:
            # After a skipped category arXiv's dates stay put, so the next run checks it from before this one.
            state["arxiv"] = {"last_successful_date": today.isoformat(),
                              "monitoring_start_date": arxiv_monitoring_start.isoformat()}
        state["last_check_uk"] = checked_at.isoformat()
        state_write(state)
        print(f"The {server} email was accepted by SMTP. Permanently recorded {len(mine)} new DOI/version IDs.")


if __name__ == "__main__":
    main()
