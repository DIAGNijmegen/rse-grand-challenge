from datetime import timedelta
from typing import NamedTuple

import pytest
from django.utils.timezone import now

from grandchallenge.invoices.models import (
    Invoice,
    PaymentStatusChoices,
    PaymentTypeChoices,
)
from tests.factories import ChallengeFactory
from tests.invoices_tests.factories import InvoiceFactory

EURO = 1000 * 100


class Budget(NamedTuple):
    available: int
    authorized: int
    consumed: int
    written_off: int


def get_budget(*, invoice: Invoice) -> Budget:
    invoice = Invoice.objects.with_budget_authorization().get(pk=invoice.pk)

    return Budget(
        available=invoice.available_capacity_reservation_euro_millicents,
        authorized=invoice.authorized_capacity_reservation_euro_millicents,
        consumed=invoice.consumed_capacity_reservation_euro_millicents,
        written_off=invoice.written_off_capacity_reservation_euro_millicents,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "compute_cost_euro_millicents,storage_cost_euro_millicents,payment_status,expected_percent",
    (
        (60_000, 40_000, PaymentStatusChoices.PAID, 50),
        (2 * EURO, 1 * EURO, PaymentStatusChoices.PAID, 100),
        (2 * EURO, 1 * EURO, PaymentStatusChoices.CANCELLED, None),
    ),
)
def test_consumed_capacity_reservation_percent(
    compute_cost_euro_millicents,
    storage_cost_euro_millicents,
    payment_status,
    expected_percent,
):
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=compute_cost_euro_millicents,
        storage_cost_euro_millicents=storage_cost_euro_millicents,
        payment_status=payment_status,
    )
    invoice = Invoice.objects.with_budget_authorization().get(pk=invoice.pk)

    assert invoice.consumed_capacity_reservation_percent == expected_percent


##########
# PREPAID
#########
@pytest.mark.django_db
def test_prepaid_no_utilization_positive_balance():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=2 * EURO, authorized=2 * EURO, consumed=0, written_off=0
    )


@pytest.mark.django_db
def test_prepaid_utilization_positive_balance():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=1 * EURO,
        authorized=2 * EURO,
        consumed=1 * EURO,
        written_off=0,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payment_status",
    (
        PaymentStatusChoices.INITIALIZED,
        PaymentStatusChoices.REQUESTED,
        PaymentStatusChoices.ISSUED,
        PaymentStatusChoices.CANCELLED,
    ),
)
@pytest.mark.parametrize(
    "expires_on",
    (
        now() + timedelta(days=2),  # Not expired
        now() - timedelta(days=2),  # Expired
    ),
)
@pytest.mark.parametrize(
    "compute_cost_euro_millicents,storage_cost_euro_millicents",
    (
        (1, 0),
        (0, 1),
    ),
)
def test_prepaid_no_utilization_zero_balance(
    payment_status,
    expires_on,
    compute_cost_euro_millicents,
    storage_cost_euro_millicents,
):
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=compute_cost_euro_millicents,
        storage_cost_euro_millicents=storage_cost_euro_millicents,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=payment_status,
        expires_on=expires_on,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0, authorized=0, consumed=0, written_off=1
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payment_status",
    (
        PaymentStatusChoices.INITIALIZED,
        PaymentStatusChoices.REQUESTED,
        PaymentStatusChoices.ISSUED,
        PaymentStatusChoices.CANCELLED,
    ),
)
def test_prepaid_overutilization_negative_balance(payment_status):
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=2 * EURO,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=payment_status,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0, authorized=0, consumed=0, written_off=3 * EURO
    )


@pytest.mark.django_db
def test_prepaid_utilization_expired_zero_balance():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=4,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0, authorized=4 * EURO, consumed=1 * EURO, written_off=0
    )


@pytest.mark.django_db
def test_prepaid_overutilization_expired_negative_balance():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=2 * EURO,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),  # Expired
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0,
        authorized=1 * EURO,
        consumed=1 * EURO,
        written_off=2 * EURO,
    )


##########
# POSTPAID
#########


@pytest.mark.parametrize(
    "prepaid_payment_status,postpaid_payment_status",
    (
        (PaymentStatusChoices.PAID, PaymentStatusChoices.INITIALIZED),
        (PaymentStatusChoices.PAID, PaymentStatusChoices.REQUESTED),
        (PaymentStatusChoices.PAID, PaymentStatusChoices.ISSUED),
        (PaymentStatusChoices.PAID, PaymentStatusChoices.PAID),
        (None, PaymentStatusChoices.PAID),
    ),
)
@pytest.mark.django_db
def test_postpaid_no_utilization(
    prepaid_payment_status,
    postpaid_payment_status,
):
    challenge = ChallengeFactory()
    if prepaid_payment_status is not None:
        InvoiceFactory(
            challenge=challenge,
            capacity_reservation_euros=1,
            compute_cost_euro_millicents=0,
            storage_cost_euro_millicents=0,
            payment_type=PaymentTypeChoices.PREPAID,
            payment_status=prepaid_payment_status,
        )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=postpaid_payment_status,
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=2 * EURO, authorized=2 * EURO, consumed=0, written_off=0
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "prepaid_payment_status, postpaid_payment_status",
    (
        (
            PaymentStatusChoices.PAID,
            PaymentStatusChoices.CANCELLED,
        ),
        (
            PaymentStatusChoices.INITIALIZED,
            PaymentStatusChoices.INITIALIZED,
        ),
        (
            PaymentStatusChoices.INITIALIZED,
            PaymentStatusChoices.REQUESTED,
        ),
        (
            PaymentStatusChoices.INITIALIZED,
            PaymentStatusChoices.ISSUED,
        ),
        (
            PaymentStatusChoices.INITIALIZED,
            PaymentStatusChoices.CANCELLED,
        ),
        (
            PaymentStatusChoices.REQUESTED,
            PaymentStatusChoices.INITIALIZED,
        ),
        (
            PaymentStatusChoices.REQUESTED,
            PaymentStatusChoices.REQUESTED,
        ),
        (
            PaymentStatusChoices.REQUESTED,
            PaymentStatusChoices.ISSUED,
        ),
        (
            PaymentStatusChoices.REQUESTED,
            PaymentStatusChoices.CANCELLED,
        ),
        (
            PaymentStatusChoices.ISSUED,
            PaymentStatusChoices.INITIALIZED,
        ),
        (
            PaymentStatusChoices.ISSUED,
            PaymentStatusChoices.REQUESTED,
        ),
        (
            PaymentStatusChoices.ISSUED,
            PaymentStatusChoices.ISSUED,
        ),
        (
            PaymentStatusChoices.ISSUED,
            PaymentStatusChoices.CANCELLED,
        ),
        (
            PaymentStatusChoices.CANCELLED,
            PaymentStatusChoices.INITIALIZED,
        ),
        (
            PaymentStatusChoices.CANCELLED,
            PaymentStatusChoices.REQUESTED,
        ),
        (
            PaymentStatusChoices.CANCELLED,
            PaymentStatusChoices.ISSUED,
        ),
        (
            PaymentStatusChoices.CANCELLED,
            PaymentStatusChoices.CANCELLED,
        ),
    ),
)
def test_postpaid_postpaid_status_interaction_zero_balance(
    prepaid_payment_status, postpaid_payment_status
):
    challenge = ChallengeFactory()
    if prepaid_payment_status is not None:
        InvoiceFactory(
            challenge=challenge,
            capacity_reservation_euros=1,
            compute_cost_euro_millicents=0,
            storage_cost_euro_millicents=0,
            payment_type=PaymentTypeChoices.PREPAID,
            payment_status=prepaid_payment_status,
        )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=postpaid_payment_status,
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=0, authorized=0, consumed=0, written_off=0
    )


@pytest.mark.django_db
def test_postpaid_with_expired_paid_prepaid():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=2 * EURO, authorized=2 * EURO, consumed=0, written_off=0
    )


@pytest.mark.django_db
def test_postpaid_utilized():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=4,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=3 * EURO,
        authorized=4 * EURO,
        consumed=1 * EURO,
        written_off=0,
    )


@pytest.mark.django_db
def test_postpaid_utilized_but_expired():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=4,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
        follow_up_on=now() - timedelta(days=3),
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=0, authorized=4 * EURO, consumed=1 * EURO, written_off=0
    )


@pytest.mark.django_db
def test_postpaid_overutilized():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=2 * EURO,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=0,
        authorized=1 * EURO,
        consumed=1 * EURO,
        written_off=2 * EURO,
    )


@pytest.mark.django_db
def test_postpaid_overutilized_but_expired():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=2 * EURO,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
        follow_up_on=now() - timedelta(days=3),
    )

    assert get_budget(invoice=postpaid_invoice) == Budget(
        available=0,
        authorized=1 * EURO,
        consumed=1 * EURO,
        written_off=2 * EURO,
    )


##########
# COMPLIMENTARY
#########


@pytest.mark.django_db
def test_complimentary_no_utilization_positive_balance():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        payment_status=PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=1 * EURO, authorized=1 * EURO, consumed=0, written_off=0
    )


@pytest.mark.django_db
def test_complimentary_cancelled():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        payment_status=PaymentStatusChoices.CANCELLED,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0, authorized=0, consumed=0, written_off=0
    )


@pytest.mark.django_db
def test_complimentary_utilized():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=4,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        payment_status=PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=3 * EURO,
        authorized=4 * EURO,
        consumed=1 * EURO,
        written_off=0,
    )


@pytest.mark.django_db
def test_complimentary_utilized_but_expired():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=4,
        compute_cost_euro_millicents=60_000,
        storage_cost_euro_millicents=40_000,
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        payment_status=PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0, authorized=4 * EURO, consumed=1 * EURO, written_off=0
    )


@pytest.mark.django_db
def test_complimentary_overutilized_but_expired():
    invoice = InvoiceFactory(
        challenge=ChallengeFactory(),
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=2 * EURO,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        payment_status=PaymentStatusChoices.PAID,
        expires_on=now().date() - timedelta(days=2),
    )

    assert get_budget(invoice=invoice) == Budget(
        available=0,
        authorized=1 * EURO,
        consumed=1 * EURO,
        written_off=2 * EURO,
    )


@pytest.mark.django_db
def test_multiple_challenges_do_not_mix_prepaid():
    challenge_with_prepaid = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge_with_prepaid,
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )
    challenge_without_prepaid = ChallengeFactory()
    postpaid_invoice = InvoiceFactory(
        challenge=challenge_without_prepaid,
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.INITIALIZED,
        follow_up_on=now() - timedelta(days=3),
    )

    assert get_budget(invoice=postpaid_invoice).available == 0

    # Add prepaid
    InvoiceFactory(
        challenge=challenge_without_prepaid,
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=Invoice.PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=postpaid_invoice).available == 1 * EURO


@pytest.mark.django_db
def test_paid_invoice_storage_cost_consumes_capacity_reservation():
    invoice = InvoiceFactory(
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=1 * EURO,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )

    assert get_budget(invoice=invoice) == Budget(
        available=1 * EURO,
        authorized=2 * EURO,
        consumed=1 * EURO,
        written_off=0,
    )
