"""Offline tests for affiliation highlighting and email rendering.

Run every test with: python -m unittest
"""
from contextlib import redirect_stdout
from datetime import date, datetime
from html import escape
import importlib.util
import io
import json
import re
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from biorxiv_digest import (
    LONDON, abstract, affiliation_lookup, annotate, article_link,
    department_labels, digest_messages, institution_labels, jats_affiliations, pdf_front_matter,
)

HAVE_PYPDF = importlib.util.find_spec("pypdf") is not None


def tiny_pdf(*lines):
    """A one-page PDF with these lines of text, as a word processor might save it."""
    text = "BT /F1 11 Tf 72 720 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> "
               "/Contents 5 0 R >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(text)} >>\nstream\n{text}\nendstream"]
    pdf, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(pdf)
    pdf += (f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
            + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n")
    return pdf.encode("latin-1")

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

ARXIV_PAPER = {
    "server": "arXiv", "arxiv_id": "2611.27058", "doi": "10.48550/arXiv.2611.27058", "version": "1",
    "title": "Structural agreement indicates docking accuracy", "authors": "J. H. Broster, C. M. Deane",
    "category": "cs.LG", "categories": ["cs.LG", "q-bio.BM"], "date": "2026-11-17", "submitted": "2026-11-16",
    "abstract": "Docking tools predict protein-ligand structures.\nWe show p < 0.05 where x<y.",
}
ARXIV_HTML_URL = "https://arxiv.org/html/2611.27058v1"
# The start of an arXiv HTML paper, as LaTeXML writes it.
ARXIV_HTML = b"""<!DOCTYPE html><html><body><article class="ltx_document">
<h1 class="ltx_title ltx_title_document">Structural agreement indicates docking accuracy</h1>
<div class="ltx_authors">
 <span class="ltx_creator ltx_role_author"><span class="ltx_personname">J. Henry Broster<br class="ltx_break"/>
  Department of Statistics, University of Oxford</span></span>
 <span class="ltx_creator ltx_role_author"><span class="ltx_personname">Ada Lovelace</span><span
  class="ltx_contact ltx_role_affiliation">Google DeepMind</span></span>
</div>
<div class="ltx_abstract"><p>We beat a method from Stanford University.</p></div>
<section class="ltx_section"><p>Harvard Medical School data were used.</p></section>
</article></body></html>"""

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
            "Microsoft Research AI for Science", "Arc Institute, Palo Alto, CA",
            "Institute for Protein Design, University of Washington, Seattle, WA",
            "Center for Computational Biology, Flatiron Institute, New York, NY",
        ]), ["Cambridge", "Oxford", "Harvard", "MIT", "Yale", "Princeton", "Stanford", "Caltech",
             "Broad Institute", "Kempner Institute", "ETH Zurich", "EMBL", "Max Planck", "Weizmann Institute",
             "Sanger Institute", "MRC LMB", "Francis Crick Institute", "DeepMind", "Isomorphic Labs",
             "Microsoft Research", "Arc Institute", "Institute for Protein Design", "Flatiron Institute"])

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
                     "Laboratory of Molecular Biology, National Cancer Institute, Bethesda, MD, USA",
                     "ARC Centre of Excellence in Synthetic Biology, Macquarie University, Sydney, Australia",
                     "Microsoft Corporation, Redmond, WA, USA",
                     "Flatiron Health, New York, NY, USA"):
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
            {"authors": [("A", ["University of Cambridge, UK"]),
                         ("B", ["Statistics, Massachusetts Institute of Technology, USA"])]},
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
            *result, self.byline = affiliation_lookup(dict(paper))
        return tuple(result)

    def test_crossref_affiliations_plus_corresponding_author(self):
        self.assertEqual(self.lookup(), (["Cambridge", "MIT", "Princeton"], ["Statistics"], "full"))
        self.assertEqual(self.fetched, [CROSSREF_URL])
        self.assertEqual(self.byline, {"authors": [
            ("A", ["University of Cambridge"]), ("B", ["Department of Statistics, Massachusetts Institute of Technology"])]})

    def test_jats_with_one_affiliation_and_no_links_gives_it_to_everyone(self):
        xml = XML.replace(b'<xref ref-type="aff" rid="aff1"/>', b"").replace(b'<xref ref-type="aff" rid="aff2"/>', b"")
        one = re.sub(rb"<aff id=\"aff2\">.*?</aff>", b"", xml, flags=re.S)
        self.assertEqual(jats_affiliations(one)[2], {"authors": [("A", ["University of Cambridge, UK"]),
                                                                  ("B", ["University of Cambridge, UK"])]})
        self.assertEqual(jats_affiliations(xml)[2], {"lines": ["University of Cambridge, UK",
                                                               "Statistics, Massachusetts Institute of Technology, USA"]})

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
        # Crossref answered and has none; bioRxiv refused (as its website now does every automated request).
        forbidden = HTTPError(PAPER["jatsxml"], 403, "Forbidden", {}, None)
        self.addCleanup(forbidden.close)
        self.assertEqual(self.lookup(crossref=NO_AFFILIATIONS, xml=forbidden),
                         (["Princeton"], [], "corresponding_only"))

    def test_unreachable_sources_mean_a_retry(self):
        # A later run may reach them, so the paper waits in the queue rather than going out half-checked.
        for crossref in (OSError("offline"), HTTPError(CROSSREF_URL, 404, "not found yet", {}, None)):
            with self.subTest(crossref=crossref):
                self.assertEqual(self.lookup(crossref=crossref, xml=OSError("offline")), (["Princeton"], [], "retry"))

    def test_malformed_responses_are_marked_unavailable(self):
        paper = dict(PAPER, author_corresponding_institution="Karolinska Institutet")
        self.assertEqual(self.lookup(paper, crossref=b'{"message": []}', xml=b"<article><aff>"),
                         ([], [], "unavailable"))


class ArxivAffiliationTests(unittest.TestCase):
    def lookup(self, html=ARXIV_HTML, pdf=b"not a PDF"):
        """affiliation_lookup for an arXiv paper with arxiv.org faked; a response may be an exception to raise."""
        self.fetched = []

        def fetch(url, **_):
            self.fetched.append(url)
            response = pdf if "/pdf/" in url else html
            if isinstance(response, Exception):
                raise response
            return response
        with patch("biorxiv_digest.http_bytes", fetch), patch("biorxiv_digest.time.sleep") as self.sleep:
            *result, self.byline = affiliation_lookup(dict(ARXIV_PAPER))
        return tuple(result)

    def test_reads_only_the_author_list_of_the_html_version(self):
        self.assertEqual(self.lookup(), (["Oxford", "DeepMind"], ["Statistics"], "full"))
        self.assertEqual(self.fetched, [ARXIV_HTML_URL])
        # Either way LaTeXML gives an author's affiliation: on lines after the name, or marked up as one.
        self.assertEqual(self.byline, {"authors": [("J. Henry Broster", ["Department of Statistics, University of Oxford"]),
                                                   ("Ada Lovelace", ["Google DeepMind"])]})

    def test_affiliations_left_to_an_unnamed_entry_arent_matched_to_authors(self):
        # As in arXiv 2612.11642: some authors without affiliations, theirs given to an unnamed entry.
        def creator(name, *affiliations):
            return (f'<span class="ltx_creator ltx_role_author"><span class="ltx_personname">{name}</span>'
                    '<span class="ltx_author_notes">' + "".join(
                        f'<span class="ltx_contact ltx_role_affiliation">{a}</span>' for a in affiliations)
                    + "</span></span>")
        page = ('<div class="ltx_authors">' + creator("Ada Lovelace", "Aignostics, Germany") + creator("Klaus Müller")
                + creator("", "Machine Learning Group, Technische Universität Berlin",
                          "Max-Planck Institute for Informatics")
                + creator("†{\\dagger} Corresponding author") + "</div>").encode()
        self.assertEqual(self.lookup(page)[0], ["Max Planck"])
        self.assertEqual(self.byline, {"lines": ["Aignostics, Germany", "Machine Learning Group, Technische Universität "
                                                 "Berlin", "Max-Planck Institute for Informatics"]})

    def test_byline_leaves_out_labels_notes_and_contact_details(self):
        # As in arXiv 2612.08387 and 2612.08616, December 2026.
        page = b"""<div class="ltx_authors"><span class="ltx_creator ltx_role_author"><span class="ltx_personname">Z. Liu
          <span class="ltx_note ltx_role_thanks"><sup class="ltx_note_mark">\xe2\x80\xa0</sup>thanks: Correspondence</span>
          </span><span class="ltx_author_notes"><span class="ltx_contact ltx_role_affiliation"><span
          class="ltx_contact_name">Affiliation: </span><span class="ltx_text">Texas Therapeutics Institute, Houston, TX,
          USA<sup class="ltx_sup">*</sup>Corresponding author: <span class="ltx_text">liu@uth.edu</span></span></span>
          <span class="ltx_contact ltx_role_email"><span class="ltx_contact_name">Email: </span>liu@uth.edu</span>
          </span></span></div>"""
        self.lookup(page)
        self.assertEqual(self.byline, {"authors": [("Z. Liu", ["Texas Therapeutics Institute, Houston, TX, USA"])]})

    def test_unclosed_markup_never_reaches_the_abstract_or_paper(self):
        unclosed = ARXIV_HTML.replace(b"Google DeepMind</span></span>", b"Google DeepMind")
        self.assertEqual(self.lookup(unclosed), (["Oxford", "DeepMind"], ["Statistics"], "full"))

    def test_author_list_without_affiliations_is_unavailable(self):
        names_only = b'<div class="ltx_authors">Ada Lovelace, Alan Turing. Correspondence to ada@example.com</div>'
        self.assertEqual(self.lookup(names_only), ([], [], "unavailable"))

    def test_paper_without_an_html_version_or_readable_pdf_is_unavailable(self):
        self.assertEqual(self.lookup(HTTPError(ARXIV_HTML_URL, 404, "not found", {}, None)), ([], [], "unavailable"))

    @unittest.skipUnless(HAVE_PYPDF, "reading PDFs needs pypdf")
    def test_paper_without_an_html_version_falls_back_to_its_pdf(self):
        # As for arXiv 2612.06250 on 4 December 2026, written in Word: no HTML version, affiliations in the PDF.
        pdf = tiny_pdf("A conservative scheme for the Nernst-Planck-Poisson equations", "Zakharov A.V.1,2",
                       "1Department of Mathematics, University of Oxford, UK", "2Kazan state medical university",
                       "Abstract. We compare with a method from Stanford University.")
        self.assertEqual(self.lookup(HTTPError(ARXIV_HTML_URL, 404, "not found", {}, None), pdf),
                         (["Oxford"], ["Mathematics"], "full"))
        self.assertEqual(self.fetched, [ARXIV_HTML_URL, "https://arxiv.org/pdf/2611.27058v1"])
        self.sleep.assert_called_once_with(15)  # arxiv.org asks for 15 seconds between requests
        # Which author is which isn't reliable in a PDF's text, so the affiliations are shown as printed.
        self.assertEqual(self.byline, {"lines": ["1 Department of Mathematics, University of Oxford, UK",
                                                 "2 Kazan state medical university"]})

    def test_without_pypdf_there_is_no_pdf_fallback(self):
        with patch.dict(sys.modules, {"pypdf": None}):
            self.assertEqual(self.lookup(HTTPError(ARXIV_HTML_URL, 404, "not found", {}, None)),
                             ([], [], "unavailable"))
        self.assertEqual(self.fetched, [ARXIV_HTML_URL])


class PdfFrontMatterTests(unittest.TestCase):
    def test_stops_at_the_abstract(self):
        text = ("A conservative scheme for the Nernst-Planck-Poisson \nequations \nZakharov A.V.1,2 \n"
                "1Kazan federal university, Kazan, Russia \n2 Kazan state medical university, Kazan, Russia \n \n"
                "Abstract. In this work a numerical electrodiffusion model has been created.")
        front = pdf_front_matter(text)
        self.assertIn("1 Kazan federal university, Kazan, Russia 2 Kazan state medical university", front)
        self.assertNotIn("electrodiffusion", front)

    def test_keeps_affiliation_footnotes_but_not_the_paper(self):
        text = ("Protein design with diffusion\nAda Lovelace 1 Alan Turing 2\nAbstract\n"
                "We use data from the Wellcome Sanger Institute.\n1 Introduction\nProteins fold.\n"
                "1Department of Statistics, University of Oxford, UK. 2Google DeepMind, London.\n")
        front = pdf_front_matter(text)
        self.assertEqual((institution_labels([front]), department_labels([front])),
                         (["Oxford", "DeepMind"], ["Statistics"]))

    def test_footnote_marks_dont_hide_the_word_after_them(self):
        front = pdf_front_matter("Title\nA. Author1\n1University of Cambridge, 2Department of Physics\nAbstract")
        self.assertEqual((institution_labels([front]), department_labels([front])), (["Cambridge"], ["Physics"]))


class AnnotateTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("biorxiv_digest.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_lookups_are_paced(self):
        with patch("biorxiv_digest.affiliation_lookup", return_value=([], [], "unavailable", None)):
            annotate([dict(PAPER), dict(PAPER), dict(ARXIV_PAPER)])
        # Crossref allows 5 requests a second; arxiv.org asks for 15 seconds between them.
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(0.2,), (0.2,), (15,)])

    def test_survives_a_failing_lookup(self):
        papers = [dict(PAPER)]
        with patch("biorxiv_digest.affiliation_lookup", side_effect=KeyError("boom")):
            annotate(papers)
        self.assertEqual([papers[0][k] for k in ("_uni", "_dept", "_aff_status")], [[], [], "unavailable"])

    def test_every_paper_is_looked_up_however_long_it_takes(self):
        # On 1 December 2026 a time limit left the last 20 of 154 papers, an Oxford one among
        # them, unchecked; 200 arXiv papers at 15 seconds each now just take 50 minutes.
        papers = [dict(PAPER) for _ in range(3)] + [dict(ARXIV_PAPER) for _ in range(200)]
        with patch("biorxiv_digest.affiliation_lookup", return_value=(["Oxford"], [], "full", None)) as lookup:
            annotate(papers)
        self.assertEqual(lookup.call_count, 203)
        self.assertTrue(all(p["_uni"] == ["Oxford"] for p in papers))
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 3 * 0.2 + 200 * 15)

    def test_only_corresponding_author_checked_after_the_run_deadline(self):
        papers = [dict(PAPER), dict(ARXIV_PAPER)]
        with patch("biorxiv_digest.http_bytes") as fetch, redirect_stdout(io.StringIO()) as out:
            annotate(papers, deadline=0)
        fetch.assert_not_called()
        self.sleep.assert_not_called()
        self.assertEqual([p["_aff_status"] for p in papers], ["retry", "retry"])
        self.assertIn("The run reached its 5-hour limit; 2 paper(s) weren't looked up, so they wait in the queue",
                      out.getvalue())


class AbstractTests(unittest.TestCase):
    def test_markup_becomes_plain_paragraphs(self):
        p = {"abstract": "<p>First   paragraph.</p><p>Second <i>one</i> &amp; more<br>Third line</p>"}
        self.assertEqual(abstract(p), "First paragraph.\n\nSecond one & more\n\nThird line")

    def test_missing_abstract(self):
        self.assertEqual(abstract({}), "Abstract unavailable in bioRxiv metadata.")
        self.assertEqual(abstract({"server": "arXiv"}), "Abstract unavailable in arXiv metadata.")

    def test_arxiv_abstracts_are_plain_text(self):
        self.assertEqual(abstract(ARXIV_PAPER),
                         "Docking tools predict protein-ligand structures.\n\nWe show p < 0.05 where x<y.")


def render(new=(), revised=(), related=(), older=(), arxiv=None, arxiv_error=None, queued=(), server="bioRxiv"):
    """The subject, plain text and HTML of one server's email."""
    messages = digest_messages(date(2026, 11, 17), date(2026, 11, 4), list(new), list(revised),
                               list(related), list(older), datetime(2026, 11, 17, 17, 5, tzinfo=LONDON), False,
                               arxiv=arxiv, arxiv_start=date(2026, 11, 11), arxiv_error=arxiv_error, queued=queued)
    msg = messages[("bioRxiv", "arXiv").index(server)]
    return (msg["Subject"], msg.get_body(preferencelist=("plain",)).get_content(),
            msg.get_body(preferencelist=("html",)).get_content())


class EmailTests(unittest.TestCase):
    def test_each_server_gets_its_own_email(self):
        papers = dict(new=[PAPER], revised=[PAPER], related=[PAPER], older=[PAPER],
                      arxiv={"new": [ARXIV_PAPER], "older": [ARXIV_PAPER]})
        subject, plain, _ = render(**papers)
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 0 flagged, 4 papers")
        # Three sections; each paper is tagged with its kind, the freshest kinds first.
        sections = ["Flagged: matching institution or department (0)", "AI methods: papers naming an AI method (0)",
                    "Other papers (4)", "[Bioinformatics · new]", "[Bioinformatics · revision]",
                    "[Bioinformatics · related]", "[Bioinformatics · late]"]
        self.assertEqual([plain.index(part) for part in sections], sorted(plain.index(part) for part in sections))
        self.assertIn("bioRxiv posting dates checked: 2026-11-04 to 2026-11-17", plain)
        self.assertNotIn("arXiv", plain.replace("arXiv-style", ""))
        subject, plain, _ = render(**papers, server="arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — 0 flagged, 2 papers")
        sections = ["Flagged: matching institution (0)", "Other papers (2)", "[arXiv cs.LG, q-bio.BM · new]",
                    "[arXiv cs.LG, q-bio.BM · late]"]
        self.assertEqual([plain.index(part) for part in sections], sorted(plain.index(part) for part in sections))
        self.assertIn("arXiv announcement dates checked: 2026-11-11 to 2026-11-17", plain)
        self.assertNotIn("bioRxiv", plain)

    def test_flagged_papers_get_their_own_first_section(self):
        star = dict(PAPER, title="Starred paper", _uni=["Oxford"], _dept=[], _aff_status="full")
        diamond = dict(PAPER, title="Diamond paper", _uni=[], _dept=["Physics"], _aff_status="full")
        other = dict(PAPER, title="Unflagged paper", _uni=[], _dept=[], _aff_status="full")
        subject, plain, html = render(new=[star, other], older=[diamond])
        self.assertEqual(subject, "bioRxiv — 2026-11-17 — 2 flagged, 3 papers")
        flagged_at = plain.index("Flagged: matching institution or department (2)")
        others_at = plain.index("Other papers (1)")
        for title in ("Starred paper", "Diamond paper"):
            self.assertEqual(plain.count(title), 1)
            self.assertTrue(flagged_at < plain.index(title) < others_at)
        self.assertIn("[Bioinformatics · late] Diamond paper", plain)  # still tagged with its kind
        self.assertGreater(plain.index("Unflagged paper"), others_at)
        self.assertLess(html.index("Flagged: matching institution or department (2)"), html.index("Other papers (1)"))

    def test_arxiv_papers_are_flagged_for_institutions_only(self):
        # Most arXiv authors work in the matched departments, so a department alone doesn't flag them.
        star = dict(ARXIV_PAPER, title="Starred arXiv paper", _uni=["DeepMind"], _dept=[], _aff_status="full")
        diamond = dict(ARXIV_PAPER, title="Diamond arXiv paper", _uni=[], _dept=["Statistics"], _aff_status="full")
        subject, plain, html = render(arxiv={"cross": [star, diamond]}, server="arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — 1 flagged, 2 papers")
        flagged_at = plain.index("Flagged: matching institution (1)")
        others_at = plain.index("Other papers (1)")
        self.assertTrue(flagged_at < plain.index("Starred arXiv paper") < others_at < plain.index("Diamond arXiv paper"))
        self.assertIn("◆ Statistics", html)
        self.assertIn("these don't flag arXiv papers", plain)

    def test_empty_digests_say_so(self):
        for server in ("bioRxiv", "arXiv"):
            with self.subTest(server):
                subject, plain, html = render(server=server)
                self.assertEqual(subject, f"{server} — 2026-11-17 — No new papers")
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
                self.assertIn(f"[{label} · {'related' if label == 'Systems Biology' else 'new'}] {title}", plain)
                self.assertIn(f">{label} · {'related' if label == 'Systems Biology' else 'new'}</span><a href=", html)
        self.assertNotIn("| bioinformatics", plain)

    def test_arxiv_papers_show_their_categories_and_link_to_arxiv(self):
        _, plain, html = render(arxiv={"cross": [ARXIV_PAPER]}, server="arXiv")
        self.assertIn(f"[arXiv cs.LG, q-bio.BM · cross-list] {ARXIV_PAPER['title']} (v1)", plain)
        self.assertIn(">arXiv cs.LG, q-bio.BM · cross-list</span><a href=", html)
        for body in (plain, html):
            self.assertIn("https://arxiv.org/abs/2611.27058v1", body)
        self.assertIn("We show p &lt; 0.05 where x&lt;y.", html)

    def test_ai_methods_are_badged(self):
        p = dict(PAPER, abstract="<p>We fine-tune a protein language model with deep learning.</p>")
        _, plain, html = render(new=[p, PAPER])
        self.assertIn("▲ AI methods: Language model, Machine learning", plain)
        self.assertIn("▲ 1 papers naming AI methods", plain)
        for badge in ("▲ Language model", "▲ Machine learning"):
            self.assertIn(badge, html)

    def test_ai_papers_get_their_own_section_after_flagged(self):
        method = "<p>We train a protein language model.</p>"
        flagged_ai = dict(PAPER, title="Flagged AI paper", abstract=method, _uni=["Oxford"], _dept=[], _aff_status="full")
        biorxiv_ai = dict(PAPER, title="bioRxiv AI paper", abstract=method)
        arxiv_ai = dict(ARXIV_PAPER, title="arXiv AI paper", abstract="A diffusion model for binder design.")
        papers = dict(new=[flagged_ai, biorxiv_ai, PAPER], arxiv={"cross": [arxiv_ai, ARXIV_PAPER]})
        _, plain, html = render(**papers)
        flagged_at = plain.index("Flagged: matching institution or department (1)")
        ai_at = plain.index("AI methods: papers naming an AI method (1)")
        others_at = plain.index("Other papers (1)")
        # A flagged paper stays in Flagged; each email has its own AI section, ahead of its other papers.
        self.assertTrue(flagged_at < plain.index("Flagged AI paper") < ai_at < plain.index("bioRxiv AI paper")
                        < others_at < plain.index(PAPER["title"]))
        for title in ("Flagged AI paper", "bioRxiv AI paper"):
            self.assertEqual(plain.count(title), 1)
        self.assertLess(html.index("AI methods: papers naming an AI method (1)"), html.index("Other papers (1)"))
        _, plain, _ = render(**papers, server="arXiv")
        self.assertTrue(plain.index("AI methods: papers naming an AI method (1)") < plain.index("arXiv AI paper")
                        < plain.index("Other papers (1)") < plain.index(ARXIV_PAPER["title"]))

    def test_failed_arxiv_check_is_announced(self):
        error = "RuntimeError: Couldn't retrieve https://oaipmh.arxiv.org/oai"
        subject, plain, html = render(new=[PAPER], arxiv_error=error, server="arXiv")
        self.assertEqual(subject, "arXiv — 2026-11-17 — check failed")
        self.assertIn(f"arXiv check FAILED ({error}); its papers will come after its next successful check.", plain)
        self.assertIn("arXiv check FAILED", html)
        self.assertNotIn("Other papers", plain)
        self.assertNotIn("No new papers", plain)
        self.assertEqual(render(new=[PAPER], arxiv_error=error)[0], "bioRxiv — 2026-11-17 — 0 flagged, 1 paper")

    def test_each_email_counts_its_own_queue_in_one_line(self):
        queued = [(PAPER, "affiliations"), (PAPER, "not_shown"), (PAPER, "link"), (ARXIV_PAPER, "affiliations")]
        _, plain, html = render(new=[PAPER], queued=queued)
        line = ("3 paper(s) wait in the queue to be checked again for a later email: 1 not on bioRxiv's website "
                "yet, 1 posted on bioRxiv less than 3 days ago, whose links couldn't be checked, 1 whose "
                "affiliations couldn't be looked up.")
        self.assertEqual((plain.count(line), html.count(escape(line))), (1, 1))
        _, plain, _ = render(new=[PAPER], queued=queued, server="arXiv")
        self.assertIn("1 paper(s) wait in the queue to be checked again for a later email: 1 whose affiliations "
                      "couldn't be looked up.", plain)

    def test_authors_get_numbered_affiliations_as_on_a_title_page(self):
        p = dict(PAPER, _aff_status="full", _byline={"authors": [
            ("Ada Lovelace", ["University of Oxford", "EMBL"]), ("Alan Turing", ["University of Oxford"]),
            ("Grace Hopper", [])]})
        _, plain, html = render(new=[p])
        self.assertIn("Ada Lovelace¹˒², Alan Turing¹, Grace Hopper | posted 2026-11-01\n"
                      "¹ University of Oxford\n² EMBL\n", plain)
        self.assertIn("Ada Lovelace<sup>1,2</sup>, Alan Turing<sup>1</sup>, Grace Hopper · 2026-11-01", html)
        self.assertIn("<sup>1</sup> University of Oxford<br><sup>2</sup> EMBL", html)

    def test_affiliations_not_matched_to_authors_are_listed_as_such(self):
        p = dict(ARXIV_PAPER, _aff_status="full", _byline={"lines": ["1 Kazan federal university", "2 <Kazan> state"]})
        _, plain, html = render(arxiv={"new": [p]}, server="arXiv")
        self.assertIn("J. H. Broster, C. M. Deane | posted 2026-11-17\nAffiliations, not matched to authors:\n"
                      "1 Kazan federal university\n2 <Kazan> state\n", plain)
        self.assertIn("Affiliations, not matched to authors:<br>1 Kazan federal university<br>2 &lt;Kazan&gt; state",
                      html)

    def test_without_full_affiliations_the_corresponding_authors_institution_is_shown(self):
        p = dict(PAPER, _uni=["Princeton"], _dept=[], _aff_status="corresponding_only")
        _, plain, html = render(new=[p])
        self.assertIn("Alice A, Bob B | posted 2026-11-01\nCorresponding author: Princeton University\n", plain)
        self.assertIn("Corresponding author: Princeton University", html)

    def test_paper_metadata_is_escaped_in_html(self):
        p = dict(PAPER, title='<img src=x onerror="alert(1)"> & co', authors="<b>Eve</b>")
        _, _, html = render(new=[p])
        self.assertNotIn("<img", html)
        self.assertNotIn("<b>Eve", html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; co", html)


if __name__ == "__main__":
    unittest.main()
