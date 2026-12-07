"""Every vertical ships with its shelf words, and each word carries its Swahili label.

Phase 1's promise is that the second vertical needs no code change: the picker's
pills and the curator's dropdown are read from ``CatalogCategory``, and the label a
merchant sees lives on the row (``name_sw``) rather than in a client-side table. So
these tests cover the seed itself — it must be re-runnable, must not clobber a word
a curator listed first, and must be reversible without eating the earlier fill — and
the label as it leaves the API.
"""
import importlib

from django.apps import apps as global_apps
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.admin import MasterProductAdminForm
from apps.products.models import CatalogCategory, CatalogSection
from apps.products.selectors import catalog_facets
from apps.products.tests.helpers import add_staff, catalog, shop_with_branch

# Module names start with digits, so they cannot be imported by statement.
words_migration = importlib.import_module(
    'apps.products.migrations.0024_seed_catalog_words_per_section')


def grocer_shop(name='Kariakoo Grocers'):
    shop, branch = shop_with_branch(name)
    shop.productCategories = ['beverages', 'snacks']
    shop.save(update_fields=['productCategories'])
    return shop, branch, add_staff(shop, name, 'owner')


class SeedWordsMigrationTests(TestCase):
    def test_the_fill_can_run_twice_without_breaking(self):
        before = CatalogCategory.objects.count()
        words_migration.seed_words(global_apps, None)
        self.assertEqual(CatalogCategory.objects.count(), before)
        self.assertEqual(
            CatalogCategory.objects.filter(name__iexact='beverages').count(), 1)

    def test_a_word_a_curator_listed_first_keeps_its_own_spelling(self):
        # A curator who beat the migration to it must not end up with two rows for
        # one shelf, and their wording is what merchants' shops already hold.
        food = CatalogSection.objects.get(key='food')
        listed = CatalogCategory.objects.get(section=food, name='Beverages')
        CatalogCategory.objects.filter(pk=listed.pk).update(name='beverages', name_sw='')

        words_migration.seed_words(global_apps, None)

        listed.refresh_from_db()
        self.assertEqual(
            list(CatalogCategory.objects.filter(
                section=food, name__iexact='beverages').values_list('name', flat=True)),
            ['beverages'])
        self.assertEqual(listed.name_sw, 'Vinywaji')

    def test_the_reverse_removes_only_this_migration_s_words(self):
        food = CatalogSection.objects.get(key='food')
        extra = CatalogCategory.objects.create(section=food, name='Milk', name_sw='Maziwa')

        words_migration.drop_words(global_apps, None)

        self.assertFalse(CatalogCategory.objects.filter(section=food, name='Beverages').exists())
        self.assertTrue(CatalogCategory.objects.filter(pk=extra.pk).exists())

        words_migration.seed_words(global_apps, None)
        self.assertTrue(CatalogCategory.objects.filter(section=food, name='Beverages').exists())
        self.assertEqual(CatalogCategory.objects.filter(pk=extra.pk).count(), 1)

    def test_no_two_words_in_a_section_share_one_swahili_label(self):
        # Two pills reading "Magari" is the same defect as two shelves for one thing.
        for name, pairs in words_migration.WORDS.items():
            with self.subTest(section=name):
                labels = [label for _, label in pairs]
                self.assertEqual(len(labels), len(set(labels)))


class FacetLabelTests(TestCase):
    def setUp(self):
        self.shop, self.branch, self.owner = grocer_shop()
        self.beverages = catalog('Coca-Cola 500ml', brand='Coca-Cola',
                                 niche='food', category='Beverages')
        self.unlisted = catalog('Mihoro ya plastiki', brand='Buy', niche='food',
                                category='Plastic Ware')

    def facet_words(self):
        return {row['name']: row['nameSw'] for row in catalog_facets(shop=self.shop)['categories']}

    def test_a_listed_word_comes_back_with_its_label(self):
        self.assertEqual(self.facet_words()['Beverages'], 'Vinywaji')

    def test_a_word_nobody_listed_comes_back_unlabelled(self):
        # The client then shows the stored name, so a missing label degrades the
        # pill instead of hiding a whole shelf.
        self.assertEqual(self.facet_words()['Plastic Ware'], '')

    def test_a_fallback_to_the_whole_catalogue_still_labels_every_lane(self):
        # A shop whose lane has no rows sees everything; those pills need labels too.
        CatalogSection.objects.filter(key='food').update(shop_category_ids=[])
        catalog('Spark 20', niche='electronics', category='Smartphones')
        shop, _, _ = grocer_shop('Duka Dogo')
        words = {row['name']: row['nameSw'] for row in catalog_facets(shop=shop)['categories']}
        self.assertEqual(words['Smartphones'], 'Simu Janja')
        self.assertEqual(words['Beverages'], 'Vinywaji')

    def test_the_endpoint_sends_the_label_the_pill_needs(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.get('/api/v1/master-products/facets/', {'shop_id': str(self.shop.id)})
        self.assertEqual(response.status_code, 200)
        words = {row['name']: row['nameSw'] for row in response.data['categories']}
        self.assertEqual(words['Beverages'], 'Vinywaji')


class CuratorWordLabelTests(TestCase):
    def test_a_word_shows_both_the_label_and_the_key_it_files(self):
        food = CatalogSection.objects.get(key='food')
        beverages = CatalogCategory.objects.get(section=food, name='Beverages')
        self.assertEqual(beverages.label(), 'Vinywaji (Beverages)')

    def test_an_unlabelled_word_shows_just_its_name(self):
        food = CatalogSection.objects.get(key='food')
        stray = CatalogCategory.objects.create(section=food, name='Mitindo')
        self.assertEqual(stray.label(), 'Mitindo')

    def test_the_admin_menu_offers_the_label_and_still_files_the_key(self):
        electronics = CatalogSection.objects.get(key='electronics')
        smartphones = CatalogCategory.objects.get(section=electronics, name='Smartphones')
        form = MasterProductAdminForm({
            'name': 'Tecno Spark 20', 'brand': 'Tecno', 'barcode': '', 'image_url': '',
            'default_warranty': '', 'requires_imei': True, 'attributes': '{}',
            'is_verified': True, 'is_active': True,
            'catalog_category': str(smartphones.pk),
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().category_name, 'Smartphones')
        options = {
            value: label
            for _, group in form.fields['catalog_category'].choices
            if isinstance(group, list)
            for value, label in group
        }
        self.assertEqual(options[str(smartphones.pk)], 'Simu Janja (Smartphones)')


class LegacyIdLookupOnCatalogueTablesTests(TestCase):
    """A table with no Firestore column must answer "no such row", not crash.

    ``resolve_legacy_pk`` is only reached with a non-UUID value, so the gap stayed
    hidden until a catalogue route took an id from a URL: those tables were created
    after the Firestore import and carry no ``legacy_id`` at all, and Django's
    ``FieldDoesNotExist`` is not the ``FieldError`` the guard was catching.
    """

    def test_a_table_without_firestore_ids_reports_no_column(self):
        from apps.core.legacy import has_legacy_id

        self.assertFalse(has_legacy_id(CatalogCategory))

    def test_a_non_uuid_word_reference_resolves_to_nothing(self):
        from apps.core.legacy import resolve_legacy_pk

        food = CatalogSection.objects.get(key='food')
        CatalogCategory.objects.create(section=food, name='Coconut Slabs')
        self.assertIsNone(resolve_legacy_pk(CatalogCategory, 'not-a-word'))

    def test_a_real_uuid_still_round_trips(self):
        from apps.core.legacy import resolve_legacy_pk

        food = CatalogSection.objects.get(key='food')
        word = CatalogCategory.objects.create(section=food, name='Coconut Slabs')
        self.assertEqual(resolve_legacy_pk(CatalogCategory, str(word.pk)), str(word.pk))
