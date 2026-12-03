import logging
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.utils.timezone import datetime, now, timedelta

from grandchallenge.algorithms.models import Job
from grandchallenge.challenges.models import (
    Challenge,
    ChallengeRequest,
    OnboardingTask,
)
from grandchallenge.challenges.tasks import (
    send_challenge_request_draft_reminder_emails,
    send_onboarding_task_reminder_emails,
    update_challenge_compute_costs,
    update_challenge_results_cache,
    update_challenge_storage_cost,
    update_challenge_storage_sizes,
)
from grandchallenge.invoices.models import Invoice
from grandchallenge.utilization.models import JobWarmPoolUtilization
from grandchallenge.utilization.tasks import create_job_warm_pool_utilizations
from tests.algorithms_tests.factories import AlgorithmJobFactory
from tests.evaluation_tests.factories import EvaluationFactory, PhaseFactory
from tests.factories import (
    ChallengeFactory,
    ChallengeRequestFactory,
    OnboardingTaskFactory,
    UserFactory,
)
from tests.invoices_tests.factories import InvoiceFactory


@pytest.mark.django_db
def test_challenge_update(two_challenge_sets, django_assert_num_queries):
    c1 = two_challenge_sets.challenge_set_1.challenge
    c2 = two_challenge_sets.challenge_set_2.challenge

    _ = EvaluationFactory(
        submission__phase__challenge=c1,
        method__phase__challenge=c1,
        time_limit=60,
    )
    _ = EvaluationFactory(
        submission__phase__challenge=c2,
        method__phase__challenge=c2,
        time_limit=60,
    )

    with django_assert_num_queries(4) as _:
        update_challenge_results_cache()

    # check the # queries stays the same even with more challenges & evaluations

    c3 = ChallengeFactory()
    _ = EvaluationFactory(
        submission__phase__challenge=c3,
        method__phase__challenge=c3,
        time_limit=60,
    )
    with django_assert_num_queries(4) as _:
        update_challenge_results_cache()


@pytest.mark.django_db
def test_challenge_creation_from_request():
    challenge_request = ChallengeRequestFactory()
    # an algorithm submission phase gets created
    challenge_request.create_challenge()
    assert Challenge.objects.count() == 1
    challenge = Challenge.objects.get()
    assert challenge.short_name == challenge_request.short_name
    # requester is admin of challenge
    assert challenge_request.creator in challenge.admins_group.user_set.all()


_fixed_now = datetime(2025, 1, 29, 11, 0, 0, tzinfo=ZoneInfo("UTC"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "tasks_properties, staff_email_subject, challenge_organizer_email_subject",
    [
        (  # Case: no tasks
            [],
            None,
            None,
        ),
        (  # Case: task, but not overdue (Sanity)
            [
                dict(
                    responsible_party=OnboardingTask.ResponsiblePartyChoices.CHALLENGE_ORGANIZERS,
                    deadline=_fixed_now + timedelta(days=14),
                ),
            ],
            None,
            None,
        ),
        (  # Case: one organizer overdue task
            [
                dict(
                    responsible_party=OnboardingTask.ResponsiblePartyChoices.CHALLENGE_ORGANIZERS,
                    deadline=_fixed_now - timedelta(hours=24),
                ),
            ],
            "[{short_name}] Organizer Onboarding Tasks Overdue: 1",
            "[{short_name}] Action Required: 1 Onboarding Task Overdue",
        ),
        (
            # Case: organizer soon overdue
            [
                dict(
                    responsible_party=OnboardingTask.ResponsiblePartyChoices.CHALLENGE_ORGANIZERS,
                    deadline=_fixed_now + timedelta(minutes=30),
                ),
            ],
            None,
            "[{short_name}] Reminder: 1 Onboarding Task Soon Due",
        ),
        (  # Case: support overdue task
            [
                dict(
                    responsible_party=OnboardingTask.ResponsiblePartyChoices.SUPPORT,
                    deadline=_fixed_now - timedelta(hours=24),
                ),
            ],
            "[{short_name}] Action required: 1 Support Onboarding Task Overdue",
            None,
        ),
    ],
)
def test_challenge_onboarding_task_due_emails(
    tasks_properties,
    staff_email_subject,
    challenge_organizer_email_subject,
    settings,
    mocker,
):
    challenge = ChallengeFactory()
    challenge_admin = UserFactory()
    challenge.add_admin(challenge_admin)

    staff_user = UserFactory(is_staff=True)
    settings.MANAGERS = [(staff_user.last_name, staff_user.email)]

    for kwargs in tasks_properties:
        OnboardingTaskFactory(
            challenge=challenge,
            **kwargs,
        )

    mocker.patch(
        "grandchallenge.challenges.models.now",
        return_value=_fixed_now,
    )

    send_onboarding_task_reminder_emails()

    if staff_email_subject:
        staff_email = next(m for m in mail.outbox if staff_user.email in m.to)
        expected_subject = staff_email_subject.format(
            short_name=challenge.short_name
        )
        assert expected_subject in staff_email.subject
    else:
        assert not any(staff_user.email in m.to for m in mail.outbox)

    if challenge_organizer_email_subject:
        organizer_mail = next(
            m for m in mail.outbox if challenge_admin.email in m.to
        )
        expected_subject = challenge_organizer_email_subject.format(
            short_name=challenge.short_name
        )
        assert expected_subject in organizer_mail.subject
    else:
        assert not any(challenge_admin.email in m.to for m in mail.outbox)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "description, created_at, reminder_count, status, expected_email",
    [
        (
            "first reminder due",
            _fixed_now - timedelta(days=15),
            0,
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            True,
        ),
        (
            "too young for first reminder",
            _fixed_now - timedelta(hours=1),
            0,
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            False,
        ),
        (
            "second reminder due",
            _fixed_now - timedelta(days=15),
            1,
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            True,
        ),
        (
            "max reminders reached",
            _fixed_now - timedelta(days=15),
            3,
            ChallengeRequest.ChallengeRequestStatusChoices.DRAFT,
            False,
        ),
        (
            "wrong status",
            _fixed_now - timedelta(days=15),
            0,
            ChallengeRequest.ChallengeRequestStatusChoices.PENDING,
            False,
        ),
    ],
)
def test_challenge_request_draft_reminder_emails(
    mocker,
    settings,
    description,
    created_at,
    reminder_count,
    status,
    expected_email,
):
    # Overwrite settings so the test is not dependent on the actual settings values
    settings.CHALLENGE_REQUEST_AGE_START_DRAFT_REMINDER_CUTOFF = timedelta(
        days=7
    )
    settings.CHALLENGE_REQUEST_MAX_DRAFT_REMINDERS = 2

    mocker.patch(
        "grandchallenge.challenges.tasks.now",
        return_value=_fixed_now,
    )

    challenge_request = ChallengeRequestFactory(
        title="Test Request",
        status=status,
        draft_reminder_count=reminder_count,
    )
    challenge_request.created = created_at
    challenge_request.save()

    mail.outbox.clear()

    send_challenge_request_draft_reminder_emails()

    if expected_email:
        assert len(mail.outbox) == 1, description
        assert challenge_request.creator.email in mail.outbox[0].recipients()
        assert challenge_request.title in mail.outbox[0].body
        challenge_request.refresh_from_db()
        assert challenge_request.draft_reminder_count == reminder_count + 1
    else:
        assert len(mail.outbox) == 0, description
        challenge_request.refresh_from_db()
        assert challenge_request.draft_reminder_count == reminder_count


@pytest.mark.django_db
def test_update_challenge_compute_costs_no_utilization(
    settings, django_capture_on_commit_callbacks
):
    settings.LAMBDA_TASKS_EAGER = True

    challenge = ChallengeFactory()
    invoice = InvoiceFactory(challenge=challenge)

    assert invoice.compute_cost_euro_millicents == 0

    with django_capture_on_commit_callbacks(execute=True):
        update_challenge_compute_costs()

    invoice.refresh_from_db()
    assert invoice.compute_cost_euro_millicents == 0


@pytest.mark.django_db
def test_update_challenge_compute_costs(
    settings, django_capture_on_commit_callbacks
):

    settings.COMPONENTS_DEFAULT_BACKEND = (
        "tests.utilization_tests.test_tasks.UtilizationExecutor"
    )
    settings.LAMBDA_TASKS_EAGER = True

    challenge = ChallengeFactory()
    invoice = InvoiceFactory(challenge=challenge)
    phase = PhaseFactory(challenge=challenge)

    evaluation = EvaluationFactory(
        submission__phase=phase,
        time_limit=60,
    )
    evaluation_utilization = evaluation.evaluation_utilization
    evaluation_utilization.invoice = invoice
    evaluation_utilization.compute_cost_euro_millicents = 1
    evaluation_utilization.save()

    job = AlgorithmJobFactory(
        status=Job.SUCCESS,
        use_warm_pool=True,
        time_limit=60,
    )

    job_utilization = job.job_utilization
    job_utilization.phase = phase
    job_utilization.challenge = challenge
    job_utilization.invoice = invoice
    job_utilization.compute_cost_euro_millicents = 2
    job_utilization.save()

    job2 = AlgorithmJobFactory(
        status=Job.SUCCESS,
        use_warm_pool=True,
        time_limit=60,
    )

    job2_utilization = job2.job_utilization
    job2_utilization.phase = phase
    job2_utilization.challenge = challenge
    job2_utilization.invoice = invoice
    job2_utilization.compute_cost_euro_millicents = 4
    job2_utilization.save()

    assert not JobWarmPoolUtilization.objects.exists()
    create_job_warm_pool_utilizations()
    for job_warm_pool_utilization in JobWarmPoolUtilization.objects.all():
        job_warm_pool_utilization.compute_cost_euro_millicents = 8
        job_warm_pool_utilization.save()

    assert invoice.compute_cost_euro_millicents == 0

    with django_capture_on_commit_callbacks(execute=True):
        update_challenge_compute_costs()

    invoice.refresh_from_db()
    assert invoice.compute_cost_euro_millicents == 1 + 2 + 4 + 8 + 8


GIGABYTE = 1024**3


def _storage_invoice(*, challenge, expires_in_days=365, **kwargs):
    # 1 euro of capacity reservation at 1,000 millicents per GB for 1 year
    # gives the invoice a capacity of 100 GB
    return InvoiceFactory(
        challenge=challenge,
        expires_on=now().date() + timedelta(days=expires_in_days),
        capacity_reservation_euros=1,
        storage_price_euro_millicents_per_gb_per_year=1_000,
        storage_retention_years=1,
        **kwargs,
    )


@pytest.mark.django_db
def test_update_challenge_storage_cost_assigns_storage_to_invoice():
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)
    invoice = _storage_invoice(challenge=challenge)

    assert invoice.storage_cost_euro_millicents == 0

    update_challenge_storage_cost(pk=challenge.pk)

    invoice.refresh_from_db()
    assert invoice.storage_cost_euro_millicents == 50_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_is_idempotent():
    challenge = ChallengeFactory(size_in_storage=150 * GIGABYTE)
    first_invoice = _storage_invoice(challenge=challenge, expires_in_days=100)
    second_invoice = _storage_invoice(challenge=challenge, expires_in_days=200)

    update_challenge_storage_cost(pk=challenge.pk)
    update_challenge_storage_cost(pk=challenge.pk)

    first_invoice.refresh_from_db()
    second_invoice.refresh_from_db()
    assert first_invoice.storage_cost_euro_millicents == 100_000
    assert second_invoice.storage_cost_euro_millicents == 50_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_only_adds_new_storage():
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)
    invoice = _storage_invoice(challenge=challenge)

    update_challenge_storage_cost(pk=challenge.pk)

    challenge.size_in_storage = 80 * GIGABYTE
    challenge.save(update_fields=("size_in_storage",))

    update_challenge_storage_cost(pk=challenge.pk)

    invoice.refresh_from_db()
    assert invoice.storage_cost_euro_millicents == 80_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_does_not_decrease_when_data_shrinks():
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)
    invoice = _storage_invoice(challenge=challenge)

    update_challenge_storage_cost(pk=challenge.pk)

    challenge.size_in_storage = 10 * GIGABYTE
    challenge.save(update_fields=("size_in_storage",))

    update_challenge_storage_cost(pk=challenge.pk)

    invoice.refresh_from_db()
    assert invoice.storage_cost_euro_millicents == 50_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_skips_expired_invoices():
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)
    expired_invoice = _storage_invoice(
        challenge=challenge,
        expires_in_days=-10,
        storage_cost_euro_millicents=20_000,
    )
    active_invoice = _storage_invoice(challenge=challenge)

    update_challenge_storage_cost(pk=challenge.pk)

    expired_invoice.refresh_from_db()
    active_invoice.refresh_from_db()
    # The expired invoice still counts as accounted for the first 20 GB
    assert expired_invoice.storage_cost_euro_millicents == 20_000
    assert active_invoice.storage_cost_euro_millicents == 30_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_ignores_other_challenges():
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)
    other_challenge = ChallengeFactory(size_in_storage=70 * GIGABYTE)
    invoice = _storage_invoice(challenge=challenge)
    other_invoice = _storage_invoice(challenge=other_challenge)

    update_challenge_storage_cost(pk=challenge.pk)

    invoice.refresh_from_db()
    other_invoice.refresh_from_db()
    assert invoice.storage_cost_euro_millicents == 50_000
    assert other_invoice.storage_cost_euro_millicents == 0


@pytest.mark.django_db
def test_update_challenge_storage_cost_without_invoices(caplog):
    challenge = ChallengeFactory(size_in_storage=50 * GIGABYTE)

    with caplog.at_level(logging.ERROR, logger="lambda_tasks.task"):
        result = update_challenge_storage_cost(pk=challenge.pk)

    assert result == {
        "status": "Challenge storage cost update failed: no authorized invoices"
    }
    assert "No authorized invoices to allocate storage costs to" in caplog.text
    assert not challenge.invoices.exists()


@pytest.mark.django_db
def test_update_challenge_storage_sizes_updates_invoice_storage_costs(
    settings, monkeypatch, django_capture_on_commit_callbacks
):
    settings.LAMBDA_TASKS_EAGER = True

    def fake_annotate_storage_size(*, challenge):
        challenge.size_in_storage = 50 * GIGABYTE
        challenge.size_in_registry = 5 * GIGABYTE

    monkeypatch.setattr(
        "grandchallenge.challenges.tasks.annotate_storage_size",
        fake_annotate_storage_size,
    )

    challenge = ChallengeFactory()
    invoice = _storage_invoice(challenge=challenge)

    assert challenge.size_in_storage == 0
    assert invoice.storage_cost_euro_millicents == 0

    with django_capture_on_commit_callbacks(execute=True):
        update_challenge_storage_sizes()

    challenge.refresh_from_db()
    invoice.refresh_from_db()
    assert challenge.size_in_storage == 50 * GIGABYTE
    # Only the storage backend is charged, not the registry
    assert invoice.storage_cost_euro_millicents == 50_000


@pytest.mark.django_db
def test_update_challenge_storage_cost_fills_authorized_invoices_in_priority_order():
    challenge = ChallengeFactory(size_in_storage=250 * GIGABYTE)
    later_invoice = _storage_invoice(challenge=challenge, expires_in_days=200)
    earlier_invoice = _storage_invoice(
        challenge=challenge, expires_in_days=100
    )
    cancelled_invoice = _storage_invoice(
        challenge=challenge,
        expires_in_days=50,
        payment_status=Invoice.PaymentStatusChoices.CANCELLED,
    )
    # Authorized by the paid prepaid invoices, but not paid itself, so it
    # comes last even though it expires first
    postpaid_invoice = _storage_invoice(
        challenge=challenge,
        expires_in_days=60,
        payment_type=Invoice.PaymentTypeChoices.POSTPAID,
        payment_status=Invoice.PaymentStatusChoices.INITIALIZED,
    )

    update_challenge_storage_cost(pk=challenge.pk)

    for invoice in (
        earlier_invoice,
        later_invoice,
        postpaid_invoice,
        cancelled_invoice,
    ):
        invoice.refresh_from_db()

    assert earlier_invoice.storage_cost_euro_millicents == 100_000
    assert later_invoice.storage_cost_euro_millicents == 100_000
    assert postpaid_invoice.storage_cost_euro_millicents == 50_000
    assert cancelled_invoice.storage_cost_euro_millicents == 0


@pytest.mark.django_db
def test_update_challenge_storage_cost_without_authorized_invoices(caplog):
    challenge = ChallengeFactory(size_in_storage=10 * GIGABYTE)
    invoice = _storage_invoice(
        challenge=challenge,
        payment_status=Invoice.PaymentStatusChoices.CANCELLED,
    )

    with caplog.at_level(logging.ERROR, logger="lambda_tasks.task"):
        result = update_challenge_storage_cost(pk=challenge.pk)

    invoice.refresh_from_db()
    assert result == {
        "status": "Challenge storage cost update failed: no authorized invoices"
    }
    assert "No authorized invoices to allocate storage costs to" in caplog.text
    assert invoice.storage_cost_euro_millicents == 0


@pytest.mark.django_db
def test_update_challenge_storage_cost_falls_back_to_last_expired_invoice(
    caplog,
):
    challenge = ChallengeFactory(size_in_storage=30 * GIGABYTE)
    earlier_expired_invoice = _storage_invoice(
        challenge=challenge, expires_in_days=-20
    )
    last_expired_invoice = _storage_invoice(
        challenge=challenge, expires_in_days=-10
    )

    with caplog.at_level(logging.ERROR, logger="lambda_tasks.task"):
        result = update_challenge_storage_cost(pk=challenge.pk)

    earlier_expired_invoice.refresh_from_db()
    last_expired_invoice.refresh_from_db()
    assert result == {"status": "Challenge storage cost successfully updated"}
    assert earlier_expired_invoice.storage_cost_euro_millicents == 0
    assert last_expired_invoice.storage_cost_euro_millicents == 30_000
    assert not [
        record for record in caplog.records if record.levelno >= logging.ERROR
    ]


@pytest.mark.django_db
def test_update_challenge_storage_cost_prefers_active_over_expired_invoices():
    challenge = ChallengeFactory(size_in_storage=30 * GIGABYTE)
    expired_invoice = _storage_invoice(
        challenge=challenge, expires_in_days=-10
    )
    active_invoice = _storage_invoice(challenge=challenge)

    update_challenge_storage_cost(pk=challenge.pk)

    expired_invoice.refresh_from_db()
    active_invoice.refresh_from_db()
    assert expired_invoice.storage_cost_euro_millicents == 0
    assert active_invoice.storage_cost_euro_millicents == 30_000


@pytest.mark.django_db
@pytest.mark.parametrize(
    "size_in_storage_gb",
    (
        # The first invoice already carries 10 GB, so this is exactly what is
        # accounted for, a bit less, and nothing
        10,
        9,
        0,
    ),
)
def test_update_challenge_storage_cost_at_or_below_accounted_gb_changes_nothing(
    size_in_storage_gb,
):
    challenge = ChallengeFactory(
        size_in_storage=size_in_storage_gb * GIGABYTE,
    )
    first_invoice = _storage_invoice(
        challenge=challenge,
        compute_cost_euro_millicents=80_000,
        storage_cost_euro_millicents=10_000,
    )
    second_invoice = _storage_invoice(challenge=challenge)

    result = update_challenge_storage_cost(pk=challenge.pk)

    first_invoice.refresh_from_db()
    second_invoice.refresh_from_db()
    assert result == {"status": "No update required"}
    assert first_invoice.storage_cost_euro_millicents == 10_000
    assert second_invoice.storage_cost_euro_millicents == 0
