import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("challenges", "0084_challengerequestbudgetestimate"),
        ("invoices", "0024_remove_invoice_support_costs_euros_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="budget_estimate",
            field=models.ForeignKey(
                blank=True,
                help_text="The budget estimate this invoice is based on",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoices",
                to="challenges.challengerequestbudgetestimate",
            ),
        ),
    ]
