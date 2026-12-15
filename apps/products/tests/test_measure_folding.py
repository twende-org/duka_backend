"""A size spelled two ways must not become two products.

Identity is brand and name, so "Ndoo 20L" and "Ndoo lita 20" are one shelf item filed twice by
two people on the same shift. Every duplicate row is a card a merchant has to squint at and a
pair a lead has to merge by hand, which is the cost the typing team accrues silently.

The fold lives in one function on purpose: the typing form, the photo reader, the spreadsheet
importer and the audit scan all ask the same question, and a second implementation of it is how
one door starts accepting what another refuses.
"""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.catalog_fields import fold_measures, name_anchor
from apps.products.models import CatalogCategory, CatalogSection
from apps.products.services import catalog_identity, catalog_name_clash
from apps.products.tests.helpers import catalog
from apps.users.models import User


class MeasureFoldingTests(TestCase):
    def test_one_size_written_four_ways_folds_to_one_identity(self):
        for typed in ('Ndoo 20L', 'Ndoo 20 lita', 'Ndoo lita 20', 'NDOO  20 Litres'):
            with self.subTest(typed=typed):
                self.assertEqual(
                    catalog_identity('Dawid', typed), catalog_identity('dawid', 'Ndoo 20L'))

    def test_rearranging_the_words_is_not_a_new_product(self):
        self.assertEqual(
            catalog_identity('Dawid', '20L Ndoo'), catalog_identity('Dawid', 'Ndoo 20L'))

    def test_a_different_size_is_still_a_different_product(self):
        self.assertNotEqual(
            catalog_identity('Dawid', 'Ndoo 20L'), catalog_identity('Dawid', 'Ndoo 30L'))

    def test_millilitres_are_not_folded_into_litres(self):
        self.assertNotEqual(
            catalog_identity('', 'Maji 500ml'), catalog_identity('', 'Maji 5L'))

    def test_storage_sizes_fold_together_and_stay_apart(self):
        self.assertEqual(
            catalog_identity('Tecno', 'Spark 20 128GB'),
            catalog_identity('Tecno', 'Spark 20 128 gb'))
        self.assertNotEqual(
            catalog_identity('Tecno', 'Spark 20 128GB'),
            catalog_identity('Tecno', 'Spark 20 256GB'))

    def test_a_unit_outside_the_list_is_carried_exactly_as_typed(self):
        self.assertEqual(fold_measures('Chai 250 packeti'), 'chai 250 packeti')

    def test_a_bare_count_is_not_read_as_a_measure(self):
        self.assertEqual(catalog_identity('Tecno', 'Spark 20'), catalog_identity('Tecno', 'spark   20'))
        self.assertNotEqual(catalog_identity('Tecno', 'Spark 20'), catalog_identity('Tecno', 'Spark 20L'))

    def test_a_comma_and_a_full_stop_are_the_same_count(self):
        self.assertEqual(catalog_identity('', 'Maji 1,5 lita'), catalog_identity('', 'Maji 1.5L'))

    def test_the_scan_anchors_on_a_word_rather_than_on_the_size(self):
        self.assertEqual(name_anchor('Ndoo 20L'), 'ndoo')
        self.assertEqual(name_anchor('Simu 128GB'), 'simu')


class GuardAcrossSpellingsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.food = CatalogSection.objects.get(key='food')
        self.word = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.typist = User.objects.create_user(
            username='size-typist', email='size-typist@example.com', is_catalog_curator=True)
        self.typist.catalog_sections.set([self.food])

    def as_typist(self):
        client = APIClient()
        client.force_authenticate(self.typist)
        return client

    def draft(self, name):
        return {
            'name': name, 'brand': 'Dawid', 'category': str(self.word.pk),
            'barcode': '', 'imageUrl': '', 'defaultWarranty': '', 'requiresImei': False,
        }

    def test_the_guard_finds_a_row_through_another_spelling_of_its_size(self):
        catalog('Ndoo 20L', brand='Dawid', section=self.food, category=self.word.name)
        clash = catalog_name_clash('Ndoo 20 Litres', 'Dawid')
        self.assertIsNotNone(clash)
        self.assertEqual(clash.name, 'Ndoo 20L')

    def test_a_genuinely_different_size_is_not_reported_as_a_duplicate(self):
        catalog('Ndoo 20L', brand='Dawid', section=self.food, category=self.word.name)
        self.assertIsNone(catalog_name_clash('Ndoo 30L', 'Dawid'))

    def test_the_desk_is_told_a_spelling_variant_from_a_real_duplicate(self):
        catalog('Ndoo 20L', brand='Dawid', section=self.food, category=self.word.name)
        drift = self.as_typist().get(
            '/api/v1/catalog/master-products/clash/',
            {'name': 'Ndoo 20 Litres', 'brand': 'Dawid'}).data['name']
        self.assertFalse(drift['sameSpelling'])
        self.assertEqual(drift['rowName'], 'Dawid Ndoo 20L')

        identical = self.as_typist().get(
            '/api/v1/catalog/master-products/clash/',
            {'name': 'Ndoo 20L', 'brand': 'Dawid'}).data['name']
        self.assertTrue(identical['sameSpelling'])

    def test_the_filing_door_refuses_the_other_spelling_of_a_size(self):
        catalog('Ndoo 20L', brand='Dawid', section=self.food, category=self.word.name)
        response = self.as_typist().post(
            '/api/v1/catalog/master-products/', self.draft('Ndoo lita 20'), format='json')
        self.assertEqual(response.status_code, 400)

    def test_the_filing_door_still_accepts_a_size_that_is_actually_new(self):
        catalog('Ndoo 20L', brand='Dawid', section=self.food, category=self.word.name)
        response = self.as_typist().post(
            '/api/v1/catalog/master-products/', self.draft('Ndoo 30L'), format='json')
        self.assertEqual(response.status_code, 201)
