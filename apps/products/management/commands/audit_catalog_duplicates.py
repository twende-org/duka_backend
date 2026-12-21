"""Report the duplicates already sitting in the shared catalogue.

It was written to run before any uniqueness rule existed — a ``UniqueConstraint`` over live
rows that already collide fails inside ``migrate`` and stops a deploy halfway — and the rule
landed once it read clean. It stays for what the rule cannot say out loud: which rows collide
today (a rejected twin, or anything a restore or a raw write turns up), how loosely the shelf
words hold, and how much of the tree is empty.

Read-only on purpose, still: the desk that is arguing about a row should not settle it by
running a command that moves one.

``barcode`` compares filled codes only — and every code a row states, the family's and each size
and colour's, since those are the boxes a shop sells. Every seeded row has an empty barcode
deliberately, and 222 empty boxes are not 222 copies of one product.

    python manage.py audit_catalog_duplicates
    python manage.py audit_catalog_duplicates --coverage   # plus how full each vertical is
"""
from collections import Counter

from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from apps.products.models import (
    CatalogCategory, CatalogSection, MasterProduct, MasterProductCode, Product,
)
from apps.products.selectors import catalog_coverage, unfiled_rows
from apps.products.services import catalog_identity
from apps.products.catalog_fields import catalog_code_key, variant_key_part


def _identity(row):
    # The row's own stored key, because that is what the uniqueness rule enforces — a scan that
    # recomputed the folding would report a clean table while the rule kept refusing writes.
    # The fallback covers a row written before the column was backfilled.
    return row.identity_key or catalog_identity(row.brand, row.name)


def _word(text):
    """A shelf word compared the way a curator reads it: trimmed, case ignored."""
    return ' '.join(str(text or '').lower().split())


def _holds(row, key) -> str:
    """The option this row says carries that code, or '' when it is the row's own barcode.

    Naming the size is the whole point of the line: "these two rows share a box" is a puzzle until
    somebody is told it is the 30L bucket and an iPhone case that were filed with one set of digits.
    """
    for code, scope, option in row.code_entries():
        if scope != 'row' and catalog_code_key(code) == key:
            return f'"{option}"'
    return ''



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

        by_identity, by_code = {}, {}
        for row in rows:
            by_identity.setdefault(_identity(row), []).append(row)
            # Every code the row states, folded the way the index folds it, so this scan can see a
            # collision sitting on a size — which is the one that reaches a till before it reaches
            # anyone's report. Two codes on the same row are not a row clashing with itself.
            for code, _scope, _option in row.code_entries():
                key = catalog_code_key(code)
                if key:
                    bucket = by_code.setdefault(key, [])
                    if all(other.pk != row.pk for other in bucket):
                        bucket.append(row)

        identity_clashes = [group for group in by_identity.values() if len(group) > 1]
        code_clashes = [(key, group) for key, group in by_code.items() if len(group) > 1]

        self.stdout.write(f'{len(rows)} catalogue rows checked.')
        self._report('Same brand and name', [(None, group) for group in identity_clashes])
        self._report('Same product code', code_clashes)

        blanks = sum(1 for row in rows if not row.barcode.strip())
        self.stdout.write('')
        self.stdout.write(self.style.WARNING(
            f'{blanks} rows carry no barcode, so they are never treated as duplicates of each other.'))
        self.stdout.write(self.style.WARNING(
            f'{sum(len(group) for group in by_code.values())} codes counted across those rows, on '
            f'{len(by_code)} distinct boxes.'))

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

        if not identity_clashes and not code_clashes:
            self.stdout.write(self.style.SUCCESS('No duplicates found — a uniqueness rule can go live safely.'))

        if options.get('coverage'):
            self._coverage(rows)

    def _coverage(self, rows):
        """How much of the tree is actually filled, and how loosely it holds to its shelf words.

        A blank vertical and a full one both answer "how many rows" with a number; only the
        per-section split says whether a food merchant opening today would see anything.

        The counts come from :func:`apps.products.selectors.catalog_coverage`, which the curator
        desk calls too: this report is the one a lead quotes when they disagree with a panel, so a
        second implementation of the same figures is how an argument ends with nobody trusting either.
        What stays here is what needs every row in Python — the shelf-word drift below, which asks a
        question no SQL fold can answer, and the code index's ownership.
        """
        coverage = catalog_coverage()
        # Whether the per-vertical table accounts for the whole catalogue is a fact about the table,
        # not about the rows: a row on a lane no filed section answers to appears nowhere above, and a
        # scan that adds up short has to say so instead of looking clean.
        filed = sum(line['rows'] for line in coverage)
        words = list(CatalogCategory.objects.filter(is_active=True).values_list(
            'section_id', 'name', 'name_sw'))
        by_section = {}
        for section_id, name, name_sw in words:
            by_section.setdefault(section_id, set()).add(_word(name))
            by_section[section_id].add(_word(name_sw))

        # A row is "tapped" when a live shop shelf points at it; that is the only number
        # that says whether merchants use the catalogue or still type products by hand.
        tapped = set(Product.objects.filter(is_active=True).values_list('master_product_id', flat=True))

        stranded = 0
        for row in rows:
            word = _word(row.category_name)
            known = by_section.get(row.section_id, set())
            if row.is_active and known and word not in known:
                stranded += 1

        section_keys = {s.pk: s.key for s in CatalogSection.objects.all()}
        held = set(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))

        def vertical_of(row):
            return section_keys.get(row.section_id) or row.niche

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('Coverage by vertical'))
        self.stdout.write(
            f"  {'vertical':<16}{'rows':>6}{'live':>6}{'pend':>6}{'tapped':>8}{'coded':>7}{'sized':>7}{'words':>7}{'unused':>8}")
        for line in sorted(coverage, key=lambda entry: -entry['rows']):
            self.stdout.write(
                f"  {(line['nameSw'] or line['name'])[:15]:<16}{line['rows']:>6}{line['live']:>6}"
                f"{line['pending']:>6}{line['tapped']:>8}{line['coded']:>7}{line['sized']:>7}"
                f"{line['wordsFiled']:>7}{line['wordsUnused']:>8}")

        # The two figures whose SQL recipe is not literally the question the Python scan asks: an
        # option list is stored as ``[]`` rather than null, and a blank barcode can be a space. The
        # tests pin that reading on the local file, but the server running the desk is Postgres, and
        # the answer that matters is the one that database gives. So the scan re-asks those two the
        # slow way and prints the comparison either way — a line that only appeared when the two
        # disagreed would be indistinguishable from a server still running the code before this
        # builder existed.
        sql = (sum(line['coded'] for line in coverage), sum(line['sized'] for line in coverage))
        scanned = (sum(1 for row in rows if row.barcode.strip() and vertical_of(row) in held),
                   sum(1 for row in rows if (row.size_options or row.colour_options)
                       and vertical_of(row) in held))
        if sql == scanned:
            self.stdout.write(self.style.SUCCESS(
                f'SQL and Python agree on codes and sizes here: {sql[0]} coded '
                f'{"row" if sql[0] == 1 else "rows"}, {sql[1]} carrying options. The desk is served '
                'the SQL figures.'))
        else:
            self.stdout.write(self.style.ERROR(
                f'This database disagrees with itself: the SQL figures say {sql[0]} coded and '
                f'{sql[1]} sized, walking the rows says {scanned[0]} and {scanned[1]}. The desk is '
                'served the SQL numbers, so they cannot be trusted here until the two agree — an '
                'empty option list or a spaced barcode is being read differently than it is stored.'))

        # The old table grouped strictly by the link, so a row sitting on a lane text with no link
        # counted nowhere. Grouping by the lane instead is the point — but the report has to own the
        # rows its per-vertical table still cannot place, or a scan that adds up short reads as clean.
        stray = unfiled_rows()
        if stray['rows']:
            self.stdout.write(self.style.WARNING(
                f'Rows no filed vertical can hold: {stray["rows"]} ({stray["live"]} of them live) — '
                'they sit outside every line of the table above, on a lane no active section carries: '
                + ', '.join(f'"{key or "(blank)"}"' for key in stray['keys'][:6])))

        orphaned = sum(1 for row in rows if row.section_id is None)
        untouched = sum(1 for row in rows if row.is_active and row.pk not in tapped)
        self.stdout.write('')
        self.stdout.write(self.style.WARNING(
            f'Rows linked to no vertical: {orphaned} — no curator owns them and no shop filter shows them.'))
        self.stdout.write(self.style.WARNING(
            f'Rows counted in the table above: {filed} of {len(rows)} — the difference is rows on a '
            'lane no filed section answers to, which the desk cannot show as work for anybody.'))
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
        # The code index's equivalent of the stale-identity line above, and it earns its place twice
        # over: it counts the rows that shared a box before the rule existed, and it reads zero only
        # when every row's save() actually wrote the index. A server still running the code before
        # this package would report every code as unclaimed rather than reporting nothing.
        claims = {claim.code_key: claim.master_id for claim in MasterProductCode.objects.all()}
        unowned = 0
        for row in rows:
            for code, _scope, _option in row.code_entries():
                key = catalog_code_key(code)
                if key and claims.get(key) != row.pk:
                    unowned += 1
        self.stdout.write(self.style.WARNING(
            f'Codes the index gives to another row: {unowned} — scanning that box opens the other '
            'product, so this row cannot be sold by scan. The doors refuse new ones; these are rows '
            'that shared a box before the rule, or a row whose index was never written.'))
        self._shelves()

    def _shelves(self):
        """What one bucket looks like across the shops that carry it.

        A shop holding two live lines for one bucket counts its stock twice, and neither row looks
        wrong from the other. The uniqueness rule refuses a twin written through ``save()``, and it
        reads the folded ``size_key``/``colour_key`` to do it — so the twin that can still reach a
        shop is the one the rule cannot see: a row whose key fell behind its own words, left by an
        ``update()``, a restore or a raw write. That is why the split below is counted on the words
        the merchant reads, the same folding the picker's chips show, and why the drifted rows are
        counted beside them. A scan that read only the keys reports a clean table for the one shop
        that is double-counting buckets.
        """
        held, sample, drifted = Counter(), {}, 0
        for shelf in Product.objects.filter(master_product__isnull=False).only(
                'shop_id', 'master_product_id', 'name', 'size', 'color', 'size_key', 'colour_key',
                'is_active').iterator(chunk_size=500):
            # ``variant_key_part`` rather than the stored column: this is the question a human
            # asks ("do I hold this bucket twice?"), and the column is the answer the rule enforces.
            key = (shelf.shop_id, shelf.master_product_id, variant_key_part(shelf.size),
                   variant_key_part(shelf.color))
            if (key[2], key[3]) != (shelf.size_key, shelf.colour_key):
                drifted += 1
            if not shelf.is_active:
                continue
            held[key] += 1
            sample.setdefault(key, shelf)

        split = [key for key, count in held.items() if count > 1]
        named = ', '.join(f'"{str(sample[key].name).strip()}" x{held[key]}' for key in split[:5])
        self.stdout.write(self.style.WARNING(
            f'Shelves holding one catalogue row and variant twice: {len(split)} — stock for that '
            'bucket is counted in two places, and a till cannot tell which line a sale came off'
            f'{". First few: " + named if named else ""}.'))
        # The reason the line above can be non-zero even with the rule in the table. Cheap to ask,
        # and it matters because this is the merchants' own product table: a number here says the
        # key drifted from the words, so the tap restocks by luck and the rule protects a spelling
        # nobody can see on that row.
        self.stdout.write(self.style.WARNING(
            f'Shelves whose stored key disagrees with their own words: {drifted} — the rule and the '
            'tap read the key, so these restock by luck and hide the split above from a scan that '
            'trusted them. Run the keys backfill to mend them; a number here means something wrote '
            'around save(), not that the shops are clean.'))

    def _report(self, title, groups):
        """``groups`` are ``(label, rows)`` pairs, where the label is a folded code or ``None``.

        A code clash has to read differently from a name clash: the two rows are named quite
        differently, so the digits are the only thing saying they are one product — and which box
        each row claims holds it is the part a lead has to go and edit.
        """
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(f'{title}: {len(groups)} clash(es)'))
        for label, group in sorted(groups, key=lambda pair: -len(pair[1])):
            if label:
                self.stdout.write(f'  {label}')
            self.stdout.write('    ' + '  |  '.join(
                f'{str(row.pk)[:8]} {row.brand} {row.name} '
                f'({row.niche}/{row.category_name}) carried by {row.shops_carrying}'
                + (f' — on {_holds(row, label)}' if _holds(row, label) else '')
                for row in sorted(group, key=lambda r: (r.created_at, r.pk))
            ))
