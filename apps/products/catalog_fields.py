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
from datetime import datetime

#: A word with more than this many details is a form nobody finishes typing.
MAX_FIELDS_PER_WORD = 16
KEY_MAX = 40
LABEL_MAX = 60

#: The required flag is deliberately rare: a photo often cannot answer a field, and
#: a typist told to fill six "required" details starts inventing values to clear it.
REQUIRED_MAX_PER_WORD = 3

#: What shape an answer takes. Each one buys something specific and nothing else: a
#: keyboard on a phone (`number`, `date`), a unit beside the box (`measure`), the till's
#: own unit list (`unit`), yes/no stored as one word instead of four (`yesno`), a list to
#: tap rather than spell (`choice`). `text` is the honest remainder.
FIELD_TYPES = ('text', 'measure', 'number', 'unit', 'choice', 'yesno', 'date')

#: A picker a lead cannot scan on a phone is a picker nobody uses, and a photo reader
#: shown twenty spellings returns none of them.
OPTIONS_MAX = 12
OPTION_MAX = 40
HINT_MAX = 90


def _field(key: str, sw: str, en: str, required: bool = False, type: str = 'text',
           unit: str = '', options: tuple = (), hint: str = '') -> dict:
    """One detail a shelf asks for, with the shape that makes it answerable on a phone.

    A value typed in this file is not trusted more than one a lead types in the desk: the
    whole list passes through :func:`normalize_fields`, so a mistake here degrades to a
    text box exactly like a mistake there does.
    """
    field = {'key': key, 'sw': sw, 'en': en, 'required': required, 'type': type}
    if unit:
        field['unit'] = unit
    if options:
        field['options'] = list(options)
    if hint:
        field['hint'] = hint
    return field


def _bounded(value, limit: int) -> str:
    """Whitespace-collapsed, length-capped text — what a label or option may be."""
    return ' '.join(str(value or '').split())[:limit]


#: What a vertical asks when one of its words has no list of its own.
SECTION_FIELDS = {
    'food': [
        _field('pack_size', 'Ukubwa wa Kifurushi', 'Pack size',
               hint='e.g. 500 g, 6 pack, 1 carton'),
        _field('weight', 'Uzito', 'Weight', type='measure', unit='kg'),
        _field('unit', 'Kipimo', 'Unit', type='unit'),
        _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 6 months'),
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
        _field('size', 'Saizi', 'Size', True, hint='e.g. M, 42, One size'),
        _field('colour', 'Rangi', 'Colour'),
        # The picker's words are the ones the till filters on, so a typist answering in
        # Swahili still lands on the same row as one answering in English.
        _field('condition', 'Hali', 'Condition', type='choice',
               options=('Mpya', 'Mitumba', 'Refurbished'), hint='Mpya / Mitumba'),
        _field('material', 'Nyenzo', 'Material'),
        _field('fits', 'Infaa kwa', 'Fits'),
    ],
    'beauty': [
        _field('shade', 'Rangi ya Kibao', 'Shade', hint='e.g. Natural, 3N, Brown'),
        _field('volume', 'Kiasi', 'Volume', type='measure', unit='ml'),
        _field('skin_type', 'Aina ya Ngozi', 'Skin type'),
        _field('hair_type', 'Aina ya Wele', 'Hair type'),
        # Cosmetic dates expire, and a till cannot discount a jar it never saw a date on.
        _field('expiry', 'Tarehe ya Mwisho', 'Expiry date', type='date', hint='MM/YYYY'),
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
            # The examples are not decoration: a photo reader given only the key answers
            # "8", and two shops then hold "8" and "8 GB" as different facts.
            #
            # The picker words are the spellings the live rows already carry — "128 GB" on
            # 45 handsets, "256 GB" on 42 — so tapping a chip lands on the same answer the
            # shop's next filter looks for. screen, battery and camera stay plain text on
            # purpose: inches, mAh and MP are not units the till knows, and a declared unit
            # outside its list is dropped, which would print nothing beside the box anyway.
            _field('storage', 'Hifadhi', 'Storage', True, type='choice',
                   options=('32 GB', '64 GB', '128 GB', '256 GB', '512 GB', '1 TB')),
            _field('ram', 'Ram', 'RAM', True, type='choice',
                   options=('2 GB', '3 GB', '4 GB', '6 GB', '8 GB', '12 GB', '16 GB')),
            _field('screen', 'Skrini', 'Screen size', hint='e.g. 6.7 inches'),
            _field('battery', 'Betri', 'Battery', hint='e.g. 5000 mAh'),
            _field('camera', 'Kamera', 'Camera', hint='e.g. 50 MP'),
            _field('network', 'Mtandao', 'Network', type='choice',
                   options=('2G', '3G', '4G', '5G')),
            # Twelve handsets were filed as "Refurbished" with nothing asking for it, and a
            # used phone is priced off that one word. The options match the fashion shelf so
            # a shop filtering "Mitumba" gets both verticals.
            _field('condition', 'Hali', 'Condition', type='choice',
                   options=('Mpya', 'Refurbished', 'Mitumba'), hint='Mpya / Mitumba'),
        ],
        'Feature Phones': [
            _field('battery', 'Betri', 'Battery', hint='e.g. 2000 mAh'),
            _field('network', 'Mtandao', 'Network', type='choice',
                   options=('2G', '3G', '4G', '5G')),
            _field('sim_slots', 'Slots za SIM', 'SIM slots', type='number',
                   hint='1 or 2 — Dual SIM means 2'),
            _field('screen', 'Skrini', 'Screen size', hint='e.g. 2.4 inches'),
        ],
        'Tablets': [
            _field('storage', 'Hifadhi', 'Storage', True, hint='e.g. 64 GB'),
            _field('ram', 'Ram', 'RAM', hint='e.g. 4 GB'),
            _field('screen', 'Skrini', 'Screen size', hint='e.g. 11 inches'),
            _field('battery', 'Betri', 'Battery', hint='e.g. 7000 mAh'),
            _field('connectivity', 'Muunganisho', 'Connectivity',
                   hint='e.g. WiFi only, or WiFi + 4G'),
        ],
        'Laptops': [
            _field('processor', 'Kichakataji', 'Processor', True,
                   hint='e.g. Intel Core i5 12th gen'),
            _field('ram', 'Ram', 'RAM', True, type='choice',
                   options=('4 GB', '8 GB', '12 GB', '16 GB', '32 GB')),
            # Every laptop in the catalogue says "256 GB SSD" or "512 GB SSD", so the drive
            # is offered with the technology on the chip instead of left to type after it.
            _field('storage', 'Hifadhi', 'Storage', type='choice',
                   options=('128 GB SSD', '256 GB SSD', '512 GB SSD', '1 TB SSD')),
            _field('screen', 'Skrini', 'Screen size', hint='e.g. 15.6 inches'),
            _field('graphics', 'Kadi ya Picha', 'Graphics', hint='e.g. RTX 3050'),
        ],
        'Chargers & Cables': [
            _field('output', 'Nguvu ya Kutoa', 'Output (watts)', hint='e.g. 65 W'),
            _field('ports', 'Vyoo', 'Ports', type='number', hint='1, 2, 3…'),
            # Nine rows answered "USB-C" under a heading the shelf never asked for, which is
            # how a shop ends up with a block nobody can search for by plug.
            _field('connector', 'Kiunganisho', 'Connector', type='choice',
                   options=('USB-C', 'USB-A', 'Micro-USB', 'Lightning')),
            # The metre is one of the till's own units, so this one question can carry the
            # word printed: the typist types "1" and the row keeps "1 metre".
            _field('cable_length', 'Urefu wa Kebo', 'Cable length', type='measure',
                   unit='metre', hint='e.g. 1 m'),
            _field('fast_charge', 'Mwako wa Haraka', 'Fast charging', type='yesno'),
        ],
        'Power Banks': [
            _field('capacity', 'Uwezo (mAh)', 'Capacity (mAh)', True, hint='e.g. 20000 mAh'),
            _field('output_ports', 'Vyoo vya Kutoa', 'Output ports', type='number'),
            _field('fast_charge', 'Mwako wa Haraka', 'Fast charging', type='yesno'),
        ],
        'Audio': [
            # All eleven audio rows filed themselves under "type" — True wireless, Portable
            # speaker, Wired 3.5 mm — while the shelf only ever asked for connectivity.
            _field('type', 'Aina', 'Type', hint='e.g. True wireless, Wired 3.5 mm'),
            _field('connectivity', 'Muunganisho', 'Connectivity'),
            _field('battery_life', 'Muda wa Betri', 'Battery life', hint='e.g. 24 hrs'),
            _field('power', 'Nguvu', 'Power', hint='e.g. 10 W'),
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
            # Sold by the piece in one shop and the kilo in the next, which is the whole
            # reason this one is a picker over the till's own units instead of a text box.
            _field('unit', 'Kipimo', 'Unit', True, type='unit'),
            _field('weight', 'Uzito', 'Weight', type='measure', unit='kg'),
            _field('origin', 'Chimbuko', 'Origin'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 3 days'),
        ],
        'Packaged Food': [
            _field('weight', 'Uzito', 'Weight', True, type='measure', unit='kg'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count', type='number',
                   hint='pieces inside one carton'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 12 months'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Beverages': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True, type='measure', unit='litre',
                   hint='bottles hold 300 ml, 500 ml, 1 litre'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count', type='number',
                   hint='bottles or cans per carton'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Water & Soft Drinks': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True, type='measure', unit='litre',
                   hint='e.g. 500 for a bottle, 20 for a dispenser'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count', type='number',
                   hint='bottles or cans per carton'),
        ],
        'Snacks': [
            _field('weight', 'Uzito', 'Weight', type='measure', unit='g'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Pack count', type='number'),
            _field('flavour', 'Ladha', 'Flavour'),
        ],
        'Meat & Fish': [
            _field('weight', 'Uzito', 'Weight', True, type='measure', unit='kg',
                   hint='per piece if sold that way'),
            _field('cut', 'Aina ya Katakata', 'Cut', hint='e.g. fillet, mince, whole'),
            _field('storage', 'Hifadhi', 'Storage', hint='fresh, or frozen?'),
        ],
        'Dairy': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True, type='measure', unit='litre',
                   hint='e.g. 500 ml, 1 litre'),
            _field('fat_content', 'Mafuta Ndani', 'Fat content', hint='e.g. 3.5%'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 5 days'),
        ],
        'Cooking Oil': [
            _field('volume', 'Kiasi (ml/l)', 'Volume', True, type='measure', unit='litre',
                   hint='e.g. 5 litre, or 200 ml sachet'),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type',
                   hint='e.g. bottle, sachet, jerrycan'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 18 months'),
        ],
        'Spices': [
            _field('weight', 'Uzito', 'Weight', True, type='measure', unit='g'),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type',
                   hint='e.g. sachet, tin, loose'),
            _field('heat_level', 'Ukali', 'Heat level', hint='e.g. mild, hot'),
        ],
        'Bread & Cakes': [
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Units per pack', type='number'),
            _field('weight', 'Uzito', 'Weight', type='measure', unit='g'),
            _field('shelf_life', 'Muda wa Kuhifadhi', 'Shelf life', hint='e.g. 2 days'),
        ],
        'Sugar & Salt': [
            _field('weight', 'Uzito', 'Weight', True, type='measure', unit='kg'),
            _field('pack_type', 'Aina ya Kifurushi', 'Pack type',
                   hint='e.g. sachet, 1 kg pack'),
        ],
        'Restaurants & Takeaway': [
            _field('servings', 'Inatosha Watu', 'Servings', type='number'),
            _field('portion_size', 'Ukubwa wa Sahani', 'Portion size'),
        ],
    },
    # Clothing and footwear share one problem the vertical default cannot answer on its
    # own: a child's size is an age, a man's is a chest measurement, a shoe's is a number,
    # and one "Size" box gets all three typed the same way. So each word names its own
    # example, which is what a shopper then filters a shelf by.
    'fashion': {
        'Men Clothing': [
            _field('size', 'Saizi', 'Size', True, hint='e.g. M, L, XL, 34'),
            _field('colour', 'Rangi', 'Colour'),
            _field('condition', 'Hali', 'Condition', type='choice',
                   options=('Mpya', 'Mitumba', 'Refurbished'), hint='Mpya / Mitumba'),
            _field('material', 'Nyenzo', 'Material', hint='e.g. cotton, polyester'),
            _field('fits', 'Infaa kwa', 'Fits', hint='e.g. chest 38 inches'),
        ],
        'Women Clothing': [
            _field('size', 'Saizi', 'Size', True, hint='e.g. S, M, L, UK 12'),
            _field('colour', 'Rangi', 'Colour'),
            _field('condition', 'Hali', 'Condition', type='choice',
                   options=('Mpya', 'Mitumba', 'Refurbished'), hint='Mpya / Mitumba'),
            _field('material', 'Nyenzo', 'Material', hint='e.g. cotton, chiffon'),
            _field('fits', 'Infaa kwa', 'Fits', hint='e.g. bust 36 inches'),
        ],
        'Children Clothing': [
            _field('size', 'Saizi', 'Size', True, hint='e.g. 2 yrs, 6 yrs, 12 yrs'),
            _field('colour', 'Rangi', 'Colour'),
            _field('condition', 'Hali', 'Condition', type='choice',
                   options=('Mpya', 'Mitumba', 'Refurbished'), hint='Mpya / Mitumba'),
            _field('material', 'Nyenzo', 'Material', hint='e.g. cotton, fleece'),
            _field('age_range', 'Umri', 'Age range', hint='e.g. 2-4 years'),
        ],
        'Undergarments': [
            _field('size', 'Saizi', 'Size', True, hint='e.g. 34B, M, 5'),
            _field('pack_count', 'Idadi Kwa Kifurushi', 'Units per pack', type='number',
                   hint='sold in packs of 3, 5, 10'),
            _field('colour', 'Rangi', 'Colour'),
            _field('material', 'Nyenzo', 'Material', hint='e.g. cotton, nylon'),
        ],
        'Shoes': [
            _field('size', 'Saizi', 'Size', True, hint='e.g. 42, 43, Kids 30'),
            _field('colour', 'Rangi', 'Colour'),
            _field('condition', 'Hali', 'Condition', type='choice',
                   options=('Mpya', 'Mitumba', 'Refurbished'), hint='Mpya / Mitumba'),
            _field('material', 'Nyenzo', 'Material', hint='e.g. leather, canvas'),
            _field('fits', 'Infaa kwa', 'Fits', hint='e.g. men, women, school'),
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
    # Every laptop row filed its chip under ``cpu`` while the shelf asks ``processor``, so a
    # photo reader looking for the template key found nothing on a row that plainly says it.
    'processor': ('processor', 'cpu'),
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


_COUNT_PATTERN = r'\d+(?:[.,]\d+)?'
_MEASURE_AFTER = re.compile(rf'({_COUNT_PATTERN})\s*([a-z]+)')
_MEASURE_BEFORE = re.compile(rf'\b([a-z]+)\s+({_COUNT_PATTERN})\b')

#: The units a product name carries as its size: "Ndoo 20L", "Maji lita 5", "Simu 128GB".
#: Storage and length join the catalogue's own unit list because those are the words a name is
#: spelled with, and each is a differentiator a typist otherwise puts into the name — where
#: "20L" and "20 lita" quietly become two products, and two products become two shelf rows.
MEASURE_WORDS = {
    **{unit: unit for unit in UNIT_CHOICES},
    **UNIT_SYNONYMS,
    'gb': 'gb', 'gig': 'gb', 'gigs': 'gb', 'gigabyte': 'gb', 'gigabytes': 'gb',
    'tb': 'tb', 'terab': 'tb', 'terabyte': 'tb', 'terabytes': 'tb',
    'mb': 'mb', 'megabyte': 'mb', 'megabytes': 'mb',
    'inch': 'inch', 'inches': 'inch', 'inki': 'inch', 'inchi': 'inch',
}


def _count(raw: str) -> str:
    """"2,5" and "20.0" written the one way a name can be compared against."""
    text = raw.replace(',', '.')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def measure_word(token: str) -> str:
    """The canonical unit a word names, or an empty string when it is the typist's own.

    Plurals are read the way :func:`normalize_unit` reads them, so "20 litres" and "20 litre"
    fold alike; a word outside the list is left alone rather than guessed into the nearest unit.
    """
    if token in MEASURE_WORDS:
        return MEASURE_WORDS[token]
    singular = token[:-1] if token.endswith('s') and not token.endswith('ss') else token
    return MEASURE_WORDS.get(singular, '')


def fold_measures(text) -> str:
    """Every count-and-unit pair in a name, written the one way.

    Runs on both sides of the duplicate guard, so it never rewrites a stored row — it only
    decides whether two spellings are the same product. A unit outside :data:`MEASURE_WORDS`
    is left exactly as typed, the way :func:`normalize_unit` leaves an unknown word alone:
    guessing a unit is worse than carrying the typist's own.
    """
    lowered = ' '.join(str(text or '').lower().split())
    if not lowered:
        return ''

    def after(match):
        word = measure_word(match.group(2))
        return f'{_count(match.group(1))}{word}' if word else match.group(0)

    def before(match):
        word = measure_word(match.group(1))
        return f'{_count(match.group(2))}{word}' if word else match.group(0)

    folded = _MEASURE_AFTER.sub(after, lowered)
    return ' '.join(_MEASURE_BEFORE.sub(before, folded).split())


def catalog_identity(brand, name) -> str:
    """Brand and name folded to one spelling: "TECNO  spark 20" meets "Tecno Spark 20".

    This lives beside :func:`fold_measures` rather than in ``services`` because
    ``MasterProduct`` stores the answer in its own indexed column and a model cannot import
    the service layer that imports it. The duplicate scan, the curator form and the
    spreadsheet importer all answer the same question — "is this row already in the
    catalogue?" — so they share one rule. Two spellings of it is how a row passes one gate
    and fails the next.

    Two things beyond case and spacing make a row a duplicate rather than a product: the size
    written more than one way ("Ndoo 20L", "Ndoo lita 20") and the words written in a different
    order. Both are folded away here, and only here, so the guard cannot decide one way on the
    typing form and another way on the importer.
    """
    return ' '.join(sorted(fold_measures(f'{brand or ""} {name or ""}').split()))


def catalog_brand_key(name) -> str:
    """One maker folded to the one spelling its Brand row is keyed on.

    The same folding :func:`catalog_identity` runs, with the product's own name taken out of it:
    case, spacing, a measure written two ways and the words typed in the wrong order all describe
    one company, and a Brand table that keyed on the typist's exact typing would hold "BOSCH "
    beside "Bosch" and teach the desk nothing the free-text column was not already doing. The
    words are sorted for the same reason the identity sorts them — a maker's name retyped as
    "Bata GS" is still GS Bata.

    A hyphen is left exactly as typed, the way :func:`catalog_code_key` leaves a leading zero
    alone: "TP-Link" and "TP Link" are two keys here, because the mark's own punctuation is the
    manufacturer's choice and folding it away would merge makers that differ only by it.

    It lives here rather than in ``services`` for the reason :func:`catalog_identity` gives:
    ``Brand`` stores the answer in its own indexed column, and a model cannot import the service
    layer that imports it.
    """
    return ' '.join(sorted(fold_measures(name).split()))


def fitment_key(name) -> str:
    """A fitment name folded to the one spelling one target row answers for.

    Deliberately :func:`catalog_brand_key` and not a second copy of it: "Hiace 2.8", "2.8 Hiace" and
    "hiace  2.8L" are one van's engine, and the day this fold and the maker fold drift apart is the
    day a curator merges by hand what a rule was supposed to catch. One rule, two readable names at
    the places that use it.
    """
    return catalog_brand_key(name)


def catalog_code_key(code) -> str:
    """A product code folded to the one spelling a scan arrives as.

    A barcode is printed by the manufacturer, so two rows carrying the same digits are one
    product claimed twice — the till cannot know which box the shop is holding. The typist's
    spacing is the only thing standing between that row and the scan: a code pasted from a
    supplier sheet reads "618-9104-150021-3" and the camera returns "61891041500213", while
    an alphanumeric stock code arrives in whichever case the sheet happened to use. Stripping
    separators and folding case is all this does; a leading zero is left alone, because
    deciding whether "06189…" and "6189…" are one code is the manufacturer's job, not ours.
    """
    return re.sub(r'[\s-]+', '', str(code or '')).casefold()


def name_anchor(text) -> str:
    """The word a duplicate has to share, for the scan to narrow on before it compares.

    A measure is no anchor — "20L" is exactly the part a typist spells three ways — so the
    longest plain word is used instead, and the folded identity makes the call.
    """
    words = [word for word in re.findall(r'[a-z]{3,}', str(text or '').lower())
             if not measure_word(word)]
    return max(words, key=len) if words else ''


_SIZE_LIKE = re.compile(r'^(\d+(?:[.,]\d+)?)([a-z]+)$')

#: The colour words a name can be carrying instead of a product. Deliberately short: a
#: leftover word only counts as a variant when the catalogue has evidence for it, and a list
#: that tries to hold every colour English and Swahili can spell turns an unrelated second
#: word into a size nobody meant. Unknown spellings stay filable as their own row.
COLOUR_WORDS = {
    'nyekundu', 'red', 'bluu', 'buluu', 'blue', 'nyeupe', 'white', 'black', 'nyasi', 'nyasani',
    'green', 'kijani', 'njano', 'yellow', 'kahawia', 'brown', 'zambarau', 'purple',
    'newembe', 'pink', 'orange', 'ntuza', 'grey', 'gray', 'gold', 'kauri', 'silver',
    'fedha', 'beige', 'maroon', 'khaki', 'cream',
}


def measure_like(text) -> bool:
    """Whether a folded word is a count wearing a unit: "30l", "5kg", "128gb".

    A bare number is not enough. "Spark 20" and "Spark 30" are two phones, while "Ndoo 20L"
    and "Ndoo 30L" are one bucket twice, and the difference is whether the leftover carries
    the unit the row already lists its sizes in.
    """
    match = _SIZE_LIKE.match(' '.join(str(text or '').split()).lower())
    return bool(match) and bool(measure_word(match.group(2)))


def option_shape(text) -> str:
    """A size written as its pattern of digits and letters: "UK42" is "aa##", "30litre" is "##aaaa".

    Sizes that are not measures — shoe fittings, rim diameters, "Kids 30" — carry no unit this
    module can recognise, so the only honest evidence of what shape a product's sizes take is
    the list on its own row. A leftover word matching that pattern is the next size in the same
    dimension; one that does not is a different word, and the filing stands.
    """
    folded = fold_measures(text).lower()
    if not any(char.isdigit() for char in folded):
        return ''
    return ''.join('#' if char.isdigit() else 'a' if char.isalpha() else '?' for char in folded)


#: The size words a whole vertical legitimately shares: ``XL`` is ``XL`` on every shirt, and a backfill
#: that reported it as a suspected model would teach a curator to ignore the list. Kept as short as
#: :data:`COLOUR_WORDS` for the same reason — a word this table does not know stays under review rather
#: than being waved through by a guess.
SIZE_WORDS = {
    'xs', 's', 'sm', 'small', 'm', 'med', 'medium', 'l', 'lg', 'large', 'xl', 'xxl', 'xxxl', '2xl', '3xl',
    '4xl', '5xl', 'std', 'standard', 'regular', 'one', 'onesize', 'free', 'uni', 'universal', 'kids',
    'child', 'children', 'adult', 'baby', 'men', 'women', 'ladies', 'junior', 'half', 'full',
}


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

#: The same vocabularies, applied to what a typist stores *inside* the row. Worth the
#: duplication: a shelf that files "Mitumba" in its details and "used" in its column
#: leaves the till filtering on one and the spec box showing the other.
ANSWER_CLEANERS = {
    'unit': normalize_unit,
    'kipimo': normalize_unit,
    'condition': normalize_condition,
    'hali': normalize_condition,
}

#: Counts a carton states in words. ``sim_slots`` is the one that matters: the packaging
#: says "Dual SIM", and the POS already counts such a handset as one device with two slots.
COUNT_WORDS = {'single': '1', 'one': '1', 'dual': '2', 'double': '2', 'twin': '2',
               'triple': '3'}
_YES_WORDS = {'yes', 'y', 'true', '1', 'ndiyo', 'iyo', 'ee', 'loe', 'available', 'ina'}
_NO_WORDS = {'no', 'n', 'false', '0', 'hapana', 'tea', 'thea', 'lo', 'none', 'haveno'}

_COUNT = re.compile(r'\d+(?:[.,]\d+)?')
#: Day-first, because that is how the invoices and cartons here are printed; a
#: month-first date would silently move an expiry by up to eleven months.
DATE_FORMATS = ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y',
                '%d %B %Y', '%d %b %Y', '%d %B %y', '%d %b %y')


def _as_yesno(text: str) -> str:
    head = re.split(r'[\s\-/,(]+', text.lower(), maxsplit=1)[0]
    if text.lower() in _YES_WORDS or head in _YES_WORDS:
        return 'yes'
    if text.lower() in _NO_WORDS or head in _NO_WORDS:
        return 'no'
    return ''


def _as_count(text: str) -> str:
    """The number a phrase is carrying, or the small English/Swahili words that mean one."""
    found = _COUNT.search(text)
    if found:
        return found.group().replace(',', '.')
    return COUNT_WORDS.get(re.split(r'[\s\-/,(]+', text.lower(), maxsplit=1)[0], '')


def _as_date(text: str) -> str:
    for shape in DATE_FORMATS:
        try:
            return datetime.strptime(text.lower().replace('  ', ' '), shape).date().isoformat()
        except ValueError:
            continue
    return ''


def _as_measure(text: str) -> str:
    """"5 litres" -> "5 litre": the count, then the unit spelled the way the till spells it."""
    found = _COUNT.search(text)
    if not found:
        return ''
    unit = normalize_unit(text[found.end():])
    if unit not in UNIT_CHOICES:
        return ''
    return f'{found.group().replace(",", ".")} {unit}'


def shaped_answer(field, raw):
    """One answer, brought onto the shape its detail asked for — or kept as typed.

    Never empty and never refused. A typist told their own carton is invalid does not
    argue with the form, they type what the form wants, and the shelf then holds a
    number that is not true. So an answer this code cannot read survives in their words
    for a lead to see, which is the same bargain the required-flag already makes.
    """
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        return str(raw)
    text = ' '.join(str(raw).split())
    if not text:
        return ''
    key = str(field.get('key') or '').strip().lower()
    cleaner = ANSWER_CLEANERS.get(key)
    if cleaner is not None:
        return cleaner(text) or text
    kind = field.get('type') or 'text'
    if kind == 'number':
        return _as_count(text) or text
    if kind == 'unit':
        return normalize_unit(text) or text
    if kind == 'yesno':
        return _as_yesno(text) or text
    if kind == 'date':
        return _as_date(text) or text
    if kind == 'measure':
        return _as_measure(text) or text
    return text


def coerce_answers(fields, attributes) -> dict:
    """A filed row's details, each one fitted to the shape the shelf asked for.

    Called where a curator's typing becomes a catalogue row, so the thousand shops that
    inherit it get one vocabulary rather than eleven spellings of the same fact. Keys the
    word never asked about are left exactly as they arrive: they are the typist's own
    finding, not this list's business.
    """
    if not isinstance(attributes, dict) or not fields:
        return dict(attributes) if isinstance(attributes, dict) else {}
    wanted = {str(field.get('key') or '').strip().lower(): field
              for field in fields if isinstance(field, dict)}
    answers = {}
    for key, value in attributes.items():
        field = wanted.get(str(key).strip().lower())
        answers[key] = shaped_answer(field, value) if field is not None else value
    return answers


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


#: How many sizes or colours one row may offer, and how wide each is allowed to be. A row
#: with more than this is a typist describing the whole catalogue instead of one product, and
#: a picker that scrolls forever is not a picker. Inherited from the detail-chip limits the
#: lead's own options already use, so the desk has one number to remember.
VARIANT_MAX = OPTIONS_MAX
VARIANT_VALUE_MAX = OPTION_MAX
VARIANT_BARCODE_MAX = 100


def clean_variant_options(raw) -> list:
    """Sizes or colours, from anything a client or a spreadsheet sends, into one shape.

    Accepts a list of strings, a "20L · 30L · 50L" run, or entries that already carry a
    barcode, and returns ``[{"value": "30L", "barcode": ""}]``. A value keeps the typist's
    spelling — a shoe is "UK 43" and a colour is "nyekundu", neither of which is a measure
    this module can canonicalise — but two values are *compared* folded, which is the whole
    point: "20L" and "20 litres" are one size, and filing them as two is the duplicate this
    feature exists to stop.
    """
    if raw in (None, '', {}, []):
        return []
    if isinstance(raw, str):
        raw = re.split(r'[,\n;|·]+', raw)
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, (list, tuple)):
        return []

    out, seen = [], set()
    for item in raw:
        value, barcode = '', ''
        if isinstance(item, dict):
            value = str(item.get('value') or item.get('name') or item.get('label') or '')
            barcode = str(item.get('barcode') or '')
        elif isinstance(item, (str, int, float)) and not isinstance(item, bool):
            value = str(item)
        else:
            continue
        value = ' '.join(value.split()).strip(' -·,;')[:VARIANT_VALUE_MAX]
        # A size has to say something: a letter or a non-zero digit. ``0``, ``"-"`` and a cell
        # that holds only punctuation are the shapes a spreadsheet exports when nobody filled
        # the column in, and a chip reading "0" on a merchant's picker is worse than no chip.
        if not re.search(r'[a-z1-9]', value.lower()):
            continue
        folded = fold_measures(value).lower()
        if not folded or folded in seen or len(out) >= VARIANT_MAX:
            continue
        seen.add(folded)
        out.append({'value': value, 'barcode': ' '.join(barcode.split())[:VARIANT_BARCODE_MAX]})
    return out


def variant_key_part(value) -> str:
    """One half of a shelf's variant, folded the way a shelf is compared, not displayed.

    ``Product.size`` keeps the rep's own spelling — "20 Litres" reads better on a receipt than
    "20l" — while the match that decides whether a tap restocks a shelf or builds a twin runs on
    this. One builder, because the tap, the audit and the uniqueness rule below all have to agree
    on when two spellings are one bucket; two spellings of the folding is how a shop ends up with
    two rows of stock for the same shelf.
    """
    return fold_measures(value).lower()


#: What a desk line asks for, and the fold that decides whether two shoutings are one request. A size
#: is folded by the shelf's own rule, because the thing to file is a bucket; a maker and a model are
#: folded by the vocabulary's rule, because "GS Bata" and "Bata GS" are one company and "Hiace 2.8" and
#: "2.8 Hiace" are one engine. Two people typing the same thing in a different order must reach one line,
#: or the desk shows two jobs and files one twice.
ASK_FOLDS = {
    'brand': catalog_brand_key,
    'fitment': fitment_key,
}


def ask_fold(kind, value) -> str:
    """The key one ask is deduped and grouped on, chosen by what was asked for."""
    fold = ASK_FOLDS.get(kind)
    return fold(value) if fold else variant_key_part(value)


def code_entries_for(barcode, size_options, colour_options) -> list:
    """``[(code, scope, option_value)]`` for every code printed on a row's boxes.

    One builder because three doors file a row — the typing form, the admin desk and the
    spreadsheet — and a migration has to seed the same index. A size is asked for its own code
    because a bucket in two sizes ships two boxes, and it is the option's code, not the family's,
    that the till reads.
    """
    sizes, colours = clean_variant_options(size_options), clean_variant_options(colour_options)
    return ([(barcode, 'row', '')]
            + [(opt['barcode'], 'size', opt['value']) for opt in sizes]
            + [(opt['barcode'], 'colour', opt['value']) for opt in colours])


#: What a variant row can be filed as. ``size`` and ``colour`` are the two lists a desk edits today;
#: the other three are here so a phone's ``128GB`` or a can's ``5L`` can be filed as its own dimension
#: later without a migration inventing a type nobody declared. Nothing guesses between them: a value
#: from the size list is a ``size``, whoever typed it.
VARIANT_TYPES = ('size', 'colour', 'storage', 'capacity', 'other')

#: ``variant_key_part`` widens a value rather than shortening it — "20L" folds to "20litre" — so the
#: stored key needs more room than the word it folds, the way ``FitmentTarget.name_key`` does.
VARIANT_KEY_MAX = 120


def variant_entries_for(size_options, colour_options) -> list:
    """``[(type, value, value_key, barcode)]`` for every option a row offers, sizes first.

    One builder, for the reason :func:`code_entries_for` gives: the save that mirrors the JSON, the
    command that seeds the table and the audit that compares the two have to count the same buckets.
    Duplicates are already folded away upstream — ``clean_variant_options`` keeps one entry per folded
    spelling — so one option in, one variant out.
    """
    out = []
    for kind, raw in (('size', size_options), ('colour', colour_options)):
        for option in clean_variant_options(raw):
            out.append((kind, option['value'], variant_key_part(option['value']), option['barcode']))
    return out


def variant_lists(row) -> tuple:
    """``(sizes, colours)`` a row offers, each as stored entries.

    One place reads the two columns, so a row that predates them — ``NULL`` in the JSON
    column, or a row whose lists arrived as a comma-run from a spreadsheet — reaches every
    caller as a list of ``{"value", "barcode"}`` dicts rather than making each one test.
    """
    return (clean_variant_options(getattr(row, 'size_options', None)),
            clean_variant_options(getattr(row, 'colour_options', None)))


def offers_variant(row, value) -> bool:
    """Whether this row already offers the size or colour a new filing is reaching for.

    The row's own spec answers count alongside its option lists: a row filed "Ndoo / Saizi
    20L" before variants existed does offer 20L, and telling the typist to add it to a list
    would send them editing a row that already says it.
    """
    wanted = fold_measures(value).lower()
    if not wanted:
        return False
    answers = getattr(row, 'attributes', None)
    answers = answers if isinstance(answers, dict) else {}
    sizes, colours = variant_lists(row)
    held = [option['value'] for option in (*sizes, *colours)]
    held += [answers.get(key) for key in ('size', 'colour', 'color')]
    return wanted in {fold_measures(hold).lower() for hold in held if hold}


def variant_answers(answers) -> list:
    """The size and colour a filing states, as typed, sizes first."""
    answers = answers if isinstance(answers, dict) else {}
    out = []
    for key in ('size', 'colour', 'color'):
        value = ' '.join(str(answers.get(key) or '').split())
        if value and value.lower() not in {kept.lower() for kept in out}:
            out.append(value)
    return out


def variant_advice(row, values=None, named: bool = False) -> str:
    """Where the second size of an existing product goes, in one sentence.

    Replaces the instruction to name a row after its size. That rule let one typist's typing
    create a shelf: "Ndoo 20L" and "Ndoo 30L" are two master rows, so a lead who approved one
    size had approved a product the shop does not sell, and every merchant saw one family
    split down the picker. The sizes live on the row now, and the rep taps the ones that shop
    stocks.

    ``named`` puts the row in front of the sentence for a caller that has not introduced it
    yet; the filing doors already quote the row they clashed with, and a second mention reads
    like two different products are being discussed.

    Silent when the value is already on offer: there the plain "edit that row instead"
    message is the right answer, and advice pointing at a list that already holds the value
    would send the typist editing for nothing.
    """
    sizes, colours = variant_lists(row)
    listed = [option['value'] for option in (*sizes, *colours)]
    wanted = [str(value).strip() for value in (values or [])
              if str(value).strip() and not offers_variant(row, value)]
    if not wanted:
        return ''
    quoted = ' or '.join(f'"{value}"' for value in wanted[:2])
    lead = f'"{str(row).strip()}" is already in the catalogue. ' if named else ''
    if listed:
        return (lead + f'It comes in {", ".join(listed)}. Add {quoted} to that row\'s Saizi / Rangi '
                'list instead of filing a second row, so every shop can choose it too.')
    return (lead + f'{quoted} is a size or colour, not a different product. Put it on that row\'s '
            'Saizi / Rangi list instead of filing a second row.')


def variant_choice(row, raw) -> dict:
    """What one shop tap chose, resolved against the sizes and colours the row offers.

    A rep taps a chip, so the value usually arrives already spelled the way the lead filed it.
    Two other things arrive too: a phone that adds a space, which must not read as a different
    size and put a second "Ndoo 30L" on the shelf beside the first, and a value the catalogue has
    never heard of — the escape hatch a shop uses when it stocks a size nobody filed. The second
    is what ``offered`` says false for, and it is the only tap worth telling a lead about.

    The row's spelling wins whenever the two fold to one size, because the picker marks a chip as
    added by comparing spellings: a shelf row reading "lita 20" under a chip reading "20L" would
    offer the same bucket twice.
    """
    raw = raw if isinstance(raw, dict) else {}
    sizes, colours = variant_lists(row)

    def resolve(kind, value):
        value = ' '.join(str(value or '').split()).strip(' -·,;')[:VARIANT_VALUE_MAX]
        if not value:
            return {'value': '', 'offered': False, 'barcode': ''}
        folded = fold_measures(value).lower()
        for option in (sizes if kind == 'size' else colours):
            if fold_measures(option['value']).lower() == folded:
                return {'value': option['value'], 'offered': True, 'barcode': option['barcode']}
        return {'value': value, 'offered': offers_variant(row, value), 'barcode': ''}

    size = resolve('size', raw.get('size'))
    colour = resolve('colour', raw.get('colour') or raw.get('color'))
    return {
        'size': size, 'colour': colour,
        'phrase': ' '.join(value['value'] for value in (size, colour) if value['value']),
        'unlisted': [{'kind': kind, 'value': value['value']}
                     for kind, value in (('size', size), ('colour', colour))
                     if value['value'] and not value['offered']],
    }


def variant_label(name, chosen) -> str:
    """A shop row's own name: the product, then the size and colour this tap stocked.

    Only the catalogue row stays generic. A merchant's shelf has to say which bucket it holds,
    because the till, the receipt and the search box all read this one string.
    """
    phrase = ' '.join(str((chosen or {}).get('phrase') or '').split())
    return f'{str(name).strip()} {phrase}'.strip()[:255]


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
