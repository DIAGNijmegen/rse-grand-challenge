from django.db import migrations, models
from django.db.models import F


def copy_reservations(apps, schema_editor):
    Invoice = apps.get_model("invoices", "Invoice")  # noqa: N806

    Invoice.objects.update(
        support_reservation_euros=F("support_costs_euros"),
        capacity_reservation_euros=F("compute_costs_euros")
        + F("storage_costs_euros"),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("invoices", "0022_invoice_storage_cost_euro_millicents_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="capacity_reservation_euros",
            field=models.PositiveIntegerField(
                default=0,
                help_text="The capacity reservation in Euros, for compute and storage together",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="invoice",
            name="support_reservation_euros",
            field=models.PositiveIntegerField(
                default=0, help_text="The support contribution in Euros"
            ),
            preserve_default=False,
        ),
        migrations.RunPython(
            copy_reservations, migrations.RunPython.noop, elidable=True
        ),
        migrations.AlterField(
            model_name="invoice",
            name="compute_costs_euros",
            field=models.PositiveIntegerField(
                default=0, help_text="The capacity reservation in Euros"
            ),
        ),
        migrations.AlterField(
            model_name="invoice",
            name="storage_costs_euros",
            field=models.PositiveIntegerField(
                default=0, help_text="The storage costs in Euros"
            ),
        ),
        migrations.AlterField(
            model_name="invoice",
            name="support_costs_euros",
            field=models.PositiveIntegerField(
                help_text="The support contribution in Euros", null=True
            ),
        ),
    ]
