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
import csv

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.products.models import (
    Brand, CatalogCategory, CatalogEdit, CatalogSection, FitmentTarget, MasterProduct,
)
from apps.products.tests.helpers import catalog, filed_fits, filed_makers
from apps.users.models import User

SHEET_COLUMNS = ('name', 'brand', 'category', 'section', 'barcode', 'image_url', 'warranty',
                 'warranty_months', 'requires_imei', 'sizes', 'colours', 'fits')
HEADER = ','.join(SHEET_COLUMNS)
#: The old sheet, from before the vocabulary columns existed. Built by dropping them from the same
#: tuple rather than typed again, so the two headers cannot drift into testing different shapes. Kept as
#: a fixture because the importer has to read it: typing teams hold exports they made last month, and a
#: template change that silently drops their rows is worse than a template that never changed.
OLD_HEADER = ','.join(key for key in SHEET_COLUMNS if key not in ('warranty_months', 'fits'))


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
        self.lead = curator('sheet-lead', 'food', 'electronics', 'vehicles', lead=True)
        # Every maker this suite types is one a lead filed first — the sheet cannot add a maker, which
        # is the rule the refusal tests below are about.
        filed_makers('Sunco', 'Bobs', 'Tecno', 'Kamba')
        self.tmp = TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def sheet(self, *lines, header=None):
        path = Path(self.tmp.name) / 'grocery.csv'
        path.write_text(
            '\r\n'.join([header or HEADER, *lines]) + '\r\n', encoding='utf-8')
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
            self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,https://x/oil.jpg,1 year,,',
                       'Bobs 1kg,Bobs,Sugar & Salt,food,6001234567899,,,,imei'),
            apply=True)
        self.assertIn('filed 2 row(s)', report)
        rows = self.rows()
        self.assertEqual([row.review_status for row in rows], ['pending', 'pending'])
        self.assertFalse(any(row.is_active for row in rows))
        # Read off a price list, and nobody has held the box: the sheet files rows a human has not
        # verified, which is the flag a lead's publish is for rather than a column a typist types.
        self.assertFalse(any(row.is_verified for row in rows))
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
        # Every maker and fit the instructions show typed is one a lead filed — a sheet that taught
        # typing teams to write an unfiled maker would fail here rather than on a terminal.
        filed_makers('Pilot Lake', 'TVS')
        filed_fits(CatalogSection.objects.get(key='vehicles'), 'TVS', 'King')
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
        self.assertIn('food — Food & Groceries', listing)
        self.assertIn('Cooking Oil [Mafuta ya Kupikia]', listing)
        self.assertNotIn('Smartphones', listing)

    def test_every_section_prints_without_one_named(self):
        listing, _ = self.words('*')
        self.assertEqual(sum(1 for line in listing.splitlines() if ' — ' in line), 13)

    def test_a_section_that_does_not_exist_says_so(self):
        _, error = self.words('hardware')
        self.assertIn('No active catalog section keyed "hardware"', error)


class VocabularyColumnTests(SheetCommandTests):
    """The two vocabulary columns and the warranty count — what a sheet may name and never invent.

    Written as the failures a typing team actually hits: a model typed into the fits column with a
    spelling nobody filed, a fit borrowed from another vertical, an old export that has no such columns
    at all. The rule under them is one sentence: a sheet reads the catalogue's vocabulary and does not
    write it.
    """

    def setUp(self):
        super().setUp()
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        # The typist is granted the vertical these rows file into; the fitment rows themselves are a
        # lead's filing, done here with ``filed_fits``.
        self.typist.catalog_sections.add(self.vehicles)
        filed_makers('TVS')
        self.tvs = filed_fits(self.vehicles, 'TVS', 'King')
        self.boxer = filed_fits(self.vehicles, 'TVS', 'Boxer', 'BM 150')

    def part(self, name='Brake Shoe', **cells):
        """One vehicle-part row, written by column rather than by counted commas.

        Twelve columns is past the point where a fixture can be typed positionally without landing a fit
        in the colour column — and a test that passes because it filled the wrong cell proves nothing.
        """
        row = {'brand': 'TVS', 'category': 'Vehicle Parts', 'section': 'vehicles'}
        row.update(cells)
        out = StringIO()
        csv.writer(out).writerow([name, *(row.get(key, '') for key in SHEET_COLUMNS[1:])])
        return out.getvalue().strip()

    def test_an_old_sheet_without_the_new_columns_still_files(self):
        # Typing teams keep exports they made last month. A missing column reads as blank, which is
        # "not stated" rather than a refusal and rather than a zero on the row.
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,1 year,yes', header=OLD_HEADER), apply=True)
        self.assertIn('filed 1 row(s)', report)
        row = MasterProduct.objects.get(name='Sunco 5L')
        self.assertIsNone(row.warranty_months)
        self.assertEqual(row.fitments.count(), 0)
        self.assertEqual(row.default_warranty, '1 year')

    def test_the_new_columns_file_a_maker_a_fit_and_a_month_count(self):
        report, _ = self.run_command(self.sheet(
            self.part(fits='TVS > King', warranty='6 months', warranty_months='6')), apply=True)
        self.assertIn('filed 1 row(s)', report)
        row = MasterProduct.objects.get(name='Brake Shoe')
        self.assertEqual(row.warranty_months, 6)
        self.assertEqual(row.default_warranty, '6 months')
        self.assertEqual(row.brand_ref_id, Brand.objects.get(name='TVS').pk)
        self.assertEqual([fit.fitment_target_id for fit in row.fitments.all()], [self.tvs.pk])

    def test_several_fits_in_one_cell_come_in_as_claims_not_as_one_model(self):
        report, _ = self.run_command(self.sheet(
            self.part(fits='TVS > King; TVS > Boxer > BM 150')), apply=True)
        self.assertIn('filed 1 row(s)', report)
        row = MasterProduct.objects.get(name='Brake Shoe')
        # Each cell claims the node it names, which is the deepest word in the branch: the shoe fits
        # the BM 150 engine, not the Boxer model that happens to sit above it.
        self.assertEqual(
            sorted(fit.fitment_target.name for fit in row.fitments.all()), ['BM 150', 'King'])
        # The audit entry carries the claims it filed with, so a dispute reads one line rather than
        # three, and the daily cap charges one edit rather than one per fit.
        created = row.edits.get(action='created')
        self.assertEqual(sorted(created.after['fitments']), ['TVS > Boxer > BM 150', 'TVS > King'])

    def test_a_fit_typed_without_its_root_make_still_resolves(self):
        # A price list says "Boxer BM 150", or plain "BM 150", and never the make above it. Every suffix
        # of the branch names the same part, so the sheet is not asked to repeat ancestry it does not
        # state — the whole branch still works too, and a word two branches share is refused below.
        report, _ = self.run_command(self.sheet(
            self.part(fits='Boxer BM 150'), self.part(name='Clutch Plate', fits='BM 150')), apply=True)
        self.assertIn('filed 2 row(s)', report)
        for name in ('Brake Shoe', 'Clutch Plate'):
            row = MasterProduct.objects.get(name=name)
            self.assertEqual([fit.fitment_target_id for fit in row.fitments.all()], [self.boxer.pk])

    def test_a_fit_nobody_filed_is_refused_with_the_door_that_files_it(self):
        report, _ = self.run_command(self.sheet(self.part(fits='Toyota > Hiace')), apply=True)
        self.assertIn('no fit filed as "Toyota > Hiace"', report)
        self.assertIn('Catalogue → Fitments', report)
        self.assertEqual(MasterProduct.objects.count(), 0)
        # The invention the whole rule exists to stop.
        self.assertEqual(FitmentTarget.objects.filter(name='Hiace').count(), 0)

    def test_a_maker_nobody_filed_is_refused_rather_than_written(self):
        report, _ = self.run_command(self.sheet('Mti wa kweli,Maua,Cooking Oil,food,,,'), apply=True)
        self.assertIn('no maker filed as "Maua"', report)
        self.assertEqual(Brand.objects.filter(name='Maua').count(), 0)
        self.assertEqual(MasterProduct.objects.count(), 0)

    def test_a_fit_borrowed_from_another_vertical_is_refused(self):
        filed_fits(self.food, 'Sunco', 'Five Litre')
        report, _ = self.run_command(self.sheet(self.part(fits='Sunco > Five Litre')), apply=True)
        # The branch exists, so the refusal says "not here" rather than "not filed" — the first sends a
        # typist to another vertical's list, the second to a lead.
        self.assertIn('no fit filed as "Sunco > Five Litre" in "vehicles"', report)
        self.assertEqual(MasterProduct.objects.count(), 0)

    def test_a_word_two_branches_share_needs_the_branch_written(self):
        filed_fits(self.vehicles, 'Bajaj', 'King')
        report, _ = self.run_command(self.sheet(self.part(fits='King')), apply=True)
        # "King" is filed twice in this vertical, under two makes. Guessing one would put a brake shoe
        # on a bike it was never judged for, so the sheet is asked which branch it means.
        self.assertIn('"King" is filed 2 ways', report)
        self.assertIn('TVS > King', report)
        self.assertIn('Bajaj > King', report)
        self.assertEqual(MasterProduct.objects.count(), 0)

    def test_a_year_in_words_counts_as_twelve_months(self):
        # "mwaka 1" is how the carton states it; refusing that would only teach a typist to type 12
        # without understanding what the number is for.
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,mwaka 1,12,,'), apply=True)
        self.assertIn('filed 1 row(s)', report)
        self.assertEqual(MasterProduct.objects.get(name='Sunco 5L').warranty_months, 12)

    def test_a_warranty_cell_that_is_not_a_count_is_refused(self):
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,1 year,mwaka mbili,,'), apply=True)
        self.assertIn('not a count of months', report)
        self.assertEqual(MasterProduct.objects.count(), 0)

    def test_a_blank_warranty_column_stays_blank_rather_than_zero(self):
        report, _ = self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,1 year,,,'), apply=True)
        self.assertIn('filed 1 row(s)', report)
        self.assertIsNone(MasterProduct.objects.get(name='Sunco 5L').warranty_months)

    def test_a_sheet_cannot_add_the_vocabularies_it_names(self):
        # The invariant the category column already holds, now over the whole sheet: after any import,
        # no maker and no fit appeared that a lead did not file first.
        filed_makers('Mwangalia')
        before = (Brand.objects.count(), FitmentTarget.objects.count())
        self.run_command(self.sheet(
            'Sunco 5L,Sunco,Cooking Oil,food,,,,,,,,"Mwangalia > Gold"',
            'Bobs 1kg,Bobs,Sugar & Salt,food,,,,,,,Bajaj'), apply=True)
        self.assertEqual((Brand.objects.count(), FitmentTarget.objects.count()), before)

    def test_a_sheet_files_claims_nobody_has_checked(self):
        # The fits queue exists because a claim answers a customer the moment a shop stocks the row. A
        # sheet that arrived with its pairs already marked confirmed would empty that queue of the two
        # hundred claims it most needs a person to look at.
        self.run_command(self.sheet(self.part(fits='TVS > King; TVS > Boxer > BM 150')), apply=True)
        row = MasterProduct.objects.get(name='Brake Shoe')
        self.assertEqual(row.fitments.count(), 2)
        self.assertFalse(any(fit.is_verified for fit in row.fitments.all()))

    def test_a_model_typed_in_the_sizes_column_is_sent_to_the_fits_column(self):
        # "Boxer" is not a size — nothing is stocked in a Boxer the way a bucket is stocked in 30L — and
        # the chip would sit on a merchant's picker promising variants that do not exist. The word is
        # filed, so the sheet is not wrong about the part: it is one column to the left.
        report, _ = self.run_command(self.sheet(self.part(sizes='Boxer')), apply=True)
        self.assertIn('model word in sizes, move to fits', report)
        self.assertIn('Boxer', report)
        self.assertEqual(MasterProduct.objects.count(), 0)
        self.assertEqual(FitmentTarget.objects.filter(name='Boxer').count(), 1)

    def test_a_handset_name_in_the_sizes_column_is_refused_the_same_way(self):
        filed_makers('Samsung')
        self.typist.catalog_sections.add(self.electronics)
        filed_fits(self.electronics, 'Samsung', 'Galaxy A15', kinds=('make', 'device'))
        report, _ = self.run_command(self.sheet(
            'Screen Guard 6.5,Samsung,Smartphones,electronics,,,,,,Galaxy A15,Blue'), apply=True)
        self.assertIn('model word in sizes, move to fits', report)
        self.assertEqual(MasterProduct.objects.count(), 0)

    def test_an_engine_a_belt_section_and_a_position_still_file_as_sizes(self):
        # The whole point of narrowing the rule to models and handsets. ``2L`` is a Toyota branch on a
        # water pump and two litres on a jerrycan, ``D4D`` is an engine code, ``A-34`` is a belt section
        # and ``Front``/``Left`` say where the part goes — none of them a thing the row is said to fit.
        filed_fits(self.vehicles, 'Toyota', 'Hiace', '2L')
        filed_fits(self.vehicles, 'Toyota', 'Hiace', 'D4D')
        report, _ = self.run_command(self.sheet(
            self.part(sizes='2L, D4D, A-34, Front, Left')), apply=True)
        self.assertIn('filed 1 row(s)', report)
        row = MasterProduct.objects.get(name='Brake Shoe')
        self.assertEqual([option['value'] for option in row.size_options],
                         ['2L', 'D4D', 'A-34', 'Front', 'Left'])
