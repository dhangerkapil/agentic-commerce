"""Booking on the ICC sandbox rail: the traveller's real approval, paid through Visa Intelligent
Commerce Connect (a fake Visa Acceptance on the wire), written as a booking.

``test_icc.py`` covers the rail itself. This covers what booking does with it: the approval
is redeemed, the purchase intent is limited to exactly the approved total, and the booking
carries the payment's references and says how it was paid — never a credential.
"""

from __future__ import annotations

import asyncio
import json

from travel_concierge import store
from travel_concierge.payments import ledger, provider
from test_icc import NEVER_STORED, IccRail, icc_env, keys  # noqa: F401 - the ICC rail, wired to a fake
from test_payment_booking import SESSION, USER, _agree, _bookings, _confirm, _quote, client  # noqa: F401


def test_an_approved_trip_is_paid_through_icc_and_its_booking_carries_references_only(client, keys, icc_env):
    itinerary_id, hold_id, total = _quote(client)
    rail = IccRail(keys)
    # The deployed demos run with demo identities; on this rail they pay with the sandbox test card.
    rail.bind(user=USER, session=SESSION, verified=False)
    provider.set_provider(rail.provider)
    _agree()
    booked = _confirm(itinerary_id, hold_id)
    assert booked.get("booking_status") == "confirmed", booked
    assert booked["payment"] == {"provider": "visa_icc", "simulated": False, "status": "authorized"}
    assert "Visa Intelligent Commerce Connect" in booked["disclaimer"] and "not captured" in booked["disclaimer"]
    assert "sandbox passkey value" in booked["disclaimer"]
    (row,) = _bookings()
    payment = row["payment"]
    assert (payment["provider"], payment["simulated"], payment["status"], payment["exposure"]) == (
        "visa_icc", False, "authorized", "HELD")
    assert (payment["references"]["passkey"], payment["references"]["card"]) == ("sandbox_test_value", "sandbox_test_card")
    assert rail.visa.ops() == ["tokenize", "enroll", "instruction", "credentials", "authorize", "confirm"]
    mandate = rail.visa.body("instruction")["mandates"][0]
    assert mandate["declineThreshold"] == {"amount": provider.Purchase.money(total), "currencyCode": "USD"}
    authorized = rail.visa.body("authorize")["orderInformation"]["amountDetails"]
    assert authorized["totalAmount"] == provider.Purchase.money(total)
    record = asyncio.run(ledger.read(row["id"], USER))
    assert (record["state"], record["report"], record["provider"]) == ("authorized", "reported", "visa_icc")
    written = json.dumps([row, *asyncio.run(store.query("payments", USER, limit=50))])
    for value in NEVER_STORED:
        assert value not in written


def test_a_declined_icc_payment_books_nothing(client, keys, icc_env):
    itinerary_id, hold_id, _ = _quote(client)
    rail = IccRail(keys)
    rail.visa.modes["authorize"] = "decline"
    rail.bind(user=USER, session=SESSION, verified=False)
    provider.set_provider(rail.provider)
    _agree()
    result = _confirm(itinerary_id, hold_id)
    assert result.get("booking_status") != "confirmed", result
    assert _bookings() == []
    assert rail.visa.body("confirm")["confirmationData"][0]["processorInformation"]["transactionStatus"] == "DECLINED"
