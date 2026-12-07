"""Which catalogue lanes a shop sees, resolved from the section table.

The picker used to decide this in client code, which meant a new vertical needed
an app release and every unmapped vertical fell back to showing everything. These
tests pin the join to ``CatalogSection.shop_category_ids`` and pin the fallback
that keeps an unseeded vertical working until its data lands.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.models import CatalogSection
from apps.products.selectors import catalog_facets, search_master_products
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

    def test_an_unseeded_lane_falls_back_instead_of_showing_an_empty_picker(self):
        CatalogSection.objects.filter(key='fashion').update(shop_category_ids=['shoes'])
        shop, _ = shop_with_branch('Mitumba Corner')
        shop.productCategories = ['shoes']
        shop.save(update_fields=['productCategories'])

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
