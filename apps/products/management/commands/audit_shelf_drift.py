"""Measure how far the shop side has drifted from the catalogue's hierarchy.

The duplicate scan answers questions about the master table. This one answers the other three,
which is what a shop actually inherits: whether a typist is being asked to *type* a detail that
should be tapped, whether a shop's own shelves still name a word the desk filed, and whether the
detail answers riding on a shop's rows were ever asked for at all.

It exists because the fixes are cheap now and expensive later: a shop's shelf is created from a
copied name string, so every week of tap-ins adds rows a rename cannot reach. Numbers first
decides which of those repairs is worth a day and which is worth an hour.

Read-only on purpose, like ``audit_catalog_duplicates`` — a report that argues about drift should
not create some while measuring it.

    python manage.py audit_shelf_drift
"""
from collections import Counter

from django.core.management.base import BaseCommand

from apps.products.catalog_fields import defaults_for, fields_of, normalize_fields
from apps.products.models import CatalogCategory, Category, MasterProduct, Product
from apps.shops.models import Shop

#: Field shapes the desk renders as something to tap rather than spell. ``measure`` and ``number``
#: are deliberately absent: a count has to be typed, and the shape only buys the right keyboard.
TAPPED = ('choice', 'unit', 'yesno', 'date')

EXAMPLES = 5


def _fold(text) -> str:
    """A shelf word compared the way a person reads it: trimmed, case ignored."""
    return ' '.join(str(text or '').split()).lower()


def _words():
    """Every filed word, with the question list a typist is actually served.

    A word carrying no list of its own is not a word with no questions — it falls back to its
    vertical's defaults, and the drift that matters is a *choice* question with no options, which
    the desk quietly renders as a text box. So the list is resolved here, not counted raw.
    """
    for word in CatalogCategory.objects.filter(is_active=True, section__is_active=True).select_related('section'):
        own = normalize_fields(word.fields)
        fields = own or defaults_for(word.section.key, word.name)
        yield word, fields, bool(own)


def _row_fields(row):
    """The questions filed behind one master row, read the way the desk reads them."""
    if row.category_id:
        return fields_of(row.category)
    return defaults_for(row.niche or '', row.category_name or '')


class Command(BaseCommand):
    help = ('Report how much of a shop shelf is still typed by hand, and how far shop '
            'categories and detail answers have drifted from the master catalogue (no writes).')

    def handle(self, *args, **options):
        self._questions()
        self._shelves()
        self._answers()

    def _questions(self):
        """What a typist is asked for, and how much of it can be tapped.

        The tap share is the headline the desk's UI work is measured against: a typist typing
        ``1 year`` where the platform's rule is three values is not a slow typist, it is a form
        that never offered the choice.
        """
        types, blind, unasked, listed = Counter(), [], 0, 0
        for word, fields, own in _words():
            listed += bool(own)
            if not fields:
                unasked += 1
            for field in fields:
                shape = field.get('type') or 'text'
                types[shape] += 1
                if shape == 'choice' and not field.get('options'):
                    blind.append(f'{word.section.key}/{word.name}: {field.get("key")}')

        asked = sum(types.values())
        tapped = sum(count for shape, count in types.items() if shape in TAPPED)
        self.stdout.write(self.style.MIGRATE_HEADING('Questions a typist answers, by shape'))
        self.stdout.write(f'  {asked} questions across the filed words; '
                          f'{listed} word(s) carry their own list, the rest use the vertical default.')
        self.stdout.write('  shapes: ' + ', '.join(
            f'{shape} {count}' for shape, count in sorted(types.items(), key=lambda pair: -pair[1])))
        share = f'{tapped / asked:.0%}' if asked else '0%'
        self.stdout.write(self.style.WARNING(
            f'Tap-ready share: {tapped} of {asked} questions ({share}) — the rest a typist types.'))
        self.stdout.write(self.style.WARNING(
            f'Choice questions with no options set: {len(blind)} — the desk shows a text box for '
            'these, so the typist spells an answer the shelf was meant to hand them'
            + (f'. First few: ' + ', '.join(blind[:EXAMPLES]) if blind else '') + '.'))
        self.stdout.write(self.style.WARNING(
            f'Filed words with no questions at all: {unasked} — a row filed there arrives with no '
            'details, and every shop that taps it in inherits the blank.'))

    def _shelves(self):
        """Whether a shop's shelves still name a word the desk filed.

        Tap-in writes the shop's ``Category`` from the master row's name *text*, so the link a
        rename needs does not exist. These two counts are what a backfill would have to mend, and
        they only grow.
        """
        filed = set()
        for word, _fields, _own in _words():
            for label in (word.name, word.name_sw):
                if _fold(label):
                    filed.add(_fold(label))

        unlisted, by_shop = [], {}
        for shelf in Category.objects.exclude(name='').values('shop_id', 'name'):
            folded = _fold(shelf['name'])
            by_shop.setdefault(shelf['shop_id'], Counter())[folded] += 1
            if folded not in filed:
                unlisted.append((shelf['shop_id'], shelf['name']))

        total = sum(len(names) for names in by_shop.values())
        forks = [(shop_id, name) for shop_id, names in by_shop.items() for name, count in names.items() if count > 1]
        carrying = len(by_shop)
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('Shop shelves against the filed words'))
        self.stdout.write(f'  {total} shop shelves across {carrying} of {Shop.objects.count()} shops.')
        self.stdout.write(self.style.WARNING(
            f'Shelves naming a word no filed word matches: {len(unlisted)} — a lead retitling that '
            'word never reaches them, and the shops keep the old spelling on their own shelf'
            + (f'. First few: ' + ', '.join(f'"{name}" (shop {shop_id})'
                                            for shop_id, name in unlisted[:EXAMPLES]) if unlisted else '') + '.'))
        self.stdout.write(self.style.ERROR(
            f'Shops holding one word twice under two spellings: {len(forks)} — those are two shelves '
            'for one kind of product in one shop, and stock splits across them'
            + (f'. First few: ' + ', '.join(f'shop {shop_id}: {name}'
                                            for shop_id, name in forks[:EXAMPLES]) if forks else '') + '.'))

    def _answers(self):
        """Detail answers on shop rows: asked for, or typed in beside the list?

        A shop's answers are copied from the master row once, at the tap, and the merchant's own
        save door checks nothing. Both halves show here, because they need different repairs: a
        stray key is a form that let it in, an out-of-step value is a copy nobody re-runs.

        An empty answer dict is skipped in Python, not in the query: a JSON column's ``{}`` is
        stored differently enough between SQLite and Postgres that the filter cannot be trusted on
        both, and this suite runs on each.
        """
        rows = MasterProduct.objects.select_related('category').in_bulk(
            list(Product.objects.filter(master_product__isnull=False).values_list('master_product_id', flat=True)))
        cache = {pk: _row_fields(row) for pk, row in rows.items()}

        stray_keys, strays, orphaned, out_of_step = Counter(), 0, 0, 0
        for shelf in Product.objects.filter(is_active=True).iterator(chunk_size=500):
            answers = shelf.attributes if isinstance(shelf.attributes, dict) else {}
            if not answers:
                continue
            if shelf.master_product_id is None:
                orphaned += 1
                continue
            wanted = {str(field.get('key') or '').strip().lower() for field in cache.get(shelf.master_product_id, [])}
            extra = [key for key in answers if str(key).strip().lower() not in wanted]
            if extra:
                strays += 1
                for key in extra:
                    stray_keys[str(key)] += 1
            master = rows.get(shelf.master_product_id)
            if master is not None and answers != (master.attributes or {}):
                out_of_step += 1

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('Detail answers on shop rows'))
        self.stdout.write(self.style.WARNING(
            f'Rows carrying answers with a key their shelf word never asked for: {strays} — the '
            'merchant door validates nothing, so these are typed in after the tap'
            + (f'. Most used: ' + ', '.join(f'{key} x{count}' for key, count in stray_keys.most_common(EXAMPLES))
               if stray_keys else '') + '.'))
        self.stdout.write(self.style.WARNING(
            f'Distinct stray keys: {len(stray_keys)} — each one is a fact the catalogue has no '
            'question for, so no other shop can filter on it.'))
        self.stdout.write(self.style.WARNING(
            f'Rows with answers and no master row behind them: {orphaned} — typed by hand, and '
            'nothing anywhere checks what those keys mean.'))
        self.stdout.write(self.style.WARNING(
            f'Rows whose answers no longer match the master row they came from: {out_of_step} — the '
            'copy runs once at the tap, so a lead mending the master never reaches these.'))
