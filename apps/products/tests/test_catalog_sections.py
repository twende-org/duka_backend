"""Catalogue sections: the shelves curators are hired to fill.

Step one of staffing the catalogue has to be invisible to merchants, so most of
this file proves exactly that — rows, filters and the picker payload behave as
they did before the sections existed, and nothing on this table is writable
through the merchant API.
"""
import io

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.models import CatalogSection, MasterProduct
from apps.products.selectors import search_master_products
from apps.products.tests.helpers import catalog, make_shop


class CatalogSectionTests(TestCase):
    def test_every_shop_vertical_has_a_section(self):
        sections = CatalogSection.objects.all()
        self.assertEqual(sections.count(), 12)
        self.assertTrue(sections.filter(key='electronics', is_active=True).exists())

    def test_sections_are_named_for_the_people_filling_them(self):
        self.assertEqual(
            CatalogSection.objects.get(key='electronics').name_sw, 'Elektroniki na Teknolojia')

    def test_each_section_names_the_shop_categories_it_serves(self):
        # A section with no ids could never match a shop.
        for section in CatalogSection.objects.all():
            self.assertTrue(section.shop_category_ids, section.key)

        electronics = CatalogSection.objects.get(key='electronics')
        self.assertIn('phones', electronics.shop_category_ids)
        grocery = CatalogSection.objects.get(key='food')
        self.assertIn('beverages', grocery.shop_category_ids)

    def test_no_shop_category_id_serves_two_sections(self):
        seen = {}
        for section in CatalogSection.objects.all():
            for category_id in section.shop_category_ids:
                self.assertNotIn(
                    category_id, seen,
                    f'{category_id} claimed by {seen.get(category_id)} and {section.key}')
                seen[category_id] = section.key


class MasterProductSectionLinkTests(TestCase):
    def test_linking_a_row_to_a_section_hides_nothing(self):
        tecno = catalog('Spark 20')
        tecno.section = CatalogSection.objects.get(key='electronics')
        tecno.save()
        self.assertIn('Spark 20', {row.name for row in search_master_products()})

    def test_the_niche_filter_still_answers_for_a_linked_row(self):
        tecno = catalog('Spark 20')
        tecno.section = CatalogSection.objects.get(key='electronics')
        tecno.save()
        self.assertIn('Spark 20', {row.name for row in search_master_products(niches=['electronics'])})

    def test_a_row_in_an_unfilled_niche_is_not_misfiled(self):
        # Only the migration links by niche; a later niche with no section stays
        # unlinked rather than landing in the electronics basket.
        rice = catalog('Rice 5kg', niche='grocery')
        rice.refresh_from_db()
        self.assertIsNone(rice.section_id)

    def test_a_section_can_be_retired_without_losing_its_rows(self):
        tecno = catalog('Spark 20')
        tecno.section = CatalogSection.objects.get(key='electronics')
        tecno.save()
        tecno.section.delete()
        tecno.refresh_from_db()
        self.assertIsNone(tecno.section_id)
        self.assertTrue(MasterProduct.objects.filter(pk=tecno.pk).exists())


    def test_the_seeder_files_rows_it_creates(self):
        # A freshly seeded database must match production, where the migration
        # linked the rows that already existed.
        call_command('seed_electronics_catalog', apply=True, stdout=io.StringIO())
        self.assertTrue(
            MasterProduct.objects.filter(section__key='electronics').exists())
        self.assertFalse(
            MasterProduct.objects.filter(niche='electronics', section__isnull=True).exists())


class CatalogSectionAccessTests(TestCase):
    def setUp(self):
        self.shop, _, self.staff = make_shop('Shop A')
        catalog('Spark 20')

    def test_merchant_api_cannot_write_a_section(self):
        client = APIClient()
        client.force_authenticate(user=self.staff)
        self.assertEqual(client.post('/api/v1/catalog-sections/').status_code, 404)

    def test_picker_rows_still_carry_every_field_the_app_reads(self):
        client = APIClient()
        client.force_authenticate(user=self.staff)
        response = client.get('/api/v1/master-products/', {'shopId': str(self.shop.id)})
        self.assertEqual(response.status_code, 200)
        row = response.data['results'][0]
        for key in ('id', 'name', 'brand', 'categoryName', 'barcode', 'imageUrl', 'requiresImei'):
            self.assertIn(key, row)
