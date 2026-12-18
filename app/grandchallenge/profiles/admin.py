from allauth.mfa.utils import is_mfa_enabled
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

from grandchallenge.core.admin import (
    GroupObjectPermissionAdmin,
    UserObjectPermissionAdmin,
)
from grandchallenge.profiles.models import (
    BannedEmailAddress,
    BannedEmailDomain,
    UserProfile,
    UserProfileGroupObjectPermission,
    UserProfileUserObjectPermission,
)
from grandchallenge.profiles.tasks import deactivate_user
from grandchallenge.verifications.models import Verification


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    max_num = 1
    can_delete = False


@admin.action(
    description="Deactivate users",
    permissions=("change",),
)
def deactivate_users(modeladmin, request, queryset):
    for user in queryset.filter(is_active=True):
        deactivate_user.execute_on_commit(user_pk=user.pk)


@admin.action(
    description="Create manual verification using current email",
    permissions=("change",),
)
def create_manual_verification(modeladmin, request, queryset):
    for user in queryset.exclude(verification__isnull=False):
        Verification.objects.create(
            user=user,
            email=user.email,
        )


class UserProfileAdmin(UserAdmin):
    inlines = [UserProfileInline]
    autocomplete_fields = ("groups",)
    readonly_fields = ("user_permissions",)
    list_display = (
        "username",
        "date_joined",
        "last_login",
        "email",
        "first_name",
        "last_name",
        "is_active",
        "is_staff",
        "has_2fa_enabled",
    )
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_active",
        "user_profile__receive_newsletter",
        "user_profile__notification_email_choice",
        "user_profile__country",
    )
    actions = (deactivate_users, create_manual_verification)

    @admin.display(boolean=True, description="User has 2FA enabled")
    def has_2fa_enabled(self, obj):
        return is_mfa_enabled(obj)

    def has_add_permission(self, *args, **kwargs):
        return False


@admin.register(BannedEmailAddress)
class BannedEmailAddressAdmin(admin.ModelAdmin):
    list_display = ("pk", "created", "email", "reason")
    search_fields = ("email",)


@admin.register(BannedEmailDomain)
class BannedEmailDomainAdmin(admin.ModelAdmin):
    list_display = ("pk", "created", "domain", "reason")
    search_fields = ("domain",)


User = get_user_model()
admin.site.unregister(User)
admin.site.register(User, UserProfileAdmin)
admin.site.register(UserProfileUserObjectPermission, UserObjectPermissionAdmin)
admin.site.register(
    UserProfileGroupObjectPermission, GroupObjectPermissionAdmin
)
