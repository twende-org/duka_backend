"""Move the fitment claims a lead approved out of the free-text columns and into the fits table.

The audit and the approvals are Prompt 7's: ``docs/FITMENT-BACKFILL-AUDIT.md`` lists the 70 values that
were read and judged, and :mod:`apps.products.fitment_backfill` holds the tables the lead approved on
2027-01-01. This command applies them and adds nothing of its own — a value is touched only if it is
named in that module, which is what makes a second run cost nothing:

    python manage.py backfill_fitment            # the whole table, no writes
    python manage.py backfill_fitment --apply    # file the claims, prune the sizes

Three sources are read, because that is where the answers went: ``size_options`` (a van model wearing a
bucket's place), a bracketed product name — ``(Samsung A15/A25/A54)`` — and any ``attributes`` key called
``fitment``, ``compatibility`` or ``fits``, which no row in the audited database has, and the audit
reported that as the finding it is.

Two of the three are read-only by design. Only ``size_options`` is pruned, because a product's name is
what the duplicate guard folds and what a merchant recognises: rewriting ``Clear Tempered Glass
(Samsung A15/A25/A54)`` to ``Clear Tempered Glass`` would fold one row onto another and take out of the
catalogue the very words a customer types. The claim is filed beside the name and the name stays.

Nothing is invented. A move needs its branch filed already (``seed_fitment_targets --apply``), so the
three commands run in a known order and a half-seeded tree costs a line in the skip list instead of a
claim pointing at a branch nobody approved.
"""
from collections import namedtuple
from types import SimpleNamespace

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.products.fitment_backfill import (
    AUDIT_DAY, FITMENT_ATTRIBUTE_KEYS, bracketed_words, flag_for, fit_note, fits_itself, move_for,
    partial_move, split_chips,
)
from apps.products.models import FitmentTarget, MasterProduct, MasterProductCompatibility
from apps.products.services import catalog_snapshot, log_catalog_edit

#: Who did it, when no person did. ``CatalogEdit`` keeps the editor as text so the trail outlives the
#: account, and a run of this command has to read as a run of this command rather than as a curator.
ACTOR = SimpleNamespace(pk='', email=f'backfill_fitment {AUDIT_DAY}')

Planned = namedtuple('Planned', 'row source value path target reason verdict')
Line = namedtuple('Line', 'row source value reason verdict')


def lane_of(row):
    """The vertical a row belongs to, which is what keeps a handset model out of a vehicle claim.

    A row with no vertical is skipped rather than tried against every lane: unsectioned rows are the
    leftovers a sheet landed before the lanes existed, and a word on one of them carries no evidence
    about what it means.
    """
    return row.section.key if row.section_id and row.section else ''


def candidates(row):
    """``[(source, value)]`` — every place this row could be stating a fit.

    The source is carried through to the report and to the write because it decides what happens after
    the claim: a value read out of ``size_options`` is pruned from it, a value read out of a name is not.
    """
    out = []
    for entry in (row.size_options or []):
        value = entry if isinstance(entry, str) else (entry or {}).get('value')
        if value:
            out.append(('size_options', str(value)))
    for value in bracketed_words(row.name):
        out.append(('name', value))
    for key, value in (row.attributes or {}).items():
        if str(key).strip().lower() in FITMENT_ATTRIBUTE_KEYS:
            out.append((f'attributes.{key}', str(value)))
    return out


def branch_label(target):
    """A branch as ``make > model > engine`` — the label the approved table is written with.

    Three parents deep, because that is the deepest the app reads a branch anywhere else and the deepest
    the approved tree goes; a fourth level would name itself differently here than in the picker.
    """
    names = []
    node = target
    while node is not None and len(names) <= 3:
        names.append(node.name)
        node = getattr(node, 'parent', None)
    return ' > '.join(reversed(names))


def judge(row, lane, source, value, branches, held_pairs):
    """One filed value's verdict, or ``None`` when no table entry speaks for it.

    The order is the whole safety argument. A chip naming two branches, a chip naming an approved model
    plus a word that changes it, a refusal and a confirmed size all stop before any write. An approved
    move goes only when its branch is filed, active, in the vertical the lead approved, and not already
    claimed — everything else costs a line on the report.
    """
    splits = split_chips(lane, value)
    if splits:
        return Line(row, source, value,
                    'one chip names ' + ' and '.join(f'"{path}"' for path in splits)
                    + ' — split the entry at the desk', 'skip')
    rule = move_for(lane, value)
    if rule is None:
        partial = partial_move(lane, value)
        if partial is not None:
            approved, extra = partial
            return Line(row, source, value,
                        f'"{approved.path}" is approved and this says more ({" ".join(extra)}) — a person files it',
                        'skip')
        flag = flag_for(lane, value)
        if flag is None:
            return None
        return Line(row, source, value, flag.reason, 'keep' if flag.kind == 'keep' else 'skip')
    if fits_itself(row, rule.value):
        # ``Galaxy A15`` and ``Salvage Engine 2.5 D4D`` are rows the catalogue sells as themselves. A phone
        # does not fit a phone, and an engine does not fit itself. The cost is a row whose own name repeats
        # a model it also fits — a Fuel Filter called ``D4D`` claiming the D4D engine — and that one is a
        # person's call at the desk, which is the cheaper direction to be wrong in.
        return Line(row, source, value, 'the row is itself this product, not something that fits it', 'skip')
    target = branches.get(rule.path)
    if target is None:
        return Line(row, source, value,
                    f'"{rule.path}" is not filed — run seed_fitment_targets --apply first', 'skip')
    if not target.is_active:
        return Line(row, source, value, f'"{rule.path}" is switched off', 'skip')
    if target.section_id and target.section_id != row.section_id:
        return Line(row, source, value,
                    f'"{rule.path}" is filed under another vertical, so a {lane} row cannot claim it', 'skip')
    if not target.section_id and target.target_type != 'make':
        # A make may span verticals — Toyota's parts and a Toyota forklift are one make in two lanes — but
        # a model or a device with no vertical would answer a vehicle search with a phone case.
        return Line(row, source, value, f'"{rule.path}" has no vertical filed on it', 'skip')
    if (row.pk, target.pk) in held_pairs:
        return Line(row, source, value, f'already claimed against "{rule.path}"', 'skip')
    return Planned(row, source, value, rule.path, target, rule.reason, 'move')


class Command(BaseCommand):
    help = 'Report the approved fitment moves; --apply files the claims and prunes the sizes they came from.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='file each approved claim, drop the word from size_options, and write a CatalogEdit per row',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='report only — the default, kept so a log can name the mode it was asked for',
        )

    def handle(self, *args, **options):
        if options['apply'] and options['dry_run']:
            self.stdout.write(self.style.ERROR('Choose one: --apply writes, --dry-run does not.'))
            return

        branches = {}
        for target in FitmentTarget.objects.select_related('section', 'parent__parent__parent'):
            branches.setdefault(branch_label(target), target)
        held_pairs = set(MasterProductCompatibility.objects.values_list(
            'master_product_id', 'fitment_target_id'))

        rows = list(MasterProduct.objects.select_related('section').order_by('name'))
        moves, skips, keeps, other = [], [], [], 0
        for row in rows:
            lane = lane_of(row)
            if not lane:
                continue
            for source, value in candidates(row):
                verdict = judge(row, lane, source, value, branches, held_pairs)
                if verdict is None:
                    other += 1
                elif verdict.verdict == 'move':
                    moves.append(verdict)
                elif verdict.verdict == 'skip':
                    skips.append(verdict)
                else:
                    keeps.append(verdict)

        self.stdout.write(self.style.MIGRATE_HEADING(
            f'{len(rows)} catalogue row(s) read against the table the lead approved {AUDIT_DAY}'))
        self._block(f'Moves — {len(moves)} value(s) on '
                    f'{len({item.row.pk for item in moves})} row(s)', moves, self.style.SUCCESS)
        self._block(f'Skipped — {len(skips)} value(s) named in the audit and not approved to move',
                    skips, self.style.WARNING)
        self._block(f'Kept — {len(keeps)} value(s) the lead confirmed are sizes', keeps)

        self.stdout.write('')
        self.stdout.write(
            f'{other} further value(s) are named in no table and are left exactly as filed. This command '
            'never removes a value it cannot point at in the approved mapping.')
        unseeded = [item for item in skips if 'not filed' in item.reason]
        if unseeded:
            self.stdout.write(self.style.WARNING(
                f'  {len(unseeded)} of the skips need the tree filed first: seed_fitment_targets --apply'))

        if not options['apply']:
            self.stdout.write('')
            self.stdout.write('DRY RUN — nothing written. Re-run with --apply to file these claims.')
            return
        if not moves:
            self.stdout.write('')
            self.stdout.write('Nothing to file: every approved value is either already claimed or has no '
                              'branch to point at yet.')
            return

        with transaction.atomic():
            filed, pruned, edits = self.apply(moves)

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'{filed} claim(s) filed unverified, {pruned} size entry(ies) pruned, {edits} row(s) '
            'recorded in the catalogue trail.'))
        self.stdout.write('Each claim is ``is_verified=False``: a curator confirms it at the desk, and the '
                          'merchant shelf and the storefront answer to the claim from the moment it exists. '
                          'Run backfill_variants next — it now refuses while an approved model word is still '
                          'a size.')

    def _block(self, heading, items, style=None):
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(heading))
        if not items:
            self.stdout.write('  none')
            return
        for item in sorted(items, key=lambda entry: (entry.row.name, entry.source, entry.value.lower())):
            detail = f'→ {item.path}' if item.verdict == 'move' else item.reason
            self.stdout.write((style or self.style.HTTP_INFO)(
                f'  {item.row.name} · {item.source} · {item.value}  {detail}'))

    def apply(self, moves):
        """File the claims and prune the lists, every row's change kept inside one transaction."""
        by_row = {}
        for item in moves:
            by_row.setdefault(item.row, []).append(item)
        claims = pruned = edits = 0
        for row, planned in by_row.items():
            before = catalog_snapshot(row)
            # Pruned on the exact spelling the report named, never on a pattern. Every size entry is
            # judged on its own, so ``Hiace`` and ``Toyota Hiace`` on one row arrive as two moves and both
            # go, while a chip reading ``Hiace/Prado`` cannot vanish on the strength of the half that was
            # claimed — a lost word in a size list is a lost product option.
            from_size = {item.value for item in planned if item.source == 'size_options'}
            kept = []
            for entry in (row.size_options or []):
                value = entry if isinstance(entry, str) else (entry or {}).get('value')
                if value and str(value) in from_size:
                    pruned += 1
                    continue
                kept.append(entry)
            if kept != list(row.size_options or []):
                row.size_options = kept
                # ``save`` and not an ``update``: the variant mirror and the code index are kept in step by
                # it, so a chip a shop is stocked on goes inactive instead of stranding the shelf.
                row.save()
            for item in planned:
                created, _claim = MasterProductCompatibility.objects.get_or_create(
                    master_product=row, fitment_target=item.target,
                    defaults={'fit_note': fit_note(item.source), 'is_verified': False})
                claims += 1 if created else 0
            after = catalog_snapshot(row)
            if after != before:
                log_catalog_edit(row, ACTOR, 'edited', before, after)
                edits += 1
        return claims, pruned, edits
