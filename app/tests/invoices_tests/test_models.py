from contextlib import nullcontext
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest
from dateutil.utils import today
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.timezone import datetime, now

from grandchallenge.challenges.models import Challenge
from grandchallenge.invoices.models import (
    Invoice,
    PaymentStatusChoices,
    PaymentTypeChoices,
)
from tests.factories import (
    ChallengeFactory,
    ChallengeRequestBudgetEstimateFactory,
)
from tests.invoices_tests.factories import InvoiceFactory

EURO = 1000 * 100


def euro_millicents_to_euros(*, euro_millicents: int | float) -> int:
    return round(euro_millicents / 1000 / 100)


def refresh_invoice(*, invoice: Invoice) -> Invoice:
    return (
        Invoice.objects.prefetch_related(
            models.Prefetch(
                "challenge",
                queryset=Challenge.objects.with_invoices_with_budget_authorization(),
            )
        )
        .with_budget_authorization()
        .get(pk=invoice.pk)
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payment_status, required_field_name, field_value, expected_error_message",
    (
        (
            PaymentStatusChoices.ISSUED,
            "issued_on",
            None,
            "When setting the payment status to 'Issued', you must set the 'Issued on' date.",
        ),
        (
            PaymentStatusChoices.ISSUED,
            "internal_invoice_number",
            "",
            "When setting the payment status to 'Issued', you must specify the internal invoice number.",
        ),
        (
            PaymentStatusChoices.ISSUED,
            "internal_client_number",
            "",
            "When setting the payment status to 'Issued', you must specify the internal client number.",
        ),
        (
            PaymentStatusChoices.PAID,
            "paid_on",
            None,
            "When setting the payment status to 'Paid', you must set the 'Paid on' date.",
        ),
    ),
)
def test_payment_status_required_fields(
    payment_status, required_field_name, field_value, expected_error_message
):
    invoice = InvoiceFactory(
        payment_status=payment_status,
    )

    setattr(invoice, required_field_name, field_value)
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert e.value.messages[0] == expected_error_message


@pytest.mark.django_db
def test_payment_type_complimentary_requires_internal_comments():
    invoice = InvoiceFactory(
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
    )
    invoice.internal_comments = ""
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert (
        "Please explain why the invoice is complimentary in the internal comments."
        == e.value.messages[0]
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payment_status, context",
    (
        (PaymentStatusChoices.PAID, nullcontext()),
        (PaymentStatusChoices.CANCELLED, nullcontext()),
        (
            PaymentStatusChoices.ISSUED,
            pytest.raises(
                ValidationError,
                match="Complimentary invoices must have a 'Paid' or 'Cancelled' status.",
            ),
        ),
        (
            PaymentStatusChoices.INITIALIZED,
            pytest.raises(
                ValidationError,
                match="Complimentary invoices must have a 'Paid' or 'Cancelled' status.",
            ),
        ),
        (
            PaymentStatusChoices.REQUESTED,
            pytest.raises(
                ValidationError,
                match="Complimentary invoices must have a 'Paid' or 'Cancelled' status.",
            ),
        ),
    ),
)
def test_payment_type_complimentary_requires_paid_or_cancelled(
    payment_status, context
):
    invoice = InvoiceFactory(
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
    )
    invoice.payment_status = payment_status
    with context:
        invoice.full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payment_type", (PaymentTypeChoices.PREPAID, PaymentTypeChoices.POSTPAID)
)
@pytest.mark.parametrize(
    "required_field_name, expected_error_message",
    (
        (
            "contact_name",
            "Contact name is required for non-complimentary invoices.",
        ),
        (
            "contact_email",
            "Contact email is required for non-complimentary invoices.",
        ),
        (
            "billing_address",
            "Billing address is required for non-complimentary invoices.",
        ),
        (
            "vat_number",
            "VAT number is required for non-complimentary invoices.",
        ),
    ),
)
def test_payment_type_non_complimentary_requires_details(
    payment_type, required_field_name, expected_error_message
):
    invoice = InvoiceFactory()
    setattr(invoice, required_field_name, "")
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert expected_error_message == e.value.messages[0]


@pytest.mark.parametrize(
    "payment_status",
    set(PaymentStatusChoices).difference([PaymentStatusChoices.INITIALIZED]),
)
@pytest.mark.parametrize(
    "payment_type", (PaymentTypeChoices.PREPAID, PaymentTypeChoices.POSTPAID)
)
@pytest.mark.django_db
def test_total_reservation_cannot_change(payment_status, payment_type):
    invoice = InvoiceFactory(
        payment_type=payment_type,
        payment_status=payment_status,
        support_reservation_euros=0,
        capacity_reservation_euros=3,
    )
    invoice.support_reservation_euros = 1
    with pytest.raises(ValidationError) as e:
        invoice.clean()
    assert "The total amount may not change" in e.value.message

    invoice.capacity_reservation_euros = 2
    with nullcontext():
        invoice.clean()


@pytest.mark.django_db
def test_total_reservation_can_change_for_initialized_payment_status():
    invoice = InvoiceFactory(
        payment_status=PaymentStatusChoices.INITIALIZED,
        support_reservation_euros=0,
        capacity_reservation_euros=3,
    )
    invoice.support_reservation_euros = 1
    with nullcontext():
        invoice.clean()


@pytest.mark.django_db
def test_total_reservation_can_change_for_complimentary_invoices():
    invoice = InvoiceFactory(
        payment_type=PaymentTypeChoices.COMPLIMENTARY,
        support_reservation_euros=0,
        capacity_reservation_euros=3,
    )
    invoice.support_reservation_euros = 1
    with nullcontext():
        invoice.clean()


@pytest.mark.parametrize(
    "payment_type", (PaymentTypeChoices.PREPAID, PaymentTypeChoices.POSTPAID)
)
@pytest.mark.django_db
def test_updating_total_reservation_and_status_simultaneously_is_possible(
    payment_type,
):
    invoice = InvoiceFactory(
        payment_type=payment_type,
        payment_status=PaymentStatusChoices.INITIALIZED,
        support_reservation_euros=0,
        capacity_reservation_euros=3,
    )
    invoice.support_reservation_euros = 2
    invoice.payment_status = PaymentStatusChoices.REQUESTED
    with nullcontext():
        invoice.clean()


@pytest.mark.django_db
def test_invoices_cannot_be_deleted():
    invoice = InvoiceFactory()

    with pytest.raises(ValidationError):
        invoice.delete()

    assert Invoice.objects.filter(pk=invoice.pk).exists()

    with pytest.raises(ValidationError):
        Invoice.objects.filter(pk=invoice.pk).delete()

    assert Invoice.objects.filter(pk=invoice.pk).exists()


@pytest.mark.django_db
def test_invoice_default_expires_on(settings, mocker):
    assert (
        settings.CHALLENGE_INVOICES_DEFAULT_EXPIRE_AFTER_YEARS
    ), "Setting exists"

    settings.CHALLENGE_INVOICES_DEFAULT_EXPIRE_AFTER_YEARS = 2

    fixed_now = datetime(2025, 3, 1, 12, 0, 0, tzinfo=ZoneInfo("UTC"))
    mocker.patch(
        "grandchallenge.invoices.models.now",
        return_value=fixed_now,
    )
    invoice = InvoiceFactory()
    assert invoice.expires_on == date(2027, 3, 1)


@pytest.mark.django_db
def test_follow_up_on_valid():
    invoice = InvoiceFactory()
    invoice.follow_up_on = today() + timedelta(days=30)
    invoice.full_clean()


@pytest.mark.django_db
def test_follow_up_on_before_expires_on():
    invoice = InvoiceFactory()
    invoice.follow_up_on = today() + timedelta(days=30)
    invoice.expires_on = today() + timedelta(days=20)
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert (
        "Follow-up date must be before the expiry date." == e.value.messages[0]
    )


@pytest.mark.django_db
def test_follow_up_on_not_more_than_year_in_future():
    invoice = InvoiceFactory()
    invoice.follow_up_on = today() + timedelta(days=2 * 365)
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert (
        "Follow-up date cannot be more than a year into the future."
        == e.value.messages[0]
    )


@pytest.mark.django_db
def test_follow_up_on_required_for_initialized_postpaid():
    invoice = InvoiceFactory()
    invoice.payment_type = PaymentTypeChoices.POSTPAID
    invoice.payment_status = PaymentStatusChoices.INITIALIZED
    with pytest.raises(ValidationError) as e:
        invoice.full_clean()
    assert len(e.value.messages) == 1
    assert (
        "Follow-up date is required for initialized post-paid invoices."
        == e.value.messages[0]
    )

    # post-paid invoices in other states are fine without a follow-up date
    invoice2 = InvoiceFactory(payment_type=PaymentTypeChoices.POSTPAID)
    invoice2.full_clean()


@pytest.mark.parametrize(
    "invoice_kwargs, badge",
    (
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.INITIALIZED,
            ),
            '<span class="badge bg-info">Initialized</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.REQUESTED,
            ),
            '<span class="badge bg-info">Initialized</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.ISSUED,
                issued_on=now() + timedelta(days=1),
            ),
            '<span class="badge bg-info">Invoice Issued</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.CANCELLED,
            ),
            '<span class="badge bg-danger">Cancelled</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.PAID,
            ),
            '<span class="badge bg-success">Paid</span>',
        ),
    ),
)
def test_prepaid_invoice_status_badge(invoice_kwargs, badge):
    invoice = InvoiceFactory.build(
        payment_type=Invoice.PaymentTypeChoices.PREPAID,
        **invoice_kwargs,
    )
    assert invoice.get_status_badge() == badge


@pytest.mark.parametrize(
    "invoice_kwargs, badge",
    (
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.INITIALIZED,
            ),
            '<span class="badge bg-success">Reserved</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.REQUESTED,
            ),
            '<span class="badge bg-success">Reserved</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.ISSUED,
                issued_on=now() + timedelta(days=1),
            ),
            '<span class="badge bg-success">Invoice Issued</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.CANCELLED,
            ),
            '<span class="badge bg-danger">Cancelled</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.PAID,
            ),
            '<span class="badge bg-success">Paid</span>',
        ),
    ),
)
def test_postpaid_invoice_status_badge(invoice_kwargs, badge):
    invoice = InvoiceFactory.build(
        payment_type=Invoice.PaymentTypeChoices.POSTPAID,
        **invoice_kwargs,
    )
    assert invoice.get_status_badge() == badge


@pytest.mark.parametrize(
    "invoice_kwargs, badge",
    (
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.CANCELLED,
            ),
            '<span class="badge bg-danger">Cancelled</span>',
        ),
        (
            dict(
                payment_status=Invoice.PaymentStatusChoices.PAID,
            ),
            '<span class="badge bg-success">Paid</span>',
        ),
    ),
)
def test_complimentary_invoice_status_badge(invoice_kwargs, badge):
    invoice = InvoiceFactory.build(
        payment_type=Invoice.PaymentTypeChoices.COMPLIMENTARY,
        **invoice_kwargs,
    )
    assert invoice.get_status_badge() == badge


@pytest.mark.parametrize(
    "payment_type, payment_status",
    (
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.INITIALIZED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.REQUESTED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.ISSUED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.PAID),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.CANCELLED),
        (PaymentTypeChoices.COMPLIMENTARY, PaymentStatusChoices.PAID),
        (PaymentTypeChoices.COMPLIMENTARY, PaymentStatusChoices.CANCELLED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.REQUESTED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.ISSUED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.PAID),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.CANCELLED),
    ),
)
@pytest.mark.django_db
def test_postpaid_properties_unavailable_for_nonpostpaid_initialized_invoices(
    payment_type, payment_status
):
    invoice = InvoiceFactory(
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=payment_type,
        payment_status=payment_status,
    )
    invoice_updated = refresh_invoice(invoice=invoice)

    for prop in [
        "total_unpaid_costs_euro_millicents",
        "suggested_total_postpaid_amount_euro_millicents",
        "surplus_euro_millicents",
    ]:
        with pytest.raises(NotImplementedError):
            getattr(invoice_updated, prop)


@pytest.mark.django_db
def test_postpaid_properties_empty_if_no_costs_incurred():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )
    # Postpaid invoice (initialized)
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=0,  # no costs incurred
        storage_cost_euro_millicents=0,  # no costs incurred
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )
    postpaid_invoice = refresh_invoice(invoice=postpaid_invoice)

    assert postpaid_invoice.total_unpaid_costs_euro_millicents == 0
    assert not postpaid_invoice.suggested_total_postpaid_amount_euro_millicents
    assert not postpaid_invoice.surplus_euro_millicents


@pytest.mark.django_db
def test_postpaid_suggested_total_above_minimum_increment():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=20 * 1000 * 100,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )
    # Postpaid invoice (initialized)
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=1000,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=800 * 1000 * 100,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )
    postpaid_invoice = refresh_invoice(invoice=postpaid_invoice)

    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.total_unpaid_costs_euro_millicents
        )
        == 800
    )
    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.suggested_total_postpaid_amount_euro_millicents
        )
        == 1000
    )
    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.surplus_euro_millicents
        )
        == 200
    )


@pytest.mark.parametrize(
    "payment_type, payment_status",
    (
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.INITIALIZED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.REQUESTED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.ISSUED),
        (PaymentTypeChoices.PREPAID, PaymentStatusChoices.CANCELLED),
        (PaymentTypeChoices.COMPLIMENTARY, PaymentStatusChoices.CANCELLED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.INITIALIZED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.REQUESTED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.ISSUED),
        (PaymentTypeChoices.POSTPAID, PaymentStatusChoices.CANCELLED),
    ),
)
@pytest.mark.django_db
def test_postpaid_calculation_ignores_other_nonpaid_invoices(
    *, settings, payment_type, payment_status
):
    settings.CHALLENGE_POSTPAID_INVOICE_ROUNDING_INCREMENT = 50

    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=0,
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=100,
        compute_cost_euro_millicents=30 * EURO,
        storage_cost_euro_millicents=15 * EURO,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )

    postpaid_invoice_without_other = refresh_invoice(invoice=postpaid_invoice)
    expected = (45 * EURO, 50 * EURO, 5 * EURO)

    assert (
        postpaid_invoice_without_other.total_unpaid_costs_euro_millicents,
        postpaid_invoice_without_other.suggested_total_postpaid_amount_euro_millicents,
        postpaid_invoice_without_other.surplus_euro_millicents,
    ) == expected

    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=200,
        compute_cost_euro_millicents=100 * EURO,
        storage_cost_euro_millicents=100 * EURO,
        payment_type=payment_type,
        payment_status=payment_status,
    )

    postpaid_invoice_with_other = refresh_invoice(invoice=postpaid_invoice)

    assert (
        postpaid_invoice_with_other.total_unpaid_costs_euro_millicents,
        postpaid_invoice_with_other.suggested_total_postpaid_amount_euro_millicents,
        postpaid_invoice_with_other.surplus_euro_millicents,
    ) == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    "capacity_reservation_euros, expected_authorized",
    (
        pytest.param(5, True, id="with_capacity_reservation"),
        pytest.param(0, False, id="without_capacity_reservation"),
    ),
)
def test_paid_prepaid_capacity_reservation_authorizes_postpaid_invoice(
    *, capacity_reservation_euros, expected_authorized
):
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
        capacity_reservation_euros=capacity_reservation_euros,
    )
    postpaid_invoice = refresh_invoice(
        invoice=InvoiceFactory(
            challenge=challenge,
            payment_type=PaymentTypeChoices.POSTPAID,
            payment_status=PaymentStatusChoices.INITIALIZED,
            capacity_reservation_euros=3,
        )
    )

    assert postpaid_invoice.is_budget_authorized is expected_authorized


@pytest.mark.django_db
def test_postpaid_surplus_compute_on_prepaid_ignored():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=110
        * 1000
        * 100,  # incurred more than paid for
        storage_cost_euro_millicents=0,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )
    # Postpaid invoice (initialized)
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=0,  # no extra costs incurred
        storage_cost_euro_millicents=0,  # no extra costs incurred
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )
    postpaid_invoice = refresh_invoice(invoice=postpaid_invoice)

    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.total_unpaid_costs_euro_millicents
        )
        == 0
    )
    assert not postpaid_invoice.suggested_total_postpaid_amount_euro_millicents
    assert not postpaid_invoice.surplus_euro_millicents


@pytest.mark.django_db
def test_postpaid_suggested_costs_extra_storage_and_compute_incurred():
    challenge = ChallengeFactory()
    InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=20,
        compute_cost_euro_millicents=10 * 1000 * 100,
        storage_cost_euro_millicents=10 * 1000 * 100,
        payment_type=PaymentTypeChoices.PREPAID,
        payment_status=PaymentStatusChoices.PAID,
    )
    # Postpaid invoice (initialized)
    postpaid_invoice = InvoiceFactory(
        challenge=challenge,
        capacity_reservation_euros=100,
        compute_cost_euro_millicents=30 * 1000 * 100,
        storage_cost_euro_millicents=30 * 1000 * 100,
        payment_type=PaymentTypeChoices.POSTPAID,
        payment_status=PaymentStatusChoices.INITIALIZED,
    )
    postpaid_invoice = refresh_invoice(invoice=postpaid_invoice)

    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.total_unpaid_costs_euro_millicents
        )
        == 60
    )
    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.suggested_total_postpaid_amount_euro_millicents
        )
        == 250
    )
    assert (
        euro_millicents_to_euros(
            euro_millicents=postpaid_invoice.surplus_euro_millicents
        )
        == 190
    )


@pytest.mark.django_db
def test_utilization_priority_per_challenge():
    challenge_0 = ChallengeFactory()
    challenge_1 = ChallengeFactory()

    invoice_0_0 = InvoiceFactory(challenge=challenge_0)
    invoice_0_1 = InvoiceFactory(challenge=challenge_0)
    invoice_1_0 = InvoiceFactory(challenge=challenge_1)
    invoice_1_1 = InvoiceFactory(challenge=challenge_1)

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    challenge_0_prioritized_invoices = prioritized_invoices.filter(
        challenge=challenge_0
    )
    assert list(
        challenge_0_prioritized_invoices.values_list("pk", flat=True)
    ) == [invoice_0_0.pk, invoice_0_1.pk]
    assert list(
        challenge_0_prioritized_invoices.values_list(
            "utilization_priority", flat=True
        )
    ) == [1, 2]

    challenge_1_prioritized_invoices = prioritized_invoices.filter(
        challenge=challenge_1
    )
    assert list(
        challenge_1_prioritized_invoices.values_list("pk", flat=True)
    ) == [invoice_1_0.pk, invoice_1_1.pk]
    assert list(
        challenge_1_prioritized_invoices.values_list(
            "utilization_priority", flat=True
        )
    ) == [1, 2]


@pytest.mark.django_db
def test_utilization_priority_created():
    challenge = ChallengeFactory()

    invoice_0 = InvoiceFactory(challenge=challenge)
    invoice_1 = InvoiceFactory(challenge=challenge)

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_0.pk,
        invoice_1.pk,
    ]

    invoice_1.created = now() - timedelta(days=7)
    invoice_1.save()

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_1.pk,
        invoice_0.pk,
    ]


@pytest.mark.django_db
def test_utilization_priority_expiry_date():
    challenge = ChallengeFactory()

    invoice_0 = InvoiceFactory(challenge=challenge)
    invoice_1 = InvoiceFactory(challenge=challenge)

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_0.pk,
        invoice_1.pk,
    ]

    invoice_1.expires_on = now().date() - timedelta(days=7)
    invoice_1.save()

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_1.pk,
        invoice_0.pk,
    ]


@pytest.mark.django_db
def test_utilization_priority_paid_status():
    challenge = ChallengeFactory()

    invoice_0 = InvoiceFactory(
        challenge=challenge, payment_status=PaymentStatusChoices.PAID
    )
    invoice_1 = InvoiceFactory(
        challenge=challenge, payment_status=PaymentStatusChoices.PAID
    )

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_0.pk,
        invoice_1.pk,
    ]

    invoice_0.payment_status = PaymentStatusChoices.CANCELLED
    invoice_0.save()

    prioritized_invoices = (
        Invoice.objects.with_utilization_priority_per_challenge().order_by(
            "utilization_priority"
        )
    )

    assert list(prioritized_invoices.values_list("pk", flat=True)) == [
        invoice_1.pk,
        invoice_0.pk,
    ]


@pytest.mark.django_db
def test_status_aggregates(settings):
    challenge = ChallengeFactory()
    today = now().date()
    cutoff = settings.CHALLENGE_INVOICE_OVERDUE_CUTOFF  # 4 weeks (28 days)

    common_settings = {
        "challenge": challenge,
        "payment_status": PaymentStatusChoices.ISSUED,
        "billing_address": "foo",
        "contact_name": "bar",
        "contact_email": "fake@email.com",
        "vat_number": "123",
        "internal_client_number": "456",
        "internal_invoice_number": "789",
        "support_reservation_euros": 10,
        "capacity_reservation_euros": 20,
    }
    # 2 OVERDUE
    overdue_issued_on = today - cutoff - timedelta(days=7)
    InvoiceFactory(
        payment_type=Invoice.PaymentTypeChoices.PREPAID,
        issued_on=overdue_issued_on,
        **common_settings,
    )
    InvoiceFactory(
        payment_type=Invoice.PaymentTypeChoices.POSTPAID,
        issued_on=overdue_issued_on,
        **common_settings,
    )

    # 1 DUE
    due_issued_on = today - cutoff + timedelta(days=10)
    InvoiceFactory(
        payment_type=Invoice.PaymentTypeChoices.PREPAID,
        issued_on=due_issued_on,
        **common_settings,
    )

    aggregates = Invoice.objects.with_overdue_status().status_aggregates

    assert aggregates["num_is_overdue"] == 2
    assert aggregates["num_is_due"] == 1


@pytest.mark.django_db
def test_new_invoice_stores_yearly_price_and_retention_years(
    *, settings
) -> None:
    settings.CHALLENGE_STORAGE_PRICE_USD_MILLICENTS_PER_GB_PER_YEAR = 20_000
    settings.COMPONENTS_USD_TO_EUR = 0.5
    settings.CHALLENGE_NUM_SUPPORT_YEARS = 3

    invoice = InvoiceFactory()
    invoice.refresh_from_db()

    assert invoice.storage_price_euro_millicents_per_gb_per_year == 10_000
    assert invoice.storage_retention_years == 3


@pytest.mark.django_db
def test_changing_settings_leaves_existing_invoices_unchanged(
    *, settings
) -> None:
    settings.CHALLENGE_STORAGE_PRICE_USD_MILLICENTS_PER_GB_PER_YEAR = 20_000
    settings.COMPONENTS_USD_TO_EUR = 0.5
    settings.CHALLENGE_NUM_SUPPORT_YEARS = 5
    existing_invoice = InvoiceFactory()

    settings.CHALLENGE_STORAGE_PRICE_USD_MILLICENTS_PER_GB_PER_YEAR = 40_000
    new_invoice = InvoiceFactory()

    settings.COMPONENTS_USD_TO_EUR = 0.25
    newer_invoice = InvoiceFactory()

    settings.CHALLENGE_NUM_SUPPORT_YEARS = 2
    newest_invoice = InvoiceFactory()

    for invoice in (
        existing_invoice,
        new_invoice,
        newer_invoice,
        newest_invoice,
    ):
        invoice.refresh_from_db()

    assert (
        existing_invoice.storage_price_euro_millicents_per_gb_per_year
        == 10_000
    )
    assert existing_invoice.storage_retention_years == 5
    assert new_invoice.storage_price_euro_millicents_per_gb_per_year == 20_000
    assert new_invoice.storage_retention_years == 5
    assert (
        newer_invoice.storage_price_euro_millicents_per_gb_per_year == 10_000
    )
    assert (
        newest_invoice.storage_price_euro_millicents_per_gb_per_year == 10_000
    )
    assert newest_invoice.storage_retention_years == 2


@pytest.mark.django_db
def test_invoice_budget_estimate_is_optional_and_can_be_linked() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    assert InvoiceFactory().budget_estimate is None

    invoice = InvoiceFactory(budget_estimate=estimate)
    invoice.refresh_from_db()

    assert invoice.budget_estimate == estimate
    assert list(estimate.invoices.all()) == [invoice]


def test_storage_price_for_retention_period_is_the_product() -> None:
    invoice = Invoice(
        storage_price_euro_millicents_per_gb_per_year=15_328,
        storage_retention_years=5,
    )

    assert (
        invoice.storage_price_euro_millicents_per_gb_for_retention_period
        == 76_640
    )


def test_capacity_gb_is_the_remaining_budget_over_the_price() -> None:
    invoice = Invoice(
        capacity_reservation_euros=2,
        compute_cost_euro_millicents=50_000,
        storage_cost_euro_millicents=30_000,
        storage_price_euro_millicents_per_gb_per_year=20_000,
        storage_retention_years=1,
    )

    assert invoice.capacity_gb == 6


def test_capacity_gb_is_zero_when_the_budget_is_overspent() -> None:
    invoice = Invoice(
        capacity_reservation_euros=1,
        compute_cost_euro_millicents=150_000,
        storage_cost_euro_millicents=0,
        storage_price_euro_millicents_per_gb_per_year=20_000,
        storage_retention_years=1,
    )

    assert invoice.capacity_gb == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field_name",
    (
        "storage_price_euro_millicents_per_gb_per_year",
        "storage_retention_years",
    ),
)
def test_storage_price_fields_reject_zero(*, field_name) -> None:
    invoice = InvoiceFactory()
    setattr(invoice, field_name, 0)

    with pytest.raises(ValidationError) as error:
        invoice.full_clean()

    assert list(error.value.error_dict) == [field_name]


@pytest.mark.django_db
def test_in_utilization_priority_order_matches_window_priority():
    challenge = ChallengeFactory()
    today_date = now().date()
    InvoiceFactory(
        challenge=challenge,
        payment_status=PaymentStatusChoices.ISSUED,
        expires_on=today_date + timedelta(days=10),
    )
    InvoiceFactory(
        challenge=challenge,
        payment_status=PaymentStatusChoices.PAID,
        expires_on=today_date + timedelta(days=300),
    )
    InvoiceFactory(
        challenge=challenge,
        payment_status=PaymentStatusChoices.PAID,
        expires_on=today_date + timedelta(days=100),
    )
    InvoiceFactory(
        challenge=challenge,
        payment_status=PaymentStatusChoices.PAID,
        expires_on=today_date + timedelta(days=100),
    )

    expected = list(
        Invoice.objects.filter(challenge=challenge)
        .with_utilization_priority_per_challenge()
        .order_by("utilization_priority")
        .values_list("pk", flat=True)
    )
    actual = list(
        Invoice.objects.filter(challenge=challenge)
        .in_utilization_priority_order()
        .values_list("pk", flat=True)
    )

    assert actual == expected


TOTAL_BUDGET_CASES = (
    pytest.param(
        {
            "capacity_reservation_euros": 3,
            "compute_cost_euro_millicents": 100_000,
            "storage_cost_euro_millicents": 50_000,
        },
        False,
        300_000,
        150_000,
        150_000,
        id="authorized",
    ),
    pytest.param(
        {
            "capacity_reservation_euros": 2,
            "compute_cost_euro_millicents": 300_000,
            "storage_cost_euro_millicents": 50_000,
        },
        False,
        200_000,
        200_000,
        0,
        id="over_consumed",
    ),
    pytest.param(
        {
            "capacity_reservation_euros": 3,
            "compute_cost_euro_millicents": 100_000,
            "storage_cost_euro_millicents": 50_000,
            "payment_status": PaymentStatusChoices.ISSUED,
        },
        False,
        0,
        0,
        0,
        id="unauthorized",
    ),
    pytest.param(
        {
            "capacity_reservation_euros": 3,
            "compute_cost_euro_millicents": 100_000,
            "storage_cost_euro_millicents": 50_000,
            "payment_status": PaymentStatusChoices.CANCELLED,
        },
        False,
        0,
        0,
        0,
        id="cancelled",
    ),
    pytest.param(
        {
            "capacity_reservation_euros": 3,
            "compute_cost_euro_millicents": 100_000,
            "storage_cost_euro_millicents": 50_000,
            "expires_on": now().date() - timedelta(days=1),
        },
        True,
        300_000,
        150_000,
        0,
        id="expired",
    ),
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, is_expired, authorized, consumed, available",
    TOTAL_BUDGET_CASES,
)
def test_capacity_reservation_properties(
    *, invoice_kwargs, is_expired, authorized, consumed, available
):
    invoice = refresh_invoice(invoice=InvoiceFactory(**invoice_kwargs))

    assert invoice.is_expired is is_expired
    assert (
        invoice.authorized_capacity_reservation_euro_millicents == authorized
    )
    assert invoice.consumed_capacity_reservation_euro_millicents == consumed
    assert invoice.available_capacity_reservation_euro_millicents == available


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, is_expired, authorized, consumed, available",
    TOTAL_BUDGET_CASES,
)
def test_consumed_capacity_reservation_is_within_authorized_capacity_reservation(
    *, invoice_kwargs, is_expired, authorized, consumed, available
):
    invoice = refresh_invoice(invoice=InvoiceFactory(**invoice_kwargs))

    assert (
        0
        <= invoice.consumed_capacity_reservation_euro_millicents
        <= invoice.authorized_capacity_reservation_euro_millicents
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, is_expired, authorized, consumed, available",
    TOTAL_BUDGET_CASES,
)
def test_available_capacity_reservation_is_never_negative(
    *, invoice_kwargs, is_expired, authorized, consumed, available
):
    invoice = refresh_invoice(invoice=InvoiceFactory(**invoice_kwargs))

    assert invoice.available_capacity_reservation_euro_millicents >= 0


@pytest.mark.django_db
def test_unexpired_consumed_plus_available_equals_authorized_capacity_reservation():
    invoice = refresh_invoice(
        invoice=InvoiceFactory(
            capacity_reservation_euros=3,
            compute_cost_euro_millicents=100_000,
            storage_cost_euro_millicents=50_000,
        )
    )

    assert (
        invoice.consumed_capacity_reservation_euro_millicents
        + invoice.available_capacity_reservation_euro_millicents
        == invoice.authorized_capacity_reservation_euro_millicents
    )


@pytest.mark.django_db
def test_expired_invoice_has_no_available_capacity_reservation():
    invoice = refresh_invoice(
        invoice=InvoiceFactory(
            capacity_reservation_euros=3,
            compute_cost_euro_millicents=100_000,
            storage_cost_euro_millicents=50_000,
            expires_on=now().date() - timedelta(days=1),
        )
    )

    assert invoice.available_capacity_reservation_euro_millicents == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, is_expired, authorized, consumed, available",
    [
        case
        for case in TOTAL_BUDGET_CASES
        if case.id in ("authorized", "over_consumed")
    ],
)
def test_allocator_capacity_matches_available_capacity_reservation(
    *, invoice_kwargs, is_expired, authorized, consumed, available
):
    invoice = refresh_invoice(
        invoice=InvoiceFactory(
            storage_price_euro_millicents_per_gb_per_year=1_000,
            storage_retention_years=1,
            **invoice_kwargs,
        )
    )

    assert (
        invoice.capacity_gb
        * invoice.storage_price_euro_millicents_per_gb_for_retention_period
        == invoice.available_capacity_reservation_euro_millicents
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, expected_consumed, expected_remaining",
    (
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 100_000,
                "storage_cost_euro_millicents": 50_000,
            },
            50,
            50,
            id="positive_authorized_capacity_reservation",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 2,
                "compute_cost_euro_millicents": 300_000,
            },
            100,
            0,
            id="over_consumed",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 0,
            },
            None,
            None,
            id="zero_authorized_capacity_reservation",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 2,
                "payment_status": PaymentStatusChoices.CANCELLED,
            },
            None,
            None,
            id="unauthorized",
        ),
    ),
)
def test_percent_capacity_reservation_properties(
    *, invoice_kwargs, expected_consumed, expected_remaining
):
    invoice = refresh_invoice(invoice=InvoiceFactory(**invoice_kwargs))

    assert invoice.consumed_capacity_reservation_percent == expected_consumed
    assert invoice.available_capacity_reservation_percent == expected_remaining


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invoice_kwargs, expected_write_off",
    (
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 100_000,
                "storage_cost_euro_millicents": 50_000,
            },
            0,
            id="within_budget",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 200_000,
                "storage_cost_euro_millicents": 100_000,
            },
            0,
            id="exactly_at_budget",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 250_000,
                "storage_cost_euro_millicents": 100_000,
            },
            50_000,
            id="over_budget_by_compute_and_storage_combined",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 100_000,
                "storage_cost_euro_millicents": 230_000,
            },
            30_000,
            id="storage_alone_pushes_over",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 250_000,
                "storage_cost_euro_millicents": 100_000,
                "expires_on": now().date() - timedelta(days=1),
            },
            50_000,
            id="expired_over_budget",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 100_000,
                "storage_cost_euro_millicents": 50_000,
                "expires_on": now().date() - timedelta(days=1),
            },
            0,
            id="expired_within_budget",
        ),
        pytest.param(
            {
                "capacity_reservation_euros": 3,
                "compute_cost_euro_millicents": 100_000,
                "storage_cost_euro_millicents": 50_000,
                "payment_status": PaymentStatusChoices.CANCELLED,
            },
            150_000,
            id="unauthorized_writes_off_all_cost",
        ),
    ),
)
def test_written_off_capacity_reservation(
    *, invoice_kwargs, expected_write_off
):
    invoice = refresh_invoice(invoice=InvoiceFactory(**invoice_kwargs))

    assert (
        invoice.written_off_capacity_reservation_euro_millicents
        == expected_write_off
    )


def test_total_reservation_is_support_plus_capacity_reservation() -> None:
    invoice = Invoice(
        support_reservation_euros=2, capacity_reservation_euros=5
    )

    assert invoice.total_reservation_euros == 7
