from django.contrib import admin
from django.db import models

from grandchallenge.challenges.models import Challenge
from grandchallenge.core.admin import (
    GroupObjectPermissionAdmin,
    UserObjectPermissionAdmin,
)
from grandchallenge.core.templatetags.bleach import md2html
from grandchallenge.core.templatetags.costs import euro, millicents_to_euro
from grandchallenge.invoices.models import (
    Invoice,
    InvoiceGroupObjectPermission,
    InvoiceUserObjectPermission,
    PaymentStatusChoices,
    PaymentTypeChoices,
)


class DueStatusChoices(models.TextChoices):
    DUE = "DUE", "Due"
    OVERDUE = "OVERDUE", "Overdue"


class OverdueListFilter(admin.SimpleListFilter):
    title = "Due status"
    parameter_name = "due_status"

    def lookups(self, *_, **__):
        return DueStatusChoices.choices

    def queryset(self, request, queryset):
        if self.value() == DueStatusChoices.DUE:
            queryset = queryset.filter(is_due=True)
        elif self.value() == DueStatusChoices.OVERDUE:
            queryset = queryset.filter(is_overdue=True)
        return queryset


class ToCheckFilter(admin.SimpleListFilter):
    title = "to check"
    parameter_name = "to_check"

    def lookups(self, request, model_admin):
        return [("1", "Yes")]

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.to_check()
        return queryset


class IsExpiredFilter(admin.SimpleListFilter):
    title = "is expired"
    parameter_name = "is_expired"

    def lookups(self, request, model_admin):
        return [("1", "Yes"), ("0", "No")]

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(is_expired=True)
        elif self.value() == "0":
            return queryset.filter(is_expired=False)
        return queryset


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        "challenge",
        "internal_invoice_number_display",
        "payment_type",
        "payment_status",
        "total_reservation_euros",
        "storage_cost_euro_millicents",
        "percent_compute_budget_consumed_display",
        "consumed_capacity_reservation_percent_display",
        "issued_on",
        "expires_on",
        "last_checked_on",
        "is_expired",
        "utilization_priority",
        "internal_comments",
    )
    list_filter = (
        OverdueListFilter,
        ToCheckFilter,
        IsExpiredFilter,
        "payment_status",
        "payment_type",
        "challenge__short_name",
    )
    BASE_FIELDSETS = [
        (
            None,
            {
                "fields": [
                    "created",
                    "challenge",
                    "payment_type",
                    "payment_status",
                    "utilization_priority",
                    "total_reservation_euros",
                    "internal_comments",
                    "internal_invoice_number",
                    "internal_client_number",
                ]
            },
        ),
        (
            "Dates",
            {
                "fields": [
                    "issued_on",
                    "paid_on",
                    "last_checked_on",
                    "follow_up_on",
                    (
                        "expires_on",
                        "is_expired",
                    ),
                ]
            },
        ),
        (
            "Budget Costs",
            {
                "fields": [
                    "support_reservation_euros",
                    "capacity_reservation_euros",
                ]
            },
        ),
        (
            "Budget Usage",
            {
                "fields": [
                    "percent_compute_budget_consumed_display",
                    "consumed_capacity_reservation_percent_display",
                    "available_compute_cost",
                    "approved_compute_cost",
                    "consumed_compute_cost",
                    "write_off_compute_cost",
                    "authorized_capacity_reservation_euros",
                    "available_capacity_reservation_euros",
                    "consumed_capacity_reservation_euros",
                    "written_off_capacity_reservation_euros",
                    "storage_price_euro_millicents_per_gb_per_year",
                    "storage_retention_years",
                    "storage_price_euro_millicents_per_gb_for_retention_period",
                    "storage_cost_euro_millicents",
                ]
            },
        ),
        (
            "Billing details",
            {
                "fields": [
                    "external_reference",
                    "billing_address",
                    "contact_name",
                    "contact_email",
                    "vat_number",
                    "invoice_request_text",
                ]
            },
        ),
    ]
    autocomplete_fields = ("challenge",)
    readonly_fields = [
        "created",
        "invoice_request_text",
        "percent_compute_budget_consumed_display",
        "consumed_capacity_reservation_percent_display",
        "available_compute_cost",
        "approved_compute_cost",
        "consumed_compute_cost",
        "write_off_compute_cost",
        "authorized_capacity_reservation_euros",
        "available_capacity_reservation_euros",
        "consumed_capacity_reservation_euros",
        "written_off_capacity_reservation_euros",
        "storage_price_euro_millicents_per_gb_for_retention_period",
        "storage_cost_euro_millicents",
        "invoice_consumed_compute_cost",
        "total_reservation_euros",
        "is_expired",
        "challenge_compute_cost_euro_millicents",
        "challenge_total_projected_storage",
        "challenge_total_paid_compute_costs",
        "challenge_total_paid_storage_costs",
        "challenge_unpaid_storage_costs",
        "suggested_total_postpaid_amount",
        "compute_cost_share",
        "surplus",
        "suggested_compute_cost_for_postpaid",
        "suggested_storage_cost_for_postpaid",
        "utilization_priority",
    ]

    ordering = ["-created"]

    @admin.display(description="Total")
    def total_reservation_euros(self, obj):
        if obj.total_reservation_euros:
            return euro(obj.total_reservation_euros, decimal_places=0)
        else:
            return ""

    @admin.display(description="Number")  # Reduce column width
    def internal_invoice_number_display(self, obj):
        return obj.internal_invoice_number

    @admin.display(ordering="expires_on", description="Expired?")
    def is_expired(self, obj):
        return "Expired" if obj.is_expired else "-"

    def available_compute_cost(self, obj):
        return millicents_to_euro(obj.available_compute_cost_euro_millicents)

    def approved_compute_cost(self, obj):
        return millicents_to_euro(obj.approved_compute_cost_euro_millicents)

    def consumed_compute_cost(self, obj):
        return millicents_to_euro(obj.consumed_compute_cost_euro_millicents)

    def write_off_compute_cost(self, obj):
        return millicents_to_euro(obj.write_off_compute_cost_euro_millicents)

    def authorized_capacity_reservation_euros(self, obj):
        return millicents_to_euro(
            obj.authorized_capacity_reservation_euro_millicents
        )

    def available_capacity_reservation_euros(self, obj):
        return millicents_to_euro(
            obj.available_capacity_reservation_euro_millicents
        )

    def consumed_capacity_reservation_euros(self, obj):
        return millicents_to_euro(
            obj.consumed_capacity_reservation_euro_millicents
        )

    def written_off_capacity_reservation_euros(self, obj):
        return millicents_to_euro(
            obj.written_off_capacity_reservation_euro_millicents
        )

    @admin.display(description="Consumed compute cost charged to this invoice")
    def invoice_consumed_compute_cost(self, obj):
        return self.consumed_compute_cost(obj)

    def challenge_compute_cost_euro_millicents(self, obj):
        return millicents_to_euro(obj.challenge.compute_cost_euro_millicents)

    @admin.display(
        description="Challenge projected total storage costs (for 5 years)"
    )
    def challenge_total_projected_storage(self, obj):
        return millicents_to_euro(
            obj.challenge.total_projected_storage_cost_euro_millicents
        )

    def challenge_total_paid_storage_costs(self, obj):
        return millicents_to_euro(
            obj.challenge.total_paid_storage_costs_euro_millicents
        )

    def challenge_total_paid_compute_costs(self, obj):
        return millicents_to_euro(
            obj.challenge.total_paid_compute_costs_euro_millicents
        )

    def challenge_unpaid_storage_costs(self, obj):
        return millicents_to_euro(
            obj.challenge.unpaid_storage_costs_euro_millicents
        )

    def total_unpaid_costs(self, obj):
        if obj.total_unpaid_costs_euro_millicents:
            return euro(obj.total_unpaid_costs_euro_millicents)
        else:
            return None

    def suggested_total_postpaid_amount(self, obj):
        return millicents_to_euro(
            obj.suggested_total_postpaid_amount_euro_millicents
        )

    def surplus(self, obj):
        return millicents_to_euro(obj.surplus_euro_millicents)

    @admin.display(
        description="Compute share based on all costs (projected storage + utilized compute) for the challenge"
    )
    def compute_cost_share(self, obj):
        if obj.total_unpaid_costs_euro_millicents:
            return f"{round(obj.challenge.compute_cost_share * 100, 2)} %"
        else:
            return "-"

    def suggested_compute_cost_for_postpaid(self, obj):
        if obj.total_unpaid_costs_euro_millicents:
            return millicents_to_euro(
                obj.suggested_compute_cost_euro_millicents
            )
        else:
            return "-"

    def suggested_storage_cost_for_postpaid(self, obj):
        if obj.total_unpaid_costs_euro_millicents:
            return millicents_to_euro(
                obj.suggested_storage_cost_euro_millicents
            )
        else:
            return "-"

    @admin.display(ordering="utilization_priority")
    def utilization_priority(self, obj):
        return obj.utilization_priority

    @admin.display(description="Consumed compute budget")
    def percent_compute_budget_consumed_display(self, obj):
        value = obj.percent_compute_budget_consumed
        if value is None:
            return "-"
        return f"{value}%"

    @admin.display(description="Consumed total budget")
    def consumed_capacity_reservation_percent_display(self, obj):
        value = obj.consumed_capacity_reservation_percent
        if value is None:
            return "-"
        else:
            return f"{value}%"

    def has_delete_permission(self, request, obj=None):
        # invoices cannot be deleted
        return False

    def invoice_request_text(self, obj):
        required = {
            "Amount": f"{obj.total_reservation_euros} Euro",
            "Billing address": obj.billing_address,
            "Contact person": obj.contact_name,
            "Contact email": obj.contact_email,
            "VAT number": obj.vat_number,
        }
        optional = {
            "Payment reference identifier": obj.external_reference,
        }

        warning_text = ""
        for key, value in required.items():
            if not value:
                warning_text += f"Warning: {key} is not provided.<br>"
        if warning_text:
            warning_text = f'<div class="errornote">{warning_text}</div>'

        invoice_request_details = '<div class="invoice-example-text">'

        invoice_request_details += f"See below for the billing information for the {obj.challenge.short_name!r} challenge.<br><br>"

        for key, value in required.items():
            invoice_request_details += f"<strong>{key}</strong>:"
            invoice_request_details += f"<pre>{value}</pre>"
        for key, value in optional.items():
            if value:
                invoice_request_details += f"<strong>{key}</strong>:"
                invoice_request_details += f"<pre>{value}</pre>"

        invoice_request_details += "</div>"

        return md2html(warning_text + invoice_request_details)

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .prefetch_related(
                models.Prefetch(
                    "challenge",
                    queryset=Challenge.objects.with_invoices_with_budget_authorization(),
                )
            )
            .with_overdue_status()
            .with_budget_authorization()
            .with_utilization_priority_per_challenge()
        )

    def get_fieldsets(self, request, obj=None):
        fieldsets = list(self.BASE_FIELDSETS)
        if (
            obj
            and obj.payment_type == PaymentTypeChoices.POSTPAID
            and obj.payment_status == PaymentStatusChoices.INITIALIZED
        ):
            fieldsets.append(
                (
                    "Postpaid invoice calculations",
                    {
                        "fields": [
                            "consumed_capacity_reservation_euros",
                            "challenge_compute_cost_euro_millicents",
                            "challenge_total_projected_storage",
                            "challenge_total_paid_compute_costs",
                            "challenge_total_paid_storage_costs",
                            "challenge_unpaid_storage_costs",
                            "invoice_consumed_compute_cost",
                            "suggested_total_postpaid_amount",
                            "compute_cost_share",
                            "surplus",
                            "suggested_compute_cost_for_postpaid",
                            "suggested_storage_cost_for_postpaid",
                        ],
                    },
                ),
            )
        return fieldsets


admin.site.register(InvoiceUserObjectPermission, UserObjectPermissionAdmin)
admin.site.register(InvoiceGroupObjectPermission, GroupObjectPermissionAdmin)
