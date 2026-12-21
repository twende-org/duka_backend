"""The one set of coverage numbers, and the row shapes that used to be counted wrong.

The desk and ``audit_catalog_duplicates --coverage`` now read the same builder, which is the
arrangement this file defends: a lead who is told a vertical has six live rows by a report and nine
by a panel stops believing both. So the tests are written against the shapes the counting has to get
right — an empty option list that is not a sized row, a barcode of spaces that is not a code, one row
two shops carry but which is still tapped once — and one test pins the report's printed line against
the dict the desk will be served.

Sections and shelf words come from the seeded catalogue, so these tests own their rows and work off
the vertical each one lands in rather than the tree's totals.
"""
import io

from django.core.management import call_command
from django.test import TestCase

from apps.products.models import CatalogCategory, CatalogEdit, CatalogSection, MasterProduct, Product
from apps.products.selectors import catalog_asks, catalog_coverage
from apps.products.services import log_catalog_edit, resolve_catalog_asks
from apps.products.tests.helpers import asked, catalog, make_shop

FOOD = 'food'


def food():
    return CatalogSection.objects.get(key=FOOD)


def filed(name, **kwargs):
    """A row in a known vertical.

    A row's vertical is its link, else its lane text, and the helper's default text is
    ``electronics`` — so a test that counts into ``food`` has to say so with a link rather than
    inherit a lane and then read another lane's figures.
    """
    return catalog(name, section=food(), **kwargs)


def entry_for(key=FOOD):
    for entry in catalog_coverage():
        if entry['key'] == key:
            return entry
    raise AssertionError(f'{key} is missing from the coverage table: '
                         f'{[entry["key"] for entry in catalog_coverage()]}')


class CoverageRowShapeTests(TestCase):
    def test_a_row_is_counted_in_the_vertical_it_reaches_a_merchant_from(self):
        # The desk's work list and the report have to share one definition of "whose rows these
        # are". A row with no link but a lane text is reachable from that lane's picker, so it
        # counts there; a linked row counts in the vertical its word belongs to, whatever lane text
        # the row itself still carries.
        word = CatalogCategory.objects.filter(section__key=FOOD).first()
        filed('Audit linked row', category=word.name if word else 'Audit nothing')
        loose = MasterProduct.objects.create(
            name='Audit loose row', brand='', category_name='Whatever', niche=FOOD, section=None)
        entry = entry_for()
        self.assertEqual(entry['rows'], 2)
        self.assertEqual(entry['live'], 2)
        self.assertFalse(MasterProduct.objects.filter(pk=loose.pk, section__isnull=False).exists())

    def test_a_retired_row_is_a_row_but_not_a_live_one(self):
        # Retiring takes a row off the shelf and leaves the filing behind. The line has to say both,
        # or a vertical reads as unfinished work when it is finished and switched off.
        filed('Audit live row')
        filed('Audit retired row', is_active=False)
        entry = entry_for()
        self.assertEqual(entry['rows'], 2)
        self.assertEqual(entry['live'], 1)

    def test_a_row_awaiting_a_lead_is_counted_as_pending(self):
        filed('Audit filed row', review_status='pending', is_active=False)
        self.assertEqual(entry_for()['pending'], 1)

    def test_an_empty_option_list_is_not_a_row_that_carries_sizes(self):
        # Every row filed before variants existed stores ``[]`` rather than null, so a count that
        # asked "is the column filled" would report the whole seeded catalogue as sized and tell a
        # lead the option work is done when nothing was ever filed.
        filed('Audit blank sizes', size_options=[], colour_options=None)
        filed('Audit null sizes', size_options=None, colour_options=None)
        sized = filed('Audit sized', size_options=[{'value': '20L', 'barcode': ''}])
        coloured = filed('Audit coloured', colour_options=[{'value': 'Nyekundu', 'barcode': ''}])
        entry = entry_for()
        self.assertEqual(entry['sized'], 2)
        self.assertEqual(entry['rows'], 4)
        self.assertTrue(sized.size_options)
        self.assertTrue(coloured.colour_options)

    def test_a_barcode_of_only_spaces_is_not_a_row_carrying_a_code(self):
        # The typing sheets leave codes blank, and a blank sometimes arrives as a space. Counting it
        # as coded is how a coverage figure claims boxes exist that no till can scan.
        filed('Audit spaced code', barcode='   ')
        filed('Audit real code', barcode=' 6291041500213 ')
        self.assertEqual(entry_for()['coded'], 1)


class CoverageShelfTests(TestCase):
    def setUp(self):
        self.section = food()
        self.row = filed('Audit ndoo')
        self.other = filed('Audit other row', brand='Sumitomo')

    def test_two_shops_carrying_one_row_taps_it_once_and_counts_two_shops(self):
        # The join that finds the shelves arrives at a row once per shop. Without distinct the row
        # reads as tapped twice, and the one number saying whether merchants use the catalogue at
        # all becomes bigger than the catalogue.
        for name in ('Duka A', 'Duka B'):
            shop, _, _ = make_shop(name)
            Product.objects.create(shop=shop, name='Ndoo', master_product=self.row, is_active=True)
        entry = entry_for()
        self.assertEqual(entry['tapped'], 1)
        self.assertEqual(entry['shops'], 2)

    def test_a_retired_shelf_stops_counting_as_a_shop_that_carries_it(self):
        shop, _, _ = make_shop('Duka A')
        Product.objects.create(shop=shop, name='Ndoo', master_product=self.row, is_active=True)
        Product.objects.create(shop=shop, name='Ndoo', master_product=self.other, is_active=False)
        entry = entry_for()
        self.assertEqual(entry['tapped'], 1)
        self.assertEqual(entry['shops'], 1)

    def test_a_word_only_named_in_text_is_still_without_a_row(self):
        # WP4's point is that a row follows its word, so "which words are empty" is a question about
        # the link. A row naming the word in text alone keeps its own spelling through a rename: the
        # report counts those rows on its own line, and this figure does not pretend they are filed.
        before = entry_for()
        word = CatalogCategory.objects.create(
            section=self.section, name='Audit bare word', name_sw='Neno la ukaguzi')
        named_only = filed('Audit text only', category='Audit bare word')
        self.assertFalse(named_only.category_id)
        self.assertEqual(entry_for()['wordsUnused'], before['wordsUnused'] + 1)

    def test_a_word_a_row_links_to_is_not_counted_unused(self):
        before = entry_for()
        word = CatalogCategory.objects.create(
            section=self.section, name='Audit held word', name_sw='Neno lililotumika')
        CatalogCategory.objects.create(
            section=self.section, name='Audit empty word', name_sw='Neno lisilotumika')
        self.assertEqual(entry_for()['wordsUnused'], before['wordsUnused'] + 2)
        row = filed('Audit linked once')
        row.category = word
        row.save()
        after = entry_for()
        self.assertEqual(after['wordsFiled'], before['wordsFiled'] + 2)
        self.assertEqual(after['wordsUnused'], before['wordsUnused'] + 1)
        self.assertEqual(MasterProduct.objects.get(pk=row.pk).category_id, word.pk)

    def test_an_open_ask_counts_against_the_vertical_it_asks_about(self):
        shop, _, _ = make_shop('Duka Asker')
        asked(self.row, shop, '45L')
        self.assertEqual(entry_for()['asksOpen'], 1)

    def test_two_shops_asking_the_same_size_in_two_spellings_are_one_thing_to_file(self):
        # One row, two shops, "45L" and "lita 45": the panel's number has to be the queue's length, or
        # a lead opens a lane that says two asks and finds one size to add.
        shop_a, _, _ = make_shop('Duka Speller A')
        shop_b, _, _ = make_shop('Duka Speller B')
        asked(self.row, shop_a, '45L')
        asked(self.row, shop_b, 'lita 45')
        self.assertEqual(entry_for()['asksOpen'], 1)
        lines = [line for line in catalog_asks('open') if line['sectionKey'] == FOOD]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['shops'], 2)

    def test_two_sizes_asked_for_are_two_things_to_file(self):
        shop, _, _ = make_shop('Duka Two Sizes')
        asked(self.row, shop, '45L')
        asked(self.row, shop, '60L')
        self.assertEqual(entry_for()['asksOpen'], 2)
        self.assertEqual(len([line for line in catalog_asks('open')
                              if line['sectionKey'] == FOOD]), 2)

    def test_a_lead_answered_ask_is_no_longer_open(self):
        # The figure the panel shows is the queue a curator still owes, so closing a line has to move
        # it. Before WP7 step 4 nothing could say this, which is how an ask sat unanswered forever.
        shop, _, _ = make_shop('Duka Answered')
        request = asked(self.row, shop, '45L')
        self.assertEqual(entry_for()['asksOpen'], 1)
        self.row.size_options = [{'value': '45L', 'barcode': ''}]
        self.row.save()
        closed, skipped = resolve_catalog_asks([str(request.pk)], 'answered', None,
                                               note='Filed as 45L.')
        self.assertEqual([len(closed), skipped], [1, []])
        self.assertEqual(entry_for()['asksOpen'], 0)
        self.assertEqual(CatalogEdit.objects.get(pk=request.pk).status, 'answered')

    def test_a_curator_edit_is_never_counted_as_an_ask(self):
        # A row filed by hand is not a question. Defaulting the state to open would put every edit in
        # the queue, and the desk would read a busy typing team as a catalogue full of complaints.
        log_catalog_edit(self.row, None, action='edited', before={}, after={'name': 'Ndoo'})
        self.assertEqual(entry_for()['asksOpen'], 0)
        self.assertEqual(CatalogEdit.objects.get(action='edited').status, '')


class CoverageTableTests(TestCase):
    def test_every_filed_vertical_gets_a_line_even_with_nothing_in_it(self):
        # The panel is a work list. A vertical that answers with no row is indistinguishable from one
        # that is finished, which is how a typing team gets pointed at a full lane.
        keys = set(CatalogSection.objects.filter(is_active=True).values_list('key', flat=True))
        entries = catalog_coverage()
        self.assertEqual({entry['key'] for entry in entries}, keys)
        empty = next(entry for entry in entries if entry['key'] == 'vehicles')
        self.assertEqual([empty['rows'], empty['live'], empty['tapped'], empty['asksOpen']],
                         [0, 0, 0, 0])

    def test_the_lines_come_back_in_panel_order(self):
        order = list(CatalogSection.objects.filter(is_active=True)
                     .order_by('sort_order', 'name').values_list('key', flat=True))
        self.assertEqual([entry['key'] for entry in catalog_coverage()], order)

    def test_the_table_is_read_in_a_fixed_number_of_queries(self):
        # One pass per thing counted, not one per vertical. Twelve lanes is cheap either way; the
        # number is pinned so that neither a thirteenth vertical nor a thousand rows can quietly
        # turn a panel open into a table scan per lane.
        filed('Audit ndoo')
        with self.assertNumQueries(4):
            catalog_coverage()

    def test_the_report_prints_the_same_line_the_desk_is_given(self):
        # The reason the counting lives in one function: a lead argues from the report, and the desk
        # has to hand them the same figures rather than a near miss.
        filed('Audit ndoo', barcode='6291041500213', size_options=[{'value': '20L', 'barcode': ''}])
        entry = entry_for()
        out = io.StringIO()
        call_command('audit_catalog_duplicates', '--coverage', stdout=out)
        label = (entry['nameSw'] or entry['name'])[:15]
        printed = [l for l in out.getvalue().splitlines() if l.strip().startswith(label)]
        self.assertEqual(len(printed), 1, f'{label} missing or repeated:\n{out.getvalue()}')
        # The vertical's own name is truncated and spaced, so the figures are the trailing columns.
        self.assertEqual(printed[0].split()[-8:],
                         [str(entry[key]) for key in ('rows', 'live', 'pending', 'tapped', 'coded',
                                                      'sized', 'wordsFiled', 'wordsUnused')])
        # The tripwire against a database that reads an empty option list or a spaced barcode
        # differently than the Python scan does — Postgres is the one that has to say this.
        self.assertIn('SQL and Python agree on codes and sizes here', out.getvalue())
