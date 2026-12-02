"""Check public sources and preserve the distinction between leads and reviewed notices."""

import argparse
import csv
import hashlib
import io
import json
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit
from xml.etree import ElementTree

import json5
import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PyPdfError


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "site" / "data"
ZONE_NAMES = {"LAO": "Lao People's Democratic Republic", "VNM": "Viet Nam"}
BHUTAN_TIME = timezone(timedelta(hours=6))
WORLDBANK_NOTICE_TIME = {
    "KHM": ("Cambodia time", r"cambodia(?:n)? (?:local )?time|phnom penh time", 420),
    "KEN": ("East Africa Time", r"east africa(?:n)? time|\beat\b", 180),
    "LKA": ("Sri Lanka time", r"sri lanka(?:n)? (?:local )?time|colombo time", 330),
    "PAK": ("Pakistan Standard Time", r"pakistan (?:standard|local) time|islamabad time", 300),
    "PHL": ("Manila time", r"manila (?:local )?time|philippine standard time", 480),
    "UZB": ("Tashkent time", r"tashkent (?:local )?time", 300),
    "VNM": ("Viet Nam time", r"viet ?nam (?:local )?time|hanoi time", 420),
}
MAX_BYTES = 8 * 1024 * 1024
SECTORS = {
    "Roads": r"\b(roads?|highways?|pavements?|motorways?|transport corridors?)\b|jalan|đường bộ|дорожн|автодорог|сড়ক|도로",
    "Bridges": r"\bbridges?\b|jembatan|cầu đường|мост|сেতু",
    "Drinking water": r"water supply|drinking water|potable water|water treatment|groundwater|\bwash\b|air minum|cấp nước|водоснабж|পানি সরবরাহ",
    "Geotechnical": r"geotech|boreholes?|geophys|slope stabil|soil investigation|investigasi tanah|địa kỹ thuật|геотех",
    "Irrigation": r"irrigation|irigasi|tưới tiêu|орошен",
    "Water resources": r"water resources|water resource|hydrolog|riverfront|river training|flood control|sumber daya air|водн\w+ ресурс",
    "Sanitation": r"sanitation|sanitasi|vệ sinh",
    "Wastewater": r"wastewater|sewerage|sewage|air limbah|nước thải|канализац",
    "Drainage": r"drainage|stormwater|storm water|drainase|thoát nước|дренаж",
}
CONSULT = re.compile(
    r"consult|expression of interest|\beoi\b|qcbs|design review|construction supervision|feasibility|"
    r"jasa konsultansi|tư vấn|консульт|технадзор|পরামর্শ|ທີ່ປຶກສາ|ប្រឹក្សា", re.I
)
INDIVIDUAL = re.compile(r"individual consultant|individual expert|sélection de consultant individuel|"
                        r"konsultan individu|tư vấn cá nhân|\bfor senior [a-z -]{1,35} consultant\b|"
                        r"\bhiring of an? [a-z -]{1,35} consultant\b", re.I)
PIPE = re.compile(r"procurement plan|general procurement notice|rencana umum pengadaan|план закупок", re.I)
PAGE_SIGNALS = re.compile(r"tender|procurement|consult|tawaran|pengadaan|đấu thầu|закуп|tendering|দরপত্র", re.I)


def fingerprint(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def display_text(html):
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", value).lower())


def clean(value):
    return " ".join(str(value or "").split())


def slug_url(url):
    parsed = urlsplit(url)
    return parsed.geturl().split("#")[0]


def classify(text):
    return [label for label, pattern in SECTORS.items() if re.search(pattern, text, re.I)]


def mpwt_html_lines(chunks):
    """Discard standalone inline image tags without holding their base64 data."""
    pending = bytearray()
    skip_image = False
    total = 0
    started = time.monotonic()
    for chunk in chunks:
        total += len(chunk)
        if total > 40 * 1024 * 1024 or time.monotonic() - started > 480:
            raise ValueError("MPWT listing exceeded its 40 MiB or eight-minute transfer limit.")
        fragments = chunk.split(b"\n")
        for index, part in enumerate(fragments):
            ended = index < len(fragments) - 1
            if not skip_image:
                pending.extend(part)
                prefix = bytes(pending[:512]).lstrip().lower()
                if prefix.startswith(b"<img ") and (b'src="data:image/' in prefix or b"src='data:image/" in prefix):
                    pending.clear()
                    skip_image = True
                elif len(pending) > 65536:
                    raise ValueError("MPWT returned an unexpected oversized HTML line.")
            if ended:
                if not skip_image:
                    yield bytes(pending) + b"\n"
                pending.clear()
                skip_image = False
    if pending:
        yield bytes(pending)


def get(url, params=None, *, session=None, form=None, referer=None, strip_mpwt_images=False):
    client = session or requests
    headers = {"User-Agent": "SoilTestOpportunityDesk/1.0 public procurement monitor"}
    if referer:
        headers.update({"Referer": referer, "X-Requested-With": "XMLHttpRequest",
                        "Origin": f"{urlsplit(referer).scheme}://{urlsplit(referer).netloc}"})
    for attempt in range(2):
        try:
            with client.request("POST" if form is not None else "GET", url, params=params, data=form,
                                timeout=(8, 15), stream=True, headers=headers) as response:
                if attempt == 0 and response.status_code in {502, 503, 504}:
                    time.sleep(1)
                    continue
                response.raise_for_status()
                payload = bytearray()
                chunks = response.iter_content(65536)
                if strip_mpwt_images:
                    chunks = mpwt_html_lines(chunks)
                for chunk in chunks:
                    payload.extend(chunk)
                    if len(payload) > MAX_BYTES:
                        raise ValueError("Response exceeds 8 MiB")
                return bytes(payload), response.url
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            time.sleep(1)


def lead(source, market, title, url, sectors, **fields):
    identity = fields.pop("identity", url)
    return {"id": "lead-" + fingerprint(f"{source['id']}|{market}|{identity}")[:16],
            "market": market, "title": title, "notice": url, "sectors": sectors,
            "status": "UNVERIFIED LEAD", "sourceId": source["id"], "buyer": source["agency"],
            "eligibility": "Unclear", "torStatus": "Not verified", **fields}


def worldbank_evidence(document, record_id):
    soup = BeautifulSoup(document or "", "html.parser")
    text = clean(soup.get_text(" ", strip=True))
    blocks = [clean(element.get_text(" ", strip=True))
              for element in soup.find_all(["p", "li"]) if not element.find(["p", "li"])]
    evidence = {"additional": f"https://search.worldbank.org/api/v2/procnotices?format=json&rows=1&id={record_id}"}
    for field, pattern in (
        ("scope", r"services? (?:include|comprise|cover|consist|will include)|scope of (?:the )?services"),
        ("eligibilityEvidence", r"consultants? may associate|shortlisting criteria|criteria for shortlisting|"
                                r"consulting firms? to indicate|foreign (?:firms|consultants)"),
        ("submissionEvidence", r"(?:expressions? of interest|\bEOIs?)\b.{0,120}\b(?:must|should|shall)\b.{0,90}"
                               r"\b(?:submitted|delivered|received)\b"),
    ):
        excerpt = next((block for block in blocks if 30 <= len(block) <= 480 and re.search(pattern, block, re.I)), None)
        if excerpt:
            evidence[field] = excerpt
    for anchor in soup.find_all("a", href=True):
        label = clean(anchor.get_text(" ", strip=True))
        if label.casefold() != "tor" and not re.search(r"\bterms of reference\b", label, re.I):
            continue
        url = anchor["href"].strip()
        try:
            target = urlsplit(url)
        except ValueError:
            continue
        if target.scheme == "https" and target.hostname and not target.username:
            evidence["torCandidate"] = url
            evidence["torStatus"] = "The official notice links a TOR. Access and package match still require review."
            break
    return text, evidence


def worldbank_deadline(row, market, text):
    zone = WORLDBANK_NOTICE_TIME.get(market)
    firm_notice = re.search(r"eligible consulting firms|consulting services\s*[-–—]?\s*(?:firm selection|firms\b)"
                            r"|consulting firms? are invited", text, re.I)
    restricted = re.search(r"\b(?:domestic|national|local) (?:consulting )?firms only\b|"
                           r"\bonly (?:national|domestic|local) (?:consulting )?firms\b", text, re.I)
    if (not zone or row.get("notice_status") != "Published" or row.get("procurement_group") != "CS"
            or row.get("notice_type") != "Request for Expression of Interest"
            or row.get("procurement_method_code") in {"IC", "INDV"} or not firm_notice or restricted
            or not classify(clean(row.get("bid_description")))):
        return None
    zone_name, zone_pattern, offset = zone
    deadline_value = clean(row.get("submission_deadline_date"))[:10]
    clock = clean(row.get("submission_deadline_time"))
    if not re.fullmatch(r"\d{2}:\d{2}", clock):
        return None
    try:
        deadline = datetime.strptime(f"{deadline_value} {clock}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    month, day, year = deadline.strftime("%B"), deadline.day, deadline.year
    day_first = rf"\b0?{day}(?:st|nd|rd|th)?\s+{month}\s+{year}\b"
    month_first = rf"\b{month}\s+0?{day}(?:st|nd|rd|th)?,?\s+{year}\b"
    time_pattern = (rf"(?<!\d)(?:{deadline.hour:02d}[:.]{deadline.minute:02d}(?!\d)"
                    rf"|{deadline.hour:02d}{deadline.minute:02d}\s*(?:h|hrs?|hours?)\b)")
    for clause in re.findall(r"(?:expressions? of interest|\bEOIs?)\b.{0,115}\b(?:must|should|shall)\b.{0,80}"
                             r"\b(?:delivered|submitted|received)\b.{0,150}", text, re.I):
        if (re.search(zone_pattern, clause, re.I) and re.search(time_pattern, clause, re.I)
                and re.search(f"(?:{day_first}|{month_first})", clause, re.I)):
            return deadline.replace(tzinfo=timezone(timedelta(minutes=offset))), zone_name
    return None


def worldbank(source, market, market_name, today):
    matches, excluded, seen, outcomes = [], 0, 0, 0
    cutoff = today - timedelta(days=58)
    limit = 50
    for offset in range(0, 300, limit):
        payload, _ = get(source["url"], {"format": "json", "rows": limit, "os": offset,
                                        "project_ctry_name": ZONE_NAMES.get(market, market_name)})
        parsed = json.loads(payload)
        rows = parsed.get("procnotices")
        if rows is None:
            if str(parsed.get("total")) == "0":
                raise ValueError("Country filter returned zero rows; confirm the API country label")
            raise ValueError("API response is missing procurement rows")
        if not isinstance(rows, list):
            raise ValueError("API returned an unexpected row type")
        if str(parsed.get("os")) != str(offset):
            raise ValueError("API offset could not be verified")
        old = False
        for row in rows:
            name = clean(row.get("project_ctry_name"))
            if normalized(name) not in {normalized(market_name), normalized(ZONE_NAMES.get(market, market_name))}:
                raise ValueError(f"API country filter returned {name[:60]}")
            seen += 1
            published = clean(row.get("submission_date"))[:10]
            deadline = clean(row.get("submission_deadline_date"))[:10]
            if published and published < cutoff.isoformat():
                old = True
            if published > today.isoformat():
                continue
            kind = clean(row.get("notice_type"))
            record_id = clean(row.get("id"))
            project = clean(row.get("project_id"))
            reference = clean(row.get("bid_reference_no"))
            outcome = worldbank_outcome(row, market, kind, record_id, project, reference, published)
            if outcome and published >= cutoff.isoformat():
                matches.append(outcome)
                outcomes += 1
                continue
            if deadline and deadline < today.isoformat():
                continue
            if not deadline and published < cutoff.isoformat():
                continue
            title = clean(row.get("bid_description"))
            if row.get("procurement_group") != "CS" and not PIPE.search(kind):
                continue
            if not re.fullmatch(r"OP\d+", record_id):
                continue
            description, evidence = worldbank_evidence(row.get("notice_text"), record_id)
            sectors = classify(f"{title} {description}")
            if not sectors or not title or INDIVIDUAL.search(title) or row.get("procurement_method_code") in {"INDV", "IC"}:
                excluded += 1
                continue
            if re.search(r"award|cancellation|shortlist", kind, re.I):
                excluded += 1
                continue
            project_link = f"https://projects.worldbank.org/en/projects-operations/project-detail/{project}" if re.fullmatch(r"P\d+", project) else ""
            evidence.setdefault("scope", "Candidate from the official World Bank index. Review scope and participation against the published notice.")
            verified_time = worldbank_deadline(row, market, description)
            matches.append(lead(source, market, title, f"https://projects.worldbank.org/en/projects-operations/procurement-detail/{record_id}",
                                sectors, identity=normalized(project + ":" + reference) if project and reference else record_id,
                                project=clean(row.get("project_name")), projectId=project, projectUrl=project_link,
                                reference=reference, funding="World Bank", publication=published,
                                stage=kind, reportedDeadline=deadline, buyer=clean(row.get("contact_organization")) or "See official notice",
                                manual=f"Open the notice or its official API record for {reference or record_id}. Check the implementing agency's listing for amendments, the local closing time and the TOR.",
                                evidenceDigest=fingerprint(description),
                                **({"_wbDeadline": [verified_time[0].isoformat(), verified_time[1]]} if verified_time else {}),
                                **evidence))
        if len(rows) < limit or old:
            return matches, f"{seen} API notices examined; {excluded} exclusions and {outcomes} recent package updates indexed. 58-day lookback."
    return matches, f"{seen} API notices examined; {excluded} exclusions and {outcomes} recent package updates indexed. Six-page cap."


def worldbank_outcome(row, market, kind, record_id, project, reference, published):
    if (row.get("procurement_group") != "CS" or row.get("notice_status") != "Published"
            or not re.fullmatch(r"OP\d+", record_id) or not re.fullmatch(r"P\d+", project)
            or not reference or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", published)):
        return None
    kind = kind.casefold()
    if kind == "contract award":
        state = "AWARDED"
    elif re.fullmatch(r"cancellation(?: notice| of (?:procurement|tender|contract))?|notice of cancellation", kind):
        state = "CANCELLED"
    else:
        return None
    return {"event": state, "market": market, "projectId": project, "reference": reference,
            "publication": published, "notice": f"https://projects.worldbank.org/en/projects-operations/procurement-detail/{record_id}",
            "evidence": f"https://search.worldbank.org/api/v2/procnotices?format=json&rows=1&id={record_id}"}


def package_key(record):
    return (record["market"], normalized(record.get("projectId", "")), normalized(record.get("reference", "")))


def apply_outcome(record, previous, current):
    match = current.get(package_key(record))
    remembered = previous.get("officialOutcome")
    latest = max((event for event in (match, remembered) if event),
                 key=lambda event: (event["publication"], event["notice"]), default=None)
    if (latest and latest["publication"] > (record.get("publication") or "")
            and package_key(latest) == package_key(record)):
        return {**record, "status": latest["event"], "officialOutcome": latest}
    return record


def watch_worldbank(record, url, country_name, today):
    """Check a known package even after the country feed's lookback expires."""
    if ("World Bank" not in record.get("funding", "") or not re.fullmatch(r"P\d+", record.get("projectId", ""))
            or not record.get("reference")):
        return None
    try:
        payload, resolved = get(url, {"format": "json", "rows": 50, "bid_reference_no": record["reference"]})
        data = json.loads(payload)
        rows = data.get("procnotices", [])
        total = int(data["total"])
        if not isinstance(rows, list) or (total and not rows):
            raise ValueError("Invalid procurement package response.")
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {"error": "The exact-reference World Bank check failed."}
    matches, notices, events = 0, {}, []
    expected_country = normalized(ZONE_NAMES.get(record["market"], country_name))
    for row in rows:
        project = clean(row.get("project_id"))
        reference = clean(row.get("bid_reference_no"))
        if (project != record["projectId"] or normalized(reference) != normalized(record["reference"])
                or normalized(row.get("project_ctry_name") or "") != expected_country):
            continue
        matches += 1
        record_id = clean(row.get("id"))
        published = clean(row.get("submission_date"))[:10]
        kind = clean(row.get("notice_type"))
        if not re.fullmatch(r"OP\d+", record_id) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", published) or published > today:
            continue
        event = worldbank_outcome(row, record["market"], kind, record_id, project, reference, published)
        if event:
            events.append(event)
        elif (kind.casefold() == "request for expression of interest" and row.get("notice_status") == "Published"
              and row.get("procurement_group") == "CS" and row.get("procurement_method_code") not in {"IC", "INDV"}):
            notice_url = f"https://projects.worldbank.org/en/projects-operations/procurement-detail/{record_id}"
            description = clean(display_text(row.get("notice_text")))
            notices[(published, notice_url)] = (fingerprint(description), worldbank_deadline(row, record["market"], description))
    note = f"{matches} official notices match this country, project and reference."
    if total > len(rows):
        note += f" Checked {len(rows)} of {total} returned rows."
    latest = max(notices, default=None)
    digest, deadline = notices.get(latest, (None, None))
    return {"url": resolved, "note": note, "notice": latest, "noticeDigest": digest, "deadline": deadline, "outcomes": events,
            "matches": matches, "complete": total <= len(rows)}


def verify_worldbank_candidate(record, url, country, now):
    verified_time = record.pop("_wbDeadline", None)
    if not verified_time:
        return record
    deadline, zone = verified_time
    closes = datetime.fromisoformat(deadline)
    if closes <= now:
        return record
    index = watch_worldbank(record, url, country, now.date().isoformat())
    if (not index or not index.get("complete") or index.get("matches") != 1 or index.get("outcomes")
            or index.get("notice") != (record.get("publication"), record["notice"])
            or index.get("noticeDigest") != record.get("evidenceDigest") or index.get("deadline") != (closes, zone)):
        return record
    return {**record, "status": "OPEN", "deadline": deadline,
            "localDeadline": f"{closes:%d %b %Y, %H:%M} {zone}",
            "verifiedAt": now.isoformat(timespec="seconds"),
            "verificationMethod": "Official World Bank notice text and exact package index agreed",
            "packageIndexUrl": index["url"], "packageIndexResult": index["note"],
            "packageIndexCheckedAt": now.isoformat(timespec="seconds")}


def html_listing(payload, url, source):
    soup = BeautifulSoup(payload, "html.parser")
    if len(payload) < 4096 and soup.select_one('script[src^="/_Incapsula_Resource?"]'):
        return "blocked", [], "The portal returned an access challenge. Use the official browser search for notice rows."
    if soup.title and re.search(r"just a moment|access denied|verify you are human|page not found|attention required|forbidden", soup.title.get_text(" ", strip=True), re.I):
        raise ValueError("Access challenge or unavailable page")
    main = soup.find("main") or soup.find(id="content") or soup.body
    if not main:
        raise ValueError("No readable page content")
    page_text = main.get_text(" ", strip=True)
    if len(page_text) < 100:
        return "manual", [], "Page shell returned; procurement rows need browser access."
    if source["method"] == "discovery":
        return "discovery", [], "Discovery entry point reached; leads require confirmation with the buyer or donor."
    if source["method"] != "listing":
        return "manual", [], "Portal reached. Search forms, pagination, or agency navigation need a source-specific check."
    links = main.find_all("a", href=True)
    if not PAGE_SIGNALS.search(page_text) or not links:
        return "manual", [], "No recognizable procurement listing; URL or navigation needs review."
    matches = {}
    for link in links:
        title = clean(link.get_text(" ", strip=True))
        target = slug_url(urljoin(url, link["href"]))
        if len(title) < 24 or target == slug_url(url) or urlsplit(target).scheme != "https":
            continue
        sectors = classify(title)
        if not sectors or not (CONSULT.search(title) or PIPE.search(title)) or INDIVIDUAL.search(title):
            continue
        matches[target] = lead(source, source["market"], title, target, sectors,
                               scope="Matched text in an official listing. Review the notice, latest amendment and firm participation before relying on it.",
                               manual="Open the exact link and check the buyer listing for a matching reference and subsequent amendments.")
    return "checked", list(matches.values()), f"First listing page parsed, {len(links)} links examined. Pagination and generic attachment labels require manual review."


def bppa_listing(source, today):
    results = {}
    visited = set()
    failed = 0
    checked = 0
    for page in range(4):
        payload, url = get(source["url"], {"page": page})
        soup = BeautifulSoup(payload, "html.parser")
        entries = [(clean(link.get_text(" ", strip=True)), urljoin(url, link["href"]))
                   for link in soup.select('a[href^="/advertisement-services/details-"]')]
        if not entries:
            if not page:
                raise ValueError("No BPPA consulting advertisement rows found.")
            break
        if all(target in visited for _, target in entries):
            raise ValueError("BPPA pagination returned an already processed page.")
        for title, target in entries:
            if target in visited:
                continue
            visited.add(target)
            if not classify(title) or INDIVIDUAL.search(title):
                continue
            try:
                content, _ = get(target)
            except (requests.RequestException, ValueError):
                failed += 1
                continue
            detail = BeautifulSoup(content, "html.parser")
            fields = {}
            for row in detail.select("tr"):
                cells = [clean(cell.get_text(" ", strip=True)) for cell in row.find_all(["th", "td"], recursive=False)]
                if len(cells) == 3 and cells[1] == ":":
                    fields[cells[0].casefold()] = cells[2]
            exact_title = fields.get("title of service")
            selection = fields.get("expression of interest for selection of", "")
            if not exact_title:
                failed += 1
                continue
            if "firm" not in selection.casefold():
                continue
            closing = fields.get("eoi closing date and time", "")
            match = re.search(r"\b(\d{1,2}/\d{1,2}/\d{4})\b", closing)
            if not match:
                continue
            try:
                closing_date = datetime.strptime(match[1], "%d/%m/%Y").date()
            except ValueError:
                continue
            if closing_date < today:
                continue
            reference = fields.get("eoi ref. no.", "")
            results[target] = lead(
                source, source["market"], exact_title, target, classify(exact_title) or classify(title),
                reference=reference, stage=f"Expression of interest · {selection}",
                buyer=fields.get("agency") or source["agency"],
                reportedDeadline=closing_date.isoformat(),
                scope="Official BPPA firm listing. Confirm the consulting scope, participation terms, local closing time and corrigenda in the published notice.",
                manual=f"Open the official notice for {reference or exact_title}. Check Advertisement Corrigendum(s) and the buyer’s TOR access instructions.",
                evidenceDigest=fingerprint(detail.get_text(" ", strip=True)),
            )
        checked += 1
        if not soup.find("a", string=re.compile(r"^Next$")):
            break
    note = f"{len(visited)} advertisements across {checked} pages; {failed} detail pages failed. Four-page cap."
    return "checked", list(results.values()), note


def kenya_housing_listing(payload, url, source, today):
    soup = BeautifulSoup(payload, "html.parser")
    cards = soup.select(".tender-item")
    if not cards:
        raise ValueError("No tender cards found on the official housing department listing.")
    packages = {}
    for card in cards:
        heading = card.find("h4")
        metadata = card.select_one(".tender-meta")
        attachment = card.find("a", href=True)
        if not (heading and metadata and attachment):
            continue
        title = clean(heading.get_text(" ", strip=True))
        meta = clean(metadata.get_text(" ", strip=True))
        reference = re.search(r"\bKE-[A-Z0-9-]+-\d+-CS-[A-Z]+\b", meta, re.I)
        closing = re.search(r"Deadline:\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b", meta)
        amended = bool(re.search(r"addendum|corrigendum|extension of clos", title, re.I))
        if not reference or not closing:
            continue
        if not amended and not re.search(r"Category:\s*Consulting Services\b", meta, re.I):
            continue
        try:
            closing_date = datetime.strptime(closing[1], "%d %B %Y").date()
        except ValueError:
            continue
        if closing_date < today - timedelta(days=28):
            continue
        target = urljoin(url, attachment["href"])
        if urlsplit(target).scheme != "https" or urlsplit(target).netloc != urlsplit(url).netloc:
            continue
        description = card.select_one(".tender-body p")
        clean_title = clean(description.get_text(" ", strip=True)) if description else title
        packages.setdefault(reference[0].upper(), []).append(
            (amended, title, clean_title, target, closing_date.isoformat()))
    candidates = []
    for reference, entries in packages.items():
        notices = [item for item in entries if not item[0]]
        if not notices:
            continue
        notice = max(notices, key=lambda item: "tender advert" in item[1].casefold())
        _, _, title, target, deadline = notice
        sectors = classify(title)
        if not sectors or INDIVIDUAL.search(title):
            continue
        amendments = sorted([(item[3], item[4]) for item in entries if item[0]])
        dates = sorted({item[4] for item in entries})
        candidates.append(lead(
            source, source["market"], title, target, sectors, identity=reference, reference=reference,
            stage="Expression of interest · consulting services",
            reportedDeadline=deadline, corroboratingDates=dates, amendmentCandidates=amendments,
            scope="Official department tender listing. Confirm the governing deadline in the latest signed notice.",
            manual=f"Find {reference} in the department listing. Compare the tender advertisement, TOR and any addenda.",
            evidenceDigest=fingerprint(json.dumps(sorted(entries), ensure_ascii=False)),
        ))
    return "checked", candidates, f"{len(cards)} tender cards screened for active firm packages and amendments."


def epads_date(value):
    value = re.sub(r"^(Published|Closing) On:\s*", "", value, flags=re.I)
    try:
        return datetime.strptime(value, "%A, %B %d, %Y %I:%M %p")
    except ValueError:
        return None


def pakistan_sectors(title):
    if INDIVIDUAL.search(title) or re.search(r"\b(?:school|museum|state life plot|under[ -]bridge vehicle)\b", title, re.I):
        return []
    return classify(title)


def pakistan_lead(source, title, url, sectors, reference, **fields):
    candidate = lead(source, source["market"], title, url, sectors, reference=reference, **fields)
    if re.fullmatch(r"P\d+", reference):
        candidate["id"] = "lead-" + fingerprint(f"pakistan-federal|{reference}")[:16]
    return candidate


def pakistan_railways_listing(source, today):
    candidates, visited = {}, set()
    for page in range(1, 5):
        payload, url = get(source["url"], {"pno": page})
        soup = BeautifulSoup(payload, "html.parser")
        rows = [row for row in soup.select("tr")
                if row.find("a", href=re.compile(r"^TenderDetails\.aspx\?ID=\d+$", re.I))]
        if not rows:
            raise ValueError("Pakistan Railways did not return tender listing rows.")
        fresh = 0
        for row in rows:
            cells = row.find_all("td", recursive=False)
            if len(cells) != 3 or not cells[0].h4:
                continue
            link = row.find("a", href=re.compile(r"^TenderDetails\.aspx\?ID=\d+$", re.I))
            target = urljoin(url, link["href"])
            if target in visited:
                continue
            visited.add(target)
            fresh += 1
            title = clean(cells[0].h4.get_text(" ", strip=True))
            details = clean(cells[0].get_text(" ", strip=True))
            reference = re.search(r"\bpackage\s*(?:no\.?|number)\s*:?\s*([\w./-]+)", details, re.I)
            if not reference:
                continue
            ref = reference[1]
            if not CONSULT.search(details) and not re.search(r"[/\-]cons(?:ultancy)?[/\-]", ref, re.I):
                continue
            try:
                published, closes = (datetime.strptime(clean(cell.get_text(" ", strip=True)), "%d %B, %Y").date()
                                     for cell in cells[1:])
            except ValueError:
                continue
            if published > today or closes < published:
                continue
            key = normalized(ref)
            previous = candidates.get(key)
            if previous and previous["publication"] > published.isoformat():
                continue
            sectors = pakistan_sectors(details)
            if not sectors and not re.search(r"\brailways?\b|\brailway\s+bridge", details, re.I):
                continue
            if previous and previous["publication"] == published.isoformat() and target != previous["notice"]:
                previous["corroboratingDates"] = sorted(set(previous["corroboratingDates"] + [closes.isoformat()]))
                continue
            candidates[key] = lead(
                source, source["market"], title, target, sectors, identity=key, reference=ref,
                funding="", publication=published.isoformat(), reportedDeadline=closes.isoformat(),
                stage="Buyer consultancy listing", corroboratingDates=[closes.isoformat()], _corroborationOnly=not sectors,
                evidenceDigest=fingerprint(f"{target}|{details}|{closes.isoformat()}"),
                scope="Pakistan Railways consultancy listing. Confirm the assignment scope, firm participation and latest deadline in the documents.",
                manual=f"Open the buyer listing and check all entries for {ref}. Use the official notice and latest corrigendum to verify the submission date and time.")
        if not fresh:
            raise ValueError("Pakistan Railways returned a tender page already examined.")
    return "checked", list(candidates.values()), f"{len(visited)} notices screened across four pages. Supporting downloads may require a verification form."


def epads_listing(source, today):
    url = source["url"]
    base = urlsplit(url)
    candidates, visited = [], set()
    inspected, consulted, excluded, pages = 0, 0, 0, 0
    while url and pages < 5:
        payload, current = get(url)
        soup = BeautifulSoup(payload, "html.parser")
        table = next((table for table in soup.find_all("table")
                      if {"Procurement Title", "Procurement Status", "Type/Procedure"}.issubset(
                          {clean(heading.get_text(" ", strip=True)) for heading in table.find_all("th")})), None)
        if not table:
            raise ValueError("Federal EPADS procurement table is unavailable.")
        pages += 1
        for row in table.select("tbody tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) != 5:
                continue
            inspected += 1
            procurement_type = cells[3].find("span", class_="badge")
            anchor = cells[1].find("a", href=re.compile(r"^/opportunities/federal/procurements/\d+$"))
            if not anchor or not procurement_type or clean(procurement_type.get_text()) != "Consultancy Services":
                continue
            target = urljoin(current, anchor["href"])
            if target in visited:
                continue
            visited.add(target)
            consulted += 1
            tooltip = anchor.find("span", title=True)
            title = clean(tooltip["title"] if tooltip else anchor.get_text(" ", strip=True))
            sectors = pakistan_sectors(title)
            if not sectors:
                excluded += 1
                continue
            fields = [clean(div.get_text(" ", strip=True)) for div in cells[2].select(".mb-1, .mb-0")]
            published = next((epads_date(field) for field in fields if field.startswith("Published On:")), None)
            deadline = next((epads_date(field) for field in fields if field.startswith("Closing On:")), None)
            if (deadline and deadline.date() < today) or (published and published.date() > today):
                excluded += 1
                continue
            buyer = cells[1].find("span", title=True, recursive=False)
            reference = cells[1].find("span", class_="badge")
            candidate = pakistan_lead(
                source, title, target, sectors,
                reference=clean(reference.get_text()) if reference else target.rsplit("/", 1)[-1],
                buyer=clean(buyer["title"]) if buyer else source["agency"],
                stage="Federal consultancy notice",
                publication=published.date().isoformat() if published else "",
                reportedDeadline=deadline.date().isoformat() if deadline else "",
                localDeadline=f"{deadline:%d %b %Y, %H:%M} as published by EPADS" if deadline else "",
                scope="The federal portal classifies this as consultancy services. Confirm scope and firm eligibility in the bidding document.",
                manual="Open the exact EPADS notice, then check Bidding Document, the closing time and any corrigendum. Verify whether registration is required.",
                evidenceDigest=fingerprint(clean(row.get_text(" ", strip=True)) if deadline else title),
            )
            candidates.append(candidate)
        next_page = next((link for link in soup.select("a[href]") if clean(link.get_text()) == "»"), None)
        url = urljoin(current, next_page["href"]) if next_page else ""
        if url and (urlsplit(url).netloc != base.netloc or urlsplit(url).scheme != base.scheme or url == current):
            break
    return "checked", candidates, (f"{inspected} procurement rows across {pages} pages. "
                                   f"{consulted} consultancy notices screened, with {excluded} exclusions.")


def ppra_listing(source, today):
    url = source["url"]
    base = urlsplit(url)
    results, visited = {}, set()
    inspected, pages = 0, 0
    while url and url not in visited and pages < 5:
        visited.add(url)
        payload, current = get(url)
        soup = BeautifulSoup(payload, "html.parser")
        entries = soup.select("table tbody tr.cb-rt-main")
        if not entries:
            raise ValueError("PPRA consultancy rows are unavailable.")
        pages += 1
        inspected += len(entries)
        for entry in entries:
            title_node = entry.select_one('td[data-label="Tender Details"] strong')
            close_node = entry.select_one('td[data-label="Closing"] strong')
            action = entry.find("a", href=re.compile(r"^/public/tenders/tender-details/TS[A-Z0-9]+$"))
            status = entry.select_one('td[data-label="Status"]')
            if not (title_node and close_node and action and status) or clean(status.get_text()) not in {"Published", "Corrigendum Issued"}:
                continue
            title = clean(title_node.get_text(" ", strip=True))
            sectors = pakistan_sectors(title)
            if not sectors:
                continue
            try:
                closing = datetime.strptime(clean(close_node.get_text()), "%b %d, %Y").date()
            except ValueError:
                continue
            if closing < today:
                continue
            target = urljoin(current, action["href"])
            federal_reference = next((clean(node.get_text()) for node in entry.select('td[data-label="Tender Details"] small.badge')
                                      if re.fullmatch(r"P\d+", clean(node.get_text()))), "")
            reference = federal_reference or target.rsplit("/", 1)[-1]
            advertised = entry.select_one('td[data-label="Advertised"]')
            try:
                published = datetime.strptime(clean(advertised.get_text()), "%b %d, %Y").date() if advertised else None
            except ValueError:
                published = None
            if published and published > today:
                continue
            time_node = entry.select_one('td[data-label="Closing"] small')
            time_label = clean(time_node.get_text()) if time_node else ""
            extra = entry.find_next_sibling("tr", class_="cb-rt-detail")
            facts = clean(extra.get_text(" ", strip=True)) if extra else ""
            scope = "Federal PPRA consultancy notice. Review the exact scope and participation terms in the bidding document."
            if re.search(r"Tender Nature Local\b", facts, re.I):
                scope += " PPRA labels the procurement Local."
            if "post pq tender" in entry.get_text(" ", strip=True).casefold():
                scope += " Listed as post-prequalification. Confirm the shortlist and participation rules."
            results[reference] = pakistan_lead(
                source, title, target, sectors, reference=reference,
                stage="Federal PPRA consultancy notice", reportedDeadline=closing.isoformat(),
                publication=published.isoformat() if published else "",
                localDeadline=f"{closing:%d %b %Y} {time_label}".strip() + " as published by PPRA",
                scope=scope, manual="Open the PPRA notice and compare its dated amendments and bidding document with the buyer’s entry.",
                evidenceDigest=fingerprint(clean(entry.get_text(" ", strip=True)) + facts),
            )
        next_page = soup.find("a", string=re.compile(r"^\s*Next\s*$"), href=True)
        url = urljoin(current, next_page["href"]) if next_page else ""
        if url and (urlsplit(url).netloc != base.netloc or urlsplit(url).scheme != base.scheme):
            break
    return "checked", list(results.values()), f"{inspected} consultancy notices screened across {pages} pages, including listings marked as corrigenda."


def bhutan_fields(soup):
    fields = {}
    for row in soup.select("tr"):
        values = [clean(node.get_text(" ", strip=True)) for node in row.find_all(["td", "th"], recursive=False)]
        for label, value in zip(values[::2], values[1::2]):
            if label and value:
                fields[label.rstrip(": ").casefold()] = value
    return fields


def bhutan_date(value):
    try:
        return datetime.strptime(value, "%d-%b-%Y %H:%M")
    except ValueError:
        return None


def bhutan_verified_open(fields, closing, reference, now):
    if (fields.get("tender status", "").casefold() != "live"
            or fields.get("procurement type", "").casefold() not in {"icb", "international competitive bidding"}
            or fields.get("association with foreign firm", "").casefold() != "yes"
            or not reference or not fields.get("eligibility of consultant")):
        return {}
    publication = bhutan_date(fields.get("publication date and time", ""))
    if not publication:
        return {}
    opened = publication.replace(tzinfo=BHUTAN_TIME)
    deadline = closing.replace(tzinfo=BHUTAN_TIME)
    if not opened <= now < deadline:
        return {}
    return {"status": "OPEN", "deadline": deadline.isoformat(timespec="minutes"),
            "publication": opened.date().isoformat(), "eligibility": "Potentially eligible",
            "verifiedAt": now.isoformat(timespec="seconds"),
            "verificationMethod": "Automatic check of original Bhutan e-GP firm notice",
            "submission": "Follow the buyer’s instructions in Bhutan e-GP and check for revisions before submitting."}


def carry_candidate(record, now):
    if not record.get("verificationMethod"):
        return {**record, "stale": True}
    copy = {**record}
    if record.get("deadline") and datetime.fromisoformat(record["deadline"]) <= now:
        copy["status"] = "CLOSED"
        copy.pop("sourceAlert", None)
        copy.pop("stale", None)
    else:
        copy.update(status="UNVERIFIED LEAD", stale=True,
                    sourceAlert="The latest collection did not reconfirm the official portal listing.")
    return copy


def bhutan_listing(source, now=None):
    now = now or datetime.now(UTC)
    params = dict.fromkeys(("departmentId", "office", "procType", "tenderId", "refNo", "pubDtFrm", "pubDtTo",
                            "closeDtFrm", "closeDtTo", "cpvCategory", "h", "thana"), "")
    params.update(funName="AllTenders", viewType="Live", procNature="3", procMethod="0", size="20", district="0")
    notices, visited = [], set()
    inspected, restricted, missing, pages = 0, 0, 0, 0
    with requests.Session() as session:
        listing_html, listing_url = get(source["url"], session=session)
        if not BeautifulSoup(listing_html, "html.parser").find("table", id="resultTable"):
            raise ValueError("Bhutan e-GP search form is unavailable.")
        endpoint = urljoin(listing_url, "/TenderDetailsServlet")
        for page in range(1, 6):
            payload, _ = get(endpoint, session=session, form={**params, "pageNo": str(page)}, referer=listing_url)
            results = BeautifulSoup(payload, "html.parser")
            if results.find(id="noRecordFound", value="noRecordFound"):
                break
            page_count = results.find(id="totalPages")
            if not page_count or not page_count.get("value", "").isdigit():
                raise ValueError("Bhutan e-GP returned no verified service search results.")
            pages += 1
            for result in results.select("tr"):
                cells = result.find_all("td", recursive=False)
                if len(cells) != 6:
                    continue
                inspected += 1
                link = cells[2].find("a", onclick=True)
                if not link or not re.search(r"\b(?:s?rfp|esreoi|reoi)\b", cells[2].get_text(" ", strip=True), re.I):
                    continue
                brief = clean(link.get_text(" ", strip=True))
                sectors = classify(brief)
                location = re.search(r"^popupCenter\('(/resources/common/ViewNotice\.jsp\?id=\d+&h=)'", link["onclick"])
                if not sectors or INDIVIDUAL.search(brief) or not location:
                    continue
                target = urljoin(listing_url, location[1] + "t")
                if target in visited:
                    continue
                visited.add(target)
                try:
                    detail, _ = get(target, session=session)
                except (requests.RequestException, ValueError):
                    missing += 1
                    continue
                fields = bhutan_fields(BeautifulSoup(detail, "html.parser"))
                if not fields.get("procurement category"):
                    missing += 1
                    continue
                firm = any("selection of" in name and value.casefold() == "consulting firm" for name, value in fields.items())
                if not firm:
                    continue
                closing = next((bhutan_date(value) for name, value in fields.items() if "closing date and time" in name), None)
                if not closing or closing.replace(tzinfo=BHUTAN_TIME) <= now:
                    continue
                foreign = fields.get("association with foreign firm", "").casefold()
                procurement_type = fields.get("procurement type", "")
                if foreign == "no" and procurement_type.casefold() == "ncb":
                    restricted += 1
                    continue
                title = fields.get("package no. and description", brief)
                reference = next((value for key, value in fields.items() if key in {"rfp no.", "reoi no."}), "")
                verified = bhutan_verified_open(fields, closing, reference, now)
                notices.append(lead(
                    source, source["market"], title[:350], target, sectors,
                    reference=reference, stage="Bhutan e-GP firm notice",
                    reportedDeadline=closing.date().isoformat(),
                    localDeadline=f"{closing:%d %b %Y, %H:%M} as published by Bhutan e-GP",
                    scope=fields.get("brief description of the assignment", brief)[:500],
                    eligibilityEvidence=fields.get("eligibility of consultant", "")[:500],
                    manual="Open the e-GP notice and check its Documents and Amendment / Corrigendum Detail before relying on the deadline or eligibility.",
                    evidenceDigest=fingerprint(json.dumps(fields, sort_keys=True, ensure_ascii=False)),
                    **verified,
                ))
            if page >= int(page_count["value"]):
                break
    note = f"{inspected} live service rows across {pages} pages, {restricted} nationally restricted firm notices excluded, {missing} detail checks failed. Five-page cap."
    return "checked", notices, note


def read_feed(payload, source):
    root = ElementTree.fromstring(payload)
    if root.tag not in {"rss", "{http://www.w3.org/2005/Atom}feed"}:
        raise ValueError("Expected procurement RSS or Atom feed")
    matches = []
    items = root.findall("./channel/item") + root.findall("{http://www.w3.org/2005/Atom}entry")
    for item in items:
        title = clean(item.findtext("title") or item.findtext("{http://www.w3.org/2005/Atom}title"))
        description = display_text(item.findtext("description") or item.findtext("{http://www.w3.org/2005/Atom}summary"))
        url = item.findtext("link")
        if not url:
            atom_link = item.find("{http://www.w3.org/2005/Atom}link")
            url = atom_link.get("href", "") if atom_link is not None else ""
        sectors = classify(title + " " + description)
        if title and urlsplit(url or "").scheme == "https" and sectors and CONSULT.search(title + " " + description) and not INDIVIDUAL.search(title):
            matches.append(lead(source, source["market"], title, url, sectors,
                                scope="Official feed discovery. Confirm country, deadline and amendments on the notice."))
    return "checked", matches, f"{len(items)} feed items examined; feed retention limits coverage."


def aiib_date(value):
    value = re.sub(r",\s*", ", ", clean(value))
    for format_string in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value, format_string).date()
        except ValueError:
            continue
    return None


def aiib_listing(page, url, source, countries, today):
    origin = urlsplit(url).netloc
    soup = BeautifulSoup(page, "html.parser")
    catalog = next((urljoin(url, script["src"]) for script in soup.select("script[src]")
                    if urlsplit(script["src"]).path.endswith("/ppo-data-all.js")), "")
    if not catalog or urlsplit(catalog).scheme != "https" or urlsplit(catalog).netloc != origin:
        raise ValueError("The AIIB listing did not expose its public procurement data file.")
    payload, data_url = get(catalog)
    data_script = re.fullmatch(r"\s*var\s+ppoData\s*=\s*(\[.*\])\s*;?\s*", payload.decode("utf-8-sig"), re.S)
    if not data_script:
        raise ValueError("The AIIB procurement data file no longer has the expected format.")
    rows = json5.loads(data_script[1])
    required = {"mb", "pj", "tp", "id", "cd", "dc", "ds"}
    if not rows or any(not isinstance(row, dict) or not required <= row.keys() for row in rows):
        raise ValueError("The AIIB procurement catalogue returned invalid rows.")
    markets = {normalized(name): code for code, name in countries.items()}
    for name, code in (("Lao PDR", "LAO"), ("Lao People's Democratic Republic", "LAO"), ("Viet Nam", "VNM")):
        if code in countries:
            markets[normalized(name)] = code
    matches = []
    screened = recent = bad_dates = unclassified = 0
    for row in rows:
        market = markets.get(normalized(clean(row["mb"])))
        if not market:
            continue
        screened += 1
        if clean(row["tp"]).casefold() != "request for expressions of interest":
            continue
        posted = aiib_date(row["id"])
        if not posted or not today - timedelta(days=120) <= posted <= today:
            continue
        recent += 1
        closes = aiib_date(row["cd"])
        if not closes or closes < posted:
            bad_dates += 1
            closes = None
        if closes and closes < today:
            continue
        project, description = clean(row["pj"]), clean(row["ds"])
        sectors = classify(f"{project} {description}")
        path = clean(row["dc"])
        document = urljoin(url, path)
        if not sectors:
            unclassified += 1
            continue
        if (not path or urlsplit(document).scheme != "https" or urlsplit(document).netloc != origin
                or INDIVIDUAL.search(description)):
            continue
        matches.append(lead(source, market, description or f"{project} — request for expressions of interest",
                            document, sectors, project=project, funding="AIIB", publication=posted.isoformat(),
                            stage="Request for expressions of interest", reportedDeadline=closes.isoformat() if closes else "",
                            scope="The AIIB catalogue matches this project or assignment to the sector. Check the buyer's actual scope, eligibility and closing time in the notice.",
                            manual="Open the linked AIIB notice or notice bundle. Check the exact package reference, participation terms, and any deadline amendment."))
    note = (f"{len(rows)} catalogue rows parsed; {screened} in target markets. {recent} EOIs dated in the last 120 days; "
            f"{bad_dates} with missing or inconsistent closing dates; {unclassified} current EOIs without a sector match in the catalogue. "
            "Notice attachments and login-only documents require review.")
    return "checked", matches, note, data_url


def kiambu_deadline_agrees(text, deadline):
    day = rf"0?{deadline.day}(?:st|nd|rd|th)?"
    date_pattern = rf"{day}\s+{deadline:%B}\s+{deadline.year}"
    clock = rf"0?{int(deadline.strftime('%I'))}[:.]{deadline.minute:02d}"
    period = r"(?:p\.?\s*m\.?|noon)" if deadline.hour == 12 and deadline.minute == 0 else (
        r"p\.?\s*m\.?" if deadline.hour >= 12 else r"a\.?\s*m\.?")
    return bool(re.search(rf"closing date.{{0,110}}?\b{date_pattern}\s+at\s+{clock}\s*{period}\b", text, re.I))


def kiambu_listing(payload, url, source, now):
    soup = BeautifulSoup(payload, "html.parser")
    matches, inspected, unreadable = [], 0, 0
    origin = urlsplit(url).netloc
    kenya_time = timezone(timedelta(hours=3))
    for row in soup.select("section.row"):
        cells = row.find_all("section", recursive=False)
        if len(cells) != 5:
            continue
        status, reference, title, closing, _ = [clean(cell.get_text(" ", strip=True)) for cell in cells]
        if status.casefold() == "status" or not reference or not title:
            continue
        inspected += 1
        if not re.fullmatch(r"open(?: to all)?", status, re.I) or not CONSULT.search(title) or INDIVIDUAL.search(title):
            continue
        try:
            expires = datetime.strptime(closing.upper(), "%d/%m/%Y %I:%M %p").replace(tzinfo=kenya_time)
        except ValueError:
            unreadable += 1
            continue
        if expires <= now:
            continue
        link = cells[4].find("a", href=True)
        target = urljoin(url, link["href"]) if link else ""
        parsed = urlsplit(target)
        if parsed.scheme != "https" or parsed.netloc != origin or not parsed.path.lower().endswith(".pdf"):
            unreadable += 1
            continue
        try:
            document, _ = get(target)
            if not document.startswith(b"%PDF"):
                raise ValueError("Kiambu tender attachment is not a PDF.")
            pdf = PdfReader(io.BytesIO(document))
            pages = [clean(page.extract_text()) for page in pdf.pages[:8]]
        except (ValueError, OSError, requests.RequestException, PyPdfError):
            unreadable += 1
            continue
        if not pages or normalized(reference) not in normalized(pages[0]):
            unreadable += 1
            continue
        scope = [n for n, content in enumerate(pages, 1)
                 if re.search(r"geotechnical investigation|pavement and cross.section|hydrological and drainage|"
                              r"road plan and profile|culvert sizing|water supply design", content, re.I)]
        sectors = classify(" ".join(pages[n - 1] for n in scope))
        if not sectors:
            continue
        criteria = next((n for n, content in enumerate(pages, 1)
                         if re.search(r"CR\s*12\s*/\s*CR\s*13", content, re.I)), None)
        evidence = (f"EOI p. {criteria} lists Kenyan company search records for the lead and partners. Confirm acceptable "
                    "documentation and whether a foreign firm can act in a specialist role." if criteria else
                    "Confirm whether the county accepts a foreign firm or specialist associate under the current eligibility criteria.")
        scope_pages = ", ".join(map(str, scope))
        alert = (None if kiambu_deadline_agrees(pages[0], expires)
                 else "Could not confirm that the EOI cover and county listing give the same deadline. Check for a corrigendum.")
        matches.append(lead(
            source, source["market"], title, target, sectors, identity=normalized(reference), reference=reference,
            stage="County consortium EOI", reportedDeadline=expires.date().isoformat(),
            localDeadline=f"{expires:%d %b %Y, %H:%M} Kenya time, as listed",
            tor=target, torStatus=f"Official EOI and scope, PDF pp. {scope_pages}", torReachable=True,
            eligibilityEvidence=evidence, evidenceDigest=hashlib.sha256(document).hexdigest(), sourceAlert=alert,
            scope=f"County consultancy scope identified in the original EOI, PDF pp. {scope_pages}.",
            manual=f"Find {reference} on the county table. Compare the date on the EOI cover with the listing, then check the eligibility table and any corrigendum."))
    if not inspected:
        raise ValueError("The county site did not return identifiable tender rows.")
    return "checked", matches, (f"{inspected} listing rows screened; {len(matches)} relevant in-scope EOI PDFs matched. "
                                 f"{unreadable} candidate listings or PDFs could not be validated.")


def laos_mpwt_listing(source, today):
    payload, url = get(source["url"], strip_mpwt_images=True)
    soup = BeautifulSoup(payload, "html.parser")
    candidates, inspected = {}, set()
    for card in soup.select("div.panelProject"):
        anchor = card.find("a", href=re.compile(r"^/(?:en/)?SingleProcurementDetail/\d+$", re.I))
        if not anchor:
            continue
        notice = urljoin(url, anchor["href"])
        inspected.add(notice)
        title = next((clean(link.get_text(" ", strip=True)) for link in card.find_all("a", href=anchor["href"])
                      if clean(link.get_text(" ", strip=True))), "")
        if not title or not CONSULT.search(title) or INDIVIDUAL.search(title):
            continue
        sectors = classify(title)
        if not sectors:
            continue
        timeline = re.search(r"Timeline\s*:\s*(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})",
                             clean(card.get_text(" ", strip=True)), re.I)
        try:
            closes = datetime.strptime(timeline[2], "%d/%m/%Y").date() if timeline else None
        except ValueError:
            closes = None
        if not closes or closes < today:
            continue
        candidates[notice] = lead(
            source, source["market"], title, notice, sectors, stage="Ministry consultancy listing",
            reportedDeadline=closes.isoformat(), scope="The ministry lists a dated consultancy notice. Review its official attachment for firm scope, eligibility and the closing time.",
            manual="Open the ministry detail and download the original procurement notice. Check the assignment reference, time zone and amendments.")
    if not inspected:
        raise ValueError("The MPWT page did not contain identifiable procurement cards.")
    return "checked", list(candidates.values()), (
        f"{len(inspected)} unique ministry procurement cards screened. Only dated sector matches go to the review queue. "
        "Same-day times, generic titles and attachments require checking the original notice.")


def check(task, countries, now):
    source, market = task
    row = {**source, "key": source["id"] + ":" + market, "market": market,
           "lastAttempted": datetime.now(UTC).isoformat(timespec="seconds")}
    try:
        if source["method"] == "worldbank":
            matches, note = worldbank(source, market, countries[market], now.date())
            status = "checked"
        elif source["method"] == "bppa":
            status, matches, note = bppa_listing(source, now.date())
        elif source["method"] == "epads":
            status, matches, note = epads_listing(source, now.date())
        elif source["method"] == "ppra_epms":
            status, matches, note = ppra_listing(source, now.date())
        elif source["method"] == "pakistan_railways":
            status, matches, note = pakistan_railways_listing(source, now.date())
        elif source["method"] == "laos_mpwt":
            status, matches, note = laos_mpwt_listing(source, now.date())
        elif source["method"] == "bhutan_egp":
            status, matches, note = bhutan_listing(source)
        else:
            payload, final_url = get(source["url"])
            row["resolvedUrl"] = final_url
            if source["method"] == "feed":
                status, matches, note = read_feed(payload, source)
            elif source["method"] == "aiib":
                status, matches, note, row["catalogUrl"] = aiib_listing(payload, final_url, source, countries, now.date())
            elif source["method"] == "kiambu":
                status, matches, note = kiambu_listing(payload, final_url, source, now)
            elif source["method"] == "kenya_housing":
                status, matches, note = kenya_housing_listing(payload, final_url, source, now.date())
            else:
                status, matches, note = html_listing(payload, final_url, source)
    except requests.HTTPError as exc:
        code = exc.response.status_code
        status = "blocked" if code in {401, 403, 429} else "failed"
        matches, note = [], f"HTTP {code}. Official indexed or manual review may be necessary."
    except requests.exceptions.SSLError as exc:
        reason = "The server offered a TLS key below the collector’s security requirements." if "DH_KEY_TOO_SMALL" in str(exc) else "The secure TLS connection could not be validated."
        status, matches, note = "failed", [], reason
    except (requests.Timeout, requests.ConnectionError):
        status, matches, note = "failed", [], "Network connection failed or timed out."
    except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
        status, matches, note = "failed", [], clean(exc)[:220]
    row.update(result=status, limitation=note, matched=sum(
        "event" not in record and not record.get("_corroborationOnly") for record in matches))
    return row, matches


def active_status(record, now):
    if record["status"] != "OPEN":
        return record["status"]
    deadline = datetime.fromisoformat(record["deadline"])
    return "CLOSED" if deadline <= now else "OPEN"


def compare(previous, records):
    old = {record["id"]: record for record in previous}
    changes = []
    fields = ("status", "deadline", "reportedDeadline", "amendmentSummary", "notice", "tor", "documentDigest",
              "noticeDigest", "evidenceDigest", "sourceAlert", "linkedNotice", "corroboratingDigest", "officialOutcome",
              "projectProcurementDocuments")
    for record in records:
        before = old.get(record["id"])
        if before is None:
            changes.append({"id": record["id"], "title": record["title"], "kind": "Added", "fields": []})
            continue
        changed = [{"field": field, "before": before.get(field), "after": record.get(field)}
                   for field in fields if before.get(field) != record.get(field)]
        if changed:
            changes.append({"id": record["id"], "title": record["title"], "kind": "Updated", "fields": changed})
    return changes


def check_document(url):
    try:
        payload, _ = get(url)
        if payload.startswith(b"%PDF") or payload.startswith(b"PK\x03\x04"):
            return hashlib.sha256(payload).hexdigest()
    except (requests.RequestException, ValueError):
        return None
    return None


def watch_aiib_project(record):
    project_url = record.get("projectUrl", "")
    parsed = urlsplit(project_url)
    if parsed.hostname != "www.aiib.org" or not parsed.path.startswith("/en/projects/details/"):
        return None
    try:
        payload, resolved = get(project_url)
    except (requests.RequestException, ValueError):
        return {"error": "The AIIB project page could not be reached."}
    soup = BeautifulSoup(payload, "html.parser")
    if not re.search(r"PROJECT DOCUMENTS", soup.get_text(" ", strip=True), re.I):
        return {"error": "The AIIB project page did not return its document index."}
    documents = {}
    for link in soup.select("a[href]"):
        label = clean(link.get_text(" ", strip=True))
        if not re.match(r"procurement plans?|general procurement notice|specific procurement notice|"
                        r"request for expressions? of interest|contract award notice|procurement addendum", label, re.I):
            continue
        url = urljoin(resolved, link["href"])
        if urlsplit(url).scheme == "https" and urlsplit(url).hostname == parsed.hostname and url != resolved:
            documents[url] = label
    return {"documents": [{"label": label, "url": url} for url, label in sorted(documents.items())]}


def check_notice(record):
    if record.get("apiNoticeId"):
        try:
            payload, _ = get(record["additional"])
            rows = json.loads(payload).get("procnotices") or []
            row = next((row for row in rows if row["id"] == record["apiNoticeId"]), None)
            if not row:
                return None, "Official API record did not appear in this run."
            contents = display_text(row.get("notice_text"))
            digest = fingerprint(contents)
            if row.get("notice_status") != "Published":
                return digest, "The indexed publication status differs from the reviewed notice."
            if record["marker"].casefold() not in contents.casefold():
                return digest, "The reviewed closing text is missing from the current notice. Check for a revision."
            indexed_date = clean(row.get("submission_deadline_date"))[:10]
            if indexed_date != record.get("deadline", "")[:10]:
                return digest, "The indexed closing date differs from the reviewed REOI. Check the current notice."
            return digest, None
        except (requests.RequestException, ValueError):
            return None, "The scheduled collector could not recheck the official API record."
    if not record.get("marker"):
        return check_document(record["notice"]), None
    try:
        payload, _ = get(record["notice"])
    except (requests.RequestException, ValueError):
        return None, "The scheduled collector could not recheck the official notice."
    soup = BeautifulSoup(payload, "html.parser")
    main = soup.find("main") or soup.find("article") or soup.body
    if not main:
        return None, "The official notice returned no readable publication content."
    notice_text = main.get_text(" ", strip=True)
    digest = fingerprint(notice_text)
    if record["marker"].casefold() not in notice_text.casefold():
        return digest, "The reviewed closing text is missing from the current notice. Check for a revision."
    return digest, None


def describe(source):
    source["access"] = {
        "worldbank": "Public JSON API", "listing": "Public listing HTTP request",
        "bppa": "Public BPPA listing and notice details",
        "kenya_housing": "Public department tender cards and document links",
        "epads": "Federal open procurement table filtered to consultancy",
        "ppra_epms": "Federal PPRA tender table filtered to consultancy",
        "pakistan_railways": "Pakistan Railways public tender table, grouped by package reference",
        "bhutan_egp": "Public live service search and original e-GP notices",
        "aiib": "AIIB public procurement catalogue linked from its listing",
        "kiambu": "Kiambu County tender rows and linked EOI PDFs",
        "laos_mpwt": "Laos public MPWT procurement cards, with inline images discarded during download",
        "portal": "Portal access probe", "agency": "Agency access probe",
        "discovery": "Discovery only", "feed": "Public RSS or Atom",
    }[source["method"]]
    source["pagination"] = {"worldbank": "50 per page by country; up to six pages", "bppa": "Up to four pages",
                            "feed": "Current feed payload", "listing": "First page only",
                            "aiib": "Full data file; target-market EOI review window of 120 days",
                            "kiambu": "Published county listing and up to eight pages per in-date EOI PDF",
                            "laos_mpwt": "All categories in the public ongoing procurement listing",
                            "kenya_housing": "Tender cards in the current public listing",
                            "epads": "Up to five federal consultancy listing pages",
                            "ppra_epms": "Up to five PPRA consultancy listing pages",
                            "pakistan_railways": "First four buyer listing pages",
                            "bhutan_egp": "Up to five pages of public live service results"}.get(source["method"], "Manual or unconfirmed")
    source["attachments"] = "Verify documents in exact notice or procurement portal."
    source["amendments"] = "Look up package reference on the buyer's listing and designated donor portal."
    return source


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def export_csv(path, records, labels, fields):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(fields)
        for record in records:
            cells = [str(labels.get(record["market"], record["market"]) if key == "market"
                         else record.get(key, "") or "") for key in fields]
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in cells])


def markdown_text(value):
    return re.sub(r"([\\`*_\[\]~|])", r"\\\1", escape(clean(value), quote=False))


def markdown_link(label, url):
    if not url:
        return ""
    try:
        target = urlsplit(url)
    except ValueError:
        return ""
    if target.scheme != "https" or not target.hostname or target.username:
        return ""
    return f"[{label}](<{quote(url, safe=':/?&=%#@+;,!$')}>)"


def morning_brief(report):
    counts = report["run"]["counts"]
    finished = datetime.fromisoformat(report["run"]["finished"]).astimezone(UTC)
    nepal = finished + timedelta(hours=5, minutes=45)
    lines = [
        "# Soil Test Opportunity Desk",
        "",
        f"Latest collection completed {nepal:%d %b %Y at %H:%M} Nepal time.",
        "",
        f"**Coverage** · {counts['attempted']} checks attempted across {counts['registered']} registered listings and entry points. "
        f"{counts['checked']} distinct sources yielded searchable material, and {counts['failures']} checks failed or were blocked.",
        "",
        "[Source coverage log](coverage.csv) · [Full opportunity register](opportunities.csv) · "
        "[GitHub Actions runs](https://github.com/rohitbogati/soil-test-opportunity-desk/actions/workflows/monitor.yml)",
    ]
    records = report["records"]
    headings = (
        ("Open assignments", {"OPEN"}),
        ("Upcoming packages and project pipeline", {"UPCOMING PACKAGE", "PROJECT PIPELINE"}),
        ("Review queue", {"UNVERIFIED LEAD", "SUBCONSULTING LEAD"}),
    )
    for heading, statuses in headings:
        lines.extend(["", f"## {heading}", ""])
        matching = [record for record in records if record["status"] in statuses]
        if not matching:
            lines.append("No verified relevant opportunity found in the sources checked."
                         if statuses == {"OPEN"} else "No records in this group.")
        for record in matching:
            title = markdown_text(record["title"])
            country = markdown_text(report["countries"].get(record["market"], "Market unconfirmed"))
            status = markdown_text(record["status"])
            timing = (record.get("localDeadline") or record.get("forecast")
                      or (f"Reported date {record['reportedDeadline']}" if record.get("reportedDeadline") else "Date not verified"))
            if record.get("deadline"):
                deadline = datetime.fromisoformat(record["deadline"]).astimezone(UTC) + timedelta(hours=5, minutes=45)
                timing += f" ({deadline:%d %b %Y, %H:%M} Nepal time)"
            lines.extend([f"### {country} · {title}", "",
                          f"**{status}** · {markdown_text(timing)}",
                          "", markdown_text(record.get("scope") or "See the official notice.")])
            if record.get("amendmentSummary"):
                lines.extend(["", f"**Deadline amendment** · {markdown_text(record['amendmentSummary'])}"])
            if record.get("eligibilityEvidence") and record["status"] in {"OPEN", "UNVERIFIED LEAD", "SUBCONSULTING LEAD"}:
                lines.extend(["", f"**Participation** · {markdown_text(record['eligibilityEvidence'])}"])
            if record["status"] == "OPEN" and record.get("torStatus") and not record.get("tor"):
                lines.extend(["", f"**TOR access** · {markdown_text(record['torStatus'])}"])
            if record.get("sourceAlert"):
                lines.extend(["", f"**Check before acting** · {markdown_text(record['sourceAlert'])}"])
            links = [markdown_link(label, record.get(key)) for label, key in (
                ("Official notice", "notice"), ("TOR", "tor"), ("Parent project", "projectUrl"))]
            lines.extend(["", " · ".join(link for link in links if link), ""])
    lines.extend(["", "## Changes since the previous collection", ""])
    current = {record["id"]: record for record in records}
    if not report["changes"]:
        lines.append("No changes recorded.")
    for change in report["changes"]:
        record = current.get(change["id"], {})
        fields = [field["field"] for field in change["fields"]]
        detail = " · " + markdown_text(", ".join(fields)) if fields else ""
        lines.append(f"- {markdown_text(change['kind'])} · {markdown_text(change['title'])}{detail} ["
                     f"{markdown_text(record.get('status', 'See register'))}]")
    return "\n".join(lines).rstrip() + "\n"


def summarize(coverage, sources):
    return {"domains": len({urlsplit(source["url"]).hostname.lower().removeprefix("www.") for source in sources}),
            "registered": len(sources), "attempted": len(coverage),
            "checked": len({row["id"] for row in coverage if row["result"] == "checked"}),
            "checkedRuns": sum(row["result"] == "checked" for row in coverage),
            "failures": sum(row["result"] in {"blocked", "failed"} for row in coverage),
            "manual": sum(row["result"] in {"manual", "discovery"} for row in coverage)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DATA)
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    previous_path = output / "dashboard.json"
    previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.exists() else {}
    config = json.loads((ROOT / "config/sources.json").read_text(encoding="utf-8"))
    research_path = ROOT / "config/research.json"
    research = json.loads(research_path.read_text(encoding="utf-8")) if research_path.exists() else {}
    countries, sources = config["countries"], list(map(describe, config["sources"]))
    started = datetime.now(UTC)
    tasks = [(source, market) for source in sources for market in
             (countries if source["method"] == "worldbank" else [source["market"]])]
    old_coverage = {row["key"]: row for row in previous.get("coverage", [])}
    coverage, candidates, outcomes = [], {}, {}
    with ThreadPoolExecutor(max_workers=12) as executor:
        nepal_now = started.astimezone(timezone(timedelta(hours=5, minutes=45)))
        jobs = executor.map(lambda task: check(task, countries, nepal_now), tasks)
        for row, matches in jobs:
            prior = old_coverage.get(row["key"], {})
            row["lastSuccessful"] = row["lastAttempted"] if row["result"] == "checked" else prior.get("lastSuccessful")
            coverage.append(row)
            for record in matches:
                if "event" in record:
                    key = package_key(record)
                    previous_outcome = outcomes.get(key)
                    if not previous_outcome or (record["publication"], record["notice"]) > (
                            previous_outcome["publication"], previous_outcome["notice"]):
                        outcomes[key] = record
                    continue
                record["lastSeen"] = row["lastAttempted"]
                old_candidate = candidates.get(record["id"], {})
                if (not old_candidate or record.get("publication", "") > old_candidate.get("publication", "")
                        or (record.get("publication", "") == old_candidate.get("publication", "") and row["method"] != "epads")):
                    candidates[record["id"]] = record
            print(f"{row['market']:3} {row['result']:9} {row['agency']} ({row['matched']})", flush=True)
    for record in previous.get("records", []):
        if (record["id"].startswith("lead-") and record["id"] not in candidates and record.get("lastSeen")
                and not INDIVIDUAL.search(record["title"])):
            age = started - datetime.fromisoformat(record["lastSeen"])
            if record.get("officialOutcome"):
                candidates[record["id"]] = record
            elif record.get("verificationMethod") and record.get("deadline") and datetime.fromisoformat(record["deadline"]) <= started:
                candidates[record["id"]] = carry_candidate(record, started)
            elif age < timedelta(days=14) and record["sourceId"] in {source["id"] for source in sources}:
                candidates[record["id"]] = carry_candidate(record, started)
    curated = research.get("records", [])
    exclusions = research.get("exclusions", [])
    suppress = curated + exclusions
    candidate_matches = {(item["market"], normalized(item["reference"])) for item in suppress
                         if item.get("reference") and not item.get("dedupeByProject")}
    project_matches = {package_key(item) for item in suppress if item.get("reference") and item.get("dedupeByProject")}
    candidate_urls = {slug_url(url) for item in suppress
                      for url in (item.get("notice") or item.get("url"), item.get("additional")) if url}
    old_records = {record["id"]: record for record in previous.get("records", [])}
    worldbank_url = next((source["url"] for source in sources if source["method"] == "worldbank"), "")
    today = (started + timedelta(hours=5, minutes=45)).date().isoformat()
    if worldbank_url:
        unreviewed = [item for item in candidates.values()
                      if "_wbDeadline" in item and (item["market"], normalized(item["reference"])) not in candidate_matches
                      and package_key(item) not in project_matches
                      and slug_url(item["notice"]) not in candidate_urls]
        with ThreadPoolExecutor(max_workers=4) as executor:
            confirmed = executor.map(lambda item: verify_worldbank_candidate(
                item, worldbank_url, countries[item["market"]], started), unreviewed)
            for item in confirmed:
                candidates[item["id"]] = item
    with ThreadPoolExecutor(max_workers=6) as executor:
        checks = executor.map(lambda record: (check_notice(record),
                                             check_document(record["tor"]) if record.get("tor") else None,
                                             watch_worldbank(record, worldbank_url, countries.get(record["market"], ""), today)
                                             if worldbank_url else None, watch_aiib_project(record)), curated)
        for item, ((notice_digest, alert), digest, index, project_check) in zip(curated, checks, strict=True):
            old = old_records.get(item["id"], {})
            if project_check:
                if "documents" in project_check:
                    item["projectProcurementDocuments"] = project_check["documents"]
                    item["projectProcurementCheckedAt"] = started.isoformat(timespec="seconds")
                else:
                    item["projectProcurementError"] = project_check["error"]
                    for field in ("projectProcurementDocuments", "projectProcurementCheckedAt"):
                        if field in old:
                            item[field] = old[field]
            if index:
                item["packageIndexAttemptedAt"] = started.isoformat(timespec="seconds")
                if index.get("error"):
                    item["packageIndexCheckedAt"] = old.get("packageIndexCheckedAt")
                    item["packageIndexUrl"] = old.get("packageIndexUrl")
                    item["packageIndexResult"] = index["error"]
                else:
                    item["packageIndexCheckedAt"] = started.isoformat(timespec="seconds")
                    item["packageIndexUrl"] = index["url"]
                    item["packageIndexResult"] = index["note"]
                    for event in index["outcomes"]:
                        key = package_key(event)
                        prior = outcomes.get(key)
                        if not prior or (event["publication"], event["notice"]) > (prior["publication"], prior["notice"]):
                            outcomes[key] = event
            if notice_digest:
                previous_digest = old.get("noticeDigest")
                if previous_digest and notice_digest != previous_digest and not alert:
                    alert = "Official notice content changed. Recheck deadlines, eligibility and attachments."
                item["noticeCheckedAt"] = started.isoformat(timespec="seconds")
                item["noticeDigest"] = notice_digest
            elif old.get("noticeDigest"):
                item["noticeDigest"] = old["noticeDigest"]
                item["noticeCheckedAt"] = old.get("noticeCheckedAt")
            if not alert and old.get("sourceAlert") and old.get("verifiedAt") == item.get("verifiedAt"):
                if old.get("sourceAlert") in {"Official notice content changed. Recheck deadlines, eligibility and attachments.",
                                              "The linked TOR changed. Compare versions before use."}:
                    alert = old["sourceAlert"]
            if item.get("tor"):
                if digest and old.get("documentDigest") and digest != old["documentDigest"]:
                    alert = "The linked TOR changed. Compare versions before use."
                item["documentDigest"] = digest or old.get("documentDigest")
                item["torCheckedAt"] = started.isoformat(timespec="seconds") if digest else old.get("torCheckedAt")
                item["torReachable"] = digest is not None
            item["status"] = active_status(item, started)
            if item.get("additional") and item.get("deadline"):
                corroboration = next((record for record in candidates.values()
                                      if (record.get("notice") == item["additional"] or
                                          (record.get("market") == item["market"] and record.get("corroboratingDates") and
                                           normalized(record.get("reference", "")) == normalized(item.get("reference", ""))))
                                      and not record.get("stale")), None)
                if corroboration:
                    item["corroboratingDigest"] = corroboration["evidenceDigest"]
                    dates = corroboration.get("corroboratingDates", [corroboration["reportedDeadline"]])
                    if corroboration.get("amendmentCandidates"):
                        item["amendmentCandidates"] = corroboration["amendmentCandidates"]
                    if any(date != item["deadline"][:10] for date in dates):
                        alert = "A second official publication shows a closing date that differs from the reviewed REOI."
                    elif corroboration.get("amendmentCandidates"):
                        alert = alert or "The department listing includes an amendment for this reference. Check the signed document."
                    elif old.get("corroboratingDigest") and old["corroboratingDigest"] != item["corroboratingDigest"]:
                        alert = alert or "The second official publication changed. Check its corrigendum section."
                elif old.get("corroboratingDigest"):
                    item["corroboratingDigest"] = old["corroboratingDigest"]
            if item["status"] in {"UPCOMING PACKAGE", "PROJECT PIPELINE"} and item.get("reference"):
                related = next((record for record in candidates.values()
                                if record["market"] == item["market"] and record.get("reference")
                                and (not item.get("dedupeByProject") or package_key(record) == package_key(item))
                                and normalized(record["reference"]) == normalized(item["reference"])
                                and "expression of interest" in record.get("stage", "").casefold()), None)
                if related:
                    item["linkedNotice"] = related["notice"]
                    alert = "The official index found an EOI with this reference. Check it before changing the package status."
                elif index and index.get("notice") and index["notice"][0] > (item.get("publication") or ""):
                    item["linkedNotice"] = index["notice"][1]
                    alert = "The official index found an EOI for this package. Check it before changing the package status."
                elif old.get("linkedNotice"):
                    item["linkedNotice"] = old["linkedNotice"]
                    alert = alert or "An EOI was previously found for this package. Check its current status."
            elif item["status"] == "OPEN" and index and index.get("notice") and index["notice"][0] > (item.get("publication") or ""):
                item["linkedNotice"] = index["notice"][1]
                alert = "A newer official EOI was indexed for this package. Recheck the current deadline."
                item["status"] = "UNVERIFIED LEAD"
            if alert:
                item["sourceAlert"] = alert
                if item["status"] == "OPEN" and ("differs" in alert or "missing" in alert):
                    item["status"] = "UNVERIFIED LEAD"
    records = curated + [item for item in candidates.values()
                         if not item.pop("_corroborationOnly", False)
                         and (item["market"], normalized(item.get("reference", ""))) not in candidate_matches
                         and package_key(item) not in project_matches
                         and slug_url(item["notice"]) not in candidate_urls
                         and (item.get("officialOutcome") or item["status"] == "CLOSED" or package_key(item) in outcomes
                              or not item.get("reportedDeadline") or item["reportedDeadline"] >= today)]
    records = [apply_outcome(item, old_records.get(item["id"], {}), outcomes) for item in records]
    records.sort(key=lambda item: (item["status"], item.get("deadline") or "9999", item["title"].casefold()))
    changes = compare(previous.get("records", []), records)
    counts = summarize(coverage, sources)
    finished = datetime.now(UTC).isoformat(timespec="seconds")
    run = {"started": started.isoformat(timespec="seconds"), "finished": finished, "counts": counts,
           "changes": len(changes), "records": len(records)}
    report = {"run": run, "countries": countries, "coverage": coverage, "records": records, "changes": changes,
              "exclusions": exclusions,
              "history": [run, *previous.get("history", [])[:29]]}
    write_json(previous_path, report)
    export_csv(output / "opportunities.csv", records, countries,
               ("id", "market", "title", "project", "reference", "scope", "buyer", "funding", "status",
                "publication", "deadline", "localDeadline", "reportedDeadline", "eligibility", "priority",
                "notice", "tor", "projectUrl", "searchTerms", "manual", "verifiedAt",
                "amendmentSummary", "additional", "eligibilityEvidence", "torStatus", "shortlistUrl"))
    export_csv(output / "coverage.csv", coverage, {**countries, "ALL": "Shared sources"},
               ("market", "agency", "url", "access", "language", "pagination", "attachments", "amendments", "sourceGuide", "manualPath",
                "lastAttempted", "lastSuccessful", "result", "matched", "limitation", "catalogUrl"))
    (output / "morning-brief.md").write_text(morning_brief(report), encoding="utf-8")
    print(counts, flush=True)


if __name__ == "__main__":
    main()
