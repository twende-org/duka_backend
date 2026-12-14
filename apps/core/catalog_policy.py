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
from datetime import timedelta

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


def readable_section_keys(user) -> list:
    """What this person may see. A lead reads every vertical, files in their own.

    Reviewing another team's queue means being able to open it, and a lead who can
    only see their own vertical cannot notice that the phones queue is empty.
    """
    if user is None or not getattr(user, 'is_authenticated', False):
        return []
    if user.is_superuser or is_lead(user):
        return list(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
    return curator_section_keys(user)


def can_write_section(user, section_key: str) -> bool:
    return bool(section_key) and section_key in curator_section_keys(user)


def can_read_section(user, section_key: str) -> bool:
    return bool(section_key) and section_key in readable_section_keys(user)


def row_section_key(row) -> str:
    """The vertical a row belongs to: its link when it has one, its lane otherwise.

    Both name the same shelf, and a row with neither is nobody's.
    """
    section = getattr(row, 'section', None)
    return section.key if section is not None else (getattr(row, 'niche', '') or '')


def can_write_row(user, row) -> bool:
    """Only inside their own vertical — and, for a curator, only their own rows.

    ``section`` is nullable on a catalogue row (it is derived from the category
    pick), so the vertical is read from the link when present and from ``niche``
    otherwise: both name the same shelf, and a row with neither is nobody's.
    """
    if not can_write_section(user, row_section_key(row)):
        return False
    if user.is_superuser:
        return True
    # Teammates' rows are visible but not editable, so one vertical cannot end up
    # with two people overwriting each other's typing. Rows filed before the
    # review queue existed (no submitter) stay editable by anyone in the vertical.
    owner = getattr(row, 'submitted_by', '') or ''
    return not owner or owner == str(user.pk)


def can_retire_row(user, row) -> bool:
    """Switching a row off is a lead's cleanup, not only the typist's own edit.

    ``can_write_row`` keeps teammates out of each other's typing, which is right while
    both people are working on the row — but it also left a bad live row unswitch-offable
    once its typist left, while ``restore/`` already lets that same lead put it back.
    Retiring is reversible inside the undo window and writes the same audit row, so the
    lead's half of that pair is the one that has to be open. Editing another person's
    row stays closed: that is the overwrite this rule exists to stop.
    """
    if can_write_row(user, row):
        return True
    return bool(is_lead(user) and can_write_section(user, row_section_key(row)))


#: How many rows one person may file or edit per day. A typo at fifteen an hour is
#: a typo; the same typo at four hundred pollutes every shop that taps them in.
CURATOR_DAILY_WRITE_CAP = 150
#: How long a switched-off row can be put back from its own audit snapshot.
CATALOG_UNDO_WINDOW_DAYS = 7


def seconds_to_daily_reset(user) -> int:
    """Retry-After for a capped curator: the cap is per local day, not per hour."""
    now = timezone.localtime()
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((midnight - now).total_seconds()))


def writes_left_today(user) -> int:
    """Edits this account may still make today. ``-1`` means no cap (superuser).

    Counted from ``CatalogEdit``, which the server writes on every catalogue
    change — the client cannot talk its way past the cap by not counting itself.
    """
    if user is None or not getattr(user, 'is_authenticated', False):
        return 0
    if user.is_superuser:
        return -1
    # Imported here: the audit trail lives with the catalogue, and this module is
    # the only place allowed to decide what a curator may do with it.
    from apps.products.models import CatalogEdit

    used = CatalogEdit.objects.filter(
        editor=str(user.pk), action__in=('created', 'edited'), created_at__date=timezone.localdate(),
    ).count()
    return max(0, CURATOR_DAILY_WRITE_CAP - used)
