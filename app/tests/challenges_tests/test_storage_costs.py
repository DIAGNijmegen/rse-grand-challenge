import itertools

import pytest

from grandchallenge.challenges.costs import (
    allocate_storage_costs_for_challenge,
)
from grandchallenge.invoices.models import Invoice

_pks = itertools.count(1)


def _invoice(
    *,
    capacity_reservation_euros=1,
    storage_price_euro_millicents_per_gb=1_000,
    **kwargs,
):
    # The allocation only reads plain fields of the invoices, so they do not
    # need to be saved. A pk makes them hashable, as they are used as dict keys.
    # By default 1 euro of capacity reservation and a price of 1,000 per GB
    # give an invoice a capacity of 100 GB
    return Invoice(
        pk=next(_pks),
        capacity_reservation_euros=capacity_reservation_euros,
        storage_price_euro_millicents_per_gb_per_year=storage_price_euro_millicents_per_gb,
        storage_retention_years=1,
        **kwargs,
    )


def _accounted_gb(*, invoices, new_costs=None):
    new_costs = new_costs or {}
    return sum(
        new_costs.get(invoice, invoice.storage_cost_euro_millicents)
        / invoice.storage_price_euro_millicents_per_gb_for_retention_period
        for invoice in invoices
    )


def _invoice_with_10_gb_capacity():
    return _invoice(
        compute_cost_euro_millicents=80_000,
        storage_cost_euro_millicents=10_000,
    )


def _invoice_with_100_gb_capacity():
    return _invoice()


def test_fills_invoices_in_order():
    first_invoice = _invoice_with_10_gb_capacity()
    second_invoice = _invoice_with_100_gb_capacity()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=40,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # The first invoice has 10 GB capacity left (10,000 existing + 10,000
    # new), the other 30 GB go to the second
    assert new_costs == {first_invoice: 20_000, second_invoice: 30_000}


def test_overflow_lands_on_last_invoice():
    first_invoice = _invoice_with_10_gb_capacity()
    second_invoice = _invoice_with_100_gb_capacity()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=150,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # 10 GB fill the first invoice, 100 GB fill the second and the remaining
    # 40 GB overflow onto the second
    assert new_costs == {first_invoice: 20_000, second_invoice: 140_000}


def test_only_changed_invoices_are_returned():
    invoice_without_capacity = _invoice(compute_cost_euro_millicents=100_000)
    other_invoice = _invoice()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=10,
        invoices_to_fill=[invoice_without_capacity, other_invoice],
    )

    assert new_costs == {other_invoice: 10_000}


def test_existing_storage_cost_reduces_capacity():
    first_invoice = _invoice(storage_cost_euro_millicents=80_000)
    second_invoice = _invoice()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=50,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # The first invoice has 20,000 millicents (20 GB) left, the rest lands on
    # the second
    assert new_costs == {first_invoice: 100_000, second_invoice: 30_000}


def test_uncapped_compute_cost_reduces_capacity():
    first_invoice = _invoice(compute_cost_euro_millicents=60_000)
    second_invoice = _invoice()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=50,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # The first invoice has 40,000 millicents (40 GB) left, the rest lands on
    # the second
    assert new_costs == {first_invoice: 40_000, second_invoice: 10_000}


def test_compute_cost_above_capacity_reservation_leaves_no_capacity():
    first_invoice = _invoice(compute_cost_euro_millicents=250_000)
    second_invoice = _invoice()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=10,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # The first invoice is unchanged, so it is not returned
    assert new_costs == {second_invoice: 10_000}


def test_mixed_prices_overflow_priced_at_last_invoices_own_price():
    first_invoice = _invoice(storage_price_euro_millicents_per_gb=4_000)
    second_invoice = _invoice(compute_cost_euro_millicents=90_000)

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=50,
        invoices_to_fill=[first_invoice, second_invoice],
    )

    # The first invoice takes 25 GB (100,000), the second takes 10 GB
    # (10,000), the remaining 15 GB overflow onto the second at 1,000 per GB
    assert new_costs == {first_invoice: 100_000, second_invoice: 25_000}


def _partially_consumed_invoices():
    return [
        _invoice(storage_cost_euro_millicents=30_000),
        _invoice(compute_cost_euro_millicents=50_000),
        _invoice(),
    ]


def _mixed_price_invoices():
    return [
        _invoice(storage_price_euro_millicents_per_gb=2_000),
        _invoice(
            compute_cost_euro_millicents=40_000,
            storage_price_euro_millicents_per_gb=2_500,
        ),
        _invoice(storage_price_euro_millicents_per_gb=4_000),
    ]


def _exhausted_credit_invoices():
    return [
        _invoice(storage_cost_euro_millicents=100_000),
        _invoice(compute_cost_euro_millicents=100_000),
        _invoice(),
    ]


def _over_consumed_invoices():
    return [
        _invoice(compute_cost_euro_millicents=250_000),
        _invoice(compute_cost_euro_millicents=130_000),
    ]


# Negative values mean that the data of the challenge has shrunk
UNASSIGNED_GB_VALUES = (-5, 0, 0.5, 35, 80, 1_000.25)


@pytest.mark.parametrize("unassigned_gb", UNASSIGNED_GB_VALUES)
@pytest.mark.parametrize(
    "make_invoices",
    (_partially_consumed_invoices, _exhausted_credit_invoices),
)
def test_storage_costs_never_decrease(make_invoices, unassigned_gb):
    invoices = make_invoices()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=unassigned_gb, invoices_to_fill=invoices
    )

    for invoice in invoices:
        assert (
            new_costs.get(invoice, invoice.storage_cost_euro_millicents)
            >= invoice.storage_cost_euro_millicents
        )


@pytest.mark.parametrize("unassigned_gb", UNASSIGNED_GB_VALUES)
@pytest.mark.parametrize(
    "make_invoices",
    (
        _partially_consumed_invoices,
        _mixed_price_invoices,
        _exhausted_credit_invoices,
        _over_consumed_invoices,
    ),
)
def test_no_unassigned_gb_remain_after_allocation(
    make_invoices, unassigned_gb
):
    invoices = make_invoices()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=unassigned_gb, invoices_to_fill=invoices
    )

    remaining_unassigned_gb = unassigned_gb - (
        _accounted_gb(invoices=invoices, new_costs=new_costs)
        - _accounted_gb(invoices=invoices)
    )

    # Only negative unassigned GB (a challenge's data has shrunk) can remain
    assert remaining_unassigned_gb <= 1e-9


@pytest.mark.parametrize("unassigned_gb", UNASSIGNED_GB_VALUES)
@pytest.mark.parametrize(
    "make_invoices",
    (
        _partially_consumed_invoices,
        _mixed_price_invoices,
        _exhausted_credit_invoices,
    ),
)
def test_invoice_receives_gb_only_after_earlier_invoices_are_full(
    make_invoices, unassigned_gb
):
    # The invoices are given in priority order
    invoices = make_invoices()

    new_costs = allocate_storage_costs_for_challenge(
        unassigned_storage_gb=unassigned_gb, invoices_to_fill=invoices
    )

    for invoice in invoices:
        invoice.storage_cost_euro_millicents = new_costs.get(
            invoice, invoice.storage_cost_euro_millicents
        )

    for index, invoice in enumerate(invoices):
        earlier_invoice_has_capacity_left = any(
            earlier_invoice.capacity_gb > 0
            for earlier_invoice in invoices[:index]
        )
        if earlier_invoice_has_capacity_left:
            assert invoice not in new_costs
