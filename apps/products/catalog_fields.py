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

#: A word with more than this many details is a form nobody finishes typing.
MAX_FIELDS_PER_WORD = 16
KEY_MAX = 40
LABEL_MAX = 60

#: The required flag is deliberately rare: a photo often cannot answer a field, and
#: a typist told to fill six "required" details starts inventing values to clear it.
REQUIRED_MAX_PER_WORD = 3


def _field(key: str, sw: str, en: str, required: bool = False) -> dict:
    return {'key': key, 'sw': sw, 'en': en, 'required': required}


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


#: A typist answering "Saizi: UK8" is naming the thing a merchant stocks by size, so the
#: answer has to reach ``Product.size`` — the column the POS, the labels and the filters
#: read — and not sit only in the spec box. Keys are matched exactly on purpose:
#: ``pack_size`` on a medicine shelf means "12 kwa kartoni", which is not a size.
SPEC_PRODUCT_COLUMNS = (
    ('size', 'size'),
    ('colour', 'color'),
    ('color', 'color'),
    ('weight', 'weight'),
)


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
        if isinstance(value, (str, int, float)) and str(value).strip():
            columns[column] = ' '.join(str(value).split())[:100]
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
                return [dict(field) for field in fields]
    return [dict(field) for field in SECTION_FIELDS.get(section_key, [])]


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
            'sw': ' '.join(str(item.get('sw') or '').split())[:LABEL_MAX],
            'en': ' '.join(str(item.get('en') or item.get('label') or slug).split())[:LABEL_MAX],
            'required': bool(item.get('required')) and len(
                [f for f in out if f.get('required')]) < REQUIRED_MAX_PER_WORD,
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
