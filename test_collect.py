import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import requests

import collect


class MonitoringRegressionTests(unittest.TestCase):
    def test_worldbank_outcome_requires_matching_country_project_reference_and_date(self):
        event = collect.worldbank_outcome({"procurement_group": "CS", "notice_status": "Published"},
                                          "KEN", "Contract Award", "OP00483932", "P180935",
                                          "KE-SDD-547911-CS-CQS", "2026-11-26")
        record = {"market": "KEN", "projectId": "P180935", "reference": "KE-SDD-547911-CS-CQS",
                  "publication": "2026-11-04", "status": "OPEN"}
        outcomes = {collect.package_key(event): event}
        archived = collect.apply_outcome(record, {}, outcomes)
        self.assertEqual(archived["status"], "AWARDED")
        self.assertEqual(archived["officialOutcome"], event)
        self.assertEqual(collect.apply_outcome(record, archived, {}), archived)
        self.assertEqual(collect.apply_outcome({**record, "projectId": "P180936"}, archived, outcomes)["status"], "OPEN")
        self.assertEqual(collect.apply_outcome({**record, "publication": "2026-11-27"}, archived, outcomes)["status"], "OPEN")

    def test_worldbank_extracts_notice_evidence_without_promoting_a_lead(self):
        document = """<p>The services include a drinking water feasibility study.</p>
        <p>Consultants may associate with other firms to enhance their qualifications.</p>
        <p>Expressions of interest must be submitted to the project office.</p>
        <a href="javascript:void(0)">Terms of reference</a>
        <a href="https://example.test/terms.pdf">Terms of reference</a>"""
        _, evidence = collect.worldbank_evidence(document, "OP00483617")
        self.assertIn("drinking water", evidence["scope"])
        self.assertIn("may associate", evidence["eligibilityEvidence"])
        self.assertIn("project office", evidence["submissionEvidence"])
        self.assertEqual(evidence["torCandidate"], "https://example.test/terms.pdf")
        lead = collect.lead({"id": "sample", "agency": "World Bank"}, "UZB", "Feasibility",
                            "https://example.test/notice", ["Drinking water"], **evidence)
        self.assertEqual(lead["status"], "UNVERIFIED LEAD")
        self.assertNotIn("tor", lead)

    def test_kenya_housing_keeps_conflicting_amendment_dates_on_one_package(self):
        source = {"id": "sample", "market": "KEN", "agency": "Housing department"}
        listing = """<div class="tender-item">
            <h4>Tender Advert – Road Design Consultancy</h4>
            <div class="tender-meta">Ref: KE-MOTI-573511-CS-QCBS Category: Consulting Services Deadline: 02 December 2026</div>
            <a href="/notice.pdf">View Details</a></div>
            <div class="tender-item">
            <h4>Terms of Reference – Road Design Consultancy</h4>
            <div class="tender-meta">Ref: KE-MOTI-573511-CS-QCBS Category: Consulting Services Deadline: 02 December 2026</div>
            <a href="/tor.pdf">View Details</a></div>
            <div class="tender-item">
            <h4>Addendum 1 – Road Design Consultancy</h4>
            <div class="tender-meta">Ref: KE-MOTI-573511-CS-QCBS Deadline: 09 December 2026</div>
            <a href="/addendum.pdf">View Details</a></div>"""
        status, records, _ = collect.kenya_housing_listing(
            listing, "https://example.test/tenders", source, datetime(2026, 11, 29).date())
        self.assertEqual(status, "checked")
        [record] = records
        self.assertEqual(record["notice"], "https://example.test/notice.pdf")
        self.assertEqual(record["corroboratingDates"], ["2026-12-02", "2026-12-09"])
        self.assertEqual(record["amendmentCandidates"], [("https://example.test/addendum.pdf", "2026-12-09")])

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
