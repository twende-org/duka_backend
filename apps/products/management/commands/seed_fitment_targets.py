"""File the fitment branches the lead approved, and nothing else.

Prompt 7's audit (``docs/FITMENT-BACKFILL-AUDIT.md``) found 43 catalogue values that are fitment claims
wearing a size, and the lead approved the tree they belong to on 2027-01-01 with the corrections written
into :mod:`apps.products.fitment_backfill`: ``Canter`` under Mitsubishi Fuso and not Isuzu, ``Boxer``
under Bajaj and not TVS, ``Ax100`` under Suzuki, Mazda and Nissan filed as makes only, and the Apple
branch filed for a person to claim by hand. One list, read by the seed, the backfill and the tests.

    python manage.py seed_fitment_targets            # what would be filed (no writes)
    python manage.py seed_fitment_targets --apply    # file it

This is a command rather than a data migration because the branches are content, not schema: a migration
runs on every deploy whether anyone wanted it or not, and a curator who retired a make would find it
back the next release. It is idempotent — matched on the same key the database enforces uniqueness on,
per parent — so it can be re-run after each sheet lands, and re-run on production where a desk may have
filed ``Toyota > Hiace`` by hand first.

An existing branch is never rewritten. If a curator filed ``Samsung`` as ``other`` rather than ``make``,
or hung ``Boxer`` under a different make, that row is reported and left alone: the tree is theirs to
correct at the desk, and a backfill that "fixed" a spelling merchants have been tapping for months would
move the ground under their shelves.
"""
from collections import namedtuple

from django.core.management.base import BaseCommand

from apps.products.catalog_fields import fitment_key
from apps.products.fitment_backfill import APPROVED_TREE, tree_paths, unmatched_moves
from apps.products.models import CatalogSection, FitmentTarget

Step = namedtuple('Step', 'node section parent existing planned')


def label(step):
    """The branch as the desk prints it, so a run's output and a picker read the same way."""
    return ' > '.join(step.node.path)


def plan():
    """Each approved branch as ``existing`` (already filed) or ``planned`` (an unsaved row to file).

    Walked top-down, and a branch is looked up under the parent this run resolved for it, so ``Boxer``
    filed under a make the desk already has is matched rather than duplicated beside it. Nothing is
    saved here: ``--dry-run`` has to print exactly what ``--apply`` will write.
    """
    sections = {section.key: section for section in CatalogSection.objects.all()}
    resolved = {}
    steps = []
    for node in APPROVED_TREE:
        parent = resolved.get(node.path[:-1]) if len(node.path) > 1 else None
        name_key = fitment_key(node.path[-1])
        if len(node.path) > 1:
            # A parent this run has only *planned* has no key yet, so nothing can be filed under it:
            # looking it up would be a query that can only answer "no", and Django refuses the filter
            # on an unsaved row outright.
            existing = None if parent is None or parent.pk is None else \
                FitmentTarget.objects.filter(parent=parent, name_key=name_key).first()
        else:
            existing = FitmentTarget.objects.filter(parent__isnull=True, name_key=name_key).first()
        section = sections.get(node.lane)
        if existing is not None:
            resolved[node.path] = existing
            steps.append(Step(node, section, parent, existing, None))
            continue
        # A row built now and saved later: ``sort_order`` follows the approved order, which is the order
        # the desk shows the branches in, and the parent is saved ahead of the child by this same loop.
        planned = FitmentTarget(section=section, parent=parent, target_type=node.kind,
                                name=node.path[-1], sort_order=len(steps))
        resolved[node.path] = planned
        steps.append(Step(node, section, parent, None, planned))
    return steps


class Command(BaseCommand):
    help = 'File the fitment tree the lead approved on 2027-01-01 (idempotent; no writes without --apply).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='write the branches, creating only the ones that are not filed already',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='report only — the default, kept so a log can name the mode it was asked for',
        )

    def handle(self, *args, **options):
        if options['apply'] and options['dry_run']:
            self.stdout.write(self.style.ERROR('Choose one: --apply writes, --dry-run does not.'))
            return

        steps = plan()
        to_file = [step for step in steps if step.planned is not None]
        held = [step for step in steps if step.existing is not None]

        self.stdout.write(self.style.MIGRATE_HEADING(
            f'{len(APPROVED_TREE)} approved branch(es): {len(to_file)} to file, {len(held)} already there'))
        for step in held:
            # A branch filed a different way is said out loud rather than corrected: the name is what a
            # merchant taps, and a second spelling of the same make would split the picker.
            says = '' if step.existing.target_type == step.node.kind else \
                f'  (filed as {step.existing.target_type}, not {step.node.kind})'
            lane = '' if step.section and step.existing.section_id == step.section.id else '  (another vertical)'
            self.stdout.write(f'  filed  {label(step)}{says}{lane}')

        blocked = [step for step in to_file if step.section is None]
        for step in to_file:
            self.stdout.write(self.style.WARNING(
                f'  new    {label(step)}'
                + ('  — no such vertical, cannot file' if step.section is None else '')))
        if blocked:
            self.stdout.write(self.style.ERROR(
                f'  {len(blocked)} branch(es) name a vertical this database does not have. '
                'The lane is what keeps a Tecno handset out of a vehicle search, so they are not filed '
                'under a different one.'))
        to_file = [step for step in to_file if step.section is not None]

        gaps = unmatched_moves()
        if gaps:
            self.stdout.write(self.style.ERROR(
                f'{len(gaps)} mapping entr(y)(ies) name a branch the approved tree lacks: '
                + ', '.join(f'{rule.value} -> {rule.path}' for rule in gaps)
                + ' — fix fitment_backfill before claiming anything.'))

        if not options['apply']:
            self.stdout.write('')
            self.stdout.write(
                f'DRY RUN — nothing written. {len(to_file)} branch(es) would be filed. Re-run with --apply.')
            return

        filed = 0
        for step in to_file:
            # Parents come first in ``APPROVED_TREE``, so by the time a child is saved its parent has a
            # key to point at. A fresh run therefore needs no two-pass insert.
            step.planned.save()
            filed += 1
            self.stdout.write(f'  filed {label(step)} as {step.planned.target_type} #{step.planned.pk}')

        self.stdout.write('')
        active = FitmentTarget.objects.filter(is_active=True).count()
        self.stdout.write(self.style.SUCCESS(
            f'{filed} branch(es) filed; {active} active fitment branch(es) now answer a picker '
            f'(the approved tree is {len(tree_paths())} branches).'))
        self.stdout.write('Nothing was claimed against any of them. That is ``backfill_fitment``, and it '
                          'reports before it writes anything at all.')
