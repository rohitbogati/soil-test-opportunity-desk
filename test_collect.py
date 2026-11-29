import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import requests

import collect


class MonitoringRegressionTests(unittest.TestCase):
    def test_bppa_follows_pagination_and_reads_firm_detail(self):
        source = {"id": "sample", "method": "bppa", "market": "BGD", "agency": "BPPA",
                  "url": "https://example.test/list"}
        first = b'<a href="/advertisement-services/details-1.html">Road supervision consultancy</a><a href="?page=1">Next</a>'
        second = b'<a href="/advertisement-services/details-2.html">Bridge supervision consultancy</a>'
        details = b"""<table>
            <tr><th>Title Of Service</th><th>:</th><td>Bridge supervision consultancy</td></tr>
            <tr><th>Expression of Interest for Selection of</th><th>:</th><td>Consulting Firm</td></tr>
            <tr><th>EOI Closing Date and Time</th><th>:</th><td>22/12/2026 02:00 PM</td></tr>
            <tr><th>EOI Ref. No.</th><th>:</th><td>C2</td></tr>
        </table>"""
        with patch("collect.get", side_effect=[(first, source["url"]), (b"<p>Notice unavailable</p>", source["url"]),
                                              (second, source["url"]), (details, source["url"])]):
            result, records, note = collect.bppa_listing(source, datetime(2026, 11, 29).date())
        self.assertEqual(result, "checked")
        self.assertIn("2 advertisements across 2 pages; 1 detail pages failed", note)
        self.assertEqual([(r["reference"], r["reportedDeadline"]) for r in records], [("C2", "2026-12-22")])

    def test_same_records_produce_no_changes(self):
        snapshot = [{"id": "example", "title": "Example", "status": "OPEN"}]
        self.assertEqual(collect.compare(snapshot, snapshot), [])

    def test_same_package_progresses_from_plan_to_eoi(self):
        plan = {"id": "example", "title": "Example", "status": "UPCOMING PACKAGE"}
        notice = {**plan, "status": "OPEN", "deadline": "2027-01-03T14:00:00+06:00"}
        [change] = collect.compare([plan], [notice])
        self.assertEqual(change["kind"], "Updated")
        self.assertEqual([field["field"] for field in change["fields"]], ["status", "deadline"])
        extension = {**notice, "deadline": "2027-01-04T14:00:00+06:00"}
        [change] = collect.compare([notice], [extension])
        self.assertEqual(change["fields"], [{"field": "deadline", "before": notice["deadline"],
                                             "after": extension["deadline"]}])

    def test_deadline_expires_at_buyer_time(self):
        notice = {"status": "OPEN", "deadline": "2026-12-02T10:00:00+03:00"}
        self.assertEqual(collect.active_status(notice, datetime(2026, 12, 2, 6, 59, tzinfo=UTC)), "OPEN")
        self.assertEqual(collect.active_status(notice, datetime(2026, 12, 2, 7, 0, tzinfo=UTC)), "CLOSED")

    def test_blocked_source_keeps_failure_distinct_from_zero_matches(self):
        source = {"id": "sample", "method": "listing", "url": "https://example.test"}
        response = requests.Response()
        response.status_code = 403
        with patch("collect.get", side_effect=requests.HTTPError(response=response)):
            result, records = collect.check((source, "KEN"), {}, datetime.now(UTC))
        self.assertEqual(result["result"], "blocked")
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
