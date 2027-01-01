"""List the makers live catalogue rows name, and file one Brand row for each.

``MasterProduct.brand`` is free text, so the same maker stands in the table under as many spellings
as typists touched it. This walks the text, folds it the way the duplicate guard folds it, and says
which spellings are one maker before anything is written — which is the order this has to happen in.
Filing a Brand table over text nobody read would give the desk a second place to be wrong: the day
the link answers the suggestions a curator sees, a "BOSCH" row beside a "Bosch" row is the same
split carried into a new table.

Nothing here touches ``brand``: the text stays on every row, so tap-to-add, the curator desk and
``import_catalog`` keep reading what they read today. A product is only ever linked to the Brand row
whose key is exactly the folding of its own text, so a mistyped maker stays unlinked rather than
being filed under a company that never made it.

    python manage.py backfill_brands            # what would be filed (no writes)
    python manage.py backfill_brands --apply    # file it and link the rows
"""
from django.core.management.base import BaseCommand
from django.db.models import Count

from apps.products.catalog_fields import catalog_brand_key
from apps.products.models import Brand, MasterProduct


def name_for(spellings):
    """The spelling one maker is filed under: the most rows agree on, then the one that reads as a name.

    A tie is common — a maker typed once each way — and all-caps loses it because a brand shown to a
    curator and later to a merchant is a proper noun, not a shout.
    """
    return min(sorted(spellings), key=lambda text: (-spellings[text], text.isupper(), text.lower()))


class Command(BaseCommand):
    help = 'Show the makers the catalogue names, folded to the Brand rows they would file as (no writes).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='file the Brand rows and link each product whose brand text folds to one',
        )

    def handle(self, *args, **options):
        # One maker per folded key, holding every exact spelling that reaches it and how many rows
        # typed each. Grouping by the key rather than the text is the whole job: it is what turns
        # "TECNO", "Tecno " and "Tecno" into one line a curator can act on.
        groups = {}
        unlinked = 0
        for entry in MasterProduct.objects.values('brand').annotate(rows=Count('id')):
            key = catalog_brand_key(entry['brand'])
            if not key:
                unlinked += entry['rows']
                continue
            group = groups.setdefault(key, {'spellings': {}, 'text': [], 'rows': 0})
            text = entry['brand'].strip()
            group['spellings'][text] = group['spellings'].get(text, 0) + entry['rows']
            # The column's own value, spaces and all: the link is written with an exact match, and a
            # row stored as " bosch " would otherwise be reported under Bosch and never reach it.
            group['text'].append(entry['brand'])
            group['rows'] += entry['rows']

        named = sum(group['rows'] for group in groups.values())
        filed = {brand.name_key: brand for brand in Brand.objects.all()}
        # Most rows wins the spelling the Brand row is named after, so the name a curator reads is
        # the one most typists already agree on — and a re-run of this command picks the same one.
        proposal = sorted(
            ((key, name_for(group['spellings']), group) for key, group in groups.items()),
            key=lambda entry: (-entry[2]['rows'], entry[1].lower()),
        )
        merges = [entry for entry in proposal if len(entry[2]['spellings']) > 1]
        to_file = [entry for entry in proposal if entry[0] not in filed]

        self.stdout.write(self.style.MIGRATE_HEADING(
            f'{named} row(s) named a maker, folding to {len(proposal)} maker(s), '
            f'{len(merges)} of them spelled more than one way'))
        if unlinked:
            self.stdout.write(self.style.WARNING(
                f'  {unlinked} row(s) carry no brand text — nothing to link, and no Brand row invented for them.'))

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(f'Brand rows this files ({len(to_file)})'))
        if not to_file:
            self.stdout.write('  every maker in the catalogue is already filed.')
        for key, name, group in to_file:
            spelled = ', '.join(sorted(group['spellings']))
            self.stdout.write(f'  {name}  ({group["rows"]} row(s))'
                              + ('' if len(group['spellings']) == 1 else f'  <- {spelled}'))

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(f'Merge candidates ({len(merges)})'))
        if not merges:
            self.stdout.write('  none — every maker is spelled one way, once case and spacing are folded.')
        for key, name, group in merges:
            # A hyphen or a full stop is the manufacturer's own punctuation, so this fold leaves
            # "TP-Link" and "TP Link" as two makers: merging those is a curator's call on the
            # Brands page, not a rule a command may guess by.
            spelled = ', '.join(f"'{text}' x{count}" for text, count in sorted(
                group['spellings'].items(), key=lambda item: (-item[1], item[0])))
            self.stdout.write(self.style.WARNING(f'  {name}: {spelled}'))

        if not options['apply']:
            self.stdout.write('')
            self.stdout.write(
                f'DRY RUN — nothing written. {len(to_file)} Brand row(s) would be filed and {named} '
                'product(s) linked. Re-run with --apply.')
            return

        linked = 0
        for key, name, group in proposal:
            brand = filed.get(key)
            if brand is None:
                brand = Brand.objects.create(name=name)
                filed[key] = brand
            # Every exact spelling that folds to this key links to it, so "BOSCH" and " Bosch "
            # reach one Brand row while the text each row was filed with stays where it is.
            # ``update()`` rather than a loop of saves: identity_key folds the brand text, which
            # this command must not rewrite, and a link changes nothing else on the row.
            linked += MasterProduct.objects.filter(brand__in=group['text']) \
                .exclude(brand_ref=brand).update(brand_ref=brand)

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Filed {len(to_file)} Brand row(s) and linked {linked} product(s); '
            f'{Brand.objects.count()} Brand row(s) exist now.'))
        self.stdout.write('Every row kept its own brand text. Set each maker\'s type on the Brands '
                          'admin page — this command never guesses whether a part is genuine.')
