"""Offline tests for affiliation highlighting and email rendering.

Run every test with: python -m unittest
"""
from datetime import date, datetime
import unittest
from unittest.mock import patch

from biorxiv_digest import (
    LONDON, abstract, affiliation_lookup, annotate, article_link,
    department_labels, digest_message, institution_labels, jats_affiliations,
)

PAPER = {
    "doi": "10.1101/2026.10.29.123456", "version": "2",
    "title": "A test of multi-university affiliation matching",
    "authors": "Alice A, Bob B", "category": "bioinformatics",
    "date": "2026-11-01", "author_corresponding_institution": "Princeton University",
    "abstract": "<p>First paragraph.</p><p>Second paragraph.</p>",
    "jatsxml": "https://www.biorxiv.org/content/early/2026/11/01/2026.10.29.123456.source.xml",
}
FULL_XML = article_link(PAPER) + ".full.xml"

XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<article xmlns="https://jats.nlm.nih.gov">
 <front><article-meta>
  <contrib-group>
   <contrib contrib-type="author"><name><surname>A</surname></name><xref ref-type="aff" rid="aff1"/></contrib>
   <contrib contrib-type="author"><name><surname>B</surname></name><xref ref-type="aff" rid="aff2"/></contrib>
  </contrib-group>
  <aff id="aff1"><institution>University of Cambridge</institution>, UK</aff>
  <aff id="aff2"><institution content-type="dept">Statistics</institution>,
   <institution>Massachusetts Institute of Technology</institution>, USA</aff>
 </article-meta></front>
 <body><p>Yale University was cited but was not an author affiliation.</p></body>
 <back><ref-list><ref><mixed-citation>Harvard Medical School citation</mixed-citation></ref></ref-list></back>
 <sub-article article-type="referee-report"><front-stub>
  <aff>Stanford University (reviewer, not an author)</aff>
 </front-stub></sub-article>
</article>"""


class InstitutionTests(unittest.TestCase):
    def test_each_university_name_matches(self):
        self.assertEqual(institution_labels([
            "University of Cambridge", "University of Oxford", "Harvard Medical School",
            "Massachusetts Institute of Technology", "Yale University",
            "Princeton University", "Stanford School of Medicine",
            "California Institute of Technology",
        ]), ["Cambridge", "Oxford", "Harvard", "MIT", "Yale", "Princeton", "Stanford", "Caltech"])

    def test_place_names_alone_do_not_match(self):
        self.assertEqual(institution_labels([
            "Research Centre, Cambridge, Massachusetts", "Oxford, England",
            "Stanford, California", "Princeton, NJ", "Harvard Square, Boston",
        ]), [])

    def test_mit_acronym_must_be_upper_case(self):
        self.assertEqual(institution_labels(["Koch Institute, MIT, Cambridge, MA"]), ["MIT"])
        self.assertEqual(institution_labels(["Institut für Biologie, Gruppe mit Schwerpunkt Genomik"]), [])


class DepartmentTests(unittest.TestCase):
    def test_department_school_and_faculty_names(self):
        cases = {
            "Department of Statistics, University of Oxford": ["Statistics"],
            "School of Computer Science, Carnegie Mellon University": ["Computer Science"],
            "Computer Science Department, Stanford University": ["Computer Science"],
            "Department of Biostatistics, Harvard T.H. Chan School of Public Health": ["Statistics"],
            "Department of Applied Mathematics and Theoretical Physics, University of Cambridge":
                ["Mathematics", "Physics"],
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(department_labels([text]), expected)

    def test_department_after_other_text(self):
        for text in ("2 Department of Statistics, University of Oxford",  # numbered, as in bioRxiv XML
                     "Wellcome Centre for Human Genetics and Department of Statistics, University of Oxford"):
            with self.subTest(text):
                self.assertEqual(department_labels([text]), ["Statistics"])

    def test_other_departments_do_not_match(self):
        self.assertEqual(department_labels(["Department of Genetics, Harvard Medical School"]), [])

    def test_explicit_units_need_no_department_wording(self):
        self.assertEqual(department_labels([], ["Computer Science"]), ["Computer Science"])


class AffiliationLookupTests(unittest.TestCase):
    def test_jats_reads_only_article_metadata(self):
        self.assertEqual(jats_affiliations(XML), (
            ["University of Cambridge , UK", "Statistics , Massachusetts Institute of Technology , USA"],
            ["Statistics"],
        ))

    def test_full_affiliations_plus_corresponding_author(self):
        with patch("biorxiv_digest.http_bytes", return_value=XML) as fetch:
            self.assertEqual(affiliation_lookup(dict(PAPER)),
                             (["Cambridge", "MIT", "Princeton"], ["Statistics"], "full"))
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [PAPER["jatsxml"]])

    def test_falls_back_to_full_text_xml(self):
        with patch("biorxiv_digest.http_bytes", side_effect=[OSError("offline"), XML]) as fetch:
            self.assertEqual(affiliation_lookup(dict(PAPER))[2], "full")
        self.assertEqual(fetch.call_args.args[0], FULL_XML)

    def test_only_fetches_https_biorxiv_urls(self):
        for url in ("https://example.com/paper.xml", "http://www.biorxiv.org/paper.xml",
                    "https://biorxiv.org.example.com/paper.xml"):
            with self.subTest(url), patch("biorxiv_digest.http_bytes", return_value=XML) as fetch:
                affiliation_lookup(dict(PAPER, jatsxml=url))
            self.assertEqual([c.args[0] for c in fetch.call_args_list], [FULL_XML])

    def test_corresponding_author_fallback(self):
        with patch("biorxiv_digest.http_bytes", side_effect=OSError("offline")):
            self.assertEqual(affiliation_lookup(dict(PAPER)), (["Princeton"], [], "corresponding_only"))

    def test_malformed_xml_is_marked_unavailable(self):
        paper = dict(PAPER, author_corresponding_institution="Wellcome Sanger Institute")
        with patch("biorxiv_digest.http_bytes", return_value=b"<article><aff>"):
            self.assertEqual(affiliation_lookup(paper), ([], [], "unavailable"))

    def test_annotate_survives_a_failing_lookup(self):
        papers = [dict(PAPER)]
        with patch("biorxiv_digest.affiliation_lookup", side_effect=KeyError("boom")):
            annotate(papers)
        self.assertEqual([papers[0][k] for k in ("_uni", "_dept", "_aff_status")], [[], [], "unavailable"])


class AbstractTests(unittest.TestCase):
    def test_markup_becomes_plain_paragraphs(self):
        p = {"abstract": "<p>First   paragraph.</p><p>Second <i>one</i> &amp; more<br>Third line</p>"}
        self.assertEqual(abstract(p), "First paragraph.\n\nSecond one & more\n\nThird line")

    def test_missing_abstract(self):
        self.assertEqual(abstract({}), "Abstract unavailable in bioRxiv metadata.")


def render(new=(), revised=(), related=(), older=()):
    msg = digest_message(date(2026, 11, 17), date(2026, 11, 4), list(new), list(revised),
                         list(related), list(older), datetime(2026, 11, 17, 17, 5, tzinfo=LONDON), False)
    return (msg["Subject"], msg.get_body(preferencelist=("plain",)).get_content(),
            msg.get_body(preferencelist=("html",)).get_content())


class EmailTests(unittest.TestCase):
    def test_subject_counts_each_section(self):
        subject, plain, _ = render(new=[PAPER], revised=[PAPER], related=[PAPER], older=[PAPER])
        self.assertEqual(subject, "bioRxiv Bioinformatics — 2026-11-17 — 1 new, 1 revised, 1 related, 1 catch-up")
        for section in ("New submissions (1)", "Revisions (1)", "Late / previously missed papers (1)"):
            self.assertIn(section, plain)

    def test_empty_digest_says_so(self):
        subject, plain, html = render()
        self.assertEqual(subject, "bioRxiv Bioinformatics — 2026-11-17 — No new papers")
        self.assertIn("No new papers to email today.", plain)
        self.assertIn("No new papers to email today.", html)

    def test_matches_are_badged(self):
        p = dict(PAPER, _uni=["Cambridge", "MIT"], _dept=["Statistics"], _aff_status="full")
        _, plain, html = render(new=[p])
        self.assertIn("★ Matching universities: Cambridge, MIT", plain)
        self.assertIn("◆ Matching departments: Statistics", plain)
        for badge in ("★ Cambridge", "★ MIT", "◆ Statistics"):
            self.assertIn(badge, html)
        self.assertIn(article_link(PAPER), plain)
        self.assertIn(article_link(PAPER), html)

    def test_unchecked_affiliations_are_flagged(self):
        partial = dict(PAPER, _uni=["Princeton"], _dept=[], _aff_status="corresponding_only")
        missing = dict(PAPER, _uni=[], _dept=[], _aff_status="unavailable")
        _, plain, html = render(new=[partial, missing])
        self.assertIn("(Only corresponding-author affiliation could be checked.)", plain)
        self.assertIn("(? Full author affiliations could not be checked.)", plain)
        self.assertIn("Only corresponding-author affiliation checked", html)
        self.assertIn("Full author affiliations unavailable", html)

    def test_paper_metadata_is_escaped_in_html(self):
        p = dict(PAPER, title='<img src=x onerror="alert(1)"> & co', authors="<b>Eve</b>")
        _, _, html = render(new=[p])
        self.assertNotIn("<img", html)
        self.assertNotIn("<b>Eve", html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; co", html)


if __name__ == "__main__":
    unittest.main()
