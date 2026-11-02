"""Offline unit tests. Run: python -m unittest test_affiliations.py"""
import unittest
from unittest.mock import patch
from biorxiv_digest import (
    institution_matches, xml_affiliations, check_affiliations,
    make_message, paper_url,
)

PAPER = {
    "doi": "10.1101/2026.10.29.123456", "version": "2",
    "title": "A test of multi-university affiliation matching",
    "authors": "Alice A, Bob B", "category": "bioinformatics",
    "date": "2026-11-01", "author_corresponding_institution": "Princeton University",
}

XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<article xmlns="https://jats.nlm.nih.gov">
 <front><article-meta>
  <contrib-group>
   <contrib contrib-type="author"><name><surname>A</surname></name><xref ref-type="aff" rid="aff1"/></contrib>
   <contrib contrib-type="author"><name><surname>B</surname></name><xref ref-type="aff" rid="aff2"/></contrib>
  </contrib-group>
  <aff id="aff1"><institution>University of Cambridge</institution>, UK</aff>
  <aff id="aff2"><institution>Massachusetts Institute of Technology</institution>, USA</aff>
 </article-meta></front>
 <body><p>Yale University was cited but was not an author affiliation.</p></body>
 <back><ref-list><ref><mixed-citation>Harvard Medical School citation</mixed-citation></ref></ref-list></back>
</article>'''


class AffiliationTests(unittest.TestCase):
    def test_exact_university_matches(self):
        self.assertEqual(institution_matches([
            'University of Cambridge', 'University of Oxford', 'Harvard Medical School',
            'Massachusetts Institute of Technology', 'Yale University',
            'Princeton University', 'Stanford School of Medicine',
            'California Institute of Technology',
        ]), ['Cambridge', 'Oxford', 'Harvard', 'MIT', 'Yale', 'Princeton', 'Stanford', 'Caltech'])

    def test_city_names_do_not_match(self):
        self.assertEqual(institution_matches([
            'Research Centre, Cambridge, Massachusetts', 'Oxford, England',
            'Stanford, California', 'Princeton, NJ', 'Harvard Square, Boston',
        ]), [])

    def test_jats_excludes_body(self):
        self.assertEqual(xml_affiliations(XML), [
            'University of Cambridge , UK', 'Massachusetts Institute of Technology , USA',
        ])

    def test_jats_plus_corresponding(self):
        with patch('biorxiv_digest.fetch_jats', return_value=XML):
            names, level = check_affiliations(dict(PAPER))
        self.assertEqual(names, ['Cambridge', 'MIT', 'Princeton'])
        self.assertEqual(level, 'full')

    def test_corresponding_fallback(self):
        with patch('biorxiv_digest.fetch_jats', side_effect=OSError('offline')):
            names, level = check_affiliations(dict(PAPER))
        self.assertEqual(names, ['Princeton'])
        self.assertEqual(level, 'corresponding_only')

    def test_email_marks_papers(self):
        p = dict(PAPER)
        p.update(_affiliations=['Cambridge', 'MIT'], _affiliation_check='full')
        m = make_message('2026-11-01','2026-11-01',[p],[],[])
        plain = m.get_body(preferencelist=('plain',)).get_content()
        html = m.get_body(preferencelist=('html',)).get_content()
        self.assertIn('★ [Cambridge, MIT]', plain)
        self.assertIn('background-color:#fff0af', html)
        self.assertIn(paper_url(p), html)

    def test_missing_data_marked_as_uncertain(self):
        p = dict(PAPER)
        p.update(_affiliations=[], _affiliation_check='unavailable')
        plain = make_message('2026-11-01','2026-11-01',[p],[],[]).get_body(preferencelist=('plain',)).get_content()
        self.assertIn('not a verified non-match', plain)


if __name__ == '__main__':
    unittest.main()
