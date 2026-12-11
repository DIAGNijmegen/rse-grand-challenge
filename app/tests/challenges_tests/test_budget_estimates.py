from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from guardian.shortcuts import assign_perm

from grandchallenge.challenges.admin import (
    ChallengeRequestBudgetEstimateAdmin,
)
from grandchallenge.challenges.models import (
    BudgetInputsMixin,
    ChallengeRequest,
    ChallengeRequestBudgetEstimate,
    budget_field_names,
)
from grandchallenge.subdomains.utils import reverse
from tests.factories import (
    ChallengeRequestBudgetEstimateFactory,
    ChallengeRequestFactory,
    UserFactory,
)
from tests.invoices_tests.factories import InvoiceFactory
from tests.utils import get_view_for_user


@pytest.mark.django_db
def test_build_budget_estimate_does_not_save() -> None:
    challenge_request = ChallengeRequestFactory()

    estimate = challenge_request.build_budget_estimate()

    assert estimate._state.adding
    assert not ChallengeRequestBudgetEstimate.objects.exists()


def as_euros(value: float) -> Decimal:
    return Decimal(f"{value:.2f}")


@pytest.mark.django_db
def test_budget_estimate_stores_the_quoted_amounts() -> None:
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
    ):
        assert getattr(estimate, field_name) == getattr(
            challenge_request, field_name
        ), field_name

    for field_name in (
        "total_compute_costs_euros",
        "total_storage_costs_euros",
    ):
        assert getattr(estimate, field_name) == as_euros(
            getattr(challenge_request, field_name)
        ), field_name

    for property_name in (
        "total_compute_and_storage_costs_euros",
        "capacity_reservation_compute_euros",
        "capacity_reservation_storage_euros",
    ):
        assert abs(
            getattr(estimate, property_name)
            - as_euros(getattr(challenge_request, property_name))
        ) <= Decimal("0.01"), property_name

    assert estimate.storage_costs_euros_per_gb == as_euros(
        challenge_request.storage_costs_euros_per_gb()
    )
    assert estimate.consider_batching
    assert isinstance(estimate.total_compute_time, timedelta)


@pytest.mark.django_db
def test_budget_estimate_stores_the_components_of_the_rates(
    *, settings
) -> None:
    settings.COMPONENTS_USD_TO_EUR = 0.5
    settings.CHALLENGE_NUM_SUPPORT_YEARS = 7
    settings.CHALLENGE_CAPACITY_RESERVATION_PACK_SIZE_IN_EURO = 250
    settings.CHALLENGE_MINIMAL_COMPUTE_AND_STORAGE_IN_EURO = 750
    settings.COMPONENTS_JOB_SETUP_DURATION = 120
    settings.EVALUATION_MAXIMUM_BATCH_JOB_DURATION = 1800

    challenge_request = ChallengeRequestFactory()
    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request
    )
    estimate.refresh_from_db()

    assert estimate.usd_to_eur_exchange_rate == Decimal("0.5")
    assert estimate.compute_costs_euros_per_hour == as_euros(
        challenge_request.compute_costs_euros_per_hour
    )
    assert estimate.storage_retention_years == 7
    assert estimate.capacity_reservation_pack_size_euros == 250
    assert estimate.minimal_compute_and_storage_euros == 750
    assert estimate.job_setup_duration_seconds == 120
    assert estimate.maximum_batch_job_duration_seconds == 1800


@pytest.mark.django_db
def test_budget_estimate_copies_all_budget_input_fields() -> None:
    challenge_request = ChallengeRequestFactory()

    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request
    )
    estimate.refresh_from_db()

    for field_name in (
        *budget_field_names,
        "average_algorithm_container_size_in_gb",
    ):
        assert getattr(estimate, field_name) == getattr(
            challenge_request, field_name
        )

    assert estimate.task_ids == [1, 2]
    assert estimate.number_of_test_cases_for_phases == [3, 100, 3, 100]
    assert estimate.use_batch_mode_for_phases == [False] * 4


@pytest.mark.django_db
def test_budget_estimate_stores_the_costs_for_tasks_and_phases() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()
    estimate.refresh_from_db()

    assert [task["id"] for task in estimate.costs_for_tasks] == [1, 2]
    assert len(estimate.costs_for_tasks[0]["costs_for_phases_in_task"]) == 2


@pytest.mark.django_db
def test_budget_fields_use_verbose_names_of_the_request_fields() -> None:
    challenge_request = ChallengeRequestFactory()

    estimate = ChallengeRequestBudgetEstimateFactory(
        challenge_request=challenge_request
    )

    assert estimate.budget_fields == challenge_request.budget_fields


@pytest.mark.parametrize(
    "field_name",
    (
        "total_number_of_submissions",
        "total_data_and_docker_storage_bytes",
        "total_compute_time",
        "consider_batching",
        "batch_mode_without_benefit",
        "average_algorithm_container_size_in_gb",
        "base_cost_euros",
        "capacity_reservation_euros",
        "total_challenge_price",
        "storage_costs_euros_per_gb",
        "total_compute_costs_euros",
        "total_storage_costs_euros",
        "costs_for_tasks",
    ),
)
def test_every_value_in_the_budget_table_is_stored_not_calculated(
    *, field_name
) -> None:
    assert ChallengeRequestBudgetEstimate._meta.get_field(field_name)


@pytest.mark.django_db
def test_capacity_reservation_units_follow_from_amount_and_pack_size(
    *, settings
) -> None:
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
def test_budget_estimate_sums_the_compute_and_storage_costs() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    assert estimate.total_compute_and_storage_costs_euros == (
        estimate.total_compute_costs_euros + estimate.total_storage_costs_euros
    )


@pytest.mark.django_db
def test_capacity_split_follows_the_compute_and_storage_ratio() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    assert estimate.capacity_reservation_compute_euros > 0
    assert estimate.capacity_reservation_storage_euros > 0
    assert (
        estimate.capacity_reservation_compute_euros
        + estimate.capacity_reservation_storage_euros
        == pytest.approx(Decimal(estimate.capacity_reservation_euros))
    )
    assert estimate.capacity_reservation_compute_euros / Decimal(
        estimate.capacity_reservation_euros
    ) == pytest.approx(
        estimate.total_compute_costs_euros
        / estimate.total_compute_and_storage_costs_euros
    )


def test_capacity_split_is_zero_without_costs() -> None:
    estimate = ChallengeRequestBudgetEstimate(
        total_compute_costs_euros=Decimal("0"),
        total_storage_costs_euros=Decimal("0"),
        capacity_reservation_units=2,
        capacity_reservation_pack_size_euros=500,
    )

    assert estimate.capacity_reservation_compute_euros == 0
    assert estimate.capacity_reservation_storage_euros == 0


@pytest.mark.django_db
def test_budget_estimate_is_not_affected_by_later_changes(*, settings) -> None:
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

    assert stored_before["total_compute_costs_euros"] > 0
    assert {
        field.name: getattr(estimate, field.name)
        for field in ChallengeRequestBudgetEstimate._meta.concrete_fields
    } == stored_before


def test_budget_input_fields_are_shared_between_request_and_estimate() -> None:
    shared_field_names = {
        field.name for field in BudgetInputsMixin._meta.local_fields
    }

    assert set(budget_field_names) <= shared_field_names
    assert "average_algorithm_container_size_in_gb" in shared_field_names

    for model in (ChallengeRequest, ChallengeRequestBudgetEstimate):
        assert issubclass(model, BudgetInputsMixin)

        for field_name in shared_field_names:
            assert model._meta.get_field(field_name).model is model


@pytest.mark.django_db
def test_budget_estimate_cannot_be_changed() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory(label="Original")

    estimate.label = "Changed"

    with pytest.raises(ValidationError):
        estimate.save()

    estimate.refresh_from_db()
    assert estimate.label == "Original"


@pytest.mark.django_db
def test_budget_estimate_can_be_deleted_without_invoice() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    estimate.delete()

    assert not ChallengeRequestBudgetEstimate.objects.exists()


@pytest.mark.django_db
def test_budget_estimate_with_invoice_cannot_be_deleted() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()
    InvoiceFactory(budget_estimate=estimate)

    with pytest.raises(ProtectedError):
        estimate.delete()

    assert ChallengeRequestBudgetEstimate.objects.filter(
        pk=estimate.pk
    ).exists()


@pytest.mark.django_db
def test_budget_estimate_detail_is_public_to_anyone_with_the_link(
    *, client
) -> None:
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
def test_budget_estimate_detail_asks_search_engines_and_referrers_to_stay_away(
    *, client
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    response = get_view_for_user(
        client=client,
        viewname="challenges:budget-estimates-detail",
        reverse_kwargs={"pk": estimate.pk},
    )

    assert (
        '<meta name="robots" content="noindex, nofollow">'
        in response.rendered_content
    )
    assert (
        '<meta name="referrer" content="no-referrer">'
        in response.rendered_content
    )


@pytest.mark.django_db
def test_budget_estimate_detail_shows_frozen_values(
    *, client, settings
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    settings.CHALLENGE_BASE_COST_IN_EURO = 123_456

    response = get_view_for_user(
        client=client,
        viewname="challenges:budget-estimates-detail",
        reverse_kwargs={"pk": estimate.pk},
    )

    assert response.status_code == 200
    assert "123,456" not in response.rendered_content
    assert f"{estimate.base_cost_euros:,}" in response.rendered_content


@pytest.mark.django_db
def test_budget_estimate_detail_links_to_prefilled_invoice_admin(
    *, client, challenge_reviewer
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    def get_content(*, user) -> str:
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
def test_budget_estimate_create_view_shows_form_to_reviewers(
    *, client, challenge_reviewer
) -> None:
    challenge_request = ChallengeRequestFactory()

    response = get_view_for_user(
        client=client,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_reviewer,
    )

    assert response.status_code == 200


@pytest.mark.django_db
def test_budget_estimate_create_view_creates_estimate(
    *, client, challenge_reviewer
) -> None:
    challenge_request = ChallengeRequestFactory()

    response = get_view_for_user(
        client=client,
        method=client.post,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_reviewer,
        data={"label": "Option B"},
    )

    estimate = challenge_request.budget_estimates.get()

    assert response.status_code == 302
    assert response.url == estimate.get_absolute_url()
    assert estimate.label == "Option B"
    assert estimate.task_ids == challenge_request.task_ids
    assert estimate.base_cost_euros == challenge_request.base_cost_euros


@pytest.mark.django_db
def test_budget_estimate_create_view_rejects_too_long_label(
    *, client, challenge_reviewer
) -> None:
    challenge_request = ChallengeRequestFactory()

    response = get_view_for_user(
        client=client,
        method=client.post,
        viewname="challenges:requests-budget-estimate-create",
        reverse_kwargs={"pk": challenge_request.pk},
        user=challenge_reviewer,
        data={"label": "x" * 100},
    )

    assert response.status_code == 200
    assert not challenge_request.budget_estimates.exists()


@pytest.mark.django_db
def test_budget_estimate_create_view_requires_review_permission(
    *, client
) -> None:
    challenge_request = ChallengeRequestFactory()

    for method in (client.get, client.post):
        response = get_view_for_user(
            client=client,
            method=method,
            viewname="challenges:requests-budget-estimate-create",
            reverse_kwargs={"pk": challenge_request.pk},
            user=challenge_request.creator,
        )

        assert response.status_code == 403

    assert not challenge_request.budget_estimates.exists()


@pytest.mark.django_db
def test_budget_estimate_admin_search_finds_estimates_by_pk_label_and_request(
    *, rf
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory(label="Option A")
    other_estimate = ChallengeRequestBudgetEstimateFactory(label="Other")
    model_admin = ChallengeRequestBudgetEstimateAdmin(
        ChallengeRequestBudgetEstimate, admin.site
    )

    def search(*, term: str) -> list[ChallengeRequestBudgetEstimate]:
        queryset, _ = model_admin.get_search_results(
            rf.get("/"), ChallengeRequestBudgetEstimate.objects.all(), term
        )
        return list(queryset)

    assert search(term=str(estimate.pk)) == [estimate]
    assert search(term=str(estimate.pk)[:8]) == [estimate]
    assert search(term="Option A") == [estimate]
    assert search(term=estimate.challenge_request.short_name) == [estimate]
    assert search(term="not-a-uuid") == []
    assert other_estimate not in search(term=str(estimate.pk))


@pytest.mark.django_db
def test_budget_estimate_str_helps_to_pick_an_estimate() -> None:
    estimate = ChallengeRequestBudgetEstimateFactory(label="Option A")

    assert estimate.challenge_request.short_name in str(estimate)
    assert "Option A" in str(estimate)
    assert str(estimate.pk) in str(estimate)


@pytest.mark.django_db
def test_budget_estimate_detail_shows_invoice_link_status_to_reviewers_only(
    *, client, challenge_reviewer
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    def get_content(*, user) -> str:
        return get_view_for_user(
            client=client,
            viewname="challenges:budget-estimates-detail",
            reverse_kwargs={"pk": estimate.pk},
            user=user,
        ).rendered_content

    assert "Not linked to an invoice" in get_content(user=challenge_reviewer)

    invoice = InvoiceFactory(budget_estimate=estimate)

    reviewer_content = get_content(user=challenge_reviewer)
    assert "Not linked to an invoice" not in reviewer_content
    assert "Linked to invoice" in reviewer_content

    for user in (None, estimate.challenge_request.creator):
        content = get_content(user=user)

        assert "Linked to invoice" not in content
        assert "Not linked to an invoice" not in content
        assert str(invoice.external_pk) not in content


@pytest.mark.django_db
def test_budget_estimate_detail_links_invoice_to_its_detail_page_for_admins(
    *, client, challenge_reviewer
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()
    invoice = InvoiceFactory(budget_estimate=estimate)
    invoice_url = reverse(
        "invoices:detail",
        kwargs={
            "challenge_short_name": invoice.challenge.short_name,
            "external_pk": invoice.external_pk,
        },
    )

    def get_content() -> str:
        return get_view_for_user(
            client=client,
            viewname="challenges:budget-estimates-detail",
            reverse_kwargs={"pk": estimate.pk},
            user=challenge_reviewer,
        ).rendered_content

    assert "Linked to invoice" in get_content()
    assert invoice_url not in get_content()

    invoice.challenge.add_admin(user=challenge_reviewer)

    assert invoice_url in get_content()


@pytest.mark.django_db
def test_budget_estimate_detail_shows_inputs_and_totals_in_a_box(
    *, client
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()

    content = get_view_for_user(
        client=client,
        viewname="challenges:budget-estimates-detail",
        reverse_kwargs={"pk": estimate.pk},
    ).rendered_content

    assert "Based on the following information" in content
    assert 'id="budget-based-on-information"' not in content

    box = content[content.index("Based on the following information") :]

    for field_name in estimate.budget_fields:
        assert field_name.capitalize() in box

    assert "Total number of submissions to the challenge" in box
    assert "Total estimated on-demand GPU time" in box


@pytest.mark.django_db
def test_budget_estimate_detail_breadcrumbs_only_link_the_request_if_viewable(
    *, client, challenge_reviewer
) -> None:
    estimate = ChallengeRequestBudgetEstimateFactory()
    request_url = reverse(
        "challenges:requests-detail",
        kwargs={"pk": estimate.challenge_request.pk},
    )

    def get_content(*, user) -> str:
        return get_view_for_user(
            client=client,
            viewname="challenges:budget-estimates-detail",
            reverse_kwargs={"pk": estimate.pk},
            user=user,
        ).rendered_content

    for user in (
        challenge_reviewer,
        estimate.challenge_request.creator,
    ):
        content = get_content(user=user)

        assert 'class="breadcrumb"' in content
        assert request_url in content

    for user in (None, UserFactory()):
        content = get_content(user=user)

        assert 'class="breadcrumb"' in content
        assert "Budget estimate</li>" in content
        assert request_url not in content
