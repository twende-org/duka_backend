"""The v2 typist sheet, judged line by line — the rules behind the upload door.

A typist works in a spreadsheet because that is where a price-list photo gets transcribed, and the file
comes back with 150 rows on it. This module is the half of that round trip that decides what each row is
worth: it takes the header row and the cells exactly as the desk read them and answers, per line, whether
the catalogue would take it, what it would have to ask a lead for first, and why not.

Written as functions returning data rather than as a command that prints, because two doors now read a
sheet: :mod:`apps.products.management.commands.import_catalog` speaks to somebody holding a terminal and
``POST /api/v1/catalog/sheet/preview/`` speaks to a browser. Neither of them may own a private copy of a
rule — a judge that is merely fast is a judge that decides what lands.

Three things this never does:

* **Invent a word.** An unfiled maker or fit becomes an *ask* and nothing else; an invented value in a
  controlled detail is refused. Filing vocabulary is a lead's act (``ASK_FILING_DOORS``), and a shelf word
  a sheet could mint would appear as a real ``Category`` inside every shop that taps one of its rows in.
  A missing shelf word has no ask door yet, so it is refused and exported rather than parked.
* **Trust the file's own paperwork.** ``template_info``, the reference tabs and the dropdowns are a hint
  for the typist. A sheet that has been through Google Sheets or an AI tool has lost them, and the only
  vocabulary truth is the database this reads.
* **Refuse a whole sheet for one line.** Every rule below is per line: one bad row costs one row, and the
  leftovers are what tomorrow's export carries.

The order of the rules is the frozen validation order, and it matters: a row whose shelf word is foreign
does not also get told its maker is unfiled, and a line that repeats another line is named against the
line that came first.
"""
import re

from apps.core.catalog_policy import can_write_section
from apps.products.catalog_fields import (
    OPTION_MAX, UNIT_CHOICES, ask_fold, catalog_brand_key, catalog_code_key,
    catalog_identity, clean_variant_options, code_entries_for, fields_of, fitment_key,
    fold_measures, measure_like, shaped_answer, variant_advice,
)
from apps.products.services import (
    catalog_code_clashes, catalog_name_clash, catalog_variant_clash,
)
from apps.products.selectors import fitment_nodes, fitment_path

#: The nine columns every v2 sheet carries, whatever the vertical. Mirrors ``CATALOG_V2_UNIVERSAL`` in the
#: desk's ``catalogTemplate.ts``; the pinned test is what keeps the two halves saying one thing.
UNIVERSAL = ('name', 'category', 'brand', 'barcode', 'sizes', 'colours', 'fits',
             'warranty', 'warranty_months')
ATTR_PREFIX = 'attr'
#: A sheet is a day of typing, not a database dump. 500 lines is well past either, and the number exists
#: so a stray export of a whole price list is refused with a sentence rather than a timeout.
MAX_SHEET_ROWS = 500
#: One cell, one spreadsheet's worth of characters. Longer is a typist describing the catalogue rather
#: than one product, and every column a row files is narrower than this.
MAX_CELL_CHARS = 500
#: What a line may be told before the report stops reading like a wall of text.
MAX_ROW_REASONS = 6
#: The separator a v2 cell splits on. Deliberately *not* the importer's four: a comma sits inside half the
#: names this catalogue files, and a cell that split on it filed one model as two fits.
SPLIT_HERE = re.compile(r'[;\n]+')
MONTHS_MAX = 1200
FITS_MAX = 12
#: The unit words a warranty cell may carry beside its number, in the two languages a carton is printed in.
#: A bare number is months — the column's name says so — and a year converts, because "mwaka 1" is the
#: common way the promise is written and refusing it only teaches a typist to type 12.
MONTH_WORDS = ('m', 'mo', 'month', 'months', 'mwezi', 'miezi')
YEAR_WORDS = ('y', 'yr', 'yrs', 'year', 'years', 'mwaka', 'miaka')
WARRANTY_SHAPE = re.compile(r'^(\d+)\s*([a-z]*)$')

#: ``GLOBAL_FOLD`` in the template module: one concept, one home on the row, and the sheet never asks for
#: it twice. A folded detail still receives the value in ``attributes``, so the desk's field box is filled
#: by the chip the typist typed once.
FOLD_COLUMNS = {
    'size': 'sizes', 'sizes': 'sizes', 'volume': 'sizes', 'weight': 'sizes',
    'capacity': 'sizes', 'pack_size': 'sizes',
    'colour': 'colours', 'color': 'colours',
    'fits': 'fits', 'fitment': 'fits',
}
#: The same map where a vertical's own vocabulary means something else. ``storage`` on a phone is 128 GB,
#: a chip on a shelf; ``storage`` on a bag of rice is fresh or frozen, and stays its own column.
FOLD_SECTION_COLUMNS = {
    'electronics': {'storage': 'sizes', 'screen_size': 'sizes', 'compatibility': 'fits'},
}

#: What a cell tripped on, as the desk renders it. ``en`` comes from the server so the wording is one
#: wording whoever ran it; the Swahili is the client's dictionary, where every other staff string lives.
REASONS = {
    'blank_name': 'no product name',
    'filler_name': 'the name only says "{detail}"',
    'blank_category': 'no shelf word typed',
    'category_unknown': '"{detail}" is not a shelf word this vertical lists — a lead adds it at '
                        'Catalogue → Shelf words, then this line comes back from the export',
    'category_other_vertical': '"{detail}" is filed under "{detail2}", not this vertical — re-download '
                               'the sheet for the one you are typing',
    'brand_unfiled': 'no maker filed as "{detail}" — ask a lead at Catalogue → Brands',
    'fit_unfiled': 'no fit filed as "{detail}" — ask a lead at Catalogue → Fitments',
    'fit_many_ways': '"{detail}" is filed more than one way — write which: {detail2}',
    'separator_only': 'a ";" separates the {detail} in one cell — a comma sits inside a name, so '
                      '"{detail2}" reads as one value here',
    'fit_too_many': 'more than {detail} fits on one line',
    'model_in_sizes': 'model word in sizes, move to fits — "{detail}" says "{detail2}", which this '
                      'vertical files as a fit and not as a size',
    'chip_too_long': 'a size or colour is longer than {detail} characters: "{detail2}"',
    'chip_folded': 'some {detail} entries folded together: {detail2} typed, {detail3} filed',
    'warranty_shape': '"{detail}" is not a count of months',
    'warranty_range': 'warranty_months has to be a whole number from 0 to {detail}',
    'attr_invented': '"{detail2}" is not a value "{detail}" offers (one of: {detail3})',
    'attr_unreadable': '"{detail2}" is not readable as a {detail}',
    'required_blank': '"{detail}" is required for this shelf word and the cell was blank',
    'repeat_in_sheet': 'the same product as line {detail} of this sheet',
    'code_repeat_in_sheet': 'the same code as line {detail} of this sheet',
    'name_clash': 'already in the catalogue as {detail} ("{detail2}")',
    'variant_clash': '{detail}',
    'code_clash': '{detail} "{detail2}" is {detail3}',
    'check_digit': '{detail} "{detail2}" has a wrong check digit — a till would mis-scan it',
    'no_write_grant': 'this account cannot file in "{detail}"',
    'out_of_budget': 'past the {detail} line(s) today\'s filing budget still covers — bring this line back '
                     'tomorrow',
    'too_many_rows': 'a sheet files at most {detail} lines at a time',
    'cell_too_long': 'a cell holds more than {detail} characters',
}

#: What a sheet line may ask a lead for. Sizes and colours have a filing door too, but a typist never
#: needs it — those two are free chips on a v2 row, so the word is already filed the moment the line does.
#: A maker and a fit are the controlled words, and a third kind would need its own door and its own
#: ``ask_is_filed`` check, which is why a missing shelf word is refused rather than asked.
ASK_KINDS = ('brand', 'fitment')

_FILLER_NAMES = {'-', '--', 'n/a', 'na', 'nil', 'none', 'null', 'test', 'testing', 'x', '?', '.',
                 'tbd', 'unknown', 'msingi', 'majibu', 'kitu', 'product', 'bidhaa', 'muda'}
_LEADING_NUMBER = re.compile(r'^[^a-z]*')


class SheetFormatError(Exception):
    """The file cannot be read at all: there is nothing to judge line by line when there are no lines."""


def fold_header(raw) -> str:
    """A column title the way the template module folds it, so both halves map a header identically.

    ``attr part number``, ``Attr-Part_Number`` and ``ATTRPARTNUMBER`` are one column: a typist who titles
    a column by hand and an export that rewrites case are not two different sheets.
    """
    return re.sub(r'[\s_\-]+', '', str(raw or '').strip().lower())


def attr_key_of(folded: str) -> str:
    """``part number`` for the folded header ``attrpartnumber``; '' when it is not an attr column.

    The raw text keeps its spaces, because that is the spelling ``fields_of`` lists the detail under.
    """
    return folded[len(ATTR_PREFIX):].strip() if folded.startswith(ATTR_PREFIX) else ''


def header_plan(headers, known_keys=()) -> dict:
    """What this header row means: which column holds which field, and what cannot be read.

    A set, never a sequence — an AI or a spreadsheet reorders columns, and a rule that refused that would
    refuse the file for surviving the tool it was typed in. Three refusals only: a universal column
    missing, one column twice, and a column outside the universals and the ``attr_*`` block.

    What the refusals *name* is the header as the sheet wrote it, not the fold of it. A typist hunting for
    ``brandname`` in a file whose column says "Brand Name" would search for a column they never typed, and
    the whole point of the report is that they fix the file rather than the rule.
    """
    universals = {fold_header(column): column for column in UNIVERSAL}
    # The detail keys, indexed the way a header is folded: ``capacity_ah`` and ``attr-Capacity_AH`` are one
    # column, and a map keyed on the raw spelling would report a vertical's own detail as one it does not
    # file. The value is the key ``fields_of`` uses, so the fan-out finds the field by the same name.
    lower = {str(key).strip().lower() for key in known_keys}
    known = {fold_header(key): str(key).strip().lower() for key in known_keys}
    counts, order = {}, []
    for index, raw in enumerate(headers or ()):
        folded = fold_header(raw)
        if not folded:
            continue
        counts[folded] = counts.get(folded, 0) + 1
        order.append((index, folded, raw))
    missing = [column for column in UNIVERSAL if fold_header(column) not in counts]
    duplicated = sorted({str(raw).strip() for _, folded, raw in order if counts[folded] > 1})
    unknown, columns, canonical, attr_unsupported = [], {}, {}, []
    for index, folded, raw in order:
        if folded in universals:
            columns[universals[folded]] = index
            canonical[str(raw)] = universals[folded]
            continue
        key = attr_key_of(folded)
        if not key:
            unknown.append(str(raw).strip())
            continue
        if key in known:
            key = known[key]
        elif lower:
            attr_unsupported.append(str(raw).strip())
        columns[f'attr:{key}'] = index
        canonical[str(raw)] = f'attr:{key}'
    return {'columns': columns, 'missing': missing, 'duplicated': sorted(set(duplicated)),
            'unknown': sorted(set(unknown)), 'attrUnsupported': sorted(set(attr_unsupported)),
            'canonical': canonical}


def entries_in_cell(raw) -> list:
    """Several values in one cell, split on ``;`` and a newline — and on nothing else.

    Deliberately narrower than the importer's splitter: a comma sits inside half the names this catalogue
    files ("Toyota, Hiace" is one van), and a rule that split on it filed one model as two chips. A cell
    that uses a comma is refused with the separator named instead, so the typist fixes one column rather
    than wondering which of two chips the desk kept.
    """
    return [entry.strip() for entry in SPLIT_HERE.split(str(raw or '')) if entry.strip()]


def vocabulary_tables() -> tuple:
    """``(makers, maker_pool, fits, fit_pool, models)`` — every controlled word a file may name.

    One read rather than one per line: 150 lines each asking "is Sunco filed?" is 150 queries for one
    answer, and the same walk has to build the model table the sizes column is checked against, which is a
    tree walk no per-row query would do cheaply. Moved out of the CLI importer, which now calls this, so a
    sheet read in a browser and a CSV read in a terminal index the vocabulary the same way — two walkers
    over the fit tree is how one spelling ends up filed and the other refused.

    Keys are folded by the vocabulary's own rule, because that module reorders a name's words when it
    folds it — a cell typed in a different order has to find the same branch, or the desk refuses a
    spelling it filed itself.
    """
    from apps.products.models import Brand, FitmentTarget

    makers, maker_pool = {}, []
    for maker in Brand.objects.filter(is_active=True).order_by('name'):
        makers.setdefault(maker.name_key, maker)
        maker_pool.append((maker.name_key, maker.name))

    fits, fit_pool, models = {}, [], {}
    for node in FitmentTarget.objects.filter(is_active=True).select_related(
            'section', 'parent__parent__parent'):
        # Every suffix of a branch names it: "Bajaj > Boxer > BM150", "Boxer > BM150" and "BM150" are one
        # part, since a carton states whichever slice the person typing had in front of them. Two filed
        # branches sharing a suffix collide into one key, which is what the "filed more than one way"
        # refusal reports rather than guessing.
        chain = [level.name for level in reversed(fitment_nodes(node))]
        for start in range(len(chain)):
            fits.setdefault(fitment_key(fold_path(' > '.join(chain[start:]))), []).append(node)
        fit_pool.append((fitment_key(fold_path(fitment_path(node))), fitment_path(node)))
        if node.target_type in ('model', 'device'):
            # A make is a maker and an engine is a measure a part is sold by — ``2L`` and ``D4D`` are
            # honest sizes — while ``Hiace`` in a sizes cell is a fit typed one column to the left.
            lane = node.section.key if node.section_id else ''
            tokens = frozenset(fitment_key(node.name).split())
            if tokens:
                models.setdefault(lane, {})[node.name] = tokens
    return makers, maker_pool, fits, fit_pool, models


def sheet_vocabulary(section_key: str) -> dict:
    """The tables above, plus the shelf words, which is what a sheet needs and a CSV row already chose."""
    from apps.products.models import CatalogCategory

    makers, maker_pool, fits, fit_pool, models = vocabulary_tables()
    words = list(CatalogCategory.objects.filter(is_active=True)
                 .select_related('section').order_by('name'))
    shelf, shelf_sections = {}, {}
    for word in words:
        folded = ' '.join(word.name.split()).lower()
        shelf.setdefault(folded, []).append(word)
        shelf_sections[folded] = word.section.key

    return {'makers': makers, 'makerPool': maker_pool, 'fits': fits, 'fitPool': fit_pool,
            'models': models, 'words': words, 'shelf': shelf, 'shelfSections': shelf_sections,
            'sectionKey': section_key}


def near_words(word, pool, limit=3) -> list:
    """The filed words a mistyped cell most plausibly meant, for a refusal that ends a round trip.

    Matched both ways as a substring, because a typist writing "Hiace 2.8L" over a filed "Hiace 2.8" is one
    character away from a row that exists — and a refusal that says only "no such fit" sends them to ask a
    colleague which spelling the platform keeps.
    """
    folded = fitment_key(fold_path(word))
    if not folded:
        return []
    return sorted({label for key, label in pool if folded in key or key in folded})[:limit]


def field_index(section_key: str, words) -> dict:
    """The details this vertical files, as one map, read from the served vocabulary only.

    ``fields_of`` per word, never the static table: a lead can add a detail to one shelf word this
    morning, and a sheet still asking for yesterday's list would refuse a column the desk just filed.
    """
    index, keys = {}, []
    for word in words or ():
        for field in fields_of(word):
            key = str(field.get('key') or '').strip().lower()
            if not key or key in index:
                continue
            index[key] = field
            keys.append(key)
    return {'fields': index, 'keys': keys, 'sectionKey': section_key}


def fold_target(section_key: str, key: str) -> str:
    """Which universal column already holds this detail, '' when the sheet gives it its own column."""
    return FOLD_SECTION_COLUMNS.get(section_key, {}).get(key) or FOLD_COLUMNS.get(key) or ''


def attr_value(field, raw) -> tuple:
    """``(value, problem)`` for one ``attr_*`` cell, ``problem`` in ``('', 'invented', 'unreadable')``.

    A blank is an answer: an empty cell costs nothing, while a required flag a photo cannot read sends a
    typist to invent a value to clear it. A ``choice`` is the one thing refused rather than kept — an
    unfamiliar value in a controlled field is a new vocabulary word, and every shop inherits it. Any other
    type is shaped by the desk's own cleaner and, if it cannot be read, filed as typed with a warning.
    """
    text = ' '.join(str(raw or '').split())
    if not text:
        return '', ''
    kind = str(field.get('type') or 'text')
    options = field.get('options') or []
    if kind == 'choice' and options:
        folded = fold_measures(text).lower()
        for option in options:
            if folded == fold_measures(option).lower():
                return option, ''
        return text, 'invented'
    shaped = shaped_answer(field, text)
    # Readability is judged on what the vocabulary authority's own cleaner produced, not on a second set of
    # patterns here: "Dual" is unreadable as a number only if it still reads as the word afterwards, and a
    # rule that re-guessed the cleaner's regexes would refuse a value the row then files anyway.
    if kind == 'number' and not re.fullmatch(r'-?\d{1,12}(?:\.\d{1,6})?', shaped):
        return shaped, 'unreadable'
    if kind == 'unit' and shaped.lower() not in UNIT_CHOICES:
        return shaped, 'unreadable'
    if kind == 'measure' and not measure_like(shaped):
        return shaped, 'unreadable'
    if kind == 'date' and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', shaped):
        return shaped, 'unreadable'
    if kind == 'yesno' and shaped not in ('yes', 'no'):
        return shaped, 'unreadable'
    return shaped, ''


def fan_out_attrs(cells, columns, word_fields, column_fields, section_key) -> dict:
    """The ``attr_*`` block into ``attributes``, folded columns included, plus the complaints.

    A detail's shape comes from the row's own shelf word when that word lists it, and from the vertical's
    default otherwise: the column set is the vertical's (one sheet, one header) but the row is filed under
    one word, and that word's options are the ones a value has to match. A key this sheet carries no column
    for is not complained about at all — it was cut by the cap, stays visible at the desk, and a warning
    about a cell nobody was given is how a typist starts inventing values to clear it.
    """
    attributes, problems, warnings, unanswered = {}, [], [], []
    for key in sorted(set(column_fields) | set(word_fields)):
        field = word_fields.get(key) or column_fields.get(key)
        if field is None:
            continue
        target = fold_target(section_key, key)
        if f'attr:{key}' not in columns and not target:
            continue
        typed = cells.get(f'attr:{key}', '')
        if target and not typed:
            # A folded detail reads the universal column the typist already filled, in their own words:
            # the chips and the detail are one statement about the product, and a second copy typed
            # differently is the duplicate this fold exists to prevent.
            typed = str(cells.get(target, '') or '').strip()
            if len(entries_in_cell(typed)) > 1:
                # Several chips are not one value. A row offering 2 kg and 5 kg has no single weight to
                # fold, and filing whichever came first would be the sheet inventing a detail it never
                # stated — which is the same claim the choice rule above refuses a typed value for.
                typed = ''
        if not typed:
            if field.get('required'):
                unanswered.append(key)
            continue
        value, trouble = attr_value(field, typed)
        if trouble == 'invented':
            options = field.get('options') or []
            problems.append(('attr_invented',
                             {'detail': key, 'detail2': value, 'detail3': ', '.join(options[:6])},
                             f'"{value}" is not a value "{key}" offers (one of: '
                             f'{", ".join(options) or "none filed"})'))
            continue
        if trouble == 'unreadable':
            warnings.append(('attr_unreadable',
                             {'detail': field.get('type') or 'text', 'detail2': typed},
                             f'"{typed}" is not readable as a {field.get("type")}'))
        attributes[key] = value
    return {'attributes': attributes, 'problems': problems, 'warnings': warnings,
            'requiredBlank': unanswered}


def _verdict(problems, warnings, asks, status, row=None) -> dict:
    return {'status': status, 'problems': problems[:MAX_ROW_REASONS], 'warnings': warnings,
            'asks': asks, 'row': row or {}}


def _refuse(problems, key, params, sentence=None) -> None:
    """One reason in the shape the desk renders: a key it translates, and the words it falls back on.

    ``sentence`` replaces the dictionary text where the caller has something the template cannot hold — a
    clash worth the rival row's own name, an attribute whose legal values are not in the template. Both
    ``en`` and ``detail`` carry it, so a desk that renders the key and one that renders the string say the
    same thing.
    """
    words = sentence or REASONS[key].format(**params)
    problems.append({'key': key, 'en': words, 'detail': words, 'params': params})


def judge_row(cells, columns, *, owner, section_key, word, word_fields, column_fields, vocab,
              seen_names, seen_codes) -> dict:
    """One line, judged in the frozen order: its status, its reasons, and the asks it would raise.

    ``status`` is the worst thing found. ``refused`` means the catalogue would not take the line as it
    stands; ``waiting`` means it is filable now and needs a lead for one word; ``repeat`` means another
    line of this same sheet already carries it.
    """
    problems, warnings, asks = [], [], []
    name = ' '.join(str(cells.get('name') or '').split())
    brand = ' '.join(str(cells.get('brand') or '').split())
    category = ' '.join(str(cells.get('category') or '').split())

    if not name:
        _refuse(problems, 'blank_name', {})
        return _verdict(problems, warnings, asks, 'refused')
    if not category:
        _refuse(problems, 'blank_category', {})
        return _verdict(problems, warnings, asks, 'refused')
    if name.lower() in _FILLER_NAMES:
        _refuse(problems, 'filler_name', {'detail': name})
        return _verdict(problems, warnings, asks, 'refused')
    if word is None:
        elsewhere = vocab.get('shelfSections', {}).get(category.lower(), '')
        if elsewhere and elsewhere != section_key:
            _refuse(problems, 'category_other_vertical', {'detail': category, 'detail2': elsewhere})
        else:
            _refuse(problems, 'category_unknown', {'detail': category})
        return _verdict(problems, warnings, asks, 'refused')
    if not can_write_section(owner, section_key):
        _refuse(problems, 'no_write_grant', {'detail': section_key})
        return _verdict(problems, warnings, asks, 'refused')

    maker = None
    if brand:
        maker = vocab['makers'].get(catalog_brand_key(brand))
        if maker is None:
            near = near_words(brand, vocab['makerPool'])
            asks.append({'kind': 'brand', 'value': brand, 'foldedKey': ask_fold('brand', brand),
                         'door': REASONS['brand_unfiled'].format(detail=brand)
                         + (f', or use what is listed: {", ".join(near)}.' if near else '.')})

    claimed, fit_problem, info = resolve_fits(cells.get('fits'), vocab, section_key)
    if fit_problem == 'separator':
        _refuse(problems, 'separator_only', {'detail': 'fits', 'detail2': info[:60]})
        return _verdict(problems, warnings, asks, 'refused')
    if fit_problem == 'many':
        _refuse(problems, 'fit_too_many', {'detail': FITS_MAX})
        return _verdict(problems, warnings, asks, 'refused')
    if fit_problem == 'ambiguous':
        _refuse(problems, 'fit_many_ways', {'detail': info[0], 'detail2': info[1]})
        return _verdict(problems, warnings, asks, 'refused')
    if fit_problem == 'unfiled':
        fit_word, near = info
        asks.append({'kind': 'fitment', 'value': fit_word,
                     'foldedKey': ask_fold('fitment', fit_word),
                     'door': REASONS['fit_unfiled'].format(detail=fit_word)
                     + (f', or write the branch that exists: {", ".join(near)}.' if near else '.')})

    sizes = clean_variant_options(entries_in_cell(cells.get('sizes')))
    colours = clean_variant_options(entries_in_cell(cells.get('colours')))
    for column, options in (('sizes', sizes), ('colours', colours)):
        raw = str(cells.get(column) or '')
        typed = entries_in_cell(raw)
        if ',' in raw:
            _refuse(problems, 'separator_only',
                    {'detail': column, 'detail2': (raw.split(',')[0].strip() or raw)[:60]})
            return _verdict(problems, warnings, asks, 'refused')
        if any(len(entry) > OPTION_MAX for entry in typed):
            longest = max(typed, key=len)
            _refuse(problems, 'chip_too_long', {'detail': OPTION_MAX, 'detail2': longest[:60]})
            return _verdict(problems, warnings, asks, 'refused')
        if len(typed) > len(options):
            _refuse(warnings, 'chip_folded',
                    {'detail': column, 'detail2': len(typed), 'detail3': len(options)})
    if problems:
        return _verdict(problems, warnings, asks, 'refused')
    # Read after the fits column rather than with the chips beside it: a cell naming "Hiace" as a size is
    # usually a row whose fits column is empty too, and the ask for the fit is the one answer to fix.
    chip, model = model_in_sizes(sizes, vocab['models'], section_key)
    if model:
        _refuse(problems, 'model_in_sizes', {'detail': chip, 'detail2': model})
        return _verdict(problems, warnings, asks, 'refused')

    months, trouble, say = warranty_months_of(cells.get('warranty_months'))
    if trouble:
        _refuse(problems, 'warranty_range' if trouble == 'range' else 'warranty_shape',
                {'detail': MONTHS_MAX if trouble == 'range' else cells.get('warranty_months')}, say)
    # The sentence beside this is never read for a number, on purpose. ``warranty`` is what a card says in
    # the words it uses and the template tells a typist to copy it as written; ``warranty_months`` is the
    # count a shelf sorts by, and the template's own instruction is that "1 year" does not answer it. A
    # server that quietly parsed the prose would file a number the typist never typed, and disagree with
    # the desk's client-side pass about which lines were ready.

    fanned = fan_out_attrs(cells, columns, word_fields, column_fields, section_key)
    for key, params, sentence in fanned['problems']:
        _refuse(problems, key, params, sentence)
    for key, params, sentence in fanned['warnings']:
        _refuse(warnings, key, params, sentence)
    for key in fanned['requiredBlank']:
        field = word_fields.get(key) or column_fields.get(key) or {}
        _refuse(warnings, 'required_blank', {'detail': field.get('en') or key})

    codes = code_entries_for(cells.get('barcode'), sizes, colours)
    for code, scope, option in codes:
        if code and not ean_check_digit_ok(code):
            named = 'Barcode' if scope == 'row' else f'barcode on {scope} "{option}"'
            _refuse(problems, 'check_digit', {'detail': named, 'detail2': code})
            break
    if problems:
        return _verdict(problems, warnings, asks, 'refused')

    identity = catalog_identity(brand, name)
    earlier = seen_names.get(identity)
    if earlier:
        _refuse(problems, 'repeat_in_sheet', {'detail': earlier})
        return _verdict(problems, warnings, asks, 'repeat', {'identity': identity, 'firstLine': earlier})
    for code, _scope, _option in codes:
        folded = catalog_code_key(code)
        if folded and folded in seen_codes:
            _refuse(problems, 'code_repeat_in_sheet', {'detail': seen_codes[folded]})
            return _verdict(problems, warnings, asks, 'repeat',
                            {'identity': identity, 'firstLine': seen_codes[folded]})

    clash = catalog_name_clash(name, brand)
    if clash is not None:
        offered = [option['value'] for option in sizes + colours]
        hint = variant_advice(clash, offered)
        _refuse(problems, 'name_clash', {'detail': clash.review_status, 'detail2': str(clash).strip()},
                f'already in the catalogue as {clash.review_status} ("{str(clash).strip()}")'
                + (f' — {hint}' if hint else ''))
        return _verdict(problems, warnings, asks, 'refused',
                        {'identity': identity, 'clashWith': _row_brief(clash), 'advice': hint})
    variant = catalog_variant_clash(name, brand)
    if variant:
        _refuse(problems, 'variant_clash', {'detail': variant})
        return _verdict(problems, warnings, asks, 'refused', {'identity': identity})
    held = catalog_code_clashes(codes)
    if held:
        code, scope, option, other, existing = held[0]
        named = 'Barcode' if scope == 'row' else f'Barcode on {scope} "{option}"'
        rival = (f'already on "{str(other).strip()}" as "{existing}"' if existing
                 else f'already filed under "{str(other).strip()}"')
        _refuse(problems, 'code_clash', {'detail': named, 'detail2': code, 'detail3': rival})
        return _verdict(problems, warnings, asks, 'refused', {'identity': identity})

    row = {
        'name': name, 'brand': brand, 'brandRef': str(maker.pk) if maker else '',
        'categoryName': word.name, 'categoryId': str(word.pk), 'section': section_key,
        'barcode': ' '.join(str(cells.get('barcode') or '').split())[:100],
        'sizes': sizes, 'colours': colours, 'attributes': fanned['attributes'],
        'warranty': ' '.join(str(cells.get('warranty') or '').split())[:100],
        'warrantyMonths': months,
        'fitPaths': [fitment_path(node) for node in claimed],
        'fitPks': [str(node.pk) for node in claimed],
        'identity': identity,
    }
    return _verdict(problems, warnings, asks, 'waiting' if asks else 'ok', row)


def _row_brief(row) -> dict:
    return {'pk': str(row.pk), 'name': str(row).strip(), 'reviewStatus': row.review_status}


def warranty_months(raw):
    """``(months, problem)`` for a warranty cell — the number a filter reads, not the sentence.

    Returns ``(None, '')`` for a blank cell, which is "not stated" rather than zero: a grocery row has no
    warranty, and a 0 filed against it is a claim that it has one and that it is worthless. Moved here from
    the CLI importer so that a sheet read in a browser and a CSV read in a terminal price the same carton.
    """
    text = ' '.join(str(raw or '').split()).lower()
    if not text:
        return None, ''
    match = WARRANTY_SHAPE.match(re.sub(r'\s+', '', text))
    if match is None:
        return None, f'"{raw}" is not a count of months'
    count, unit = int(match.group(1)), match.group(2)
    if not unit or unit in MONTH_WORDS:
        return count, ''
    if unit in YEAR_WORDS:
        return count * 12, ''
    return None, f'"{raw}" says "{unit}", which is neither months nor years'


def warranty_months_of(raw) -> tuple:
    """``(months, ''|'shape'|'range', sentence)`` — the cell read, plus the ceiling a sheet adds.

    ``MONTHS_MAX`` is a century: a price list promising 400 months on a phone charger is a typist reading
    the wrong column, and one number that large is enough to make every "longest warranty first" sort on
    the desk a joke.
    """
    months, trouble = warranty_months(raw)
    if trouble:
        return None, 'shape', trouble
    if months is not None and months > MONTHS_MAX:
        return None, 'range', (f'warranty_months has to be a whole number from 0 to {MONTHS_MAX} '
                               f'(the cell says "{raw}")')
    return months, '', ''


def ean_check_digit_ok(code: str) -> bool:
    """Guard digit for an all-digit EAN/UPC, so a mistyped code never reaches a till.

    Worth the twelve lines: a barcode that is one character wrong does not fail loudly. It either matches
    nothing in the POS, or it matches some other product and a cashier sells cooking oil while the shop's
    stock count says sugar.
    """
    digits = re.sub(r'[\s-]', '', str(code or ''))
    if not digits.isdigit() or len(digits) not in (8, 12, 13):
        return True  # not an EAN-shaped code at all: a shop's own SKU is fair game
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == int(digits[-1])


def fold_path(raw) -> str:
    """A whole branch written as one name, folded so "toyota>hiace" finds "Toyota > Hiace".

    The separators go because a cell is typed, not exported: one typist writes the arrow, the next writes
    only the model, and both mean the same branch. :func:`apps.products.catalog_fields.fitment_key` sorts
    the words it is given and leaves a ``>`` standing as one of them, so folding a branch without this
    step keys it on a token nobody would ever type.
    """
    return re.sub(r'\s*>\s*', ' ', str(raw or '')).strip().lower()


def model_in_sizes(sizes, models, section_key) -> tuple:
    """``(chip, model)`` the sizes column is wearing, or ``('', '')`` when it holds only sizes.

    Matched on the whole entry rather than a substring, because ``GL-4`` is a gearbox standard and ``A-34``
    a belt section, and a rule that only looked for ``GL`` or ``A3`` inside them would refuse both.
    """
    held = list(models.get(section_key, {}).items()) + list(models.get('', {}).items())
    if not held:
        return '', ''
    for option in sizes:
        words = set(fitment_key(option['value']).split())
        for name, tokens in held:
            if tokens <= words:
                return option['value'], name
    return '', ''


def resolve_fits(raw, vocab, section_key) -> tuple:
    """``(nodes, problem, info)`` for a fits cell.

    ``problem`` is ``''`` or one of ``separator``, ``many``, ``ambiguous``, ``unfiled``, and ``info``
    carries what the refusal or the ask has to name. A fit nobody filed is the one that reaches a lead's
    queue rather than the refusal pile, so it travels with the word and the nearest filed branches; an
    ambiguous branch is refused outright, because guessing which of two filed branches a part fits is a
    claim every shop that taps the row inherits.
    """
    text = str(raw or '')
    if not text.strip():
        return [], '', ''
    if ',' in text:
        return [], 'separator', text
    entries = entries_in_cell(text)
    if len(entries) > FITS_MAX:
        return [], 'many', FITS_MAX
    claimed, seen = [], set()
    for word in entries:
        held = [node for node in (vocab['fits'].get(fitment_key(fold_path(word))) or [])
                if not node.section_id or node.section.key == section_key]
        if not held:
            return claimed, 'unfiled', (word, near_words(word, vocab['fitPool']))
        if len({str(node.pk) for node in held}) > 1:
            return claimed, 'ambiguous', (word, ' / '.join(fitment_path(n) for n in held[:4]))
        node = held[0]
        if str(node.pk) not in seen:
            seen.add(str(node.pk))
            claimed.append(node)
    return claimed, '', ''


def judge_sheet(section_key, headers, rows, *, owner, vocab=None, fields=None) -> dict:
    """Every line of the file, judged in one pass, with the answers only a whole sheet can give.

    The repeat guards run across the file instead of per line, because "the same product twice" is a
    property of the sheet and not of a row: a typist has to be told *which* line to delete. The clash
    guards are the live catalogue's own functions, called per line the way the CLI importer calls them —
    one identity lookup each, on the indexed column. Batched into one query per sheet they would be a
    second spelling of the guard, and a guard the filing doors do not share is a guard a row walks past.
    """
    # The file's geometry first, because it costs no queries: a price list dumped whole is refused before
    # the catalogue is asked anything about it.
    if not rows:
        raise SheetFormatError('the sheet has no lines below its header — nothing to judge')
    if len(rows) > MAX_SHEET_ROWS:
        raise SheetFormatError(f'a sheet files at most {MAX_SHEET_ROWS} lines at a time '
                               f'(this one has {len(rows)})')
    for row in rows:
        for value in row or ():
            if value is not None and len(str(value)) > MAX_CELL_CHARS:
                raise SheetFormatError(f'a cell holds more than {MAX_CELL_CHARS} characters '
                                       f'(for example "{str(value)[:60]}…")')

    vocab = vocab if vocab is not None else sheet_vocabulary(section_key)
    live_words = [word for word in vocab['words'] if word.section.key == section_key]
    fields = fields or field_index(section_key, live_words)
    columns = header_plan(headers, fields['keys'])
    if columns['missing'] or columns['duplicated'] or columns['unknown']:
        raise SheetFormatError('; '.join(part for part in (
            f"missing column(s): {', '.join(columns['missing'])}" if columns['missing'] else '',
            f"duplicated column(s): {', '.join(columns['duplicated'])}" if columns['duplicated'] else '',
            f"column(s) this template has no place for: {', '.join(columns['unknown'])}"
            if columns['unknown'] else '') if part))
    if columns['attrUnsupported']:
        raise SheetFormatError('this vertical does not file a column for: '
                               + ', '.join(columns['attrUnsupported'])
                               + ' — re-download the sheet, the rows copy across')

    word_fields, folded_fields = {}, {}
    for live in live_words:
        listed = {}
        for field in fields_of(live):
            key = str(field.get('key') or '').strip().lower()
            if key:
                listed[key] = field
        word_fields[' '.join(live.name.split()).lower()] = listed
        for key, field in listed.items():
            folded = fold_target(section_key, key)
            if folded:
                folded_fields.setdefault(folded, {})[key] = field

    seen_names, seen_codes, judged = {}, {}, []
    column_fields = dict(fields['fields'])
    counts = {'ok': 0, 'waiting': 0, 'refused': 0, 'repeat': 0}
    for offset, raw_row in enumerate(rows):
        line = 2 + offset  # row 1 is the header, and a typist counts cells, not records
        cells = {}
        for handle, index in columns['columns'].items():
            value = raw_row[index] if index < len(raw_row or ()) else ''
            cells[handle] = '' if value is None else str(value).strip()
        if not any(cells.values()):
            continue
        category = ' '.join(str(cells.get('category') or '').split()).lower()
        word = next((live for live in live_words
                     if ' '.join(live.name.split()).lower() == category), None)
        verdict = judge_row(cells, columns['columns'], owner=owner, section_key=section_key,
                            word=word, word_fields=word_fields.get(category, {}),
                            column_fields=column_fields, vocab=vocab,
                            seen_names=seen_names, seen_codes=seen_codes)
        verdict['line'] = line
        judged.append(verdict)
        counts[verdict['status']] = counts.get(verdict['status'], 0) + 1
        seen = verdict['row'].get('identity') if verdict['status'] in ('ok', 'waiting') else ''
        if seen and seen not in seen_names:
            seen_names[seen] = line
        for code in [entry[0] for entry in code_entries_for(
                verdict['row'].get('barcode'), verdict['row'].get('sizes'),
                verdict['row'].get('colours')) if entry[0]]:
            folded = catalog_code_key(code)
            if folded and folded not in seen_codes:
                seen_codes[folded] = line
    return {'columns': columns, 'rows': judged, 'counts': counts, 'fieldKeys': fields['keys'],
            'foldedFields': folded_fields}


def apply_budget(sheet, left) -> int:
    """Turn the lines this account has no budget for into refusals, in sheet order.

    What stops line 151 is the day's remaining writes, never the geometry of the file: a typist who brings
    back two sheets in a day gets told which lines to bring tomorrow, and the export carries exactly those.
    A line refused for its own reasons spends nothing, so the count runs over the filable lines only.
    ``left`` of ``-1`` is an uncapped account (a superuser), which is why ``None`` and negatives both pass.
    """
    if left is None or left < 0:
        return 0
    rows = sheet['rows']
    filable = [verdict for verdict in rows if verdict['status'] in ('ok', 'waiting')]
    blocked = filable[left:]
    for verdict in blocked:
        verdict['status'] = 'refused'
        _refuse(verdict['problems'], 'out_of_budget', {'detail': left})
        verdict['problems'] = verdict['problems'][:MAX_ROW_REASONS]
    if blocked:
        counts = {'ok': 0, 'waiting': 0, 'refused': 0, 'repeat': 0}
        for verdict in rows:
            counts[verdict['status']] = counts.get(verdict['status'], 0) + 1
        sheet['counts'] = counts
    return len(blocked)


def ask_candidates(judged, section_key) -> list:
    """One line per vocabulary word this sheet needs, naming every row that needs it.

    The desk's queue groups by row, kind and folded value, which is right for a shop standing at a shelf
    and wrong for a file: one brand typed on 30 lines would be 30 queue entries for one decision. The
    folded key is the one :func:`apps.products.services.request_vocabulary` stores, so the dedupe here and
    the write later cannot disagree about what "the same ask" means. A word a lead has already answered —
    either way — is not offered as a fresh tick box.
    """
    from apps.products.models import CatalogEdit

    grouped, order = {}, []
    for verdict in judged:
        if verdict['status'] not in ('ok', 'waiting'):
            # A line that will not be filed today has no business asking a lead for a word: the queue would
            # hold a decision nothing can use, and the export already sends the line back to the typist.
            continue
        for ask in verdict.get('asks') or ():
            handle = (ask['kind'], ask['foldedKey'])
            if handle not in grouped:
                grouped[handle] = {'kind': ask['kind'], 'value': ask['value'],
                                   'foldedKey': ask['foldedKey'], 'door': ask.get('door', ''),
                                   'lines': []}
                order.append(handle)
            grouped[handle]['lines'].append(verdict['line'])

    asked_before, refused_before = set(), {}
    prior = CatalogEdit.objects.filter(
        action='requested', master_product__section__key__iexact=section_key,
        after__kind__in=list(ASK_KINDS)).values_list('after', 'status', 'resolution_note')
    for payload, status, note in prior.order_by('-created_at')[:4000]:
        if not isinstance(payload, dict):
            continue
        handle = (str(payload.get('kind') or ''), str(payload.get('key') or ''))
        asked_before.add(handle)
        if status == 'refused' and handle not in refused_before:
            refused_before[handle] = ' '.join(str(note or '').split())

    candidates = []
    for handle in order:
        ask = grouped[handle]
        note = refused_before.get(handle, '')
        candidates.append({
            'kind': ask['kind'], 'value': ask['value'], 'foldedKey': ask['foldedKey'],
            'lines': ask['lines'], 'door': ask['door'], 'tickDefault': True,
            'alreadyOpen': handle in asked_before,
            'refusedNote': f'a lead refused "{ask["value"]}": {note}' if note else '',
            'sendable': not note,
        })
    return candidates
