from django.db.models import BooleanField, Count, Exists, Min, OuterRef, Prefetch, Q, QuerySet, Sum, Value
from django.db.models.functions import Coalesce, Length, Trim
from django.db.models.query import prefetch_related_objects

# pyrefly: ignore [missing-import]
from apps.core.search import SearchField, search_queryset
# pyrefly: ignore [missing-import]
from apps.products.catalog_fields import ask_fold, clean_variant_options, fitment_key, variant_key_part
# pyrefly: ignore [missing-import]
from apps.products.models import (
    CatalogCategory, CatalogEdit, CatalogSection, FitmentTarget, MasterProduct,
    MasterProductCompatibility, Product,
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
                           shop: Shop = None, fits: FitmentTarget = None):
    """Cross-shop storefront search over approved shops' directory products.

    Shares every gate with ``get_public_products`` (the shop is platform-approved
    and the product is published to the directory), so search can never surface a
    row the storefront itself would hide. Meaningful queries come back as a
    ranked list; an empty query falls through to browse order (newest first).

    ``fits`` narrows that to the shelves the catalogue filed against one vehicle or
    device, the whole branch beneath it included. It is a filter on the row's own
    ``master_product`` link, so a shop's price and stock still come from its own
    inventory rows and nothing about another shop is read. Claims only, no review
    gate: a customer's "for a Boxer" must not empty a shop's shelf because a lead
    has not audited the catalogue row behind it.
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
    if fits is not None:
        products = products.filter(
            master_product_id__in=fitment_claimed_master_ids(fits))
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


#: How many fitment branches the picker's rail offers. A merchant picks a fit by reading it, and the
#: makes with the most filed parts are the ones worth a tap; the rest are reachable by search.
FITMENT_FACET_LIMIT = 12


def catalog_facets(*, shop: Shop = None, niche: str = None, niches: list = None):
    """Category, brand and fitment counts for the slice a picker is about to browse.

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
    # The fits a merchant can actually filter by, counted the way their filter answers: a rail offering
    # "Bajaj" that returns nothing is worse than no rail, and a rail showing the rows filed at that level
    # alone is a number its own tap contradicts. Counted over the lane like the other two rails, so it
    # does not shrink as the merchant scrolls.
    fit_rails = _fitment_rails(products.filter(review_status='approved').values('pk'))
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
        'fits': fit_rails,
        'lanes': lanes,
        'rows': products.count(),
    }


def _fitment_rails(approved_ids) -> list:
    """The branches a ``fits`` filter can answer with, each counted with everything filed beneath it.

    The number on a rail has to be the number its filter returns. A ``fits`` filter returns the branch
    plus its subtree, because a fit is filed at the level the box states and a merchant asks with the
    word on their gate — so a count taken straight off the claim rows would print "Bajaj 3" over the
    forty rows tapping it shows, and a rep would read the rail as the lane being broken.

    Rolled up the parent chain in Python: the table is a platform vocabulary of a few hundred rows, the
    SQL spelling of that walk differs between the SQLite file the desk runs on and the Postgres the CI
    job rehearses, and this is a read a merchant makes every time they open the picker.
    """
    direct = {
        row['fitment_target_id']: row['count']
        for row in MasterProductCompatibility.objects.filter(
            master_product_id__in=approved_ids, fitment_target__is_active=True,
        ).values('fitment_target_id').annotate(count=Count('master_product', distinct=True))
    }
    if not direct:
        return []

    # One read of the live tree is enough to roll every count upward: each target's parent, in filing
    # order for the tie-break. A claim on a branch whose parent was switched off stops there, because a
    # dead make is not something to offer a merchant a tap on.
    nodes = {
        row['pk']: row for row in FitmentTarget.objects.filter(is_active=True).values(
            'pk', 'parent_id', 'sort_order', 'name')
    }
    totals = {pk: 0 for pk in nodes}
    for target_id, count in direct.items():
        walked = set()
        node = target_id
        while node in totals and node not in walked:
            totals[node] += count
            walked.add(node)
            node = nodes[node]['parent_id']

    ranked = sorted(
        (pk for pk, count in totals.items() if count),
        key=lambda pk: (-totals[pk], nodes[pk]['sort_order'], nodes[pk]['name']),
    )[:FITMENT_FACET_LIMIT]
    carries = {
        target.pk: target
        for target in FitmentTarget.objects.filter(pk__in=ranked).select_related(
            'parent__parent__parent')
    }
    return [{**fitment_payload(carries[pk]), 'count': totals[pk]} for pk in ranked if pk in carries]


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


def variant_line_id(product) -> str | None:
    """The catalogue variant this shelf line is, as a ``MasterProductVariant`` id — or nothing.

    A merchant's row names its size and its colour in two columns; the variant table holds one dimension
    per row. So a shelf stocked "30L, red" answers with the 30L row — the one carrying its own barcode and
    the chip a rep taps first. The colour only decides the answer when the row named no size, which is how
    a fabric shop's shelf still points at something.

    ``None`` is the common case rather than a failure: a product a merchant typed themselves has no
    catalogue link, and a bucket the catalogue never filed has no row to be. Both stay the shelf they
    were, and the screen simply has nothing to badge.

    Reads the prefetched list when a caller supplied one under ``catalog_variants`` — a products page then
    costs one query for the whole page — and falls back to the row's own read otherwise.
    """
    master = getattr(product, 'master_product', None)
    if master is None:
        return None
    rows = getattr(master, 'catalog_variants', None)
    if rows is None:
        rows = list(master.variants.filter(is_active=True))
    for key in (product.size_key or variant_key_part(product.size or ''),
                product.colour_key or variant_key_part(product.color or '')):
        if not key:
            continue
        hit = next((row for row in rows if row.value_key == key), None)
        if hit is not None:
            return str(hit.pk)
    return None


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
                           fits: FitmentTarget = None,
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

    ``fits`` narrows the answer to the rows that fit that branch of the fitment tree or anything filed
    under it, which is the whole reason the tree exists: a rep stocking parts for a customer's bike
    searches by the bike on their gate, and a row named ``Brake Shoe`` says nothing about it.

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
    if fits is not None:
        products = products.filter(pk__in=fitting_master_ids(fits))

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
    # runs. It counts on the same stored key the queue groups on, so the number above the table and the
    # lines below it are one rule — a maker asked twice under two word orders is one job here too.
    asking = {}
    for vertical, row_id, kind, value, stored in CatalogEdit.objects.filter(
        action='requested', status='open',
    ).annotate(vertical=vertical_key('master_product__')).values_list(
        'vertical', 'master_product_id', 'after__kind', 'after__value', 'after__key'):
        kind = kind or 'size'
        value = str(value or '')
        asking.setdefault(vertical or '', set()).add(
            (row_id, kind, stored or ask_fold(kind, value)))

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
    """The shops' and typists' requests for a word the catalogue lacks, grouped into one line per job.

    A line here is a question a shop already paid for by stocking something the catalogue never
    offered. Grouping is by the catalogue row, the kind and the folded value, because that is the unit
    of work: four shops carrying an unfiled 20L bucket is one size to add, and a queue listing four
    lines makes it look like four decisions. Each line still names every shop, so a lead can see four
    trades want it rather than one rep asked twice.

    The grouping reads the ``key`` the writer folded and stored rather than folding the typed value
    again here: a size is folded by the shelf's rule and a maker or a model by the vocabulary's, and a
    desk that re-picked the rule by hand is a second definition of "one request" that can drift from
    the dedupe — which would show one job as two lines. Asks written before the key was stored fall
    back to :func:`ask_fold`.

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
            # The stored key first, so the desk groups exactly what the writer deduped; the fold is
            # only for the asks written before a key was kept.
            key = f'{kind}:{payload.get("key") or ask_fold(kind, value)}'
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


#: How far below a target the fitment read walks. The trees are three levels today — make, model,
#: engine — and one more leaves room for a year or a trim without inviting an unbounded walk.
FITMENT_TREE_DEPTH = 4


def fitment_subtree_ids(roots, depth: int = FITMENT_TREE_DEPTH) -> list:
    """Every live target at or below these rows, walked a level at a time.

    Walked in Python rather than with a recursive common table expression: the CI job rehearses Postgres
    while the desk runs on a SQLite file, and the two spell recursion differently. A tree this shallow
    costs a few indexed queries and answers the same on both.

    The ``held`` set is what stops a mistyped parent chain (a row made its own grandparent) from looping
    forever on a surface a merchant can reach; the depth cap is what stops it being slow.
    """
    held = set(roots)
    frontier = list(held)
    for _ in range(max(depth - 1, 0)):
        frontier = [
            pk for pk in FitmentTarget.objects.filter(
                parent_id__in=frontier, is_active=True).values_list('pk', flat=True)
            if pk not in held
        ]
        held.update(frontier)
        if not frontier:
            break
    return list(held)


def fitment_descendants(target, depth: int = FITMENT_TREE_DEPTH) -> list:
    """This target and every live target filed under it."""
    return fitment_subtree_ids([target.pk], depth=depth)


def fitment_claimed_master_ids(target):
    """Every catalogue row filed against this target or anything under it, as an id subquery.

    The claim alone, with no judgement about the row: the merchant's own shelf read must not hide a
    product they are standing next to because a lead has not audited the catalogue row it came from.
    Each door keeps its own gates on the outside of this filter.
    """
    if target is None or not getattr(target, 'pk', None) or not target.is_active:
        return MasterProduct.objects.none().values('pk')
    return MasterProductCompatibility.objects.filter(
        fitment_target_id__in=fitment_descendants(target),
    ).values('master_product_id').distinct()


def fitting_master_ids(target):
    """The ids :func:`products_fitting` would return, shaped for another table's ``__in``.

    A shop's shelf line and a storefront row are ``Product`` rows, so they cannot filter on a
    ``MasterProduct`` queryset's own joins: a nested ``fitments__`` path there multiplies a product once
    per fit, and the ``distinct`` that fixes it collides with the annotations the same read carries. An
    id subquery narrows the outer queryset and changes its shape not at all.
    """
    claimed = fitment_claimed_master_ids(target)
    return MasterProduct.objects.filter(
        pk__in=claimed, is_active=True, review_status='approved',
    ).values('pk')


def products_fitting(target):
    """The catalogue rows that fit this target, or anything filed beneath it.

    The question the tables could never ask before: a shop owner searches by the bike on their gate,
    not by the code a typist knew, so a brake shoe filed against ``Boxer`` has to answer for
    ``Bajaj`` too. The whole subtree is read rather than the direct children, because a fit is filed
    at the level the box states — a gasket kit against an engine, a cable against a model.

    Two gates, both the picker's own: ``is_active`` (a row switched off is on nobody's shelf) and
    ``review_status='approved'`` (a filing no lead has passed is not a promise a merchant can make
    about a customer's vehicle). A fit nobody has confirmed yet is still returned on purpose —
    ``is_verified`` records that a lead checked the pair, and an answer that waited on it would read
    as an empty catalogue the week this opens.

    An inactive target answers with nothing, which is the switch-off a curator expects the day a make
    turns out to be another make's spelling.
    """
    return (
        MasterProduct.objects.filter(pk__in=fitting_master_ids(target))
        .select_related('category', 'section')
        .order_by('brand', 'name')
    )


#: How many fitment branches one typed word is allowed to answer through. A word that matches a dozen
#: targets ("GL", "200") is a curator's ambiguity, not a merchant's question, and a search that walked
#: all twelve would rank a wall of unrelated parts above the branch they meant.
FITMENT_WORD_LIMIT = 8


def fitment_targets_named(word: str) -> list:
    """Ids of the live targets this word names — the whole folded spelling before a partial one.

    ``Hiace`` has to answer for the branch filed ``Hiace``, not be dragged through every target whose
    name merely contains it, so the exact fold is tried first and a substring read only finds nothing.

    A word with no letters in it names nothing on purpose. A till searching ``6181...``, a shelf code or
    a price is the read that must not change shape, and ``icontains`` would happily match every branch
    whose name carries those digits — "Galaxy A15" for a search of ``5``. A vehicle is spelled with
    letters; a code is not.
    """
    typed = ' '.join((word or '').split())
    if not typed or not any(char.isalpha() for char in typed):
        return []
    key = fitment_key(typed)
    exact = list(FitmentTarget.objects.filter(
        name_key=key, is_active=True).values_list('pk', flat=True))
    if exact:
        return exact
    return list(FitmentTarget.objects.filter(
        Q(name__icontains=typed) | Q(name_key__icontains=key), is_active=True,
    ).values_list('pk', flat=True)[:FITMENT_WORD_LIMIT])


def masters_fitting_word(word: str):
    """Catalogue rows whose filed fits answer to this word, or ``None`` when the word names nothing.

    ``None`` rather than an empty set is the whole point: a till scanning a barcode must not gain an
    eighth filter arm, so the caller adds none and the read costs exactly what it cost before, plus one
    indexed lookup on a table of a few hundred vocabulary rows.
    """
    roots = fitment_targets_named(word)
    if not roots:
        return None
    return MasterProductCompatibility.objects.filter(
        fitment_target_id__in=fitment_subtree_ids(roots),
    ).values('master_product_id').distinct()


def fitment_nodes(target) -> list:
    """This target and the ancestors above it, leaf first, cut at :data:`FITMENT_TREE_DEPTH`.

    One traversal for the label and the depth check so the two cannot disagree about how deep a
    branch runs. The cap is not just tidiness: every caller loads exactly that many parents with a
    join, so reading one further up the chain would be a query per row — and a tree filed deeper than
    the ceiling through the admin loses its root from the label rather than hanging the page.
    """
    nodes = [target]
    for _ in range(FITMENT_TREE_DEPTH - 1):
        parent = nodes[-1].parent
        if parent is None:
            break
        nodes.append(parent)
    return nodes


def fitment_depth(target) -> int:
    """How deep this target sits: a make is 1, its model 2, that model's engine 3."""
    return len(fitment_nodes(target))


def fitment_path(target, sep: str = ' > ') -> str:
    """Root first, so a branch of the tree reads as one name: ``Bajaj > Boxer > Boxer BM 150``.

    A bare ``GL`` is not an answer. Toyota filed it and Mercedes filed it, and a picker showing both
    as ``GL`` asks a merchant to guess which vehicle the brake shoe is for — the mistake the tree
    exists to remove, restated one screen later. So the ancestry travels with the label, and the
    search surface can say "what fits a Hiace" without a client rebuilding the tree to draw it.
    """
    return sep.join(node.name for node in reversed(fitment_nodes(target)))


def fitment_payload(target) -> dict:
    """One fitment target as a picker needs it: its own name, who it hangs under, the whole path.

    ``parent_id`` is the id, not the name, because the desk walks the tree one tap at a time — it
    asks for the children of whatever the curator just opened — while ``full_path`` is what it draws.
    """
    return {
        'id': str(target.pk),
        'name': target.name,
        'target_type': target.target_type,
        'parent_id': str(target.parent_id) if target.parent_id else None,
        'full_path': fitment_path(target),
    }


def product_fit_payload(fit) -> dict:
    """One product's claim on a target: the target, its branch, and what the claim itself says.

    Built here rather than in each serializer so the merchant picker and the curation desk cannot
    drift apart on what a fit looks like — the two surfaces are meant to show the same fact, and a
    lead who confirms a fit in one place expects it to have moved in the other.
    """
    return {
        **fitment_payload(fit.fitment_target),
        'fit_note': fit.fit_note,
        'is_verified': fit.is_verified,
    }


def maker_summary(brand) -> dict:
    """The maker a row folds onto, small enough to sit inside a product payload.

    ``brand_type`` travels with it because it is the part a merchant may repeat to a customer: the
    same "Bosch" on a box is a different promise depending on whether the row says genuine or copy.
    """
    return {'id': str(brand.pk), 'name': brand.name, 'brand_type': brand.brand_type}


def _fitment_claims(**filters):
    """The claim rows a page of fits is rendered from, in the order a picker draws them.

    One definition because two surfaces read the same fact: the desk shows a catalogue row's fits and a
    shop's till shows the fits of the row its shelf came from. Built fresh per call — a ``Prefetch``
    carries its queryset, and one object reused across two queries in a request is a bug waiting for
    nested prefetching.
    """
    return (
        MasterProductCompatibility.objects
        .select_related('fitment_target__parent__parent__parent')
        .order_by('fitment_target__sort_order', 'fitment_target__name')
        .filter(**filters)
    )


def _fitments_prefetch():
    """The join that lets a page of catalogue rows render their fits without asking again.

    Deep enough to reach the root of a :data:`FITMENT_TREE_DEPTH`-deep tree, and ordered by the
    target rather than by the date the claim was filed, because the desk reads the list as "what does
    this fit", not as a log.
    """
    return Prefetch('fitments', queryset=_fitment_claims())


def shop_fits_prefetch():
    """The same join reaching a page of *shop* rows, which hang one step further away.

    ``Product`` has no fits of its own — a fit is a catalogue claim — so the till's read goes through
    the row the shelf was tapped in from. Without it a till showing 240 products asks 240 questions.
    Cached under its own name rather than over ``fitments`` so a row served to both serializers at once
    still answers the catalogue desk's own read.
    """
    return Prefetch('master_product__fitments', queryset=_fitment_claims(),
                    to_attr='catalog_fit_claims')


def product_fit_lines(product) -> list:
    """The fits of the catalogue row this shop's shelf came from, in the picker's own shape.

    Read-only and derived: a merchant cannot file a fit, and the words have to travel with the product
    for "what have I got for a Boxer" to answer from the list the till already fetched, instead of
    costing a round trip per keystroke. A product the shop typed itself has no master row and therefore
    no fits.
    """
    master = getattr(product, 'master_product', None)
    if master is None:
        return []
    claims = getattr(master, 'catalog_fit_claims', None)
    if claims is None:
        # Not prefetched — a detail read, or a caller that forgot. One query for the one row.
        claims = list(_fitment_claims(master_product=master))
    return [product_fit_payload(fit) for fit in claims]


def with_catalog_refs(queryset):
    """A ``MasterProduct`` queryset that arrives carrying each row's maker and its fits."""
    return queryset.select_related('brand_ref').prefetch_related(_fitments_prefetch())


def prefetch_catalog_refs(rows) -> list:
    """Attach a page of catalogue rows' maker and fits, in two queries instead of two per row.

    Both serializers render ``brandRef`` and ``fitments``, and the picker is the busiest read in the
    app: 24 rows resolved one at a time is 48 round trips for columns a shop looks at once. This
    works on a plain list rather than only a queryset because a ranked search returns instances the
    view has already fetched, and the page has to be cheap whichever way it arrived.
    """
    rows = list(rows)
    if rows:
        prefetch_related_objects(rows, 'brand_ref', _fitments_prefetch())
    return rows
