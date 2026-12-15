"""Which catalogue lanes a shop sees, resolved from the section table.

The picker used to decide this in client code, which meant a new vertical needed
an app release and every unmapped vertical fell back to showing everything. These
tests pin the join to ``CatalogSection.shop_category_ids`` and pin what a lane that
is not filed yet answers with: nothing, and the reason why — never another trade's
rows.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.models import CatalogSection
from apps.products.selectors import catalog_facets, catalog_lanes_for_shop, search_master_products
from apps.products.tests.helpers import add_staff, catalog, shop_with_branch


def grocery_shop(name='Mama Ntilie'):
    """A shop whose wizard picks map only to the ``food`` lane."""
    shop, branch = shop_with_branch(name)
    shop.productCategories = ['beverages', 'snacks']
    shop.save(update_fields=['productCategories'])
    return shop, branch


class LaneResolutionTests(TestCase):
    def setUp(self):
        self.phone = catalog('Tecno Spark 20', niche='electronics', category='Smartphones')
        self.soda = catalog('Coca-Cola 500ml', brand='Coca-Cola', niche='food',
                            category='Beverages')

    def test_a_shop_is_scoped_by_its_own_category_picks(self):
        shop, _ = grocery_shop()
        names = {row.name for row in search_master_products(shop=shop)}
        self.assertEqual(names, {'Coca-Cola 500ml'})

    def test_a_shop_with_no_picks_sees_the_whole_catalogue(self):
        shop, _ = shop_with_branch('No Categories')
        names = {row.name for row in search_master_products(shop=shop)}
        self.assertEqual(names, {'Tecno Spark 20', 'Coca-Cola 500ml'})

    def test_a_lane_that_is_not_filed_yet_shows_an_empty_picker(self):
        CatalogSection.objects.filter(key='fashion').update(shop_category_ids=['shoes'])
        shop, _ = shop_with_branch('Mitumba Corner')
        shop.productCategories = ['shoes']
        shop.save(update_fields=['productCategories'])

        # Rescuing an empty lane used to drop the filter here, which is how a shop
        # ended up browsing another trade's whole catalogue.
        self.assertEqual(list(search_master_products(shop=shop)), [])
        facets = catalog_facets(shop=shop)
        self.assertEqual(facets['categories'], [])
        self.assertEqual(facets['rows'], 0)
        self.assertEqual([lane['key'] for lane in facets['lanes']], ['fashion'])

    def test_a_kilimo_shop_is_never_offered_the_phone_shelf(self):
        shop, _ = shop_with_branch('Kilimo Connections')
        shop.productCategories = ['crops', 'fertilizers', 'farm-tools', 'livestock']
        shop.save(update_fields=['productCategories'])

        self.assertEqual(catalog_lanes_for_shop(shop), ['agriculture'])
        self.assertEqual({row.name for row in search_master_products(shop=shop)}, set())
        words = {row['name'] for row in catalog_facets(shop=shop)['categories']}
        self.assertNotIn('Smartphones', words)

    def test_picks_the_section_table_cannot_place_still_browse_everything(self):
        # A shop whose ids match no section is a different claim from a seeded lane
        # with no rows yet: nothing here says which trade to hide.
        shop, _ = shop_with_branch('Legacy Picks')
        shop.productCategories = ['wholesale-97']
        shop.save(update_fields=['productCategories'])

        self.assertEqual(catalog_lanes_for_shop(shop), [])
        names = {row.name for row in search_master_products(shop=shop)}
        self.assertEqual(names, {'Tecno Spark 20', 'Coca-Cola 500ml'})

    def test_seeding_that_lane_scopes_the_same_shop_without_another_release(self):
        CatalogSection.objects.filter(key='fashion').update(shop_category_ids=['shoes'])
        shop, _ = shop_with_branch('Mitumba Corner')
        shop.productCategories = ['shoes']
        shop.save(update_fields=['productCategories'])

        catalog('Maharagio ukubwa 42', brand='Bata', niche='fashion', category='Viatu')

        names = {row.name for row in search_master_products(shop=shop)}
        self.assertEqual(names, {'Maharagio ukubwa 42'})

    def test_an_explicit_lane_list_beats_the_shop_s_own_picks(self):
        shop, _ = grocery_shop()
        names = {row.name for row in search_master_products(shop=shop, niches=['electronics'])}
        self.assertEqual(names, {'Tecno Spark 20'})

    def test_an_empty_explicit_list_means_no_scope_at_all(self):
        # The picker sends nothing when it has no lanes; that is browse-everything,
        # not "resolve from the shop", so the two must not be confused.
        shop, _ = grocery_shop()
        names = {row.name for row in search_master_products(shop=shop, niches=[])}
        self.assertEqual(names, {'Tecno Spark 20', 'Coca-Cola 500ml'})


class CatalogFacetsTests(TestCase):
    def setUp(self):
        self.shop, self.branch = grocery_shop('Kariakoo Grocers')
        self.owner = add_staff(self.shop, 'Mwenye', 'owner')
        for index in range(30):
            catalog(f'Majina {index}', brand='Kilimanjaro', niche='food', category='Vinywaji')
        catalog('Ukue', brand='Mama Ntilie', niche='food', category='Chakula')
        catalog('Tecno Spark 20', niche='electronics', category='Smartphones')

    def test_facets_count_the_whole_lane_not_a_page(self):
        facets = catalog_facets(shop=self.shop)
        counts = {row['name']: row['count'] for row in facets['categories']}
        self.assertEqual(counts, {'Vinywaji': 30, 'Chakula': 1})

    def test_brands_are_counted_over_the_same_slice(self):
        counts = {row['name']: row['count'] for row in catalog_facets(shop=self.shop)['brands']}
        self.assertEqual(counts['Kilimanjaro'], 30)

    def test_rows_outside_the_lane_are_never_offered_as_words(self):
        names = {row['name'] for row in catalog_facets(shop=self.shop)['categories']}
        self.assertNotIn('Smartphones', names)

    def test_facets_name_the_lanes_the_shop_was_placed_in(self):
        facets = catalog_facets(shop=self.shop)
        self.assertEqual([lane['key'] for lane in facets['lanes']], ['food'])
        self.assertEqual(facets['rows'], 31)

    def test_the_endpoint_says_why_an_empty_picker_is_empty(self):
        farm, _ = shop_with_branch('Kilimo Green')
        farm.productCategories = ['crops']
        farm.save(update_fields=['productCategories'])
        owner = add_staff(farm, 'Mkulima', 'owner')
        client = APIClient()
        client.force_authenticate(owner)

        rows = client.get('/api/v1/master-products/', {'shopId': str(farm.id)})
        self.assertEqual(rows.status_code, 200)
        self.assertEqual(rows.data['results'], [])

        facets = client.get('/api/v1/master-products/facets/', {'shopId': str(farm.id)})
        self.assertEqual(facets.data['rows'], 0)
        self.assertEqual([lane['key'] for lane in facets.data['lanes']], ['agriculture'])

    def test_the_facets_endpoint_answers_for_an_authorized_shop(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.get('/api/v1/master-products/facets/', {'shopId': str(self.shop.id)})
        self.assertEqual(response.status_code, 200)
        self.assertIn('categories', response.data)
        self.assertIn('brands', response.data)

    def test_the_facets_endpoint_refuses_another_merchants_shop(self):
        other, _ = shop_with_branch('Someone Else')
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.get('/api/v1/master-products/facets/', {'shopId': str(other.id)})
        self.assertEqual(response.status_code, 403)
