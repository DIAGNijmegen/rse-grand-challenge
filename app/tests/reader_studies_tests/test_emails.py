import pytest
from django.core import mail

from grandchallenge.reader_studies.emails import (
    send_email_percent_credits_consumed_alert,
)
from tests.factories import UserFactory
from tests.reader_studies_tests.factories import ReaderStudyFactory


@pytest.mark.django_db
def test_credits_consumed_alert_emails_editors_and_managers(settings):
    editor = UserFactory()
    reader = UserFactory()
    manager = UserFactory(is_staff=True)
    settings.MANAGERS = [(manager.last_name, manager.email)]

    reader_study = ReaderStudyFactory(max_credits=1000, credits_consumed=700)
    reader_study.add_editor(editor)
    reader_study.add_reader(reader)
    mail.outbox.clear()

    send_email_percent_credits_consumed_alert(
        reader_study=reader_study, percent_threshold=70
    )

    editor_mail = next(m for m in mail.outbox if editor.email in m.to)
    assert (
        f"[{reader_study.title}] Reader study over 70% credits consumed"
        in editor_mail.subject
    )
    assert "more than 70%" in editor_mail.body
    assert "Credits remaining: 300" in editor_mail.body
    assert "Total credits: 1000" in editor_mail.body

    manager_mail = next(m for m in mail.outbox if manager.email in m.to)
    assert "Reader study over 70% credits consumed" in manager_mail.subject

    assert not any(reader.email in m.to for m in mail.outbox)


@pytest.mark.django_db
def test_credits_consumed_alert_exhausted():
    editor = UserFactory()

    reader_study = ReaderStudyFactory(max_credits=1000, credits_consumed=1000)
    reader_study.add_editor(editor)
    mail.outbox.clear()

    send_email_percent_credits_consumed_alert(
        reader_study=reader_study, percent_threshold=100
    )

    editor_mail = next(m for m in mail.outbox if editor.email in m.to)
    assert (
        f"[{reader_study.title}] Reader study credits exhausted"
        in editor_mail.subject
    )
    assert "can no longer be launched" in editor_mail.body
    assert "Credits remaining: 0" in editor_mail.body


@pytest.mark.django_db
def test_credits_consumed_alert_with_0_max_credits():
    editor = UserFactory()

    reader_study = ReaderStudyFactory(max_credits=0, credits_consumed=None)
    reader_study.add_editor(editor)
    mail.outbox.clear()

    send_email_percent_credits_consumed_alert(
        reader_study=reader_study, percent_threshold=100
    )

    editor_mail = next(m for m in mail.outbox if editor.email in m.to)
    assert (
        f"[{reader_study.title}] Reader study credits exhausted"
        in editor_mail.subject
    )
    print(editor_mail.body)
    assert "can no longer be launched" in editor_mail.body
    assert "Credits remaining: 0" in editor_mail.body


@pytest.mark.django_db
def test_credits_consumed_alert_with_unset_credits_consumed():
    editor = UserFactory()

    reader_study = ReaderStudyFactory(max_credits=0, credits_consumed=None)
    reader_study.add_editor(editor)
    mail.outbox.clear()

    send_email_percent_credits_consumed_alert(
        reader_study=reader_study, percent_threshold=100
    )

    editor_mail = next(m for m in mail.outbox if editor.email in m.to)
    assert (
        f"[{reader_study.title}] Reader study credits exhausted"
        in editor_mail.subject
    )
    print(editor_mail.body)
    assert "can no longer be launched" in editor_mail.body
    assert "Credits used: -" in editor_mail.body
    assert "Credits remaining: -" in editor_mail.body
