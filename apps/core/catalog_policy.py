"""Who may do catalogue work, and to which rows.

Every catalogue route is meant to ask this module and nothing else. The rules are
short, so the danger is not complexity but a later route inventing its own
version of "is this their section" and getting it subtly wrong — most likely by
reading ``is_staff``, which also opens payments, every shop and the Django admin
to a person hired to type product names.

A section grant is the ceiling: an empty ``catalog_sections`` means no access, so a
mis-clicked grant cannot expose the whole catalogue, and a grant with a past
``curator_until`` stops working on its own without anyone remembering to revoke it.
"""
from django.utils import timezone

# pyrefly: ignore [missing-import]
from apps.products.models import CatalogSection


def is_curator(user) -> bool:
    """Active catalogue curator, or a superuser (who may do everything here)."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True
    if not user.is_catalog_curator:
        return False
    return not is_expired(user)


def is_expired(user) -> bool:
    return bool(getattr(user, 'curator_until', None) and user.curator_until <= timezone.now())


def is_lead(user) -> bool:
    """A lead publishes others' rows and adds shelf words; a curator only files."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    return bool(user.is_superuser or (user.is_catalog_lead and is_curator(user)))


def curator_section_keys(user) -> list:
    """The vertical keys this person may file into, in panel order."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return []
    if user.is_superuser:
        return list(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
    if not is_curator(user):
        return []
    return list(
        user.catalog_sections.filter(is_active=True).order_by('sort_order', 'name')
        .values_list('key', flat=True)
    )


def can_write_section(user, section_key: str) -> bool:
    return bool(section_key) and section_key in curator_section_keys(user)


def can_write_row(user, row) -> bool:
    """Only inside their own vertical — and, for a curator, only their own rows.

    ``section`` is nullable on a catalogue row (it is derived from the category
    pick), so the vertical is read from the link when present and from ``niche``
    otherwise: both name the same shelf, and a row with neither is nobody's.
    """
    section = getattr(row, 'section', None)
    key = section.key if section is not None else (getattr(row, 'niche', '') or '')
    if not can_write_section(user, key):
        return False
    if user.is_superuser:
        return True
    # Teammates' rows are visible but not editable, so one vertical cannot end up
    # with two people overwriting each other's typing. Rows filed before the
    # review queue existed (no submitter) stay editable by anyone in the vertical.
    owner = getattr(row, 'submitted_by_id', None)
    return owner is None or str(owner) == str(user.pk)
