from decimal import Decimal

import pytest

from app.payment_providers import (
    PayoutRequest,
    SimulatedPaymentProvider,
    get_payment_provider,
)


def _request(**overrides):
    values = dict(
        company_id="company-1",
        supplier_id="supplier-1",
        channel="mobile_money",
        provider="simulation",
        destination_reference="•••• 1234",
        amount=Decimal("25000.00"),
        currency="TZS",
        idempotency_key="supplier-1-invoice-42",
    )
    values.update(overrides)
    return PayoutRequest(**values)


def test_simulator_returns_explicit_non_payment_result():
    result = SimulatedPaymentProvider().submit(_request())
    assert result.provider == "simulation"
    assert result.status == "simulated_success"
    assert result.simulated is True
    assert "no funds were sent" in result.message
    assert result.provider_transaction_id.startswith("SIM-")


@pytest.mark.parametrize("channel", ["bank_transfer", "mobile_money"])
def test_simulator_supports_both_channels(channel):
    result = SimulatedPaymentProvider().submit(_request(channel=channel))
    assert result.simulated is True


def test_simulator_rejects_invalid_amount_and_currency():
    with pytest.raises(ValueError):
        SimulatedPaymentProvider().submit(_request(amount=Decimal("-1")))
    with pytest.raises(ValueError):
        SimulatedPaymentProvider().submit(_request(currency="tzs"))


def test_live_provider_is_not_silently_enabled():
    with pytest.raises(ValueError, match="not configured"):
        get_payment_provider("live-bank")
