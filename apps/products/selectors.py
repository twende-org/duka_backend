from django.db.models import BooleanField, Count, Exists, Min, OuterRef, QuerySet, Sum, Value
from django.db.models.functions import Coalesce

# pyrefly: ignore [missing-import]
from apps.core.search import SearchField, search_queryset
# pyrefly: ignore [missing-import]
from apps.products.models import CatalogCategory, CatalogSection, MasterProduct, Product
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
    ).values_list('master_product_id', 'size', 'color'):
        row = carried.setdefault(str(master_id), {'sizes': [], 'colours': []})
        for key, value in (('sizes', size), ('colours', colour)):
            phrase = ' '.join(str(value or '').split())
            if phrase and phrase.lower() not in {held.lower() for held in row[key]}:
                row[key].append(phrase)
    return carried
