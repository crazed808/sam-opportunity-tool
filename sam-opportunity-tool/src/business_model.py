"""Business profile and quote economics for the SAM/DIBBS resale workflow."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Mapping


_CENTS = Decimal("0.01")


@dataclass(frozen=True)
class BusinessProfile:
    contact_name: str = "[Your name]"
    company_name: str = "[Your company]"
    cage_code: str = "[Your CAGE code]"
    email: str = ""
    phone: str = ""
    website: str = ""
    target_gross_margin: Decimal = Decimal("0.18")
    preferred_distributors: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "BusinessProfile":
        env = os.environ if environ is None else environ
        raw_margin = env.get("TARGET_GROSS_MARGIN", "0.18").strip()
        try:
            margin = Decimal(raw_margin)
        except InvalidOperation as exc:
            raise ValueError("TARGET_GROSS_MARGIN must be a decimal between 0 and 1") from exc
        if not Decimal("0") <= margin < Decimal("1"):
            raise ValueError("TARGET_GROSS_MARGIN must be a decimal between 0 and 1")
        return cls(
            contact_name=env.get("BUSINESS_CONTACT_NAME", "[Your name]").strip() or "[Your name]",
            company_name=env.get("BUSINESS_NAME", "[Your company]").strip() or "[Your company]",
            cage_code=env.get("CAGE_CODE", "[Your CAGE code]").strip() or "[Your CAGE code]",
            email=env.get("BUSINESS_EMAIL", "").strip(),
            phone=env.get("BUSINESS_PHONE", "").strip(),
            website=env.get("BUSINESS_WEBSITE", "").strip(),
            target_gross_margin=margin,
            preferred_distributors=tuple(
                name for part in env.get("PREFERRED_DISTRIBUTORS", "").split(",")
                if (name := part.strip())
            ),
        )

    @property
    def margin_percent(self) -> str:
        return f"{self.target_gross_margin * 100:g}%"


def calculate_quote_economics(
    unit_cost: Decimal | int | float | str | None,
    quantity: int | None,
    *,
    target_gross_margin: Decimal = Decimal("0.18"),
    shipping_cost: Decimal | int | float | str = Decimal("0"),
    other_costs: Decimal | int | float | str = Decimal("0"),
) -> dict[str, object]:
    """Calculate a bid only when a real wholesale cost and quantity are known."""

    if unit_cost is None or quantity is None or quantity < 1:
        return {
            "status": "quote_required",
            "unit_cost": None,
            "quantity": quantity,
            "landed_cost": None,
            "bid_price": None,
            "expected_profit": None,
            "gross_margin": target_gross_margin,
        }
    margin = Decimal(str(target_gross_margin))
    if not Decimal("0") <= margin < Decimal("1"):
        raise ValueError("target_gross_margin must be a decimal between 0 and 1")
    cost = Decimal(str(unit_cost)) * quantity + Decimal(str(shipping_cost)) + Decimal(str(other_costs))
    bid = (cost / (Decimal("1") - margin)).quantize(_CENTS, rounding=ROUND_HALF_UP)
    profit = (bid - cost).quantize(_CENTS, rounding=ROUND_HALF_UP)
    return {
        "status": "calculated",
        "unit_cost": Decimal(str(unit_cost)).quantize(_CENTS, rounding=ROUND_HALF_UP),
        "quantity": quantity,
        "landed_cost": cost.quantize(_CENTS, rounding=ROUND_HALF_UP),
        "bid_price": bid,
        "expected_profit": profit,
        "gross_margin": margin,
    }
