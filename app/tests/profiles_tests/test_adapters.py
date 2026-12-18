from types import MappingProxyType

import pytest

from grandchallenge.profiles.models import (
    BannedEmailAddress,
    BannedEmailDomain,
    NotificationEmailOptions,
)
from grandchallenge.subdomains.utils import reverse
from tests.factories import UserFactory
from tests.verification_tests.factories import VerificationFactory


@pytest.mark.django_db
def test_password_can_be_reset_with_verification(client):
    user = UserFactory()
    VerificationFactory(user=user, email=user.email)

    response = client.post(
        reverse("account_reset_password"), {"email": user.email}
    )

    assert response.status_code == 302
    assert f"https://testserver{response.url}" == reverse(
        "account_reset_password_done"
    )


@pytest.mark.django_db
def test_password_can_be_reset_with_banned_domain(client):
    # User has legacy account from banned domain
    BannedEmailDomain.objects.create(domain="banned.example.com")
    user = UserFactory(email="test@banned.example.com")

    response = client.post(
        reverse("account_reset_password"), {"email": user.email}
    )

    assert response.status_code == 302
    assert f"https://testserver{response.url}" == reverse(
        "account_reset_password_done"
    )


SIGNUP_DATA = MappingProxyType(
    {
        "first_name": "test",
        "last_name": "test",
        "username": "test321455",
        "email": "test@example.org",
        "email2": "test@example.org",
        "password1": "testpassword",
        "password2": "testpassword",
        "institution": "test",
        "department": "test",
        "country": "NL",
        "website": "https://www.example.com",
        "only_account": True,
        "notification_email_choice": NotificationEmailOptions.DAILY_SUMMARY,
    }
)


@pytest.mark.django_db
def test_account_cannot_be_made_with_existing_verification(client):
    VerificationFactory(email=SIGNUP_DATA["email"])

    response = client.post(reverse("account_signup"), SIGNUP_DATA)

    assert response.status_code == 200
    assert response.context["form"].errors == {
        "email": ["This email address is already in use."],
    }


@pytest.mark.django_db
def test_account_cannot_be_made_with_banned_email(client):
    BannedEmailAddress(email=SIGNUP_DATA["email"]).save()

    response = client.post(reverse("account_signup"), SIGNUP_DATA)

    assert response.status_code == 200
    assert response.context["form"].errors == {
        "email": ["This email address is not allowed."],
    }
