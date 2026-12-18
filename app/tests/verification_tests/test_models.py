import pytest
from disposable_email_domains import blocklist
from django.core import mail
from django.core.exceptions import ValidationError

from grandchallenge.core.models import RequestBase
from grandchallenge.core.utils.access_requests import (
    AccessRequestHandlingOptions,
)
from grandchallenge.profiles.models import BannedEmailDomain
from grandchallenge.verifications.models import clean_email
from tests.algorithms_tests.factories import (
    AlgorithmFactory,
    AlgorithmPermissionRequestFactory,
)
from tests.archives_tests.factories import (
    ArchiveFactory,
    ArchivePermissionRequestFactory,
)
from tests.factories import (
    ChallengeFactory,
    RegistrationRequestFactory,
    UserFactory,
)
from tests.reader_studies_tests.factories import (
    ReaderStudyFactory,
    ReaderStudyPermissionRequestFactory,
)
from tests.verification_tests.factories import VerificationFactory


@pytest.mark.django_db
def test_email_sent_to_correct_email():
    user = UserFactory(email="personal@example.org")
    VerificationFactory(email="institutional@example.org", user=user)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["institutional@example.org"]
    assert (
        mail.outbox[0].subject
        == "[testserver] Please confirm your email address for account validation"
    )


@pytest.mark.django_db
def test_updating_verification_does_not_trigger_email_validation():
    verification = VerificationFactory(email="test@foo.bar")
    verification.comment = "A comment"

    # The email already exists in the Verification table, so clean_email
    # would reject it on a new instance, but on update
    # this check should be skipped.
    verification.full_clean()
    verification.save()

    verification.refresh_from_db()
    assert verification.comment == "A comment"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "perm_request_factory, perm_request_entity_attr, entity_factory",
    [
        (AlgorithmPermissionRequestFactory, "algorithm", AlgorithmFactory),
        (ArchivePermissionRequestFactory, "archive", ArchiveFactory),
        (
            ReaderStudyPermissionRequestFactory,
            "reader_study",
            ReaderStudyFactory,
        ),
        (RegistrationRequestFactory, "challenge", ChallengeFactory),
    ],
)
@pytest.mark.parametrize(
    "access_request_handling, expected_request_status_without_verification, expected_request_status_with_verification",
    [
        (
            AccessRequestHandlingOptions.ACCEPT_ALL,
            RequestBase.ACCEPTED,
            RequestBase.ACCEPTED,
        ),
        (
            AccessRequestHandlingOptions.ACCEPT_VERIFIED_USERS,
            RequestBase.PENDING,
            RequestBase.ACCEPTED,
        ),
        (
            AccessRequestHandlingOptions.MANUAL_REVIEW,
            RequestBase.PENDING,
            RequestBase.PENDING,
        ),
    ],
)
def test_accepting_pending_permission_requests_on_verification(
    perm_request_factory,
    perm_request_entity_attr,
    entity_factory,
    access_request_handling,
    expected_request_status_without_verification,
    expected_request_status_with_verification,
):
    u = UserFactory()

    t_manual = entity_factory(
        access_request_handling=AccessRequestHandlingOptions.MANUAL_REVIEW
    )
    pr_manual = perm_request_factory(
        **{"user": u, perm_request_entity_attr: t_manual}
    )

    t = entity_factory(access_request_handling=access_request_handling)
    pr = perm_request_factory(**{"user": u, perm_request_entity_attr: t})

    v = VerificationFactory(user=u, email_is_verified=True, is_verified=False)

    assert pr_manual.status == RequestBase.PENDING
    assert pr.status == expected_request_status_without_verification

    v.is_verified = True
    v.save()
    pr_manual.refresh_from_db()
    pr.refresh_from_db()

    assert pr_manual.status == RequestBase.PENDING
    assert pr.status == expected_request_status_with_verification


@pytest.mark.django_db
def test_verification_disallowed_for_site_domain_email(settings):
    """Emails on the site domain cannot be used for verification."""
    settings.SESSION_COOKIE_DOMAIN = ".example.com"
    site_domain = "example.com"
    user = UserFactory()

    from grandchallenge.verifications.models import Verification

    verification = Verification(user=user, email=f"test@{site_domain}")
    with pytest.raises(ValidationError, match="site domain"):
        verification.clean()


@pytest.mark.django_db
def test_verification_disallowed_for_site_subdomain_email(settings):
    """Emails on subdomains of the site domain are also disallowed."""
    settings.SESSION_COOKIE_DOMAIN = ".example.com"
    site_domain = "example.com"
    user = UserFactory()

    from grandchallenge.verifications.models import Verification

    verification = Verification(user=user, email=f"test@sub.{site_domain}")
    with pytest.raises(ValidationError, match="site domain"):
        verification.clean()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "email",
    (
        "user@banned.example.com",
        "user@BANNED.example.com",
        "user@mail.banned.example.com",
    ),
)
def test_clean_email_rejects_banned_domain_and_subdomains(email):
    BannedEmailDomain.objects.create(domain="banned.example.com")

    with pytest.raises(ValidationError):
        clean_email(email=email)


@pytest.mark.django_db
def test_clean_email_allows_domain_with_banned_domain_as_suffix_only():
    BannedEmailDomain.objects.create(domain="banned.example.com")

    assert (
        clean_email(email="user@notbanned.example.com")
        == "user@notbanned.example.com"
    )


def test_clean_email_rejects_disposable_domain_subdomains():
    domain = sorted(blocklist)[0]

    with pytest.raises(ValidationError):
        clean_email(email=f"user@mail.{domain}")
