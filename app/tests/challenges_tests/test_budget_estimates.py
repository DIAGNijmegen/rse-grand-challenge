from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from guardian.shortcuts import assign_perm

from grandchallenge.challenges.forms import ChallengeRequestBudgetEstimateForm
from grandchallenge.challenges.models import (
    ChallengeRequest,
    ChallengeRequestBudgetEstimate,
)
from tests.factories import (
    ChallengeRequestBudgetEstimateFactory,
    ChallengeRequestFactory,
)
from tests.utils import get_view_for_user


@pytest.mark.django_db
def test_budget_estimate_form_rejects_other_challenge_requests():
    challenge_request = ChallengeRequestFactory()
    other_challenge_request = ChallengeRequestFactory()

    form = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={"challenge_request": challenge_request.pk, "label": ""},
    )
    assert form.is_valid()

    form2 = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={"challenge_request": other_challenge_request.pk, "label": ""},
    )
    assert not form2.is_valid()
    assert "challenge_request" in form2.errors


@pytest.mark.django_db
def test_budget_estimate_stores_the_quoted_amounts():
    challenge_request = ChallengeRequestFactory(
        use_batch_mode_for_phases=[True, False, False, False],
        number_of_test_cases_for_phases=[3, 5000, 3, 100],
    )

    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request, label="Option A"
    )
    estimate.refresh_from_db()

    assert estimate.challenge_request == challenge_request
    assert estimate.label == "Option A"

    for field_name in (
        "base_cost_euros",
        "capacity_reservation_units",
        "capacity_reservation_euros",
        "total_challenge_price",
        "total_number_of_submissions",
        "total_data_and_docker_storage_bytes",
        "total_compute_time",
        "consider_batching",
        "batch_mode_without_benefit",
        "average_algorithm_container_size_in_gb",
        "total_compute_costs_euros",
        "total_storage_costs_euros",
        "costs_for_tasks",
        "budget_data",
    ):
        assert getattr(estimate, field_name) == getattr(
            challenge_request, field_name
        ), field_name

    for property_name in (
        "total_compute_and_storage_costs_euros",
        "capacity_reservation_compute_euros",
        "capacity_reservation_storage_euros",
    ):
        assert getattr(estimate, property_name) == pytest.approx(
            getattr(challenge_request, property_name)
        ), property_name

    assert estimate.storage_costs_euros_per_gb == (
        challenge_request.storage_costs_euros_per_gb()
    )
    assert estimate.consider_batching
    assert isinstance(estimate.total_compute_time, timedelta)


@pytest.mark.django_db
def test_capacity_reservation_units_follow_from_amount_and_pack_size(
    *, settings
):
    settings.CHALLENGE_CAPACITY_RESERVATION_PACK_SIZE_IN_EURO = 250
    challenge_request = ChallengeRequestFactory()

    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request
    )
    estimate.refresh_from_db()

    assert estimate.capacity_reservation_units == (
        challenge_request.capacity_reservation_units
    )
    assert estimate.capacity_reservation_units * 250 == (
        estimate.capacity_reservation_euros
    )


@pytest.mark.django_db
def test_budget_estimate_sums_the_compute_and_storage_costs():
    estimate = ChallengeRequestBudgetEstimateFactory()

    assert estimate.total_compute_and_storage_costs_euros == (
        estimate.total_compute_costs_euros + estimate.total_storage_costs_euros
    )


@pytest.mark.django_db
def test_capacity_split_follows_the_compute_and_storage_ratio():
    estimate = ChallengeRequestBudgetEstimateFactory()

    assert estimate.capacity_reservation_compute_euros > 0
    assert estimate.capacity_reservation_storage_euros > 0
    assert (
        estimate.capacity_reservation_compute_euros
        + estimate.capacity_reservation_storage_euros
        == pytest.approx(estimate.capacity_reservation_euros)
    )
    assert (
        estimate.capacity_reservation_compute_euros
        / estimate.capacity_reservation_euros
    ) == pytest.approx(
        estimate.total_compute_costs_euros
        / estimate.total_compute_and_storage_costs_euros
    )


def test_capacity_split_is_zero_without_costs():
    estimate = ChallengeRequestBudgetEstimate(
        total_compute_costs_euros=0.0,
        total_storage_costs_euros=0.0,
        capacity_reservation_euros=1000,
        capacity_reservation_pack_size_euros=500,
    )

    assert estimate.capacity_reservation_compute_euros == 0


@pytest.mark.django_db
def test_budget_estimate_is_not_affected_by_later_changes(*, settings):
    challenge_request = ChallengeRequestFactory()
    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request
    )
    stored_before = {
        field.name: getattr(estimate, field.name)
        for field in ChallengeRequestBudgetEstimate._meta.concrete_fields
    }

    settings.COMPONENTS_USD_TO_EUR = settings.COMPONENTS_USD_TO_EUR * 2
    settings.CHALLENGE_BASE_COST_IN_EURO = 123_456
    settings.CHALLENGE_NUM_SUPPORT_YEARS = 1
    settings.CHALLENGE_CAPACITY_RESERVATION_PACK_SIZE_IN_EURO = 1
    settings.CHALLENGE_MINIMAL_COMPUTE_AND_STORAGE_IN_EURO = 1
    settings.COMPONENTS_JOB_SETUP_DURATION = 1
    settings.EVALUATION_MAXIMUM_BATCH_JOB_DURATION = 1
    challenge_request = ChallengeRequest.objects.get(pk=challenge_request.pk)
    challenge_request.number_of_test_cases_for_phases = [1, 1, 1, 1]
    challenge_request.save()

    estimate.refresh_from_db()

    assert {
        field.name: getattr(estimate, field.name)
        for field in ChallengeRequestBudgetEstimate._meta.concrete_fields
    } == stored_before


@pytest.mark.django_db
def test_budget_estimate_cannot_be_changed():
    estimate = ChallengeRequestBudgetEstimateFactory(label="Original")

    estimate.label = "Changed"

    with pytest.raises(ValidationError):
        estimate.save()

    estimate.refresh_from_db()
    assert estimate.label == "Original"


@pytest.mark.django_db
def test_budget_estimate_detail_is_public(*, client):
    estimate = ChallengeRequestBudgetEstimateFactory(label="Option A")

    response = get_view_for_user(
        client=client,
        viewname="challenges:budget-estimates-detail",
        reverse_kwargs={"pk": estimate.pk},
    )

    assert response.status_code == 200
    assert "Option A" in response.rendered_content
    assert "Anyone with this link can view this estimate" in (
        response.rendered_content
    )


@pytest.mark.django_db
def test_budget_estimate_detail_links_to_prefilled_invoice_admin(
    *, client, challenge_reviewer
):
    estimate = ChallengeRequestBudgetEstimateFactory()

    def get_content(*, user):
        return get_view_for_user(
            client=client,
            viewname="challenges:budget-estimates-detail",
            reverse_kwargs={"pk": estimate.pk},
            user=user,
        ).rendered_content

    assert "invoices/invoice/add" not in get_content(user=None)
    assert "invoices/invoice/add" not in get_content(user=challenge_reviewer)

    assign_perm("invoices.add_invoice", challenge_reviewer)
    content = get_content(user=challenge_reviewer)

    assert "invoices/invoice/add" in content
    assert f"budget_estimate={estimate.pk}" in content
    assert f"support_reservation_euros={estimate.base_cost_euros}" in content
    assert (
        f"capacity_reservation_euros={estimate.capacity_reservation_euros}"
        in content
    )


@pytest.mark.django_db
def test_budget_estimate_create_view(*, client, challenge_reviewer):
    challenge_request = ChallengeRequestFactory()

    response = get_view_for_user(
        client=client,
        method=client.post,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_reviewer,
        data={"challenge_request": challenge_request.pk, "label": "Option B"},
    )

    estimate = ChallengeRequestBudgetEstimate.objects.get()

    assert response.status_code == 302
    assert response.url == estimate.get_absolute_url()
    assert estimate.label == "Option B"
    assert estimate.budget_data["task_ids"] == challenge_request.task_ids
    assert estimate.base_cost_euros == challenge_request.base_cost_euros


@pytest.mark.django_db
def test_budget_estimate_create_view_permission(*, client, challenge_reviewer):
    challenge_request = ChallengeRequestFactory()

    response = get_view_for_user(
        client=client,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_request.creator,
    )
    assert response.status_code == 403
    assert not challenge_request.budget_estimates.exists()

    response = get_view_for_user(
        client=client,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_reviewer,
    )
    assert response.status_code == 200
