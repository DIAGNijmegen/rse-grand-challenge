from django.conf import settings
from django.contrib.sites.models import Site
from django.core.mail import mail_managers
from django.template.loader import render_to_string
from django.utils.html import format_html

from grandchallenge.emails.emails import send_standard_email_batch
from grandchallenge.profiles.models import EmailSubscriptionTypes


def send_email_percent_credits_consumed_alert(
    *, reader_study, percent_threshold
):
    if percent_threshold >= 100:
        subject = format_html(
            "[{title}] Reader study credits exhausted",
            title=reader_study.title,
        )
    else:
        subject = format_html(
            "[{title}] Reader study over {percent_threshold}% credits consumed",
            title=reader_study.title,
            percent_threshold=percent_threshold,
        )

    try:
        credits_remaining = max(
            reader_study.max_credits - reader_study.credits_consumed, 0
        )
    except TypeError:
        credits_remaining = None

    message = render_to_string(
        "reader_studies/partials/credits_consumed_alert_email.md",
        context={
            "reader_study": reader_study,
            "percent_threshold": percent_threshold,
            "credits_remaining": credits_remaining,
            "support_email": settings.SUPPORT_EMAIL,
        },
    )

    send_standard_email_batch(
        site=Site.objects.get_current(),
        subject=subject,
        markdown_message=message,
        recipients=[*reader_study.editors_group.user_set.all()],
        subscription_type=EmailSubscriptionTypes.SYSTEM,
    )

    mail_managers(
        subject=subject,
        message="This markdown has been formatted and sent to this reader study's editors:\n\n"
        + message,
    )
