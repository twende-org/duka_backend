"""Report the duplicates already sitting in the shared catalogue.

Read-only on purpose: this runs before any uniqueness rule is added, because a
``UniqueConstraint`` on live rows that collide aborts ``migrate`` and stops the
deploy mid-release. The scan answers the question the constraint cannot — which
rows already clash, and which of them merchants actually carry.

``barcode`` compares filled codes only. Every seeded row has an empty barcode
deliberately, and 222 empty boxes are not 222 copies of one product.

    python manage.py audit_catalog_duplicates
"""
from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from apps.products.models import MasterProduct
from apps.products.services import catalog_identity


def _identity(row):
    # The curator form and the importer refuse on this same folding, so a row that
    # scans clean here is a row they will accept.
    return catalog_identity(row.brand, row.name)


class Command(BaseCommand):
    help = 'List duplicate catalogue rows by brand+name and by filled barcode (no writes).'

    def handle(self, *args, **options):
        rows = list(MasterProduct.objects.select_related('section').annotate(
            shops_carrying=Count(
                'shop_products__shop', distinct=True,
                filter=Q(shop_products__is_active=True),
            ),
        ))

        by_identity, by_barcode = {}, {}
        for row in rows:
            by_identity.setdefault(_identity(row), []).append(row)
            if row.barcode.strip():
                by_barcode.setdefault(row.barcode.strip(), []).append(row)

        identity_clashes = [group for group in by_identity.values() if len(group) > 1]
        barcode_clashes = [group for group in by_barcode.values() if len(group) > 1]

        self.stdout.write(f'{len(rows)} catalogue rows checked.')
        self._report('Same brand and name', identity_clashes)
        self._report('Same barcode', barcode_clashes)

        blanks = sum(1 for row in rows if not row.barcode.strip())
        self.stdout.write('')
        self.stdout.write(self.style.WARNING(
            f'{blanks} rows carry no barcode, so they are never treated as duplicates of each other.'))
        if not identity_clashes and not barcode_clashes:
            self.stdout.write(self.style.SUCCESS('No duplicates found — a uniqueness rule can go live safely.'))

    def _report(self, title, groups):
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(f'{title}: {len(groups)} clash(es)'))
        for group in sorted(groups, key=lambda g: -len(g)):
            self.stdout.write('  ' + '  |  '.join(
                f'{str(row.pk)[:8]} {row.brand} {row.name} '
                f'({row.niche}/{row.category_name}) carried by {row.shops_carrying}'
                for row in sorted(group, key=lambda r: (r.created_at, r.pk))
            ))
