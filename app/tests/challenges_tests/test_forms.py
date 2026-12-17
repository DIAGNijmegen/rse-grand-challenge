import json

import pytest

from grandchallenge.challenges.forms import (
    ChallengeRequestBudgetEstimateForm,
    ChallengeRequestBudgetUpdateForm,
    ChallengeRequestStatusUpdateForm,
    ChallengeRequestUpdateForm,
)
from grandchallenge.challenges.models import (
    ChallengeRequest,
    budget_field_names,
)
from tests.factories import ChallengeFactory, ChallengeRequestFactory


@pytest.mark.django_db
def test_accept_challenge_request_duplicate_shortname():
    challenge_request = ChallengeRequestFactory()
    _ = ChallengeFactory(short_name=challenge_request.short_name)
    challenge_request.status = (
        ChallengeRequest.ChallengeRequestStatusChoices.PENDING
    )
    challenge_request.save()

    form = ChallengeRequestStatusUpdateForm(
        data={
            "status": challenge_request.ChallengeRequestStatusChoices.ACCEPTED
        },
        instance=challenge_request,
    )
    assert not form.is_valid()
    assert "There already is a challenge with this name." in str(form.errors)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "challenge_request_status,post_status,validity",
    (
        (  # Submit
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            True,
        ),
        (  # Process - Accept
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            ChallengeRequest.ChallengeRequestStatusChoices.ACCEPTED,
            True,
        ),
        (  # Process - Reject
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            ChallengeRequest.ChallengeRequestStatusChoices.REJECTED,
            True,
        ),
        (  # Skip submitted
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            ChallengeRequest.ChallengeRequestStatusChoices.ACCEPTED,
            False,
        ),
        (  # Skip submitted
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            ChallengeRequest.ChallengeRequestStatusChoices.REJECTED,
            False,
        ),
        (
            ChallengeRequest.ChallengeRequestStatusChoices.ACCEPTED,
            ChallengeRequest.ChallengeRequestStatusChoices.REJECTED,
            False,
        ),
        (
            ChallengeRequest.ChallengeRequestStatusChoices.REJECTED,
            ChallengeRequest.ChallengeRequestStatusChoices.ACCEPTED,
            False,
        ),
        (  # Cannot unsubmit a request
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            False,
        ),
        *(  # Same state transitions are not allowed
            (s, s, False)
            for s in ChallengeRequest.ChallengeRequestStatusChoices
        ),
    ),
)
def test_challenge_request_update_form(
    challenge_request_status, post_status, validity
):
    challenge_request = ChallengeRequestFactory()
    challenge_request.status = challenge_request_status
    challenge_request.save()

    form = ChallengeRequestStatusUpdateForm(
        data={"status": post_status},
        instance=challenge_request,
    )
    if validity:
        assert form.is_valid(), form.errors
    else:
        assert not form.is_valid(), form.errors
        assert "status" in form.errors


def _budget_data(**overrides):
    data = {
        "task_ids": [1, 2],
        "algorithm_maximum_settable_memory_gb": 32,
        "algorithm_selectable_gpu_type_choices": ["", "T4"],
        "average_size_test_case_mb_for_tasks": [10, 100],
        "average_size_job_output_mb_for_tasks": [1, 1],
        "inference_time_average_seconds_for_tasks": [300, 600],
        "task_id_for_phases": [1, 1, 2, 2],
        "phase_ids": [1, 2, 3, 4],
        "number_of_teams_for_phases": [10, 10, 10, 10],
        "number_of_submissions_per_team_for_phases": [10, 1, 10, 1],
        "number_of_test_cases_for_phases": [3, 100, 3, 100],
        "use_batch_mode_for_phases": [False, False, False, False],
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_budget_update_form():
    challenge_request = ChallengeRequestFactory()

    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(_budget_data())},
        instance=challenge_request,
    )

    assert form.is_valid(), form.errors

    form.save()
    challenge_request.refresh_from_db()

    assert challenge_request.task_ids == [1, 2]
    assert challenge_request.inference_time_average_seconds_for_tasks == [
        300,
        600,
    ]


@pytest.mark.django_db
def test_budget_update_form_incomplete_data():
    incomplete = _budget_data()
    del incomplete["inference_time_average_seconds_for_tasks"]

    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(incomplete)},
        instance=ChallengeRequestFactory(),
    )

    assert not form.is_valid()
    assert "budget_data" in form.errors
    assert "inference_time_average_seconds_for_tasks" in str(form.errors)


@pytest.mark.django_db
def test_budget_update_form_initial():
    form = ChallengeRequestBudgetUpdateForm(instance=ChallengeRequestFactory())

    assert list(form.fields) == ["budget_data"]
    for name in budget_field_names:
        assert f"<code>{name}</code>" in form.fields["budget_data"].help_text
    assert set(json.loads(form["budget_data"].value())) == set(
        budget_field_names
    )


@pytest.mark.django_db
@pytest.mark.parametrize("raw", ["not json", "[1, 2]", ""])
def test_budget_update_form_invalid_json(raw):
    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": raw}, instance=ChallengeRequestFactory()
    )

    assert not form.is_valid()
    assert "budget_data" in form.errors


@pytest.mark.django_db
def test_budget_update_form_unknown_field():
    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(_budget_data(foo=1))},
        instance=ChallengeRequestFactory(),
    )

    assert not form.is_valid()
    assert "foo" in str(form.errors)


@pytest.mark.django_db
def test_budget_update_form_schema_errors_name_the_field():
    data = _budget_data(
        phase_ids=[1, 1, 2, 3], number_of_teams_for_phases=[0, 1, 1, 1]
    )
    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(data)},
        instance=ChallengeRequestFactory(),
    )
    assert not form.is_valid()
    errors = form.errors["budget_data"]
    assert any(e.startswith("phase_ids: ") for e in errors)
    assert any(e.startswith("number_of_teams_for_phases.0: ") for e in errors)


@pytest.mark.parametrize(
    "invalid_data, reason_invalid",
    [
        ({"task_ids": [1]}, "not all task ids defined"),
        ({"task_ids": [1, 1]}, "task ids are not unique"),
        (
            {"average_size_test_case_mb_for_tasks": [10]},
            "not all tasks defined",
        ),
        (
            {"average_size_job_output_mb_for_tasks": [1]},
            "not all tasks defined",
        ),
        (
            {"inference_time_average_seconds_for_tasks": [600]},
            "not all tasks defined",
        ),
        ({"task_id_for_phases": [1, 1]}, "not all task ids used"),
        ({"task_id_for_phases": [1, 1, 2, 3]}, "using undefined task id"),
        (
            {"number_of_teams_for_phases": [10, 10, 10]},
            "not all phases defined",
        ),
        (
            {"number_of_submissions_per_team_for_phases": [10, 1, 10]},
            "not all phases defined",
        ),
        (
            {"number_of_test_cases_for_phases": [3, 100, 3]},
            "not all phases defined",
        ),
        ({"phase_ids": [1, 2, 3]}, "not all phases defined"),
        (
            {"use_batch_mode_for_phases": [False, False, False]},
            "not all phases defined",
        ),
        (
            {"number_of_teams_for_phases": [1, 10, 10, 10]},
            "later phase has more teams",
        ),
        (
            {"number_of_submissions_per_team_for_phases": [1, 10, 10, 10]},
            "later phase has more submissions",
        ),
    ],
)
@pytest.mark.django_db
def test_budget_update_form_invalid(invalid_data, reason_invalid):
    challenge_request = ChallengeRequestFactory()

    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(_budget_data())},
        instance=challenge_request,
    )
    assert form.is_valid(), form.errors

    form = ChallengeRequestBudgetUpdateForm(
        data={"budget_data": json.dumps(_budget_data(**invalid_data))},
        instance=challenge_request,
    )
    assert not form.is_valid(), reason_invalid


@pytest.mark.django_db
def test_challenge_request_challenge_setup():
    challenge_request = ChallengeRequestFactory(challenge_setup="")

    assert not challenge_request.challenge_setup

    # Not updating the placeholder should not override
    form = ChallengeRequestUpdateForm(instance=challenge_request)
    assert form.initial["challenge_setup"]  # Has an initial value

    # Note: browsers typically replace newlines with \r\n, so we need to simulate that here to properly test the form validation
    browser_submitted_placeholder = form.initial["challenge_setup"].replace(
        "\n", "\r\n"
    )

    form = ChallengeRequestUpdateForm(
        instance=challenge_request,
        data={
            "title": challenge_request.title,
            "short_name": challenge_request.short_name,
            "contact_email": challenge_request.contact_email,
            "abstract": challenge_request.abstract,
            "challenge_setup": browser_submitted_placeholder,
        },
    )
    assert form.is_valid(), form.errors

    form.save()
    challenge_request.refresh_from_db()
    assert not challenge_request.challenge_setup  # Is not saved

    # If provided, the challenge setup SHOULD be updated
    form = ChallengeRequestUpdateForm(
        instance=challenge_request,
        data={
            "title": challenge_request.title,
            "short_name": challenge_request.short_name,
            "contact_email": challenge_request.contact_email,
            "abstract": challenge_request.abstract,
            "challenge_setup": "New challenge setup",
        },
    )
    assert form.is_valid(), form.errors
    form.save()
    challenge_request.refresh_from_db()
    assert challenge_request.challenge_setup == "New challenge setup"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status, expected_error",
    (
        (ChallengeRequest.ChallengeRequestStatusChoices.DRAFT, None),
        (
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            "Only challenge requests in draft status can be edited.",
        ),
        (
            ChallengeRequest.ChallengeRequestStatusChoices.ACCEPTED,
            "Only challenge requests in draft status can be edited.",
        ),
        (
            ChallengeRequest.ChallengeRequestStatusChoices.REJECTED,
            "Only challenge requests in draft status can be edited.",
        ),
    ),
)
def test_challenge_request_update_form_validity_by_status(
    status, expected_error
):
    challenge_request = ChallengeRequestFactory(status=status)

    form = ChallengeRequestUpdateForm(
        instance=challenge_request,
        data={
            "title": challenge_request.title,
            "short_name": challenge_request.short_name,
            "contact_email": challenge_request.contact_email,
            "abstract": challenge_request.abstract,
            "challenge_setup": challenge_request.challenge_setup,
        },
    )

    if expected_error is None:
        assert form.is_valid(), form.errors
    else:
        assert not form.is_valid()
        assert expected_error in str(form.non_field_errors())


@pytest.mark.django_db
def test_budget_estimate_form_rejects_other_challenge_requests():
    challenge_request = ChallengeRequestFactory()
    other_challenge_request = ChallengeRequestFactory()

    form = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={
            "challenge_request": challenge_request.pk,
            "description": "Option A",
        },
    )
    assert form.is_valid()

    form2 = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={
            "challenge_request": other_challenge_request.pk,
            "description": "Option A",
        },
    )
    assert not form2.is_valid()
    assert "challenge_request" in form2.errors


@pytest.mark.django_db
def test_budget_estimate_form_requires_a_description():
    challenge_request = ChallengeRequestFactory()

    form = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={"challenge_request": challenge_request.pk, "description": ""},
    )

    assert not form.is_valid()
    assert "description" in form.errors


@pytest.mark.django_db
def test_budget_estimate_form_requires_a_complete_budget():
    challenge_request = ChallengeRequestFactory(task_ids=[])

    form = ChallengeRequestBudgetEstimateForm(
        challenge_request=challenge_request,
        data={
            "challenge_request": challenge_request.pk,
            "description": "Option A",
        },
    )

    assert not form.is_valid()
    assert "The following budget fields are required: Task Ids" in str(
        form.non_field_errors()
    )
