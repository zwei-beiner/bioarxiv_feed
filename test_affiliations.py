"""Offline tests for affiliation highlighting and email rendering.

Run every test with: python -m unittest
"""
from contextlib import redirect_stdout
from datetime import date, datetime
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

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
CROSSREF_URL = "https://api.crossref.org/works/10.1101/2026.10.29.123456"
CROSSREF = json.dumps({"message": {"author": [
    {"family": "A", "affiliation": [{"name": "University of Cambridge"}]},
    {"family": "B", "affiliation": [{"name": "Department of Statistics, Massachusetts Institute of Technology"}]},
]}}).encode()
NO_AFFILIATIONS = json.dumps({"message": {"author": [{"family": "A"}, {"family": "B", "affiliation": []}]}}).encode()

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
    def test_each_institution_name_matches(self):
        self.assertEqual(institution_labels([
            "University of Cambridge", "University of Oxford", "Harvard Medical School",
            "Massachusetts Institute of Technology", "Yale University",
            "Princeton University", "Stanford School of Medicine",
            "California Institute of Technology", "Broad Institute of MIT and Harvard",
            "Kempner Institute for the Study of Natural and Artificial Intelligence", "ETH Zurich",
            "European Molecular Biology Laboratory", "Max Planck Institute of Biochemistry",
            "Weizmann Institute of Science", "Wellcome Sanger Institute", "MRC Laboratory of Molecular Biology",
            "The Francis Crick Institute", "Google DeepMind", "Isomorphic Labs, London, United Kingdom",
        ]), ["Cambridge", "Oxford", "Harvard", "MIT", "Yale", "Princeton", "Stanford", "Caltech",
             "Broad Institute", "Kempner Institute", "ETH Zurich", "EMBL", "Max Planck", "Weizmann Institute",
             "Sanger Institute", "MRC LMB", "Francis Crick Institute", "DeepMind", "Isomorphic Labs"])

    def test_spelling_variants(self):
        cases = {
            "Wellcome Trust Sanger Institute, Hinxton, UK": "Sanger Institute",
            "Neurobiology Division, Medical Research Council (MRC) Laboratory of Molecular Biology": "MRC LMB",
            "MRC Laboratory of Molecular Biology, Francis Crick Avenue, Cambridge CB2 0QH, UK": "MRC LMB",
            "MRC-LMB, Cambridge, UK": "MRC LMB",
            "Google DeepMind, London, UK": "DeepMind",
            "Swiss Federal Institute of Technology (ETH) Zurich, Zurich, Switzerland": "ETH Zurich",
            "Department of Biology, Swiss Federal Institute of Technology, Zürich, Switzerland": "ETH Zurich",
            "Future Health Technologies, Singapore-ETH Centre, Singapore": "ETH Zurich",
            "Institute for Neuroscience, ETH D-HEST, Zurich, Switzerland": "ETH Zurich",
            "Institute of Biochemistry, ETH (Eidgenössische Technische Hochschule) Zürich": "ETH Zurich",
            "European Bioinformatics Institute (EMBL-EBI), Wellcome Genome Campus, Hinxton, UK": "EMBL",
            "Max-Planck-Zentrum für Physik und Medizin, Erlangen, Germany": "Max Planck",
        }
        for text, label in cases.items():
            with self.subTest(text):
                self.assertEqual(institution_labels([text]), [label])

    def test_similar_names_do_not_match(self):
        for text in ("Swiss Federal Institute of Technology Lausanne (EPFL), Lausanne, Switzerland",
                     "Swiss Federal Institute of Technology Lausanne (EPFL) and University of Zurich",
                     "Swiss Federal Institute of Aquatic Science and Technology (Eawag), Dübendorf, Switzerland",
                     "Heinrich Heine University, Max-Planck-Straße 1, Düsseldorf, Germany",
                     "European Molecular Biology Organization (EMBO), Heidelberg, Germany",
                     "AstraZeneca, 1 Francis Crick Avenue, Cambridge Biomedical Campus, Cambridge, UK",
                     "Crick-GSK Biomedical LinkLabs, GSK, Gunnels Wood Road, Stevenage, UK",
                     "MRC Laboratory of Medical Sciences, London, UK",
                     "Laboratory of Molecular Biology, National Cancer Institute, Bethesda, MD, USA"):
            with self.subTest(text):
                self.assertEqual(institution_labels([text]), [])

    def test_place_names_alone_do_not_match(self):
        self.assertEqual(institution_labels([
            "Research Centre, Cambridge, Massachusetts", "Oxford, England",
            "Stanford, California", "Princeton, NJ", "Harvard Square, Boston",
            "Eli and Edythe Broad Center of Regeneration Medicine, UCSF",
        ]), [])

    def test_mit_acronym_must_be_upper_case(self):
        self.assertEqual(institution_labels(["Koch Institute, MIT, Cambridge, MA"]), ["MIT"])
        self.assertEqual(institution_labels(["Institut für Biologie, Gruppe mit Schwerpunkt Genomik"]), [])

    def test_broad_institute_name_alone_is_not_mit(self):
        for text in ("Broad Institute of MIT and Harvard, Cambridge, MA, USA",
                     "Stanley Center for Psychiatric Research, Broad Institute of Harvard and MIT"):
            with self.subTest(text):
                self.assertEqual(institution_labels([text]), ["Broad Institute"])
        self.assertEqual(institution_labels(["Broad Institute of MIT and Harvard", "Department of Biology, MIT"]),
                         ["MIT", "Broad Institute"])

    def test_kempner_institute_comes_with_harvard(self):
        self.assertEqual(institution_labels([
            "Kempner Institute for the Study of Natural and Artificial Intelligence, Harvard University, Cambridge, MA"]),
            ["Harvard", "Kempner Institute"])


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

    def lookup(self, paper=PAPER, crossref=CROSSREF, xml=XML):
        """affiliation_lookup with Crossref and bioRxiv faked; a response may be an exception to raise."""
        self.fetched = []

        def fetch(url, **_):
            self.fetched.append(url)
            response = crossref if url.startswith("https://api.crossref.org/") else xml
            if isinstance(response, Exception):
                raise response
            return response
        with patch("biorxiv_digest.http_bytes", fetch):
            return affiliation_lookup(dict(paper))

    def test_crossref_affiliations_plus_corresponding_author(self):
        self.assertEqual(self.lookup(), (["Cambridge", "MIT", "Princeton"], ["Statistics"], "full"))
        self.assertEqual(self.fetched, [CROSSREF_URL])

    def test_biorxiv_xml_when_crossref_has_nothing(self):
        for crossref in (NO_AFFILIATIONS, HTTPError(CROSSREF_URL, 404, "not found", {}, None), b"<html>busy</html>"):
            with self.subTest(crossref=crossref):
                self.assertEqual(self.lookup(crossref=crossref),
                                 (["Cambridge", "MIT", "Princeton"], ["Statistics"], "full"))
                self.assertEqual(self.fetched, [CROSSREF_URL, PAPER["jatsxml"]])

    def test_only_fetches_https_biorxiv_xml(self):
        for url in ("https://example.com/paper.xml", "http://www.biorxiv.org/paper.xml",
                    "https://biorxiv.org.example.com/paper.xml"):
            with self.subTest(url):
                self.lookup(dict(PAPER, jatsxml=url), crossref=NO_AFFILIATIONS)
                self.assertEqual(self.fetched, [CROSSREF_URL])

    def test_corresponding_author_fallback(self):
        self.assertEqual(self.lookup(crossref=OSError("offline"), xml=OSError("offline")),
                         (["Princeton"], [], "corresponding_only"))

    def test_malformed_responses_are_marked_unavailable(self):
        paper = dict(PAPER, author_corresponding_institution="Karolinska Institutet")
        self.assertEqual(self.lookup(paper, crossref=b'{"message": []}', xml=b"<article><aff>"),
                         ([], [], "unavailable"))


class AnnotateTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("biorxiv_digest.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_lookups_are_paced(self):
        with patch("biorxiv_digest.affiliation_lookup", return_value=([], [], "unavailable")):
            annotate([dict(PAPER), dict(PAPER)])
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(0.2,), (0.2,)])

    def test_survives_a_failing_lookup(self):
        papers = [dict(PAPER)]
        with patch("biorxiv_digest.affiliation_lookup", side_effect=KeyError("boom")):
            annotate(papers)
        self.assertEqual([papers[0][k] for k in ("_uni", "_dept", "_aff_status")], [[], [], "unavailable"])

    def test_only_corresponding_author_checked_after_time_budget(self):
        papers = [dict(PAPER), dict(PAPER)]
        with patch("biorxiv_digest.LOOKUP_BUDGET_SECONDS", 0), patch("biorxiv_digest.http_bytes") as fetch, \
                redirect_stdout(io.StringIO()) as out:
            annotate(papers)
        fetch.assert_not_called()
        self.assertEqual([p["_aff_status"] for p in papers], ["corresponding_only"] * 2)
        self.assertIn("2 paper(s) were checked against the corresponding author only", out.getvalue())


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
        self.assertEqual(subject, "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — "
                                  "0 flagged, 1 new, 1 revised, 1 related, 1 catch-up")
        for section in ("New submissions (1)", "Revisions (1)", "Late / previously missed papers (1)"):
            self.assertIn(section, plain)

    def test_flagged_papers_get_their_own_first_section(self):
        star = dict(PAPER, title="Starred paper", _uni=["Oxford"], _dept=[], _aff_status="full")
        diamond = dict(PAPER, title="Diamond paper", _uni=[], _dept=["Physics"], _aff_status="full")
        other = dict(PAPER, title="Unflagged paper", _uni=[], _dept=[], _aff_status="full")
        subject, plain, html = render(new=[star, other], older=[diamond])
        self.assertEqual(subject, "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — "
                                  "2 flagged, 1 new, 0 revised, 0 related, 0 catch-up")
        flagged_at = plain.index("Flagged: matching institution or department (2)")
        new_at = plain.index("New submissions (1)")
        for title in ("Starred paper", "Diamond paper"):
            self.assertEqual(plain.count(title), 1)
            self.assertTrue(flagged_at < plain.index(title) < new_at)
        self.assertGreater(plain.index("Unflagged paper"), new_at)
        self.assertLess(html.index("Flagged: matching institution or department (2)"), html.index("New submissions (1)"))

    def test_empty_digest_says_so(self):
        subject, plain, html = render()
        self.assertEqual(subject, "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — No new papers")
        self.assertIn("No new papers to email today.", plain)
        self.assertIn("No new papers to email today.", html)

    def test_matches_are_badged(self):
        p = dict(PAPER, _uni=["Cambridge", "MIT"], _dept=["Statistics"], _aff_status="full")
        _, plain, html = render(new=[p])
        self.assertIn("★ Matching institutions: Cambridge, MIT", plain)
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

    def test_each_paper_is_labelled_with_its_category(self):
        biophysics = dict(PAPER, title="Membrane tension", category="biophysics")
        related = dict(PAPER, title="Chromatin loops", category="systems biology")
        _, plain, html = render(new=[PAPER, biophysics], related=[related])
        for label, title in (("Bioinformatics", PAPER["title"]), ("Biophysics", "Membrane tension"),
                             ("Systems Biology", "Chromatin loops")):
            with self.subTest(label):
                self.assertIn(f"[{label}] {title}", plain)
                self.assertIn(f">{label}</span><a href=", html)
        self.assertNotIn("| bioinformatics", plain)

    def test_paper_metadata_is_escaped_in_html(self):
        p = dict(PAPER, title='<img src=x onerror="alert(1)"> & co', authors="<b>Eve</b>")
        _, _, html = render(new=[p])
        self.assertNotIn("<img", html)
        self.assertNotIn("<b>Eve", html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; co", html)


if __name__ == "__main__":
    unittest.main()
