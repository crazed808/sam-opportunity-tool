"""Focused tests for SAM opportunity enrichment and scoring."""

from datetime import date

from src.sam_analyzer import (
    description_text,
    extract_quote_channels,
    normalize_contacts,
    payment_amount,
    score_opportunity,
    supplier_evidence,
)


def test_description_text_unwraps_sam_json_and_html():
    text = description_text('{\"description\":\"<p>Provide pumps.</p> Second sentence.\"}')

    assert text == "Provide pumps. Second sentence."


def test_payment_amount_prefers_award_then_document_evidence():
    from_award = payment_amount({"award": {"amount": "125000"}}, "ceiling $2 million")
    from_document = payment_amount({"award": None}, "The estimated contract value is $2.5 million.")
    false_context = payment_amount({}, "NTE TBD. Q5.2: What is the maximum quantity?")
    false_year = payment_amount({}, "TOTAL COST $ $ BASE YEAR 2027")
    pricing_blank = payment_amount({}, "TOTAL PRICE __________________")
    unknown = payment_amount({}, "No value is stated.")

    assert from_award["amount"] == 125000.0
    assert from_award["confidence"] == "high"
    assert from_document["amount"] == 2_500_000.0
    assert from_document["confidence"] == "medium"
    assert false_context["amount"] is None
    assert false_year["amount"] is None
    assert pricing_blank["pricing_fields_present"] is True
    assert "filled" in pricing_blank["note"]
    assert unknown["amount"] is None


def test_contacts_and_score_are_evidence_based():
    opportunity = {
        "title": "Facilities services",
        "typeOfSetAsideDescription": "Total Small Business Set-Aside",
        "responseDeadLine": "2026-12-15T17:00:00-05:00",
        "description": "https://api.sam.gov/description",
    }
    contacts = normalize_contacts(
        {
            "pointOfContact": [
                {"fullName": "Pat Example", "email": "pat@example.gov", "phone": "555-0100"},
                {"fullname": "Pat Example", "email": "pat@example.gov", "phone": "555-0100"},
            ]
        }
    )
    score = score_opportunity(
        opportunity,
        document_text="The estimated contract value is $1 million.",
        payment={"amount": 1_000_000},
        contacts=contacts,
        document_count=2,
        as_of=date(2026, 11, 15),
    )

    assert len(contacts) == 1
    assert contacts[0]["name"] == "Pat Example"
    assert score["total"] >= 75
    assert score["financial_potential"] > score["deadline_runway"]
    assert "method" in score


def test_quote_channels_extract_submission_systems_emails_and_urls():
    channels = extract_quote_channels(
        {},
        "Submit your quote through PIEE at https://piee.eb.mil/quote or email bids@example.gov.",
    )

    values = {channel["value"] for channel in channels}
    assert "PIEE" in values
    assert "bids@example.gov" in values
    assert "https://piee.eb.mil/quote" in values


def test_supplier_evidence_requires_award_record():
    solicitation = {"noticeId": "sol-1", "title": "Unawarded requirement"}
    award = {
        "noticeId": "award-1",
        "uiLink": "https://sam.gov/opp/award-1/view",
        "award": {
            "number": "W1234-26-C-0001",
            "amount": "125000",
            "date": "2026-12-20",
            "awardee": {
                "name": "Acme Services",
                "ueiSAM": "ABC123",
                "contact": {"name": "Quoting Desk", "email": "quotes@acme.example"},
            },
        },
    }

    assert supplier_evidence(solicitation) == []
    suppliers = supplier_evidence(solicitation, [award])
    assert suppliers[0]["name"] == "Acme Services"
    assert suppliers[0]["uei"] == "ABC123"
    assert suppliers[0]["award_amount"] == 125000.0
    assert suppliers[0]["contact"]["email"] == "quotes@acme.example"
