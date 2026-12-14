"""Which details each kind of catalogue product is expected to carry.

A handset and a five-litre bottle of cooking oil are both "products", but the
questions worth asking about them are nothing alike: nobody compares phones by
volume, and a shopper cannot buy oil by RAM. ``MasterProduct.attributes`` is one
free-form JSON blob with no schema behind it, so without a list somewhere the
only thing deciding what to type is whichever keystrokes a typist happens to
know — and the same shelf ends up holding ``storage``, ``Storage`` and ``Internal
Storage`` as three different facts.

The word owns the list (``CatalogCategory.fields``), because that is the row a
lead already governs. This module holds what applies when a word has no list of
its own: a per-vertical default, so a shelf word created tomorrow collects
sensible details before anyone remembers to configure it.

Keys are stable english identifiers (``storage``, not ``Hifadhi``) because they
are copied verbatim onto the merchant's own product row when a shop taps a
catalogue row in; the Swahili and English labels here are what people read.
"""
import re

#: A word with more than this many details is a form nobody finishes typing.
MAX_FIELDS_PER_WORD = 16
KEY_MAX = 40
LABEL_MAX = 60

#: The required flag is deliberately rare: a photo often cannot answer a field, and
#: a typist told to fill six "required" details starts inventing values to clear it.
REQUIRED_MAX_PER_WORD = 3

#: What shape an answer takes. Six, because each one buys something specific and
#: nothing else: a keyboard on a phone (`number`), a unit beside the box (`measure`),
#: a list to tap instead of spell (`choice`), yes/no stored as one word instead of
#: four (`yesno`), a calendar (`date`). `text` is the honest remainder.
FIELD_TYPES = ('text', 'measure', 'number', 'choice', 'yesno', 'date')

#: A picker a lead cannot scan on a phone is a picker nobody uses, and a photo reader
#: shown twenty spellings returns none of them.
OPTIONS_MAX = 12
OPTION_MAX = 40
HINT_MAX = 90


def _field(key: str, sw: str, en: str, required: bool = False) -> dict:
    return {'key': key, 'sw': sw, 'en': en, 'required': required}


def _bounded(value, limit: int) -> str:
    """Whitespace-collapsed, length-capped text — what a label or option may be."""
    return ' '.join(str(value or '').split())[:limit]


#: What a vertical asks when one of its words has no list of its own.
SECTION_FIELDS = {
    'food': [
        _field('pack_size', 'Ukubwa wa Kifurushi', 'Pack size'),
        _field('weight', 'Uzito', 'Weight'),
        _field('unit', 'Kipimo', 'Unit'),
        _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
        _field('flavour', 'Ladha', 'Flavour'),
    ],
    'electronics': [
        _field('model', 'Modeli', 'Model'),
        _field('capacity', 'Uwezo', 'Capacity'),
        _field('power', 'Nguvu', 'Power'),
        _field('connectivity', 'Muunganisho', 'Connectivity'),
        _field('colour', 'Rangi', 'Colour'),
    ],
    'fashion': [
        _field('size', 'Saizi', 'Size', True),
        _field('colour', 'Rangi', 'Colour'),
        _field('condition', 'Hali', 'Condition'),
        _field('material', 'Nyenzo', 'Material'),
        _field('fits', 'Infaa kwa', 'Fits'),
    ],
    'home': [
        _field('size', 'Ukubwa', 'Size'),
        _field('material', 'Nyenzo', 'Material'),
        _field('colour', 'Rangi', 'Colour'),
        _field('power', 'Nguvu', 'Power'),
    ],
    'vehicles': [
        _field('fitment', 'Inalingana na', 'Fitment', True),
        _field('part_number', 'Nambari ya Kipuri', 'Part number'),
        _field('material', 'Nyenzo', 'Material'),
        _field('size', 'Ukubwa', 'Size'),
    ],
    'health': [
        _field('strength', 'Uwezo wa Dawa', 'Strength', True),
        _field('pack_size', 'Idadi Kwa Kifurushi', 'Pack size'),
        _field('form', 'Aina ya Dawa', 'Form'),
        _field('prescription', 'Maelekezo ya Daktari', 'Prescription'),
    ],
    'education': [
        _field('subject', 'Soma', 'Subject'),
        _field('level', 'Ngazi', 'Class level'),
        _field('pack_size', 'Idadi Kwa Kifurushi', 'Pack size'),
        _field('material', 'Nyenzo', 'Material'),
    ],
    'construction': [
        _field('size', 'Ukubwa', 'Size'),
        _field('material', 'Nyenzo', 'Material'),
        _field('strength', 'Unguvu', 'Strength'),
        _field('coverage', 'Inafunika Eneo', 'Coverage'),
    ],
    'agriculture': [
        _field('pack_size', 'Ukubwa wa Kifurushi', 'Pack size'),
        _field('active_ingredient', 'Dawa Hai Ndani', 'Active ingredient'),
        _field('target', 'Lengo', 'Target crop/animal'),
        _field('dosage', 'Kiasi cha Kutumia', 'Dosage'),
    ],
    'sports': [
        _field('size', 'Saizi', 'Size'),
        _field('material', 'Nyenzo', 'Material'),
        _field('weight', 'Uzito', 'Weight'),
    ],
    'services': [
        _field('duration', 'Muda wa Huduma', 'Duration'),
        _field('coverage', 'Eneo', 'Coverage area'),
        _field('turnaround', 'Muda wa Kukamilisha', 'Turnaround'),
    ],
    'digital': [
        _field('validity', 'Muda wa Halali', 'Validity'),
        _field('region', 'Eneo', 'Region'),
        _field('platform', 'Jukwaa', 'Platform'),
        _field('accounts', 'Idadi ya Akaunti', 'Accounts'),
    ],
}

#: Where the vertical default would ask the wrong questions. Matched on the word's
#: own ``name`` (the english one the wizard uses), case-insensitively.
WORD_FIELDS = {
    'electronics': {
        'Smartphones': [
            _field('storage', 'Hifadhi', 'Storage', True),
            _field('ram', 'Ram', 'RAM', True),
            _field('screen', 'Skrini', 'Screen size'),
            _field('battery', 'Betri', 'Battery'),
            _field('camera', 'Kamera', 'Camera'),
            _field('network', 'Mtandao', 'Network'),
        ],
        'Feature Phones': [
            _field('battery', 'Betri', 'Battery'),
            _field('network', 'Mtandao', 'Network'),
            _field('sim_slots', 'Slots za SIM', 'SIM slots'),
            _field('screen', 'Skrini', 'Screen size'),
        ],
        'Tablets': [
            _field('storage', 'Hifadhi', 'Storage', True),
            _field('ram', 'Ram', 'RAM'),
            _field('screen', 'Skrini', 'Screen size'),
            _field('battery', 'Betri', 'Battery'),
            _field('connectivity', 'Muunganisho', 'Connectivity'),
        ],
        'Laptops': [
            _field('processor', 'Kichakataji', 'Processor', True),
            _field('ram', 'Ram', 'RAM', True),
            _field('storage', 'Hifadhi', 'Storage'),
            _field('screen', 'Skrini', 'Screen size'),
            _field('graphics', 'Kadi ya Picha', 'Graphics'),
        ],
        'Chargers & Cables': [
            _field('output', 'Nguvu ya Kutoa', 'Output (watts)'),
            _field('ports', 'Vyoo', 'Ports'),
            _field('cable_length', 'Urefu wa Kebo', 'Cable length'),
            _field('fast_charge', 'Mwako wa Haraka', 'Fast charging'),
        ],
        'Power Banks': [
            _field('capacity', 'Uwezo (mAh)', 'Capacity (mAh)', True),
            _field('output_ports', 'Vyoo vya Kutoa', 'Output ports'),
            _field('fast_charge', 'Mwako wa Haraka', 'Fast charging'),
        ],
        'Audio': [
            _field('connectivity', 'Muunganisho', 'Connectivity'),
            _field('battery_life', 'Muda wa Betri', 'Battery life'),
            _field('power', 'Nguvu', 'Power'),
        ],
        'Smartwatches': [
            _field('battery_life', 'Muda wa Betri', 'Battery life'),
            _field('screen', 'Skrini', 'Screen size'),
            _field('water_resistance', 'Kinga ya Maji', 'Water resistance'),
            _field('compatibility', 'Inalingana na Simu', 'Compatibility'),
        ],
        'Memory Cards': [
            _field('capacity', 'Uwezo', 'Capacity', True),
            _field('speed_class', 'Kasi', 'Speed class'),
            _field('card_type', 'Aina ya Kadi', 'Card type'),
        ],
        'Flash Drives': [
            _field('capacity', 'Uwezo', 'Capacity', True),
            _field('interface', 'Kiunganisho', 'Interface'),
        ],
        'Screen Protectors': [
            _field('compatibility', 'Inalingana na Simu', 'Fits model', True),
            _field('material', 'Nyenzo', 'Material'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count'),
        ],
        'Phone Cases': [
            _field('compatibility', 'Inalingana na Simu', 'Fits model', True),
            _field('material', 'Nyenzo', 'Material'),
            _field('colour', 'Rangi', 'Colour'),
        ],
        'Networking': [
            _field('ports', 'Vyoo', 'Ports'),
            _field('speed', 'Kasi', 'Speed'),
            _field('coverage', 'Inafunika Eneo', 'Coverage'),
        ],
        'Laptop Accessories': [
            _field('compatibility', 'Inalingana na', 'Fits model'),
            _field('power', 'Nguvu', 'Power'),
        ],
        'Televisions': [
            _field('screen_size', 'Ukubwa wa Skrini', 'Screen size', True),
            _field('resolution', 'Ubora wa Picha', 'Resolution', True),
            _field('smart_tv', 'Smart TV', 'Smart TV'),
            _field('ports', 'Vyoo', 'Ports'),
        ],
        'Cameras & Photography': [
            _field('megapixels', 'Megapixels', 'Megapixels'),
            _field('storage_media', 'Kadi ya Kumbukumbu', 'Storage media'),
            _field('battery_life', 'Muda wa Betri', 'Battery life'),
        ],
    },
    'food': {
        'Fresh Food': [
            _field('unit', 'Kipimo', 'Unit', True),
            _field('weight', 'Uzito', 'Weight'),
            _field('origin', 'Chimbuko', 'Origin'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
        ],
        'Packaged Food': [
            _field('weight', 'Uzito', 'Weight', True),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Beverages': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Water & Soft Drinks': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count'),
        ],
        'Snacks': [
            _field('weight', 'Uzito', 'Weight'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Meat & Fish': [
            _field('weight', 'Uzito', 'Weight', True),
            _field('cut', 'Aina ya Katakata', 'Cut'),
            _field('storage', 'Hifadhi', 'Storage'),
        ],
        'Dairy': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True),
            _field('fat_content', 'Mafuta Ndani', 'Fat content'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
        ],
        'Cooking Oil': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
        ],
        'Spices': [
            _field('weight', 'Uzito', 'Weight', True),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type'),
            _field('heat_level', 'Ukali', 'Heat level'),
        ],
        'Bread & Cakes': [
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Units per pack'),
            _field('weight', 'Uzito', 'Weight'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life'),
        ],
        'Sugar & Salt': [
            _field('weight', 'Uzito', 'Weight', True),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type'),
        ],
        'Restaurants & Takeaway': [
            _field('servings', 'Inatosha Watu', 'Servings'),
            _field('portion_size', 'Ukubwa wa Sahani', 'Portion size'),
        ],
    },
}

#: Words whose units are tracked one device at a time — IMEI for handsets and tablets,
#: serial for laptops. The same rule ``seed_electronics_catalog`` applies row by row, so
#: an AI draft can prefill the switch instead of leaving every phone untracked.
UNIT_TRACKED_WORDS = {
    ('electronics', 'smartphones'),
    ('electronics', 'feature phones'),
    ('electronics', 'tablets'),
    ('electronics', 'laptops'),
}

#: Which packaging field answers a template key when the model filed it under its
#: own heading instead: a typist asking for ``volume`` still gets the "5L" the pack
#: prints as ``size``.
FIELD_ALIASES = {
    'size': ('size', 'pack_size', 'volume'),
    'pack_size': ('pack_size', 'size', 'pack_count'),
    'pack_count': ('pack_count', 'pack_size', 'unit'),
    'volume': ('volume', 'size'),
    'weight': ('weight',),
    'colour': ('colour', 'color'),
    'unit': ('unit',),
    'storage': ('storage', 'capacity'),
    'capacity': ('capacity', 'volume', 'storage'),
    'shelf_life': ('shelf_life', 'expiryDate', 'expiry'),
}


def value_for_key(fields: dict, key: str) -> str:
    """First non-empty answer for ``key``, including the names it hides behind."""
    if not isinstance(fields, dict):
        return ''
    lowered = {str(name).strip().lower(): value for name, value in fields.items()}
    for candidate in (key, *(FIELD_ALIASES.get(key, ()))):
        value = lowered.get(str(candidate).strip().lower())
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return ''


#: The units a merchant's own product form offers — the same fourteen in
#: ``src/lib/units.ts``. Writing anything outside this list is a trap, not a freedom: the
#: form renders an unknown unit as a blank dropdown, so the shop's next save silently
#: clears the column. Two spellings of one thing ("Kilo" typed at the desk, "kg" read off
#: a carton) is also how a shop ends up stocking the same oil as two separate products.
UNIT_CHOICES = (
    'pcs', 'kg', 'g', 'litre', 'ml', 'box', 'pack', 'metre',
    'dozen', 'pair', 'set', 'roll', 'bag', 'ctn',
)

#: Free text a typist or the photo reader produces, onto :data:`UNIT_CHOICES`. The english
#: half mirrors the client's own map so the two doors cannot drift; the swahili half is
#: what the desk actually hears. ``box`` and ``ctn`` stay apart because a "boksi" and a
#: carton are not the same quantity, and a word outside the list is kept exactly as typed
#: rather than guessed into the nearest match — inventing a unit is worse than carrying
#: the typist's own word.
UNIT_SYNONYMS = {
    'piece': 'pcs', 'pieces': 'pcs', 'each': 'pcs', 'item': 'pcs', 'items': 'pcs',
    'units': 'pcs', 'pc': 'pcs', 'kitu': 'pcs', 'vitu': 'pcs',
    'kipande': 'pcs', 'vipande': 'pcs',
    'kilo': 'kg', 'kilos': 'kg', 'kgs': 'kg', 'kilog': 'kg',
    'kilogram': 'kg', 'kilograms': 'kg', 'kilogramu': 'kg',
    'gram': 'g', 'grams': 'g', 'gramm': 'g', 'grammes': 'g', 'gramu': 'g', 'gm': 'g',
    'l': 'litre', 'ltr': 'litre', 'liter': 'litre', 'liters': 'litre',
    'lita': 'litre', 'litas': 'litre', 'litro': 'litre', 'malita': 'litre',
    'ml': 'ml', 'millilitre': 'ml', 'millilitres': 'ml', 'milliliter': 'ml',
    'milliliters': 'ml', 'mililita': 'ml', 'kililita': 'ml',
    'bx': 'box', 'boksi': 'box', 'maboksi': 'box',
    'pkt': 'pack', 'pkts': 'pack', 'packs': 'pack', 'packet': 'pack',
    'pakiti': 'pack', 'mapakiti': 'pack',
    'm': 'metre', 'meter': 'metre', 'meters': 'metre', 'metres': 'metre', 'mita': 'metre',
    'dz': 'dozen', 'dozens': 'dozen', 'dosini': 'dozen',
    'pr': 'pair', 'pairs': 'pair', 'jofta': 'pair', 'joft': 'pair',
    'sets': 'set', 'seti': 'set',
    'rolls': 'roll', 'rulo': 'roll',
    'bags': 'bag', 'sako': 'bag', 'mfuko': 'bag', 'mifuko': 'bag',
    'ctns': 'ctn', 'crt': 'ctn', 'carton': 'ctn', 'cartons': 'ctn',
    'katoni': 'ctn', 'kartoni': 'ctn', 'karati': 'ctn',
    'makartani': 'ctn', 'makartoni': 'ctn', 'makatoni': 'ctn',
}

#: How a shelf is graded, onto the choices ``Product.condition`` actually offers.
#: Kept separate from :data:`UNIT_SYNONYMS` because an unmapped condition is refused,
#: not preserved: the column drives a storefront filter and a POS badge, so a free-text
#: "Nzuri sana" would list a product no filter can ever find.
CONDITION_WORDS = {
    'new': 'new', 'mpya': 'new', 'mipya': 'new', 'unused': 'new', 'fresh': 'new',
    'used': 'used', 'mitumba': 'used', 'second hand': 'used', 'pre owned': 'used',
    'refurbished': 'refurbished', 'refurb': 'refurbished', 'reconditioned': 'refurbished',
    'rental': 'rental', 'kodi': 'rental',
    'digital': 'digital', 'service': 'service', 'huduma': 'service',
}

_LEADING_COUNT = re.compile(r'^\d+(?:[.,]\d+)?\s*')
_HAS_LETTER = re.compile(r'[a-z]')


def _phrase(value) -> str:
    return ' '.join(str(value).split()).strip(' .,;:/()')


def normalize_unit(value) -> str:
    """One of :data:`UNIT_CHOICES`, or the typist's own word when nothing matches.

    A leading count is stripped first: "5 litre" answers *how much is in it*, which is the
    pack-size field's business, while the unit the till sells by is "litre". The lookup
    order is the client's (:file:`matchUnitByName`) — exact, then a plural, then synonyms —
    so the two doors resolve a word the same way.
    """
    text = _phrase(value)
    if not text:
        return ''
    key = _LEADING_COUNT.sub('', text.lower()).strip(' .,;:/')
    if not _HAS_LETTER.search(key):
        return ''
    if key in UNIT_CHOICES:
        return key
    singular = key[:-1] if key.endswith('s') and not key.endswith('ss') else key
    if singular in UNIT_CHOICES:
        return singular
    return UNIT_SYNONYMS.get(key) or UNIT_SYNONYMS.get(singular) or text


def normalize_condition(value) -> str:
    """One of the model's own condition choices, or '' when the answer is not one."""
    text = _phrase(value).lower()
    if not text:
        return ''
    if text in CONDITION_WORDS:
        return CONDITION_WORDS[text]
    head = re.split(r'[\s\-/,(]+', text, maxsplit=1)[0]
    return CONDITION_WORDS.get(head, '')


#: A typist answering "Saizi: UK8" is naming the thing a merchant stocks by size, so the
#: answer has to reach ``Product.size`` — the column the POS, the labels and the filters
#: read — and not sit only in the spec box. Keys are matched exactly on purpose:
#: ``pack_size`` on a medicine shelf means "12 kwa kartoni", which is not a size.
#: Swahili headings ride alongside the english key so a word configured by hand
#: ("Kipimo") fills the same column as the default list's ("unit").
SPEC_PRODUCT_COLUMNS = (
    ('size', 'size'),
    ('colour', 'color'),
    ('color', 'color'),
    ('weight', 'weight'),
    ('unit', 'unit'),
    ('kipimo', 'unit'),
    ('condition', 'condition'),
    ('hali', 'condition'),
)

#: Columns that hold a controlled value get it canonicalised; the rest keep the answer
#: as typed, bounded to the column's own width.
COLUMN_CLEANERS = {
    'unit': normalize_unit,
    'condition': normalize_condition,
}


def product_columns_from_specs(attributes) -> dict:
    """The shop-product columns a catalogue row's spec answers fill in."""
    if not isinstance(attributes, dict):
        return {}
    lowered = {str(key).strip().lower(): value for key, value in attributes.items()}
    columns: dict = {}
    for spec_key, column in SPEC_PRODUCT_COLUMNS:
        if column in columns:
            continue
        value = lowered.get(spec_key)
        if not isinstance(value, (str, int, float)):
            continue
        answer = COLUMN_CLEANERS.get(column, lambda raw: _phrase(raw)[:100])(value)
        if answer:
            columns[column] = answer
    return columns


def variant_hint(row) -> str:
    """The naming rule for a shelf that is stocked by size or colour.

    Identity is brand + name, so the second size of a shoe has to differ in its
    name or the duplicate guard sends the typist away. "Edit that row instead" —
    right for a real duplicate — reads as a dead end here, because the typist is
    holding a genuinely different product.

    Only a row that never picked its size up into the name needs telling: when the
    filed name already carries the answer, the two really are the same product and
    advice to rename it would be wrong.
    """
    answers = getattr(row, 'attributes', None)
    answers = answers if isinstance(answers, dict) else {}
    name = ' '.join(str(getattr(row, 'name', '') or '').split())
    for key, label in (('size', 'size'), ('colour', 'colour'), ('color', 'colour')):
        value = ' '.join(str(answers.get(key) or '').split())
        if not value:
            continue
        if value.lower() in name.lower():
            return ''
        return (f'This shelf is stocked by {label}: name each row after its {label}, '
                f'like "{name} {value}", or the next {label} files as a duplicate of this one.')
    return ''


def defaults_for(section_key: str, word_name: str = '') -> list:
    """The field list a word uses when its own ``fields`` column is empty."""
    named = WORD_FIELDS.get(section_key) or {}
    if word_name:
        wanted = ' '.join(word_name.split()).lower()
        for name, fields in named.items():
            if name.lower() == wanted:
                return normalize_fields(fields)
    return normalize_fields(SECTION_FIELDS.get(section_key, []))


def _field_shape(item: dict) -> dict:
    """The typing hints a lead attached to one detail, cleaned or dropped.

    Kept out of :func:`normalize_fields` so the list-level rules stay readable, and
    deliberately forgiving: a hint nobody recognises degrades to a plain text box
    rather than losing the detail, because the detail itself is what a shop needs.
    """
    shape = {'type': _bounded(item.get('type') or 'text', 20).lower()}
    if shape['type'] not in FIELD_TYPES:
        shape['type'] = 'text'
    # A *declared* unit is a constraint on the answer, so unlike a typed answer it may
    # not be an unfamiliar word: the picker the form builds has to contain it.
    unit = normalize_unit(item.get('unit'))
    if unit in UNIT_CHOICES:
        shape['unit'] = unit
    raw_options = item.get('options')
    if isinstance(raw_options, str):
        raw_options = re.split(r'[,\n;|]+', raw_options)
    options = []
    if isinstance(raw_options, (list, tuple)):
        for option in raw_options:
            text = _bounded(option, OPTION_MAX)
            if text and text.lower() not in {kept.lower() for kept in options}:
                options.append(text)
    if options:
        shape['options'] = options[:OPTIONS_MAX]
    hint = _bounded(item.get('hint'), HINT_MAX)
    if hint:
        shape['hint'] = hint
    return shape


def normalize_fields(raw) -> list:
    """Trustworthy field specs from anything a client or a DB row holds.

    Old rows carry ``NULL`` in a JSON column, and a form can be submitted twice, so
    this is the one place that decides what a field list means: unique keys, bounded
    labels, at most :data:`MAX_FIELDS_PER_WORD` entries.
    """
    if raw in (None, '', {}, []):
        return []
    if isinstance(raw, dict):
        raw = [{'key': key, 'en': str(value)} for key, value in raw.items()]
    if not isinstance(raw, list):
        return []

    out, seen = [], set()
    for item in raw:
        if isinstance(item, str):
            item = {'key': item}
        if not isinstance(item, dict):
            continue
        key = str(item.get('key') or '').strip()
        if not key:
            continue
        slug = ' '.join(key.split())[:KEY_MAX]
        dedupe = slug.lower()
        if dedupe in seen or len(out) >= MAX_FIELDS_PER_WORD:
            continue
        seen.add(dedupe)
        out.append({
            'key': slug,
            'sw': _bounded(item.get('sw'), LABEL_MAX),
            'en': _bounded(item.get('en') or item.get('label'), LABEL_MAX) or slug,
            'required': bool(item.get('required')) and len(
                [f for f in out if f.get('required')]) < REQUIRED_MAX_PER_WORD,
            **_field_shape(item),
        })
    return out


def fields_of(category) -> list:
    """What a listed word asks for: its own list, or the vertical's default."""
    own = normalize_fields(getattr(category, 'fields', None))
    if own:
        return own
    section = getattr(category, 'section', None)
    return defaults_for(getattr(section, 'key', '') or '', getattr(category, 'name', ''))


def labels_for(fields: list, lang: str = 'sw') -> dict:
    """``{key: label}`` so a form can print a name instead of ``storage``."""
    fallback = 'en' if lang == 'sw' else 'sw'
    return {
        field['key']: (field.get(lang) or field.get(fallback) or field['key'])
        for field in fields
    }
