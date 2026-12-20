"""The spreadsheet door into the catalogue — what a sheet may and may not do.

A typist will paste two hundred rows here from a price list, so the tests are
written as the failures that sheet actually produces: a shelf word nobody listed,
the same product twice, a barcode one character off, one vertical typed into
another's, and a run that outruns the daily cap.

The one that matters most is the quietest: after any import, the count of
``CatalogCategory`` rows must be unchanged. A sheet that could add a word would
create a shelf inside every shop that taps one of its rows in.
"""
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.products.models import CatalogCategory, CatalogEdit, CatalogSection, MasterProduct
from apps.products.tests.helpers import catalog
from apps.users.models import User

HEADER = 'name,brand,category,section,barcode,image_url,warranty,requires_imei'


def person(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def curator(username, *sections, lead=False):
    user = person(username, is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


class SheetCommandTests(TestCase):
    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.electronics = CatalogSection.objects.get(key='electronics')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.sugar = CatalogCategory.objects.get(section=self.food, name='Sugar & Salt')
        self.typist = curator('sheet-typist', 'food')
        self.lead = curator('sheet-lead', 'food', 'electronics', lead=True)
        self.tmp = TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def sheet(self, *lines):
        path = Path(self.tmp.name) / 'grocery.csv'
        path.write_text('\r\n'.join([HEADER, *lines]) + '\r\n', encoding='utf-8')
        return str(path)

    def run_command(self, path, **kwargs):
        out = StringIO()
        kwargs.setdefault('as_user', 'sheet-typist@example.com')
        code = None
        try:
            call_command('import_catalog', path, stdout=out, **kwargs)
        except CommandError as error:
            code = str(error)
        return out.getvalue(), code

    def rows(self):
        return list(MasterProduct.objects.order_by('name'))


class DryRunTests(SheetCommandTests):
    def test_a_check_writes_nothing_and_says_so(self):
        report, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,'))
        self.assertIn('1 to file, 0 refused', report)
        self.assertIn('Dry run', report)
        self.assertEqual(self.rows(), [])

    def test_a_sheet_cannot_add_a_shelf_word(self):
        before = CatalogCategory.objects.count()
        report, _ = self.run_command(self.sheet('Bobs 1kg,Bobs,Mbehemshukuu,food,,'))
        self.assertIn('not a listed word', report)
        self.assertEqual(CatalogCategory.objects.count(), before)
        self.assertEqual(self.rows(), [])

    def test_a_word_two_verticals_list_needs_the_section_column(self):
        CatalogCategory.objects.create(section=self.electronics, name='Cooking Oil', name_sw='Mafuta')
        report, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,,,,'))
        self.assertIn('more than one vertical', report)

        filed, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,,,,'), section='food')
        self.assertIn('1 to file, 0 refused', filed)

    def test_a_typist_cannot_file_into_another_vertical(self):
        report, _ = self.run_command(
            self.sheet('Tecno Spark 20,Tecno,Smartphones,electronics,,'),
            as_user='sheet-typist@example.com')
        self.assertIn('not one of this account', report)

    def test_a_row_already_in_the_catalogue_is_refused_not_duplicated(self):
        catalog('Sunco Cooking Oil 5L', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food)
        report, _ = self.run_command(self.sheet('sunco  cooking  oil 5l,Sunco,Cooking Oil,food,,'))
        self.assertIn('already in the catalogue', report)
        self.assertEqual(len(self.rows()), 1)

    def test_a_row_that_lists_sizes_refuses_a_sheet_row_wearing_another_one(self):
        curator('shoe-typist', 'fashion')
        catalog('Bata ya Kamba', brand='Kamba', niche='fashion', category='Shoes',
                section=CatalogSection.objects.get(key='fashion'),
                size_options=[{'value': 'UK42', 'barcode': ''}, {'value': 'UK43', 'barcode': ''}])
        report, _ = self.run_command(
            self.sheet('Bata ya Kamba UK44,Kamba,Shoes,fashion,,'),
            as_user='shoe-typist@example.com')
        # Two hundred rows pasted from a price list: a refusal that only says
        # "already filed" sends the typist back tomorrow with the same sheet, so the
        # row's own size list has to come back in the answer.
        self.assertIn('It comes in UK42, UK43', report)
        self.assertIn('"UK44"', report)
        self.assertIn('Saizi / Rangi', report)
        self.assertEqual(MasterProduct.objects.count(), 1)

    def test_the_same_product_twice_in_one_sheet_is_caught(self):
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,',
            'Bobs 1kg,Bobs,Sugar & Salt,food,,,',
            'Sunco 5L,Sunco,Cooking Oil,food,,,',
        ))
        self.assertIn('the same product as row 2 of this sheet', report)
        self.assertIn('2 to file, 1 refused', report)

    def test_two_spellings_of_one_row_in_a_sheet_are_the_same_row(self):
        # A price list pasted twice, once as the typist heard it and once as the box says it.
        # The check is the catalogue's own identity folding, not lowercased text, because the
        # table now refuses two rows for one product and a sheet that sneaks past this check
        # would abort the import halfway through with the first half already filed.
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,',
            '  SUNCO   5 litres , sunco ,Cooking Oil,food,,,',
        ))
        self.assertIn('the same product as row 2 of this sheet', report)
        self.assertIn('1 to file, 1 refused', report)

    def test_a_mistyped_barcode_is_refused_before_it_reaches_a_till(self):
        # 6001234567894 fails the EAN guard digit for that prefix; ...899 passes it.
        report, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,6001234567894,,'))
        self.assertIn('check digit', report)

        other, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,6001234567899,,'))
        self.assertIn('0 refused', other)

    def test_a_shop_s_own_sku_is_not_rejected_as_a_bad_ean(self):
        report, _ = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,SNK-05,,'))
        self.assertIn('0 refused', report)


class ApplyTests(SheetCommandTests):
    def test_filing_a_sheet_attributes_every_row_and_keeps_it_off_the_shelf(self):
        report, _ = self.run_command(
            self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,https://x/oil.jpg,1 year,',
                       'Bobs 1kg,Bobs,Sugar & Salt,food,6001234567899,,,imei'),
            apply=True)
        self.assertIn('filed 2 row(s)', report)
        rows = self.rows()
        self.assertEqual([row.review_status for row in rows], ['pending', 'pending'])
        self.assertFalse(any(row.is_active for row in rows))
        self.assertEqual({row.submitted_by for row in rows}, {str(self.typist.pk)})

        edits = CatalogEdit.objects.filter(editor=str(self.typist.pk))
        self.assertEqual([e.action for e in edits], ['created', 'created'])

        by_name = {row.name: row for row in rows}
        self.assertEqual(by_name['Sunco 5L'].category_name, 'Cooking Oil')
        self.assertEqual(by_name['Sunco 5L'].section_id, self.food.pk)
        self.assertEqual(by_name['Sunco 5L'].image_url, 'https://x/oil.jpg')
        self.assertEqual(by_name['Sunco 5L'].default_warranty, '1 year')
        self.assertTrue(by_name['Bobs 1kg'].requires_imei)

    def test_a_lead_named_on_the_run_publishes_and_both_names_stay_on_the_row(self):
        report, _ = self.run_command(
            self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,'),
            apply=True, publish_by='sheet-lead@example.com')
        self.assertIn('filed 1 row(s), published 1', report)
        row = self.rows()[0]
        self.assertTrue(row.is_active)
        self.assertEqual(row.review_status, 'approved')
        self.assertEqual(row.submitted_by_email, 'sheet-typist@example.com')
        self.assertEqual(row.published_by_email, 'sheet-lead@example.com')
        self.assertEqual(list(row.edits.order_by('action').values_list('action', flat=True)),
                         ['created', 'published'])

    def test_one_account_cannot_file_and_publish_its_own_sheet(self):
        # A lead may do both jobs, so this is the case where the rule is tested
        # rather than short-circuited by the curator not being allowed to publish.
        _, error = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,'),
                                    as_user='sheet-lead@example.com',
                                    publish_by='sheet-lead@example.com', apply=True)
        self.assertIn('cannot file and publish', error)
        self.assertEqual(self.rows(), [])

    def test_an_account_that_is_not_a_curator_cannot_be_named(self):
        outsider = person('shopkeeper')
        _, error = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,'),
                                    apply=True, as_user=outsider.username)
        self.assertIn('not a catalogue curator', error)

    def test_the_daily_cap_leaves_the_rest_of_the_sheet_for_tomorrow(self):
        seed = catalog('Seed row', niche='food', category='Cooking Oil', section=self.food)
        CatalogEdit.objects.bulk_create([
            CatalogEdit(master_product=seed, editor=str(self.typist.pk), action='created',
                        before={}, after={})
            for _ in range(149)
        ])
        report, _ = self.run_command(
            self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,',
                       'Bobs 1kg,Bobs,Sugar & Salt,food,,,'),
            apply=True)
        self.assertIn('filed 1 row(s)', report)
        self.assertIn('1 skipped once the daily cap', report)
        self.assertEqual([row.name for row in self.rows()], ['Seed row', 'Sunco 5L'])

    def test_rerunning_a_capped_sheet_files_the_rest_without_doubling(self):
        seed = catalog('Seed row', niche='food', category='Cooking Oil', section=self.food)
        CatalogEdit.objects.bulk_create([
            CatalogEdit(master_product=seed, editor=str(self.typist.pk), action='created',
                        before={}, after={})
            for _ in range(149)
        ])
        lines = ('Sunco 5L,Sunco,Cooking Oil,food,,,', 'Bobs 1kg,Bobs,Sugar & Salt,food,,,')
        self.run_command(self.sheet(*lines), apply=True)
        # The cap lifted (a new day, or a lead running it), so the sheet goes again:
        # the row already filed must be refused as a duplicate, not written twice.
        CatalogEdit.objects.filter(editor=str(self.typist.pk)).delete()
        report, _ = self.run_command(self.sheet(*lines), apply=True)
        self.assertIn('1 to file, 1 refused', report)
        self.assertEqual(MasterProduct.objects.filter(name='Sunco 5L').count(), 1)

    def test_good_rows_survive_a_sheet_full_of_typos(self):
        report, _ = self.run_command(
            self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,',
                       ',,Sugar & Salt,food,,,',
                       'Bobs 1kg,Bobs,Viungo,food,,,'),
            apply=True)
        self.assertIn('filed 1 row(s)', report)
        self.assertIn('2 refused', report)
        self.assertEqual([row.name for row in self.rows()], ['Sunco 5L'])


class SheetFormatTests(SheetCommandTests):
    def test_a_google_export_with_a_byte_order_mark_still_reads(self):
        path = Path(self.tmp.name) / 'bom.csv'
        path.write_text('﻿' + HEADER + '\r\nSunco 5L,Sunco,Cooking Oil,food,,,\r\n', encoding='utf-8')
        report, _ = self.run_command(str(path))
        self.assertIn('0 refused', report)

    def test_headers_are_read_whatever_case_the_sheet_used(self):
        path = Path(self.tmp.name) / 'case.csv'
        path.write_text('Name,Brand,Category,Section\r\nSunco 5L,Sunco,Cooking Oil,food\r\n',
                        encoding='utf-8')
        report, _ = self.run_command(str(path))
        self.assertIn('1 to file, 0 refused', report)

    def test_a_sheet_without_the_name_column_is_not_guessed_at(self):
        path = Path(self.tmp.name) / 'bad.csv'
        path.write_text('product,brand\r\nSunco 5L,Sunco\r\n', encoding='utf-8')
        _, error = self.run_command(str(path))
        self.assertIn('needs a column called name', error)

    def test_a_stray_column_is_reported_not_silently_dropped(self):
        path = Path(self.tmp.name) / 'extra.csv'
        path.write_text(HEADER + ',defult_warranty\r\nSunco 5L,Sunco,Cooking Oil,food,,,,1 year\r\n',
                        encoding='utf-8')
        report, _ = self.run_command(str(path))
        self.assertIn('Ignoring column(s)', report)
        self.assertIn('defult_warranty', report)


class WordsListingTests(SheetCommandTests):
    """The sheet is written before anyone has a terminal, so the list has to print."""

    def test_the_readme_s_example_sheet_imports_cleanly(self):
        # The instructions and the importer are one document: if a column or a word
        # in the README stops being accepted, this fails instead of a typist finding out.
        readme = Path(__file__).resolve().parents[3] / 'docs' / 'catalog-sheets' / 'README.md'
        block = readme.read_text(encoding='utf-8').split('```csv', 1)[1].split('```', 1)[0]
        path = Path(self.tmp.name) / 'readme.csv'
        path.write_text('\r\n'.join(line for line in block.strip().splitlines()) + '\r\n',
                        encoding='utf-8')
        report, _ = self.run_command(str(path), as_user='sheet-lead@example.com')
        self.assertIn('0 refused', report)

    def words(self, value='food'):
        out = StringIO()
        error = None
        try:
            call_command('import_catalog', words=value, stdout=out)
        except CommandError as exc:
            error = str(exc)
        return out.getvalue(), error

    def test_it_prints_the_words_with_their_swahili_labels(self):
        listing, error = self.words()
        self.assertIsNone(error)
        self.assertIn('food — Chakula na Vyakula', listing)
        self.assertIn('Cooking Oil [Mafuta ya Kupikia]', listing)
        self.assertNotIn('Smartphones', listing)

    def test_every_section_prints_without_one_named(self):
        listing, _ = self.words('*')
        self.assertEqual(sum(1 for line in listing.splitlines() if ' — ' in line), 12)

    def test_a_section_that_does_not_exist_says_so(self):
        _, error = self.words('hardware')
        self.assertIn('No active catalog section keyed "hardware"', error)
