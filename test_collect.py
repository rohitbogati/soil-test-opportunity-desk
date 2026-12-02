import json
import unittest
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import patch

import requests

import collect


class MonitoringRegressionTests(unittest.TestCase):
    def test_mpwt_stream_discards_large_images_and_screens_dated_consultancies(self):
        notice = (b'<div class="panelProject"><a href="/en/SingleProcurementDetail/4">\n'
                  b'<img class="img-fluid" src="data:image/png;base64,' + b"A" * 300000 + b'">\n'
                  b'</a><a href="/en/SingleProcurementDetail/4">Road design consultancy</a>\n'
                  b'<p>Timeline : 20/11/2026 - 09/12/2026</p></div>\n')
        chunks = (notice[index:index + 107] for index in range(0, len(notice), 107))
        html = b"".join(collect.mpwt_html_lines(chunks))
        self.assertNotIn(b"base64", html)
        url = "https://mpwt.gov.la/en/ongoing-procurement"
        source = {"id": "mpwt", "market": "LAO", "agency": "MPWT", "url": url}
        with patch("collect.get", return_value=(html, url)) as get:
            result, [record], note = collect.laos_mpwt_listing(source, date(2026, 12, 2))
            self.assertEqual(collect.laos_mpwt_listing(source, date(2026, 12, 10))[1], [])
        get.assert_called_with(url, strip_mpwt_images=True)
        self.assertEqual(result, "checked")
        self.assertIn("1 unique ministry procurement", note)
        self.assertEqual(record["status"], "UNVERIFIED LEAD")
        self.assertEqual(record["reportedDeadline"], "2026-12-09")
        with self.assertRaisesRegex(ValueError, "unexpected oversized HTML"):
            list(collect.mpwt_html_lines([b"<div>" + b"A" * 66000]))

    def test_aiib_project_watch_detects_new_procurement_document(self):
        url = "https://www.aiib.org/en/projects/details/2026/approved/a27.html"
        record = {"id": "a27", "title": "A27", "projectUrl": url}
        plan = b'<h2>Project Documents</h2><a href="/plan.xlsx">Procurement Plan (July 22, 2026)</a>'
        update = plan + (b'<a href="/reoi.pdf">Request for Expressions of Interest (December 2, 2026)</a>'
                         b'<a href="https://other.example/file.pdf">Contract Award Notice</a>')
        with patch("collect.get", side_effect=[(plan, url), (update, url), (b"Access refused", url)]):
            before = collect.watch_aiib_project(record)
            after = collect.watch_aiib_project(record)
            failure = collect.watch_aiib_project(record)
        self.assertEqual(len(before["documents"]), 1)
        self.assertEqual(len(after["documents"]), 2)
        self.assertIn("error", failure)
        old = {**record, "projectProcurementDocuments": before["documents"]}
        new = {**record, "projectProcurementDocuments": after["documents"]}
        [change] = collect.compare([old], [new])
        self.assertEqual(change["fields"][0]["field"], "projectProcurementDocuments")

    def test_kiambu_finds_specialist_scope_inside_county_eoi_pdf(self):
        page = b'''<section class="row"><section>OPEN</section><section>CGK/EOI/01</section>
        <section>Civil and structural consultancy services</section><section>09/12/2026 12:00 pm</section>
        <section><a href="/notice.pdf">Download</a></section></section>'''
        source = {"id": "kiambu", "agency": "County", "market": "KEN"}
        now = datetime(2026, 12, 1, tzinfo=UTC)
        for minute, expected_alert in (("00", False), ("30", True)):
            pages = [SimpleNamespace(extract_text=lambda: f"EOI Ref: CGK/EOI/01 Closing date: 9th December 2026 at 12:{minute} NOON"),
                     SimpleNamespace(extract_text=lambda: "Geotechnical investigation and hydrological and drainage study"),
                     SimpleNamespace(extract_text=lambda: "CR 12/CR13 for the lead firm and all partners")]
            with patch("collect.get", return_value=(b"%PDF", "https://example.test/notice.pdf")), \
                 patch("collect.PdfReader", return_value=SimpleNamespace(pages=pages)):
                status, [row], _ = collect.kiambu_listing(page, "https://example.test/list", source, now)
            self.assertEqual(status, "checked")
            self.assertEqual(row["status"], "UNVERIFIED LEAD")
            self.assertIn("Geotechnical", row["sectors"])
            self.assertIn("EOI p. 3", row["eligibilityEvidence"])
            self.assertEqual(bool(row.get("sourceAlert")), expected_alert)

    def test_pakistan_railways_uses_latest_listing_for_an_amended_package(self):
        first = '<tr><td><h4>Consultancy for construction supervision</h4><p>Pakistan Railways Package No. PR/ML-1/Cons-1</p>'
        def page(ticket, publication, deadline):
            return (f'<table>{first}<a href="TenderDetails.aspx?ID={ticket}">View Details</a></td>'
                    f'<td>{publication}</td><td>{deadline}</td></tr></table>').encode()
        url = "https://pakrail.gov.pk/tenders/index.aspx"
        source = {"id": "rail", "agency": "Pakistan Railways", "market": "PAK", "url": url}
        pages = [(page(100, "20 November, 2026", "17 January, 2027"), url),
                 (page(99, "16 October, 2026", "22 November, 2026"), url),
                 (page(98, "18 September, 2026", "21 October, 2026"), url),
                 (page(97, "20 June, 2026", "20 August, 2026"), url)]
        with patch("collect.get", side_effect=pages):
            outcome, [row], note = collect.pakistan_railways_listing(source, date(2026, 12, 1))
        self.assertEqual(outcome, "checked")
        self.assertIn("4 notices screened", note)
        self.assertEqual(row["reference"], "PR/ML-1/Cons-1")
        self.assertEqual(row["corroboratingDates"], ["2027-01-17"])
        self.assertTrue(row["_corroborationOnly"])

    def test_adb_challenge_is_counted_as_blocked(self):
        page = b'<html><script src="/_Incapsula_Resource?example"></script></html>'
        result, rows, _ = collect.html_listing(page, "https://example.test", {"method": "portal"})
        self.assertEqual((result, rows), ("blocked", []))

    def test_aiib_reads_public_catalogue_and_keeps_unverified_notice_separate(self):
        url = "https://www.aiib.org/list.html"
        catalog = "https://www.aiib.org/data/ppo-data-all.js?t=4"
        page = b'<script src="/data/ppo-data-all.js?t=4"></script>'
        data = b'''var ppoData = [
            {mb:"Viet Nam",pj:"Rural road project",tp:"Request for Expressions of Interest",id:"Nov 20, 2026",
             cd:"Dec 9,2026",dc:"/docs/roads.pdf",ds:"Detailed engineering design",},
            {mb:"Uzbekistan",pj:"Rural infrastructure",tp:"Request for Expressions of Interest",id:"Nov 20, 2026",
             cd:"Jan 9,2026",dc:"/docs/infrastructure.pdf",ds:"",},
            {mb:"Cambodia",pj:"Drinking water systems",tp:"Specific Procurement Notice",id:"Nov 20, 2026",
             cd:"Dec 9,2026",dc:"/docs/works.pdf",ds:"Construction works",},
        ];'''
        source = {"id": "aiib", "agency": "AIIB"}
        countries = {"VNM": "Vietnam", "UZB": "Uzbekistan", "KHM": "Cambodia"}
        with patch("collect.get", return_value=(data, catalog)) as get:
            status, [record], note, data_url = collect.aiib_listing(page, url, source, countries, date(2026, 12, 1))
        get.assert_called_once_with(catalog)
        self.assertEqual((status, data_url), ("checked", catalog))
        self.assertEqual(record["market"], "VNM")
        self.assertEqual(record["status"], "UNVERIFIED LEAD")
        self.assertEqual(record["reportedDeadline"], "2026-12-09")
        self.assertIn("1 with missing or inconsistent closing dates", note)
        with self.assertRaisesRegex(ValueError, "did not expose"):
            collect.aiib_listing(b"<html></html>", url, source, countries, date(2026, 12, 1))

    def test_curated_world_bank_notice_checks_indexed_deadline_even_without_discovery_candidate(self):
        record = {"apiNoticeId": "OP42", "additional": "https://example.test/api", "deadline": "2026-12-09T16:00:00+05:00",
                  "marker": "16:00 (Tashkent time) on 9 December 2026"}
        row = {"id": "OP42", "notice_status": "Published", "notice_text": record["marker"],
               "submission_deadline_date": "2026-12-08T00:00:00Z"}
        for date, should_alert in (("2026-12-08T00:00:00Z", True), ("2026-12-09T00:00:00Z", False)):
            payload = json.dumps({"procnotices": [{**row, "submission_deadline_date": date}]}).encode()
            with patch("collect.get", return_value=(payload, record["additional"])):
                digest, alert = collect.check_notice(record)
            self.assertTrue(digest)
            self.assertEqual(bool(alert), should_alert)

    def test_world_bank_open_requires_matching_package_text_and_local_deadline(self):
        now = datetime(2026, 11, 29, tzinfo=UTC)
        row = {"notice_status": "Published", "procurement_group": "CS", "procurement_method_code": "QCBS",
               "notice_type": "Request for Expression of Interest", "bid_description": "Bridge design services",
               "submission_deadline_date": "2026-12-02", "submission_deadline_time": "10:00"}
        text = ("Consulting Services – Firm Selection. Expression of interest should be delivered "
                "by Wednesday 2nd December 2026 at 1000hrs EAT.")
        closes, zone = collect.worldbank_deadline(row, "KEN", text)
        self.assertEqual(closes.isoformat(), "2026-12-02T10:00:00+03:00")
        self.assertIsNone(collect.worldbank_deadline(row, "KEN", text.replace(" EAT", "")))
        self.assertIsNone(collect.worldbank_deadline(row, "KEN", text + " Only local firms may apply."))
        self.assertIsNone(collect.worldbank_deadline({**row, "submission_deadline_time": "20:26"}, "KEN", text))
        notice = "https://example.test/official-notice"
        record = {"notice": notice, "publication": "2026-11-28", "status": "UNVERIFIED LEAD",
                  "evidenceDigest": collect.fingerprint(text), "_wbDeadline": [closes.isoformat(), zone]}
        index = {"notice": (record["publication"], notice), "noticeDigest": record["evidenceDigest"],
                 "deadline": (closes, zone), "matches": 1, "complete": True, "outcomes": [],
                 "url": "https://example.test/exact-index", "note": "One official match."}
        with patch("collect.watch_worldbank", return_value=index):
            self.assertEqual(collect.verify_worldbank_candidate(dict(record), index["url"], "Kenya", now)["status"], "OPEN")
            self.assertEqual(collect.verify_worldbank_candidate(dict(record), index["url"], "Kenya", closes)["status"], "UNVERIFIED LEAD")
        for change in ({"noticeDigest": "changed"}, {"matches": 2}, {"deadline": None}, {"complete": False}):
            with self.subTest(change=change), patch("collect.watch_worldbank", return_value={**index, **change}):
                rejected = collect.verify_worldbank_candidate(dict(record), index["url"], "Kenya", now)
                self.assertEqual(rejected["status"], "UNVERIFIED LEAD")
                self.assertNotIn("_wbDeadline", rejected)

    def test_live_bhutan_firm_notice_is_verified_and_loses_open_status_without_reconfirmation(self):
        now = datetime(2026, 11, 29, 7, 30, tzinfo=UTC)
        closing = datetime(2026, 12, 4, 9, 30)
        fields = {"tender status": "Live", "procurement type": "ICB", "association with foreign firm": "Yes",
                  "eligibility of consultant": "Registered consulting firms",
                  "publication date and time": "25-Nov-2026 10:30"}
        record = collect.bhutan_verified_open(fields, closing, "RFP 123", now)
        self.assertEqual(record["status"], "OPEN")
        self.assertEqual(record["deadline"], "2026-12-04T09:30+06:00")
        self.assertEqual(collect.carry_candidate(record, now)["status"], "UNVERIFIED LEAD")
        after_close = datetime(2026, 12, 4, 3, 30, tzinfo=UTC)
        self.assertEqual(collect.carry_candidate(record, after_close)["status"], "CLOSED")
        self.assertEqual(collect.bhutan_verified_open(fields, closing, "RFP 123", after_close), {})
        self.assertEqual(collect.bhutan_verified_open({**fields, "tender status": "Amendment/Corrigendum issued : 1"},
                                                     closing, "RFP 123", now), {})
        self.assertEqual(collect.bhutan_verified_open({**fields, "association with foreign firm": "No"},
                                                     closing, "RFP 123", now), {})

    def test_bhutan_service_search_follows_notice_and_excludes_domestic_only_firm(self):
        source = {"id": "bhutan", "market": "BTN", "agency": "Bhutan e-GP",
                  "url": "https://example.test/resources/common/AllTenders.jsp"}
        entry = b"""<tr><td>1</td><td>29336, RFP1</td><td>Services (SRFP)
        <a onclick="popupCenter('/resources/common/ViewNotice.jsp?id=29336&amp;h=', 'Tender Notice');">
        Design and cost estimation for a riverfront project</a></td>
        <td>Buyer</td><td>NCB, QCBS</td><td>04-Dec-2026 09:30</td></tr>
        <input id="totalPages" value="1">"""
        notice = b"""<table><tr><td>Procurement Category :</td><td>Services</td>
        <td>Procurement Type :</td><td>NCB</td></tr>
        <tr><td>RFP for selection of</td><td>Consulting firm</td></tr>
        <tr><td>Closing Date and Time :</td><td>04-Dec-2026 09:30</td></tr>
        <tr><td>Association with foreign firm :</td><td>No</td></tr></table>"""
        with patch("collect.get", side_effect=[(b'<table id="resultTable"></table>', source["url"]),
                                              (entry, source["url"]), (notice, source["url"])]) as fetch:
            status, records, note = collect.bhutan_listing(source, datetime(2026, 11, 29, tzinfo=UTC))
        self.assertEqual(status, "checked")
        self.assertEqual(records, [])
        self.assertIn("1 nationally restricted", note)
        self.assertEqual(fetch.call_args_list[1].kwargs["form"]["procNature"], "3")

    def test_ppra_restricted_notice_and_epads_share_federal_reference(self):
        source = {"id": "ppra", "market": "PAK", "agency": "PPRA", "url": "https://epms.ppra.gov.pk/"}
        page = b"""<table><tbody><tr class="cb-rt-main">
        <td data-label="Tender No">Post PQ Tender</td>
        <td data-label="Tender Details"><strong>Road design consultancy</strong><small class="badge">P123</small></td>
        <td data-label="Status">Published</td><td data-label="Advertised">Nov 27, 2026</td>
        <td data-label="Closing"><strong>Dec 09, 2026</strong><small>11:00 AM</small></td>
        <td data-label="Actions"><a href="/public/tenders/tender-details/TS000123E">Open</a></td></tr>
        <tr class="cb-rt-detail"><td>Tender Nature Local</td></tr></tbody></table>"""
        with patch("collect.get", return_value=(page, source["url"])):
            _, (record,), _ = collect.ppra_listing(source, datetime(2026, 11, 29).date())
        mirror = collect.pakistan_lead({**source, "id": "epads"}, record["title"], "https://example.test/P123",
                                      ["Roads"], "P123")
        self.assertEqual(record["id"], mirror["id"])
        self.assertIn("Local", record["scope"])
        self.assertIn("post-prequalification", record["scope"])
        self.assertEqual(record["status"], "UNVERIFIED LEAD")

    def test_epads_uses_full_titles_and_skips_expired_or_out_of_scope_rows(self):
        source = {"id": "sample", "market": "PAK", "agency": "EPADS",
                  "url": "https://www.epads.gov.pk/?type=3"}
        rows = [
            ("1", "Feasibility and Design of Drinking Water Supply", "Wednesday, December 9, 2026 11:00 AM"),
            ("2", "Consultancy for construction on State Life Plot, Lackie Road", "Wednesday, December 9, 2026 11:00 AM"),
            ("3", "Geotechnical investigations for a bridge", "Wednesday, November 18, 2026 11:00 AM"),
        ]
        table = "<table><thead><tr><th>Procurement Title</th><th>Procurement Status</th><th>Type/Procedure</th></tr></thead><tbody>"
        for reference, title, closing in rows:
            table += f"""<tr><td>{reference}</td><td><a href="/opportunities/federal/procurements/{reference}">
            <span title="{title}">Truncated title</span></a><span title="Buyer"></span>
            <span class="badge">P{reference}</span></td><td><div class="mb-0">Closing On: {closing}</div></td>
            <td><span class="badge">Consultancy Services</span></td><td>Detail</td></tr>"""
        with patch("collect.get", return_value=((table + "</tbody></table>").encode(), source["url"])):
            status, records, note = collect.epads_listing(source, datetime(2026, 11, 29).date())
        self.assertEqual(status, "checked")
        [record] = records
        self.assertEqual(record["title"], rows[0][1])
        self.assertEqual(record["reportedDeadline"], "2026-12-09")
        self.assertEqual(record["status"], "UNVERIFIED LEAD")
        self.assertIn("2 exclusions", note)

    def test_morning_brief_keeps_links_and_statuses_distinct(self):
        counts = {"attempted": 2, "registered": 2, "checked": 1, "failures": 1}
        sample = {"run": {"counts": counts, "finished": "2026-11-29T01:00:00+00:00"},
                  "countries": {"KEN": "Kenya"}, "changes": [],
                  "records": [{"id": "a", "market": "KEN", "title": "Road review [Block A]", "status": "OPEN",
                               "notice": "https://example.test/notice.pdf", "tor": "javascript:void(0)"},
                              {"id": "b", "market": "KEN", "title": "Next works package", "status": "UPCOMING PACKAGE"}]}
        brief = collect.morning_brief(sample)
        self.assertIn("06:45 Nepal time", brief)
        self.assertIn("Road review \\[Block A\\]", brief)
        self.assertIn("[Official notice](<https://example.test/notice.pdf>)", brief)
        self.assertNotIn("javascript:", brief)
        self.assertGreater(brief.index("Next works package"), brief.index("## Upcoming packages"))

    def test_exact_reference_check_finds_older_records_and_ignores_other_projects(self):
        import json

        package = {"market": "BTN", "projectId": "P181278", "reference": "ACCESS/DOST/CS-2", "funding": "World Bank"}
        url = "https://example.test/notices"
        official = {"id": "OP00001000", "project_id": "P181278", "project_ctry_name": "Bhutan",
                    "bid_reference_no": "ACCESS/DOST/CS-2", "notice_type": "Request for Expression of Interest",
                    "notice_status": "Published", "procurement_group": "CS", "submission_date": "2026-05-20T00:00:00Z"}
        unrelated = {**official, "id": "OP00002000", "project_id": "P181279", "notice_type": "Contract Award"}
        payload = json.dumps({"total": "2", "procnotices": [official, unrelated]}).encode()
        with patch("collect.get", return_value=(payload, url)) as fetch:
            result = collect.watch_worldbank(package, url, "Bhutan", "2026-11-29")
        self.assertEqual(fetch.call_args.args[1]["bid_reference_no"], package["reference"])
        self.assertEqual(result["notice"], ("2026-05-20", "https://projects.worldbank.org/en/projects-operations/procurement-detail/OP00001000"))
        self.assertEqual(result["outcomes"], [])
        self.assertTrue(result["note"].startswith("1 official notices"))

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
