from django.db.models import BooleanField, Count, Exists, Min, OuterRef, Q, QuerySet, Sum, Value
from django.db.models.functions import Coalesce, Length, Trim

# pyrefly: ignore [missing-import]
from apps.core.search import SearchField, search_queryset
# pyrefly: ignore [missing-import]
from apps.products.catalog_fields import clean_variant_options, variant_key_part
# pyrefly: ignore [missing-import]
from apps.products.models import (
    CatalogCategory, CatalogEdit, CatalogSection, MasterProduct, Product,
)
# pyrefly: ignore [missing-import]
from apps.shops.models import Shop

# Weights mirror the client-side rankBySearch field map the ranking primitive
# ports. SKU/barcode outweigh the product name so an exact code lookup lands on
# the first page ("barcode-first"); the relation paths require select_related.
PRODUCT_SEARCH_FIELDS = (
    SearchField('name', 10),
    SearchField('sku', 12),
    SearchField('barcode', 12),
    SearchField('brand', 7),
    SearchField('category__name', 6),
    SearchField('shop__name', 5),
    SearchField('shop__location', 3),
    SearchField('description', 2),
)


def get_public_products(*, shop: Shop) -> QuerySet[Product]:
    """Products a storefront may show for this shop.

    Mirrors ``getProductsByShop`` on Firestore exactly: every product with
    ``publishToDirectory !== false``, with no status filter — merchant surfaces
    (ShopCard, ShopProductGrid) show inactive rows and consumer pages filter
    ``status === 'active'`` client-side, so filtering here would change what
    those pages render after cutover.

    ``is_active`` is the one flag filtered here: a product the API "deleted"
    keeps its row to preserve receipts and IMEI history, and Firestore's delete
    made the document vanish outright, so hiding it is what preserves that
    behaviour rather than changing it.

    Admin shop approval is the gate: a shop the platform admin has not approved
    (``isPublic`` false — the AdminShops "Approve" toggle) serves nothing here,
    so its products never reach the marketplace home.

    ``stock``/``min_stock`` replace the separate ``shops/{id}/inventory`` read the
    storefront used to make: the pages merged the two client-side and hid rows at
    zero stock, so a product with no inventory row still reads as out of stock.
    """
    if not shop.isPublic:
        return Product.objects.none()
    return (
        Product.objects.filter(shop=shop, publish_to_directory=True, is_active=True)
        .select_related('category', 'shop')
        .annotate(
            stock=Sum('inventory__quantity', default=0),
            min_stock=Coalesce(Min('inventory__low_stock_threshold'), Value(5)),
        )
        .order_by('-created_at')
    )


def search_public_products(*, query: str = '', category: str = None,
                           shop: Shop = None):
    """Cross-shop storefront search over approved shops' directory products.

    Shares every gate with ``get_public_products`` (the shop is platform-approved
    and the product is published to the directory), so search can never surface a
    row the storefront itself would hide. Meaningful queries come back as a
    ranked list; an empty query falls through to browse order (newest first).
    """
    products = (
        Product.objects.filter(shop__isPublic=True, publish_to_directory=True, is_active=True)
        .select_related('category', 'shop')
        .annotate(
            stock=Sum('inventory__quantity', default=0),
            min_stock=Coalesce(Min('inventory__low_stock_threshold'), Value(5)),
        )
        .order_by('-created_at')
    )
    if shop is not None:
        products = products.filter(shop=shop)
    if category:
        products = products.filter(category__name__iexact=category)
    return search_queryset(products, query, PRODUCT_SEARCH_FIELDS)


def search_products(queryset, query: str):
    """Rank an already-gated product queryset for a ``?search=`` read."""
    return search_queryset(queryset, query, PRODUCT_SEARCH_FIELDS)


# Barcode outweighs the name so an exact-code lookup lands on the first page,
# the same rule PRODUCT_SEARCH_FIELDS applies to shop products.
MASTER_PRODUCT_SEARCH_FIELDS = (
    SearchField('name', 10),
    SearchField('barcode', 12),
    SearchField('brand', 8),
    SearchField('category_name', 5),
)


def catalog_lanes_for_shop(shop: Shop) -> list:
    """The catalogue lanes (``MasterProduct.niche`` values) a shop is entitled to.

    ``CatalogSection.shop_category_ids`` holds the setup-wizard ids the shelf was
    built for, so this join lives in the data rather than in client code: seeding
    a vertical lights up that vertical's shops on its own, with no app release.

    Matching is done in Python, not SQL: JSON-list containment over
    ``shop_category_ids`` is Postgres-only, and twelve sections are cheaper to
    scan than a second query path that breaks on the CI database.
    """
    picks = {str(pick) for pick in (shop.productCategories or [])}
    if not picks:
        return []
    lanes = []
    for section in CatalogSection.objects.filter(is_active=True).order_by('sort_order'):
        if picks & {str(pick) for pick in (section.shop_category_ids or [])}:
            lanes.append(section.key)
    return lanes


def _apply_lane_filter(products, *, niche: str = None, niches: list = None):
    """Scope a catalogue queryset to a merchant's lanes, and stay inside them.

    A lane that is not filed yet answers with nothing. Rescuing an empty slice by
    dropping the filter showed a farm shop 200 handsets it cannot sell, and its
    merchant read them as the platform's offer for their trade; an honest empty
    picker is what the client is built to explain.

    ``niche``/``niches`` left empty still means *no scope at all*: a shop the
    section table cannot place keeps browsing everything, which is a different
    claim from a lane that is simply not seeded yet.
    """
    if niche:
        return products.filter(niche=niche)
    if niches:
        return products.filter(niche__in=niches)
    return products


def catalog_facets(*, shop: Shop = None, niche: str = None, niches: list = None):
    """Category and brand counts for the slice a picker is about to browse.

    Counts are taken over the whole lane, never over the rows a page happens to
    have loaded: a filter rail assembled from fetched rows changes shape as the
    merchant scrolls and hides every word past the first pages.

    ``category_name``/``brand`` are deliberately not applied here — the rail must
    stay complete while one of them is selected.

    ``lanes`` and ``rows`` tell the picker *why* it has nothing to show. An empty
    result is either "this trade has no filed products yet" or "your filters matched
    nothing", and those need different answers: the first points at adding the
    product by hand, the second at clearing a filter.
    """
    if niches is None and shop is not None:
        niches = catalog_lanes_for_shop(shop)
    products = _apply_lane_filter(
        MasterProduct.objects.filter(is_active=True), niche=niche, niches=niches
    )
    labels = _category_labels(products)
    categories = list(
        products.exclude(category_name='').values('category_name')
        .annotate(count=Count('id')).order_by('-count', 'category_name')
    )
    brands = list(
        products.exclude(brand='').values('brand')
        .annotate(count=Count('id')).order_by('-count', 'brand')
    )
    lane_keys = [niche] if niche else list(niches or [])
    lanes = [
        {'key': section.key, 'name': section.name, 'nameSw': section.name_sw}
        for section in CatalogSection.objects.filter(
            key__in=lane_keys, is_active=True).order_by('sort_order')
    ]
    return {
        'categories': [
            {
                'name': row['category_name'],
                'nameSw': labels.get(row['category_name'].lower(), ''),
                'count': row['count'],
            }
            for row in categories
        ],
        'brands': [{'name': row['brand'], 'count': row['count']} for row in brands],
        'lanes': lanes,
        'rows': products.count(),
    }


#: How many brand names one typing of the brand box is answered with: enough to recognise
#: the maker on screen, few enough that a phone keyboard never hides the field behind it.
BRAND_SUGGESTION_LIMIT = 8


def _spelling_rank(brand: str) -> tuple:
    """How well one stored spelling deserves to be the name every future row uses.

    Sorting on this is what makes the answer repeatable instead of whatever the database
    happened to group first: tidy spacing beats a brand saved as ``tecno ``, a name that starts
    with a capital beats one shouted as ``TECNO``, and the last word is the string itself so two
    teams asking the same question are offered the same spelling.
    """
    return (
        ' '.join(brand.split()) != brand,
        not brand[:1].isupper(),
        brand.isupper() and len(brand) > 2,
        brand,
    )


def _text_suggestions(rows, column: str, q: str, limit: int, key: str) -> list:
    """One tappable entry per value a text column holds, most-used first.

    Grouping folds case and spacing before counting, so a value typed three ways comes back as one
    name rather than three near-identical ones, and the wording offered is the one the most rows
    already wear — tapping it is what keeps the book on a single spelling. The count travels with the
    value because ``Tecno 212`` tells a typist something a bare ``Tecno`` does not: this is already in
    the catalogue, in that many rows.

    The caller's own queryset decides what is readable, so a curator is offered the values their
    verticals hold and nothing else.
    """
    needle = ' '.join(str(q or '').split()).lower()
    grouped = rows.exclude(**{column: ''}).values(column).annotate(n=Count('id'))
    if needle:
        # Cheap narrowing only: a value's stored case and spacing cannot be trusted, so the folded
        # comparison below is what actually decides the answer.
        grouped = grouped.filter(**{f'{column}__icontains': needle})

    merged = {}
    for row in grouped:
        text = str(row[column] or '')
        fold = ' '.join(text.split()).lower()
        if fold and (not needle or needle in fold):
            merged.setdefault(fold, []).append((text, row['n']))

    ranked = [
        {
            key: min(spellings, key=lambda s: (-s[1], _spelling_rank(s[0])))[0],
            'count': sum(n for _, n in spellings),
        }
        for spellings in merged.values()
    ]
    ranked.sort(key=lambda entry: (-entry['count'], entry[key].lower()))
    return ranked[:limit]


def brand_suggestions(rows, q: str = '', limit: int = BRAND_SUGGESTION_LIMIT) -> list:
    """The brands these rows already carry, one entry per maker.

    A brand nobody has filed stays typable rather than becoming untypeable: makers arrive weekly, and
    a closed list at the only door staff can reach would keep a new one out of the catalogue entirely.
    """
    return _text_suggestions(rows, 'brand', q, limit, 'brand')


#: A warranty is a short promise, so four is enough to cover what a vertical nearly always means
#: while still leaving room for the box a typist needs for the fifth case.
WARRANTY_SUGGESTION_LIMIT = 4


def warranty_suggestions(rows, q: str = '', limit: int = WARRANTY_SUGGESTION_LIMIT) -> list:
    """The warranties these rows already promise, most-used first.

    Worth a tap for the same reason a brand is, and for one reason a brand does not have: production
    holds ``12 months warranty`` 148 times and ``1 year warranty`` 15 times, which is one promise
    written two ways. Tapping the wording the book already uses stops a typist adding a third way to
    say it, and the free box beside the taps stays open because a row's guarantee is the merchant's
    to decide.
    """
    return _text_suggestions(rows, 'default_warranty', q, limit, 'warranty')


#: Sizes offered to a tap are a shortlist, not a menu: six pills fit above a phone keyboard and
#: the typist's own new value still has a box to go in.
VARIANT_SUGGESTION_LIMIT = 6


def variant_suggestions(rows, kind: str = 'size', q: str = '',
                        limit: int = VARIANT_SUGGESTION_LIMIT) -> list:
    """The sizes (or colours) these rows already come in, most-used first, one entry per bucket.

    Sizes are not a column that can be grouped in SQL: they live inside each row's JSON list
    beside the code printed on that size's box, so this walks the rows. That is the honest cost of
    the shape, and it is cheap at a few hundred rows per vertical and will need a side table long
    before it needs an apology — the scan is bounded by the caller's queryset, not by the table.

    Folding runs through :func:`variant_key_part`, the same fold the shelf's uniqueness rule uses,
    so ``20L`` and ``20 litres`` come back as one pill rather than two. The tie-break is not
    :func:`_spelling_rank`'s: a size is mostly digits and a unit, so ``20L`` being all-caps is normal
    rather than shouting, and the shorter spelling is the one a shelf can show.
    """
    column = 'colour_options' if str(kind).lower().startswith('colour') else 'size_options'
    needle = variant_key_part(q)
    merged = {}
    for raw in rows.values_list(column, flat=True).iterator(chunk_size=500):
        for entry in clean_variant_options(raw):
            value = entry['value']
            fold = variant_key_part(value)
            if not fold or (needle and needle not in fold):
                continue
            merged.setdefault(fold, []).append(value)

    ranked = [
        {'value': sorted(spellings, key=lambda s: (-spellings.count(s), len(s), s.lower()))[0],
         'count': len(spellings)}
        for spellings in merged.values()
    ]
    ranked.sort(key=lambda entry: (-entry['count'], entry['value'].lower()))
    return ranked[:limit]


def _category_labels(products) -> dict:
    """Swahili label for each word the sliced rows carry, keyed lowercase.

    Read off the slice rather than the requested lanes: a shop the section table
    cannot place browses every vertical, and those words need their labels too.
    Words no row carries, and words typed before any list existed, come back
    unlabelled and the client shows the stored name.
    """
    niches = [niche for niche in products.values_list('niche', flat=True).distinct() if niche]
    sections = CatalogSection.objects.filter(is_active=True)
    if niches:
        sections = sections.filter(key__in=niches)
    labels = {}
    for row in CatalogCategory.objects.filter(section__in=sections, is_active=True) \
            .exclude(name_sw='').values_list('name', 'name_sw'):
        labels.setdefault(row[0].lower(), row[1])
    return labels


def search_master_products(*, query: str = '', niche: str = None,
                           niches: list = None,
                           category_name: str = None, brand: str = None,
                           shop: Shop = None):
    """Catalogue browse/search behind the tap-to-add picker.

    Platform data, not tenant data: every shop reads the same rows, so this
    queryset is deliberately NOT passed through ``ShopScopedQuerysetMixin`` —
    its ``shop_id`` filter would return nothing for a row that has no shop. The
    only gate is ``is_active``.

    With ``shop`` set, each row is annotated ``already_added`` so the picker can
    show what the merchant already carries instead of offering a second tap.

    An explicit ``niches`` list always wins (it is how a caller overrides the
    shop's own lanes); without one, ``shop`` resolves its lanes from the section
    table — see :func:`catalog_lanes_for_shop`.

    Returns a queryset for a browse (no meaningful ``query``) and a ranked list
    for a search, exactly like :func:`apps.core.search.search_queryset`; callers
    must pass the result straight to the paginator, which accepts both.
    """
    if niches is None and not niche and shop is not None:
        niches = catalog_lanes_for_shop(shop)

    products = _apply_lane_filter(
        MasterProduct.objects.filter(is_active=True), niche=niche, niches=niches
    )
    if category_name:
        products = products.filter(category_name__iexact=category_name)
    if brand:
        products = products.filter(brand__iexact=brand)

    if shop is not None:
        products = products.annotate(
            # Only rows the shop still carries count as added: after a soft
            # delete the picker must offer the catalogue row again.
            already_added=Exists(
                Product.objects.filter(master_product=OuterRef('pk'), shop=shop, is_active=True)
            )
        )
    else:
        products = products.annotate(
            already_added=Value(False, output_field=BooleanField())
        )

    return search_queryset(products, query, MASTER_PRODUCT_SEARCH_FIELDS)


def carried_variants(shop: Shop, master_ids) -> dict:
    """Which sizes and colours this shop already stocks, per catalogue row.

    ``alreadyAdded`` answers "does this shop carry the row" and is annotated in SQL. The chips
    need the finer question — "which of these has the rep already tapped" — and the answer lives in
    the shop's own product columns, spelled however that merchant wrote them. Read in Python over
    one query for the page rather than in an aggregate, because Postgres and the local SQLite file
    do not agree on the function that would do it in SQL, and a picker that breaks on one of them
    is worse than a loop.

    :returns: ``{master_id: {'sizes': [...], 'colours': [...]}}``, missing rows simply absent
    """
    if shop is None or not master_ids:
        return {}

    carried: dict = {}
    for master_id, size, colour in Product.objects.filter(
        shop=shop, master_product_id__in=list(master_ids), is_active=True,
    ).order_by('created_at', 'id').values_list('master_product_id', 'size', 'color'):
        row = carried.setdefault(str(master_id), {'sizes': [], 'colours': []})
        for key, value in (('sizes', size), ('colours', colour)):
            phrase = ' '.join(str(value or '').split())
            # Ordered on purpose: two lines can fold to one bucket, only the first spelling is kept, and
            # ``Product`` has no default ordering — SQLite hands rows back in insertion order and
            # Postgres makes no such promise. A chip whose spelling changes between page loads reads to
            # a rep as one that was never marked added, so they tap it again against a shelf that holds it.
            if phrase and phrase.lower() not in {held.lower() for held in row[key]}:
                row[key].append(phrase)
    return carried


# What counts as one vertical, for every number ``catalog_coverage`` reports: the row's own link when
# it has one, its lane text otherwise. That is ``catalog_policy.row_section_key`` in SQL, and it has
# to be the one rule rather than a restatement — a desk that groups by the link while the work list
# groups by the text can call a vertical empty in one panel and show three of its rows in the next,
# and the lead has no way to tell which panel is lying.
def vertical_key(through=''):
    return Coalesce(f'{through}section__key', f'{through}niche')


def catalog_coverage() -> list:
    """Every vertical's filing numbers, from one query each, for whoever has to act on them.

    These numbers were born in ``audit_catalog_duplicates --coverage``, which was the right tool for
    the question they first answered — "may a uniqueness rule land" — asked once, by one person, at a
    terminal. The curator desk now asks them on every panel open, and both readers have to be
    handed the same figures: a report a lead trusts beside a screen that quietly disagrees is worse
    than no screen. So the counting moves here and the command keeps only what genuinely needs
    Python — the duplicate scan, the shelf-word drift, the code index's ownership.

    Two readings worth knowing before the numbers are used:

    * An empty option list is ``[]``, not ``NULL``: every row filed before variants existed stores
      one, so ``sized`` has to reject ``[]`` as well as null or the seeded catalogue reports every
      row as carrying sizes.
    * Rows are grouped by the vertical, not by their own ``section_id``. A row with no link but a
      lane text lands in that lane's figures, which is what the merchant's picker already shows them
      — the honest change is that the desk now counts rows the old per-link table left out.

    :returns: one dict per active vertical, in panel order, with ``id``, ``key``, ``name``,
        ``nameSw``, ``rows``, ``live``, ``pending``, ``tapped``, ``shops``, ``coded``, ``sized``,
        ``wordsFiled``, ``wordsUnused``, ``asksOpen``
    """
    # ``distinct`` on every count because a row with two shops' shelves arrives twice through the
    # join, and ``Count`` would report the row as tapped for both.
    rows = {stats['vertical']: stats for stats in MasterProduct.objects.annotate(
        vertical=vertical_key(),
        barcode_len=Length(Trim('barcode')),
    ).values('vertical').annotate(
        rows=Count('pk', distinct=True),
        live=Count('pk', distinct=True, filter=Q(is_active=True)),
        pending=Count('pk', distinct=True, filter=Q(review_status='pending')),
        tapped=Count('pk', distinct=True, filter=Q(shop_products__is_active=True)),
        shops=Count('shop_products__shop', distinct=True, filter=Q(shop_products__is_active=True)),
        coded=Count('pk', distinct=True, filter=Q(barcode_len__gt=0)),
        sized=Count('pk', distinct=True, filter=(
            (~Q(size_options=None) & ~Q(size_options=[]))
            | (~Q(colour_options=None) & ~Q(colour_options=[])))),
    ).order_by()}

    # ``wordsUnused`` reads the link WP4 added, not the spelling a row was typed with: a row filed
    # under an old name for a word a lead has since retitled looks like it uses that word to a text
    # scan, which is the fork the link exists to close. The command still prints the text-only rows
    # beside it, so a curator can see both readings disagree rather than being shown one as truth.
    words = {stats['section_id']: stats for stats in CatalogCategory.objects.filter(
        is_active=True,
    ).values('section_id').annotate(
        filed=Count('pk', distinct=True),
        unused=Count('pk', distinct=True, filter=Q(master_products__isnull=True)),
    ).order_by()}

    # An ask is counted as a thing to file, not as a shout: two shops carrying the same unfiled 20L are
    # one size to add, and a panel that says "4 asks" where the queue holds one line sends a curator to
    # file 20L four times. Grouped in Python because the value lives inside the edit's JSON snapshot,
    # and a JSON path aggregate is the kind of SQL that works on one of the two databases this project
    # runs. The fold is the one the shelf's own keys use, so "20L" and "lita 20" merge here exactly as
    # they merge on the shelf.
    asking = {}
    for vertical, row_id, kind, value in CatalogEdit.objects.filter(
        action='requested', status='open',
    ).annotate(vertical=vertical_key('master_product__')).values_list(
        'vertical', 'master_product_id', 'after__kind', 'after__value'):
        asking.setdefault(vertical or '', set()).add(
            (row_id, kind or 'size', variant_key_part(str(value or ''))))

    out = []
    for section in CatalogSection.objects.filter(is_active=True).order_by('sort_order', 'name'):
        stats = rows.get(section.key, {})
        listed = words.get(section.pk, {})
        out.append({
            'id': str(section.pk),
            'key': section.key, 'name': section.name, 'nameSw': section.name_sw,
            'rows': stats.get('rows', 0), 'live': stats.get('live', 0),
            'pending': stats.get('pending', 0), 'tapped': stats.get('tapped', 0),
            'shops': stats.get('shops', 0), 'coded': stats.get('coded', 0),
            'sized': stats.get('sized', 0),
            'wordsFiled': listed.get('filed', 0), 'wordsUnused': listed.get('unused', 0),
            'asksOpen': len(asking.get(section.key, ())),
        })
    return out


def catalog_asks(status='open', shop_ids=None):
    """The shops' size and colour requests, grouped into one line per thing to file.

    A line here is a question a shop already paid for by stocking something the catalogue never
    offered. Grouping is by the catalogue row, the kind and the folded value, because that is the unit
    of work: four shops carrying an unfiled 20L bucket is one size to add, and a queue listing four
    lines makes it look like four decisions. Each line still names every shop, so a lead can see four
    trades want it rather than one rep asked twice.

    The fold is ``variant_key_part`` — the one the shelf's key columns and the tap use — so the desk
    cannot offer to file "20L" twice under "lita 20" and "20 Litres".

    :param status: ``open``, ``answered``, ``refused``, or ``None`` to list every state
    :param shop_ids: ids to read the asks of, or ``None`` for every shop. The shop's own screen passes
        this rather than growing a second grouping: a merchant counting asks one way and the lead's
        desk another is how a shop is told something the lead never said.
    :returns: most-wanted first then oldest, each with ``rowId``, ``rowName``, ``sectionKey``,
        ``kind``, ``value``, ``spellings``, ``shops``, ``shopIds``, ``shopNames``, ``askIds``,
        ``askedAt``, ``status``, ``resolvedBy``, ``resolvedAt``, ``note``
    """
    wanted = CatalogEdit.objects.filter(action='requested').select_related(
        'master_product', 'master_product__section')
    if status:
        wanted = wanted.filter(status=status)
    if shop_ids is not None:
        wanted = wanted.filter(after__shop__in=[str(shop) for shop in shop_ids])

    groups = {}
    for ask in wanted.order_by('created_at'):
        payload = ask.after if isinstance(ask.after, dict) else {}
        value = str(payload.get('value') or '').strip()
        kind = str(payload.get('kind') or 'size')
        if not value:
            # An ask that never named what it wanted cannot be filed, so every unnamed request against
            # one row is the same one job — go back to the shops and ask which size. Splitting them
            # into one line per shout would also make this queue disagree with the panel's count,
            # which groups these rows the same way.
            key = f'{kind}:'
        else:
            key = f'{kind}:{variant_key_part(value)}'
        row_id = str(ask.master_product_id)
        # ``status`` belongs in the grouping key even though a caller usually filters by it already.
        # Asking is per shop, so a size one shop asked for and a lead refused can be asked again by the
        # next one: merged, the ledger would show a second request wearing the first's refusal, and the
        # shop that really was refused would read its own "no" as somebody else's.
        group = groups.setdefault((row_id, key, ask.status), {
            'rowId': row_id, 'rowName': str(ask.master_product),
            'sectionKey': ask.master_product.section.key if ask.master_product.section_id
            else ask.master_product.niche,
            'kind': kind, 'value': value, 'askIds': [], 'shopNames': [], 'shops': set(),
            'spellings': [],
            'askedAt': ask.created_at, 'status': ask.status, 'resolvedBy': ask.resolved_by,
            'resolvedAt': ask.resolved_at, 'note': ask.resolution_note,
        })
        group['askIds'].append(str(ask.pk))
        group['shops'].add(str(payload.get('shop') or ''))
        # Every spelling that folded onto this line, not only the first one: the shop's own screen has
        # to recognise the chip it is marking, and a rep who typed "lita 60" after asking "60L" has
        # both on their shelf. Matching on the served value alone would leave one unmarked, and the
        # alternative — folding again in the browser — is the second definition this table avoids.
        if value and value not in group['spellings']:
            group['spellings'].append(value)
        if payload.get('shop_name'):
            group['shopNames'].append(payload['shop_name'])

    out = []
    for group in groups.values():
        held = sorted(shop for shop in group['shops'] if shop)
        # The ids survive the count because the shop's own screen has to know which of its shops asked
        # before it repeats a lead's words to them; the lead's desk reads the count and ignores this.
        group['shopIds'] = held
        group['shops'] = len(held) or 1
        out.append(group)
    return sorted(out, key=lambda group: (-group['shops'], group['askedAt']))


def unfiled_rows() -> dict:
    """How many rows no filed vertical can hold, and how many of them are live.

    ``catalog_coverage`` answers one line per active section, so a row whose link is missing and
    whose lane text names no section appears in none of them. Dropping those rows off a desk is how
    they stay unfixed forever: nobody owns the vertical, so nobody's queue shows the row, and the
    figure a lead sees as "the catalogue is 279 rows" quietly excludes the ones that need a home.
    This is the line that makes the short total visible on the panel rather than only in a report
    nobody opens.

    :returns: ``{'rows': n, 'live': m, 'keys': [the lane texts nothing answers to]}``
    """
    held = set(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
    stats = MasterProduct.objects.annotate(vertical=vertical_key()).values('vertical').annotate(
        rows=Count('pk'), live=Count('pk', distinct=True, filter=Q(is_active=True)),
    ).order_by()
    stray = [stat for stat in stats if stat['vertical'] not in held]
    return {
        'rows': sum(stat['rows'] for stat in stray),
        'live': sum(stat['live'] for stat in stray),
        'keys': sorted(stat['vertical'] or '' for stat in stray),
    }
