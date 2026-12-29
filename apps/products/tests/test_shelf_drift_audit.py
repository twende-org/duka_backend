"""What the drift scan must refuse to get wrong.

Every figure here decides whether a repair gets a day of work or none, so the tests own the two
ways a scan like this usually lies: it counts a question the way the code wrote it rather than the
way the desk serves it, and it calls a spelling variant a new shelf.

The counts are read as deltas rather than absolutes. Migrations seed the twelve verticals and their
shelf words, so a fresh test database already carries hundreds of questions; a test that asserted a
raw total would be asserting what the seed happens to hold, and would break the day a vertical is
filed.
"""
import io
import re

from django.core.management import call_command
from django.test import TestCase

from apps.products.models import CatalogCategory, CatalogSection, Category, MasterProduct, Product
from apps.products.tests.helpers import make_shop


def run():
    out = io.StringIO()
    call_command('audit_shelf_drift', stdout=out)
    return out.getvalue()


def figure(text, phrase):
    """The number this report prints after ``phrase``."""
    match = re.search(rf'{re.escape(phrase)}:\s*(\d+)', text)
    assert match, f'"{phrase}" never printed:\n{text}'
    return int(match.group(1))


def tapped(text):
    return re.search(r'Tap-ready share:\s*(\d+) of (\d+)', text).groups()


class QuestionShapeTests(TestCase):
    """Whether a typist taps an answer or spells it."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')

    def word(self, name, fields):
        return CatalogCategory.objects.create(section=self.food, name=name, name_sw=name, fields=fields)

    def test_a_choice_with_options_counts_once_as_tappable(self):
        before = tapped(run())
        self.word('Audit jerrycans', [
            {'key': 'capacity', 'en': 'Capacity', 'type': 'choice', 'options': ['20L', '30L']},
        ])
        after = tapped(run())
        self.assertEqual(int(after[0]) - int(before[0]), 1)
        self.assertEqual(int(after[1]) - int(before[1]), 1)

    def test_a_choice_with_no_options_is_reported_as_a_text_box(self):
        # The desk's own rule: a picker with nothing in it renders a box, so a declared-but-empty
        # choice is the worst case of this report — it looks like a tap and is typed.
        output = run()
        self.word('Audit unlisted choices', [
            {'key': 'grade', 'en': 'Grade', 'type': 'choice'},
        ])
        self.assertEqual(figure(run(), 'Choice questions with no options set'),
                         figure(output, 'Choice questions with no options set') + 1)
        self.assertIn('food/Audit unlisted choices: grade', run())

    def test_only_a_word_with_a_list_of_its_own_is_counted_as_authored(self):
        def listed(text):
            return int(re.search(r'(\d+) word\(s\) carry their own list', text).group(1))

        output, baseline = run(), figure(run(), 'Filed words with no questions at all')
        # An empty column is not an unasked question: the vertical's default list still applies,
        # and calling it drift would send someone to write fields a shelf already answers with.
        self.word('Audit inherited word', [])
        self.assertEqual(listed(run()), listed(output))
        self.assertEqual(figure(run(), 'Filed words with no questions at all'), baseline)
        self.word('Audit authored word', [{'key': 'volume', 'en': 'Volume', 'type': 'measure'}])
        self.assertEqual(listed(run()), listed(output) + 1)

    def test_a_word_the_vertical_has_no_questions_for_is_reported(self):
        # A row filed here arrives with no details at all, and every shop that taps it in inherits
        # the blank — which reads as a broken desk rather than an unfilled vertical.
        lonely = CatalogSection.objects.create(key='audit-lane', name='Audit lane', name_sw='Ukaguzi')
        CatalogCategory.objects.create(section=lonely, name='Audit nothing', name_sw='Audit nothing')
        self.assertEqual(figure(run(), 'Filed words with no questions at all'), 1)


class ShopShelfTests(TestCase):
    """Whether a shop's shelf still names a word the desk filed."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        CatalogCategory.objects.create(
            section=self.food, name='Audit buckets', name_sw='Vikopo vya ukaguzi')
        self.shop, _, _ = make_shop('Mama Ntilie')

    def test_a_shelf_named_after_a_filed_word_is_not_drift(self):
        Category.objects.create(shop=self.shop, name='Audit buckets')
        self.assertEqual(figure(run(), 'Shelves naming a word no filed word matches'), 0)

    def test_a_shelf_wearing_the_words_swahili_label_is_not_drift(self):
        # Tap-in writes the English name today, but a shop owner who renames their own shelf in
        # Swahili is not the problem this report hunts.
        Category.objects.create(shop=self.shop, name='Vikopo vya ukaguzi')
        self.assertEqual(figure(run(), 'Shelves naming a word no filed word matches'), 0)

    def test_a_shelf_naming_something_nobody_filed_is_counted(self):
        Category.objects.create(shop=self.shop, name='Audit nonesuch')
        self.assertEqual(figure(run(), 'Shelves naming a word no filed word matches'), 1)
        self.assertIn('"Audit nonesuch"', run())

    def test_one_word_written_two_ways_in_one_shop_is_a_fork(self):
        Category.objects.create(shop=self.shop, name='Audit buckets')
        Category.objects.create(shop=self.shop, name='  AUDIT   BUCKETS ')
        self.assertEqual(figure(run(), 'Shops holding one word twice under two spellings'), 1)

    def test_two_shops_holding_the_same_word_are_not_a_fork(self):
        other, _, _ = make_shop('Second Shop')
        Category.objects.create(shop=self.shop, name='Audit buckets')
        Category.objects.create(shop=other, name='Audit buckets')
        self.assertEqual(figure(run(), 'Shops holding one word twice under two spellings'), 0)


class DetailAnswerTests(TestCase):
    """The answers riding on a shop's own rows, and whether anything asked for them."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.word = CatalogCategory.objects.create(
            section=self.food, name='Audit jerrycans', name_sw='Vikopo',
            fields=[{'key': 'capacity', 'en': 'Capacity', 'type': 'choice', 'options': ['20L', '30L']}])
        # Linked by the FK rather than the ``catalog`` helper's ``category=`` argument, which writes
        # the name text: the scan reads the word's own question list through the link.
        self.row = MasterProduct.objects.create(name='Ndoo 20L', brand='Sunco', category=self.word)
        self.shop, _, _ = make_shop('Mama Ntilie')

    def shelf(self, attributes, *, unlinked=False):
        return Product.objects.create(
            shop=self.shop, name='Ndoo 20L', master_product=None if unlinked else self.row,
            attributes=attributes, is_active=True)

    def test_an_answer_the_word_asked_for_is_not_a_stray(self):
        self.shelf({'capacity': '20L'})
        self.assertEqual(figure(run(), 'Rows carrying answers with a key their shelf word never asked for'), 0)

    def test_an_answer_the_word_never_asked_for_is_counted_and_named(self):
        self.shelf({'capacity': '20L', 'supplier_note': 'bought at the wharf'})
        self.assertEqual(figure(run(), 'Rows carrying answers with a key their shelf word never asked for'), 1)
        self.assertIn('supplier_note x1', run())

    def test_a_hand_typed_row_with_answers_is_counted_apart(self):
        # No master means no question list to check against, so it cannot be called a stray — but
        # it is the one figure that says merchants are filing facts the catalogue will never see.
        self.shelf({'size': 'large'}, unlinked=True)
        self.assertEqual(figure(run(), 'Rows with answers and no master row behind them'), 1)
        self.assertEqual(figure(run(), 'Rows carrying answers with a key their shelf word never asked for'), 0)

    def test_an_answer_left_behind_the_master_row_is_counted(self):
        self.shelf({'capacity': '20L'})
        MasterProduct.objects.filter(pk=self.row.pk).update(attributes={'capacity': '30L'})
        self.assertEqual(figure(run(), 'Rows whose answers no longer match the master row they came from'), 1)

    def test_a_row_carrying_the_masters_own_answers_is_not_out_of_step(self):
        self.row.attributes = {'capacity': '20L'}
        self.row.save()
        self.shelf({'capacity': '20L'})
        self.assertEqual(figure(run(), 'Rows whose answers no longer match the master row they came from'), 0)

    def test_an_inactive_row_is_not_reported(self):
        Product.objects.create(shop=self.shop, name='Ndoo 20L', master_product=self.row,
                               attributes={'supplier_note': 'x'}, is_active=False)
        self.assertEqual(figure(run(), 'Rows carrying answers with a key their shelf word never asked for'), 0)


class SafetyTests(TestCase):
    def test_the_scan_writes_nothing(self):
        CatalogCategory.objects.create(section=CatalogSection.objects.get(key='food'),
                                       name='Audit buckets', name_sw='Vikopo')
        Category.objects.create(shop=make_shop('Mama Ntilie')[0], name='Audit nonesuch')
        before_words = sorted(MasterProduct.objects.values_list('pk', 'name', 'attributes', 'category_name'))
        before_shelves = sorted(Category.objects.values_list('pk', 'shop_id', 'name'))
        run()
        self.assertEqual(before_words, sorted(
            MasterProduct.objects.values_list('pk', 'name', 'attributes', 'category_name')))
        self.assertEqual(before_shelves, sorted(Category.objects.values_list('pk', 'shop_id', 'name')))
