from rest_framework.permissions import BasePermission

# pyrefly: ignore [missing-import]
from apps.core.catalog_policy import can_write_row, is_curator, is_lead


class IsPlatformAdmin(BasePermission):
    """Django ``is_staff`` is the platform-admin flag (the Firestore ``admins``
    collection in the legacy app); only these users see the admin API surface."""

    message = 'Platform admin access required.'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


class IsCatalogCurator(BasePermission):
    """Curation rights, which are not ``is_staff`` and never grant it.

    Object-level, the check narrows to the row's vertical, so one route cannot
    serve a phones curator's write against a grocery row.
    """

    message = 'Catalogue curator access required.'

    def has_permission(self, request, view):
        return bool(request.user and is_curator(request.user))

    def has_object_permission(self, request, view, obj):
        return can_write_row(request.user, obj)


class IsCatalogLead(BasePermission):
    """Publishing, rejecting and adding shelf words — the senior curator's work."""

    message = 'Catalogue lead access required.'

    def has_permission(self, request, view):
        return bool(request.user and is_lead(request.user))
