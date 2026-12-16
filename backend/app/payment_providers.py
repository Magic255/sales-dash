"""Provider-neutral supplier payout adapters.

The simulator deliberately never contacts a bank or mobile-money network and
never changes an accounts-payable balance. Live adapters must be added only
after provider credentials, licensing/contract checks, webhook verification,
and maker-checker controls are in place.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol
from uuid import uuid4


@dataclass(frozen=True)
class PayoutRequest:
    company_id: str
    supplier_id: str
    channel: str
    provider: str
    destination_reference: str
    amount: Decimal
    currency: str
    idempotency_key: str


@dataclass(frozen=True)
class PayoutResult:
    provider: str
    provider_transaction_id: str
    status: str
    simulated: bool
    message: str


class PaymentProvider(Protocol):
    """Minimal contract shared by mobile-money and bank payout adapters."""

    provider_name: str

    def submit(self, payout: PayoutRequest) -> PayoutResult: ...


class SimulatedPaymentProvider:
    """Offline sandbox adapter. A simulated result is never a real payment."""

    provider_name = "simulation"

    def submit(self, payout: PayoutRequest) -> PayoutResult:
        if payout.channel not in {"mobile_money", "bank_transfer"}:
            raise ValueError("Unsupported supplier payout channel.")
        if not payout.company_id or not payout.supplier_id:
            raise ValueError("Company and supplier are required.")
        if not payout.destination_reference or len(payout.destination_reference) > 160:
            raise ValueError("A masked beneficiary reference is required.")
        if not payout.idempotency_key or len(payout.idempotency_key) > 120:
            raise ValueError("A bounded idempotency key is required.")
        try:
            amount = Decimal(payout.amount)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("Payout amount must be a valid decimal.") from None
        if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
            raise ValueError("Payout amount must be positive with at most two decimals.")
        if len(payout.currency) != 3 or payout.currency != payout.currency.upper():
            raise ValueError("Currency must be an uppercase three-letter code.")
        return PayoutResult(
            provider=self.provider_name,
            provider_transaction_id=f"SIM-{uuid4()}",
            status="simulated_success",
            simulated=True,
            message="Simulation only: no funds were sent and no supplier balance was settled.",
        )


def get_payment_provider(name: str) -> PaymentProvider:
    """Resolve only explicitly supported adapters; live providers are not enabled."""
    if name == "simulation":
        return SimulatedPaymentProvider()
    raise ValueError("Live payment providers are not configured in this release.")
