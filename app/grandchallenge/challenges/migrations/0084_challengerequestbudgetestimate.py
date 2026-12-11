import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

import grandchallenge.challenges.models
import grandchallenge.core.validators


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
                    "number_of_teams_for_phases",
                    models.JSONField(
                        default=list,
                        help_text="Number of teams for each phase",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"minimum": 1, "type": "integer"},
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "average_algorithm_container_size_in_gb",
                    models.PositiveIntegerField(
                        default=6,
                        help_text="Average algorithm container size in GB.",
                        validators=[
                            django.core.validators.MinValueValidator(
                                limit_value=1
                            )
                        ],
                    ),
                ),
                (
                    "algorithm_selectable_gpu_type_choices",
                    models.JSONField(
                        default=grandchallenge.challenges.models.default_selectable_gpu_types,
                        help_text='The GPU type choices that participants will be able to select for their algorithm inference jobs. Options are ["", "A100", "A10G", "V100", "K80", "T4"].',
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {
                                        "enum": [
                                            "",
                                            "A100",
                                            "A10G",
                                            "V100",
                                            "K80",
                                            "T4",
                                        ],
                                        "type": "string",
                                    },
                                    "title": "The Selectable GPU Types Schema",
                                    "type": "array",
                                    "uniqueItems": True,
                                }
                            )
                        ],
                    ),
                ),
                (
                    "algorithm_maximum_settable_memory_gb",
                    models.PositiveIntegerField(
                        default=32,
                        help_text="Maximum amount of main memory (DRAM) that participants will be allowed to assign to algorithm inference jobs for submission.",
                    ),
                ),
                (
                    "inference_time_average_seconds_for_tasks",
                    models.JSONField(
                        default=list,
                        help_text="Average run time per algorithm job in seconds, for each task.",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {
                                        "maximum": 3600,
                                        "minimum": 1,
                                        "type": "integer",
                                    },
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "average_size_test_case_mb_for_tasks",
                    models.JSONField(
                        default=list,
                        help_text="Average size of a test case in MB, for each task.",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {
                                        "maximum": 10000,
                                        "minimum": 1,
                                        "type": "integer",
                                    },
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "average_size_job_output_mb_for_tasks",
                    models.JSONField(
                        default=list,
                        help_text="Average size of the output per job in MB, for each task.",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {
                                        "maximum": 10000,
                                        "minimum": 0,
                                        "type": "integer",
                                    },
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "number_of_submissions_per_team_for_phases",
                    models.JSONField(
                        default=list,
                        help_text="Number of submissions per team for each phase",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"minimum": 1, "type": "integer"},
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "number_of_test_cases_for_phases",
                    models.JSONField(
                        default=list,
                        help_text="Number of test cases for each phase.",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"minimum": 1, "type": "integer"},
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "use_batch_mode_for_phases",
                    models.JSONField(
                        default=list,
                        help_text="Whether algorithm inference runs in batch mode, for each phase, e.g. [false, false, true, true].",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"type": "boolean"},
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "task_ids",
                    models.JSONField(
                        default=list,
                        help_text="List the task id's, e.g. [1, 2, 3].",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"type": "integer"},
                                    "type": "array",
                                    "uniqueItems": True,
                                }
                            )
                        ],
                    ),
                ),
                (
                    "task_id_for_phases",
                    models.JSONField(
                        default=list,
                        help_text="Indicate which phase belongs to which task, e.g. [1, 1, 2, 2] means the first two phases below to task 1, the last two phases below to task 2.",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"type": "integer"},
                                    "type": "array",
                                }
                            )
                        ],
                    ),
                ),
                (
                    "phase_ids",
                    models.JSONField(
                        default=list,
                        help_text="List the phase id's, e.g. [1, 2, 3].",
                        validators=[
                            grandchallenge.core.validators.JSONValidator(
                                schema={
                                    "$schema": "http://json-schema.org/draft-07/schema",
                                    "items": {"type": "integer"},
                                    "type": "array",
                                    "uniqueItems": True,
                                }
                            )
                        ],
                    ),
                ),
                (
                    "label",
                    models.CharField(
                        blank=True,
                        help_text="Optional label to tell estimates for the same request apart",
                        max_length=64,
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
