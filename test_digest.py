"""Offline tests for API paging, date windows, saved state, sending and the daily run.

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
from urllib.parse import urlparse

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
        patcher.start()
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


class RangeStartTests(unittest.TestCase):
    STATE = {"last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-01"}

    def test_weekday_rechecks_last_fourteen_days(self):
        self.assertEqual(bd.range_start(date(2026, 11, 17), self.STATE, False),
                         (date(2026, 11, 4), date(2026, 11, 1)))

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
        return bd.digest_message(date(2026, 11, 17), date(2026, 11, 4), [], [], [], [],
                                 datetime(2026, 11, 17, 17, 5, tzinfo=bd.LONDON), False)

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


class DailyRunTests(unittest.TestCase):
    """main() end to end, with bioRxiv, SMTP, the clock and state.json faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_path = Path(tmp.name) / "state.json"
        self.state_path.write_text(json.dumps({
            "delivered": {bd.version_id(SEEN): "2026-11-10"},
            "last_successful_date": "2026-11-16", "monitoring_start_date": "2026-11-02"}))
        self.get_candidates = MagicMock(return_value=({}, {}))
        self.send = MagicMock()
        self.lookup = MagicMock(return_value=([], [], "unavailable"))
        for target, name, fake in ((bd, "STATE_PATH", self.state_path), (bd, "get_candidates", self.get_candidates),
                                   (bd, "send", self.send), (bd, "affiliation_lookup", self.lookup),
                                   (bd.time, "sleep", MagicMock())):
            patcher = patch.object(target, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def offer(self, primary=(), related=()):
        self.get_candidates.return_value = ({bd.version_id(p): p for p in primary},
                                            {bd.version_id(p): p for p in related})

    def run_digest(self, *argv, now=(2026, 11, 17, 17, 5)):
        with patch.object(bd, "datetime", frozen_at(*now)), redirect_stdout(io.StringIO()) as out:
            bd.main(list(argv))
        return out.getvalue()

    def sent(self):
        self.send.assert_called_once()
        msg = self.send.call_args.args[0]
        return msg["Subject"], msg.get_body(preferencelist=("plain",)).get_content()

    def state(self):
        return json.loads(self.state_path.read_text())

    def test_emails_unseen_versions_once_and_records_them(self):
        primary = [paper(1), paper(2, version=2), paper(3, posted="2026-11-15")]
        related = [paper(4, category="genomics"), paper(5, category="genetics", posted="2026-11-16")]
        self.offer(primary + [SEEN], related)
        self.run_digest()
        self.get_candidates.assert_called_once_with(date(2026, 11, 4), date(2026, 11, 17), full_history=False)
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — "
                                  "0 flagged, 1 new, 1 revised, 1 related, 2 catch-up")
        self.assertNotIn(SEEN["title"], body)
        state = self.state()
        self.assertEqual(state["delivered"], {bd.version_id(SEEN): "2026-11-10",
                                              **{bd.version_id(p): p["date"] for p in primary + related}})
        self.assertEqual(state["last_successful_date"], "2026-11-17")
        self.assertEqual(state["monitoring_start_date"], "2026-11-02")
        self.assertEqual(state["last_check_uk"], "2026-11-17T17:05:00+00:00")

    def test_nothing_new_still_sends_a_no_new_papers_email(self):
        self.offer([SEEN])
        self.run_digest()
        self.assertEqual(self.sent()[0], "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — No new papers")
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

    def test_sunday_rescans_monitored_history_in_weekly_windows(self):
        self.run_digest(now=(2026, 11, 22, 17, 5))
        self.get_candidates.assert_called_once_with(date(2026, 11, 2), date(2026, 11, 22), full_history=True)

    def test_backfill_start_extends_monitoring(self):
        self.run_digest("--start", "2026-10-20")
        self.get_candidates.assert_called_once_with(date(2026, 10, 20), date(2026, 11, 17), full_history=False)
        self.assertEqual(self.state()["monitoring_start_date"], "2026-10-20")

    def test_affiliation_matches_reach_the_email(self):
        self.offer([paper(1)])
        self.lookup.return_value = (["Oxford"], ["Statistics"], "full")
        self.run_digest()
        subject, body = self.sent()
        self.assertEqual(subject, "bioRxiv Bioinformatics & Biophysics — 2026-11-17 — "
                                  "1 flagged, 0 new, 0 revised, 0 related, 0 catch-up")
        self.assertIn("★ Matching institutions: Oxford", body)
        self.assertIn("◆ Matching departments: Statistics", body)


if __name__ == "__main__":
    unittest.main()
