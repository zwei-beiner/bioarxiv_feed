"""Offline tests for bioRxiv and arXiv paging, date windows, saved state, sending and the daily run.

Run every test with: python -m unittest
"""
from contextlib import redirect_stdout
from datetime import date, datetime
import io
import json
import os
from pathlib import Path
import smtplib
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
import xml.etree.ElementTree as ET

import biorxiv_digest as bd


def paper(n, version=1, posted="2026-11-17", category="bioinformatics", **fields):
    return {"doi": f"10.1101/2026.11.01.{n:06d}", "version": str(version), "date": posted,
            "title": f"Paper {n}", "authors": "A. Author", "category": category, **fields}


def fake_api(rows, total=None, ignore_cursor=False):
    """Stand-in for http_bytes that serves rows 30 at a time like the bioRxiv details API.

    total: the reported total (default len(rows)), or a list giving it per request.
    """
    offsets = []

    def fetch(url, **_):
        offsets.append(int(urlparse(url).path.rsplit("/", 1)[1]))
        reported = total[len(offsets) - 1] if isinstance(total, list) else total
        first = 0 if ignore_cursor else offsets[-1]
        return json.dumps({"messages": [{"status": "ok", "total": str(reported or len(rows))}],
                           "collection": rows[first:first + 30]}).encode()
    return fetch, offsets


OAI_HEAD = '<?xml version="1.0" encoding="UTF-8"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'


def oai_record(n, versions=("Mon, 16 Nov 2026 10:00:00 GMT",), stamp="2026-11-17", categories="q-bio.BM",
               title="A protein paper", abstract="An abstract."):
    """One record as arXiv's OAI-PMH interface lists it in arXivRaw format."""
    listed = "".join(f'<version version="v{i}"><date>{when}</date><size>1kb</size></version>'
                     for i, when in enumerate(versions, 1))
    return (f'<record xmlns="http://www.openarchives.org/OAI/2.0/"><header>'
            f'<identifier>oai:arXiv.org:2611.{n:05d}</identifier><datestamp>{stamp}</datestamp></header>'
            f'<metadata><arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>2611.{n:05d}</id>{listed}'
            f'<title>{title}</title><authors>A. Author, B. Author</authors><categories>{categories}</categories>'
            f'<abstract>{abstract}</abstract></arXivRaw></metadata></record>')


def oai_page(records, token=""):
    return (OAI_HEAD + "<ListRecords>" + "".join(records) +
            f"<resumptionToken>{token}</resumptionToken></ListRecords></OAI-PMH>").encode()


def oai_error(code):
    return (OAI_HEAD + f'<error code="{code}">Explanation</error></OAI-PMH>').encode()


class Page(io.BytesIO):
    """A urlopen response that ended up at `url` after any redirects."""

    def __init__(self, body, url):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url


class ApiRecordsTests(unittest.TestCase):
    def fetch(self, rows, **kw):
        fake, self.offsets = fake_api(rows, **kw)
        with patch.object(bd, "http_bytes", fake), patch.object(bd.time, "sleep"), \
                redirect_stdout(io.StringIO()) as out:
            records = bd.api_records("2026-11-04", "2026-11-17", "genetics")
        return records, out.getvalue()

    def test_reads_every_page_in_order(self):
        rows = [paper(i) for i in range(75)]
        self.assertEqual(self.fetch(rows), (rows, ""))
        self.assertEqual(self.offsets, [0, 30, 60])

    def test_duplicate_rows_are_kept_once(self):
        # As on 2026-11-17: bioRxiv listed one version twice and counted both rows in its total.
        rows = [paper(i) for i in range(59)]
        rows.insert(50, dict(rows[49]))
        records, log = self.fetch(rows)
        self.assertEqual(records, rows[:50] + rows[51:])
        self.assertIn("Ignored 1 duplicate genetics record(s)", log)

    def test_duplicate_across_a_page_boundary_is_kept_once(self):
        rows = [paper(i) for i in range(40)]
        rows.insert(30, dict(rows[29]))
        records, _ = self.fetch(rows)
        self.assertEqual(records, rows[:30] + rows[31:])

    def test_versions_of_one_paper_are_separate_records(self):
        rows = [paper(1, version=1), paper(1, version=2)]
        self.assertEqual(self.fetch(rows), (rows, ""))

    def test_repeated_page_fails(self):
        with self.assertRaisesRegex(RuntimeError, "repeated a page at offset 30"):
            self.fetch([paper(i) for i in range(90)], ignore_cursor=True)

    def test_total_changing_mid_read_fails(self):
        with self.assertRaisesRegex(RuntimeError, "total changed"):
            self.fetch([paper(i) for i in range(90)], total=[90, 91, 91])

    def test_fewer_rows_than_total_fails(self):
        with self.assertRaisesRegex(RuntimeError, "empty page before its reported total"):
            self.fetch([paper(i) for i in range(45)], total=60)

    def test_more_rows_than_total_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Expected 40 records; fetched 45"):
            self.fetch([paper(i) for i in range(45)], total=40)

    def test_malformed_response_fails(self):
        for body in (b"<html>busy</html>", b'{"messages": []}'):
            with self.subTest(body), patch.object(bd, "http_bytes", return_value=body), \
                    self.assertRaises(RuntimeError):
                bd.api_records("2026-11-04", "2026-11-17", "genetics")

    def test_record_without_version_fails(self):
        with self.assertRaisesRegex(RuntimeError, "missing DOI or version"):
            self.fetch([paper(1, version="")])


class HttpTests(unittest.TestCase):
    URL = "https://api.biorxiv.org/details/biorxiv/2026-11-04/2026-11-17/0"

    def setUp(self):
        patcher = patch.object(bd.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_https_is_allowed(self):
        with patch.object(bd, "urlopen") as urlopen, self.assertRaises(ValueError):
            bd.http_bytes(self.URL.replace("https:", "http:"))
        urlopen.assert_not_called()

    def test_retries_transient_errors(self):
        busy = HTTPError(self.URL, 503, "busy", {}, None)
        with patch.object(bd, "urlopen", side_effect=[busy, URLError("reset"), io.BytesIO(b"ok")]) as urlopen:
            self.assertEqual(bd.http_bytes(self.URL), b"ok")
        self.assertEqual(urlopen.call_count, 3)

    def test_waits_as_long_as_a_busy_server_asks(self):
        busy = HTTPError(self.URL, 503, "busy", {"Retry-After": "20"}, None)
        with patch.object(bd, "urlopen", side_effect=[busy, io.BytesIO(b"ok")]):
            self.assertEqual(bd.http_bytes(self.URL), b"ok")
        self.sleep.assert_called_once_with(20)

    def test_backs_off_even_when_told_to_retry_at_once(self):
        busy = HTTPError(self.URL, 429, "busy", {"Retry-After": "0"}, None)
        with patch.object(bd, "urlopen", side_effect=[busy, busy, io.BytesIO(b"ok")]):
            self.assertEqual(bd.http_bytes(self.URL), b"ok")
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(1,), (2,)])

    def test_can_try_more_often(self):
        with patch.object(bd, "urlopen", side_effect=TimeoutError()) as urlopen, self.assertRaises(RuntimeError):
            bd.http_bytes(self.URL, attempts=7)
        self.assertEqual(urlopen.call_count, 7)

    def test_does_not_retry_permanent_errors(self):
        missing = HTTPError(self.URL, 404, "not found", {}, None)
        with patch.object(bd, "urlopen", side_effect=missing) as urlopen, self.assertRaises(HTTPError):
            bd.http_bytes(self.URL)
        self.assertEqual(urlopen.call_count, 1)

    def test_gives_up_after_four_attempts(self):
        with patch.object(bd, "urlopen", side_effect=TimeoutError()) as urlopen, \
                self.assertRaisesRegex(RuntimeError, "Couldn't retrieve"):
            bd.http_bytes(self.URL)
        self.assertEqual(urlopen.call_count, 4)

    def test_oversized_response_is_rejected(self):
        with patch.object(bd, "urlopen", return_value=io.BytesIO(b"x" * 11)), \
                self.assertRaisesRegex(ValueError, "size limit"):
            bd.http_bytes(self.URL, max_size=10)

    def test_can_report_where_redirects_ended(self):
        with patch.object(bd, "urlopen", return_value=Page(b"ok", "https://www.biorxiv.org/node/")):
            self.assertEqual(bd.http_bytes(self.URL, final_url=True), (b"ok", "https://www.biorxiv.org/node/"))


class CandidateTests(unittest.TestCase):
    def test_main_categories_in_full_and_related_by_keyword(self):
        main = paper(1, title="Machine learning for variant calling")
        by_category = {
            "bioinformatics": [main],
            "biophysics": [paper(5, category="biophysics", title="Membrane tension in motile cells")],
            "genomics": [paper(2, category="genomics", title="Deep learning for chromatin"),
                         paper(3, category="genomics", title="Chromatin loops in yeast"),
                         dict(main, category="genomics")],
            "genetics": [paper(4, category="genetics", abstract="A new genome assembly pipeline")],
            "systems_biology": [],
        }
        with patch.object(bd, "api_records", side_effect=lambda s, e, c: by_category[c]) as api:
            primary, related = bd.get_candidates(date(2026, 11, 4), date(2026, 11, 17))
        self.assertEqual(list(primary), [bd.version_id(main), bd.version_id(paper(5))])
        self.assertEqual(sorted(related), [bd.version_id(paper(2)), bd.version_id(paper(4))])
        self.assertEqual([c.args for c in api.call_args_list],
                         [("2026-11-04", "2026-11-17", c) for c in bd.CATEGORIES + bd.RELATED])

    def test_full_history_reads_weekly_windows(self):
        with patch.object(bd, "api_records", return_value=[]) as api:
            bd.get_candidates(date(2026, 11, 2), date(2026, 11, 17), full_history=True)
        self.assertEqual(sorted({c.args[:2] for c in api.call_args_list}), [
            ("2026-11-02", "2026-11-08"), ("2026-11-09", "2026-11-15"), ("2026-11-16", "2026-11-17")])
        self.assertEqual(api.call_count, 3 * len(bd.CATEGORIES + bd.RELATED))


class BiorxivWebsiteTests(unittest.TestCase):
    LINK = "https://www.biorxiv.org/content/10.1101/2026.11.01.000001v1"

    def shows(self, *responses):
        with patch.object(bd, "urlopen", side_effect=responses), patch.object(bd.time, "sleep") as self.sleep:
            return bd.biorxiv_shows(paper(1))

    def test_a_shown_paper_keeps_its_link(self):
        self.assertIs(self.shows(Page(b"<html>", self.LINK)), True)

    def test_a_paper_not_shown_yet_ends_at_an_empty_page_or_not_found(self):
        # As on 24 November 2026, when papers bioRxiv's API dated the 23rd redirected to /node/.
        self.assertIs(self.shows(Page(b"<html>", "https://www.biorxiv.org/node/")), False)
        self.assertIs(self.shows(HTTPError(self.LINK, 404, "not found", {}, None)), False)

    def test_one_try_cant_always_tell(self):
        # As from GitHub's servers on 27 November 2026: about two in three requests got 429, "retry after 0".
        busy = HTTPError(self.LINK, 429, "busy", {"Retry-After": "0"}, None)
        self.assertIsNone(self.shows(busy, Page(b"<html>", self.LINK)))
        self.sleep.assert_not_called()

    def test_a_challenge_for_every_automated_request_is_raised(self):
        # As from GitHub's servers, and this Mac, since about 4 December 2026: 403, "Just a moment...".
        with self.assertRaises(HTTPError):
            self.shows(HTTPError(self.LINK, 403, "Forbidden", {"cf-mitigated": "challenge"}, None))

    def held(self, papers, shown, deadline=float("inf"), listed=()):
        """biorxiv_held with the website faked: `shown` maps a paper's title to what checking it finds
        (an exception to raise, or a list of what each try finds); `listed` are the titles of the
        papers bioRxiv's RSS feeds list."""
        checked = []

        def shows(p):
            checked.append(p["title"])
            answer = shown[p["title"]]
            answer = answer.pop(0) if isinstance(answer, list) else answer
            if isinstance(answer, Exception):
                raise answer
            return answer
        feeds = {bd.version_id(p) for p in papers if p["title"] in listed}
        with patch.object(bd, "biorxiv_shows", side_effect=shows), patch.object(bd.time, "sleep") as self.sleep, \
                patch.object(bd, "biorxiv_feed_listed", return_value=feeds) as self.feed_listed, \
                redirect_stdout(io.StringIO()) as out:
            held = bd.biorxiv_held(papers, date(2026, 11, 17), deadline)
        titles = {bd.version_id(p): p["title"] for p in papers}
        return {titles[ident]: reason for ident, reason in held.items()}, checked, out.getvalue()

    def test_unanswered_papers_are_tried_again_each_round(self):
        papers = [paper(1), paper(2)]
        held, checked, _ = self.held(papers, {"Paper 1": [None, True], "Paper 2": [None, None, False]})
        self.assertEqual(held, {"Paper 2": "not_shown"})
        self.assertEqual(checked, ["Paper 1", "Paper 2", "Paper 1", "Paper 2", "Paper 2"])
        self.assertEqual(self.sleep.call_count, 5)

    def test_gives_up_after_ten_rounds(self):
        papers = [paper(1)]
        held, checked, log = self.held(papers, {"Paper 1": None})
        self.assertEqual(len(checked), bd.BIORXIV_CHECK_ROUNDS)
        self.assertEqual(held, {"Paper 1": "link"})  # queued, to be checked again next run
        self.assertIn("1 queued for a later run, 1 couldn't be checked (0 posted at least 3 days ago and 0 listed in "
                      "bioRxiv's feeds, so sent)", log)

    def test_each_paper_waits_until_the_website_shows_it(self):
        # As on 27 November 2026, when one paper from a day was on the website and another wasn't.
        papers = [paper(1), paper(2), paper(3, posted="2026-11-16")]
        held, checked, log = self.held(papers, {"Paper 1": True, "Paper 2": False, "Paper 3": True})
        self.assertEqual((held, checked), ({"Paper 2": "not_shown"}, ["Paper 1", "Paper 2", "Paper 3"]))
        self.assertIn("shows 2 of 3 papers; 1 queued for a later run, 0 couldn't be checked", log)

    def test_papers_of_any_age_are_checked(self):
        papers = [paper(4, posted="2026-09-01"), paper(5)]
        held, checked, _ = self.held(papers, {"Paper 4": False, "Paper 5": True})
        self.assertEqual((held, checked), ({"Paper 4": "not_shown"}, ["Paper 4", "Paper 5"]))

    def test_stops_at_once_when_challenged(self):
        papers = [paper(1), paper(2), paper(3)]
        challenge = HTTPError(self.LINK, 403, "Forbidden", {"cf-mitigated": "challenge"}, None)
        held, checked, log = self.held(papers, {"Paper 1": challenge})
        self.assertEqual((held, checked), ({"Paper 1": "link", "Paper 2": "link", "Paper 3": "link"}, ["Paper 1"]))
        self.assertIn("challenging automated requests (HTTP 403), so links weren't checked", log)

    def test_papers_that_cant_be_checked_wait_three_days_after_posting(self):
        # By then nearly every paper could be opened, in the runs where the check still worked
        # (on 2 and 3 December 2026, all 152).
        papers = [paper(1, posted="2026-11-15"), paper(2, posted="2026-11-14"), paper(3, posted="2026-09-01")]
        challenge = HTTPError(self.LINK, 403, "Forbidden", {"cf-mitigated": "challenge"}, None)
        held, _, log = self.held(papers, {"Paper 1": challenge})
        self.assertEqual(held, {"Paper 1": "link"})
        self.assertIn("1 queued for a later run, 3 couldn't be checked (2 posted at least 3 days ago and 0 listed in "
                      "bioRxiv's feeds, so sent)", log)

    def test_new_submissions_in_biorxivs_feeds_go_out_at_once(self):
        # The feeds, on connect.biorxiv.org, answer scripts; they list new submissions only.
        papers = [paper(1), paper(2), paper(3, version=2), paper(4, category="Systems Biology")]
        held, _, log = self.held(papers, {"Paper 1": None, "Paper 2": None, "Paper 3": None, "Paper 4": None},
                                 listed={"Paper 1", "Paper 4"})
        self.assertEqual(held, {"Paper 2": "link", "Paper 3": "link"})
        self.feed_listed.assert_called_once_with({"bioinformatics", "systems_biology"})
        self.assertIn("(0 posted at least 3 days ago and 2 listed in bioRxiv's feeds, so sent)", log)

    def test_feeds_are_only_read_for_papers_that_would_wait(self):
        self.held([paper(1, posted="2026-11-01"), paper(2, version=2)], {"Paper 1": None, "Paper 2": None})
        self.feed_listed.assert_not_called()
        self.held([paper(3)], {"Paper 3": True})
        self.feed_listed.assert_not_called()

    def test_no_wait_when_switched_off(self):
        with patch.object(bd, "BIORXIV_WAIT_DAYS", 0):
            self.assertEqual(self.held([paper(1)], {"Paper 1": None})[0], {})

    def test_stops_checking_at_the_run_deadline(self):
        papers = [paper(1), paper(2)]
        held, checked, log = self.held(papers, {}, deadline=0)
        self.assertEqual((held, checked), ({"Paper 1": "link", "Paper 2": "link"}, []))
        self.assertIn("2 couldn't be checked", log)


def feed(*links):
    """A bioRxiv subject RSS feed, shaped like connect.biorxiv.org's, with items at these links."""
    items = "".join(f'''<item rdf:about="{link}"><title>A paper</title><link>
{link}
</link><dc:date>2026-12-04</dc:date></item>''' for link in links)
    return ('''<?xml version="1.0" encoding="UTF-8" ?>
<rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
xmlns:dc="http://purl.org/dc/elements/1.1/"><channel rdf:about="https://connect.biorxiv.org"><title>bioRxiv</title>
<link>https://connect.biorxiv.org</link></channel>''' + items + "</rdf:RDF>").encode()


class BiorxivFeedTests(unittest.TestCase):
    def listed(self, *responses):
        self.urls = []

        def fake(url, **_):
            self.urls.append(url)
            response = responses[len(self.urls) - 1]
            if isinstance(response, Exception):
                raise response
            return response
        with patch.object(bd, "http_bytes", fake), patch.object(bd.time, "sleep"), \
                redirect_stdout(io.StringIO()) as self.log:
            return bd.biorxiv_feed_listed({"systems_biology", "bioinformatics"})

    def test_reads_each_subjects_feed(self):
        listed = self.listed(feed("https://www.biorxiv.org/content/10.64898/2026.12.02.770713v1?rss=1"),
                             feed("https://www.biorxiv.org/content/10.1101/2026.12.01.123456v1?rss=1",
                                  "https://example.com/content/10.1101/2026.12.01.654321v1"))
        self.assertEqual(listed, {"10.64898/2026.12.02.770713@v1", "10.1101/2026.12.01.123456@v1"})
        self.assertEqual(self.urls, ["https://connect.biorxiv.org/biorxiv_xml.php?subject=bioinformatics",
                                     "https://connect.biorxiv.org/biorxiv_xml.php?subject=systems_biology"])

    def test_a_feed_that_cant_be_read_lists_nothing(self):
        listed = self.listed(RuntimeError("Couldn't retrieve"), b"<html>busy</html>")
        self.assertEqual(listed, set())
        self.assertIn("bioRxiv's bioinformatics feed couldn't be read (RuntimeError)", self.log.getvalue())


class OaiRecordsTests(unittest.TestCase):
    def fetch(self, *responses):
        self.urls = []

        def fake(url, **_):
            self.urls.append(url)
            return responses[len(self.urls) - 1]
        with patch.object(bd, "http_bytes", fake), patch.object(bd.time, "sleep"):
            return bd.oai_records("q-bio.BM", "2026-11-11", "2026-11-17")

    def test_reads_every_page(self):
        records = self.fetch(oai_page([oai_record(1), oai_record(2)], token="page-2"), oai_page([oai_record(3)]))
        self.assertEqual([bd.arxiv_paper(r)["arxiv_id"] for r in records], ["2611.00001", "2611.00002", "2611.00003"])
        first, second = (parse_qs(urlparse(url).query) for url in self.urls)
        self.assertEqual(first, {"verb": ["ListRecords"], "metadataPrefix": ["arXivRaw"], "set": ["q-bio:q-bio:BM"],
                                 "from": ["2026-11-11"], "until": ["2026-11-17"]})
        self.assertEqual(second, {"verb": ["ListRecords"], "resumptionToken": ["page-2"]})

    def test_empty_date_range(self):
        self.assertEqual(self.fetch(oai_error("noRecordsMatch")), [])

    def test_errors_and_malformed_responses_fail(self):
        for responses in ([oai_error("badArgument")], [oai_page([oai_record(1)], token="t"), oai_error("noRecordsMatch")],
                          [b"<html>busy</html>"], [b"<OAI-PMH"]):
            with self.subTest(responses=responses), self.assertRaises(RuntimeError):
                self.fetch(*responses)

    def test_repeated_page_fails(self):
        page = oai_page([oai_record(1)], token="same")
        with self.assertRaisesRegex(RuntimeError, "repeated a page"):
            self.fetch(page, page)

    def test_category_sets(self):
        self.assertEqual([bd.arxiv_set(c) for c in ("q-bio.BM", "cs.LG", "stat.ML", "physics.chem-ph", "cond-mat.soft")],
                         ["q-bio:q-bio:BM", "cs:cs:LG", "stat:stat:ML", "physics:physics:chem-ph", "physics:cond-mat:soft"])


class ArxivPaperTests(unittest.TestCase):
    def test_record_becomes_a_paper(self):
        record = oai_record(27058, versions=("Wed, 19 Aug 2026 14:48:19 GMT", "Fri, 13 Nov 2026 10:34:45 GMT"),
                            categories="cs.LG q-bio.BM", title="Co-folding\n  accuracy",
                            abstract="  First paragraph that\nwraps.\n  Second paragraph.\n")
        self.assertEqual(bd.arxiv_paper(ET.fromstring(record)), {
            "server": "arXiv", "arxiv_id": "2611.27058", "doi": "10.48550/arXiv.2611.27058", "version": "2",
            "date": "2026-11-17", "submitted": "2026-11-13", "category": "cs.LG", "categories": ["cs.LG", "q-bio.BM"],
            "title": "Co-folding accuracy", "authors": "A. Author, B. Author",
            "abstract": "First paragraph that wraps.\nSecond paragraph."})

    def test_deleted_record(self):
        deleted = ('<record xmlns="http://www.openarchives.org/OAI/2.0/"><header status="deleted">'
                   '<identifier>oai:arXiv.org:2611.00001</identifier><datestamp>2026-11-17</datestamp></header></record>')
        self.assertIsNone(bd.arxiv_paper(ET.fromstring(deleted)))

    def test_record_without_version_fails(self):
        with self.assertRaisesRegex(RuntimeError, "missing ID or version"):
            bd.arxiv_paper(ET.fromstring(oai_record(1, versions=())))


class ArxivCandidateTests(unittest.TestCase):
    def candidates(self, by_category):
        """arxiv_candidates with OAI-PMH faked: `by_category` maps a category to its records, or an exception."""
        def records(category, start, end):
            found = by_category.get(category, [])
            if isinstance(found, Exception):
                raise found
            return [ET.fromstring(r) for r in found]
        with patch.object(bd, "oai_records", side_effect=records) as oai, redirect_stdout(io.StringIO()):
            found, self.skipped = bd.arxiv_candidates(date(2026, 11, 11), date(2026, 11, 17), date(2026, 10, 28))
        return found, oai

    def test_main_categories_in_full_and_related_by_keyword(self):
        cross = oai_record(2, categories="cs.LG q-bio.BM", title="A transformer")
        found, oai = self.candidates({
            "q-bio.BM": [oai_record(1, title="Membrane potentials"), cross],
            "cs.LG": [cross,
                      oai_record(3, categories="cs.LG", title="Antibody design by diffusion"),
                      oai_record(4, categories="cs.LG", title="Graph learning",
                                 abstract="Applied to proteins and single-cell data."),
                      oai_record(5, categories="cs.LG", title="Faster adapters", abstract="Uses include proteins."),
                      oai_record(6, categories="cs.LG", title="Alternative internal journals"),
                      oai_record(7, categories="cs.LG", title="Denoising RNAseq counts")],
        })
        self.assertEqual(sorted(found), [f"10.48550/arXiv.2611.0000{n}@v1" for n in (1, 2, 3, 4, 7)])
        self.assertEqual([c.args for c in oai.call_args_list],
                         [(c, "2026-11-11", "2026-11-17") for c in bd.ARXIV_CATEGORIES + bd.ARXIV_RELATED])
        self.assertEqual(self.skipped, {})

    def test_a_category_that_fails_is_skipped_and_the_rest_still_checked(self):
        malformed = RuntimeError("Malformed OAI-PMH XML for cs.AI")
        found, oai = self.candidates({"q-bio.BM": [oai_record(1)], "cs.AI": malformed,
                                      "q-bio.MN": [oai_record(2, categories="q-bio.MN", title="Protein networks")]})
        self.assertEqual(sorted(found), ["10.48550/arXiv.2611.00001@v1", "10.48550/arXiv.2611.00002@v1"])
        self.assertEqual(self.skipped, {"cs.AI": "RuntimeError: Malformed OAI-PMH XML for cs.AI"})
        self.assertEqual(len(oai.call_args_list), len(bd.ARXIV_CATEGORIES + bd.ARXIV_RELATED))

    def test_once_arxiv_stops_answering_the_categories_left_arent_tried(self):
        # As on 18 December 2026, when every category timed out in turn and the run took 80 minutes.
        timeout = RuntimeError("Couldn't retrieve cs.AI")
        timeout.__cause__ = TimeoutError("timed out")
        found, oai = self.candidates({"q-bio.BM": [oai_record(1)], "cs.AI": timeout})
        self.assertEqual(list(found), ["10.48550/arXiv.2611.00001@v1"])
        self.assertEqual([c.args[0] for c in oai.call_args_list], ["q-bio.BM", "q-bio.QM", "cs.LG", "cs.AI"])
        self.assertEqual(self.skipped, {"cs.AI": "RuntimeError: Couldn't retrieve cs.AI",
                                        **{c: "not tried, since arXiv wasn't answering" for c in bd.ARXIV_RELATED[2:]}})

    def test_fails_when_no_category_answers(self):
        down = RuntimeError("Couldn't retrieve q-bio.BM")
        down.__cause__ = URLError("timed out")
        with self.assertRaises(RuntimeError) as failure:
            self.candidates({"q-bio.BM": down})
        self.assertIs(failure.exception, down)  # so the email says "RuntimeError: ..." just once

    def test_dna_and_rna_count_only_in_capitals(self):
        for title, expected in (("Language models of mRNA", True), ("Sequence models of DNA", True),
                                ("Alternative internal journals", False)):
            with self.subTest(title):
                self.assertEqual(bd.arxiv_related_match({"title": title, "abstract": ""}), expected)

    def test_metadata_only_updates_of_old_versions_are_skipped(self):
        # OAI-PMH re-dates a record when, say, a journal reference is added years later.
        found, _ = self.candidates({"q-bio.BM": [oai_record(8, versions=("Wed, 30 Nov 2022 10:00:00 GMT",)),
                                                 oai_record(9)]})
        self.assertEqual(list(found), ["10.48550/arXiv.2611.00009@v1"])


class ArxivGroupTests(unittest.TestCase):
    def test_sections_follow_arxiv_listings(self):
        def p(n, categories, version="1", posted="2026-11-17"):
            return {"title": f"Paper {n}", "category": categories[0], "categories": categories,
                    "version": version, "date": posted}
        papers = [p(1, ["q-bio.BM"]), p(2, ["cs.LG", "q-bio.QM"]), p(3, ["q-bio.BM"], version="2"),
                  p(4, ["cs.LG", "q-bio.BM"], version="3"), p(5, ["cs.LG"]), p(6, ["q-bio.BM"], posted="2026-11-16")]
        groups = bd.arxiv_groups(papers, date(2026, 11, 17))
        self.assertEqual({name: [x["title"] for x in items] for name, items in groups.items()},
                         {"new": ["Paper 1"], "cross": ["Paper 2"], "replaced": ["Paper 3", "Paper 4"],
                          "related": ["Paper 5"], "older": ["Paper 6"]})
        # Announced on the day of the last email but not in it, so still new.
        self.assertEqual([x["title"] for x in bd.arxiv_groups(papers[-1:], date(2026, 11, 16))["new"]], ["Paper 6"])


class RangeStartTests(unittest.TestCase):
    STATE = {"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-01"}

    def test_weekday_rechecks_last_fourteen_days(self):
        self.assertEqual(bd.range_start(date(2026, 11, 17), self.STATE, False),
                         (date(2026, 11, 4), date(2026, 11, 1)))

    def test_arxiv_rechecks_last_seven_days(self):
        self.assertEqual(bd.range_start(date(2026, 11, 17), self.STATE, False, bd.ARXIV_RECHECK_DAYS),
                         (date(2026, 11, 11), date(2026, 11, 1)))

    def test_never_starts_before_monitoring_began(self):
        state = dict(self.STATE, monitoring_start_date="2026-11-10")
        self.assertEqual(bd.range_start(date(2026, 11, 17), state, False)[0], date(2026, 11, 10))

    def test_catches_up_after_missed_runs(self):
        state = dict(self.STATE, last_successful_date="2026-11-10")
        self.assertEqual(bd.range_start(date(2026, 11, 30), state, False)[0], date(2026, 11, 9))

    def test_sunday_rescans_all_monitored_history(self):
        self.assertEqual(bd.range_start(date(2026, 11, 22), self.STATE, True)[0], date(2026, 11, 1))

    def test_first_run_checks_today(self):
        self.assertEqual(bd.range_start(date(2026, 11, 17), {}, False),
                         (date(2026, 11, 17), date(2026, 11, 17)))


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.json"
        patcher = patch.object(bd, "STATE_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_file_starts_empty(self):
        self.assertEqual(bd.state_read(), {"delivered": {}})

    def test_round_trip_leaves_no_temporary_file(self):
        state = {"delivered": {"10.1101/x@v1": "2026-11-17"}, "last_successful_date": "2026-11-17"}
        bd.state_write(state)
        self.assertEqual(bd.state_read(), state)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_corrupt_history_is_not_reset(self):
        self.path.write_text('{"delivered": []}')
        with self.assertRaises(ValueError):
            bd.state_read()


ENV = {"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "app-password",
       "EMAIL_TO": "a@example.org, b@example.org,"}


class SendTests(unittest.TestCase):
    def message(self):
        return bd.digest_messages(date(2026, 11, 17), date(2026, 11, 4), [], [], [], [],
                                  datetime(2026, 11, 17, 17, 5, tzinfo=bd.LONDON), False)[0]

    def test_sends_one_message_over_ssl(self):
        msg = self.message()
        with patch.dict(os.environ, ENV, clear=True), patch.object(bd.smtplib, "SMTP_SSL") as smtp:
            bd.send(msg)
        self.assertEqual(smtp.call_args.args, ("smtp.gmail.com", 465))
        session = smtp.return_value.__enter__.return_value
        session.login.assert_called_once_with("me@gmail.com", "app-password")
        session.send_message.assert_called_once_with(msg)
        self.assertEqual((msg["From"], msg["To"]), ("me@gmail.com", "a@example.org, b@example.org"))

    def test_other_ports_use_starttls(self):
        with patch.dict(os.environ, dict(ENV, SMTP_PORT="587"), clear=True), \
                patch.object(bd.smtplib, "SMTP") as smtp:
            bd.send(self.message())
        session = smtp.return_value.__enter__.return_value
        session.starttls.assert_called_once()
        session.send_message.assert_called_once()

    def test_oversized_digest_is_not_sent(self):
        with patch.dict(os.environ, ENV, clear=True), patch.object(bd, "MAX_EMAIL_BYTES", 100), \
                patch.object(bd.smtplib, "SMTP_SSL") as smtp, self.assertRaisesRegex(RuntimeError, "too large"):
            bd.send(self.message())
        smtp.assert_not_called()

    def test_requires_a_recipient(self):
        with patch.dict(os.environ, dict(ENV, EMAIL_TO=" , "), clear=True), self.assertRaises(ValueError):
            bd.send(self.message())


def frozen_at(*when):
    """A datetime class whose now() is fixed, for patching over biorxiv_digest.datetime."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(*when, tzinfo=tz)
    return Clock


SEEN = paper(9, posted="2026-11-10", title="Already emailed")


def arxiv_paper(n, version=1, posted="2026-11-17", categories=("q-bio.BM",)):
    return {"server": "arXiv", "arxiv_id": f"2611.{n:05d}", "doi": f"10.48550/arXiv.2611.{n:05d}",
            "version": str(version), "date": posted, "submitted": posted, "category": categories[0],
            "categories": list(categories), "title": f"arXiv paper {n}", "authors": "A. Author",
            "abstract": "An abstract."}


class DailyRunTests(unittest.TestCase):
    """main() end to end, with bioRxiv, arXiv, SMTP, the clock and state.json faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_path = Path(tmp.name) / "state.json"
        self.state_path.write_text(json.dumps({
            "delivered": {bd.version_id(SEEN): "2026-11-10"},
            "last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-02"}))
        self.get_candidates = MagicMock(return_value=({}, {}))
        self.real_biorxiv_held = bd.biorxiv_held
        self.biorxiv_held = MagicMock(return_value={})
        self.feed_listed = MagicMock(return_value=set())
        self.arxiv_candidates = MagicMock(return_value=({}, {}))
        self.send = MagicMock()
        self.lookup = MagicMock(return_value=([], [], "full"))
        for target, name, fake in ((bd, "STATE_PATH", self.state_path), (bd, "get_candidates", self.get_candidates),
                                   (bd, "biorxiv_held", self.biorxiv_held),
                                   (bd, "biorxiv_feed_listed", self.feed_listed),
                                   (bd, "arxiv_candidates", self.arxiv_candidates),
                                   (bd, "send", self.send), (bd, "affiliation_lookup", lambda p, online=True: (*self.lookup(p, online), None)),
                                   (bd.time, "sleep", MagicMock())):
            patcher = patch.object(target, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def offer(self, primary=(), related=()):
        self.get_candidates.return_value = ({bd.version_id(p): p for p in primary},
                                            {bd.version_id(p): p for p in related})

    def offer_arxiv(self, *papers):
        self.arxiv_candidates.return_value = ({bd.version_id(p): p for p in papers}, {})

    def save_state(self, **fields):
        self.state_path.write_text(json.dumps(dict(self.state(), **fields)))

    def run_digest(self, *argv, now=(2026, 11, 17, 17, 5)):
        with patch.object(bd, "datetime", frozen_at(*now)), redirect_stdout(io.StringIO()) as out:
            bd.main(list(argv))
        return out.getvalue()

    def sent(self, server="bioRxiv"):
        """The subject and plain text of the run's email from `server`, after checking it sent both, bioRxiv's first."""
        emails = [c.args[0] for c in self.send.call_args_list]
        self.assertEqual([msg["Subject"].split(" — ")[0] for msg in emails], ["bioRxiv", "arXiv"])
        msg = emails[("bioRxiv", "arXiv").index(server)]
        return msg["Subject"], msg.get_body(preferencelist=("plain",)).get_content()

    def state(self):
        return json.loads(self.state_path.read_text())

    def test_emails_unseen_versions_once_and_records_them(self):
        primary = [paper(1), paper(2, version=2), paper(3, posted="2026-11-14")]
        related = [paper(4, category="genomics"), paper(5, category="genetics", posted="2026-11-16")]
        self.offer(primary + [SEEN], related)
        self.run_digest()
        self.get_candidates.assert_called_once_with(date(2026, 11, 4), date(2026, 11, 17), full_history=False)
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 0 flagged, 5 papers")
        # Paper 5, posted on the day of the last email but not in it, is current; only paper 3 is late.
        # The freshest kinds come first.
        self.assertIn("Other papers (5)", body)
        entries = ["[Bioinformatics · new] Paper 1", "[Bioinformatics · revision] Paper 2",
                   "[Genetics · related] Paper 5", "[Genomics · related] Paper 4", "[Bioinformatics · late] Paper 3"]
        self.assertEqual([body.index(entry) for entry in entries], sorted(body.index(entry) for entry in entries))
        self.assertNotIn(SEEN["title"], body)
        state = self.state()
        self.assertEqual(state["delivered"], {bd.version_id(SEEN): "2026-11-10",
                                              **{bd.version_id(p): p["date"] for p in primary + related}})
        self.assertEqual(state["last_successful_date"], "2026-11-17")
        self.assertEqual(state["queue"], {})
        self.assertEqual(state["monitoring_start_date"], "2026-11-02")
        self.assertEqual(state["last_check_uk"], "2026-11-17T17:05:00+00:00")

    def test_nothing_new_still_sends_a_no_new_papers_email(self):
        self.offer([SEEN])
        self.run_digest()
        self.assertEqual(self.sent()[0], "bioRxiv — 2026-11-17 — No new papers")
        self.assertEqual(self.sent("arXiv")[0], "arXiv — 2026-11-17 — No new papers")
        self.assertEqual(self.state()["last_successful_date"], "2026-11-17")

    def test_dry_run_sends_nothing_and_keeps_state(self):
        before = self.state_path.read_text()
        self.offer([paper(1)])
        self.assertIn("Paper 1", self.run_digest("--dry-run"))
        self.send.assert_not_called()
        self.assertEqual(self.state_path.read_text(), before)

    def test_failed_send_records_nothing(self):
        before = self.state_path.read_text()
        self.offer([paper(1)])
        self.send.side_effect = smtplib.SMTPException("rejected")
        with self.assertRaises(smtplib.SMTPException):
            self.run_digest()
        self.assertEqual(self.state_path.read_text(), before)

    def test_a_sent_email_is_recorded_even_if_the_next_one_fails(self):
        old = {"paper": arxiv_paper(8, posted="2026-11-10"), "reason": "affiliations", "since": "2026-11-10"}
        self.save_state(queue={bd.version_id(arxiv_paper(8)): old},
                        arxiv={"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"})
        self.offer([paper(1)])
        self.offer_arxiv(arxiv_paper(2))
        statuses = {"Paper 1": "full", "arXiv paper 2": "full", "arXiv paper 8": "retry"}
        self.lookup.side_effect = lambda p, online=True: ([], [], statuses[p["title"]])
        self.send.side_effect = [None, smtplib.SMTPException("rejected")]
        with self.assertRaises(smtplib.SMTPException):
            self.run_digest()
        state = self.state()
        self.assertIn(bd.version_id(paper(1)), state["delivered"])
        self.assertEqual(state["last_successful_date"], "2026-11-17")
        # arXiv's part is as before this run, so the next run sends its email.
        self.assertNotIn(bd.version_id(arxiv_paper(2)), state["delivered"])
        self.assertEqual(state["arxiv"]["last_successful_date"], "2026-11-16")
        self.assertEqual(state["queue"], {bd.version_id(arxiv_paper(8)): old})

    def test_sunday_rescans_monitored_history_in_weekly_windows(self):
        self.run_digest(now=(2026, 11, 22, 17, 5))
        self.get_candidates.assert_called_once_with(date(2026, 11, 2), date(2026, 11, 22), full_history=True)

    def test_backfill_start_extends_monitoring(self):
        self.run_digest("--start", "2026-10-20")
        self.get_candidates.assert_called_once_with(date(2026, 10, 20), date(2026, 11, 17), full_history=False)
        self.arxiv_candidates.assert_called_once_with(date(2026, 10, 20), date(2026, 11, 17), date(2026, 10, 6))
        self.assertEqual(self.state()["monitoring_start_date"], "2026-10-20")
        self.assertEqual(self.state()["arxiv"]["monitoring_start_date"], "2026-10-20")

    def test_papers_biorxiv_doesnt_show_yet_wait_for_a_later_email(self):
        self.biorxiv_held.side_effect = lambda papers, *_: {bd.version_id(p): "not_shown" for p in papers
                                                            if p["title"] == "Paper 1"}
        self.offer([paper(1), paper(3, posted="2026-11-16")])
        self.run_digest()
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 0 flagged, 1 paper")
        self.assertIn("1 paper(s) wait in the queue to be checked again for a later email: "
                      "1 not on bioRxiv's website yet.", body)
        self.assertIn("Paper 3", body)
        self.assertNotIn("Paper 1", body)
        state = self.state()
        self.assertNotIn(bd.version_id(paper(1)), state["delivered"])
        self.assertEqual(state["queue"], {bd.version_id(paper(1)): {"paper": paper(1), "reason": "not_shown",
                                                                     "since": "2026-11-17"}})
        self.assertNotIn("biorxiv_through", state)

    def test_papers_wait_three_days_while_biorxivs_website_cant_be_checked(self):
        self.biorxiv_held.side_effect = self.real_biorxiv_held
        challenge = HTTPError("https://www.biorxiv.org/", 403, "Forbidden", {"cf-mitigated": "challenge"}, None)
        self.addCleanup(challenge.close)
        self.offer([paper(1), paper(2, posted="2026-11-14")])
        with patch.object(bd, "biorxiv_shows", side_effect=challenge):
            self.run_digest()
            _, body = self.sent()
            self.assertIn("Paper 2", body)
            self.assertNotIn("Paper 1", body)
            self.assertEqual(self.state()["queue"][bd.version_id(paper(1))]["reason"], "link")
            # Three days after posting it goes out, as new.
            self.send.reset_mock()
            self.offer()
            self.run_digest(now=(2026, 11, 20, 17, 5))
        self.assertIn("[Bioinformatics · new] Paper 1", self.sent()[1])
        self.assertEqual(self.state()["queue"], {})

    def test_papers_queued_only_for_their_affiliations_arent_checked_on_biorxiv_again(self):
        queued = {"paper": paper(2, posted="2026-11-16"), "reason": "affiliations", "since": "2026-11-16"}
        self.save_state(queue={bd.version_id(paper(2)): queued})
        self.offer([paper(1)])
        self.run_digest()
        self.assertEqual([p["title"] for p in self.biorxiv_held.call_args.args[0]], ["Paper 1"])
        self.assertIn("Paper 2", self.sent()[1])

    def test_no_paper_waits_in_the_queue_longer_than_a_week(self):
        # Seven days after joining the queue, papers go out with what there is, each marked.
        entries = {"Paper 1": ("not_shown", "2026-11-10"), "Paper 2": ("affiliations", "2026-11-10"),
                   "Paper 3": ("affiliations", "2026-11-11")}
        papers = [paper(n, posted="2026-11-09") for n in (1, 2, 3)]
        self.save_state(queue={bd.version_id(p): {"paper": p, "reason": entries[p["title"]][0],
                                                  "since": entries[p["title"]][1]} for p in papers})
        self.biorxiv_held.side_effect = lambda papers, *_: {bd.version_id(p): "not_shown" for p in papers
                                                            if p["title"] == "Paper 1"}
        self.lookup.side_effect = lambda p, online=True: (["Princeton"] if p["title"] == "Paper 2" else [], [],
                                                          "full" if p["title"] == "Paper 1" else "retry")
        self.run_digest()
        _, body = self.sent()
        self.assertIn("Paper 1", body)
        self.assertIn("(Waited 7 days in the queue; bioRxiv's website never confirmed this link works.)", body)
        self.assertIn("Paper 2", body)
        self.assertIn("(Only corresponding-author affiliation could be checked.)", body)
        self.assertNotIn("Paper 3", body)  # in the queue for six days, so it waits one more
        self.assertEqual(list(self.state()["queue"]), [bd.version_id(paper(3, posted="2026-11-09"))])
        self.assertEqual(self.state()["queue"][bd.version_id(paper(3))]["since"], "2026-11-11")

    def test_queued_papers_are_checked_again_and_sent_however_old(self):
        # Paper 2 is older than any run's window on bioRxiv's API, so only the queue still has it.
        queued = {"paper": paper(2, posted="2026-10-01"), "reason": "affiliations", "since": "2026-10-01"}
        self.save_state(queue={bd.version_id(paper(2)): queued})
        self.offer([paper(1)])
        self.run_digest()
        _, body = self.sent()
        self.assertIn("[Bioinformatics · new] Paper 2", body)  # still new: it was waiting, not late
        state = self.state()
        self.assertEqual(state["queue"], {})
        self.assertEqual(state["delivered"][bd.version_id(paper(2))], "2026-10-01")

    def test_papers_posted_since_the_last_email_or_queued_count_as_new(self):
        # The last email went out on 11-16. bioRxiv dates papers by US time, so 11-15 still counts as
        # new; paper 2 is older but waited in the queue. This run GitHub started after midnight.
        queued = {"paper": paper(2, posted="2026-11-12"), "reason": "not_shown", "since": "2026-11-12"}
        self.save_state(queue={bd.version_id(paper(2)): queued})
        self.offer([paper(1, posted="2026-11-15"), paper(2, posted="2026-11-12"), paper(3, posted="2026-11-14")])
        self.run_digest(now=(2026, 11, 18, 3, 7))
        _, body = self.sent()
        for entry in ("[Bioinformatics · new] Paper 1", "[Bioinformatics · new] Paper 2",
                      "[Bioinformatics · late] Paper 3"):
            self.assertIn(entry, body)

    def test_arxiv_papers_announced_since_the_last_email_count_as_new(self):
        self.save_state(arxiv={"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"})
        self.offer_arxiv(arxiv_paper(1, posted="2026-11-16"), arxiv_paper(2, posted="2026-11-13"))
        self.run_digest()
        _, body = self.sent("arXiv")
        self.assertIn("[arXiv q-bio.BM · new] arXiv paper 1", body)
        self.assertIn("[arXiv q-bio.BM · late] arXiv paper 2", body)

    def test_arxiv_papers_are_emailed_once_and_recorded(self):
        seen = arxiv_paper(9, posted="2026-11-12")
        self.save_state(delivered={**self.state()["delivered"], bd.version_id(seen): "2026-11-12"})
        self.offer_arxiv(arxiv_paper(1), arxiv_paper(2, categories=("cs.LG", "q-bio.BM")),
                         arxiv_paper(3, posted="2026-11-13"), seen)
        self.run_digest()
        # The first arXiv check covers today, skipping versions submitted long before.
        self.arxiv_candidates.assert_called_once_with(date(2026, 11, 17), date(2026, 11, 17), date(2026, 11, 3))
        subject, body = self.sent("arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — 0 flagged, 3 papers")
        for entry in ("[arXiv q-bio.BM · new] arXiv paper 1", "[arXiv cs.LG, q-bio.BM · cross-list] arXiv paper 2",
                      "[arXiv q-bio.BM · late] arXiv paper 3"):
            self.assertIn(entry, body)
        self.assertNotIn(seen["title"], body)
        state = self.state()
        self.assertEqual({ident: day for ident, day in state["delivered"].items() if "arXiv" in ident}, {
            "10.48550/arXiv.2611.00001@v1": "2026-11-17", "10.48550/arXiv.2611.00002@v1": "2026-11-17",
            "10.48550/arXiv.2611.00003@v1": "2026-11-13", "10.48550/arXiv.2611.00009@v1": "2026-11-12"})
        self.assertEqual(state["arxiv"], {"last_successful_date": "2026-11-17", "monitoring_start_date": "2026-11-17"})

    def test_arxiv_rechecks_a_week_even_on_sundays(self):
        self.save_state(arxiv={"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"})
        for now, start in (((2026, 11, 17, 17, 5), date(2026, 11, 11)), ((2026, 11, 22, 17, 5), date(2026, 11, 15))):
            with self.subTest(now=now):
                self.arxiv_candidates.reset_mock()
                self.run_digest(now=now)
                self.arxiv_candidates.assert_called_once_with(start, date(*now[:3]), date(2026, 10, 27))
                self.save_state(arxiv={"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"})

    def test_a_run_that_reaches_its_limit_still_sends_what_it_has(self):
        # GitHub stops a job after 6 hours, losing its email, so the run stops itself after 5. Papers it
        # couldn't look up wait in the queue for the next run, however old.
        self.offer([paper(1), paper(2, posted="2026-11-09")])
        self.lookup.side_effect = lambda paper, online=True: ([], [], "full" if online else "retry")
        with patch.object(bd, "RUN_BUDGET_SECONDS", 0):
            self.run_digest()
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — No new papers")
        self.assertIn("This run reached its 0-hour limit, so it stopped checking and sent what it had", body)
        self.assertIn("2 paper(s) wait in the queue to be checked again for a later email: "
                      "2 whose affiliations couldn't be looked up.", body)
        subject, body = self.sent("arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — check failed")
        self.assertIn("arXiv check FAILED (RuntimeError: the run reached its 0-hour limit first)", body)
        self.arxiv_candidates.assert_not_called()
        self.assertEqual([c.args[1] for c in self.lookup.call_args_list], [False, False])
        self.assertLessEqual(self.biorxiv_held.call_args.args[2], bd.time.monotonic())  # the link check's deadline
        state = self.state()
        self.assertEqual(sorted(state["queue"]), sorted(bd.version_id(p) for p in (paper(1), paper(2))))
        self.assertNotIn(bd.version_id(paper(1)), state["delivered"])
        self.assertNotIn("arxiv", state)  # unchanged, so the next run checks arXiv from before this one

    def test_papers_whose_affiliations_couldnt_be_looked_up_wait_for_the_next_run(self):
        # Crossref failing for paper 1 would otherwise leave only its corresponding author checked;
        # paper 3 was looked up and has no affiliations to find, so waiting wouldn't help it.
        statuses = {"Paper 1": "retry", "Paper 2": "full", "Paper 3": "unavailable"}
        self.offer([paper(1), paper(2), paper(3)])
        self.lookup.side_effect = lambda p, online=True: ([], [], statuses[p["title"]])
        self.run_digest()
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 0 flagged, 2 papers")
        self.assertIn("1 paper(s) wait in the queue to be checked again for a later email: "
                      "1 whose affiliations couldn't be looked up.", body)
        self.assertNotIn("Paper 1", body)
        self.assertIn("Paper 3", body)
        state = self.state()
        self.assertNotIn(bd.version_id(paper(1)), state["delivered"])
        self.assertEqual(state["queue"][bd.version_id(paper(1))]["reason"], "affiliations")

    def test_queued_arxiv_papers_wait_on_while_arxiv_cant_be_checked(self):
        queued = {"paper": arxiv_paper(4, posted="2026-11-10"), "reason": "affiliations", "since": "2026-11-10"}
        self.save_state(queue={bd.version_id(arxiv_paper(4)): queued})
        self.arxiv_candidates.side_effect = RuntimeError("Couldn't retrieve https://oaipmh.arxiv.org/oai")
        self.run_digest()
        self.assertNotIn("arXiv paper 4", self.sent("arXiv")[1])
        self.assertEqual(self.state()["queue"], {bd.version_id(arxiv_paper(4)): queued})
        # Once arXiv can be checked, it goes out as new, not late.
        self.arxiv_candidates.side_effect = None
        self.send.reset_mock()
        self.run_digest(now=(2026, 11, 18, 17, 5))
        self.assertIn("[arXiv q-bio.BM · new] arXiv paper 4", self.sent("arXiv")[1])
        self.assertEqual(self.state()["queue"], {})

    def test_papers_from_the_categories_that_answered_go_out_and_the_rest_come_later(self):
        arxiv_state = {"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"}
        self.save_state(arxiv=arxiv_state)
        self.arxiv_candidates.return_value = ({bd.version_id(arxiv_paper(1)): arxiv_paper(1)},
                                              {"cs.AI": "RuntimeError: Couldn't retrieve cs.AI"})
        self.run_digest()
        subject, body = self.sent("arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — 0 flagged, 1 paper")
        self.assertIn("arXiv couldn't be checked for cs.AI (RuntimeError: Couldn't retrieve cs.AI), so it was skipped; "
                      "its papers will come in a later email.", body)
        state = self.state()
        self.assertIn(bd.version_id(arxiv_paper(1)), state["delivered"])
        # arXiv's dates stay put, so the next run checks cs.AI from before this one.
        self.assertEqual(state["arxiv"], arxiv_state)

    def test_failed_arxiv_check_still_sends_biorxiv_papers(self):
        self.offer([paper(1)])
        self.arxiv_candidates.side_effect = RuntimeError("Couldn't retrieve https://oaipmh.arxiv.org/oai")
        arxiv_state = {"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-10"}
        self.save_state(arxiv=arxiv_state)
        log = self.run_digest()
        self.assertEqual(self.sent()[0], "bioRxiv — 2026-11-17 — 0 flagged, 1 paper")
        subject, body = self.sent("arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — check failed")
        self.assertIn("arXiv check FAILED (RuntimeError: Couldn't retrieve", body)
        self.assertIn("arXiv check failed", log)
        state = self.state()
        self.assertIn(bd.version_id(paper(1)), state["delivered"])
        self.assertEqual(state["last_successful_date"], "2026-11-17")
        # Unchanged, so the next run checks arXiv from before this one.
        self.assertEqual(state["arxiv"], arxiv_state)

    def test_affiliation_matches_reach_the_email(self):
        self.offer([paper(1)])
        self.lookup.return_value = (["Oxford"], ["Statistics"], "full")
        self.run_digest()
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 1 flagged, 1 paper")
        self.assertIn("★ Matching institutions: Oxford", body)
        self.assertIn("◆ Matching departments: Statistics", body)


if __name__ == "__main__":
    unittest.main()
