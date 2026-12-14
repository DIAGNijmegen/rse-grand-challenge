import logging
from datetime import timedelta
from math import ceil
from statistics import mean, median

from actstream.actions import follow, is_following
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.sites.models import Site
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.mail import mail_managers
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.text import get_valid_filename
from django.utils.timezone import localtime
from django_extensions.db.fields import AutoSlugField
from guardian.shortcuts import assign_perm, remove_perm

from grandchallenge.algorithms.models import (
    AlgorithmImage,
    AlgorithmInterface,
    AlgorithmModel,
    Job,
)
from grandchallenge.archives.models import Archive
from grandchallenge.challenges.exceptions import InsufficientBudgetError
from grandchallenge.challenges.models import Challenge
from grandchallenge.components.backends.base import (
    InferenceTaskDefinition,
)
from grandchallenge.components.models import (
    CIVData,
    CIVForObjectMixin,
    ComponentImage,
    ComponentInterface,
    ComponentInterfaceValue,
    ComponentJob,
    ComponentJobManager,
    ImportStatusChoices,
    SingleSubtaskOutputParsingMixin,
    Tarball,
)
from grandchallenge.components.schemas import (
    SELECTABLE_GPU_TYPES_SCHEMA,
    GPUTypeChoices,
    get_default_gpu_type_choices,
)
from grandchallenge.core.error_messages import (
    EvaluationErrorMessages,
    SystemErrorMessages,
)
from grandchallenge.core.guardian import (
    GroupObjectPermissionBase,
    UserObjectPermissionBase,
    filter_by_permission,
)
from grandchallenge.core.models import FieldChangeMixin, UUIDModel
from grandchallenge.core.storage import (
    private_s3_storage,
    protected_s3_storage,
)
from grandchallenge.core.templatetags.remove_whitespace import oxford_comma
from grandchallenge.core.utils.query import check_lock_acquired
from grandchallenge.core.validators import (
    ExtensionValidator,
    JSONValidator,
    MimeTypeValidator,
)
from grandchallenge.emails.emails import send_standard_email_batch
from grandchallenge.evaluation.tasks import (
    assign_evaluation_permissions,
    assign_submission_permissions,
    calculate_ranks,
    check_prerequisites_for_evaluation_execution,
    create_evaluation,
)
from grandchallenge.evaluation.templatetags.evaluation_extras import (
    get_jsonpath,
)
from grandchallenge.evaluation.utils import (
    Metric,
    StatusChoices,
    SubmissionCommentsChoices,
    SubmissionKindChoices,
    is_valid_metric_score,
)
from grandchallenge.forge.models import ForgePhase
from grandchallenge.hanging_protocols.models import HangingProtocolMixin
from grandchallenge.notifications.models import (
    Notification,
    NotificationTypeChoices,
)
from grandchallenge.profiles.models import EmailSubscriptionTypes
from grandchallenge.profiles.tasks import deactivate_user
from grandchallenge.subdomains.utils import reverse
from grandchallenge.uploads.models import UserUpload
from grandchallenge.utilization.models import (
    BatchJobUtilization,
    EvaluationUtilization,
)
from grandchallenge.verifications.models import VerificationUserSet

logger = logging.getLogger(__name__)

EXTRA_RESULT_COLUMNS_SCHEMA = {  # noqa: B916
    "definitions": {},
    "$schema": "http://json-schema.org/draft-06/schema#",
    "type": "array",
    "title": "The Extra Results Columns Schema",
    "items": {
        "$id": "#/items",
        "type": "object",
        "title": "The Items Schema",
        "required": ["title", "path", "order"],
        "additionalProperties": False,
        "properties": {
            "title": {
                "$id": "#/items/properties/title",
                "type": "string",
                "title": "The Title Schema",
                "default": "",
                "examples": ["Mean Dice"],
                "pattern": "^(.*)$",
            },
            "path": {
                "$id": "#/items/properties/path",
                "type": "string",
                "title": "The Path Schema",
                "default": "",
                "examples": ["aggregates.dice.mean"],
                "pattern": "^(.*)$",
            },
            "error_path": {
                "$id": "#/items/properties/error_path",
                "type": "string",
                "title": "The Error Path Schema",
                "default": "",
                "examples": ["aggregates.dice.std"],
                "pattern": "^(.*)$",
            },
            "order": {
                "$id": "#/items/properties/order",
                "type": "string",
                "enum": ["asc", "desc"],
                "title": "The Order Schema",
                "default": "",
                "examples": ["asc"],
                "pattern": "^(asc|desc)$",
            },
            "exclude_from_ranking": {
                "$id": "#/items/properties/exclude_from_ranking",
                "type": "boolean",
                "title": "The Exclude From Ranking Schema",
                "default": False,
            },
        },
    },
}


def get_archive_items_for_interfaces(*, algorithm_interfaces, archive_items):
    valid_archive_items_per_interface = {}
    for interface in algorithm_interfaces:
        inputs = interface.inputs.all()
        valid_archive_items_per_interface[interface] = (
            archive_items.annotate(
                input_count=Count("values", distinct=True),
                relevant_input_count=Count(
                    "values",
                    filter=Q(values__interface__in=inputs),
                    distinct=True,
                ),
            )
            .filter(input_count=len(inputs), relevant_input_count=len(inputs))
            .prefetch_related("values")
        )
    return valid_archive_items_per_interface


def filter_inference_tasks_by_valid_archive_items(
    *,
    inference_tasks,
    algorithm_interfaces,
    valid_archive_items_per_interface,
):
    """
    Groups inference tasks (Jobs or BatchJobTasks) by interface, keeping only
    those whose input set exactly matches one of the valid archive items'
    value sets for that interface.

    An "inference task" is one archive item's worth of algorithm work:
    a ``BatchJobTask`` in batch mode or otherwise a ``algorithms.Job``.
    We're dealing with Django model instances here, rather than the abstract
    executor representations of ``InferenceTask`` / ``InferenceTaskDefinition``.
    """
    tasks_per_interface = {}
    for interface in algorithm_interfaces:
        tasks_per_interface[interface] = []
        tasks_for_interface = inference_tasks.filter(
            algorithm_interface=interface,
            inputs__archive_items__in=valid_archive_items_per_interface[
                interface
            ],
        ).distinct()

        archive_item_value_sets = {
            frozenset(value.pk for value in item.values.all())
            for item in valid_archive_items_per_interface[interface]
        }

        for task in tasks_for_interface:
            if (
                frozenset(inpt.pk for inpt in task.inputs.all())
                in archive_item_value_sets
            ):
                tasks_per_interface[interface].append(task)

    return tasks_per_interface


def active_inference_jobs_count(*, algorithm_image=None):
    active_jobs = Job.objects.active()
    active_batch_jobs = BatchJob.objects.active()

    if algorithm_image is not None:
        active_jobs = active_jobs.filter(algorithm_image=algorithm_image)
        active_batch_jobs = active_batch_jobs.filter(
            algorithm_image=algorithm_image
        )

    return active_jobs.count() + active_batch_jobs.count()


class PhaseManager(models.Manager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .prefetch_related(
                # This should be a select_related, but I cannot find a way
                # to use a custom model manager with select_related
                models.Prefetch(
                    "challenge",
                    queryset=Challenge.objects.with_invoices_with_budget_authorization(),
                )
            )
        )


SUBMISSION_WINDOW_PARENT_VALIDATION_TEXT = (
    "The parent phase needs to open submissions before the current "
    "phase since submissions to this phase will only be possible "
    "after successful submission to the parent phase."
)


class Phase(FieldChangeMixin, HangingProtocolMixin, UUIDModel):
    # This must match the syntax used in jquery datatables
    # https://datatables.net/reference/option/order
    ASCENDING = "asc"
    DESCENDING = "desc"
    EVALUATION_SCORE_SORT_CHOICES = (
        (ASCENDING, "Ascending"),
        (DESCENDING, "Descending"),
    )

    OFF = "off"
    OPTIONAL = "opt"
    REQUIRED = "req"
    SUPPLEMENTARY_URL_CHOICES = SUPPLEMENTARY_FILE_CHOICES = (
        (OFF, "Off"),
        (OPTIONAL, "Optional"),
        (REQUIRED, "Required"),
    )

    ALL = "all"
    MOST_RECENT = "rec"
    BEST = "bst"
    RESULT_DISPLAY_CHOICES = (
        (ALL, "Display all results"),
        (MOST_RECENT, "Only display each users most recent result"),
        (BEST, "Only display each users best result"),
    )

    ABSOLUTE = "abs"
    MEAN = "avg"
    MEDIAN = "med"
    SCORING_CHOICES = (
        (ABSOLUTE, "Use the absolute value of the score column"),
        (
            MEAN,
            "Use the mean of the relative ranks of the score and extra result columns",
        ),
        (
            MEDIAN,
            "Use the median of the relative ranks of the score and extra result columns",
        ),
    )

    SubmissionCommentsChoices = SubmissionCommentsChoices
    SubmissionKindChoices = SubmissionKindChoices
    StatusChoices = StatusChoices

    challenge = models.ForeignKey(
        Challenge, on_delete=models.PROTECT, editable=False
    )
    archive = models.ForeignKey(
        Archive,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text=(
            "Which archive should be used as the source dataset for this "
            "phase?"
        ),
    )
    title = models.CharField(
        max_length=64,
        help_text="The title of this phase.",
    )
    slug = AutoSlugField(populate_from="title", max_length=64)
    score_title = models.CharField(
        max_length=64,
        blank=False,
        default="Score",
        help_text=(
            "The name that will be displayed for the scores column, for "
            "instance: Score (log-loss)"
        ),
    )
    score_jsonpath = models.CharField(
        max_length=255,
        blank=True,
        help_text=(
            "The jsonpath of the field in metrics.json that will be used "
            "for the overall scores on the results page. See "
            "http://goessner.net/articles/JsonPath/ for syntax. For example: "
            "dice.mean"
        ),
    )
    score_error_jsonpath = models.CharField(
        max_length=255,
        blank=True,
        help_text=(
            "The jsonpath for the field in metrics.json that contains the "
            "error of the score, eg: dice.std"
        ),
    )
    score_default_sort = models.CharField(
        max_length=4,
        choices=EVALUATION_SCORE_SORT_CHOICES,
        default=DESCENDING,
        help_text=(
            "The default sorting to use for the scores on the results page."
        ),
    )
    score_decimal_places = models.PositiveSmallIntegerField(
        blank=False,
        default=4,
        help_text=("The number of decimal places to display for the score"),
    )
    extra_results_columns = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "A JSON object that contains the extra columns from metrics.json "
            "that will be displayed on the results page. An example that will display "
            "accuracy score with error would look like this: "
            "[{"
            '"path": "accuracy.mean",'
            '"order": "asc",'
            '"title": "ASSD +/- std",'
            '"error_path": "accuracy.std",'
            '"exclude_from_ranking": true'
            "}]"
        ),
        validators=[JSONValidator(schema=EXTRA_RESULT_COLUMNS_SCHEMA)],
    )
    scoring_method_choice = models.CharField(
        max_length=3,
        choices=SCORING_CHOICES,
        default=ABSOLUTE,
        help_text=("How should the rank of each result be calculated?"),
    )
    result_display_choice = models.CharField(
        max_length=3,
        choices=RESULT_DISPLAY_CHOICES,
        default=ALL,
        help_text=("Which results should be displayed on the leaderboard?"),
    )
    submission_kind = models.PositiveSmallIntegerField(
        default=SubmissionKindChoices.CSV,
        choices=SubmissionKindChoices.choices,
        help_text=(
            "Should participants submit a .csv/.zip file of predictions, "
            "or an algorithm?"
        ),
    )
    submission_comments_choice = models.CharField(
        max_length=3,
        choices=SubmissionCommentsChoices.choices,
        default=SubmissionCommentsChoices.OFF,
        help_text=(
            "Show a comment field on the submission page so that users can "
            "add a comment to their submission. Off turns this feature off, "
            "Optional means that including a comment is optional for the "
            "user, Required means that the user must provide a comment."
        ),
    )
    submission_comments_label = models.CharField(
        max_length=32,
        blank=True,
        default="Comment",
        help_text=(
            "The label that will be used on the submission and results page "
            "for the comment. For example: Method Description."
        ),
    )
    submission_comments_help_text = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text=(
            "The help text to include on the submissions page to describe the "
            'comment. Eg: "A short description of your method.".'
        ),
    )
    display_submission_comments = models.BooleanField(
        default=False,
        help_text=(
            "If true, submission comments are shown on the results page."
        ),
    )
    supplementary_file_choice = models.CharField(
        max_length=3,
        choices=SUPPLEMENTARY_FILE_CHOICES,
        default=OFF,
        help_text=(
            "Show a supplementary file field on the submissions page so that "
            "users can upload an additional file along with their predictions "
            "file as part of their submission (eg, include a pdf description "
            "of their method). Off turns this feature off, Optional means "
            "that including the file is optional for the user, Required means "
            "that the user must upload a supplementary file."
        ),
    )
    supplementary_file_label = models.CharField(
        max_length=32,
        blank=True,
        default="Supplementary File",
        help_text=(
            "The label that will be used on the submission and results page "
            "for the supplementary file. For example: Algorithm Description."
        ),
    )
    supplementary_file_help_text = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text=(
            "The help text to include on the submissions page to describe the "
            'submissions file. Eg: "A PDF description of the method.".'
        ),
    )
    show_supplementary_file_link = models.BooleanField(
        default=False,
        help_text=(
            "Show a link to download the supplementary file on the results "
            "page."
        ),
    )
    supplementary_url_choice = models.CharField(
        max_length=3,
        choices=SUPPLEMENTARY_URL_CHOICES,
        default=OFF,
        help_text=(
            "Show a supplementary url field on the submission page so that "
            "users can submit a link to a publication that corresponds to "
            "their submission. Off turns this feature off, Optional means "
            "that including the url is optional for the user, Required means "
            "that the user must provide an url."
        ),
    )
    supplementary_url_label = models.CharField(
        max_length=32,
        blank=True,
        default="Publication",
        help_text=(
            "The label that will be used on the submission and results page "
            "for the supplementary url. For example: Publication."
        ),
    )
    supplementary_url_help_text = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text=(
            "The help text to include on the submissions page to describe the "
            'submissions url. Eg: "A link to your publication.".'
        ),
    )
    show_supplementary_url = models.BooleanField(
        default=False,
        help_text=("Show a link to the supplementary url on the results page"),
    )
    submissions_limit_per_user_per_period = models.PositiveIntegerField(
        default=0,
        help_text=(
            "The limit on the number of times that a user can make a "
            "submission over the submission limit period. "
            "Set this to 0 to close submissions for this phase."
        ),
    )
    submission_limit_period = models.PositiveSmallIntegerField(
        default=1,
        null=True,
        blank=True,
        help_text=(
            "The number of days to consider for the submission limit period. "
            "If this is set to 1, then the submission limit is applied "
            "over the previous day. If it is set to 365, then the submission "
            "limit is applied over the previous year. If the value is not "
            "set, then the limit is applied over all time."
        ),
        validators=[MinValueValidator(limit_value=1)],
    )
    submissions_open_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "If set, participants will not be able to make submissions to "
            "this phase before this time. Enter the date and time in your local "
            "timezone."
        ),
    )
    submissions_close_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "If set, participants will not be able to make submissions to "
            "this phase after this time. Enter the date and time in your local "
            "timezone."
        ),
    )
    submission_page_markdown = models.TextField(
        blank=True,
        help_text=(
            "Markdown to include on the submission page to provide "
            "more context to users making a submission to the phase."
        ),
    )
    auto_publish_new_results = models.BooleanField(
        default=True,
        help_text=(
            "If true, new results are automatically made public. If false, "
            "the challenge administrator must manually publish each new "
            "result."
        ),
    )
    auto_evaluate_new_submissions = models.BooleanField(
        default=True,
        help_text=(
            "If true, new submissions are automatically evaluated once their "
            "inputs have been validated. If false, the challenge "
            "administrator must manually accept each new submission before "
            "it is evaluated."
        ),
    )
    display_all_metrics = models.BooleanField(
        default=True,
        help_text=(
            "If True, the entire contents of metrics.json is available "
            "on the results detail page and over the API. "
            "If False, only the metrics used for ranking are available "
            "on the results detail page and over the API. "
            "Challenge administrators can always access the full "
            "metrics.json over the API."
        ),
    )
    algorithm_interfaces = models.ManyToManyField(
        to=AlgorithmInterface,
        through="evaluation.PhaseAlgorithmInterface",
        blank=True,
        help_text="The interfaces that an algorithm for this phase must implement.",
    )
    additional_evaluation_inputs = models.ManyToManyField(
        to=ComponentInterface,
        through="evaluation.PhaseAdditionalEvaluationInput",
        related_name="additional_eval_inputs",
        blank=True,
    )
    evaluation_outputs = models.ManyToManyField(
        to=ComponentInterface,
        related_name="eval_outputs",
        through="evaluation.PhaseEvaluationOutput",
    )
    algorithm_selectable_gpu_type_choices = models.JSONField(
        default=get_default_gpu_type_choices,
        help_text=(
            "The GPU type choices that participants will be able to select for their "
            "algorithm inference jobs. The setting on the algorithm will be "
            "validated against this on submission. Options are "
            f"{GPUTypeChoices.values}.".replace("'", '"')
        ),
        validators=[JSONValidator(schema=SELECTABLE_GPU_TYPES_SCHEMA)],
    )
    algorithm_maximum_settable_memory_gb = models.PositiveSmallIntegerField(
        default=settings.ALGORITHMS_MAX_MEMORY_GB,
        help_text=(
            "Maximum amount of main memory (DRAM) that participants will be allowed to "
            "assign to algorithm inference jobs for submission. The setting on the "
            "algorithm will be validated against this on submission."
        ),
    )
    algorithm_time_limit = models.PositiveIntegerField(
        default=20 * 60,
        help_text="Time limit for inference jobs in seconds",
        validators=[
            MinValueValidator(
                limit_value=settings.COMPONENTS_MINIMUM_JOB_DURATION
            ),
            MaxValueValidator(
                limit_value=settings.COMPONENTS_MAXIMUM_JOB_DURATION
            ),
        ],
    )
    give_algorithm_editors_job_view_permissions = models.BooleanField(
        default=False,
        help_text=(
            "If set to True algorithm editors (i.e. challenge participants) "
            "will automatically be given view permissions to the algorithm "
            "jobs and their logs associated with this phase. "
            "This saves challenge administrators from having to "
            "manually share the logs for each failed submission. "
            "<b>Setting this to True will essentially make the data in "
            "the linked archive accessible to the participants. "
            "Only set this to True for debugging phases, where "
            "participants can check that their algorithms are working.</b> "
            "Algorithm editors will only be able to access their own "
            "logs and predictions, not the logs and predictions from "
            "other users. "
        ),
    )
    use_batch_mode = models.BooleanField(
        default=False,
        help_text=(
            "If set to True, algorithm inference for this phase will run in "
            "batch mode, where a single job processes multiple archive items. "
            "This can only be enabled for closed log phases."
        ),
    )
    evaluation_time_limit = models.PositiveIntegerField(
        default=60 * 60,
        help_text="Time limit for evaluation jobs in seconds",
        validators=[
            MinValueValidator(
                limit_value=settings.COMPONENTS_MINIMUM_JOB_DURATION
            ),
            MaxValueValidator(
                limit_value=settings.COMPONENTS_MAXIMUM_JOB_DURATION
            ),
        ],
    )
    evaluation_selectable_gpu_type_choices = models.JSONField(
        default=get_default_gpu_type_choices,
        help_text=(
            "The GPU type choices that challenge admins will be able to set for the "
            f"evaluation method. Options are {GPUTypeChoices.values}.".replace(
                "'", '"'
            )
        ),
        validators=[JSONValidator(schema=SELECTABLE_GPU_TYPES_SCHEMA)],
    )
    evaluation_requires_gpu_type = models.CharField(
        max_length=4,
        blank=True,
        default=GPUTypeChoices.NO_GPU,
        choices=GPUTypeChoices.choices,
        help_text=(
            "What GPU to attach to this phases evaluations. "
            "Note that the GPU attached to any algorithm inference jobs "
            "is determined by the submitted algorithm."
        ),
    )
    evaluation_maximum_settable_memory_gb = models.PositiveSmallIntegerField(
        default=settings.ALGORITHMS_MAX_MEMORY_GB,
        help_text=(
            "Maximum amount of main memory (DRAM) that challenge admins will be able to "
            "assign for the evaluation method."
        ),
    )
    evaluation_requires_memory_gb = models.PositiveSmallIntegerField(
        default=8,
        help_text=(
            "How much main memory (DRAM) to assign to this phases evaluations. "
            "Note that the memory assigned to any algorithm inference jobs "
            "is determined by the submitted algorithm."
        ),
    )
    public = models.BooleanField(
        default=True,
        help_text=(
            "Uncheck this box to hide this phase's submission page and "
            "leaderboard from participants. Participants will then no longer "
            "have access to their previous submissions and evaluations from this "
            "phase if they exist, and they will no longer see the "
            "respective submit and leaderboard tabs for this phase. "
            "For you as admin these tabs remain visible. "
            "Note that hiding a phase is only possible if submissions for "
            "this phase are closed for participants."
        ),
    )
    workstation = models.ForeignKey(
        "workstations.Workstation",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    workstation_config = models.ForeignKey(
        "workstation_configs.WorkstationConfig",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    optional_hanging_protocols = models.ManyToManyField(
        "hanging_protocols.HangingProtocol",
        through="OptionalHangingProtocolPhase",
        related_name="optional_for_phase",
        blank=True,
        help_text="Optional alternative hanging protocols for this phase",
    )

    average_algorithm_job_duration = models.DurationField(
        editable=False,
        null=True,
        help_text="The average duration of successful algorithm jobs for this phase",
    )
    average_batch_job_duration = models.DurationField(
        editable=False,
        null=True,
        help_text="The average duration of successful batch jobs for this phase",
    )
    compute_cost_euro_millicents = models.PositiveBigIntegerField(
        # We store euro here as the costs were incurred at a time when
        # the exchange rate may have been different
        editable=False,
        default=0,
        help_text="The total compute cost for this phase in Euro Cents, including Tax",
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="children",
        null=True,
        blank=True,
        help_text=(
            "Is this phase dependent on another phase? If selected, submissions "
            "to the current phase will only be possible after a successful "
            "submission has been made to the parent phase. "
            "<b>Bear in mind that if you require a successful submission to a "
            "sanity check phase in order to submit to a final test phase, "
            "it could prevent people from submitting to the test phase on deadline "
            "day if the sanity check submission takes a long time to execute. </b>"
        ),
    )
    external_evaluation = models.BooleanField(
        default=False,
        help_text=(
            "Are submissions to this phase evaluated externally? "
            "If so, it is the responsibility of the external service to "
            "claim and evaluate new submissions, download the submitted "
            "algorithm models and images and return the results."
        ),
    )

    objects = PhaseManager()

    class Meta:
        unique_together = (("challenge", "title"), ("challenge", "slug"))
        ordering = ("challenge", "submissions_open_at", "created")
        permissions = (
            ("create_phase_submission", "Create Phase Submission"),
            ("configure_algorithm_phase", "Configure Algorithm Phase"),
        )
        constraints = [
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_submission_comments_choice_valid",
                condition=models.Q(
                    submission_comments_choice__in=SubmissionCommentsChoices.values
                ),
            ),
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_batch_mode_only_for_closed_logs",
                condition=models.Q(use_batch_mode=False)
                | models.Q(give_algorithm_editors_job_view_permissions=False),
                violation_error_message=(
                    "Batch mode can only be enabled for closed log phases."
                ),
            ),
        ]

    def __str__(self):
        return f"{self.title} Evaluation for {self.challenge.short_name}"

    def save(self, *args, skip_calculate_ranks=False, **kwargs):
        adding = self._state.adding

        super().save(*args, **kwargs)

        if adding:
            self.set_default_interfaces()
            self.assign_permissions()
            for admin in self.challenge.get_admins():
                if not is_following(admin, self):
                    follow(
                        user=admin,
                        obj=self,
                        actor_only=False,
                        send_action=False,
                    )

        if self.has_changed("public"):
            self.assign_permissions()
            assign_evaluation_permissions.execute_on_commit(
                phase_pks=[self.pk]
            )
            assign_submission_permissions.execute_on_commit(phase_pk=self.pk)

        if (
            self.give_algorithm_editors_job_view_permissions
            and self.has_changed("give_algorithm_editors_job_view_permissions")
        ):
            self.send_give_algorithm_editors_job_view_permissions_changed_email()

        if not skip_calculate_ranks:
            calculate_ranks.execute_on_commit(phase_pk=self.pk)

    def clean(self):
        super().clean()
        self._clean_submission_kind()
        self._clean_algorithm_submission_settings()
        self._clean_submission_limits()
        self._clean_parent_phase()
        self._clean_external_evaluation()
        self._clean_evaluation_requirements()
        self._clean_batch_mode()

    def _clean_batch_mode(self):
        if (
            self.use_batch_mode
            and self.give_algorithm_editors_job_view_permissions
        ):
            raise ValidationError(
                "Batch mode can only be enabled for closed log phases."
            )

        maximum_algorithm_time_limit = (
            settings.EVALUATION_MAXIMUM_BATCH_JOB_DURATION
            - settings.COMPONENTS_JOB_SETUP_DURATION
        )
        if (
            self.use_batch_mode
            and self.algorithm_time_limit > maximum_algorithm_time_limit
        ):
            raise ValidationError(
                "Batch mode can only be enabled when the algorithm job time "
                f"limit is at most {maximum_algorithm_time_limit} seconds."
            )

    def _clean_submission_kind(self):
        if self.has_changed("submission_kind"):
            if self.submission_set.exists():
                raise ValidationError(
                    "Cannot change submission kind of Phase with existing submissions"
                )

    def _clean_algorithm_submission_settings(self):
        if self.submission_kind == SubmissionKindChoices.ALGORITHM:
            if (
                self.submissions_limit_per_user_per_period > 0
                and not self.external_evaluation
                and (not self.archive or not self.algorithm_interfaces)
            ):
                raise ValidationError(
                    format_html(
                        (
                            "To change the submission limit to above 0, you need to first link an archive containing the secret "
                            "test data to this phase and define the interfaces (input-output combinations) that the submitted algorithms need to "
                            "read/write. To configure these settings, please get in touch with {support_email}."
                        ),
                        support_email=settings.SUPPORT_EMAIL,
                    )
                )
        if (
            self.give_algorithm_editors_job_view_permissions
            and not self.submission_kind
            == self.SubmissionKindChoices.ALGORITHM
        ):
            raise ValidationError(
                "Give Algorithm Editors Job View Permissions can only be enabled for Algorithm type phases"
            )

    def _clean_submission_limits(self):
        if (
            self.submissions_limit_per_user_per_period > 0
            and not self.active_image
            and not self.external_evaluation
        ):
            raise ValidationError(
                "You need to first add a valid method for this phase before you "
                "can change the submission limit to above 0."
            )

        if (
            self.submissions_open_at
            and self.submissions_close_at
            and self.submissions_close_at < self.submissions_open_at
        ):
            raise ValidationError(
                "The submissions close date needs to be after "
                "the submissions open date."
            )

        if not self.public and self.open_for_submissions:
            raise ValidationError(
                "A phase can only be hidden if it is closed for submissions. "
                "To close submissions for this phase, either set "
                "submissions_limit_per_user_per_period to 0, or set appropriate phase start / end dates."
            )

        if (
            self.submissions_open_at
            and self.parent
            and self.parent.submissions_open_at
            and self.submissions_open_at < self.parent.submissions_open_at
        ):
            raise ValidationError(SUBMISSION_WINDOW_PARENT_VALIDATION_TEXT)

    def _clean_external_evaluation(self):
        if self.external_evaluation:
            if self.method_set.exists():
                raise ValidationError(
                    "Phases that have an evaluation method cannot be turned "
                    "into external evaluation phases. Remove the method and "
                    "try again."
                )
            if not self.submission_kind == SubmissionKindChoices.ALGORITHM:
                raise ValidationError(
                    "External evaluation is only possible for algorithm submission phases."
                )
            if not self.parent:
                raise ValidationError(
                    "An external evaluation phase must have a parent phase."
                )

    def _clean_evaluation_requirements(self):
        if (
            self.evaluation_requires_gpu_type
            not in self.evaluation_selectable_gpu_type_choices
        ):
            raise ValidationError(
                f"{self.evaluation_requires_gpu_type!r} is not a valid choice "
                f"for Evaluation requires gpu type. Either change the choice or "
                f"add it to the list of selectable gpu types."
            )
        if (
            self.evaluation_requires_memory_gb
            > self.evaluation_maximum_settable_memory_gb
        ):
            raise ValidationError(
                f"Ensure the value for Evaluation requires memory gb (currently "
                f"{self.evaluation_requires_memory_gb}) is less than or equal "
                f"to the maximum settable (currently "
                f"{self.evaluation_maximum_settable_memory_gb})."
            )

    @property
    def scoring_method(self):
        if self.scoring_method_choice == self.ABSOLUTE:

            def scoring_method(x):
                return list(x)[0]

        elif self.scoring_method_choice == self.MEAN:
            scoring_method = mean
        elif self.scoring_method_choice == self.MEDIAN:
            scoring_method = median
        else:
            raise NotImplementedError

        return scoring_method

    @property
    def algorithm_interfaces_locked(self):
        if self.parent or self.children.exists():
            return True
        else:
            return False

    @property
    def algorithm_interfaces_locked_message(self):
        return "Disabled because this phase is a parent or has a parent phase."

    @cached_property
    def valid_metrics(self):
        return (
            Metric(
                path=self.score_jsonpath,
                reverse=(self.score_default_sort == self.DESCENDING),
            ),
            *[
                Metric(
                    path=col["path"], reverse=col["order"] == self.DESCENDING
                )
                for col in self.extra_results_columns
                if not col.get("exclude_from_ranking", False)
            ],
        )

    @property
    def read_only_fields_for_dependent_phases(self):
        return ["submission_kind"]

    def _clean_parent_phase(self):
        if self.parent:
            if self.parent not in self.parent_phase_choices:
                raise ValidationError(
                    f"This phase cannot be selected as parent phase for the current "
                    f"phase. The parent phase needs to match the current phase in "
                    f"all of the following settings: algorithm interfaces, "
                    f"{oxford_comma(self.read_only_fields_for_dependent_phases)}. "
                    f"The parent phase cannot have the current phase or any of "
                    f"the current phase's children set as its parent."
                )

            if self.parent.valid_archive_item_count < 1:
                raise ValidationError(
                    "The parent phase needs to have at least 1 valid archive item."
                )

            if (
                self.submissions_open_at
                and self.parent.submissions_open_at
                and self.submissions_open_at < self.parent.submissions_open_at
            ):
                raise ValidationError(SUBMISSION_WINDOW_PARENT_VALIDATION_TEXT)

    def set_default_interfaces(self):
        self.evaluation_outputs.set(
            [ComponentInterface.objects.get(slug="metrics-json-file")]
        )

    @cached_property
    def linked_component_interfaces(self):
        return (
            ComponentInterface.objects.filter(
                Q(inputs__in=self.algorithm_interfaces.all())
                | Q(outputs__in=self.algorithm_interfaces.all())
            )
            .distinct()
            .order_by("pk")
        )

    def assign_permissions(self):
        assign_perm("view_phase", self.challenge.admins_group, self)
        assign_perm("change_phase", self.challenge.admins_group, self)
        assign_perm(
            "create_phase_submission", self.challenge.admins_group, self
        )

        if self.public:
            assign_perm(
                "create_phase_submission",
                self.challenge.participants_group,
                self,
            )
        else:
            remove_perm(
                "create_phase_submission",
                self.challenge.participants_group,
                self,
            )

    def get_absolute_url(self):
        return reverse(
            "pages:home",
            kwargs={"challenge_short_name": self.challenge.short_name},
        )

    def get_algorithm_selectable_gpu_type_choices_display(self):
        return oxford_comma(
            GPUTypeChoices(c).label
            for c in self.algorithm_selectable_gpu_type_choices
        )

    @property
    def submission_limit_period_timedelta(self):
        return timedelta(days=self.submission_limit_period)

    def get_next_submission(self, *, user):
        """
        Determines the number of submissions left for the user,
        and when they can next submit.
        """
        now = timezone.now()

        if not self.open_for_submissions:
            remaining_submissions = 0
            next_sub_at = None

        else:
            filter_kwargs = {"creator": user}

            if self.submission_limit_period is not None:
                filter_kwargs.update(
                    {
                        "created__gte": now
                        - self.submission_limit_period_timedelta
                    }
                )

            evals_in_period = (
                self.submission_set.filter(**filter_kwargs)
                .exclude(evaluation__status=Evaluation.FAILURE)
                .exclude(
                    status__in=SubmissionStatusChoices.get_choices_excluded_for_count()
                )
                .distinct()
                .order_by("-created")
            )

            remaining_submissions = max(
                0,
                self.submissions_limit_per_user_per_period
                - evals_in_period.count(),
            )

            if remaining_submissions:
                next_sub_at = now
            elif (
                self.submissions_limit_per_user_per_period == 0
                or self.submission_limit_period is None
            ):
                # User is never going to be able to submit again
                next_sub_at = None
            else:
                next_sub_at = (
                    evals_in_period[
                        self.submissions_limit_per_user_per_period - 1
                    ].created
                    + self.submission_limit_period_timedelta
                )

        return {
            "remaining_submissions": remaining_submissions,
            "next_submission_at": next_sub_at,
        }

    def has_active_evaluations(self, *, users):
        return (
            Evaluation.objects.active()
            .filter(
                submission__phase=self,
                submission__creator__in=users,
            )
            .exists()
        )

    def handle_submission_limit_avoidance(self, *, user):
        deactivate_user.execute_on_commit(user_pk=user.pk)

        mail_managers(
            subject="Suspected submission limit avoidance",
            message=format_html(
                (
                    "User '{username}' suspected of avoiding submission limits "
                    "for '{phase}' and was deactivated.\n\nSee:\n{vus_links}"
                ),
                username=user.username,
                phase=self,
                vus_links="\n".join(
                    vus.get_absolute_url()
                    for vus in VerificationUserSet.objects.filter(users=user)
                ),
            ),
        )

    @property
    def submission_period_is_open_now(self):
        now = timezone.now()
        upper_bound = self.submissions_close_at or now + timedelta(days=1)
        lower_bound = self.submissions_open_at or now - timedelta(days=1)
        return lower_bound < now < upper_bound

    @property
    def open_for_submissions(self):
        return (
            self.public
            and self.submission_period_is_open_now
            and self.submissions_limit_per_user_per_period > 0
            and self.challenge.available_capacity_reservation_euro_millicents
            > 0
        )

    @property
    def status(self):
        now = timezone.now()
        if self.open_for_submissions:
            return StatusChoices.OPEN
        else:
            if self.submissions_open_at and now < self.submissions_open_at:
                return StatusChoices.OPENING_SOON
            elif self.submissions_close_at and now > self.submissions_close_at:
                return StatusChoices.COMPLETED
            else:
                return StatusChoices.CLOSED

    @property
    def submission_status_string(self):
        if self.status == StatusChoices.OPEN and self.submissions_close_at:
            return (
                f"Accepting submissions for {self.title} until "
                f'{localtime(self.submissions_close_at).strftime("%b %d %Y at %H:%M")}'
            )
        elif (
            self.status == StatusChoices.OPEN and not self.submissions_close_at
        ):
            return f"Accepting submissions for {self.title}"
        elif self.status == StatusChoices.OPENING_SOON:
            return (
                f"Opening submissions for {self.title} on "
                f'{localtime(self.submissions_open_at).strftime("%b %d %Y at %H:%M")}'
            )
        elif self.status == StatusChoices.COMPLETED:
            return f"{self.title} completed"
        elif self.status == StatusChoices.CLOSED:
            return "Not accepting submissions"
        else:
            raise NotImplementedError(f"{self.status} not implemented")

    @cached_property
    def active_image(self):
        """
        Returns
        -------
            The desired image version for this phase or None
        """
        try:
            return (
                self.method_set.executable_images()
                .filter(is_desired_version=True)
                .get()
            )
        except ObjectDoesNotExist:
            return None

    @cached_property
    def active_ground_truth(self):
        """
        Returns
        -------
            The desired ground truth version for this phase or None
        """
        try:
            return self.ground_truths.filter(is_desired_version=True).get()
        except ObjectDoesNotExist:
            return None

    @property
    def ground_truth_upload_in_progress(self):
        return self.ground_truths.filter(
            import_status__in=(ImportStatusChoices.INITIALIZED,)
        ).exists()

    @cached_property
    def valid_archive_items_per_interface(self):
        """
        Returns the archive items that are valid for
        each interface configured for this phase
        """
        if self.archive and self.algorithm_interfaces:
            return get_archive_items_for_interfaces(
                algorithm_interfaces=self.algorithm_interfaces.prefetch_related(
                    "inputs"
                ),
                archive_items=self.archive.items.prefetch_related(
                    "values__interface"
                ),
            )
        else:
            return {}

    @cached_property
    def valid_archive_item_count_per_interface(self):
        return {
            interface: valid_archive_items.count()
            for interface, valid_archive_items in self.valid_archive_items_per_interface.items()
        }

    @cached_property
    def valid_archive_item_count(self):
        return sum(self.valid_archive_item_count_per_interface.values())

    @property
    def archive_items_per_job(self):
        if self.use_batch_mode:
            max_inference_duration = (
                settings.EVALUATION_MAXIMUM_BATCH_JOB_DURATION
                - settings.COMPONENTS_JOB_SETUP_DURATION
            )
            return max(max_inference_duration // self.algorithm_time_limit, 1)
        else:
            return 1

    @cached_property
    def inference_job_count_per_interface(self):
        chunk_size = self.archive_items_per_job
        return {
            interface: ceil(count / chunk_size)
            for interface, count in (
                self.valid_archive_item_count_per_interface.items()
            )
        }

    @cached_property
    def inference_job_count(self):
        return sum(self.inference_job_count_per_interface.values())

    def send_give_algorithm_editors_job_view_permissions_changed_email(self):
        message = format_html(
            (
                "You are being emailed as you are an admin of '{challenge}' "
                "and an important setting has been changed.\n\n"
                "The 'Give Algorithm Editors Job View Permissions' setting has "
                "been enabled for [{phase}]({phase_settings_url}).\n\n"
                "This means that editors of each algorithm submitted to this "
                "phase (i.e. the challenge participants) will automatically be "
                "given view permissions to their algorithm jobs and their logs.\n\n"
                "WARNING: This means that data in the linked archive is now "
                "accessible to the participants!\n\n"
                "You can update this setting in the [Phase Settings]({phase_settings_url})."
            ),
            challenge=self.challenge,
            phase=self.title,
            phase_settings_url=reverse(
                "evaluation:phase-update",
                kwargs={
                    "challenge_short_name": self.challenge.short_name,
                    "slug": self.slug,
                },
            ),
        )
        site = Site.objects.get_current()
        send_standard_email_batch(
            site=site,
            subject="WARNING: Permissions granted to Challenge Participants",
            markdown_message=message,
            recipients=self.challenge.admins_group.user_set.select_related(
                "user_profile"
            ).all(),
            subscription_type=EmailSubscriptionTypes.SYSTEM,
        )

    @cached_property
    def descendants(self):
        descendants = []
        children = self.children.all()
        for child in children:
            descendants.append(child)
            descendants.extend(child.descendants)
        return descendants

    @cached_property
    def parent_phase_choices(self):
        extra_filters = {}
        extra_annotations = {}
        if self.submission_kind == SubmissionKindChoices.ALGORITHM:
            algorithm_interfaces = self.algorithm_interfaces.all()
            extra_annotations = {
                "total_interface_count": Count(
                    "algorithm_interfaces", distinct=True
                ),
                "relevant_interface_count": Count(
                    "algorithm_interfaces",
                    filter=Q(algorithm_interfaces__in=algorithm_interfaces),
                    distinct=True,
                ),
            }
            extra_filters = {
                "total_interface_count": len(algorithm_interfaces),
                "relevant_interface_count": len(algorithm_interfaces),
            }
        return (
            Phase.objects.annotate(**extra_annotations)
            .filter(
                challenge=self.challenge,
                submission_kind=self.submission_kind,
                **extra_filters,
            )
            .exclude(
                pk=self.pk,
            )
            .exclude(
                parent__in=[self, *self.descendants],
            )
        )

    @property
    def algorithm_interface_manager(self):
        return self.algorithm_interfaces

    @property
    def algorithm_interface_through_model_manager(self):
        return PhaseAlgorithmInterface.objects.filter(phase=self)

    @property
    def additional_inputs_field(self):
        return self.additional_evaluation_inputs

    @property
    def additional_outputs_field(self):
        return self.evaluation_outputs

    @property
    def algorithm_interface_create_url(self):
        return reverse(
            "evaluation:interface-create",
            kwargs={"challenge_short_name": self.challenge, "slug": self.slug},
        )

    @property
    def algorithm_interface_delete_viewname(self):
        return "evaluation:interface-delete"

    @property
    def algorithm_interface_list_url(self):
        return reverse(
            "evaluation:interface-list",
            kwargs={"challenge_short_name": self.challenge, "slug": self.slug},
        )

    @cached_property
    def forge_model(self):
        if (
            not self.archive
            or not self.submission_kind == SubmissionKindChoices.ALGORITHM
        ):
            raise NotImplementedError

        return ForgePhase(
            challenge=self.challenge.forge_model,
            slug=self.slug,
            archive=self.archive.forge_model,
            algorithm_interfaces=[
                interface.forge_model
                for interface in self.algorithm_interfaces.all()
            ],
            evaluation_additional_inputs=[
                socket.forge_model
                for socket in self.additional_evaluation_inputs.all()
            ],
            evaluation_additional_outputs=[
                socket.forge_model
                for socket in self.evaluation_outputs.exclude(
                    slug="metrics-json-file"
                )
            ],
        )


class CheckForOverlappingSocketsMixin:
    def clean(self):
        super().clean()

        if self.phase.submission_kind == SubmissionKindChoices.ALGORITHM:
            algorithm_socket_slugs = set(
                self.phase.algorithm_interfaces.values_list(
                    "inputs__slug", flat=True
                )
            ) | set(
                self.phase.algorithm_interfaces.values_list(
                    "outputs__slug", flat=True
                )
            )

            if self.socket.slug in algorithm_socket_slugs:
                raise ValidationError(
                    f"{self.socket.slug} cannot be defined as evaluation "
                    f"inputs or outputs because it is already defined as "
                    f"algorithm input or output for this phase"
                )


class PhaseAdditionalEvaluationInput(
    CheckForOverlappingSocketsMixin, models.Model
):
    socket = models.ForeignKey(ComponentInterface, on_delete=models.CASCADE)
    phase = models.ForeignKey(Phase, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["phase", "socket"],
                name="unique_phase_input_combination",
            ),
        ]

    def clean(self):
        super().clean()

        from grandchallenge.components.models import RESERVED_SOCKET_SLUGS

        if self.socket.slug in RESERVED_SOCKET_SLUGS:
            raise ValidationError(
                f'Evaluation inputs cannot be of the following types: {", ".join(RESERVED_SOCKET_SLUGS)}'
            )


class PhaseEvaluationOutput(CheckForOverlappingSocketsMixin, models.Model):
    socket = models.ForeignKey(ComponentInterface, on_delete=models.CASCADE)
    phase = models.ForeignKey(Phase, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["phase", "socket"],
                name="unique_phase_output_combination",
            ),
        ]


class PhaseUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(Phase, on_delete=models.CASCADE)


class PhaseGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset(
        {"create_phase_submission", "view_phase", "change_phase"}
    )

    content_object = models.ForeignKey(Phase, on_delete=models.CASCADE)


class PhaseAlgorithmInterface(models.Model):
    phase = models.ForeignKey(Phase, on_delete=models.CASCADE)
    interface = models.ForeignKey(AlgorithmInterface, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["phase", "interface"],
                name="unique_phase_interface_combination",
            ),
        ]


class Method(UUIDModel, ComponentImage):
    """Store the methods for performing an evaluation."""

    phase = models.ForeignKey(Phase, on_delete=models.PROTECT, null=True)

    class Meta(UUIDModel.Meta, ComponentImage.Meta):
        pass

    def save(self, *args, **kwargs):
        adding = self._state.adding

        super().save(*args, **kwargs)

        if adding:
            self.assign_permissions()

    def clean(self):
        cleaned_data = super().clean()
        if self.phase.external_evaluation:
            raise ValidationError(
                "You cannot add a method to an external evaluation."
            )
        return cleaned_data

    def assign_permissions(self):
        assign_perm("view_method", self.phase.challenge.admins_group, self)
        assign_perm("change_method", self.phase.challenge.admins_group, self)

    def get_absolute_url(self):
        return reverse(
            "evaluation:method-detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @property
    def import_status_url(self) -> str:
        return reverse(
            "evaluation:method-import-status-detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    def get_peer_images(self):
        return Method.objects.filter(phase=self.phase)


class MethodUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(Method, on_delete=models.CASCADE)


class MethodGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset({"view_method", "change_method"})

    content_object = models.ForeignKey(Method, on_delete=models.CASCADE)


def submission_file_path(instance, filename):
    # Must match the protected serving url
    return (
        f"{settings.EVALUATION_FILES_SUBDIRECTORY}/"
        f"{instance.phase.challenge.pk}/"
        f"submissions/"
        f"{instance.creator.pk}/"
        f"{instance.pk}/"
        f"{get_valid_filename(filename)}"
    )


def submission_supplementary_file_path(instance, filename):
    # Must match the protected serving url
    return (
        f"{settings.EVALUATION_SUPPLEMENTARY_FILES_SUBDIRECTORY}/"
        f"{instance.phase.challenge.pk}/"
        f"{instance.pk}/"
        f"{get_valid_filename(filename)}"
    )


class SubmissionStatusChoices(models.TextChoices):
    VALIDATING_INPUTS = "VALIDATING_INPUTS", "Validating inputs"
    FAILED = "FAILED", "Failed"
    PENDING_REVIEW = "PENDING_REVIEW", "Pending review"
    ACCEPTED = "ACCEPTED", "Accepted"
    REJECTED = "REJECTED", "Rejected"
    CANCELLED = "CANCELLED", "Cancelled"

    @classmethod
    def get_choices_excluded_for_count(cls):
        return {
            cls.FAILED,
            cls.REJECTED,
            cls.CANCELLED,
        }

    @classmethod
    def get_pending_choices(cls):
        return {
            cls.VALIDATING_INPUTS,
            cls.PENDING_REVIEW,
        }


class SubmissionManager(models.QuerySet):
    def pending(self):
        return self.filter(
            status__in=SubmissionStatusChoices.get_pending_choices()
        )


class Submission(CIVForObjectMixin, FieldChangeMixin, UUIDModel):
    """Store files for evaluation."""

    StatusChoices = SubmissionStatusChoices

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    phase = models.ForeignKey(Phase, on_delete=models.PROTECT)
    algorithm_image = models.ForeignKey(
        AlgorithmImage, null=True, on_delete=models.PROTECT
    )
    algorithm_model = models.ForeignKey(
        AlgorithmModel, null=True, blank=True, on_delete=models.PROTECT
    )
    algorithm_requires_gpu_type = models.CharField(
        editable=False,
        max_length=4,
        choices=GPUTypeChoices.choices,
        help_text="What GPU, if any, is required by the algorithm jobs?",
    )
    algorithm_requires_memory_gb = models.PositiveSmallIntegerField(
        editable=False,
        help_text="How much main memory (DRAM) is required by the algorithm jobs?",
    )

    user_upload = models.ForeignKey(
        UserUpload, blank=True, null=True, on_delete=models.SET_NULL
    )
    predictions_file = models.FileField(
        upload_to=submission_file_path,
        validators=[
            MimeTypeValidator(
                allowed_types=(
                    "application/zip",
                    "text/plain",
                    "application/json",
                )
            ),
            ExtensionValidator(
                allowed_extensions=(
                    ".zip",
                    ".csv",
                    ".json",
                )
            ),
        ],
        storage=protected_s3_storage,
        blank=True,
        max_length=255,
    )
    supplementary_file = models.FileField(
        upload_to=submission_supplementary_file_path,
        storage=protected_s3_storage,
        validators=[
            MimeTypeValidator(allowed_types=("text/plain", "application/pdf"))
        ],
        blank=True,
        max_length=255,
    )
    comment = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text=(
            "You can add a comment here to help you keep track of your "
            "submissions."
        ),
    )
    supplementary_url = models.URLField(
        blank=True, help_text="A URL associated with this submission."
    )
    status = models.CharField(
        max_length=17,
        choices=SubmissionStatusChoices,
        default=SubmissionStatusChoices.VALIDATING_INPUTS,
    )
    status_message = models.TextField(blank=True, default="")
    additional_inputs = models.ManyToManyField(
        to=ComponentInterfaceValue,
        related_name="%(app_label)s_%(class)ss_as_additional_input",
    )

    objects = SubmissionManager.as_manager()

    class Meta:
        unique_together = (
            (
                "phase",
                "predictions_file",
                "algorithm_image",
                "algorithm_model",
            ),
        )
        indexes = [
            models.Index(fields=["created"]),
            models.Index(fields=["status", "created"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=SubmissionStatusChoices.values),
                name="submission_status_valid",
            ),
        ]
        permissions = [
            ("review_submission", "Can accept or reject submission"),
            ("cancel_submission", "Can cancel submission"),
        ]

    @cached_property
    def is_evaluated_with_active_image_and_ground_truth(self):
        active_image = self.phase.active_image
        active_ground_truth = self.phase.active_ground_truth
        if active_image:
            return Evaluation.objects.filter(
                submission=self,
                method=active_image,
                ground_truth=active_ground_truth,
            ).exists()
        else:
            # No active image, so nothing to do to evaluate with it
            return True

    @property
    def is_illegal_review_transition(self):
        return (
            self.has_changed("status")
            and self.status
            in {
                SubmissionStatusChoices.ACCEPTED,
                SubmissionStatusChoices.CANCELLED,
                SubmissionStatusChoices.REJECTED,
            }
            and self.initial_value("status")
            != SubmissionStatusChoices.PENDING_REVIEW
        )

    def save(self, *args, **kwargs):
        adding = self._state.adding

        if not adding:
            for field in (
                "algorithm_requires_gpu_type",
                "algorithm_requires_memory_gb",
            ):
                if self.has_changed(field):
                    raise ValueError(f"{field} cannot be changed")

            if self.is_illegal_review_transition:
                raise ValueError(
                    "Submission can only be accepted, rejected or cancelled "
                    "from pending review."
                )

        if (
            self.has_changed("status")
            and self.status == SubmissionStatusChoices.PENDING_REVIEW
            and self.phase.auto_evaluate_new_submissions
        ):
            self.status = SubmissionStatusChoices.ACCEPTED

        super().save(*args, **kwargs)

        if adding:
            self.assign_permissions()
            if not is_following(self.creator, self.phase):
                follow(
                    user=self.creator,
                    obj=self.phase,
                    actor_only=False,
                    send_action=False,
                )

        if self.has_changed("status"):
            self.send_notification()

            if self.status == SubmissionStatusChoices.ACCEPTED:
                create_evaluation.execute_on_commit(submission_pk=self.pk)

    @property
    def is_editable(self):
        return self.status == SubmissionStatusChoices.VALIDATING_INPUTS

    @property
    def animate(self):
        return self.status == SubmissionStatusChoices.VALIDATING_INPUTS

    @property
    def status_context(self):
        if self.status == SubmissionStatusChoices.ACCEPTED:
            return "success"
        elif self.status in {
            SubmissionStatusChoices.FAILED,
            SubmissionStatusChoices.REJECTED,
        }:
            return "danger"
        elif self.status in {
            SubmissionStatusChoices.PENDING_REVIEW,
            SubmissionStatusChoices.VALIDATING_INPUTS,
        }:
            return "info"
        elif self.status == SubmissionStatusChoices.CANCELLED:
            return "dark"
        else:
            return "secondary"

    def add_civ(self, *, civ):
        super().add_civ(civ=civ)
        return self.additional_inputs.add(civ)

    def remove_civ(self, *, civ):
        super().remove_civ(civ=civ)
        return self.additional_inputs.remove(civ)

    def get_civ_for_interface(self, interface):
        return self.additional_inputs.get(interface=interface)

    def process_civ_data_objects_and_execute_linked_task(
        self, *, civ_data_objects, user, linked_task=None
    ):
        from grandchallenge.evaluation.tasks import (
            validate_submission,
        )

        linked_task = validate_submission.serialize(submission_pk=self.pk)

        return super().process_civ_data_objects_and_execute_linked_task(
            civ_data_objects=civ_data_objects,
            user=user,
            linked_task=linked_task,
        )

    @cached_property
    def additional_inputs_complete(self):
        return (
            self.additional_inputs.count()
            == self.phase.additional_evaluation_inputs.count()
        )

    def update_status(
        self,
        *,
        status: SubmissionStatusChoices,
        status_message="",
    ):
        self.status = status

        if status_message:
            self.status_message = status_message

        self.save()

    def send_notification(self):
        if self.status == self.StatusChoices.PENDING_REVIEW:
            Notification.send(
                kind=NotificationTypeChoices.SUBMISSION_PENDING,
                actor=self.creator,
                message="is pending review",
                action_object=self,
                target=self.phase,
            )
        elif self.status == self.StatusChoices.FAILED:
            message = self.get_status_display().lower()
            Notification.send(
                kind=NotificationTypeChoices.SUBMISSION_STATUS,
                actor=self.creator,
                message=message,
                action_object=self,
                target=self.phase,
                description=self.status_message,
            )
        elif (
            self.status
            in {
                self.StatusChoices.ACCEPTED,
                self.StatusChoices.REJECTED,
            }
            and self.initial_value("status")
            == self.StatusChoices.PENDING_REVIEW
        ):
            message = f"was {self.get_status_display().lower()}"
            Notification.send(
                kind=NotificationTypeChoices.SUBMISSION_STATUS,
                actor=self.creator,
                message=message,
                action_object=self,
                target=self.phase,
                description=self.status_message,
            )

    def create_evaluation(self):
        if self.phase.external_evaluation:
            evaluation, created = Evaluation.objects.get_or_create(
                submission=self,
                defaults={
                    "time_limit": self.phase.evaluation_time_limit,
                    "requires_gpu_type": self.phase.evaluation_requires_gpu_type,
                    "requires_memory_gb": self.phase.evaluation_requires_memory_gb,
                },
            )
            if not created:
                logger.info(
                    "External evaluation already created for this submission."
                )
            return
        else:
            method = self.phase.active_image
            ground_truth = self.phase.active_ground_truth

            if not method:
                logger.error("No method ready for this submission")
                Notification.send(
                    kind=NotificationTypeChoices.MISSING_METHOD,
                    message="missing method",
                    actor=self.creator,
                    action_object=self,
                    target=self.phase,
                )
                return

            if Evaluation.objects.get_evaluations_with_same_inputs(
                inputs=self.additional_inputs.all(),
                submission=self,
                method=method,
                ground_truth=ground_truth,
                time_limit=self.phase.evaluation_time_limit,
                requires_gpu_type=self.phase.evaluation_requires_gpu_type,
                requires_memory_gb=self.phase.evaluation_requires_memory_gb,
            ):
                logger.error(
                    "Evaluation already created for this submission, method, ground truth and inputs."
                )
                return

            evaluation = Evaluation.objects.create(
                submission=self,
                method=method,
                ground_truth=ground_truth,
                time_limit=self.phase.evaluation_time_limit,
                requires_gpu_type=self.phase.evaluation_requires_gpu_type,
                requires_memory_gb=self.phase.evaluation_requires_memory_gb,
                status=Evaluation.VALIDATING_INPUTS,
            )
            evaluation.inputs.add(*self.additional_inputs.all())
            challenge = Challenge.objects.with_invoices_with_budget_authorization().get(
                pk=self.phase.challenge.pk
            )

            try:
                invoice = challenge.utilization_invoice
            except InsufficientBudgetError:
                evaluation.update_status(
                    status=Evaluation.CANCELLED,
                    error_message=EvaluationErrorMessages.INSUFFICIENT_BUDGET,
                )
            else:
                evaluation.utilization.invoice = invoice
                evaluation.utilization.save()

        if self.phase.submission_kind == SubmissionKindChoices.ALGORITHM:
            if not self.has_matching_algorithm_interfaces:
                evaluation.update_status(
                    status=Evaluation.CANCELLED,
                    error_message=EvaluationErrorMessages.INTERFACE_MISMATCH,
                )

        check_prerequisites_for_evaluation_execution.execute_on_commit(
            evaluation_pk=evaluation.pk
        )

    def assign_permissions(self):
        assign_perm("view_submission", self.phase.challenge.admins_group, self)
        assign_perm(
            "review_submission", self.phase.challenge.admins_group, self
        )
        if self.phase.external_evaluation:
            external_evaluators_group = (
                self.phase.challenge.external_evaluators_group
            )
            if self.algorithm_image:
                assign_perm(
                    "download_algorithmimage",
                    external_evaluators_group,
                    self.algorithm_image,
                )
            if self.algorithm_model:
                assign_perm(
                    "download_algorithmmodel",
                    external_evaluators_group,
                    self.algorithm_model,
                )

        if self.creator:
            assign_perm("cancel_submission", self.creator, self)
            if self.phase.public:
                assign_perm("view_submission", self.creator, self)
            else:
                remove_perm("view_submission", self.creator, self)

    def get_absolute_url(self):
        return reverse(
            "evaluation:submission-detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @property
    def status_url(self) -> str:
        return reverse(
            "evaluation:submission-status-detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @property
    def accept_url(self) -> str:
        return reverse(
            "evaluation:submission-accept",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @property
    def reject_url(self) -> str:
        return reverse(
            "evaluation:submission-reject",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @property
    def cancel_url(self) -> str:
        return reverse(
            "evaluation:submission-cancel",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
                "slug": self.phase.slug,
            },
        )

    @cached_property
    def has_matching_algorithm_interfaces(self):
        algorithm_interfaces = set(
            self.algorithm_image.algorithm.interfaces.all()
        )
        phase_algorithm_interfaces = set(self.phase.algorithm_interfaces.all())
        return phase_algorithm_interfaces <= algorithm_interfaces

    @property
    def inference_job_model(self):
        return BatchJob if self.phase.use_batch_mode else Job

    @property
    def inference_jobs(self):
        if self.phase.use_batch_mode:
            return self.batchjob_set.all()
        else:
            if self.algorithm_model:
                extra_filter = {"algorithm_model": self.algorithm_model}
            else:
                extra_filter = {"algorithm_model__isnull": True}

            return self.inference_job_model.objects.filter(
                creator=None,
                algorithm_image=self.algorithm_image,
                **extra_filter,
            )

    def get_incomplete_inference_jobs_for_user(self, *, user):
        if self.phase.use_batch_mode:
            incomplete_inference_jobs = self.inference_jobs.exclude(
                status=self.inference_job_model.SUCCESS
            ).order_by("status")
        else:
            # Jobs are only scoped by algorithm image, which can be run across
            # many phases and submissions. Narrow to jobs whose inputs come
            # from this phase's archive.
            incomplete_inference_jobs = (
                self.inference_jobs.filter(
                    inputs__archive_items__archive=self.phase.archive,
                )
                .exclude(status=self.inference_job_model.SUCCESS)
                .distinct()
                .order_by("status")
            )

        return filter_by_permission(
            queryset=incomplete_inference_jobs,
            user=user,
            codename=(
                "view_batchjob" if self.phase.use_batch_mode else "view_job"
            ),
        )

    @cached_property
    def algorithm_interfaces(self):
        return self.algorithm_image.algorithm.interfaces.prefetch_related(
            "inputs"
        ).all()

    @cached_property
    def candidate_archive_items_per_interface(self):
        """
        Candidate archive items for scheduling, grouped by the submitted
        image's interfaces and ordered so that archive items with titles
        are scheduled first.
        """
        archive_items = (
            self.phase.archive.items.prefetch_related("values__interface")
            .annotate(
                has_title=Case(
                    When(title="", then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )
            .order_by("has_title", "title", "created")
        )
        return get_archive_items_for_interfaces(
            algorithm_interfaces=self.algorithm_interfaces,
            archive_items=archive_items,
        )

    @cached_property
    def candidate_input_civ_sets_per_interface(self):
        """
        Candidate input CIV sets for scheduling, one per candidate archive
        item, grouped by the submitted image's interfaces.
        """
        return {
            interface: [
                frozenset(archive_item.values.all()) for archive_item in items
            ]
            for interface, items in (
                self.candidate_archive_items_per_interface.items()
            )
        }

    @cached_property
    def scheduled_input_civ_sets_per_interface(self):
        """
        Input CIV sets that have already been scheduled as inputs for a Job or
        BatchJob, grouped by interface.
        """
        if self.phase.use_batch_mode:
            return {
                interface: {
                    frozenset(task.inputs.all())
                    for task in BatchJobTask.objects.filter(
                        batch_job__submission=self,
                        algorithm_interface=interface,
                    ).prefetch_related("inputs")
                }
                for interface in self.algorithm_interfaces
            }
        else:
            # This may include jobs whose input set only partially overlaps a
            # (current) candidate archive item, rather than matching one exactly.
            # That is fine: the exact match is done by unscheduled_input_civ_sets_per_interface,
            # which subtracts these sets from the candidate sets. A partial-overlap set never equals
            # a candidate set, so it is ignored there.
            return {
                interface: {
                    frozenset(job.inputs.all())
                    for job in self.inference_jobs.filter(
                        algorithm_interface=interface,
                        inputs__archive_items__in=valid_archive_items,
                    )
                    .distinct()
                    .prefetch_related("inputs")
                }
                for interface, valid_archive_items in (
                    self.candidate_archive_items_per_interface.items()
                )
            }

    @cached_property
    def unscheduled_input_civ_sets_per_interface(self):
        """
        Input CIV sets that have NOT been scheduled as inputs for a Job or
        BatchJob yet, grouped by interface.
        """
        return {
            interface: [
                input_civs
                for input_civs in input_civ_sets
                if input_civs
                not in self.scheduled_input_civ_sets_per_interface[interface]
            ]
            for interface, input_civ_sets in (
                self.candidate_input_civ_sets_per_interface.items()
            )
        }

    def create_inference_jobs(
        self,
        *,
        max_jobs: int,
        task_on_success: dict,
        task_on_failure: dict,
        job_utilization_invoice=None,
    ):
        # Local import to avoid a circular dependency
        from grandchallenge.algorithms.exceptions import TooManyJobsScheduled

        # Clear the cached scheduling properties to keep scheduling idempotent
        for attr in (
            "scheduled_input_civ_sets_per_interface",
            "unscheduled_input_civ_sets_per_interface",
        ):
            self.__dict__.pop(attr, None)

        sets_remaining = sum(
            len(input_civ_sets)
            for input_civ_sets in (
                self.unscheduled_input_civ_sets_per_interface.values()
            )
        )

        chunk_size = self.phase.archive_items_per_job

        jobs = []
        for (
            interface,
            input_civ_sets,
        ) in self.unscheduled_input_civ_sets_per_interface.items():
            input_civ_sets = list(input_civ_sets)
            for start in range(0, len(input_civ_sets), chunk_size):
                if len(jobs) >= max_jobs:
                    raise TooManyJobsScheduled

                chunk = input_civ_sets[start : start + chunk_size]

                use_warm_pool = (
                    sets_remaining
                    - settings.ALGORITHMS_MAX_ACTIVE_JOBS_PER_ALGORITHM
                    - len(jobs)
                ) > 0

                job = self._schedule_inference_job(
                    interface=interface,
                    input_civ_sets=chunk,
                    task_on_success=task_on_success,
                    task_on_failure=task_on_failure,
                    use_warm_pool=use_warm_pool,
                    invoice=job_utilization_invoice,
                )

                jobs.append(job)

        return jobs

    def _schedule_inference_job(
        self,
        *,
        interface,
        input_civ_sets,
        task_on_success,
        task_on_failure,
        use_warm_pool,
        invoice,
    ):
        common_kwargs = {
            "algorithm_image": self.algorithm_image,
            "algorithm_model": self.algorithm_model,
            "requires_gpu_type": self.algorithm_requires_gpu_type,
            "requires_memory_gb": self.algorithm_requires_memory_gb,
            "task_on_success": task_on_success,
            "task_on_failure": task_on_failure,
            "use_warm_pool": use_warm_pool,
            "algorithm_interface": interface,
            "time_limit": self.phase.algorithm_time_limit,  # per-task-time-limit
        }

        if self.phase.use_batch_mode:
            job = BatchJob.objects.create(
                submission=self,
                input_civ_sets=input_civ_sets,
                **common_kwargs,
            )
        else:
            if len(input_civ_sets) != 1:
                raise ValueError(
                    "A Job can only process a single input CIV set."
                )

            # Only the challenge admins should be able to view these jobs,
            # never the algorithm editors as these are participants - they must
            # never be able to see the test data...
            viewer_groups = [self.phase.challenge.admins_group]

            # ...unless the challenge admins have opted in to this
            if self.phase.give_algorithm_editors_job_view_permissions:
                viewer_groups.append(
                    self.algorithm_image.algorithm.editors_group
                )

            job = Job.objects.create(
                creator=None,  # System jobs, so no creator
                input_civ_set=input_civ_sets[0],
                extra_viewer_groups=viewer_groups,
                extra_logs_viewer_groups=viewer_groups,
                **common_kwargs,
            )

        job.utilization.archive = self.phase.archive
        job.utilization.phase = self.phase
        job.utilization.challenge = self.phase.challenge
        job.utilization.invoice = invoice
        job.utilization.save()

        job.execute()

        return job


class SubmissionUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset({"view_submission", "cancel_submission"})

    content_object = models.ForeignKey(Submission, on_delete=models.CASCADE)


class SubmissionGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset({"view_submission", "review_submission"})

    content_object = models.ForeignKey(Submission, on_delete=models.CASCADE)


def ground_truth_path(instance, filename):
    return (
        f"ground_truths/"
        f"{instance._meta.app_label.lower()}/"
        f"{instance._meta.model_name.lower()}/"
        f"{instance.pk}/"
        f"{get_valid_filename(filename)}"
    )


class EvaluationGroundTruth(Tarball):
    phase = models.ForeignKey(
        Phase, on_delete=models.PROTECT, related_name="ground_truths"
    )
    ground_truth = models.FileField(
        blank=True,
        upload_to=ground_truth_path,
        validators=[ExtensionValidator(allowed_extensions=(".tar.gz",))],
        help_text=(
            ".tar.gz file of the ground truth that will be extracted to /opt/ml/input/data/ground_truth/ during inference"
        ),
        storage=private_s3_storage,
        max_length=255,
    )

    @property
    def linked_file(self):
        return self.ground_truth

    def assign_permissions(self):
        # Challenge admins can view this ground truth
        assign_perm(
            f"view_{self._meta.model_name}",
            self.phase.challenge.admins_group,
            self,
        )
        # Challenge admins can change this ground truth
        assign_perm(
            f"change_{self._meta.model_name}",
            self.phase.challenge.admins_group,
            self,
        )

    def get_peer_tarballs(self):
        return EvaluationGroundTruth.objects.filter(phase=self.phase).exclude(
            pk=self.pk
        )

    def get_absolute_url(self):
        return reverse(
            "evaluation:ground-truth-detail",
            kwargs={
                "slug": self.phase.slug,
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
            },
        )

    @property
    def import_status_url(self) -> str:
        return reverse(
            "evaluation:ground-truth-import-status-detail",
            kwargs={
                "slug": self.phase.slug,
                "pk": self.pk,
                "challenge_short_name": self.phase.challenge.short_name,
            },
        )


class EvaluationGroundTruthUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(
        EvaluationGroundTruth, on_delete=models.CASCADE
    )


class EvaluationGroundTruthGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset(
        {"change_evaluationgroundtruth", "view_evaluationgroundtruth"}
    )

    content_object = models.ForeignKey(
        EvaluationGroundTruth, on_delete=models.CASCADE
    )


class BatchJobManager(ComponentJobManager):
    def create(
        self,
        *,
        submission,
        input_civ_sets,
        algorithm_interface,
        **kwargs,
    ):
        batch_job = super().create(submission=submission, **kwargs)

        tasks = [
            BatchJobTask(
                batch_job=batch_job,
                algorithm_interface=algorithm_interface,
            )
            for _ in input_civ_sets
        ]
        BatchJobTask.objects.bulk_create(tasks)

        input_through = BatchJobTask.inputs.through
        through_rows = [
            input_through(
                batchjobtask_id=task.pk,
                componentinterfacevalue_id=input_civ.pk,
            )
            for task, input_civs in zip(tasks, input_civ_sets, strict=True)
            for input_civ in input_civs
        ]
        input_through.objects.bulk_create(through_rows)

        return batch_job


class BatchJob(ComponentJob):
    algorithm_image = models.ForeignKey(
        AlgorithmImage, on_delete=models.PROTECT
    )
    algorithm_model = models.ForeignKey(
        AlgorithmModel, on_delete=models.PROTECT, null=True, blank=True
    )
    submission = models.ForeignKey("Submission", on_delete=models.PROTECT)

    objects = BatchJobManager.as_manager()

    class Meta(ComponentJob.Meta):
        ordering = ("created",)

    def __str__(self):
        return f"Batch Job {self.pk}"

    def save(self, *args, **kwargs):
        adding = self._state.adding

        super().save(*args, **kwargs)

        if adding:
            self.assign_permissions()

    def assign_permissions(self):
        assign_perm(
            "view_batchjob",
            self.submission.phase.challenge.admins_group,
            self,
        )

    @property
    def container(self):
        return self.algorithm_image

    @property
    def executor_kwargs(self):
        executor_kwargs = super().executor_kwargs
        if self.algorithm_model:
            executor_kwargs["algorithm_model"] = self.algorithm_model.model
        return executor_kwargs

    def process_inference_results(self, *, results):
        job_id = self.executor_kwargs["job_id"]
        tasks_by_result_pk = {
            f"{job_id}-{task.pk}": task for task in self.tasks.all()
        }

        for inference_result in results:
            task = tasks_by_result_pk[inference_result.pk]
            task.exec_duration = inference_result.exec_duration
            task.invoke_duration = inference_result.invoke_duration
            task.save(update_fields=["exec_duration", "invoke_duration"])

    @cached_property
    def inference_task_definitions(self):
        return [
            InferenceTaskDefinition(
                input_civs=task.inputs.all(),
                task_pk=str(task.pk),
                time_limit=timedelta(seconds=self.time_limit),
            )
            for task in self.tasks.prefetch_related(
                "inputs__interface", "inputs__image__files"
            ).all()
        ]

    @cached_property
    def inputs_complete(self):
        tasks = self.tasks.prefetch_related(
            "inputs__interface", "algorithm_interface__inputs"
        ).all()

        if not tasks:
            return False

        return all(
            {
                civ.interface
                for civ in task.inputs.all()
                if civ.has_value or not civ.interface.value_required
            }
            == {*task.algorithm_interface.inputs.all()}
            for task in tasks
        )

    def create_utilization(self):
        BatchJobUtilization.objects.create(batch_job=self)

    @property
    def utilization(self):
        return self.batch_job_utilization

    @property
    def output_parsing_complete(self):
        incomplete_statuses = [
            status
            for status in BatchJobTaskParsingStatusChoices.values
            if status != BatchJobTaskParsingStatusChoices.COMPLETED
        ]
        return not self.tasks.filter(
            parsing_status__in=incomplete_statuses
        ).exists()

    def schedule_output_parsing(self):
        from grandchallenge.components.tasks import (
            finalize_batch_job_parsing,
            parse_outputs_for_batch_job_task,
        )

        for task_pk in self.tasks.values_list("pk", flat=True):
            parse_outputs_for_batch_job_task.execute_on_commit(
                batch_job_task_pk=task_pk
            )

        finalize_batch_job_parsing.execute_on_commit(batch_job_pk=self.pk)

    def get_absolute_url(self):
        return reverse(
            "evaluation:batch-job-detail",
            kwargs={
                "pk": self.pk,
                "submission_pk": self.submission.pk,
                "slug": self.submission.phase.slug,
                "challenge_short_name": self.submission.phase.challenge.short_name,
            },
        )

    @property
    def status_url(self) -> str:
        return reverse(
            "evaluation:batch-job-status-detail",
            kwargs={
                "pk": self.pk,
                "submission_pk": self.submission.pk,
                "slug": self.submission.phase.slug,
                "challenge_short_name": self.submission.phase.challenge.short_name,
            },
        )

    @property
    def status_template(self):
        return "evaluation/batchjob_status_detail.html"


class BatchJobUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(BatchJob, on_delete=models.CASCADE)


class BatchJobGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset({"view_batchjob"})

    content_object = models.ForeignKey(BatchJob, on_delete=models.CASCADE)


class BatchJobTaskParsingStatusChoices(models.TextChoices):
    PENDING = "PENDING", "Pending"
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"
    SKIPPED = "SKIPPED", "Skipped"


class BatchJobTask(UUIDModel):
    batch_job = models.ForeignKey(
        BatchJob, on_delete=models.CASCADE, related_name="tasks"
    )
    parsing_status = models.CharField(
        max_length=9,
        choices=BatchJobTaskParsingStatusChoices,
        default=BatchJobTaskParsingStatusChoices.PENDING,
    )
    algorithm_interface = models.ForeignKey(
        AlgorithmInterface, on_delete=models.PROTECT
    )
    inputs = models.ManyToManyField(
        to=ComponentInterfaceValue,
        related_name="%(app_label)s_%(class)ss_as_input",
    )
    outputs = models.ManyToManyField(
        to=ComponentInterfaceValue,
        related_name="%(app_label)s_%(class)ss_as_output",
    )
    exec_duration = models.DurationField(
        null=True,
        default=None,
        editable=False,
        help_text=(
            "The duration of the execution, if measured. "
            "Excludes data validation, container pulling, model downloading, "
            "data downloading and data uploading times. "
            "Includes model loading time, input data loading time, "
            "processing time, output data writing time and "
            "any delays from shared hardware issues."
        ),
    )
    invoke_duration = models.DurationField(
        null=True,
        default=None,
        editable=False,
        help_text=(
            "The duration of the invocation, if measured. "
            "Excludes data validation, container pulling, model downloading, "
            "data downloading and data uploading times. "
            "Potentially excludes model loading time, depending on the "
            "users implementation. "
            "Includes input data loading time, "
            "processing time, output data writing time and "
            "any delays from shared hardware issues."
        ),
    )

    class Meta(UUIDModel.Meta):
        ordering = ("created",)
        indexes = [
            models.Index(
                fields=["batch_job", "parsing_status"],
            ),
            models.Index(
                fields=["parsing_status", "created"],
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    parsing_status__in=BatchJobTaskParsingStatusChoices.values
                ),
                name="%(app_label)s_%(class)s_parsing_status_valid",
            ),
        ]

    @property
    def task_pk(self) -> str:
        return str(self.pk)

    @property
    def output_interfaces(self):
        return self.algorithm_interface.outputs.all()


class EvaluationManager(ComponentJobManager):
    def get_evaluations_with_same_inputs(
        self,
        *,
        inputs,
        submission,
        method,
        ground_truth,
        time_limit,
        requires_gpu_type,
        requires_memory_gb,
    ):
        # Inputs can be either a queryset of ComponentInterfaceValue or a list of
        # CIVData objects.
        if inputs and isinstance(inputs[0], CIVData):
            existing_civs = self.retrieve_existing_civs(
                civ_data_objects=inputs
            )
        else:
            existing_civs = inputs
        unique_kwargs = {
            "submission": submission,
            "method": method,
            "time_limit": time_limit,
            "requires_gpu_type": requires_gpu_type,
            "requires_memory_gb": requires_memory_gb,
        }

        if ground_truth:
            unique_kwargs["ground_truth"] = ground_truth
        else:
            unique_kwargs["ground_truth__isnull"] = True

        input_interface_count = len(inputs)
        configured_input_interface_slugs = (
            submission.phase.additional_evaluation_inputs.values_list(
                "slug", flat=True
            )
        )

        # annotate the number of inputs and the number of inputs that match
        # the existing civs and filter on both counts so as to not include evaluations
        # with partially overlapping inputs
        # or evaluations with more inputs than the existing civs
        existing_evaluations = (
            Evaluation.objects.filter(**unique_kwargs)
            .annotate(
                additional_input_count=Coalesce(
                    Count(
                        "inputs",
                        filter=(
                            Q(
                                inputs__interface__slug__in=configured_input_interface_slugs
                            )
                        ),
                        distinct=True,
                    ),
                    0,
                ),
                relevant_additional_input_count=Coalesce(
                    Count(
                        "inputs",
                        filter=(Q(inputs__in=existing_civs)),
                        distinct=True,
                    ),
                    0,
                ),
            )
            .filter(
                additional_input_count=input_interface_count,
                relevant_additional_input_count=input_interface_count,
            )
        )

        return existing_evaluations


class EvaluationActionMessageBuilder:

    def __init__(self, *, evaluation, user):
        self.evaluation = evaluation
        self.phase = evaluation.submission.phase
        self.is_admin = self.phase.challenge.is_admin(user)
        self.is_algorithm_phase = (
            self.phase.submission_kind == SubmissionKindChoices.ALGORITHM
        )
        self.open_logs = self.phase.give_algorithm_editors_job_view_permissions

    def build(self):
        if self.evaluation.status not in (
            Evaluation.FAILURE,
            Evaluation.CANCELLED,
        ):
            return

        if not self.evaluation.error_message:
            return

        if (
            self.evaluation.error_message
            == SystemErrorMessages.UNEXPECTED_ERROR
        ):
            return self._handle_unexpected()
        elif (
            self.evaluation.error_message
            == SystemErrorMessages.MEMORY_LIMIT_EXCEEDED
        ):
            return self._handle_resource_limit()
        elif (
            self.evaluation.error_message
            == SystemErrorMessages.TIME_LIMIT_EXCEEDED
        ):
            return self._handle_resource_limit()
        elif (
            self.evaluation.error_message
            == EvaluationErrorMessages.ALGORITHM_FAILURE
        ):
            return self._handle_algorithm_failure()
        elif (
            self.evaluation.error_message
            == EvaluationErrorMessages.UNSUCCESSFUL_JOBS
        ):
            return self._handle_reevaluation_blocker()
        elif (
            self.evaluation.error_message
            == EvaluationErrorMessages.INTERFACE_MISMATCH
        ):
            return self._handle_reevaluation_blocker()
        elif (
            self.evaluation.error_message
            == EvaluationErrorMessages.UNSUPPORTED_INPUT
        ):
            return self._handle_invalid_input()
        else:
            return self._handle_custom()

    @property
    def support_contact_message(self):
        return format_html(
            "<a href='mailto:{email}'>contact grand challenge support</a>",
            email=settings.SUPPORT_EMAIL,
        )

    @property
    def organiser_contact_message(self):
        return format_html(
            "<a href='mailto:{email}'>please contact the challenge organisers</a>",
            email=self.phase.challenge.contact_email,
        )

    @property
    def evaluation_logs_message(self):
        return format_html(
            "<a href={url}>inspect the evaluation logs</a>",
            url=reverse(
                viewname="evaluation:evaluation-logs-detail",
                kwargs={
                    "pk": self.evaluation.pk,
                    "challenge_short_name": self.phase.challenge.short_name,
                },
            ),
        )

    @property
    def exclamation_mark(self):
        return format_html(
            '<i class="fas fa-exclamation-triangle fa-fw text-warning pe-1"></i>'
        )

    def algorithm_logs_message(self, label):
        if self.phase.use_batch_mode:
            url = reverse(
                "evaluation:batch-job-list",
                kwargs={
                    "challenge_short_name": self.phase.challenge.short_name,
                    "slug": self.phase.slug,
                    "submission_pk": self.evaluation.submission.pk,
                },
            )
        else:
            url = reverse(
                "algorithms:job-list",
                kwargs={
                    "slug": self.evaluation.submission.algorithm_image.algorithm.slug
                },
            )

        return format_html(
            "<a href={url}>{label}</a>",
            url=url,
            label=label,
        )

    def _handle_unexpected(self):
        return format_html(
            "The site administrators are investigating this issue. "
            "If you would like more information, {contact_message}.",
            contact_message=self.support_contact_message,
        )

    def _handle_resource_limit(self):
        if self.is_admin:
            if self.is_algorithm_phase:
                return format_html(
                    "{icon} The participant's algorithm ran successfully but your evaluation "
                    "method failed, please {logs_message}.",
                    icon=self.exclamation_mark,
                    logs_message=self.evaluation_logs_message,
                )
            else:
                return format_html(
                    "{icon} Your evaluation method failed, please {logs_message}.",
                    icon=self.exclamation_mark,
                    logs_message=self.evaluation_logs_message,
                )
        else:
            if self.is_algorithm_phase:
                return format_html(
                    "Your algorithm ran successfully, but the scoring failed. "
                    "If you would like more information, {contact_message}.",
                    contact_message=self.organiser_contact_message,
                )
            else:
                return format_html(
                    "The scoring of your submission failed. "
                    "If you would like more information, {contact_message}.",
                    contact_message=self.organiser_contact_message,
                )

    def _handle_algorithm_failure(self):
        if self.is_admin:
            if self.open_logs:
                return format_html(
                    "The challenge participant can {logs_message} and re-submit.",
                    logs_message=self.algorithm_logs_message(
                        label="review their algorithm logs"
                    ),
                )
            else:
                return format_html(
                    "{icon} The participant's algorithm failed and they cannot read their logs. "
                    "Please {logs_message} and inform the participant about what to do.",
                    icon=self.exclamation_mark,
                    logs_message=self.algorithm_logs_message(
                        label="inspect the algorithm logs"
                    ),
                )
        else:
            if self.open_logs:
                return format_html(
                    "{icon} Please {logs_message} and re-submit.",
                    icon=self.exclamation_mark,
                    logs_message=self.algorithm_logs_message(
                        label="review your algorithm logs"
                    ),
                )
            else:
                return format_html(
                    "{icon} {contact_message} for more information.",
                    icon=self.exclamation_mark,
                    contact_message=self.organiser_contact_message,
                )

    def _handle_custom(self):
        if self.is_admin:
            if self.is_algorithm_phase:
                return format_html(
                    "The participant's algorithm ran successfully but your evaluation "
                    "method failed. Please {logs_message} if necessary.",
                    logs_message=self.evaluation_logs_message,
                )
            else:
                return format_html(
                    "Your evaluation method failed. Please {logs_message} if necessary.",
                    logs_message=self.evaluation_logs_message,
                )
        else:
            if self.is_algorithm_phase:
                return format_html(
                    "Your algorithm ran successfully, but the scoring failed. "
                    "If you would like more information, {contact_message}.",
                    contact_message=self.organiser_contact_message,
                )
            else:
                return format_html(
                    "If you would like more information, {contact_message}.",
                    contact_message=self.organiser_contact_message,
                )

    def _handle_reevaluation_blocker(self):
        if self.is_admin:
            return format_html(
                "{icon} Please {contact_message}.",
                icon=self.exclamation_mark,
                contact_message=self.support_contact_message,
            )
        else:
            return format_html(
                "Re-evaluation of your submission is blocked. "
                "If you would like more information, {contact_message}.",
                contact_message=self.organiser_contact_message,
            )

    def _handle_invalid_input(self):
        if self.is_admin:
            return format_html(
                "The participant needs to resubmit with the correct input format."
            )
        else:
            return format_html(
                "{icon} Please make sure your submission is in the correct format and resubmit.",
                icon=self.exclamation_mark,
            )


class Evaluation(
    SingleSubtaskOutputParsingMixin, CIVForObjectMixin, ComponentJob
):
    """Stores information about an evaluation for a given submission."""

    submission = models.ForeignKey("Submission", on_delete=models.PROTECT)
    method = models.ForeignKey(
        "Method", null=True, blank=True, on_delete=models.PROTECT
    )
    ground_truth = models.ForeignKey(
        EvaluationGroundTruth, null=True, blank=True, on_delete=models.PROTECT
    )
    inputs = models.ManyToManyField(
        to=ComponentInterfaceValue,
        related_name="%(app_label)s_%(class)ss_as_input",
    )
    outputs = models.ManyToManyField(
        to=ComponentInterfaceValue,
        related_name="%(app_label)s_%(class)ss_as_output",
    )

    exec_duration = models.DurationField(
        null=True,
        default=None,
        editable=False,
        help_text=(
            "The duration of the execution, if measured. "
            "Excludes data validation, container pulling, model downloading, "
            "data downloading and data uploading times. "
            "Includes model loading time, input data loading time, "
            "processing time, output data writing time and "
            "any delays from shared hardware issues."
        ),
    )
    invoke_duration = models.DurationField(
        null=True,
        default=None,
        editable=False,
        help_text=(
            "The duration of the invocation, if measured. "
            "Excludes data validation, container pulling, model downloading, "
            "data downloading and data uploading times. "
            "Potentially excludes model loading time, depending on the "
            "users implementation. "
            "Includes input data loading time, "
            "processing time, output data writing time and "
            "any delays from shared hardware issues."
        ),
    )
    input_prefixes = models.JSONField(
        default=dict,
        editable=False,
        help_text=(
            "Map of the ComponentInterfaceValue id to the path prefix to use "
            "for this input, e.g. {'1': 'foo/bar/'} will place CIV 1 at "
            "/input/foo/bar/<relative_path>"
        ),
    )

    published = models.BooleanField(default=True, db_index=True)
    rank = models.PositiveIntegerField(
        default=0,
        help_text=(
            "The position of this result on the leaderboard. If the value is "
            "zero, then the result is unranked."
        ),
        db_index=True,
    )
    rank_score = models.FloatField(default=0.0)
    rank_per_metric = models.JSONField(default=dict)
    claimed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="claimed_evaluations",
    )
    claimed_at = models.DateTimeField(null=True)

    objects = EvaluationManager.as_manager()

    class Meta(UUIDModel.Meta, ComponentJob.Meta):
        permissions = [("claim_evaluation", "Can claim evaluation")]
        ordering = ("-created",)
        indexes = [
            *ComponentJob.Meta.indexes,
            models.Index(fields=["submission", "published", "status", "rank"]),
        ]

    def save(self, *args, **kwargs):
        adding = self._state.adding

        if adding:
            self.published = self.submission.phase.auto_publish_new_results

        super().save(*args, **kwargs)

        self.assign_permissions()

        calculate_ranks.execute_on_commit(phase_pk=self.submission.phase.pk)

    @property
    def title(self):
        return f"#{self.rank} {self.submission.creator.username}"

    @property
    def api_url(self) -> str:
        return reverse("api:evaluation-detail", kwargs={"pk": self.pk})

    def assign_permissions(self):
        admins_group = self.submission.phase.challenge.admins_group
        assign_perm("view_evaluation", admins_group, self)
        assign_perm("change_evaluation", admins_group, self)

        if self.submission.phase.external_evaluation:
            external_evaluators = (
                self.submission.phase.challenge.external_evaluators_group
            )
            assign_perm("view_evaluation", external_evaluators, self)
            assign_perm("claim_evaluation", external_evaluators, self)

        all_user_group = Group.objects.get(
            name=settings.REGISTERED_AND_ANON_USERS_GROUP_NAME
        )
        all_users_can_view = (
            self.published
            and self.submission.phase.public
            and not self.submission.phase.challenge.hidden
        )
        if all_users_can_view:
            assign_perm("view_evaluation", all_user_group, self)
        else:
            remove_perm("view_evaluation", all_user_group, self)

        participants_can_view = (
            self.published
            and self.submission.phase.public
            and self.submission.phase.challenge.hidden
        )
        participants_group = self.submission.phase.challenge.participants_group
        if participants_can_view:
            assign_perm("view_evaluation", participants_group, self)
        else:
            remove_perm("view_evaluation", participants_group, self)

    @property
    def container(self):
        return self.method

    @property
    def output_interfaces(self):
        return self.submission.phase.evaluation_outputs

    @property
    def additional_outputs(self):
        return self.outputs.exclude(interface__slug="metrics-json-file")

    def get_inference_tasks_per_interface(self, *, subset_by_status):
        """
        The algorithm inference tasks for this submission, grouped by
        interface.

        An "inference task" is one archive item's worth of algorithm work:
        a ``BatchJobTask`` when the phase runs in batch mode, or
        a ``Job`` when the phase runs in single mode.

        Only tasks whose status is in ``subset_by_status`` and whose inputs
        exactly match a current valid archive item for the interface are
        returned.

        Note: inference task as defined here are distinct from the executor's
        ``InferenceTask`` / ``InferenceTaskDefinition`` in
        ``components.backends.base``. One inference task (Job or BatchJobTask)
        maps to one backend ``InferenceTask`` during execution;
        but they live at different layers.
        """
        if self.submission.phase.use_batch_mode:
            inference_tasks = BatchJobTask.objects.filter(
                batch_job__submission=self.submission,
                batch_job__status__in=subset_by_status,
            )
        else:
            inference_tasks = self.submission.inference_jobs.filter(
                status__in=subset_by_status
            )

        # Only inputs are needed here: the exact-match below compares input
        # CIV pks, and the common consumer (inputs_complete) just counts the
        # matched tasks. Consumers that serialize outputs (set_evaluation_inputs)
        # prefetch outputs on the returned tasks themselves, so that the
        # frequent completeness check does not read every output row.
        return filter_inference_tasks_by_valid_archive_items(
            inference_tasks=inference_tasks.prefetch_related("inputs"),
            algorithm_interfaces=self.submission.phase.algorithm_interfaces.prefetch_related(
                "inputs"
            ),
            valid_archive_items_per_interface=self.submission.phase.valid_archive_items_per_interface,
        )

    @cached_property
    def successful_inference_tasks_per_interface(self):
        return self.get_inference_tasks_per_interface(
            subset_by_status=[Job.SUCCESS]
        )

    @cached_property
    def blocking_inference_tasks_per_interface(self):
        non_success_statuses = [
            status for status, _ in Job.STATUS_CHOICES if status != Job.SUCCESS
        ]
        return self.get_inference_tasks_per_interface(
            subset_by_status=non_success_statuses
        )

    @cached_property
    def successful_inference_task_count_per_interface(self):
        return {
            interface: len(successful_inference_tasks)
            for interface, successful_inference_tasks in (
                self.successful_inference_tasks_per_interface.items()
            )
        }

    @cached_property
    def total_successful_inference_tasks(self):
        return sum(self.successful_inference_task_count_per_interface.values())

    @cached_property
    def successful_inference_tasks(self):
        return [
            inference_task
            for inference_tasks in (
                self.successful_inference_tasks_per_interface.values()
            )
            for inference_task in inference_tasks
        ]

    @property
    def job_serializer_class(self):
        if self.submission.phase.use_batch_mode:
            from grandchallenge.evaluation.serializers import (
                BatchJobTaskSerializer,
            )

            return BatchJobTaskSerializer
        else:
            from grandchallenge.algorithms.serializers import JobSerializer

            return JobSerializer

    @property
    def has_pending_inference_jobs(self):
        return self.submission.inference_jobs.active().exists()

    def cancel_pending_inference_jobs(self):
        inference_jobs = self.submission.inference_jobs
        model = self.submission.inference_job_model

        with check_lock_acquired():
            locked_pks = list(
                inference_jobs.filter(
                    status__in=[
                        model.PENDING,
                        model.PROVISIONED,
                        model.RETRY,
                    ],
                )
                .select_for_update(skip_locked=True)
                .values_list("pk", flat=True)
            )
            if locked_pks:
                model.objects.filter(pk__in=locked_pks).update(
                    status=model.CANCELLED
                )

    @cached_property
    def inputs_complete(self):
        if not self.additional_inputs_complete:
            return False

        if self.submission.algorithm_image:
            return (
                self.total_successful_inference_tasks
                == self.submission.phase.valid_archive_item_count
            )
        elif self.submission.predictions_file:
            return True
        else:
            return False

    @property
    def additional_inputs(self):
        # additional inputs as currently defined on the phase
        phase_input_slugs = (
            self.submission.phase.additional_evaluation_inputs.values_list(
                "slug", flat=True
            )
        )
        return self.inputs.filter(
            interface__slug__in=phase_input_slugs
        ).select_related("interface", "image")

    @cached_property
    def additional_inputs_complete(self):
        return (
            self.additional_inputs.count()
            == self.submission.phase.additional_evaluation_inputs.count()
        )

    @property
    def is_editable(self):
        # staying with display set and archive item terminology here
        # since this property is checked in create_civ()
        return self.status == self.VALIDATING_INPUTS

    def add_civ(self, *, civ):
        super().add_civ(civ=civ)
        return self.inputs.add(civ)

    def remove_civ(self, *, civ):
        super().remove_civ(civ=civ)
        return self.inputs.remove(civ)

    def get_civ_for_interface(self, interface):
        return self.inputs.get(interface=interface)

    def process_civ_data_objects_and_execute_linked_task(
        self, *, civ_data_objects, user, linked_task=None
    ):
        from grandchallenge.evaluation.tasks import (
            check_prerequisites_for_evaluation_execution,
        )

        linked_task = check_prerequisites_for_evaluation_execution.serialize(
            evaluation_pk=self.pk
        )

        return super().process_civ_data_objects_and_execute_linked_task(
            civ_data_objects=civ_data_objects,
            user=user,
            linked_task=linked_task,
        )

    @property
    def executor_kwargs(self):
        executor_kwargs = super().executor_kwargs
        if self.ground_truth:
            executor_kwargs["ground_truth"] = self.ground_truth.ground_truth
        return executor_kwargs

    @cached_property
    def inference_task_definitions(self):
        return [
            InferenceTaskDefinition(
                input_civs=self.inputs.prefetch_related(
                    "interface", "image__files"
                ).all(),
                input_prefixes=self.input_prefixes,
                time_limit=timedelta(seconds=self.time_limit),
            )
        ]

    def process_inference_results(self, *, results):
        if len(results) == 1:
            self.exec_duration = results[0].exec_duration
            self.invoke_duration = results[0].invoke_duration
        else:
            raise ValueError("There should be no more than 1 result.")

    @cached_property
    def metrics_json_file(self):
        for output in self.outputs.all():
            if output.interface.slug == "metrics-json-file":
                return output.value

    @cached_property
    def invalid_metrics(self):
        return {
            metric.path
            for metric in self.submission.phase.valid_metrics
            if not is_valid_metric_score(
                score=get_jsonpath(self.metrics_json_file, metric.path)
            )
        }

    def clean(self):
        if self.submission.phase != self.method.phase:
            raise ValidationError(
                "The submission and method phases should"
                "be the same. You are trying to evaluate a"
                f"submission for {self.submission.phase}"
                f"with a method for {self.method.phase}"
            )

        super().clean()

    def update_status(self, *args, **kwargs):
        res = super().update_status(*args, **kwargs)

        if self.status in [self.FAILURE, self.SUCCESS, self.CANCELLED]:
            if self.status == self.CANCELLED:
                message = "was cancelled"
            else:
                message = self.get_status_display().lower()
            Notification.send(
                kind=NotificationTypeChoices.EVALUATION_STATUS,
                actor=self.submission.creator,
                message=message,
                action_object=self,
                target=self.submission.phase,
            )
        return res

    def get_absolute_url(self):
        return reverse(
            "evaluation:detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.submission.phase.challenge.short_name,
            },
        )

    @property
    def status_url(self) -> str:
        return reverse(
            "evaluation:status-detail",
            kwargs={
                "pk": self.pk,
                "challenge_short_name": self.submission.phase.challenge.short_name,
            },
        )

    @property
    def status_template(self):
        return "evaluation/evaluation_status_detail.html"

    def create_utilization(self):
        EvaluationUtilization.objects.create(evaluation=self)

    @property
    def utilization(self):
        return self.evaluation_utilization

    def build_action_message(self, *, user):
        return EvaluationActionMessageBuilder(
            evaluation=self, user=user
        ).build()

    @property
    def visibility_icon(self):
        if self.status == self.SUCCESS:
            if self.published and self.rank > 0:
                classes = "fas fa-eye text-success"
                title = "This result is published on the leaderboard."
            elif self.published:
                classes = "fas fa-eye text-warning"
                title = "This result is not visible on the leaderboard yet because it has not been ranked yet or the ranking failed."
            else:
                classes = "fas fa-hourglass-half text-warning"
                title = "This result is under review by the challenge admins."
        else:
            classes = "fas fa-eye-slash text-danger"
            title = "There is no result for this submission."

        return format_html(
            '<i class="{classes}" title="{title}"></i>',
            classes=classes,
            title=title,
        )


class EvaluationUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(Evaluation, on_delete=models.CASCADE)


class EvaluationGroupObjectPermission(GroupObjectPermissionBase):

    allowed_permissions = frozenset(
        {"change_evaluation", "view_evaluation", "claim_evaluation"}
    )

    content_object = models.ForeignKey(Evaluation, on_delete=models.CASCADE)


class OptionalHangingProtocolPhase(models.Model):
    # Through table for optional hanging protocols
    # https://docs.djangoproject.com/en/4.2/topics/db/models/#intermediary-manytomany
    phase = models.ForeignKey(Phase, on_delete=models.CASCADE)
    hanging_protocol = models.ForeignKey(
        "hanging_protocols.HangingProtocol", on_delete=models.CASCADE
    )

    class Meta:
        unique_together = (("phase", "hanging_protocol"),)
