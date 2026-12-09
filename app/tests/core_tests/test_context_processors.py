import pytest
from django.test import RequestFactory

from grandchallenge.core.context_processors import (
    challenge as challenge_context,
)
from tests.factories import ChallengeFactory, UserFactory


@pytest.mark.django_db
def test_challenge_context_processor_queries_are_not_repeated(
    django_assert_max_num_queries,
):
    # Paginated tables render each row with the request, which runs the
    # context processors once per row. The cost must not scale with rows.
    challenge = ChallengeFactory()
    user = UserFactory()

    def render_rows(*, count):
        request = RequestFactory().get("/")
        request.challenge = challenge
        request.user = user

        for _ in range(count):
            context = challenge_context(request)
            # Templates evaluate these in the challenge settings navigation
            context["onboardingtask_aggregates"]["num_is_overdue"]
            context["invoice_aggregates"]["num_is_overdue"]

    with django_assert_max_num_queries(20) as single_row:
        render_rows(count=1)

    with django_assert_max_num_queries(len(single_row.captured_queries)):
        render_rows(count=10)


@pytest.mark.django_db
def test_challenge_context_processor_cache_follows_user_and_challenge():
    challenge = ChallengeFactory()
    other_challenge = ChallengeFactory()
    participant, other_user = UserFactory.create_batch(2)
    challenge.add_participant(participant)
    other_challenge.add_participant(other_user)

    request = RequestFactory().get("/")
    request.challenge = challenge
    request.user = participant

    assert challenge_context(request)["user_is_participant"] is True

    # The user changes part way through the request
    request.user = other_user
    context = challenge_context(request)
    assert context["user_is_participant"] is False

    # The challenge changes part way through the request
    request.challenge = other_challenge
    context = challenge_context(request)
    assert context["challenge"] == other_challenge
    assert context["user_is_participant"] is True
