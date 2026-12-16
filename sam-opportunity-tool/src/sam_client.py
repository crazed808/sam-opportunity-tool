"""Read-only client for the SAM.gov Contract Opportunities public API.

SAM.gov's terms prohibit using a SAM.gov login for automated data gathering.
This module uses the documented public API and a public API key only.  The key
is read from the environment and is never included in exception messages.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterator, Mapping
from urllib.parse import urlparse

import requests


SAM_OPPORTUNITIES_URL = "https://api.sam.gov/opportunities/v2/search"
_ALLOWED_API_HOSTS = {"api.sam.gov", "api-alpha.sam.gov"}
_ALLOWED_RESOURCE_REDIRECT_HOSTS = {"iae-fbo-attachments.s3.amazonaws.com"}
_ALLOWED_RESOURCE_HOSTS = _ALLOWED_API_HOSTS | {"sam.gov", "www.sam.gov"}
_ALLOWED_FILTERS = {
    "ptype",
    "solnum",
    "noticeid",
    "title",
    "deptname",
    "subtier",
    "state",
    "status",
    "zip",
    "organizationCode",
    "organizationName",
    "typeOfSetAside",
    "typeOfSetAsideDescription",
    "ncode",
    "ccode",
    "rdlfrom",
    "rdlto",
}


class SAMGovError(Exception):
    """Base exception for SAM.gov client failures."""


class SAMGovConfigurationError(SAMGovError):
    """Raised when client configuration is missing or unsafe."""


class SAMGovNetworkError(SAMGovError):
    """Raised when the API cannot be reached."""


class SAMGovHTTPError(SAMGovError):
    """Raised for an unsuccessful HTTP response."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(message)


class SAMGovResponseError(SAMGovError):
    """Raised when SAM.gov returns an unexpected JSON shape."""


def _parse_api_date(value: date | str, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except (TypeError, ValueError) as exc:
        raise SAMGovConfigurationError(
            f"{field_name} must use MM/DD/YYYY"
        ) from exc


def _validate_date_range(start: date, end: date, field_name: str) -> None:
    if end < start:
        raise SAMGovConfigurationError(f"{field_name} end date precedes start date")
    try:
        max_end = start.replace(year=start.year + 1)
    except ValueError:  # February 29 in a non-leap year.
        max_end = start.replace(year=start.year + 1, day=28)
    if end > max_end:
        raise SAMGovConfigurationError(
            f"{field_name} date range cannot exceed one year"
        )


@dataclass(frozen=True)
class SAMOpportunitySearch:
    """Search criteria accepted by the v2 opportunities endpoint."""

    posted_from: date | str
    posted_to: date | str
    filters: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        start = _parse_api_date(self.posted_from, "posted_from")
        end = _parse_api_date(self.posted_to, "posted_to")
        _validate_date_range(start, end, "posted")
        object.__setattr__(self, "posted_from", start)
        object.__setattr__(self, "posted_to", end)

        unknown = set(self.filters) - _ALLOWED_FILTERS
        if unknown:
            names = ", ".join(sorted(unknown))
            raise SAMGovConfigurationError(f"unsupported SAM.gov filters: {names}")
        for key, value in self.filters.items():
            if not isinstance(value, str) or not value.strip():
                raise SAMGovConfigurationError(f"filter {key} must be a non-empty string")

    def to_params(self, *, limit: int, offset: int, api_key: str) -> dict[str, Any]:
        params: dict[str, Any] = {
            "api_key": api_key,
            "postedFrom": self.posted_from.strftime("%m/%d/%Y"),
            "postedTo": self.posted_to.strftime("%m/%d/%Y"),
            "limit": limit,
            "offset": offset,
        }
        params.update(self.filters)
        return params


def sam_api_key_instructions() -> str:
    return (
        "SAM.gov API key is missing.\n"
        "Add your personal public API key to .env.sam in the project root:\n"
        "  SAM_API_KEY=your_sam_public_api_key\n"
        "Then rerun this command. Get a key from SAM.gov Account Details.\n"
        "Do not use a SAM.gov password, and never commit .env.sam to GitHub."
    )


def sam_api_key_from_env(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    for name in ("SAM_API_KEY", "SAM_GOV_API_KEY"):
        key = env.get(name, "").strip()
        if key and key != "your_sam_public_api_key":
            return key
    raise SAMGovConfigurationError(sam_api_key_instructions())


@dataclass
class SAMGovClient:
    """Small, read-only SAM.gov public API client with pagination support."""

    api_key: str = field(repr=False)
    base_url: str = SAM_OPPORTUNITIES_URL
    timeout: float = 30.0
    session: requests.Session | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.api_key = self.api_key.strip()
        if not self.api_key:
            raise SAMGovConfigurationError("SAM.gov public API key is empty")
        self._validate_official_url(self.base_url)
        if self.timeout <= 0:
            raise SAMGovConfigurationError("timeout must be positive")
        if self.session is None:
            self.session = requests.Session()
        self.session.headers.setdefault(
            "User-Agent", "sam-opportunity-tool/1.0"
        )


    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> "SAMGovClient":
        """Build a client from SAM_API_KEY without accepting login credentials."""
        return cls(api_key=sam_api_key_from_env(environ), **kwargs)
    @staticmethod
    def _validate_official_url(url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_API_HOSTS:
            raise SAMGovConfigurationError(
                "SAM.gov requests must use the official HTTPS API host"
            )

    def search_page(
        self,
        search: SAMOpportunitySearch,
        *,
        limit: int = 1000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch one page and return the API response unchanged."""

        if not 1 <= limit <= 1000:
            raise SAMGovConfigurationError("limit must be between 1 and 1000")
        if offset < 0:
            raise SAMGovConfigurationError("offset cannot be negative")

        assert self.session is not None
        try:
            response = self.session.get(
                self.base_url,
                params=search.to_params(
                    limit=limit,
                    offset=offset,
                    api_key=self.api_key,
                ),
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SAMGovNetworkError("SAM.gov request failed") from exc

        if response.status_code in (401, 403):
            raise SAMGovHTTPError(
                response.status_code,
                "SAM.gov rejected the public API key",
            )
        if not 200 <= response.status_code < 300:
            raise SAMGovHTTPError(
                response.status_code,
                f"SAM.gov returned HTTP {response.status_code}",
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SAMGovResponseError("SAM.gov returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise SAMGovResponseError("SAM.gov response must be a JSON object")
        opportunities = payload.get("opportunitiesData", [])
        if not isinstance(opportunities, list):
            raise SAMGovResponseError("SAM.gov opportunitiesData must be a list")
        return payload

    def iter_opportunities(
        self,
        search: SAMOpportunitySearch,
        *,
        page_size: int = 1000,
        max_records: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield opportunities across all pages, bounded by max_records if set."""

        if max_records is not None and max_records < 0:
            raise SAMGovConfigurationError("max_records cannot be negative")
        if max_records == 0:
            return

        offset = 0
        yielded = 0
        while True:
            page = self.search_page(search, limit=page_size, offset=offset)
            records = page["opportunitiesData"]
            if not records:
                return

            for record in records:
                if not isinstance(record, dict):
                    raise SAMGovResponseError("SAM.gov opportunity records must be objects")
                yield record
                yielded += 1
                if max_records is not None and yielded >= max_records:
                    return

            total = page.get("totalRecords")
            if isinstance(total, int) and offset + len(records) >= total:
                return
            if len(records) < page_size and not isinstance(total, int):
                return
            offset += len(records)

    def fetch_description(self, url: str) -> str:
        """Fetch an API-provided description URL using the configured API key."""

        self._validate_official_url(url)
        assert self.session is not None
        try:
            response = self.session.get(
                url,
                params={"api_key": self.api_key},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SAMGovNetworkError("SAM.gov description request failed") from exc
        if response.status_code in (401, 403):
            raise SAMGovHTTPError(
                response.status_code,
                "SAM.gov rejected the public API key",
            )
        if not 200 <= response.status_code < 300:
            raise SAMGovHTTPError(
                response.status_code,
                f"SAM.gov returned HTTP {response.status_code}",
            )
        return response.text

    def fetch_resource(self, url: str, *, max_bytes: int = 25_000_000) -> bytes:
        """Download one official opportunity resource with a hard size limit."""

        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_RESOURCE_HOSTS:
            raise SAMGovConfigurationError(
                "SAM.gov resources must use an official HTTPS host"
            )
        if max_bytes <= 0:
            raise SAMGovConfigurationError("max_bytes must be positive")

        assert self.session is not None
        response = None
        try:
            response = self.session.get(
                url,
                params={"api_key": self.api_key},
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
            if 300 <= response.status_code < 400:
                redirect = response.headers.get("location")
                if not isinstance(redirect, str):
                    raise SAMGovResponseError("SAM.gov resource redirect has no location")
                redirect_url = urlparse(redirect)
                if (
                    redirect_url.scheme != "https"
                    or redirect_url.hostname not in _ALLOWED_RESOURCE_REDIRECT_HOSTS
                ):
                    raise SAMGovConfigurationError(
                        "SAM.gov resource redirected to an unapproved host"
                    )
                response.close()
                response = self.session.get(
                    redirect,
                    timeout=self.timeout,
                    allow_redirects=False,
                    stream=True,
                )
            if response.status_code in (401, 403):
                raise SAMGovHTTPError(
                    response.status_code,
                    "SAM.gov rejected the public API key",
                )
            if not 200 <= response.status_code < 300:
                raise SAMGovHTTPError(
                    response.status_code,
                    f"SAM.gov returned HTTP {response.status_code}",
                )
            content_length = response.headers.get("content-length")
            try:
                declared_size = int(content_length) if content_length else None
            except (TypeError, ValueError):
                declared_size = None
            if declared_size is not None and declared_size > max_bytes:
                raise SAMGovResponseError("SAM.gov resource exceeds the size limit")

            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise SAMGovResponseError("SAM.gov resource exceeds the size limit")
                chunks.append(chunk)
            return b"".join(chunks)
        except requests.RequestException as exc:
            raise SAMGovNetworkError("SAM.gov resource request failed") from exc
        finally:
            if response is not None:
                response.close()
