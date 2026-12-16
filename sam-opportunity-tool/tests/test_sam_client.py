"""Focused tests for the read-only SAM.gov public API client."""

from __future__ import annotations

from datetime import date

import pytest
import requests

from src.sam_client import (
    SAMGovClient,
    SAMGovConfigurationError,
    SAMGovHTTPError,
    SAMGovNetworkError,
    SAMOpportunitySearch,
)


class FakeResponse:
    def __init__(
        self,
        payload,
        status_code=200,
        text="description",
        content=b"",
        headers=None,
    ):
        self.payload = payload
        self.status_code = status_code
        self.text = text
        self.content = content
        self.headers = headers or {"content-length": str(len(content))}

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def iter_content(self, chunk_size):
        yield self.content

    def close(self):
        return None


class FakeSession:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []
        self.headers = {}

    def get(self, url, *, params=None, timeout, **kwargs):
        self.calls.append((url, params, timeout, kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response




def test_from_env_uses_public_api_key_alias_without_login_credentials():
    client = SAMGovClient.from_env(
        {"SAM_GOV_API_KEY": "  public-key  ", "SAM_PASSWORD": "not-used"}
    )

    assert client.api_key == "public-key"
    assert "public-key" not in repr(client)


@pytest.mark.parametrize("environ", [{}, {"SAM_API_KEY": " "}, {"SAM_API_KEY": "your_sam_public_api_key"}])
def test_from_env_explains_how_to_configure_missing_key(environ):
    with pytest.raises(SAMGovConfigurationError) as error:
        SAMGovClient.from_env(environ)

    message = str(error.value)
    assert ".env.sam" in message
    assert "SAM_API_KEY=" in message
    assert "password" in message.lower()
    assert "public-key" not in message


def test_search_page_sends_required_dates_and_filters():
    session = FakeSession([FakeResponse({"totalRecords": 1, "opportunitiesData": [{}]})])
    client = SAMGovClient(api_key="public-key", session=session)
    search = SAMOpportunitySearch(
        date(2026, 11, 1),
        date(2026, 11, 15),
        filters={"title": "cybersecurity", "ncode": "541512"},
    )

    page = client.search_page(search, limit=25)

    assert page["totalRecords"] == 1
    url, params, timeout, request_options = session.calls[0]
    assert url == "https://api.sam.gov/opportunities/v2/search"
    assert params == {
        "api_key": "public-key",
        "postedFrom": "11/01/2026",
        "postedTo": "11/15/2026",
        "limit": 25,
        "offset": 0,
        "title": "cybersecurity",
        "ncode": "541512",
    }
    assert timeout == 30.0


def test_iter_opportunities_paginates_until_total():
    session = FakeSession(
        [
            FakeResponse(
                {
                    "totalRecords": 3,
                    "opportunitiesData": [{"noticeId": "one"}, {"noticeId": "two"}],
                }
            ),
            FakeResponse(
                {"totalRecords": 3, "opportunitiesData": [{"noticeId": "three"}]}
            ),
        ]
    )
    client = SAMGovClient(api_key="key", session=session)
    search = SAMOpportunitySearch("11/01/2026", "11/15/2026")

    records = list(client.iter_opportunities(search, page_size=2))

    assert [record["noticeId"] for record in records] == ["one", "two", "three"]
    assert [call[1]["offset"] for call in session.calls] == [0, 2]


def test_invalid_date_range_and_unknown_filter_fail_before_network():
    with pytest.raises(SAMGovConfigurationError, match="cannot exceed one year"):
        SAMOpportunitySearch("01/01/2025", "01/02/2026")
    with pytest.raises(SAMGovConfigurationError, match="unsupported"):
        SAMOpportunitySearch("11/01/2026", "11/15/2026", {"password": "secret"})


def test_auth_error_does_not_echo_api_key():
    session = FakeSession([FakeResponse({}, status_code=403)])
    client = SAMGovClient(api_key="private-key", session=session)

    with pytest.raises(SAMGovHTTPError, match="rejected") as error:
        client.search_page(SAMOpportunitySearch("11/01/2026", "11/15/2026"))

    assert error.value.status_code == 403
    assert "private-key" not in str(error.value)


def test_official_https_host_is_required():
    with pytest.raises(SAMGovConfigurationError, match="official HTTPS"):
        SAMGovClient(api_key="key", base_url="http://example.test/search")

def test_fetch_resource_allows_sam_host_and_streams_bytes():
    session = FakeSession([FakeResponse({}, content=b"%PDF-test")])
    client = SAMGovClient(api_key="key", session=session)

    content = client.fetch_resource(
        "https://sam.gov/api/prod/opps/v3/opportunities/resources/files/test/download"
    )

    assert content == b"%PDF-test"
    assert session.calls[0][1] == {"api_key": "key"}
    assert session.calls[0][3] == {"allow_redirects": False, "stream": True}

def test_fetch_resource_follows_only_approved_signed_redirect_without_api_key():
    redirect = FakeResponse(
        {},
        status_code=303,
        headers={
            "location": "https://iae-fbo-attachments.s3.amazonaws.com/fbo/file.pdf"
        },
    )
    final = FakeResponse({}, content=b"%PDF-final")
    session = FakeSession([redirect, final])
    client = SAMGovClient(api_key="key", session=session)

    assert client.fetch_resource("https://sam.gov/api/resource") == b"%PDF-final"
    assert session.calls[0][1] == {"api_key": "key"}
    assert session.calls[1][1] is None




def test_network_failures_are_not_retried_or_exposed_with_credentials():
    session = FakeSession([requests.ConnectionError("connection failed")])
    client = SAMGovClient(api_key="private-key", session=session)

    with pytest.raises(SAMGovNetworkError) as error:
        client.search_page(SAMOpportunitySearch("11/01/2026", "11/15/2026"))

    assert "private-key" not in str(error.value)
