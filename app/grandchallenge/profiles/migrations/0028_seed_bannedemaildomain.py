from django.db import migrations

DOMAINS = (
    "qq.com",
    "aol.com",
    "usa.com",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.it",
    "seznam.cz",
    "web.de",
    "gmx.de",
    "mail.com",
    "mail.ru",
    "verizon.net",
    "comcast.net",
    "inbox.ru",
    "hotmail.com",
    "outlook.com",
    "temporam.com",
    "mona.edu.kg",
    "mona.edu.pl",
    "zl.edu.kg",
    "lw.edu.kg",
    "edumail.edu.pl",
    "zorrag.com",
    "sis.hust.edu.vn",
    "st.neu.edu.vn",
    "longkongai.cn",
    "wecom.work",
)


def seed_banned_email_domains(apps, schema_editor):
    banned_email_domain = apps.get_model("profiles", "BannedEmailDomain")

    banned_email_domain.objects.bulk_create(
        [
            banned_email_domain(
                domain=domain,
                reason="Migrated from settings.DISALLOWED_EMAIL_DOMAINS",
            )
            for domain in DOMAINS
        ],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("profiles", "0027_bannedemaildomain"),
    ]

    operations = [
        migrations.RunPython(
            seed_banned_email_domains,
            migrations.RunPython.noop,
            elidable=True,
        ),
    ]
