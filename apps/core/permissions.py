from rest_framework.permissions import BasePermission

# pyrefly: ignore [missing-import]
from apps.core.catalog_policy import (
    can_retire_row, can_write_row, can_write_section, is_curator, is_lead, row_section_key,
)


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
        """Say which rule refused, because the two refusals need different fixes.

        A curator who was denied for the vertical has to be granted it; one denied because
        a teammate typed that row has to ask a lead. Both used to read "access required",
        which sends the person looking for a permission they already hold.
        """
        key = row_section_key(obj)
        if not can_write_section(request.user, key):
            self.message = f'"{key or "This row"}" is not one of your verticals.'
            return False
        retiring = request.method == 'DELETE'
        allowed = can_retire_row(request.user, obj) if retiring else can_write_row(request.user, obj)
        if not allowed:
            owner = getattr(obj, 'submitted_by', '') or ''
            self.message = (
                'This row was filed by another typist. Only they can change it, or a lead '
                'for your vertical can switch it off.' if owner else
                'Only a lead for this vertical can do that.'
            )
        return allowed


class IsCatalogLead(BasePermission):
    """Publishing, rejecting and adding shelf words — the senior curator's work."""

    message = 'Catalogue lead access required.'

    def has_permission(self, request, view):
        return bool(request.user and is_lead(request.user))
