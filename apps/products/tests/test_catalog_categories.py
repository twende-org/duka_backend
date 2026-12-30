"""Curators pick a category instead of typing one.

``MasterProduct.category_name`` becomes a real ``Category`` row inside every
merchant's shop the moment their staff tap an item in, so this tests the thing
that protects them: one dropdown, the same word on every row, and the lane
(``niche``) never disagreeing with the section it sits under.
"""
import io
import importlib

from django.apps import apps as global_apps
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.products.admin import MasterProductAdminForm
from apps.products.models import CatalogCategory, CatalogSection, MasterProduct
from apps.products.tests.helpers import catalog
from apps.users.models import User

# The module name starts with a digit, so it cannot be imported by statement.
seed_migration = importlib.import_module('apps.products.migrations.0022_seed_catalog_categories')


def form_for(data, instance=None):
    return MasterProductAdminForm(data, instance=instance)


class CatalogCategoryVocabularyTests(TestCase):
    def test_the_words_already_in_use_are_all_offered(self):
        # A curator must never open an existing row and find its own category
        # missing from the menu.
        call_command('seed_electronics_catalog', apply=True, stdout=io.StringIO())
        missing = [
            row.category_name for row in MasterProduct.objects.filter(section__isnull=False)
            if not CatalogCategory.objects.filter(
                section=row.section, name__iexact=row.category_name).exists()
        ]
        self.assertEqual(missing, [])

    def test_words_already_typed_on_rows_are_captured(self):
        # The production path: rows exist first, then the fill runs over them.
        vehicles = CatalogSection.objects.get(key='vehicles')
        catalog('Pirelli Scorpion', brand='Pirelli', category='Tyres',
                niche='vehicles', section=vehicles)
        catalog('Used tyre', brand='Local', category='tyres', niche='vehicles', section=vehicles)

        seed_migration.create_categories(global_apps, None)

        # One entry, spelled the way the rows mostly spell it — and the vertical's
        # own seeded words stay listed beside it.
        tyres = CatalogCategory.objects.filter(section=vehicles, name__iexact='tyres')
        self.assertEqual(list(tyres.values_list('name', flat=True)), ['Tyres'])
        self.assertTrue(CatalogCategory.objects.filter(section=vehicles, name='Cars').exists())

    def test_the_fill_can_run_twice_without_breaking(self):
        electronics = CatalogSection.objects.get(key='electronics')
        catalog('Spark 20', category='Smartphones', section=electronics)
        before = CatalogCategory.objects.count()
        seed_migration.create_categories(global_apps, None)
        self.assertEqual(CatalogCategory.objects.count(), before)

    def test_the_menu_covers_the_phones_vertical_end_to_end(self):
        electronics = CatalogSection.objects.get(key='electronics')
        names = set(electronics.categories.values_list('name', flat=True))
        self.assertIn('Smartphones', names)
        self.assertIn('Chargers & Cables', names)

    def test_every_vertical_has_a_menu_of_its_own(self):
        # A curator must be able to file a vertical without an admin inventing words at
        # runtime: every section opens with a menu, and every word carries the Swahili label
        # its pill will show.
        #
        # The floor used to be twelve per section, which was really a check that 0024 had run.
        # Beauty is a deliberate four-word vertical now, so the count that must not move is the
        # total: a word lost in a split leaves a shelf with no row able to name it.
        total = 0
        for section in CatalogSection.objects.filter(is_active=True):
            with self.subTest(section=section.key):
                words = list(section.categories.values_list('name', 'name_sw'))
                self.assertGreaterEqual(len(words), 4, section.key)
                self.assertTrue(all(name_sw for _, name_sw in words))
                total += len(words)
        self.assertEqual(total, 148)

    def test_the_grocer_s_words_are_the_grocer_s_own(self):
        food = CatalogSection.objects.get(key='food')
        names = set(food.categories.values_list('name', flat=True))
        self.assertIn('Beverages', names)
        self.assertIn('Cooking Oil', names)
        self.assertNotIn('Smartphones', names)

    def test_two_spellings_of_one_name_cannot_both_exist(self):
        electronics = CatalogSection.objects.get(key='electronics')
        CatalogCategory.objects.create(section=electronics, name='Monitors')
        with transaction.atomic(), self.assertRaises(IntegrityError):
            CatalogCategory.objects.create(section=electronics, name='monitors')

    def test_the_same_words_may_live_in_different_sections(self):
        # "Accessories" is honest for both vehicles and phones.
        electronics = CatalogSection.objects.get(key='electronics')
        vehicles = CatalogSection.objects.get(key='vehicles')
        CatalogCategory.objects.create(section=electronics, name='Accessories')
        CatalogCategory.objects.create(section=vehicles, name='Accessories')
        self.assertEqual(CatalogCategory.objects.filter(name='Accessories').count(), 2)


class CatalogAdminPageTests(TestCase):
    def setUp(self):
        curator = User.objects.create_superuser(
            username='curator', email='curator@example.com', password='curated-pw-1')
        self.client.force_login(curator)

    def test_the_sections_page_shows_the_work_list(self):
        response = self.client.get('/admin/products/catalogsection/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Elektroniki na Teknolojia')

    def test_the_words_page_lists_them_by_section(self):
        response = self.client.get('/admin/products/catalogcategory/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Smartphones')

    def test_the_item_page_offers_a_menu_not_a_text_box(self):
        response = self.client.get('/admin/products/masterproduct/add/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="catalog_category"')
        self.assertNotContains(response, '<input type="text" name="category_name"')

    def test_an_existing_row_opens_with_its_category_already_picked(self):
        # Otherwise every curator editing one of the 222 phones would have to
        # re-pick it, and would save something else by accident.
        product = catalog('Spark 20', category='Smartphones')
        product.section = CatalogSection.objects.get(key='electronics')
        product.save()
        listed = CatalogCategory.objects.get(section__key='electronics', name='Smartphones')
        response = self.client.get(f'/admin/products/masterproduct/{product.pk}/change/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<option value="{listed.pk}" selected>')


class MasterProductCategoryFormTests(TestCase):
    def setUp(self):
        self.electronics = CatalogSection.objects.get(key='electronics')
        # A name the migrations did not already seed, so these tests own it.
        self.laptops = CatalogCategory.objects.create(section=self.electronics, name='Monitors')
        self.data = {
            'name': 'HP Pavilion 15', 'brand': 'HP', 'barcode': '', 'image_url': '',
            'default_warranty': '12 months warranty', 'requires_imei': True,
            'attributes': '{}', 'is_verified': True, 'is_active': True,
            'catalog_category': str(self.laptops.pk),
        }

    def test_picking_a_category_files_the_row_completely(self):
        form = form_for(self.data)
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertEqual(product.category_name, 'Monitors')
        self.assertEqual(product.section_id, self.electronics.pk)
        self.assertEqual(product.niche, 'electronics')

    def test_nothing_can_be_saved_without_a_pick(self):
        form = form_for({**self.data, 'catalog_category': ''})
        self.assertFalse(form.is_valid())
        self.assertIn('catalog_category', form.errors)

    def test_the_typed_field_no_longer_decides_the_shelf(self):
        # The hidden text field is derived, so a crafted POST cannot mint a
        # second spelling.
        form = form_for({**self.data, 'category_name': 'monitrs', 'niche': 'vehicles'})
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertEqual(product.category_name, 'Monitors')
        self.assertEqual(product.niche, 'electronics')

    def test_a_moved_category_retires_with_its_rows(self):
        other = CatalogSection.objects.get(key='education')
        moved = CatalogCategory.objects.create(section=other, name='Monitors')
        form = form_for({**self.data, 'catalog_category': str(moved.pk)})
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertEqual(product.niche, 'education')
        self.assertEqual(product.category_name, 'Monitors')

    def test_a_row_outside_the_vocabulary_opens_without_losing_itself(self):
        # Migrations seed the words in use, but a future import may not obey;
        # editing such a row must still render, and saving must correct it.
        stray = catalog('Tecno W2', category='Forgotten Basket')
        form = MasterProductAdminForm(instance=stray)
        self.assertIn(('', '— pick a category —'), form.fields['catalog_category'].choices)
        self.assertIsNone(form.initial.get('catalog_category'))
        self.assertEqual(MasterProduct.objects.filter(pk=stray.pk).count(), 1)

    def test_the_menu_groups_words_under_the_desk_s_name_for_the_vertical(self):
        """The optgroup is a vertical's name on a staff surface, so it reads the way the desk
        reads it. The words inside stay on their pill labels — those are what a merchant sees.
        """
        form = form_for(self.data)
        group_labels = {
            label for label, options in form.fields['catalog_category'].choices
            if isinstance(options, list)
        }
        self.assertIn('Electronics & Phones', group_labels)
        # Every vertical has words now, so a food curator's section is selectable
        # on the same page a phones curator uses.
        self.assertIn('Food & Groceries', group_labels)
        self.assertNotIn('Elektroniki na Teknolojia', group_labels)

    def test_a_pill_word_carries_its_swahili_label_into_the_menu(self):
        # The dropdown shows the label people read, not the English key that lands
        # in the merchant's own Category row.
        food = CatalogSection.objects.get(key='food')
        beverages = CatalogCategory.objects.get(section=food, name='Beverages')
        self.assertEqual(beverages.name_sw, 'Vinywaji')

        form = MasterProductAdminForm({**self.data, 'catalog_category': str(beverages.pk)})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().category_name, 'Beverages')
