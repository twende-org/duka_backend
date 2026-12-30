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

from apps.products.admin import CatalogSectionAdmin
from apps.products.catalog_fields import defaults_for
from apps.products.models import CatalogSection, MasterProduct
from apps.products.selectors import catalog_lanes_for_shop, search_master_products
from apps.products.tests.helpers import catalog, make_shop


class CatalogSectionTests(TestCase):
    def test_every_shop_vertical_has_a_section(self):
        sections = CatalogSection.objects.all()
        self.assertEqual(sections.count(), 13)
        self.assertTrue(sections.filter(key='electronics', is_active=True).exists())
        self.assertTrue(sections.filter(key='beauty', is_active=True).exists())

    def test_sections_are_named_for_the_people_filling_them(self):
        self.assertEqual(
            CatalogSection.objects.get(key='electronics').name_sw, 'Elektroniki na Teknolojia')

    def test_the_admin_speaks_the_desk_s_name_for_a_vertical(self):
        """A curator hires against ``name``, so every staff surface has to lead with it.

        The merchant's pill reads ``name_sw``, which is why both columns stay visible — but the
        word a person clicks, groups a dropdown under and reads in a log entry is the one that
        says what belongs inside the shelf. When the admin leads with the pill instead, the same
        vertical has two names and the one they were hired for is the one that goes missing.
        """
        electronics = CatalogSection.objects.get(key='electronics')
        self.assertEqual(str(electronics), electronics.name)
        self.assertEqual(CatalogSectionAdmin.list_display[0], 'name')
        self.assertIn('name_sw', CatalogSectionAdmin.list_display)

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


class SectionLaneTests(TestCase):
    """The join between a shop's wizard picks and the vertical it is shown.

    These ids are a copy of ``PRODUCT_CATEGORIES`` in ``src/pages/BusinessSetupWizard.tsx``,
    which is what ``Shop.productCategories`` actually saves. The copy is the point: 0020 pinned
    its ids to a different list in ``src/lib/categories.ts``, and nine of the sixteen picks a shop
    can make belonged to no section. Such a shop resolved to no lanes, and no lanes means no scope,
    so it was handed every row in the catalogue. If the wizard renames an id, this test fails here
    instead of in a merchant's picker.

    ``other`` is deliberately absent: a general dealer matches no section on purpose and sees
    every vertical, which is the honest answer for a shop that sells a bit of everything.
    """

    WIZARD_PICKS = {
        'fashion': 'fashion',
        'shoes': 'fashion',
        'jewelry': 'fashion',
        'kids-clothing': 'fashion',
        'cosmetics': 'beauty',
        'electronics': 'electronics',
        'phones': 'electronics',
        'vehicles': 'vehicles',
        'food': 'food',
        'furniture': 'home',
        'construction': 'construction',
        'agriculture': 'agriculture',
        'sports': 'sports',
        'books': 'education',
        'health': 'health',
    }

    def laned(self, pick):
        shop = make_shop(f'{pick} shop')[0]
        shop.productCategories = [pick]
        shop.save()
        return catalog_lanes_for_shop(shop)

    def test_every_pick_the_wizard_saves_lights_one_vertical(self):
        for pick, expected in self.WIZARD_PICKS.items():
            self.assertEqual(self.laned(pick), [expected], pick)

    def test_beauty_stands_alone_now(self):
        beauty = CatalogSection.objects.get(key='beauty')
        fashion = CatalogSection.objects.get(key='fashion')
        self.assertEqual(beauty.name_sw, 'Urembo na Vipodozi')
        self.assertEqual(fashion.name_sw, 'Mitindo')
        self.assertEqual(fashion.name, 'Fashion, Shoes & Accessories')
        # One pick, one vertical: cosmetics left fashion rather than joining both lists.
        self.assertNotIn('cosmetics', fashion.shop_category_ids)
        self.assertEqual(
            sorted(beauty.categories.values_list('name', flat=True)),
            sorted(['Cosmetics', 'Hair Care Products', 'Perfumes', 'Beauty Tools']))

    def test_the_desk_reads_an_english_name_that_names_the_shelf(self):
        """The staff desk shows ``name``; the merchant's pill shows ``name_sw``.

        A one-word industry label is no help to whoever decides where a product belongs, so each
        vertical says what its words hold — and none of it may cost the Swahili label a shop reads.
        """
        for section in CatalogSection.objects.filter(is_active=True):
            with self.subTest(section=section.key):
                self.assertTrue(section.name)
                self.assertTrue(section.name_sw, section.key)
                self.assertNotEqual(section.name, section.name_sw, section.key)
                self.assertGreater(
                    len(section.name.split()), 1,
                    f'{section.key} is filed under a one-word industry, not a shelf')

    def test_a_moved_word_still_asks_for_something(self):
        """Splitting a vertical cannot leave its words with no questions to ask.

        The four moved words have no list of their own, so they read the vertical default —
        which is why ``beauty`` had to be written beside the section row, not after it.
        """
        for word in ('Cosmetics', 'Perfumes', 'Hair Care Products', 'Beauty Tools'):
            self.assertTrue(defaults_for('beauty', word), word)

    def test_a_row_on_a_moved_word_follows_it(self):
        beauty = CatalogSection.objects.get(key='beauty')
        word = beauty.categories.get(name='Perfumes')
        row = catalog('Zee Noir', category='Perfumes', niche='fashion')
        row.category = word
        row.save()
        row.refresh_from_db()
        self.assertEqual((row.niche, row.section_id), ('beauty', beauty.pk))
        self.assertIn('Zee Noir', {r.name for r in search_master_products(niches=['beauty'])})
        self.assertNotIn('Zee Noir', {r.name for r in search_master_products(niches=['fashion'])})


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
