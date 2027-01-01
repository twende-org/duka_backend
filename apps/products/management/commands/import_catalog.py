"""Turn a spreadsheet of products into catalogue rows, one verdict per row.

The typing team works in a Google Sheet because that is where a price-list photo
gets transcribed; this is the door from that sheet into ``MasterProduct``. It is a
management command rather than a browser upload because the valuable part is the
report: 200 rows arriving with "row 14: 'TV' is listed as 'Televisions' in Phones &
Electronics" is a sheet that gets fixed, where a silent partial import is a
catalogue nobody trusts.

Nothing here goes live on its own. Rows are filed pending and inactive and are
published by a *different* named account (``--publish-by``), which is the same
separation the catalog tab enforces. A sheet cannot invent a shelf word either: the
``category`` column has to match a word a lead already listed, because that word
becomes a real ``Category`` row inside every shop that taps the item in.

The same rule now covers the two other vocabularies a sheet is tempted to invent. A ``brand`` that is
not filed and a ``fits`` cell naming a model nobody listed are refused line by line rather than created
on the way in: 200 rows of typing is not 200 decisions about what the national catalogue recognises,
and a maker invented by a spreadsheet shows up in every shop's picker in that vertical. The refusal
names the word and the door that files it, so the next run of the sheet is fixed rather than guessed.

Two things a sheet may state but never settle. A ``sizes`` cell holding a model this vertical files as a
fit ("Boxer" among the sizes of a brake shoe) is refused with the fits column named — the word is real,
the column is not, and a chip that reads as a size would sit on a merchant's picker promising variants
nobody stocks. And every row comes in ``is_verified`` off, beside pending and inactive: a price list says
what a typist was sent, not that a person held the box.

    # which shelf words a sheet is allowed to use
    python manage.py import_catalog --words food

    # see what would happen
    python manage.py import_catalog grocery.csv --as typist@twende.co.ke

    # file it, and have the other lead's name on the publish
    python manage.py import_catalog grocery.csv --as typist@twende.co.ke \
        --publish-by lead@twende.co.ke --apply

Columns: name, brand, category, section, barcode, image_url, warranty, warranty_months,
requires_imei, sizes, colours, fits. Only ``name`` and ``category`` are required; ``section`` may come
from ``--section``.
``sizes`` and ``colours`` hold the one product's options — "20L · 30L · 50L" on the row for the
bucket, rather than three rows that split the same product in every shop's picker.
``fits`` holds what the product is for — "Toyota > Hiace; Boxer BM 150" — and both columns of
vocabulary are read against what a lead has already filed: a sheet cannot mint a maker or a model. A
sheet from before ``fits`` existed imports unchanged, because a missing column reads as blank.
"""
import csv
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.catalog_policy import (
    CURATOR_DAILY_WRITE_CAP, can_write_section, is_curator, is_lead, writes_left_today,
)
from apps.products.models import (
    Brand, CatalogCategory, CatalogSection, FitmentTarget, MasterProduct,
)
from apps.products.services import (
    catalog_code_clashes, catalog_name_clash, catalog_snapshot, catalog_variant_clash,
    log_catalog_edit, set_row_fitments,
)
from apps.products.selectors import fitment_nodes, fitment_path
# pyrefly: ignore [missing-import]
from apps.products.catalog_fields import (
    catalog_brand_key, catalog_code_key, catalog_identity, clean_variant_options, code_entries_for,
    fitment_key, variant_advice,
)
from apps.users.models import User

TRUTHY = {'1', 'true', 'yes', 'y', 'ndiyo', 'imei'}
COLUMNS = ('name', 'brand', 'category', 'section', 'barcode', 'image_url', 'warranty',
           'warranty_months', 'requires_imei', 'sizes', 'colours', 'fits')
MAX_REASONS = 25

#: The unit words a warranty cell may carry beside its number, in the two languages a carton is
#: printed in. A bare number is months — the column's name says so — and a year converts, because
#: "mwaka 1" is the common way the promise is written and refusing it only teaches a typist to type 12.
MONTH_WORDS = ('m', 'mo', 'month', 'months', 'mwezi', 'miezi')
YEAR_WORDS = ('y', 'yr', 'yrs', 'year', 'years', 'mwaka', 'miaka')
WARRANTY_SHAPE = re.compile(r'^(\d+)\s*([a-z]*)$')


def words_in_cell(raw) -> list:
    """Several vocabulary words typed into one cell, split the way the size column splits them.

    One rule for both, because a sheet that reads "Boxer; Hiace" as one model called "Boxer; Hiace"
    is refused for a reason the typist cannot see.
    """
    return [word.strip() for word in re.split(r'[,\n;|·]+', str(raw or '')) if word.strip()]


def warranty_months(raw):
    """``(months, problem)`` for a warranty cell — the number a filter reads, not the sentence.

    Returns ``(None, '')`` for a blank cell, which is "not stated" rather than zero: a grocery row has
    no warranty, and a 0 filed against it is a claim that it has one and that it is worthless.
    """
    text = ' '.join(str(raw or '').split()).lower()
    if not text:
        return None, ''
    shape = re.sub(r'\s+', '', text)
    match = WARRANTY_SHAPE.match(shape)
    if match is None:
        return None, f'"{raw}" is not a count of months'
    count, unit = int(match.group(1)), match.group(2)
    if not unit or unit in MONTH_WORDS:
        return count, ''
    if unit in YEAR_WORDS:
        return count * 12, ''
    return None, f'"{raw}" says "{unit}", which is neither months nor years'


def fold_path(raw) -> str:
    """A whole branch written as one name, folded so "toyota>hiace" finds "Toyota > Hiace".

    The separators go because a cell is typed, not exported: one typist writes the arrow, the next
    writes only the model, and both mean the same branch.
    """
    return re.sub(r'\s*>\s*', ' ', str(raw or '')).strip().lower()


def near_words(word, pool, limit=3) -> list:
    """The filed words a mistyped cell most plausibly meant, for a refusal that ends a round trip.

    Matched both ways as a substring, because a typist writing "Hiace 2.8L" over a filed "Hiace 2.8" is
    one character away from a row that exists — and a refusal that says only "no such fit" sends them to
    ask a colleague which spelling the platform keeps.
    """
    folded = fitment_key(fold_path(word))
    if not folded:
        return []
    return sorted({label for key, label in pool if folded in key or key in folded})[:limit]


def ean_check_digit_ok(code: str) -> bool:
    """Guard digit for an all-digit EAN/UPC, so a mistyped code never reaches a till.

    Worth the twelve lines: a barcode that is one character wrong does not fail
    loudly. It either matches nothing in the POS, or it matches some other product
    and a cashier sells cooking oil while the shop's stock count says sugar.
    """
    digits = re.sub(r'[\s-]', '', code)
    if not digits.isdigit() or len(digits) not in (8, 12, 13):
        return True  # not an EAN-shaped code at all: a shop's own SKU is fair game
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == int(digits[-1])


class Command(BaseCommand):
    help = 'Import a CSV of products into the shared catalogue (dry run unless --apply).'

    def add_arguments(self, parser):
        parser.add_argument('path', nargs='?', default='', help='CSV exported from the sheet')
        parser.add_argument('--as', dest='as_user', default='',
                            help='email or username of the curator these rows are filed by')
        parser.add_argument('--publish-by', dest='publish_by', default='',
                            help='email or username of the lead who publishes the imported rows')
        parser.add_argument('--section', default='',
                            help='force every row into this section key instead of a column')
        parser.add_argument('--apply', action='store_true', help='write the rows (default: report only)')
        parser.add_argument('--words', nargs='?', const='*', default=None, metavar='SECTION',
                            help='print the shelf words the sheet may use, then stop')

    def handle(self, *args, **options):
        if options['words'] is not None:
            self._list_words(options['words'])
            return
        if not options['path']:
            raise CommandError('Name the CSV to import, or pass --words to see the categories a sheet may use.')
        path = Path(options['path'])
        if not path.is_file():
            raise CommandError(f'No such file: {path}')
        if not options['as_user']:
            raise CommandError('--as is required: every filed row has to name who typed it.')
        owner = self._person(options['as_user'], 'filed by')
        if not is_curator(owner):
            raise CommandError(
                f'{owner} is not a catalogue curator, so nothing can be filed in their name. '
                'Grant the account under Users → Catalogue curation first.')
        publisher = self._person(options['publish_by'], 'published by') if options['publish_by'] else None
        if publisher is not None:
            if not is_lead(publisher):
                raise CommandError(f'{publisher} is not a catalogue lead, so they cannot publish rows.')
            if publisher.pk == owner.pk:
                raise CommandError(
                    'The same account cannot file and publish a sheet — name a second lead with --publish-by.')
        forced = self._forced_section(options['section'])
        rows = self._read(path)

        plan, problems = self._validate(rows, owner, forced, self._vocabulary())
        if not options['apply']:
            self._report(plan, problems, owner, publisher, applied=False)
            self.stdout.write('')
            self.stdout.write(self.style.NOTICE(
                'Dry run — nothing was written. Re-run with --apply to file these rows.'))
            return
        self._write(plan, owner, publisher)
        self._report(plan, problems, owner, publisher, applied=True)

    # ── reading the sheet ────────────────────────────────────────────────────

    def _person(self, ref, role):
        ref = (ref or '').strip()
        person = User.objects.filter(username__iexact=ref).first() or User.objects.filter(
            email__iexact=ref).first()
        if person is None:
            raise CommandError(f'No user account matches the address "{ref}" that the sheet is {role}.')
        return person

    def _forced_section(self, key):
        key = (key or '').strip().lower()
        if not key:
            return None
        section = CatalogSection.objects.filter(key=key, is_active=True).first()
        if section is None:
            known = ', '.join(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
            raise CommandError(f'No active catalog section keyed "{key}". Known keys: {known}.')
        return section

    def _read(self, path):
        # utf-8-sig: a Google Sheets export starts with a byte-order mark, and
        # without stripping it the first column arrives named "\ufeffname".
        with path.open(newline='', encoding='utf-8-sig') as handle:
            reader = csv.DictReader(handle)
            # Underscores for spaces because the column a typist titles by hand says
            # "warranty months", and a sheet silently dropping that column is a row filed with
            # no number against a promise the box states.
            headers = {(key or '').strip().lower().replace(' ', '_'): key
                       for key in (reader.fieldnames or [])}
            missing = [column for column in ('name', 'category') if column not in headers]
            if missing:
                raise CommandError(
                    f'The sheet needs a column called {", ".join(missing)} '
                    f'(found: {", ".join(reader.fieldnames or []) or "nothing"}).')
            unknown = [key for key in headers if key and key not in COLUMNS]
            if unknown:
                self.stdout.write(self.style.WARNING(
                    f'Ignoring column(s) this importer does not read: {", ".join(sorted(unknown))}'))
            out = []
            for number, raw in enumerate(reader, start=2):  # row 1 is the header
                cells = {column: (raw.get(headers.get(column, '')) or '').strip() for column in COLUMNS}
                if any(cells.values()):
                    out.append((number, cells))
        if not out:
            raise CommandError('The sheet has a header but no rows.')
        return out

    # ── judging each row ─────────────────────────────────────────────────────

    def _list_words(self, wanted):
        """The words a sheet may file under — printed rather than discovered by refusal.

        A rejected row costs a round trip through whoever has the terminal, so the
        allowed list is worth one command of its own.
        """
        sections = CatalogSection.objects.filter(is_active=True).order_by('sort_order', 'key')
        key = (wanted or '').strip().lower()
        if key and key != '*':
            sections = sections.filter(key=key)
            if not sections:
                known = ', '.join(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
                raise CommandError(f'No active catalog section keyed "{key}". Known keys: {known}.')
        for section in sections:
            words = CatalogCategory.objects.filter(
                section=section, is_active=True).order_by('sort_order', 'name')
            pairs = [f'{word.name}' + (f' [{word.name_sw}]' if word.name_sw else '') for word in words]
            self.stdout.write('')
            self.stdout.write(self.style.MIGRATE_HEADING(
                f'{section.key} — {section}'))
            self.stdout.write('  ' + ('   '.join(pairs) if pairs
                                      else '(no word listed yet — a lead adds these first)'))
        self.stdout.write('')
        self.stdout.write('Put the English word in the category column, the key in the section column.')

    def _vocabulary(self):
        """Every maker and fit a sheet is allowed to name, indexed once for the whole run.

        Two hundred rows each asking "is Sunco filed?" is two hundred queries for one answer, and a
        typist re-running a refused sheet needs the same list again. A maker is keyed on the fold its own
        table is unique by; a fit on both its whole branch and its bare word, because a price list
        carries whichever of the two the person typing had in front of them. The models and handsets come
        out of the same walk as a third table, because the size column has to be read against them.
        """
        makers, maker_pool = {}, []
        for maker in Brand.objects.filter(is_active=True).order_by('name'):
            makers.setdefault(maker.name_key, maker)
            maker_pool.append((maker.name_key, maker.name))

        fits, fit_pool, models = {}, [], {}
        for node in FitmentTarget.objects.filter(is_active=True).select_related(
                'section', 'parent__parent__parent'):
            # Every suffix of the branch is a way to name this node: "Boxer > BM 150" and "BM 150" and
            # the whole "TVS > Boxer > BM 150" are one part, and a price list states whichever slice the
            # person typing had in front of them. Two nodes sharing a suffix collide into one key, which
            # is what the "filed N ways" refusal is for.
            chain = [level.name for level in reversed(fitment_nodes(node))]
            for start in range(len(chain)):
                fits.setdefault(fitment_key(fold_path(' > '.join(chain[start:]))), []).append(node)
            fit_pool.append((fitment_key(fold_path(fitment_path(node))), fitment_path(node)))
            if node.target_type in ('model', 'device'):
                # Only these two kinds are held for the size column to be checked against. A make is a
                # maker and an engine is a measure a part is sold by — ``2L`` and ``D4D`` are branches of
                # a tree and honest values in a sizes cell — while ``Hiace`` in a sizes cell is a fit
                # typed one column to the left.
                lane = node.section.key if node.section_id else ''
                tokens = frozenset(fitment_key(node.name).split())
                if tokens:
                    models.setdefault(lane, {})[node.name] = tokens
        return makers, maker_pool, fits, fit_pool, models

    def _sizes_hold_a_fit(self, cells, models, section_key):
        """Why to refuse the line when its size column names a thing the row is said to fit.

        A model filed in this vertical is not a size: nothing is stocked in "Hiace" the way a bucket is
        stocked in 30L, and the chip would sit on a merchant's picker promising variants that do not
        exist. The sheet is not wrong about the part — the word is filed — it is wrong about which column
        carries it, and the fits column is the one a customer's "for a Boxer" is answered from.

        Matched on the whole size entry rather than on a substring, because ``GL-4`` is a gearbox
        standard and ``A-34`` is a belt section, and both would be refused by a rule that only looked for
        the letters ``GL`` or ``A3`` inside them.
        """
        held = list(models.get(section_key, {}).items()) + list(models.get('', {}).items())
        if not held:
            return ''
        for option in clean_variant_options(cells.get('sizes')):
            words = set(fitment_key(option['value']).split())
            for name, tokens in held:
                if tokens <= words:
                    return (f'model word in sizes, move to fits — "{option["value"]}" says "{name}", '
                            'which this vertical files as a fit and not as a size')
        return ''

    def _read_vocabulary(self, cells, vocab, section_key):
        """The maker, the fits, the sizes and the warranty count this row states — or why to refuse it.

        Read before the duplicate guards rather than after: a sheet whose maker does not exist is wrong
        about the *product*, and a typist who is told "already filed" first fixes a clash, re-runs, and
        only then discovers that every row in the sheet names a maker nobody listed.

        Nothing here is created. An unfiled maker or model is a refusal with the door that files it
        named, because 200 rows of typing is not 200 decisions about the vocabulary every shop inherits.
        """
        makers, maker_pool, fits, fit_pool, models = vocab

        months, trouble = warranty_months(cells['warranty_months'])
        if trouble:
            return trouble
        cells['_months'] = months

        maker = None
        if cells['brand']:
            maker = makers.get(catalog_brand_key(cells['brand']))
            if maker is None:
                near = near_words(cells['brand'], maker_pool)
                return (f'no maker filed as "{cells["brand"]}" — a sheet cannot add one. File it at '
                        'Catalogue → Brands'
                        + (f', or use what is listed: {", ".join(near)}.' if near else '.'))
        cells['_maker'] = maker

        claimed, seen = [], set()
        for word in words_in_cell(cells['fits']):
            held = fits.get(fitment_key(fold_path(word))) or []
            own = [node for node in held if not node.section_id
                   or node.section.key == section_key]
            if not own:
                near = near_words(word, fit_pool)
                return (f'no fit filed as "{word}"'
                        + (f' in "{section_key}"' if held else '')
                        + ' — a sheet cannot add one. File it at Catalogue → Fitments'
                        + (f', or write the branch that exists: {", ".join(near)}.' if near else '.'))
            if len({str(node.pk) for node in own}) > 1:
                return (f'"{word}" is filed {len(own)} ways in "{section_key}" — write which: '
                        + ' / '.join(fitment_path(node) for node in own[:4]))
            node = own[0]
            if str(node.pk) not in seen:
                seen.add(str(node.pk))
                claimed.append(node)
        cells['_fits'] = claimed
        # Checked after the fits column rather than before it: a row whose fit does not exist is already
        # being sent to Catalogue → Fitments, and the two refusals would say the same thing twice.
        return self._sizes_hold_a_fit(cells, models, section_key)

    def _validate(self, rows, owner, forced, vocab):
        plan, problems = [], []
        seen_names, seen_codes = {}, {}
        words = list(CatalogCategory.objects.select_related('section').filter(is_active=True))
        for number, cells in rows:
            reason = self._row_problem(cells, owner, forced, words, seen_names, seen_codes, vocab)
            if reason:
                problems.append((number, cells.get('name', ''), reason))
                continue
            word = cells['_word']
            seen_names.setdefault(catalog_identity(cells['brand'], cells['name']), number)
            # Folded, and every code the row states: "618-9…" above "6189…" is one box listed twice
            # in one sheet, which is the collision the catalogue refuses below by key too.
            for code, _scope, _option in code_entries_for(cells['barcode'], cells.get('sizes'),
                                                           cells.get('colours')):
                key = catalog_code_key(code)
                if key:
                    seen_codes.setdefault(key, number)
            plan.append((number, cells, word))
        return plan, problems

    def _row_problem(self, cells, owner, forced, words, seen_names, seen_codes, vocab):
        name = ' '.join(cells['name'].split())
        brand = ' '.join(cells['brand'].split())
        if not name:
            return 'no product name'
        cells['name'], cells['brand'] = name, brand

        section_key = (forced.key if forced else cells['section'].strip().lower())
        matches = set()
        if not section_key and cells['category']:
            matches = {word.section.key for word in words
                       if word.name.strip().lower() == cells['category'].strip().lower()}
            if len(matches) == 1:
                section_key = matches.pop()
        if not section_key:
            return (f'"{cells["category"]}" is a word more than one vertical lists — '
                    'put its section in the sheet or pass --section'
                    if matches_hint(cells, words) else
                    'no section: fill the section column or pass --section <key>')

        word = next((w for w in words if w.section.key == section_key
                     and w.name.strip().lower() == cells['category'].strip().lower()), None)
        if word is None:
            return (f'"{cells["category"]}" is not a listed word in "{section_key}". '
                    'Ask a lead to add it (the catalog tab does) — a sheet cannot create a shelf.')
        if not can_write_section(owner, word.section.key):
            return f'"{word.section.key}" is not one of this account’s verticals'
        cells['_word'] = word

        vocabulary = self._read_vocabulary(cells, vocab, word.section.key)
        if vocabulary:
            return vocabulary

        # The sheet's own repeat check runs on the folded identity, the same rule the catalogue
        # holds a row by, rather than on the two words lowercased: "Spark 20" above "SPARK 20 "
        # is one product arriving twice, and the row's uniqueness rule now says so in the
        # database. Refusing it here keeps that refusal a line of this report instead of an
        # aborted import with half the sheet filed.
        earlier = seen_names.get(catalog_identity(brand, name))
        if earlier:
            return f'the same product as row {earlier} of this sheet'

        clash = catalog_name_clash(name, brand)
        if clash is not None:
            reason = f'already in the catalogue as {clash.review_status} ("{str(clash).strip()}")'
            # A sheet that lists "20L, 30L" in its own column next to a row that is stocked in
            # 50L is one product filed twice by two people — the sizes belong on the row.
            offered = [option['value'] for column in ('sizes', 'colours')
                       for option in clean_variant_options(cells.get(column))]
            hint = variant_advice(clash, offered)
            return f'{reason} — {hint}' if hint else reason
        # "Ndoo 50L" beside a row "Ndoo" stocked in 20L and 30L: the two names do not match, so
        # the guard above is blind to it, and the family splits in every shop's picker.
        variant = catalog_variant_clash(name, brand)
        if variant:
            return variant
        # Every code the row will carry, not just the barcode column: a sheet that lists a size with
        # its own box is filing that code too, and a wrong guard digit on it sells the wrong stock.
        entries = code_entries_for(cells['barcode'], cells.get('sizes'), cells.get('colours'))
        for code, scope, option, other, held in catalog_code_clashes(entries):
            named = 'Barcode' if scope == 'row' else f'Barcode on {scope} "{option}"'
            rival = (f'already on "{str(other).strip()}" as "{held}"' if held else
                     f'already filed under "{str(other).strip()}"')
            return f'{named} "{code}" is {rival}'
        for code, scope, option in entries:
            key = catalog_code_key(code)
            if not key:
                continue
            if not ean_check_digit_ok(code):
                named = 'Barcode' if scope == 'row' else f'Barcode on {scope} "{option}"'
                return f'{named} "{code}" has a wrong check digit — a till would mis-scan it'
            earlier = seen_codes.get(key)
            if earlier:
                return f'same code as row {earlier} of this sheet'
        return None

    # ── writing ──────────────────────────────────────────────────────────────

    def _write(self, plan, owner, publisher):
        budget = writes_left_today(owner)
        written, published, blocked, clashed = 0, 0, 0, 0
        for number, cells, word in plan:
            if budget == 0:
                blocked += 1
                continue
            maker = cells['_maker']
            try:
                with transaction.atomic():
                    # Linked, not copied: the row's ``save()`` writes the word's spelling, its
                    # vertical and that vertical's key from this one link, so a two-hundred-row
                    # sheet cannot file a row whose shelf text disagrees with the word it was
                    # checked against. The maker works the same way — the sheet named a row a lead
                    # had already filed, so the row adopts that filing's spelling and the whole
                    # vertical filters on one maker.
                    row = MasterProduct.objects.create(
                        name=cells['name'],
                        brand=maker.name[:100] if maker else cells['brand'],
                        brand_ref=maker, category=word,
                        barcode=cells['barcode'],
                        image_url=cells['image_url'], default_warranty=cells['warranty'],
                        warranty_months=cells['_months'],
                        requires_imei=cells['requires_imei'].strip().lower() in TRUTHY,
                        size_options=clean_variant_options(cells['sizes']),
                        colour_options=clean_variant_options(cells['colours']),
                        is_active=False, review_status='pending',
                        # Nobody has held this box. A sheet arrives from a price list, and the flag means
                        # a person checked the row against the product — the same claim the fits queue is
                        # for, one level up. A lead's publish is what sets it, never the import.
                        is_verified=False,
                        submitted_by=str(owner.pk), submitted_by_email=owner.email or owner.username,
                        submitted_at=timezone.now(),
                    )
                    # Inside the same transaction, so a row never reaches a shop claiming fits it
                    # did not finish writing. Before the audit entry below, which is what lets one
                    # ``created`` line show the claims a sheet filed with it.
                    if cells['_fits']:
                        set_row_fitments(row, cells['_fits'])
            except IntegrityError:
                # The sheet judged clean a moment ago, so this row collided with one the desk
                # filed while the import was running. Named and skipped rather than raised: a
                # traceback stops the run and leaves the person guessing how much of the sheet
                # landed, and re-running files the rest.
                self.stdout.write(self.style.ERROR(
                    f'  row {number}: {cells["name"]} — filed at the desk while this sheet ran, '
                    'so this copy was skipped. It is already in the catalogue.'))
                clashed += 1
                continue
            log_catalog_edit(row, owner, 'created', {}, catalog_snapshot(row))
            written += 1
            if budget > 0:
                budget -= 1
            if publisher is not None:
                before = catalog_snapshot(row)
                row.is_active = True
                row.review_status = 'approved'
                row.published_by = str(publisher.pk)
                row.published_by_email = publisher.email or publisher.username
                row.published_at = timezone.now()
                row.save(update_fields=['is_active', 'review_status', 'published_by',
                                        'published_by_email', 'published_at', 'updated_at'])
                log_catalog_edit(row, publisher, 'published', before, catalog_snapshot(row))
                published += 1
        self.summary = (written, published, blocked, clashed)

    # ── talking to the terminal ──────────────────────────────────────────────

    def _report(self, plan, problems, owner, publisher, applied):
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING(
            f'{len(plan) + len(problems)} sheet row(s): {len(plan)} to file, {len(problems)} refused'))
        self.stdout.write(f'Filed by {owner} · published by '
                          f'{publisher if publisher else "nobody (rows stay pending)"}')

        for number, name, reason in problems[:MAX_REASONS]:
            self.stdout.write(self.style.ERROR(f'  row {number}: {name or "(blank)"} — {reason}'))
        if len(problems) > MAX_REASONS:
            self.stdout.write(self.style.ERROR(f'  …and {len(problems) - MAX_REASONS} more refused row(s)'))

        if applied:
            written, published, blocked, clashed = self.summary
            self.stdout.write(self.style.SUCCESS(
                f'  filed {written} row(s)'
                + (f', published {published}' if published else ' (pending a lead)')
                + (f'; {blocked} skipped once the daily cap of {CURATOR_DAILY_WRITE_CAP} ran out'
                   if blocked else '')
                + (f'; {clashed} already filed at the desk while this sheet ran'
                   if clashed else '')))
            if blocked:
                self.stdout.write(self.style.WARNING(
                    '  Re-run the sheet tomorrow, or split it: the cap is one person’s typing per day, '
                    'and rows already filed are refused as duplicates, not written twice.'))
        elif not problems:
            self.stdout.write(self.style.SUCCESS('  every row would be accepted.'))


def matches_hint(cells, words):
    """True when the refusal is really about the section column being missing."""
    lowered = cells['category'].strip().lower()
    return bool(lowered) and any(w.name.strip().lower() == lowered for w in words)
