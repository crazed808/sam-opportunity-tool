"""Enrichment and transparent scoring for SAM.gov opportunities.

The analyzer is deliberately evidence-first. It reports payment amounts only
when present in the API record or extracted document text, and marks missing
amounts instead of inventing estimates. PDF extraction is text-only; scanned
image PDFs require a separate authorized OCR workflow.
"""

from __future__ import annotations

import html
import io
import json
import math
import re
from datetime import date, datetime, timezone
from typing import Any

from .sam_client import SAMGovClient, SAMGovError, SAMOpportunitySearch


_MAX_SUMMARY_CHARS = 1_200
_MAX_TEXT_EXCERPT_CHARS = 6_000
_MONEY_TOKEN = r"(?:\$|USD\s*)?\s*(\d[\d,]*(?:\.\d+)?)\s*(billion|million|thousand|bn|m|k)?"
_AMOUNT_CONTEXT_RE = re.compile(
    rf"(?is)(estimated(?:\s+(?:total|contract|annual))?\s+(?:contract\s+)?value|"
    rf"estimated\s+(?:total\s+)?amount|government\s+estimate|igce|"
    rf"contract\s+(?:ceiling|value|amount|price)|"
    rf"ceiling(?:\s+(?:amount|price|value))?|"
    rf"maximum(?:\s+contract)?\s+(?:amount|value)|"
    rf"not[-\s]+to[-\s]+exceed|total\s+(?:estimated\s+)?contract\s+value|"
    rf"total\s+(?:contract\s+)?(?:cost|price)|"
    rf"total\s+projected\s+value|potential\s+award\s+value|"
    rf"anticipated\s+(?:contract\s+)?value|up\s+to)"
    rf".{{0,60}}?({_MONEY_TOKEN})"
)
_SECURITY_TERMS = re.compile(
    r"\b(?:security clearance|secret clearance|top secret|classified|cui|fedramp|"
    r"fisma|itar|controlled unclassified)\b",
    re.IGNORECASE,
)
_PRICING_FIELDS_RE = re.compile(
    r"\b(?:unit|total|line\s+item)\s+(?:price|cost)\b|\bquote submission\b",
    re.IGNORECASE,
)
_COMPLEXITY_TERMS = re.compile(
    r"\b(?:incumbent|brand name|sole source|onsite|on-site|travel required|"
    r"mandatory site visit|past performance|key personnel)\b",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>\"]+")
_QUOTE_SYSTEM_PATTERNS = (
    ("GSA eBuy", re.compile(r"\b(?:GSA\s+)?eBuy\b", re.IGNORECASE)),
    ("PIEE", re.compile(r"\bPIEE\b", re.IGNORECASE)),
    ("FedConnect", re.compile(r"\bFedConnect(?:\s+Portal)?\b", re.IGNORECASE)),
    ("SAM.gov", re.compile(r"\bSAM\.gov\b", re.IGNORECASE)),
    ("WAWF", re.compile(r"\b(?:WAWF|Wide Area Workflow)\b", re.IGNORECASE)),
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = re.sub(r"<[^>]+>", " ", html.unescape(value))
    return re.sub(r"\s+", " ", value).strip()


def description_text(raw: str) -> str:
    """Extract human-readable text from SAM's JSON description response."""

    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return _clean_text(raw)
    if isinstance(payload, str):
        return _clean_text(payload)
    if isinstance(payload, dict):
        for key in ("description", "content", "text", "noticeDescription"):
            text = _clean_text(payload.get(key))
            if text:
                return text
    return _clean_text(raw)


def extract_pdf_text(content: bytes, *, max_pages: int = 100) -> tuple[str, int, str | None]:
    """Return extracted text, page count, and an optional extraction error."""

    if not content.startswith(b"%PDF"):
        return "", 0, "not_pdf"
    try:
        from pypdf import PdfReader
    except ImportError:
        return "", 0, "pypdf_not_installed"

    try:
        reader = PdfReader(io.BytesIO(content))
        pages = len(reader.pages)
        text_parts: list[str] = []
        for index, page in enumerate(reader.pages):
            if index >= max_pages:
                break
            text = page.extract_text() or ""
            if text:
                text_parts.append(text)
        text = _clean_text(" ".join(text_parts))
        if not text:
            return "", pages, "no_embedded_text"
        return text, pages, None
    except Exception as exc:  # PDF parsers raise several library-specific errors.
        return "", 0, type(exc).__name__


def _parse_money(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value >= 0 else None
    if not isinstance(value, str):
        return None
    match = re.search(_MONEY_TOKEN, value, re.IGNORECASE)
    if not match:
        return None
    amount = float(match.group(1).replace(",", ""))
    multiplier = (match.group(2) or "").lower()
    amount *= {
        "k": 1_000,
        "thousand": 1_000,
        "m": 1_000_000,
        "million": 1_000_000,
        "bn": 1_000_000_000,
        "billion": 1_000_000_000,
    }.get(multiplier, 1)
    return amount


def payment_amount(opportunity: dict[str, Any], document_text: str) -> dict[str, Any]:
    """Find a reported amount and preserve its evidence source."""

    award = opportunity.get("award")
    if isinstance(award, dict):
        amount = _parse_money(award.get("amount"))
        if amount is not None:
            return {
                "amount": amount,
                "currency": "USD",
                "source": "SAM.gov award.amount",
                "confidence": "high",
                "status": "reported_award",
            }

    pricing_fields_present = bool(_PRICING_FIELDS_RE.search(document_text))
    candidates: list[tuple[float, str]] = []
    for match in _AMOUNT_CONTEXT_RE.finditer(document_text):
        amount = _parse_money(match.group(2))
        explicit_currency = "$" in match.group(0) or bool(re.search(r"\bUSD\b", match.group(0), re.IGNORECASE))
        explicit_scale = bool(match.group(3))
        is_calendar_year = (
            amount is not None and amount.is_integer() and 1900 <= amount <= 2100
        )
        if (
            amount is not None
            and amount >= 1_000
            and not is_calendar_year
            and (explicit_currency or explicit_scale)
        ):
            candidates.append((amount, match.group(1).strip()))
    if candidates:
        amount, label = max(candidates)
        return {
            "amount": amount,
            "currency": "USD",
            "source": f"document text: {label}",
            "confidence": "medium",
            "status": "reported_document",
            "pricing_fields_present": pricing_fields_present,
        }
    return {
        "amount": None,
        "currency": "USD",
        "source": None,
        "confidence": "unknown",
        "status": "not_reported",
        "pricing_fields_present": pricing_fields_present,
        "note": (
            "Pricing fields were present but no amount was filled in."
            if pricing_fields_present
            else "No contract amount found in the SAM record or extracted PDF text."
        ),
    }


def normalize_contacts(opportunity: dict[str, Any]) -> list[dict[str, str]]:
    contacts: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    raw_contacts = opportunity.get("pointOfContact", [])
    if not isinstance(raw_contacts, list):
        return contacts
    for raw in raw_contacts:
        if not isinstance(raw, dict):
            continue
        contact = {
            "type": _clean_text(raw.get("type")),
            "name": _clean_text(raw.get("fullName") or raw.get("fullname")),
            "email": _clean_text(raw.get("email")),
            "phone": _clean_text(raw.get("phone")),
            "title": _clean_text(raw.get("title")),
        }
        key = (contact["name"], contact["email"], contact["phone"])
        if any(contact.values()) and key not in seen:
            seen.add(key)
            contacts.append(contact)
    return contacts

def extract_quote_channels(
    opportunity: dict[str, Any],
    source_text: str,
) -> list[dict[str, str]]:
    """Extract contactable quote systems and submission channels with evidence."""

    channels: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, label: str, value: str, source: str) -> None:
        key = (kind, value.casefold())
        if key not in seen:
            seen.add(key)
            channels.append(
                {"kind": kind, "label": label, "value": value, "source": source}
            )

    ui_link = opportunity.get("uiLink")
    if isinstance(ui_link, str) and ui_link:
        add("portal", "SAM.gov listing", ui_link, "SAM.gov opportunity record")

    for label, pattern in _QUOTE_SYSTEM_PATTERNS:
        if pattern.search(source_text):
            add("system", label, label, "SAM.gov description/PDF text")

    for email in _EMAIL_RE.findall(source_text):
        add("email", "Email submission/contact", email, "SAM.gov description/PDF text")

    for raw_url in _URL_RE.findall(source_text):
        url = raw_url.rstrip(".,;:)]}>")
        nearby = source_text[max(0, source_text.find(raw_url) - 100) : source_text.find(raw_url) + len(raw_url) + 100].casefold()
        if any(term in nearby for term in ("submit", "quote", "proposal", "offer", "portal", "ebuy", "piee", "fedconnect")):
            add("portal", "Submission portal", url, "SAM.gov description/PDF text")
    return channels


def supplier_evidence(
    opportunity: dict[str, Any],
    award_records: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return awarded-supplier evidence when an award notice is available."""

    evidence: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in [opportunity, *(award_records or [])]:
        award = record.get("award")
        if not isinstance(award, dict):
            continue
        awardee = award.get("awardee")
        if not isinstance(awardee, dict):
            continue
        name = _clean_text(awardee.get("name"))
        uei = _clean_text(awardee.get("ueiSAM") or awardee.get("uei"))
        if not name and not uei:
            continue
        location = awardee.get("location")
        raw_contact = awardee.get("contact") or awardee.get("pointOfContact")
        if isinstance(raw_contact, list):
            raw_contact = raw_contact[0] if raw_contact else {}
        contact = {}
        if isinstance(raw_contact, dict):
            contact = {
                "name": _clean_text(
                    raw_contact.get("fullName") or raw_contact.get("name")
                ),
                "email": _clean_text(raw_contact.get("email")),
                "phone": _clean_text(raw_contact.get("phone")),
            }
            contact = {key: value for key, value in contact.items() if value}
        evidence.append(
            {
                "name": name or "Unnamed awardee",
                "uei": uei,
                "award_number": _clean_text(award.get("number")),
                "award_amount": _parse_money(award.get("amount")),
                "award_date": _clean_text(award.get("date")),
                "location": location if isinstance(location, dict) else {},
                "contact": contact,
                "source_notice_id": record.get("noticeId"),
                "source_link": record.get("uiLink"),
            }
        )
    return evidence


def _summary(title: str, description: str, document_text: str) -> str:
    combined = _clean_text(description or document_text)
    if not combined:
        return title or "No description available."
    sentences = _SENTENCE_SPLIT_RE.split(combined)
    selected: list[str] = []
    total = 0
    for sentence in sentences:
        sentence = sentence.strip()
        if len(sentence) < 20:
            continue
        if total + len(sentence) + 1 > _MAX_SUMMARY_CHARS:
            break
        selected.append(sentence)
        total += len(sentence) + 1
        if len(selected) == 3:
            break
    return " ".join(selected) or combined[:_MAX_SUMMARY_CHARS]


def _deadline(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def score_opportunity(
    opportunity: dict[str, Any],
    *,
    document_text: str,
    payment: dict[str, Any],
    contacts: list[dict[str, str]],
    document_count: int,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Score an opportunity from evidence available in the listing.

    Components sum to 100: financial potential (40), execution ease (30),
    deadline runway (15), and information quality (15). This is a triage
    score, not a prediction of award probability or profit.
    """

    as_of = as_of or date.today()
    amount = payment.get("amount")
    if isinstance(amount, (int, float)) and amount >= 0:
        financial = min(40, round(10 + 10 * math.log10(1 + amount / 10_000)))
    else:
        financial = 8

    evidence = " ".join(
        str(value or "")
        for value in (
            opportunity.get("title"),
            opportunity.get("typeOfSetAsideDescription"),
            document_text,
        )
    )
    ease = 30
    flags: list[str] = []
    if _SECURITY_TERMS.search(evidence):
        ease -= 10
        flags.append("security_or_compliance_burden")
    complexity_hits = sorted({match.group(0).lower() for match in _COMPLEXITY_TERMS.finditer(evidence)})
    if complexity_hits:
        ease -= min(10, 3 * len(complexity_hits))
        flags.extend(f"complexity:{hit}" for hit in complexity_hits)
    ease = max(0, ease)

    deadline = _deadline(opportunity.get("responseDeadLine"))
    if deadline is None:
        runway = 3
        flags.append("deadline_unknown")
    else:
        days = (deadline.date() - as_of).days
        if days < 0:
            runway = 0
            flags.append("deadline_passed")
        elif days <= 7:
            runway = 6
            flags.append("deadline_within_7_days")
        elif days <= 21:
            runway = 11
        elif days <= 60:
            runway = 15
        else:
            runway = 10

    quality = 0
    if amount is not None:
        quality += 5
    if contacts:
        quality += 3
    if opportunity.get("description"):
        quality += 3
    if document_count:
        quality += 2
    if deadline:
        quality += 2

    total = financial + ease + runway + quality
    label = "high" if total >= 75 else "medium" if total >= 55 else "review"
    return {
        "total": total,
        "label": label,
        "financial_potential": financial,
        "execution_ease": ease,
        "deadline_runway": runway,
        "information_quality": quality,
        "flags": flags,
        "method": "evidence-based triage; not award probability or profit prediction",
    }


def enrich_opportunity(
    client: SAMGovClient,
    opportunity: dict[str, Any],
    *,
    max_attachments: int = 5,
    max_resource_bytes: int = 25_000_000,
    award_records: list[dict[str, Any]] | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Enrich one raw SAM record without discarding the source links."""

    raw_description = ""
    description_url = opportunity.get("description")
    if isinstance(description_url, str) and description_url:
        try:
            raw_description = client.fetch_description(description_url)
        except SAMGovError as exc:
            raw_description = f"Description retrieval failed: {type(exc).__name__}"
    description = description_text(raw_description)

    documents: list[dict[str, Any]] = []
    document_texts: list[str] = []
    resource_links = opportunity.get("resourceLinks", [])
    if not isinstance(resource_links, list):
        resource_links = []
    for url in [item for item in resource_links if isinstance(item, str)][:max_attachments]:
        document: dict[str, Any] = {"url": url, "bytes": 0, "pages": 0, "text_excerpt": ""}
        try:
            content = client.fetch_resource(url, max_bytes=max_resource_bytes)
            document["bytes"] = len(content)
            text, pages, error = extract_pdf_text(content)
            document["pages"] = pages
            document["text_excerpt"] = text[:_MAX_TEXT_EXCERPT_CHARS]
            if error:
                document["extraction_error"] = error
            if text:
                document_texts.append(text)
        except SAMGovError as exc:
            document["extraction_error"] = type(exc).__name__
        documents.append(document)

    document_text = _clean_text(" ".join(document_texts))
    combined_text = _clean_text(" ".join((description, document_text)))
    contacts = normalize_contacts(opportunity)
    quote_channels = extract_quote_channels(opportunity, combined_text)
    suppliers = supplier_evidence(opportunity, award_records)
    payment = payment_amount(opportunity, combined_text)
    score = score_opportunity(
        opportunity,
        document_text=combined_text,
        payment=payment,
        contacts=contacts,
        document_count=len(documents),
        as_of=as_of,
    )
    deadline = _deadline(opportunity.get("responseDeadLine"))
    return {
        "notice_id": opportunity.get("noticeId"),
        "title": opportunity.get("title") or "Untitled opportunity",
        "solicitation_number": opportunity.get("solicitationNumber"),
        "type": opportunity.get("type"),
        "base_type": opportunity.get("baseType"),
        "posted_date": opportunity.get("postedDate"),
        "response_deadline": deadline.isoformat() if deadline else opportunity.get("responseDeadLine"),
        "naics_codes": opportunity.get("naicsCodes") or (
            [opportunity.get("naicsCode")] if opportunity.get("naicsCode") else []
        ),
        "classification_code": opportunity.get("classificationCode"),
        "set_aside": opportunity.get("typeOfSetAsideDescription") or opportunity.get("typeOfSetAside"),
        "organization": opportunity.get("fullParentPathName") or opportunity.get("department"),
        "place_of_performance": opportunity.get("placeOfPerformance"),
        "contacts": contacts,
        "government_contacts": contacts,
        "quote_channels": quote_channels,
        "supplier_evidence": suppliers,
        "supplier_status": "awardee_listed" if suppliers else "pre_award_no_supplier_list",
        "payment": payment,
        "summary": _summary(str(opportunity.get("title") or ""), description, document_text),
        "description_text_excerpt": description[:_MAX_TEXT_EXCERPT_CHARS],
        "documents": documents,
        "ui_link": opportunity.get("uiLink"),
        "description_link": description_url,
        "score": score,
    }


def analyze_opportunities(
    client: SAMGovClient,
    search: SAMOpportunitySearch,
    *,
    max_records: int | None = None,
    max_attachments: int = 5,
    max_resource_bytes: int = 25_000_000,
    include_awards: bool = False,
    max_award_lookups: int = 100,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Retrieve, enrich, score, and rank opportunities."""

    opportunities = list(client.iter_opportunities(search, max_records=max_records))
    award_records_by_solnum: dict[str, list[dict[str, Any]]] = {}
    if include_awards:
        if max_award_lookups < 0:
            raise ValueError("max_award_lookups cannot be negative")
        solnums = list(
            dict.fromkeys(
                str(record.get("solicitationNumber")).strip()
                for record in opportunities
                if record.get("solicitationNumber")
            )
        )[:max_award_lookups]
        for solnum in solnums:
            award_search = SAMOpportunitySearch(
                search.posted_from,
                max(search.posted_to, date.today()),
                filters={"ptype": "a", "solnum": solnum},
            )
            try:
                award_records_by_solnum[solnum] = list(
                    client.iter_opportunities(award_search, max_records=100)
                )
            except SAMGovError:
                continue

    rows = [
        enrich_opportunity(
            client,
            opportunity,
            max_attachments=max_attachments,
            max_resource_bytes=max_resource_bytes,
            award_records=award_records_by_solnum.get(
                str(opportunity.get("solicitationNumber")).strip(), []
            ),
            as_of=as_of,
        )
        for opportunity in opportunities
    ]
    rows.sort(key=lambda row: (row["score"]["total"], row.get("response_deadline") or ""), reverse=True)
    return rows
