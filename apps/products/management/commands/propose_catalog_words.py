"""List the shelf words live catalogue rows use that no section has listed.

Read-only by design: this is the question a curator asks before the catalog tab
exists, and the answer decides what goes into a section's dropdown. A row whose
``category_name`` is unlisted still reaches the picker's rails (the facets count
whatever the rows carry) but has no Swahili label and no owner, so the next
typist invents a near-copy — "Televisheni" beside "TV" — and every shop that
taps one of them grows two shelves for one thing.

    python manage.py propose_catalog_words
    python manage.py propose_catalog_words --section food
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from apps.products.models import CatalogCategory, CatalogSection, MasterProduct


class Command(BaseCommand):
    help = 'Show category names in use that a catalog section has not listed yet (no writes).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--section', default='',
            help='only this section key (default: every active section)',
        )

    def handle(self, *args, **options):
        wanted = options['section'].strip().lower()
        sections = CatalogSection.objects.filter(is_active=True).order_by('sort_order', 'key')
        if wanted:
            sections = sections.filter(key=wanted)
            if not sections.exists():
                raise CommandError(f'No active catalog section keyed "{wanted}".')

        # A word listed in one section already has a Swahili label worth reusing.
        known_labels = {}
        for name, name_sw in CatalogCategory.objects.exclude(name_sw='').values_list('name', 'name_sw'):
            known_labels.setdefault(name.strip().lower(), name_sw)

        total_unlisted = 0
        for section in sections:
            listed = {
                name.strip().lower()
                for name in CatalogCategory.objects.filter(
                    section=section, is_active=True,
                ).values_list('name', flat=True)
            }
            used = (
                MasterProduct.objects.filter(section=section, is_active=True)
                .exclude(category_name='').values('category_name')
                .annotate(rows=Count('id')).order_by('-rows', 'category_name')
            )
            missing = [row for row in used if row['category_name'].strip().lower() not in listed]
            total_unlisted += len(missing)

            self.stdout.write('')
            self.stdout.write(self.style.MIGRATE_HEADING(
                f'{section.key} — {len(listed)} word(s) listed, {len(missing)} in use but unlisted'
            ))
            if not missing:
                self.stdout.write('  nothing to add.')
                continue
            for row in missing:
                label = known_labels.get(row['category_name'].strip().lower(), '')
                self.stdout.write(self.style.WARNING(
                    f"  '{row['category_name']}'  ({row['rows']} row(s))"
                    + (f"  suggested label: {label}" if label else '  needs a Swahili label')
                ))

        orphans = (
            MasterProduct.objects.filter(section__isnull=True, is_active=True)
            .exclude(category_name='').values('niche', 'category_name')
            .annotate(rows=Count('id')).order_by('niche', '-rows')
        )
        if orphans.exists():
            self.stdout.write('')
            self.stdout.write(self.style.MIGRATE_HEADING('Rows with no section (niche only)'))
            for row in orphans:
                self.stdout.write(self.style.ERROR(
                    f"  {row['niche'] or '(no niche)'} / '{row['category_name']}'"
                    f"  ({row['rows']} row(s)) — filing these needs a section, not a word."
                ))

        self.stdout.write('')
        if total_unlisted == 0 and not orphans.exists():
            self.stdout.write(self.style.SUCCESS(
                'Every word in use is listed. Nothing to add before the curator form opens.'))
        else:
            self.stdout.write(
                'List these in the catalog tab (or extend the seed migration) so the picker pills stay one per thing.')
