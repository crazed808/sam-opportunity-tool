"""Focused tests for public supplier research and RFQ drafting."""

from decimal import Decimal

from src.business_model import BusinessProfile, calculate_quote_economics
from src.sam_suppliers import (
    build_business_case,
    build_quote_questions,
    build_rfq_draft,
    build_supplier_queries,
    classify_rfq,
    discover_sam_entity_suppliers,
    discover_suppliers,
    extract_requirements,
)


class FakeSearcher:
    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        return [
            {
                "url": "https://acme.example/pumps",
                "title": "Acme Hydraulic Pump Manufacturer — U.S. Supplier",
                "snippet": "American manufacturer. Request a quote for hydraulic pumps.",
            }
        ]

    def fetch_page(self, url: str) -> dict[str, object]:
        return {
            "url": url,
            "title": "Acme Pumps Contact",
            "text": "United States manufacturer of hydraulic pumps. Email sales@acme.example for quotes.",
            "links": [{"href": "/contact", "text": "Contact sales"}],
        }


def _row() -> dict[str, object]:
    return {
        "title": "Hydraulic pump replacement",
        "solicitation_number": "ABC-123",
        "response_deadline": "2026-12-01T17:00:00Z",
        "naics_codes": ["322299"],
        "description_text_excerpt": "Provide 10 each NSN 1234-56-789-0123 hydraulic pumps.",
        "government_contacts": [{"name": "Pat Example", "email": "pat@example.gov"}],
        "documents": [],
    }


def test_quote_economics_uses_gross_margin_not_markup():
    result = calculate_quote_economics(
        Decimal("100"),
        10,
        target_gross_margin=Decimal("0.18"),
    )

    assert result["landed_cost"] == Decimal("1000.00")
    assert result["bid_price"] == Decimal("1219.51")
    assert result["expected_profit"] == Decimal("219.51")


def test_business_profile_and_business_case_preserve_unknown_quote_cost():
    profile = BusinessProfile.from_env(
        {
            "BUSINESS_CONTACT_NAME": "Alex Example",
            "BUSINESS_NAME": "Example Supplies",
            "CAGE_CODE": "1A2B3",
            "PREFERRED_DISTRIBUTORS": "Example Parts, , Sample Wholesale",
            "TARGET_GROSS_MARGIN": "0.18",
        }
    )
    case = build_business_case(_row(), profile)

    assert case["source_system"] == "SAM.gov"
    assert case["preferred_distributors"] == ("Example Parts", "Sample Wholesale")
    assert case["target_gross_margin"] == 0.18
    assert case["status"] == "quote_required"
    assert case["bid_price"] is None


def test_quote_questions_are_contract_specific_for_hazardous_waste():
    row = _row()
    row["title"] = "Hazardous Chemical Waste Packaging, Transportation, and Disposal"
    row["description_text_excerpt"] = (
        "The contractor will package, transport, and dispose of chemical waste, including "
        "two PIH pails and uranyl acetate."
    )

    category, questions = build_quote_questions(row)

    assert classify_rfq(row) == "hazardous_waste"
    assert category == "hazardous_waste"
    assert any("PIH pails" in question for question in questions)
    assert any("uranyl acetate" in question for question in questions)
    assert not any("country of origin" in question.casefold() for question in questions)


class FakeEntityResponse:
    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {
            "entityData": [
                {
                    "entityRegistration": {
                        "ueiSAM": "ABC123",
                        "legalBusinessName": "Acme Hydraulic LLC",
                        "cageCode": "1A2B3",
                    },
                    "coreData": {
                        "physicalAddress": {
                            "addressLine1": "1 Main St",
                            "city": "Austin",
                            "stateOrProvinceCode": "TX",
                            "zipCode": "78701",
                            "countryCode": "USA",
                        }
                    },
                    "assertions": {
                        "goodsAndServices": {
                            "naicsList": [
                                {
                                    "naicsCode": "322299",
                                    "naicsDescription": "Converted paper product manufacturing",
                                    "sbaSmallBusiness": "Y",
                                }
                            ]
                        }
                    },
                    "pointsOfContact": {
                        "electronicBusinessPOC": {
                            "firstName": "Quoting",
                            "lastName": "Desk",
                        }
                    },
                }
            ]
        }


class FakeEntitySession:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: object) -> FakeEntityResponse:
        return FakeEntityResponse()



def test_sam_entity_directory_returns_naics_and_public_contact_evidence():
    candidates = discover_sam_entity_suppliers(
        _row(),
        "redacted-key",
        max_results=1,
        session=FakeEntitySession(),
    )

    assert candidates[0]["name"] == "Acme Hydraulic LLC"
    assert candidates[0]["uei"] == "ABC123"
    assert candidates[0]["small_business"] is True
    assert candidates[0]["contact_name"] == "Quoting Desk"
    assert candidates[0]["address"].endswith("TX, 78701")
    assert candidates[0]["match_type"] == "naics_directory_match"
    assert candidates[0]["match_score"] == 60

def test_requirements_extract_nsn_and_quantity_from_listing_text():
    requirements = extract_requirements(_row())

    assert requirements[0]["nsns"] == ["1234567890123"]
    assert requirements[0]["quantities"] == [10]



def test_rfq_draft_repairs_pdf_spacing_and_formats_deadline():
    row = _row()
    row["title"] = "DroneShield Immediate Response Kit Associated Equipment"
    row["solicitation_number"] = "FA301627Q0018"
    row["response_deadline"] = "2026-11-24T14:00:00-06:00"
    row["description_text_excerpt"] = (
        "So licitation # FA301627Q0018 is an RFQ for the Brand Name products. "
        "Pl ease complete this Schedule of Supplies/Services. "
        "Thecontractor shall deliver the samples, Areyou able to quote, and Wecan provide shipping, "
        "Canit include the SDS, Canthe vendor confirm, Canyou provide Theitems list, and "
        "Freeon Board point applies to the delivery requirement. "
        "--------------------------------------------------------------------------------"
    )

    body = build_rfq_draft(row)["body"]

    assert "Response deadline: November 24, 2026 at 2:00 PM UTC-06:00" in body
    assert "Solicitation: FA301627Q0018" in body
    assert "So licitation" not in body
    assert "Pl ease" not in body
    assert "--------" not in body
    assert "The contractor" in body
    assert "Are you" in body
    assert "We can" in body
    assert "Free On" in body
    assert "Can it" in body
    assert "Can the" in body
    assert "Can you" in body
    assert "The items" in body

def test_supplier_queries_include_identifying_part_data():
    queries = build_supplier_queries(_row())

    assert any("1234567890123" in query for query in queries)
    assert any("manufacturer" in query for query in queries)


def test_discovery_returns_evidence_and_unsent_rfq_draft():
    result = discover_suppliers(_row(), FakeSearcher(), max_candidates=2)

    assert result["supplier_discovery_status"] == "complete"
    assert result["supplier_candidates"][0]["emails"] == ["sales@acme.example"]
    assert result["supplier_candidates"][0]["us_evidence"] is True
    assert result["rfq_draft"]["status"] == "draft_only"
    assert "not a government purchase order" in result["rfq_draft"]["body"]


def test_rfq_draft_never_requires_a_recipient_or_send_operation():
    draft = build_rfq_draft(_row())

    assert draft["to"] == ""
    assert draft["status"] == "draft_only"
    assert "[Your company]" in draft["body"]
    assert "Items / requirement details:" in draft["body"]
    assert "CAGE: [Your CAGE code]" in draft["body"]


def test_rfq_draft_is_ready_for_review_with_recipient_and_references():
    row = _row()
    row["ui_link"] = "https://sam.gov/opp/example"
    row["documents"] = [{"name": "Solicitation PDF", "url": "https://sam.gov/files/example.pdf"}]

    draft = build_rfq_draft(
        row,
        {"name": "Acme Hydraulic LLC", "emails": ["sales@acme.example"]},
    )

    assert draft["to"] == "sales@acme.example"
    assert draft["ready_for_send"] is True
    assert draft["subject"].startswith("RFQ Request | Hydraulic pump replacement")
    assert "Please quote the exact NSN" in draft["body"]
    assert len(draft["references"]) == 2
    assert len(draft["body"].splitlines()) < 35
    assert "SAM.gov listing: https://sam.gov/opp/example" in draft["body"]
    assert "Solicitation PDF: https://sam.gov/files/example.pdf" in draft["body"]


class IrrelevantSearcher(FakeSearcher):
    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        return [
            {
                "url": "https://unrelated.example/services",
                "title": "United States Equipment Services",
                "snippet": "US services and sales contact information.",
            }
        ]

    def fetch_page(self, url: str) -> dict[str, object]:
        return {
            "url": url,
            "title": "United States Equipment Services",
            "text": "United States equipment services and sales.",
            "links": [{"href": "/contact", "text": "Contact sales"}],
        }


def test_discovery_rejects_public_results_without_requirement_match():
    result = discover_suppliers(_row(), IrrelevantSearcher(), max_candidates=2)

    assert result["supplier_candidates"] == []
    assert result["supplier_discovery_status"] == "no_public_matches"
