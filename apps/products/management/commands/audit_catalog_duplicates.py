"""Report the duplicates already sitting in the shared catalogue.

It was written to run before any uniqueness rule existed — a ``UniqueConstraint`` over live
rows that already collide fails inside ``migrate`` and stops a deploy halfway — and the rule
landed once it read clean. It stays for what the rule cannot say out loud: which rows collide
today (a rejected twin, or anything a restore or a raw write turns up), how loosely the shelf
words hold, and how much of the tree is empty.

Read-only on purpose, still: the desk that is arguing about a row should not settle it by
running a command that moves one.

``barcode`` compares filled codes only. Every seeded row has an empty barcode
deliberately, and 222 empty boxes are not 222 copies of one product.

    python manage.py audit_catalog_duplicates
    python manage.py audit_catalog_duplicates --coverage   # plus how full each vertical is
"""
from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from apps.products.models import CatalogCategory, CatalogSection, MasterProduct, Product
from apps.products.services import catalog_identity


def _identity(row):
    # The row's own stored key, because that is what the uniqueness rule enforces — a scan that
    # recomputed the folding would report a clean table while the rule kept refusing writes.
    # The fallback covers a row written before the column was backfilled.
    return row.identity_key or catalog_identity(row.brand, row.name)


def _word(text):
    """A shelf word compared the way a curator reads it: trimmed, case ignored."""
    return ' '.join(str(text or '').lower().split())



class Command(BaseCommand):
    help = 'List duplicate catalogue rows by brand+name and by filled barcode (no writes).'

    def add_arguments(self, parser):
        parser.add_argument('--coverage', action='store_true', help=(
            'Also report how full each vertical is: rows per section, which filed shelf words no '
            'row uses, which rows sit on a word a lead never filed, and what a rename would strand.'
        ))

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

        # The one thing that makes this scan lie now that the rule is in the table: a row whose
        # stored key was written around by an ``update()`` rather than a ``save()``. The rule
        # reads the key, so a stale one is a product the desk is refused for under another name.
        stale = [row for row in rows if row.identity_key != catalog_identity(row.brand, row.name)]
        if stale:
            self.stdout.write(self.style.ERROR(
                f'Rows whose stored identity disagrees with their own name: {len(stale)} — the '
                'uniqueness rule reads the stored key, so it is protecting a spelling nobody can '
                'see on these. First few: '
                + ', '.join(f'{str(row.pk)[:8]} {row.brand} {row.name}' for row in stale[:5])))

        if not identity_clashes and not barcode_clashes:
            self.stdout.write(self.style.SUCCESS('No duplicates found — a uniqueness rule can go live safely.'))

        if options.get('coverage'):
            self._coverage(rows)

    def _coverage(self, rows):
        """How much of the tree is actually filled, and how loosely it holds to its shelf words.

        A blank vertical and a full one both answer "how many rows" with a number; only the
        per-section split says whether a food merchant opening today would see anything.
        """
        words = list(CatalogCategory.objects.filter(is_active=True).values_list(
            'section_id', 'name', 'name_sw'))
        by_section, vocab = {}, {}
        for section_id, name, name_sw in words:
            by_section.setdefault(section_id, set()).add(_word(name))
            by_section[section_id].add(_word(name_sw))
            vocab.setdefault(section_id, []).append(_word(name))

        # A row is "tapped" when a live shop shelf points at it; that is the only number
        # that says whether merchants use the catalogue or still type products by hand.
        tapped = set(Product.objects.filter(is_active=True).values_list('master_product_id', flat=True))

        stats = {}
        stranded = 0
        used = {}
        for row in rows:
            key = row.section_id
            bucket = stats.setdefault(key, {'rows': 0, 'live': 0, 'pending': 0, 'tapped': 0,
                                           'coded': 0, 'sized': 0})
            bucket['rows'] += 1
            bucket['live'] += 1 if row.is_active else 0
            bucket['pending'] += 1 if row.review_status == 'pending' else 0
            bucket['tapped'] += 1 if row.pk in tapped else 0
            bucket['coded'] += 1 if row.barcode.strip() else 0
            bucket['sized'] += 1 if (row.size_options or row.colour_options) else 0
            word = _word(row.category_name)
            used.setdefault(key, set()).add(word)
            known = by_section.get(key, set())
            if row.is_active and known and word not in known:
                stranded += 1

        sections = {s.pk: s for s in CatalogSection.objects.filter(is_active=True)}
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('Coverage by vertical'))
        self.stdout.write(
            f"  {'vertical':<16}{'rows':>6}{'live':>6}{'pend':>6}{'tapped':>8}{'coded':>7}{'sized':>7}{'words':>7}{'unused':>8}")
        for pk in sorted(sections, key=lambda k: -stats.get(k, {'rows': 0})['rows']):
            s = sections[pk]
            bucket = stats.get(pk, {'rows': 0, 'live': 0, 'pending': 0, 'tapped': 0, 'coded': 0, 'sized': 0})
            listed = vocab.get(pk, [])
            unused = len([w for w in listed if w not in used.get(pk, set())])
            self.stdout.write(
                f"  {(s.name_sw or s.name)[:15]:<16}{bucket['rows']:>6}{bucket['live']:>6}"
                f"{bucket['pending']:>6}{bucket['tapped']:>8}{bucket['coded']:>7}{bucket['sized']:>7}"
                f"{len(listed):>7}{unused:>8}")

        orphaned = sum(1 for row in rows if row.section_id is None)
        untouched = sum(1 for row in rows if row.is_active and row.pk not in tapped)
        self.stdout.write('')
        self.stdout.write(self.style.WARNING(
            f'Rows linked to no vertical: {orphaned} — no curator owns them and no shop filter shows them.'))
        self.stdout.write(self.style.WARNING(
            f'Live rows never tapped into a shop: {untouched} — merchants still type these by hand.'))
        self.stdout.write(self.style.WARNING(
            f'Live rows on a word no lead filed: {stranded} — renaming a shelf word would strand them.'))
        # The other half of that sentence, now a row can carry a link: the words a rename still
        # cannot reach. Text is what a merchant's shelf is built from, so an unlinked row keeps
        # the spelling it was typed with however often the word behind it is retitled. It prints
        # at zero, like every other line here: a report that disappears when the table is clean is
        # indistinguishable from a server still running the code that came before it.
        unlinked = sum(1 for row in rows if row.category_name and not row.category_id)
        self.stdout.write(self.style.WARNING(
            f'Rows naming a shelf with text alone, no link: {unlinked} — a lead renaming that '
            'word changes the shelf, not these rows, so they keep the old spelling.'))
        # The other half of the same fear, one level up: a word with no Swahili label reaches a
        # merchant's shop as an English pill inside a Swahili interface, and the desk's own pill
        # then disagrees with the shelf the row was filed under.
        unlabelled = sum(1 for _, _, label in words if not str(label or '').strip())
        self.stdout.write(self.style.WARNING(
            f'Filed words carrying no Swahili label: {unlabelled} — merchants read these in '
            'English, and every vertical filled later inherits the mix.'))

    def _report(self, title, groups):
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(f'{title}: {len(groups)} clash(es)'))
        for group in sorted(groups, key=lambda g: -len(g)):
            self.stdout.write('  ' + '  |  '.join(
                f'{str(row.pk)[:8]} {row.brand} {row.name} '
                f'({row.niche}/{row.category_name}) carried by {row.shops_carrying}'
                for row in sorted(group, key=lambda r: (r.created_at, r.pk))
            ))
