from datetime import timedelta

from django.contrib import admin, messages
from django.contrib.admin import ModelAdmin
from django.core.exceptions import ValidationError
from django.db.models import F
from django.template.defaultfilters import truncatechars
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from grandchallenge.challenges.emails import (
    send_challenge_request_processed_update_email,
)
from grandchallenge.challenges.models import (
    Challenge,
    ChallengeGroupObjectPermission,
    ChallengeRequest,
    ChallengeRequestBudgetEstimate,
    ChallengeRequestGroupObjectPermission,
    ChallengeRequestUserObjectPermission,
    ChallengeSeries,
    ChallengeUserObjectPermission,
    OnboardingTask,
    OnboardingTaskGroupObjectPermission,
    OnboardingTaskUserObjectPermission,
)
from grandchallenge.core.admin import (
    GroupObjectPermissionAdmin,
    UserObjectPermissionAdmin,
)
from grandchallenge.core.templatetags.costs import millicents_to_euro
from grandchallenge.evaluation.utils import SubmissionKindChoices
from grandchallenge.subdomains.utils import reverse


@admin.register(Challenge)
class ChallengeAdmin(ModelAdmin):
    readonly_fields = (
        "short_name",
        "creator",
        "algorithm_phase_configuration_link",
        "algorithm_interface_configuration_links",
    )
    autocomplete_fields = ("publications",)
    ordering = ("-created",)
    list_display = (
        "short_name",
        "created",
        "hidden",
        "is_suspended",
        "is_active_until",
        "size_in_storage",
        "size_in_registry",
        "unassigned_storage_gb_display",
        "available_capacity_reservation_euros",
    )
    list_filter = (
        "is_suspended",
        "hidden",
    )
    search_fields = ("short_name",)

    def get_queryset(self, *args, **kwargs):
        return (
            super()
            .get_queryset(*args, **kwargs)
            .with_invoices_with_budget_authorization()
        )

    @admin.display(description="Unassigned storage")
    def unassigned_storage_gb_display(self, obj):
        return f"{obj.unassigned_storage_gb:.2f} GB"

    def available_capacity_reservation_euros(self, obj):
        return millicents_to_euro(
            obj.available_capacity_reservation_euro_millicents
        )

    @staticmethod
    def algorithm_phase_configuration_link(obj):
        return format_html(
            '<a href="{link}">{link}</a>',
            link=reverse(
                "evaluation:configure-algorithm-phases",
                kwargs={"challenge_short_name": obj.short_name},
            ),
        )

    @staticmethod
    def algorithm_interface_configuration_links(obj):
        phases = []
        for phase in obj.phase_set.filter(
            submission_kind=SubmissionKindChoices.ALGORITHM
        ).all():
            phases.append(
                format_html(
                    '<a href="{link}">{link}</a>',
                    link=reverse(
                        "evaluation:interface-list",
                        kwargs={
                            "challenge_short_name": obj.short_name,
                            "slug": phase.slug,
                        },
                    ),
                )
            )
        return format_html("<br>".join(phases)) if phases else "-"


@admin.register(ChallengeRequest)
class ChallengeRequestAdmin(ModelAdmin):
    readonly_fields = ("creator",)
    ordering = ("-created",)
    list_display = (
        "title",
        "short_name",
        "creator",
        "created",
        "status",
        "total_price",
    )
    actions = ["create_challenge", "send_status_update_email"]
    list_filter = ["status"]

    @admin.display(description="Total price")
    def total_price(self, obj):
        return obj.total_challenge_price

    @admin.action(description="Create challenge for this request")
    def create_challenge(self, request, queryset):
        for challengerequest in queryset:
            try:
                challengerequest.create_challenge()
            except ValidationError:
                self.message_user(
                    request,
                    f"There already is a challenge with short "
                    f"name: {challengerequest.short_name}",
                    messages.WARNING,
                )

    @admin.action(description="Send status update email to requester")
    def send_status_update_email(self, request, queryset):
        for challengerequest in queryset:
            if (
                challengerequest.status
                == challengerequest.ChallengeRequestStatusChoices.ACCEPTED
            ):
                try:
                    challenge = Challenge.objects.get(
                        short_name=challengerequest.short_name
                    )
                except Challenge.DoesNotExist:
                    challenge = challengerequest.create_challenge()
            else:
                challenge = None
            send_challenge_request_processed_update_email(
                challengerequest=challengerequest, challenge=challenge
            )


@admin.register(ChallengeRequestBudgetEstimate)
class ChallengeRequestBudgetEstimateAdmin(ModelAdmin):
    ordering = ("-created",)
    list_display = (
        "challenge_request__short_name",
        "short_description",
        "created",
        "total_challenge_price",
        "detail_link",
    )
    search_fields = (
        "id__startswith",
        "description",
        "challenge_request__short_name",
        "challenge_request__title",
    )
    list_filter = ("challenge_request__short_name",)
    list_select_related = ("challenge",)

    def get_queryset(self, request):
        return (
            super().get_queryset(request).select_related("challenge_request")
        )

    @admin.display(description="Description")
    def short_description(self, obj):
        return truncatechars(obj.description, 50)

    @admin.display(description="Link to share")
    def detail_link(self, obj):
        return format_html(
            '<a href="{url}">{url}</a>', url=obj.get_absolute_url()
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class OnTimeFilter(admin.SimpleListFilter):
    title = _("on time")
    parameter_name = "on_time"

    def lookups(self, *_, **__):
        return [
            ("yes", "Yes"),
            ("no", "No"),
        ]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            queryset = queryset.filter(is_overdue=False)
        elif self.value() == "no":
            queryset = queryset.filter(is_overdue=True)
        return queryset


@admin.action(
    description="Mark selected onboarding tasks complete",
    permissions=("change",),
)
def mark_task_complete(modeladmin, request, queryset):
    queryset.update(complete=True)

    modeladmin.message_user(
        request, f"{len(queryset)} Tasks marked as complete", messages.SUCCESS
    )


@admin.action(
    description="Move selected task' deadlines by 1 week",
    permissions=("change",),
)
def move_task_deadline_1_week(modeladmin, request, queryset):
    queryset.update(deadline=F("deadline") + timedelta(weeks=1))

    modeladmin.message_user(
        request,
        f"{len(queryset)} task deadlines moved 1 week",
        messages.SUCCESS,
    )


@admin.action(
    description="Move selected task' deadlines by 4 weeks",
    permissions=("change",),
)
def move_task_deadline_4_weeks(modeladmin, request, queryset):
    queryset.update(deadline=F("deadline") + timedelta(weeks=4))

    modeladmin.message_user(
        request,
        f"{len(queryset)} task deadlines moved 4 weeks",
        messages.SUCCESS,
    )


@admin.register(OnboardingTask)
class OnboardingTaskAdmin(ModelAdmin):
    ordering = (
        "challenge",
        "-deadline",
    )
    autocomplete_fields = ("challenge",)
    list_display = (
        "title",
        "challenge",
        "on_time",
        "complete",
        "deadline",
        "responsible_party",
    )
    list_filter = (
        OnTimeFilter,
        "complete",
        "challenge__short_name",
    )
    list_select_related = ("challenge",)
    search_fields = ("title", "description")
    actions = (
        mark_task_complete,
        move_task_deadline_1_week,
        move_task_deadline_4_weeks,
    )

    @admin.display(boolean=True)
    def on_time(self, obj):
        return not obj.is_overdue

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.with_overdue_status()


admin.site.register(ChallengeUserObjectPermission, UserObjectPermissionAdmin)
admin.site.register(ChallengeGroupObjectPermission, GroupObjectPermissionAdmin)
admin.site.register(
    ChallengeRequestUserObjectPermission, UserObjectPermissionAdmin
)
admin.site.register(
    ChallengeRequestGroupObjectPermission, GroupObjectPermissionAdmin
)
admin.site.register(ChallengeSeries)
admin.site.register(
    OnboardingTaskUserObjectPermission, UserObjectPermissionAdmin
)
admin.site.register(
    OnboardingTaskGroupObjectPermission, GroupObjectPermissionAdmin
)
