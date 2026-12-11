from django.db import migrations

BUDGET_FIELD_NAMES = (
    "task_ids",
    "algorithm_selectable_gpu_type_choices",
    "algorithm_maximum_settable_memory_gb",
    "average_size_test_case_mb_for_tasks",
    "average_size_job_output_mb_for_tasks",
    "inference_time_average_seconds_for_tasks",
    "task_id_for_phases",
    "phase_ids",
    "number_of_teams_for_phases",
    "number_of_submissions_per_team_for_phases",
    "number_of_test_cases_for_phases",
    "use_batch_mode_for_phases",
)


def copy_budget_fields_to_budget_data(apps, schema_editor):
    challenge_request_model = apps.get_model("challenges", "ChallengeRequest")

    challenge_requests = []

    for challenge_request in challenge_request_model.objects.only(
        "pk", *BUDGET_FIELD_NAMES
    ).iterator():
        challenge_request.budget_data = {
            name: getattr(challenge_request, name)
            for name in BUDGET_FIELD_NAMES
        }
        challenge_requests.append(challenge_request)

    challenge_request_model.objects.bulk_update(
        challenge_requests, fields=["budget_data"], batch_size=100
    )


class Migration(migrations.Migration):

    dependencies = [
        ("challenges", "0084_challengerequest_budget_data_and_more"),
    ]

    operations = [
        migrations.RunPython(
            copy_budget_fields_to_budget_data,
            reverse_code=migrations.RunPython.noop,
            elidable=True,
        ),
    ]
