"""Public-web supplier discovery and review-only RFQ drafting.

This module never sends messages or submits web forms. It searches public web
results, optionally reads public HTTPS pages, and preserves source evidence so
a human can review candidates before contacting them.
"""

from __future__ import annotations

import base64
import html
import ipaddress
import re
import textwrap
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests

from .business_model import BusinessProfile, calculate_quote_economics


_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
_NSN_RE = re.compile(r"\b(?:NSN|NIIN)\s*[:#-]?\s*(\d{4}[-\s]?\d{2}[-\s]?\d{3}[-\s]?\d{4}|\d{9})\b", re.IGNORECASE)
_PART_NUMBER_RE = re.compile(
    r"\b(?:part(?:\s+number)?|p/n|model(?:\s+number)?)\s*[:#-]?\s*([A-Z0-9][A-Z0-9./_-]{2,})\b",
    re.IGNORECASE,
)
_QUANTITY_RE = re.compile(
    r"(?:(?:quantity|qty|amount|each|ea)\s*[:#-]?\s*(?P<prefix>\d[\d,]*)\b|(?P<suffix>\d[\d,]*)\s*(?:each|ea)\b)",
    re.IGNORECASE,
)
_REQUIREMENT_RE = re.compile(
    r"(?is)\b(?:provide|furnish|supply|deliver|manufacture|repair|replace|purchase|quote|rfq|"
    r"part number|model number|nsn|quantity|requirement|line item|brand name)\b"
)
_ITEM_SIGNAL_RE = re.compile(
    r"(?is)\b(?:nsn|niin|part number|p/n|model number|quantity|qty|line item|brand name|"
    r"deliver(?:y)?|unit price|unit cost|item description)\b"
)
_BOILERPLATE_RE = re.compile(
    r"(?is)\b(?:this solicitation is|quoter agrees|calendar days|terms and conditions|"
    r"the government reserves|applicable clauses|submission instructions)\b"
)
_PROVIDER_RE = re.compile(
    r"\b(?:manufacturer|manufacturing|supplier|distributor|industrial|equipment|"
    r"products|services|contractor|solutions|sales|rfq|quote|training|repair)\b",
    re.IGNORECASE,
)
_US_RE = re.compile(
    r"\b(?:made in the united states|made in usa|u\.s\.-based|us-based|united states|usa|american manufacturer)\b",
    re.IGNORECASE,
)
_CONTACT_LINK_RE = re.compile(r"(?:contact|sales|quote|rfq|request[-_ ]?quote|estimating|customer[-_ ]?service)", re.IGNORECASE)
_STOPWORDS = {
    "about", "after", "and", "are", "for", "from", "government", "manufacturer",
    "needed", "opportunity", "part", "provide", "request", "small", "that", "the",
    "this", "total", "with", "quote", "quotes", "supplier", "solicitation",
}


class SupplierDiscoveryError(RuntimeError):
    """Raised when a public-web discovery request cannot be completed safely."""


class SupplierSearcher(Protocol):
    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        ...

    def fetch_page(self, url: str) -> dict[str, Any]:
        ...


class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._anchor: dict[str, str] | None = None
        self._anchor_text: list[str] = []
        self._snippet: list[str] | None = None

    @staticmethod
    def _classes(attrs: list[tuple[str, str | None]]) -> set[str]:
        return set((dict(attrs).get("class") or "").split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = self._classes(attrs)
        values = dict(attrs)
        if tag == "a" and "result__a" in classes and values.get("href"):
            self._anchor = {"url": values["href"] or ""}
            self._anchor_text = []
        elif "result__snippet" in classes:
            self._snippet = []

    def handle_data(self, data: str) -> None:
        if self._anchor is not None:
            self._anchor_text.append(data)
        if self._snippet is not None:
            self._snippet.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._anchor is not None:
            result = dict(self._anchor)
            result["title"] = " ".join("".join(self._anchor_text).split())
            self.results.append(result)
            self._anchor = None
            self._anchor_text = []
        elif self._snippet is not None and tag in {"div", "a"}:
            if self.results:
                self.results[-1]["snippet"] = " ".join("".join(self._snippet).split())
            self._snippet = None



class _BingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._result: dict[str, str] | None = None
        self._heading = False
        self._snippet = False
        self._anchor: dict[str, str] | None = None
        self._buffer: list[str] = []

    @staticmethod
    def _classes(attrs: list[tuple[str, str | None]]) -> set[str]:
        return set((dict(attrs).get("class") or "").split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = self._classes(attrs)
        values = dict(attrs)
        if tag == "li" and "b_algo" in classes:
            self._result = {}
        elif self._result is not None and tag == "h2":
            self._heading = True
        elif self._result is not None and tag == "a" and self._heading and values.get("href"):
            self._anchor = {"url": values["href"] or ""}
            self._buffer = []
        elif self._result is not None and tag == "p":
            self._snippet = True
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._anchor is not None or self._heading or self._snippet:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._anchor is not None:
            self._anchor["title"] = " ".join("".join(self._buffer).split())
            if self._result is not None:
                self._result.update(self._anchor)
            self._anchor = None
            self._buffer = []
        elif tag == "h2":
            self._heading = False
        elif tag == "p" and self._result is not None and self._snippet:
            self._result["snippet"] = " ".join("".join(self._buffer).split())
            self._snippet = False
            self._buffer = []
        elif tag == "li" and self._result is not None:
            if self._result.get("url"):
                self.results.append(self._result)
            self._result = None
class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title: list[str] = []
        self.text: list[str] = []
        self.links: list[dict[str, str]] = []
        self._in_title = False
        self._ignored_depth = 0
        self._link: dict[str, str] | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"script", "style", "noscript", "svg"}:
            self._ignored_depth += 1
        if tag == "title":
            self._in_title = True
        if tag == "a" and values.get("href"):
            self._link = {"href": values["href"] or ""}
            self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        clean = " ".join(data.split())
        if not clean:
            return
        self.text.append(clean)
        if self._in_title:
            self.title.append(clean)
        if self._link is not None:
            self._link_text.append(clean)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._link is not None:
            self.links.append({**self._link, "text": " ".join(self._link_text)})
            self._link = None
            self._link_text = []
        if tag in {"script", "style", "noscript", "svg"} and self._ignored_depth:
            self._ignored_depth -= 1


def _normalise_url(url: str, *, base_url: str | None = None) -> str:
    absolute = urljoin(base_url or "https://html.duckduckgo.com", html.unescape(url))
    parsed = urlparse(absolute)
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
        redirected = parse_qs(parsed.query).get("uddg")
        if redirected:
            absolute = unquote(redirected[0])
    if parsed.hostname and parsed.hostname.endswith("bing.com"):
        encoded = parse_qs(parsed.query).get("u")
        if encoded and encoded[0].startswith("a1"):
            try:
                encoded_url = encoded[0][2:]
                absolute = base64.urlsafe_b64decode(
                    encoded_url + "=" * ((-len(encoded_url)) % 4)
                ).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                pass
    parsed = urlparse(absolute)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    return absolute


def _safe_public_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    hostname = parsed.hostname.casefold().rstrip(".")
    if hostname in {"localhost", "127.0.0.1", "::1"} or hostname.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return True
    return not (address.is_private or address.is_loopback or address.is_link_local or address.is_reserved)


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


_MERGED_WORD_REPAIRS = {
    "Areyou": "Are you",
    "Canit": "Can it",
    "Canthe": "Can the",
    "Canyou": "Can you",
    "Freeon": "Free On",
    "Theanticipated": "The anticipated",
    "Thebody": "The body",
    "Thecare": "The care",
    "Thecontractor": "The contractor",
    "Theemail": "The email",
    "Thefollowing": "The following",
    "Thegoal": "The goal",
    "Theintent": "The intent",
    "Theitems": "The items",
    "Thelist": "The list",
    "Theparticular": "The particular",
    "Theprimary": "The primary",
    "Thepurpose": "The purpose",
    "Thesize": "The size",
    "Thesolicitation": "The solicitation",
    "Thesupplies": "The supplies",
    "Thetotal": "The total",
    "Thevendor": "The vendor",
    "Wecan": "We can",
    "Yourcompany": "Your company",
}

def _clean_requirement_text(value: Any) -> str:
    text = _text(value)
    text = re.sub(r"(?:[-_]){8,}", " ", text)
    text = re.sub(r"/(?:i)?\d+", " ", text)
    text = re.sub(r"\b([A-Z][a-z]{1,3})\s+([a-z]{2,})\b", r"\1\2", text)
    for merged, repaired in _MERGED_WORD_REPAIRS.items():
        text = re.sub(rf"\b{merged}\b", repaired, text)
    return " ".join(text.split()).strip(" -")


def _format_deadline(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return "see SAM.gov listing"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    formatted = parsed.strftime("%B %d, %Y at %I:%M %p").replace(" 0", " ")
    offset = parsed.strftime("%z")
    if offset:
        formatted += f" UTC{offset[:3]}:{offset[3:]}"
    return formatted


def _format_requirement_bullet(value: str) -> str:
    segments = re.split(r"\s+(?=\d{4}\s+[A-Z0-9][A-Z0-9-]*\b)", value)
    if len(segments) == 1:
        segments = [value]
    return "\n".join(
        textwrap.fill(
            segment,
            width=96,
            initial_indent="- " if index == 0 else "  - ",
            subsequent_indent="    ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        for index, segment in enumerate(segments)
    )


def _tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]{3,}", value.casefold())
        if token not in _STOPWORDS
    }

def _keyword_list(value: str, *, limit: int = 8) -> list[str]:
    seen: set[str] = set()
    keywords: list[str] = []
    for token in re.findall(r"[a-z0-9]{3,}", value.casefold()):
        if token in _STOPWORDS or token in seen:
            continue
        seen.add(token)
        keywords.append(token)
        if len(keywords) >= limit:
            break
    return keywords


def _source_text(row: dict[str, Any]) -> str:
    parts = [row.get("title"), row.get("summary"), row.get("description_text_excerpt")]
    for document in row.get("documents") or []:
        if isinstance(document, dict):
            parts.append(document.get("text_excerpt"))
    return _text(" ".join(part for part in parts if isinstance(part, str)))


def extract_requirements(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract searchable requirement evidence from analyzed listing text."""

    text = _source_text(row)
    title = _text(row.get("title"))
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    seen: set[str] = set()
    sentences = re.split(r"(?<=[.!?])\s+|(?<=;)\s+", _clean_requirement_text(text))
    for index, sentence in enumerate(sentences):
        sentence = _clean_requirement_text(sentence)
        if len(sentence) < 20 or not _REQUIREMENT_RE.search(sentence):
            continue
        key = sentence.casefold()
        if key in seen:
            continue
        seen.add(key)
        item_signal = bool(_ITEM_SIGNAL_RE.search(sentence))
        action_signal = bool(
            re.search(r"\b(?:provide|furnish|supply|deliver|manufacture|repair|replace|purchase)\b", sentence, re.IGNORECASE)
        )
        relevance = (5 if item_signal else 0) + (3 if action_signal else 0) + 2
        if _BOILERPLATE_RE.search(sentence):
            relevance -= 4
        if relevance < 2:
            continue
        nsns = [re.sub(r"\D", "", value) for value in _NSN_RE.findall(sentence)]
        part_numbers = [value.upper() for value in _PART_NUMBER_RE.findall(sentence)]
        quantities = [
            int((match.group("prefix") or match.group("suffix")).replace(",", ""))
            for match in _QUANTITY_RE.finditer(sentence)
        ]
        ranked.append(
            (
                relevance,
                index,
                {
                    "text": sentence[:500],
                    "nsns": nsns,
                    "part_numbers": part_numbers,
                    "quantities": quantities,
                    "source": "SAM description/PDF text",
                },
            )
        )
    ranked.sort(key=lambda item: (-item[0], item[1]))
    requirements = [item[2] for item in ranked[:8]]
    if not requirements and title:
        requirements.append(
            {"text": title[:500], "nsns": [], "part_numbers": [], "quantities": [], "source": "SAM opportunity title"}
        )
    return requirements


def build_supplier_queries(row: dict[str, Any], requirements: list[dict[str, Any]] | None = None) -> list[str]:
    """Build conservative public-web queries from listing evidence."""

    requirements = requirements if requirements is not None else extract_requirements(row)
    title = _text(row.get("title"))
    nsns = [nsn for requirement in requirements for nsn in requirement.get("nsns", [])]
    part_numbers = [part for requirement in requirements for part in requirement.get("part_numbers", [])]
    queries: list[str] = []
    if nsns:
        queries.append(f'"{nsns[0]}" manufacturer supplier quote')
    elif part_numbers:
        queries.append(f'"{part_numbers[0]}" manufacturer supplier quote')
    if title:
        queries.append(f'"{title[:140]}" manufacturer USA quote')
        queries.append(f'"{title[:140]}" supplier RFQ')
    else:
        fallback_terms = _keyword_list(" ".join(item.get("text", "") for item in requirements), limit=8)
        if fallback_terms:
            phrase = " ".join(fallback_terms)
            queries.append(f"{phrase} US manufacturer RFQ")
    return list(dict.fromkeys(queries))[:3]
def _reference_lines(row: dict[str, Any]) -> list[str]:
    references: list[str] = []
    listing_url = _text(row.get("ui_link"))
    if listing_url.startswith("https://"):
        references.append(f"SAM.gov listing: {listing_url}")
    for document in row.get("documents") or []:
        if not isinstance(document, dict):
            continue
        url = _text(document.get("url"))
        if url.startswith("https://"):
            name = _text(document.get("name")) or "Solicitation attachment"
            references.append(f"{name}: {url}")
    return list(dict.fromkeys(references))[:6]
def classify_rfq(row: dict[str, Any]) -> str:
    text = _source_text(row).casefold()
    if re.search(r"\b(?:hazardous|chemical|waste|disposal|pih|uranyl|radioactive|drum|pail)\b", text):
        return "hazardous_waste"
    if re.search(r"\b(?:nsn|niin|part number|line item|equipment|supplies|material|quantity)\b", text):
        return "product"
    return "service"


def build_quote_questions(row: dict[str, Any]) -> tuple[str, list[str]]:
    category = classify_rfq(row)
    if category == "hazardous_waste":
        return category, [
            "Can you accept and manage every listed waste stream and container, including the two PIH pails?",
            "What chemical contents, concentrations, quantities, physical forms, mixtures, SDSs, or waste profiles do you need before quoting?",
            "Can you provide line-item pricing for packaging, stabilization, loading, transportation, manifests, treatment, and disposal?",
            "What permits, licenses, disposal facility, and approved transport method would cover this work?",
            "Can you handle any radioactive or special-hazard material, including uranyl acetate, if confirmed in the waste profile?",
            "What pickup date, completion date, and quote-validity period can you commit to?",
        ]
    if category == "product":
        return category, [
            "Please quote the exact NSN, part number, model, or line item listed; identify any exception or substitution.",
            "What quantity is available now, and can you reserve or commit it for this requirement?",
            "What is the earliest delivery date to the required destination, including any production lead time?",
            "Identify the manufacturer, country of origin, traceability, warranty, and authorized-distributor status.",
            "Include unit price, extended price, freight terms/cost, quote validity, and all assumptions.",
        ]
    return category, [
        "Please confirm the scope, service area, staffing/capacity, and earliest start date you can support.",
        "Provide a firm price or pricing breakdown for labor, materials, travel, transportation, and other charges.",
        "What deliverables, schedule, completion date, insurance, licenses, or certifications would apply?",
        "Identify all assumptions, exclusions, subcontractors, and exceptions to the solicitation.",
        "State the quote-validity period and confirm whether you can meet the required schedule.",
    ]


def _format_question(value: str) -> str:
    return textwrap.fill(
        value,
        width=96,
        initial_indent="- ",
        subsequent_indent="  ",
        break_long_words=False,
        break_on_hyphens=False,
    )






def build_business_case(row: dict[str, Any], profile: BusinessProfile | None = None) -> dict[str, Any]:
    profile = profile or BusinessProfile.from_env()
    requirements = extract_requirements(row)
    quantity = next(
        (requirement["quantities"][0] for requirement in requirements if requirement.get("quantities")),
        None,
    )
    economics = calculate_quote_economics(
        None,
        quantity,
        target_gross_margin=profile.target_gross_margin,
    )
    economics["gross_margin"] = float(economics["gross_margin"])
    ui_link = _text(row.get("ui_link")).casefold()
    return {
        "source_system": "DIBBS" if "dibbs" in ui_link else "SAM.gov",
        "preferred_distributors": profile.preferred_distributors,
        "sourcing_match_status": "NSN/part verification required",
        "submission_status": "not_started",
        "supplier_quote_status": "not_requested",
        "target_gross_margin": float(profile.target_gross_margin),
        "quantity": quantity,
        **economics,
    }




def build_rfq_draft(row: dict[str, Any], candidate: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a polished, review-only RFQ draft; this function never sends it."""

    title = _text(row.get("title")) or "SAM.gov opportunity"
    solicitation = _text(row.get("solicitation_number")) or "not provided"
    requirements = extract_requirements(row)
    contact = (row.get("government_contacts") or row.get("contacts") or [{}])[0]
    recipient = _text((candidate or {}).get("name")) or "Supplier"
    recipient_email = _text((candidate or {}).get("emails", [""])[0]) if (candidate or {}).get("emails") else ""
    subject = f"RFQ Request | {title[:100]} | {solicitation}"
    profile = BusinessProfile.from_env()
    category, quote_questions = build_quote_questions(row)
    references = _reference_lines(row)[:3]
    lines = [
        f"Hello {recipient} team,",
        "",
        f"{profile.company_name} requests a commercial quote for this opportunity:",
        f"Opportunity: {title}",
        f"Solicitation: {solicitation}",
        f"Response deadline: {_format_deadline(row.get('response_deadline'))}",
        "",
        "Items / requirement details:",
    ]
    lines.extend(_format_requirement_bullet(item["text"]) for item in requirements[:3])
    lines.extend(["", f"Contract-specific questions ({category.replace('_', ' ')}):"])
    lines.extend(_format_question(question) for question in quote_questions)
    lines.extend(
        [
            "",
            "This is a commercial quote request for proposal preparation, not a government purchase order or authorization to ship.",
        ]
    )
    if references:
        lines.extend(["", "Reference links:", *[f"- {reference}" for reference in references]])
    lines.extend(
        [
            "",
            "Regards,",
            profile.contact_name,
            profile.company_name,
            f"CAGE: {profile.cage_code}",
        ]
    )
    if profile.email:
        lines.append(profile.email)
    if profile.phone:
        lines.append(profile.phone)
    if profile.website:
        lines.append(profile.website)
    return {
        "to": recipient_email,
        "subject": subject,
        "body": "\n".join(lines),
        "government_poc": {
            "name": _text(contact.get("name")) if isinstance(contact, dict) else "",
            "email": _text(contact.get("email")) if isinstance(contact, dict) else "",
        },
        "references": references,
        "question_category": category,
        "quote_questions": quote_questions,
        "ready_for_send": bool(recipient_email),
        "status": "draft_only",
    }


class PublicWebSupplierSearch:
    """Read-only Bing HTML search and public HTTPS page reader."""

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        delay_seconds: float = 1.0,
        user_agent: str = "Mozilla/5.0 (compatible; SAMSupplierResearch/1.0)",
        search_url: str = "https://www.bing.com/search",
    ) -> None:
        if timeout <= 0 or delay_seconds < 0:
            raise ValueError("timeout must be positive and delay_seconds cannot be negative")
        parsed = urlparse(search_url)
        if parsed.scheme != "https" or parsed.hostname != "www.bing.com":
            raise ValueError("search_url must use the official Bing HTTPS host")
        self.timeout = timeout
        self.delay_seconds = delay_seconds
        self.search_url = search_url
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self._last_request = 0.0

    def _wait(self) -> None:
        remaining = self.delay_seconds - (time.monotonic() - self._last_request)
        if remaining > 0:
            time.sleep(remaining)

    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        if not query.strip() or not 1 <= max_results <= 50:
            raise ValueError("query must be non-empty and max_results must be 1..50")
        self._wait()
        response = self.session.get(
            self.search_url,
            params={"q": query, "count": max_results, "setlang": "en-US"},
            timeout=self.timeout,
            allow_redirects=False,
        )
        self._last_request = time.monotonic()
        response.raise_for_status()
        parser = _BingParser()
        parser.feed(response.text)
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        for result in parser.results:
            url = _normalise_url(result.get("url", ""))
            if not url or url in seen:
                continue
            seen.add(url)
            results.append({**result, "url": url})
            if len(results) >= max_results:
                break
        return results

    def fetch_page(self, url: str) -> dict[str, Any]:
        if not _safe_public_url(url):
            raise SupplierDiscoveryError("refusing to fetch a non-public HTTPS URL")
        self._wait()
        response = self.session.get(url, timeout=self.timeout, allow_redirects=False)
        self._last_request = time.monotonic()
        if 300 <= response.status_code < 400:
            return {"url": url, "status": response.status_code, "text": "", "title": "", "links": []}
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").casefold():
            return {"url": url, "status": response.status_code, "text": "", "title": "", "links": []}
        parser = _PageParser()
        parser.feed(response.text[:2_000_000])
        return {
            "url": url,
            "status": response.status_code,
            "text": _text(" ".join(parser.text))[:20_000],
            "title": _text(" ".join(parser.title))[:300],
            "links": parser.links[:200],
        }


def _candidate_from_result(result: dict[str, str], page: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    text = _text(" ".join([result.get("title", ""), result.get("snippet", ""), page.get("title", ""), page.get("text", "")]))
    emails = list(dict.fromkeys(_EMAIL_RE.findall(text)))
    phones = list(dict.fromkeys(_PHONE_RE.findall(text)))
    contact_urls = [
        _normalise_url(urljoin(result.get("url", ""), link.get("href", "")))
        for link in page.get("links", [])
        if _CONTACT_LINK_RE.search(link.get("text", "") + " " + link.get("href", ""))
    ]
    contact_urls = list(dict.fromkeys(url for url in contact_urls if url))[:5]
    source = _source_text(row)
    identifiers = " ".join(_NSN_RE.findall(source) + _PART_NUMBER_RE.findall(source))
    title_tokens = _tokens(_text(row.get("title")))
    identifier_tokens = _tokens(identifiers)
    text_tokens = _tokens(text)
    title_match_count = len(title_tokens & text_tokens)
    identifier_match_count = len(identifier_tokens & text_tokens)
    match_count = title_match_count + identifier_match_count
    us_evidence = bool(_US_RE.search(text))
    provider_evidence = bool(_PROVIDER_RE.search(text))
    contact_evidence = bool(emails or phones or contact_urls)
    score = min(100, min(match_count * 10, 40) + (25 if us_evidence else 0) + (20 if provider_evidence else 0) + (15 if contact_evidence else 0))
    return {
        "name": _text(page.get("title")) or _text(result.get("title")) or urlparse(result["url"]).hostname,
        "url": result["url"],
        "source": "public web search",
        "query": result.get("query", ""),
        "snippet": _text(result.get("snippet"))[:600],
        "emails": emails[:10],
        "phones": phones[:10],
        "contact_urls": contact_urls,
        "us_evidence": us_evidence,
        "provider_evidence": provider_evidence,
        "match_score": score,
        "score_reasons": {
            "requirement_term_matches": match_count,
            "title_term_matches": title_match_count,
            "identifier_matches": identifier_match_count,
            "us_evidence": us_evidence,
            "provider_evidence": provider_evidence,
            "contact_evidence": contact_evidence,
        },
    }


def discover_suppliers(
    row: dict[str, Any],
    searcher: SupplierSearcher,
    *,
    max_candidates: int = 8,
    fetch_pages: bool = True,
) -> dict[str, Any]:
    """Discover public supplier candidates and return reviewable evidence."""

    if not 1 <= max_candidates <= 50:
        raise ValueError("max_candidates must be 1..50")
    requirements = extract_requirements(row)
    queries = build_supplier_queries(row, requirements)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for query in queries:
        for result in searcher.search(query, max_results=max_candidates):
            url = _normalise_url(result.get("url", ""))
            if not url or url in seen:
                continue
            seen.add(url)
            result = {**result, "url": url, "query": query}
            page: dict[str, Any] = {"url": url, "text": "", "title": "", "links": []}
            if fetch_pages:
                try:
                    page = searcher.fetch_page(url)
                except (requests.RequestException, SupplierDiscoveryError):
                    page = {"url": url, "text": "", "title": "", "links": []}
            candidate = _candidate_from_result(result, page, row)
            reasons = candidate["score_reasons"]
            if (
                not reasons["us_evidence"]
                or not reasons["provider_evidence"]
                or (
                    reasons["title_term_matches"] < 2
                    and reasons["identifier_matches"] < 1
                )
            ):
                continue
            if candidate["match_score"] < 45:
                continue
            candidates.append(candidate)
            if len(candidates) >= max_candidates:
                break
        if len(candidates) >= max_candidates:
            break
    candidates.sort(key=lambda candidate: candidate["match_score"], reverse=True)
    selected = candidates[:max_candidates]
    return {
        "requirements": requirements,
        "supplier_search_queries": queries,
        "supplier_candidates": selected,
        "supplier_discovery_status": "complete" if selected else "no_public_matches",
        "business_case": build_business_case(row),
        "rfq_draft": build_rfq_draft(row),
    }


def discover_sam_entity_suppliers(
    row: dict[str, Any],
    api_key: str | None,
    *,
    max_results: int = 8,
    timeout: float = 20.0,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Find active SAM-registered entities by the listing's NAICS codes."""

    if not 1 <= max_results <= 50:
        raise ValueError("max_results must be 1..50")
    if not api_key or not api_key.strip():
        return []
    raw_naics_codes = [
        str(code).strip()
        for code in row.get("naics_codes") or []
        if str(code).strip().isdigit() and len(str(code).strip()) in {5, 6}
    ]
    naics_queries = []
    for raw_code in list(dict.fromkeys(raw_naics_codes))[:3]:
        variants = [raw_code] if len(raw_code) == 6 else [f"{raw_code}0", f"{raw_code}9"]
        naics_queries.extend((variant, raw_code) for variant in variants)
    if not naics_queries:
        return []
    client = session or requests.Session()
    client.headers.setdefault("User-Agent", "sam-supplier-research/1.0")
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for naics, listing_naics in naics_queries:
        try:
            response = client.get(
                "https://api.sam.gov/entity-information/v4/entities",
                params={
                    "api_key": api_key,
                    "samRegistered": "Yes",
                    "registrationStatus": "A",
                    "naicsCode": naics,
                    "includeSections": "entityRegistration,coreData,assertions,pointsOfContact",
                    "page": "0",
                    "size": str(max_results),
                },
                timeout=timeout,
                allow_redirects=False,
            )
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                continue
            payload = response.json()
        except (requests.RequestException, ValueError):
            continue
        for entity in payload.get("entityData") or []:
            registration = entity.get("entityRegistration") or {}
            uei = _text(registration.get("ueiSAM"))
            name = _text(registration.get("legalBusinessName"))
            if not uei or not name or uei in seen:
                continue
            assertions = entity.get("assertions") or {}
            goods = assertions.get("goodsAndServices") or {}
            naics_match = next(
                (item for item in goods.get("naicsList") or [] if _text(item.get("naicsCode")) == naics),
                None,
            )
            if not naics_match:
                continue
            core = entity.get("coreData") or {}
            address = core.get("physicalAddress") or {}
            pocs = entity.get("pointsOfContact") or {}
            poc = pocs.get("electronicBusinessPOC") or pocs.get("governmentBusinessPOC") or {}
            contact_name = _text(" ".join(
                part for part in [poc.get("firstName"), poc.get("middleInitial"), poc.get("lastName")]
                if isinstance(part, str) and part
            ))
            address_text = ", ".join(
                part for part in [
                    address.get("addressLine1"),
                    address.get("city"),
                    address.get("stateOrProvinceCode"),
                    address.get("zipCode"),
                ]
                if isinstance(part, str) and part
            )
            small_business = _text(naics_match.get("sbaSmallBusiness")).upper() == "Y"
            seen.add(uei)
            candidates.append(
                {
                    "name": name,
                    "source": "SAM.gov Entity Management API",
                    "url": "https://sam.gov/entity-information",
                    "query": f"NAICS {listing_naics}",
                    "snippet": _text(naics_match.get("naicsDescription")),
                    "emails": [],
                    "phones": [],
                    "contact_urls": ["https://sam.gov/entity-information"],
                    "contact_name": contact_name,
                    "address": address_text,
                    "uei": uei,
                    "cage_code": _text(registration.get("cageCode")),
                    "naics_code": naics,
                    "listing_naics": listing_naics,
                    "small_business": small_business,
                    "us_evidence": _text(address.get("countryCode")).upper() in {"US", "USA"},
                    "provider_evidence": True,
                    "match_type": "naics_directory_match",
                    "match_score": 60 if small_business else 50,
                    "score_reasons": {
                        "naics_match": True,
                        "small_business_assertion": small_business,
                        "public_contact_name": bool(contact_name),
                        "public_address": bool(address_text),
                    },
                }
            )
            if len(candidates) >= max_results:
                break
        if len(candidates) >= max_results:
            break
    return candidates
