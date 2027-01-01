"""The v2 sheet judge, tested as the lines a typist actually brings back.

Every test here is one rule from the frozen validation order, asked of the judge alone — no HTTP, no rows
written. That split is deliberate: the rules are what the desk's client-side pass and the server's verdict
must agree about, and a test that had to post a request to learn whether ``Hiace`` belongs in ``sizes`` would
be testing the plumbing rather than the rule.

The assertions are mostly on a refusal's ``key`` rather than its sentence. The wording is a staff string the
desk renders in two languages and will be reworded; the key is the contract, and a test that pinned the prose
would break on a copy edit while a test that pinned the key would break only when the rule moved.

The one thing to read carefully is what a line is *not* told: an unfiled maker or fit is an ask, a missing
shelf word is a refusal. That asymmetry is the whole staffing rule — a typist may not decide vocabulary, and
the door to add a maker exists while the door to add a shelf word does not.
"""
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.products import catalog_sheet
from apps.products.catalog_fields import ask_fold
from apps.products.models import Brand, CatalogCategory, CatalogEdit, CatalogSection, MasterProduct
from apps.products.tests.helpers import catalog, filed_fits, filed_makers
from apps.users.models import User

#: The header a v2 sheet carries, in the order the template writes it. The same nine names the desk's
#: ``CATALOG_V2_UNIVERSAL`` lists, and the pinned test below is what keeps the two halves from drifting.
V2 = list(catalog_sheet.UNIVERSAL)


def person(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def curator(username, *sections, lead=False):
    user = person(username, is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


def cells(**values):
    """One sheet line written by column name, so a test reads as the columns it cares about."""
    return values


def grid_of(headers, *rows) -> list:
    """Lines keyed by column name, laid out in the order *this* header lists them."""
    return [[str(row.get(column, '')) for column in headers] for row in rows]


class SheetJudgeTests(TestCase):
    """The verticals a sheet is typed into, the vocabulary it may name, and the judge call all tests make."""

    @classmethod
    def setUpTestData(cls):
        cls.food = CatalogSection.objects.get(key='food')
        cls.vehicles = CatalogSection.objects.get(key='vehicles')
        cls.fashion = CatalogSection.objects.get(key='fashion')
        cls.oil = CatalogCategory.objects.get(section=cls.food, name='Cooking Oil')
        # Shelf words this suite owns, with their details spelled out: a test that leaned on the seeded
        # vocabulary would silently change the day a lead edits what a real vertical files.
        cls.battery = CatalogCategory.objects.create(
            section=cls.vehicles, name='Batteries', fields=[
                {'key': 'chemistry', 'en': 'Chemistry', 'type': 'choice',
                 'options': ['Lead-acid', 'Lithium'], 'required': True},
                {'key': 'capacity_ah', 'en': 'Capacity', 'type': 'number'},
            ])
        cls.brake = CatalogCategory.objects.create(section=cls.vehicles, name='Brake Pads')
        filed_makers('Sunco', 'Bobs', 'Toyota')

    def setUp(self):
        self.typist = curator('v2-typist', 'food', 'vehicles')

    def judge(self, *rows, headers=None, section='food'):
        return catalog_sheet.judge_sheet(section, list(headers or V2),
                                         grid_of(list(headers or V2), *rows), owner=self.typist)

    def only(self, judged):
        self.assertEqual(len(judged['rows']), 1, [verdict['row'] for verdict in judged['rows']])
        return judged['rows'][0]

    def keys(self, verdict):
        return [problem['key'] for problem in verdict['problems']]

    def warns(self, verdict):
        return [warning['key'] for warning in verdict['warnings']]


class HeaderTests(SheetJudgeTests):
    def test_the_nine_columns_are_the_ones_the_desk_writes(self):
        self.assertEqual(V2, ['name', 'category', 'brand', 'barcode', 'sizes', 'colours', 'fits',
                              'warranty', 'warranty_months'])

    def test_a_header_reordered_still_reads(self):
        shuffled = ['brand', 'sizes', 'name', 'fits', 'warranty_months', 'colours', 'barcode',
                    'warranty', 'category']
        verdict = self.only(self.judge(
            cells(name='Sunco 5L', category='Cooking Oil', brand='Sunco'), headers=shuffled))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['row']['brand'], 'Sunco')

    def test_a_header_retyped_by_hand_still_reads(self):
        # Case, spacing, hyphens and an underscore are one column. A typist who retitles "warranty_months"
        # as "Warranty Months" in Excel has the same sheet, and refusing that is how a rule loses the file.
        restyled = ['NAME', 'Category', 'Brand', 'bar-code', 'Sizes', 'colours', 'FITS', 'Warranty',
                    'Warranty Months']
        line = dict(zip(restyled, ['Sunco 5L', 'Cooking Oil', 'Sunco', '', '', '', '', '', '12']))
        verdict = self.only(self.judge(line, headers=restyled))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['row']['warrantyMonths'], 12)

    def test_a_v1_sheet_names_every_universal_column_it_lacks(self):
        v1 = ['name', 'brand', 'category', 'section', 'barcode', 'image_url', 'warranty',
              'requires_imei', 'sizes', 'colours']
        with self.assertRaises(catalog_sheet.SheetFormatError) as caught:
            self.judge(cells(name='Sunco 5L', category='Cooking Oil'), headers=v1)
        words = str(caught.exception)
        self.assertIn('warranty_months', words)
        self.assertIn('fits', words)
        # And the columns a v1 sheet carried that a v2 row has no place for are named in the spelling the
        # file itself used, so the typist deletes them rather than hunting for what the judge tripped on.
        self.assertIn('image_url', words)
        self.assertIn('requires_imei', words)

    def test_a_column_written_twice_is_refused(self):
        with self.assertRaises(catalog_sheet.SheetFormatError) as caught:
            self.judge(cells(name='x'), headers=[*V2, 'Brand'])
        self.assertIn('duplicated', str(caught.exception))
        self.assertIn('Brand', str(caught.exception))

    def test_a_detail_this_vertical_never_files_is_refused_as_a_column(self):
        with self.assertRaises(catalog_sheet.SheetFormatError) as caught:
            self.judge(cells(name='x'), headers=[*V2, 'attr_part_number'])
        self.assertIn('attr_part_number', str(caught.exception))

    def test_a_detail_key_written_another_way_is_still_the_same_detail(self):
        # ``capacity_ah`` arrives as ``attr-Capacity AH``: the column is matched on the folded key and then
        # read under the name the vocabulary files, or a vertical's own detail would be refused as one it
        # does not list.
        header = [*V2, 'attr-Capacity AH']
        line = dict(zip(header, ['Tank 45Ah', 'Batteries', '', '', '', '', '', '', '', '45']))
        verdict = self.only(self.judge(line, headers=header, section='vehicles'))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['row']['attributes']['capacity_ah'], '45')

    def test_a_sheet_of_nothing_is_not_a_sheet_of_zero_rows(self):
        with self.assertRaises(catalog_sheet.SheetFormatError):
            catalog_sheet.judge_sheet('food', V2, [], owner=self.typist)


class BlankLineTests(SheetJudgeTests):
    def test_a_blank_line_is_not_a_row_at_all(self):
        judged = self.judge(cells(name='Sunco 5L', category='Cooking Oil'),
                            cells(), cells(name='  ', category='  '))
        self.assertEqual(len(judged['rows']), 1)
        self.assertEqual(judged['counts']['ok'], 1)


class ShelfWordTests(SheetJudgeTests):
    def test_a_name_that_only_says_a_placeholder_is_refused(self):
        verdict = self.only(self.judge(cells(name='N/A', category='Cooking Oil')))
        self.assertEqual(self.keys(verdict), ['filler_name'])

    def test_a_blank_name_stops_at_its_own_reason(self):
        verdict = self.only(self.judge(cells(category='Cooking Oil')))
        self.assertEqual(self.keys(verdict), ['blank_name'])

    def test_a_shelf_word_nobody_lists_is_refused_and_not_asked(self):
        before = CatalogCategory.objects.count()
        verdict = self.only(self.judge(cells(name='Bobs 1kg', category='Mbehemshukuu', brand='Bobs')))
        self.assertEqual(verdict['status'], 'refused')
        self.assertIn('category_unknown', self.keys(verdict))
        # The asymmetry the whole upload door rests on: a maker may be asked for, a shelf word may not.
        self.assertEqual(verdict['asks'], [])
        self.assertEqual(CatalogCategory.objects.count(), before)

    def test_a_word_filed_only_in_another_vertical_names_that_vertical(self):
        CatalogCategory.objects.create(section=self.food, name='Miraka', name_sw='Mbehemshukuu')
        verdict = self.only(self.judge(cells(name='Kituo 1L', category='Miraka'), section='vehicles'))
        self.assertEqual(self.keys(verdict), ['category_other_vertical'])
        self.assertIn('food', verdict['problems'][0]['params']['detail2'])

    def test_a_word_two_verticals_list_is_judged_against_the_one_asked_for(self):
        CatalogCategory.objects.create(section=self.food, name='Brake Pads')
        verdict = self.only(self.judge(cells(name='Pad', category='Brake Pads'), section='vehicles'))
        self.assertEqual(verdict['status'], 'ok')

    def test_a_sheet_cannot_file_into_a_vertical_this_account_was_not_granted(self):
        grocery = curator('grocery-only', 'food')
        verdict = self.only(catalog_sheet.judge_sheet(
            'vehicles', V2, grid_of(V2, cells(name='Pad', category='Brake Pads')), owner=grocery))
        self.assertEqual(self.keys(verdict), ['no_write_grant'])


class MakerTests(SheetJudgeTests):
    def test_an_unfiled_maker_is_an_ask_rather_than_a_refusal(self):
        verdict = self.only(self.judge(cells(name='Kamba 5L', category='Cooking Oil', brand='Kamba')))
        self.assertEqual(verdict['status'], 'waiting')
        self.assertEqual(verdict['problems'], [])
        self.assertEqual([ask['kind'] for ask in verdict['asks']], ['brand'])
        self.assertEqual(verdict['asks'][0]['value'], 'Kamba')
        self.assertIn('Catalogue → Brands', verdict['asks'][0]['door'])

    def test_a_maker_folded_from_one_on_the_list_is_not_an_ask(self):
        verdict = self.only(self.judge(cells(name='Sunco 5L', category='Cooking Oil', brand='  SUNCO ')))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['asks'], [])
        self.assertEqual(verdict['row']['brandRef'], str(Brand.objects.get(name='Sunco').pk))

    def test_a_row_may_be_filed_with_no_maker_at_all(self):
        verdict = self.only(self.judge(cells(name='Maji 20L', category='Cooking Oil')))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['row']['brandRef'], '')


class FitTests(SheetJudgeTests):
    def setUp(self):
        super().setUp()
        filed_fits(self.vehicles, 'Toyota', 'Hiace')
        filed_fits(self.vehicles, 'Toyota', 'Corolla')

    def pads(self, **extra):
        return self.judge(cells(name='Pad 1', category='Brake Pads', **extra), section='vehicles')

    def test_a_fits_cell_splits_on_semicolons_and_newlines(self):
        verdict = self.only(self.pads(fits='Toyota > Hiace;\nCorolla'))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(len(verdict['row']['fitPaths']), 2)

    def test_a_suffix_of_a_filed_branch_is_the_same_branch(self):
        # A carton states whichever slice the person typing had in front of them, and the tree indexes every
        # suffix — otherwise the sheet refuses a fit the desk files without a word.
        verdict = self.only(self.pads(fits='Hiace'))
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(len(verdict['row']['fitPks']), 1)

    def test_a_comma_in_a_fit_is_refused_as_the_wrong_separator(self):
        # "Toyota, Hiace" is one van, and a splitter that agreed with the cell filed one model as two claims.
        verdict = self.only(self.pads(fits='Toyota, Hiace'))
        self.assertIn('separator_only', self.keys(verdict))

    def test_a_branch_two_paths_share_is_refused_not_guessed(self):
        filed_fits(self.vehicles, 'Nissan', 'Hiace')
        verdict = self.only(self.pads(fits='Hiace'))
        self.assertIn('fit_many_ways', self.keys(verdict))

    def test_an_unfiled_fit_is_an_ask_naming_the_door_that_files_it(self):
        verdict = self.only(self.pads(fits='Bajaj > Boxer'))
        self.assertEqual(verdict['status'], 'waiting')
        self.assertEqual([ask['kind'] for ask in verdict['asks']], ['fitment'])
        self.assertIn('Catalogue → Fitments', verdict['asks'][0]['door'])

    def test_too_many_fits_on_one_line_is_refused(self):
        verdict = self.only(self.pads(fits=';'.join(['Toyota > Hiace'] * 13)))
        self.assertIn('fit_too_many', self.keys(verdict))

    def test_a_maker_named_alone_is_a_fit_and_the_brand_column_is_still_its_own_question(self):
        # "Toyota" is filed at the top of the tree, so the claim resolves; the maker beside it is a separate
        # word the sheet has to have typed, and an unfiled one asks rather than borrowing the fit.
        verdict = self.only(self.pads(fits='Toyota', brand='Kamba'))
        self.assertEqual(len(verdict['row']['fitPks']), 1)
        self.assertEqual([ask['kind'] for ask in verdict['asks']], ['brand'])


class ChipTests(SheetJudgeTests):
    def oil_line(self, **extra):
        return cells(name='Sunco 5L', category='Cooking Oil', **extra)

    def test_sizes_separated_by_semicolons_are_several_chips(self):
        verdict = self.only(self.judge(self.oil_line(sizes='5L;20L')))
        self.assertEqual([option['value'] for option in verdict['row']['sizes']], ['5L', '20L'])

    def test_a_size_written_with_a_comma_is_refused_rather_than_halved(self):
        verdict = self.only(self.judge(self.oil_line(sizes='5L, 20L')))
        self.assertIn('separator_only', self.keys(verdict))

    def test_a_chip_longer_than_the_column_allows_is_refused(self):
        verdict = self.only(self.judge(self.oil_line(
            sizes='x' * (catalog_sheet.OPTION_MAX + 1))))
        self.assertIn('chip_too_long', self.keys(verdict))

    def test_two_spellings_of_one_size_fold_to_one_chip_and_say_so(self):
        verdict = self.only(self.judge(self.oil_line(sizes='32GB;32 gb')))
        self.assertEqual([option['value'] for option in verdict['row']['sizes']], ['32GB'])
        self.assertIn('chip_folded', self.warns(verdict))

    def test_a_model_word_worn_as_a_size_is_refused_toward_the_fits_column(self):
        filed_fits(self.vehicles, 'Toyota', 'Hiace')
        verdict = self.only(self.judge(cells(name='Farshiidhi', category='Brake Pads', sizes='Hiace'),
                                       section='vehicles'))
        self.assertIn('model_in_sizes', self.keys(verdict))
        # The fits column was left empty and that is the one fix, so the line is not also asked for a word.
        self.assertEqual(verdict['asks'], [])

    def test_a_standard_a_part_is_sold_by_is_an_honest_size(self):
        # ``GL-4`` is a gearbox spec and ``A-34`` a belt section: a model-word rule that looked for "GL" or
        # "A3" inside a chip would refuse both, so the match is on whole words.
        filed_fits(self.vehicles, 'Toyota', 'Hiace')
        verdict = self.only(self.judge(
            cells(name='Oil', category='Brake Pads', sizes='GL-4;A-34'), section='vehicles'))
        self.assertEqual(verdict['status'], 'ok')


class WarrantyTests(SheetJudgeTests):
    def months(self, value):
        return self.only(self.judge(cells(name='Sunco 5L', category='Cooking Oil',
                                          warranty_months=value)))

    def test_a_bare_number_is_months_because_the_column_says_so(self):
        verdict = self.months('12')
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(verdict['row']['warrantyMonths'], 12)

    def test_a_year_converts_because_a_cartan_writes_the_promise_that_way(self):
        # The number comes first and the unit after it, in either language — which is how a price list
        # states it, and the shape the column's own reader accepts.
        self.assertEqual(self.months('1 year')['row']['warrantyMonths'], 12)
        self.assertEqual(self.months('2 miaka')['row']['warrantyMonths'], 24)

    def test_a_warranty_that_is_not_a_count_is_refused(self):
        self.assertIn('warranty_shape', self.keys(self.months('mwaka mbili')))

    def test_a_warranty_past_a_century_is_somebody_reading_the_wrong_column(self):
        self.assertIn('warranty_range', self.keys(self.months('4000')))

    def test_zero_is_an_answer_and_blank_is_not(self):
        self.assertEqual(self.months('0')['row']['warrantyMonths'], 0)
        self.assertIsNone(self.months('')['row']['warrantyMonths'])

    def test_the_promise_column_is_copied_and_never_read_for_a_number(self):
        # Two columns, two jobs: one is what the card says in the words it uses, the other is the count a
        # shelf sorts by. A server that parsed the prose would file a number the typist never typed.
        verdict = self.only(self.judge(cells(name='Sunco 5L', category='Cooking Oil',
                                             warranty='Depa ya mwaka 1')))
        self.assertEqual(verdict['status'], 'ok')
        self.assertIsNone(verdict['row']['warrantyMonths'])
        self.assertEqual(verdict['row']['warranty'], 'Depa ya mwaka 1')


class AttrTests(SheetJudgeTests):
    headers = [*V2, 'attr_chemistry', 'attr_capacity_ah']

    def typed(self, **extra):
        return self.judge(cells(name='Tank 45Ah', category='Batteries', **extra),
                          headers=self.headers, section='vehicles')

    def test_an_invented_value_in_a_controlled_detail_is_refused(self):
        verdict = self.only(self.typed(attr_chemistry='Sodium-ion'))
        self.assertIn('attr_invented', self.keys(verdict))

    def test_a_detail_left_blank_is_a_warning_even_when_required(self):
        # A required flag a photo cannot read sends a typist to invent a value to clear it, which is the
        # invention the rule above refuses. So the line files and the desk says what is missing.
        verdict = self.only(self.typed())
        self.assertEqual(verdict['status'], 'ok')
        self.assertIn('required_blank', self.warns(verdict))

    def test_a_choice_typed_in_another_case_finds_the_filed_option(self):
        verdict = self.only(self.typed(attr_chemistry='lithium'))
        self.assertEqual(verdict['row']['attributes']['chemistry'], 'Lithium')

    def test_a_number_typed_as_prose_is_filed_as_written_and_warned_about(self):
        # Kept rather than dropped, and warned about rather than refused: the typist read a carton, and a
        # row that loses a detail is worse to a shop than one carrying it unshaped.
        verdict = self.only(self.typed(attr_chemistry='Lead-acid', attr_capacity_ah='mmkubwa'))
        self.assertEqual(verdict['status'], 'ok')
        self.assertIn('attr_unreadable', self.warns(verdict))
        self.assertEqual(verdict['row']['attributes']['capacity_ah'], 'mmkubwa')

    def test_a_detail_the_sizes_column_already_holds_needs_no_column(self):
        # ``weight`` on a sack of flour *is* the size chip, and a second copy typed by hand is the duplicate
        # the fold exists to prevent — so the value is taken from the chips and lands in ``attributes`` too.
        CatalogCategory.objects.create(section=self.food, name='Flour', fields=[
            {'key': 'weight', 'en': 'Weight', 'type': 'measure'}])
        verdict = self.only(self.judge(cells(name='Bobs 2kg', category='Flour', brand='Bobs', sizes='2kg')))
        self.assertEqual(verdict['row']['attributes']['weight'], '2 kg')

    def test_a_line_offering_two_sizes_folds_no_weight(self):
        CatalogCategory.objects.create(section=self.food, name='Sembe', fields=[
            {'key': 'weight', 'en': 'Weight', 'type': 'measure'}])
        verdict = self.only(self.judge(cells(name='Bobs 2kg', category='Sembe', sizes='2kg;5kg')))
        self.assertEqual(verdict['row']['attributes'], {})
        self.assertEqual(len(verdict['row']['sizes']), 2)


class CodeTests(SheetJudgeTests):
    #: One valid EAN-13 and the same code with its guard digit one off — the typo this rule exists for.
    GOOD = '6001234500018'
    WRONG = '6001234500014'

    def test_a_barcode_that_would_mis_scan_is_refused(self):
        verdict = self.only(self.judge(cells(name='Sunco 5L', category='Cooking Oil',
                                             barcode=self.WRONG)))
        self.assertIn('check_digit', self.keys(verdict))

    def test_a_code_that_is_not_ean_shaped_is_nobody_to_check(self):
        # A shop's own SKU is fair game: the guard is for the codes a till reads, not for every string a
        # price list carries in its item column.
        verdict = self.only(self.judge(cells(name='Sunco 5L', category='Cooking Oil',
                                             barcode='SUNCO-5L')))
        self.assertEqual(verdict['status'], 'ok')

    def test_the_same_product_on_two_lines_is_named_against_the_line_that_came_first(self):
        judged = self.judge(cells(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                           cells(name='sunco  5L', category='Cooking Oil', brand='SUNCO'))
        self.assertEqual(judged['counts']['ok'], 1)
        self.assertEqual(judged['counts']['repeat'], 1)
        second = judged['rows'][1]
        self.assertEqual(second['line'], 3)
        self.assertIn('repeat_in_sheet', self.keys(second))
        self.assertEqual(second['row']['firstLine'], 2)

    def test_one_code_on_two_different_products_is_still_a_repeat(self):
        judged = self.judge(cells(name='Sunco 5L', category='Cooking Oil', barcode=self.GOOD),
                            cells(name='Sunco 20L', category='Cooking Oil', barcode=self.GOOD))
        self.assertIn('code_repeat_in_sheet', self.keys(judged['rows'][1]))

    def test_a_product_already_in_the_catalogue_is_refused_with_the_rival_named(self):
        live = catalog('Sunco Cooking Oil 5L', brand='Sunco', niche='food', category='Cooking Oil',
                       section=self.food)
        verdict = self.only(self.judge(cells(name='Sunco Cooking Oil 5L', category='Cooking Oil',
                                             brand='Sunco')))
        self.assertIn('name_clash', self.keys(verdict))
        self.assertEqual(verdict['row']['clashWith']['pk'], str(live.pk))

    def test_a_size_the_live_row_already_offers_turns_the_refusal_into_an_instruction(self):
        self.typist.catalog_sections.add(self.fashion)
        catalog('Kamba Shoe', brand='Kamba', niche='fashion', category='Shoes', section=self.fashion,
                size_options=[{'value': 'UK42', 'barcode': ''}])
        filed_makers('Kamba')
        verdict = self.only(self.judge(cells(name='Kamba Shoe', category='Shoes', brand='Kamba',
                                            sizes='UK42;UK44'), section='fashion'))
        self.assertIn('name_clash', self.keys(verdict))
        self.assertIn('UK44', verdict['row']['advice'])

    def test_the_order_of_the_rules_is_the_order_of_the_sheet(self):
        # A line with three problems is told the first: the shelf word is judged before the maker and the
        # maker before the code. A report that listed everything at once is how a typist fixes the easy half
        # and comes back with the hard half still sitting in the file.
        verdict = self.only(self.judge(cells(name='Kamba 5L', category='Mbehemshukuu', brand='Kamba',
                                             barcode=self.WRONG)))
        self.assertEqual(self.keys(verdict), ['category_unknown'])


class BudgetTests(SheetJudgeTests):
    def filable(self, count):
        return self.judge(*[cells(name=f'Sunco {index}L', category='Cooking Oil', brand='Sunco')
                            for index in range(count)])

    def test_the_lines_past_todays_writes_become_tomorrows_export(self):
        judged = self.filable(4)
        self.assertEqual(catalog_sheet.apply_budget(judged, 2), 2)
        self.assertEqual(judged['counts']['ok'], 2)
        self.assertEqual(judged['counts']['refused'], 2)
        self.assertEqual([verdict['line'] for verdict in judged['rows']
                          if verdict['status'] == 'refused'], [4, 5])
        self.assertIn('out_of_budget', self.keys(judged['rows'][2]))

    def test_an_uncapped_account_is_blocked_by_nothing(self):
        judged = self.filable(4)
        self.assertEqual(catalog_sheet.apply_budget(judged, -1), 0)
        self.assertEqual(judged['counts']['ok'], 4)

    def test_a_line_refused_for_its_own_reason_spends_nothing(self):
        judged = self.judge(cells(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                            cells(name='N/A', category='Cooking Oil'))
        self.assertEqual(catalog_sheet.apply_budget(judged, 1), 0)
        self.assertEqual(judged['counts']['ok'], 1)


class AskCandidateTests(SheetJudgeTests):
    def candidates(self, *rows, section='food'):
        judged = self.judge(*rows, section=section)
        return catalog_sheet.ask_candidates(judged['rows'], section)

    def test_one_maker_typed_on_four_lines_is_one_question(self):
        found = self.candidates(*[cells(name=f'Kamba {index}', category='Cooking Oil', brand='Kamba')
                                  for index in range(4)])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['kind'], 'brand')
        self.assertEqual(found[0]['lines'], [2, 3, 4, 5])
        self.assertTrue(found[0]['tickDefault'])
        self.assertTrue(found[0]['sendable'])

    def test_the_folded_key_is_the_one_the_ask_door_stores(self):
        found = self.candidates(cells(name='Kamba 5L', category='Cooking Oil', brand='KAMBA  '))
        self.assertEqual(found[0]['foldedKey'], ask_fold('brand', 'KAMBA'))

    def test_a_maker_and_a_fit_on_one_line_come_back_as_two_questions(self):
        found = self.candidates(cells(name='Pad', category='Brake Pads', brand='Kamba',
                                      fits='Bajaj > Boxer'), section='vehicles')
        self.assertEqual([candidate['kind'] for candidate in found], ['brand', 'fitment'])

    def test_a_word_a_lead_already_refused_is_not_offered_as_a_fresh_tick(self):
        row = catalog('Bata ya Kamba', brand='Bata', niche='food', category='Cooking Oil',
                      section=self.food)
        CatalogEdit.objects.create(
            master_product=row, action='requested', editor=str(self.typist.pk), status='refused',
            resolution_note='we file a maker as its carton spells it',
            after={'kind': 'brand', 'value': 'Bata', 'key': ask_fold('brand', 'Bata')})
        found = self.candidates(cells(name='Bata 5L', category='Cooking Oil', brand='Bata'))
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]['sendable'])
        self.assertIn('carton spells it', found[0]['refusedNote'])

    def test_a_line_that_will_not_file_today_asks_for_nothing(self):
        found = self.candidates(cells(name='Kamba 5L', category='Mbehemshukuu', brand='Kamba'))
        self.assertEqual(found, [])


class SheetGuardTests(SheetJudgeTests):
    def test_a_dump_of_a_whole_price_list_is_refused_with_a_number(self):
        rows = grid_of(V2, *[cells(name=f'Item {index}', category='Cooking Oil')
                             for index in range(501)])
        with self.assertRaises(catalog_sheet.SheetFormatError) as caught:
            catalog_sheet.judge_sheet('food', V2, rows, owner=self.typist)
        self.assertIn('500', str(caught.exception))

    def test_a_cell_holding_an_essay_is_refused_before_it_is_indexed(self):
        with self.assertRaises(catalog_sheet.SheetFormatError) as caught:
            self.judge(cells(name='x' * 600, category='Cooking Oil'))
        self.assertIn('500', str(caught.exception))

    def test_the_geometry_costs_no_queries(self):
        # The guards that read the file's shape run before the ones that read the catalogue, so a stray
        # 2,000-row dump is refused on the way in rather than after a second of brand lookups.
        rows = grid_of(V2, *[cells(name=f'Item {index}', category='Cooking Oil')
                             for index in range(501)])
        with CaptureQueriesContext(connection) as context:
            with self.assertRaises(catalog_sheet.SheetFormatError):
                catalog_sheet.judge_sheet('food', V2, rows, owner=self.typist)
        self.assertLess(len(context.captured_queries), 3)


class NothingIsWrittenTests(SheetJudgeTests):
    def test_judging_a_sheet_writes_no_row_no_ask_and_no_word(self):
        tables = (MasterProduct, CatalogEdit, CatalogCategory, Brand)
        before = {model.__name__: model.objects.count() for model in tables}
        self.judge(cells(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
                   cells(name='Pad', category='Brake Pads', brand='Kamba', fits='Bajaj > Boxer'),
                   cells(name='Bad', category='Mbehemshukuu'), section='food')
        for model in tables:
            self.assertEqual(model.objects.count(), before[model.__name__], model.__name__)
