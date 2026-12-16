"""Turn a product photo into drafts a curator can file — without writing a row.

The merchant-side camera scan already reads name, brand and barcode off a pack. A
typing team needs one more thing from the same photo: the details that belong to
*their* vertical, in the vocabulary a lead controls. So this module does the part the
model cannot be trusted with on its own — deciding which listed category word the
answer actually fits, keeping only the fields that word asks for, and warning about a
product the catalogue already holds before a typist spends a submit on it.

Nothing here creates, edits or publishes anything. A draft becomes a catalogue row only
when a curator files it, which is what keeps the daily cap, the audit trail and the
author-cannot-approve rule worth having: an AI answer is a typing shortcut, not a second
writer that slips past the review queue.
"""
from apps.core.catalog_policy import curator_section_keys
from apps.products.catalog_fields import (
    FIELD_ALIASES, UNIT_TRACKED_WORDS, fields_of, value_for_key,
)
from apps.products.models import CatalogCategory
from apps.products.services import (
    catalog_barcode_clash, catalog_clash_payload, catalog_name_clash, catalog_variant_payload,
)

#: A photo of a shelf legitimately holds twenty products; more than that is the model
#: inventing rows, and every one of them costs a typist review time.
MAX_DRAFTS = 20


def offered_words(user, section_key: str = ''):
    """The category words this person may file into, with the details each one needs.

    Scoped to the curator's own verticals, so a phones typist's photo is never offered
    the grocery shelf — the same ceiling the filing form already enforces.
    """
    keys = [key for key in curator_section_keys(user) if not section_key or key == section_key]
    if not keys:
        return []
    rows = (
        CatalogCategory.objects.filter(section__key__in=keys, is_active=True)
        .select_related('section').order_by('sort_order', 'name')
    )
    words = []
    for word in rows:
        fields = fields_of(word)
        words.append({
            'id': str(word.pk),
            'name': word.name,
            'sw': word.name_sw,
            'section': word.section.key,
            'fields': fields,
        })
    return words


def prompt_words(words):
    """The shape :func:`apps.core.assistant.extract_catalog_products` asks for.

    The whole field spec travels, not just its key: a reader that is told ``volume`` wants
    an answer shaped like a measure reads "5L" off a carton, while one told only the word
    ``volume`` is free to answer "five litres" — and the catalogue then holds both.
    """
    return [{'name': word['name'], 'sw': word['sw'], 'fields': word['fields']}
            for word in words]


def _word_index(words):
    """Every spelling of a word that the model might echo back.

    The prompt shows ``Smartphones (Simu Janja)`` so a Swahili-only pack stays
    recognisable; models then return the english name, the Swahili one, or the pair.
    """
    index = {}
    for word in words:
        for name in (word['name'], word['sw'], f"{word['name']} ({word['sw']})"):
            if name:
                index[' '.join(name.split()).lower()] = word
    return index


def _match_word(answer, index, words, section_key: str = ''):
    """The listed word an answer's category text refers to, or ``None``.

    Ambiguity is left unplaced rather than guessed: filing a product under a shelf
    nobody picked is exactly the mistake the word list exists to prevent.
    """
    text = ' '.join(str(answer.get('category') or '').split()).lower()
    if not text:
        return None
    if text in index:
        return index[text]
    hits = {word['id']: word for name, word in index.items() if name in text or text in name}
    if section_key:
        hits = {wid: word for wid, word in hits.items() if word['section'] == section_key}
    return next(iter(hits.values())) if len(hits) == 1 else None


def _clash(answer):
    """Whether filing this draft would be refused, and what it collides with."""
    name, brand = answer.get('name', ''), answer.get('brand', '')
    clash = catalog_name_clash(name, brand)
    if clash is not None:
        return catalog_clash_payload(clash, 'name', typed_name=name)
    # A model that read "Ndoo 20L" off a carton is filing the second size of a product the
    # catalogue already holds under one row, so the photo desk warns about it the same way the
    # typing desk does. The reader is not asked to know which sizes a product comes in.
    variant = catalog_variant_payload(name, brand)
    if variant is not None:
        return variant
    return catalog_clash_payload(catalog_barcode_clash(answer.get('barcode', '')), 'barcode')


def shape_drafts(answers, words, section_key: str = ''):
    """Model answers -> filing-ready drafts, with the category placed server-side.

    Each draft carries its word's fields *with the values filled in*, so the desk
    renders the same form it renders for typing by hand, and anything the model read
    that the word does not ask for survives in ``other`` instead of being thrown away.
    """
    index = _word_index(words)
    drafts = []
    for answer in answers[:MAX_DRAFTS]:
        raw = answer.get('attributes') or {}
        word = _match_word(answer, index, words, section_key)
        fields, consumed = [], set()
        if word is not None:
            for spec in word['fields']:
                consumed.add(spec['key'].lower())
                consumed.update(alias.lower() for alias in FIELD_ALIASES.get(spec['key'], ()))
                fields.append({**spec, 'value': value_for_key(raw, spec['key'])})
        other = {}
        for key, value in raw.items():
            if key.lower() in consumed:
                continue
            text = ' '.join(str(value).split())
            if text:
                other[key[:40]] = text[:200]
        drafts.append({
            'name': answer.get('name', ''),
            'brand': answer.get('brand', ''),
            'barcode': answer.get('barcode', ''),
            'warranty': answer.get('warranty', ''),
            'categoryId': word['id'] if word else '',
            'categoryName': word['name'] if word else '',
            'categorySw': word['sw'] if word else '',
            'sectionKey': word['section'] if word else (section_key or ''),
            'fields': fields,
            'other': other,
            'missing': [field['key'] for field in fields if field.get('required') and not field['value']],
            'already': _clash(answer),
            'unplacedCategory': '' if word else str(answer.get('category') or '')[:100],
        })
    return drafts


def unit_tracked(section_key: str, word_name: str) -> bool:
    """Whether a draft should be offered as unit-tracked (IMEI/serial per device).

    Not a judgement call about the photo — handsets, tablets and laptops are the units
    this platform tracks one device at a time, the same rule the electronics seeder
    applies row by row. A typist can still turn the switch off.
    """
    return (section_key, ' '.join(word_name.split()).lower()) in UNIT_TRACKED_WORDS
