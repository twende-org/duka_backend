"""Write each catalogue row's sizes and colours into ``MasterProductVariant``, and say what looks wrong.

The variant table is filled by ``MasterProduct.save()`` from now on, which leaves the rows filed before
it existed holding JSON that no query can read. This walks the lists and says what it would file, in the
order that lets a person check the answer:

    python manage.py backfill_variants            # what would be filed (no writes)
    python manage.py backfill_variants --dry-run  # the same, spelled out
    python manage.py backfill_variants --apply    # file it

Suspicious values are reported and left alone. ``size_options`` is where a typist has always put a
vehicle model, because it was the only free-text list on the form: the rehearsal database holds
``Hiace``, ``Prado``, ``Canter`` and ``Boxer`` filed as sizes of parts. Copying those into a variant
table would dress a filing mistake up as a size a thousand shops pick from, and moving them into
``MasterProductCompatibility`` on the strength of a guess would claim a part fits a van nobody checked.
So this prints them with the evidence, names the door that files a fit (Catalogue → Fitments), and writes
nothing for them. A curator decides, per value.

Since the fitment backfill, one class of value is no longer left to the variant table at all. Where a
word is named in the mapping the lead approved on 2027-01-01, it is a fitment claim and ``--apply``
refuses until it has been moved: filing ``Hiace`` as a variant first would dress the mistake up as a size
a thousand shops pick from, and the mirror is the kind of table nobody re-reads once it looks populated.
``backfill_fitment --apply`` is the step that comes first, and its report names every row it left behind.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from apps.products.catalog_fields import COLOUR_WORDS, SIZE_WORDS, variant_entries_for
from apps.products.fitment_backfill import AUDIT_DAY, move_for
from apps.products.models import (
    Brand, CatalogEdit, FitmentTarget, MasterProduct, MasterProductVariant,
)


def approved_model_words(rows):
    """``[(row, value)]`` — sizes the approved fitment mapping owns, and so must not become variants.

    Only the ``MOVES`` table is consulted, never the refusals or the keep list: a value the lead left
    pending is still a size as far as this table is concerned, and blocking on it would hold up every
    product in the lane until somebody answered one question about one row.
    """
    blocking = []
    for row in rows:
        lane = row.section.key if row.section_id and row.section else ''
        if not lane:
            continue
        for kind, value, _key, _barcode in variant_entries_for(row.size_options, None):
            if kind == 'size' and move_for(lane, value) is not None:
                blocking.append((row, value))
    return blocking


def evidence():
    """The catalogue's own vocabulary, loaded once, for judging words against.

    Each set is keyed on the fold the variant table itself uses, so a word is matched the way it would be
    stored: "Hiace 2.8" and "2.8 hiace" are one entry here and one line for a curator to act on.
    """
    return {
        'fits': set(FitmentTarget.objects.filter(is_active=True).values_list('name_key', flat=True)),
        'makers': set(Brand.objects.filter(is_active=True).values_list('name_key', flat=True)),
        # A fitment ask is a typist already saying "this is a model, and I could not file it".
        'asked': set(CatalogEdit.objects.filter(
            action='requested', after__kind='fitment').values_list('after__key', flat=True)),
    }


def shared_size_words():
    """Folded size words a vertical uses on more than one product, counted by product.

    A size belongs to one product — ``30L`` means the same bucket on every bucket row — while a model
    belongs to a whole range, so the same word recurring across rows of one vertical is the shape a
    vocabulary word has. This is the only signal for a model no lead has filed yet, which is most of them
    today, so it is deliberately narrow: a bare word only. A designation carrying a count — ``275-19``,
    ``60Ah``, ``A-32`` — is a size two products really do share, and a list full of those is how a curator
    learns to skip the report.
    """
    counts = {}
    named = MasterProduct.objects.filter(
        Q(size_options__isnull=False) & ~Q(size_options=[])).values('pk', 'section_id', 'size_options')
    for entry in named:
        for _kind, value, key, _barcode in variant_entries_for(entry['size_options'], None):
            if not key or any(char.isdigit() for char in value) \
                    or key in SIZE_WORDS or key in COLOUR_WORDS:
                continue
            counts.setdefault((entry['section_id'], key), set()).add(entry['pk'])
    return {key: len(pks) for key, pks in counts.items() if len(pks) > 1}


def suspicion(kind, value, key, known, shared, section_id):
    """Why this value may not be what its column says, or an empty string.

    Ordered by how sure the evidence is: a word the fitment tree already holds is a known model, a word a
    typist has already asked about is a suspected one, and a word several rows share is a pattern a person
    has to read. Nothing here decides — every answer is a sentence and the row is left as filed.
    """
    if key in known['fits']:
        return 'a model the fitment tree already files — it belongs under Catalogue → Fitments'
    if key in known['makers']:
        return ('a maker the catalogue already files — in a size list it is either a fit claim or the '
                'brand written where a bucket goes')
    if kind == 'size' and key in known['asked']:
        return 'a typist already asked a lead to file this as a fit'
    if kind == 'size':
        rows = shared.get((section_id, key), 0)
        if rows > 1:
            return (f'this vertical uses "{value}" as a size on {rows} products — a size belongs to one '
                    'product, a model to a range')
    return ''


class Command(BaseCommand):
    help = 'Show the variant rows the catalogue\'s JSON lists would file as, with the odd ones flagged (no writes).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='file the variant rows for every product, leaving each row\'s JSON exactly as it is',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='report only — which is the default, kept here so a run can be named in a log',
        )

    def handle(self, *args, **options):
        if options['apply'] and options['dry_run']:
            self.stdout.write(self.style.ERROR('Choose one: --apply writes, --dry-run does not.'))
            return

        known = evidence()
        shared = shared_size_words()
        # Only rows that name an option are this command's business. A row with no lists is a product that
        # comes in one shape, and it gains nothing here.
        rows = list(MasterProduct.objects.filter(
            (Q(size_options__isnull=False) & ~Q(size_options=[]))
            | (Q(colour_options__isnull=False) & ~Q(colour_options=[]))
        ).order_by('name'))

        proposed = {}
        flagged = []
        for row in rows:
            for kind, value, key, barcode in row.variant_entries():
                proposed[(row.pk, kind, key)] = (row, kind, value, barcode)
                reason = suspicion(kind, value, key, known, shared, row.section_id)
                if reason:
                    flagged.append((row, kind, value, reason))

        sizes = sum(1 for (_pk, kind, _key), _ in proposed.items() if kind == 'size')
        colours = len(proposed) - sizes
        self.stdout.write(self.style.MIGRATE_HEADING(
            f'{len(rows)} row(s) name options, holding {sizes} size(s) and {colours} colour(s) across '
            f'{len(proposed)} distinct value(s)'))
        filed = MasterProductVariant.objects.count()
        active = MasterProductVariant.objects.filter(is_active=True).count()
        self.stdout.write(f'  {filed} variant row(s) exist already ({active} of them active).')
        if not rows:
            self.stdout.write('  no row carries a size or colour list yet — nothing to file.')

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(
            f'Suspicious values ({len(flagged)}) — reported, not moved'))
        if not flagged:
            self.stdout.write('  none: every value reads as a size or a colour.')
        for row, kind, value, reason in sorted(
                flagged, key=lambda item: (item[0].name, item[1], item[2].lower())):
            # ``name`` rather than the row's ``str``: a catalogue row prints "brand name", so the list
            # would read "Bosch Bosch Oil Filter" and a curator scanning for a product would not see it.
            self.stdout.write(self.style.WARNING(
                f'  {row.name} · {value}  (filed as {kind})'))
            self.stdout.write(self.style.WARNING(f'      {reason}'))

        if flagged:
            self.stdout.write('')
            self.stdout.write(
                '  Nothing above was moved into the fits table, and no fit was claimed for it. A curator '
                'moves it: file the branch under Catalogue → Fitments, claim it on the row, then drop the '
                'word from the size list — which retires the variant row on the next save.')

        # The difference between the list above and this one is certainty: those are words that *look*
        # like models, these are words a lead has already ruled are models and named a branch for.
        blocking = approved_model_words(rows)
        if blocking:
            self.stdout.write('')
            self.stdout.write(self.style.ERROR(
                f'{len(blocking)} size(s) on {len({row.pk for row, _ in blocking})} row(s) are fitment '
                f'claims the mapping approved {AUDIT_DAY} still owns:'))
            for row, value in sorted(blocking, key=lambda item: item[0].name)[:12]:
                self.stdout.write(self.style.ERROR(f'  {row.name} · {value}'))
            if len(blocking) > 12:
                self.stdout.write(self.style.ERROR(f'  … {len(blocking) - 12} more'))

        if not options['apply']:
            self.stdout.write('')
            self.stdout.write(
                f'DRY RUN — nothing written. {len(proposed)} variant row(s) would be filed or refreshed '
                'from the JSON lists. Re-run with --apply.')
            return

        if blocking:
            raise CommandError(
                f'refused: {len(blocking)} size(s) are fitment claims the mapping approved {AUDIT_DAY} owns. '
                'Filing them as variants would put a vehicle model in front of every shop picker as a size, '
                'and a mirror table is the last place anyone re-reads. Run '
                '"python manage.py seed_fitment_targets --apply" then "python manage.py '
                'backfill_fitment --apply" first — they file the branches and take the words out of '
                'size_options — then run this again.')

        written = 0
        for row in rows:
            before = MasterProductVariant.objects.filter(master_product=row, is_active=True).count()
            # ``sync_variants`` rather than a save: the product's own columns — brand text, identity,
            # the JSON lists — must come out of this untouched, or the backfill would be editing the
            # catalogue in order to index it.
            row.sync_variants()
            written += MasterProductVariant.objects.filter(
                master_product=row, is_active=True).count() - before

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'{MasterProductVariant.objects.filter(is_active=True).count()} active variant row(s) now exist '
            f'({written} newly filed); the JSON lists on every row are unchanged.'))
        self.stdout.write('A product saved from now on keeps its own variants in step, so this command is '
                          'only ever needed for the rows filed before the table existed.')
