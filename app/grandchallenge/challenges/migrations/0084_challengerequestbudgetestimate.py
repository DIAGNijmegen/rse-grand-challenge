import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        (
            "challenges",
            "0083_alter_challengerequest_inference_time_average_minutes_for_tasks",
        ),
    ]

    operations = [
        migrations.CreateModel(
            name="ChallengeRequestBudgetEstimate",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created", models.DateTimeField(auto_now_add=True)),
                ("modified", models.DateTimeField(auto_now=True)),
                (
                    "label",
                    models.CharField(
                        blank=True,
                        help_text="Optional label to tell estimates for the same request apart",
                        max_length=64,
                    ),
                ),
                (
                    "budget_data",
                    models.JSONField(
                        editable=False,
                        help_text="The budget fields of the request the estimate was based on",
                    ),
                ),
                ("base_cost_euros", models.PositiveIntegerField()),
                (
                    "capacity_reservation_euros",
                    models.PositiveIntegerField(),
                ),
                ("total_challenge_price", models.PositiveIntegerField()),
                (
                    "total_compute_costs_euros",
                    models.DecimalField(decimal_places=2, max_digits=12),
                ),
                (
                    "total_storage_costs_euros",
                    models.DecimalField(decimal_places=2, max_digits=12),
                ),
                (
                    "costs_for_tasks",
                    models.JSONField(
                        editable=False,
                        help_text="The costs for each task and each phase in the task",
                    ),
                ),
                (
                    "total_number_of_submissions",
                    models.PositiveIntegerField(),
                ),
                (
                    "total_data_and_docker_storage_bytes",
                    models.PositiveBigIntegerField(),
                ),
                ("total_compute_time", models.DurationField()),
                ("consider_batching", models.BooleanField()),
                ("batch_mode_without_benefit", models.BooleanField()),
                (
                    "average_algorithm_container_size_in_gb",
                    models.PositiveIntegerField(),
                ),
                (
                    "usd_to_eur_exchange_rate",
                    models.DecimalField(decimal_places=8, max_digits=10),
                ),
                (
                    "compute_costs_euros_per_hour",
                    models.DecimalField(decimal_places=2, max_digits=12),
                ),
                (
                    "storage_costs_euros_per_gb",
                    models.DecimalField(decimal_places=2, max_digits=12),
                ),
                (
                    "storage_retention_years",
                    models.PositiveSmallIntegerField(),
                ),
                (
                    "capacity_reservation_pack_size_euros",
                    models.PositiveIntegerField(),
                ),
                (
                    "minimal_compute_and_storage_euros",
                    models.PositiveIntegerField(),
                ),
                (
                    "job_setup_duration_seconds",
                    models.PositiveIntegerField(),
                ),
                (
                    "maximum_batch_job_duration_seconds",
                    models.PositiveIntegerField(),
                ),
                (
                    "challenge_request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="budget_estimates",
                        to="challenges.challengerequest",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
    ]
