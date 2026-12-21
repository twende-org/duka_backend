"""A shelf's size and colour as a key the database can hold a rule on.

``Product.size`` keeps the rep's spelling because a receipt should read the way the shop typed it,
and the fold that decides whether a tap restocks a shelf or builds a twin of it has always run on
both sides. That was right and slow — every shelf of the family read and folded in Python once per
line of a bulk tap — and it left the answer with no shape a rule could sit on, so nothing anywhere
refused a shop that ended up holding two rows of stock for one bucket.

These are the folded columns, written by the row's own ``save()`` and read by the tap. The tests
hold the two halves of that trade: the matching behaviour is untouched, spellings and all, and a
rewrite that answered from a column nobody filled would silently start twins again — so the
backfill, and the audit count that has to read clean before a uniqueness rule lands, are pinned too.
"""
import importlib
from decimal import Decimal
from io import StringIO

from django.apps import apps as global_apps
from django.core.management import call_command
from django.test import TestCase

from apps.products.catalog_fields import variant_key_part
from apps.products.models import Inventory, Product
from apps.products.services import bulk_tap_to_add_products
from apps.products.tests.helpers import catalog, make_shop

shelf_keys = importlib.import_module('apps.products.migrations.0034_shelf_variant_keys')


def bucket(name='Ndoo', **kwargs):
    """A family row in two sizes and one colour, the 30L carrying a printed code."""
    return catalog(name, brand='Dawid', category='Buckets', size_options=[
        {'value': '20L', 'barcode': ''},
        {'value': '30L', 'barcode': '6181000000017'},
    ], colour_options=[{'value': 'nyekundu', 'barcode': ''}], **kwargs)


class KeyedOnSaveTests(TestCase):
    def setUp(self):
        self.shop, _branch, _owner = make_shop('Duka la Ndoo')

    def test_a_shelf_writes_both_halves_of_its_key(self):
        product = Product.objects.create(shop=self.shop, name='Ndoo', size='30 Litres',
                                         color='Nyekundu ')
        self.assertEqual(product.size_key, variant_key_part('30L'))
        self.assertEqual(product.colour_key, 'nyekundu')

    def test_a_shelf_with_no_variant_is_keyed_blank_not_null(self):
        # Blank rather than NULL so the tap's query and a uniqueness rule both see one
        # spelling of "this shop never named a variant", which is every row they shipped with.
        product = Product.objects.create(shop=self.shop, name='Maji Safi')
        self.assertEqual((product.size_key, product.colour_key), ('', ''))

    def test_clearing_the_spelling_clears_the_key(self):
        product = Product.objects.create(shop=self.shop, name='Ndoo', size='20L')
        product.size = ''
        product.save()
        product.refresh_from_db()
        self.assertEqual(product.size_key, '')

    def test_two_spellings_of_one_bucket_key_the_same(self):
        # The whole reason the columns exist: "20 Litres" on the shelf and the "20L" a rep taps
        # are one bucket, and a fold written twice — once in the tap, once in the rule — is how a
        # shop ends up with two rows that disagree about which one is the 20L.
        self.assertEqual(variant_key_part('20 Litres'), variant_key_part(' lita 20 '))
        self.assertEqual(variant_key_part('20L'), variant_key_part('20l'))
        self.assertNotEqual(variant_key_part('20L'), variant_key_part('30L'))


class TapMatchesOnKeysTests(TestCase):
    """Every match the Python loop made has to survive being a query, spellings included."""

    def setUp(self):
        self.row = bucket()
        self.shop, self.branch, self.owner = make_shop('Duka la Ndoo')

    def tap(self, variant=None, quantity=1, master=None):
        return bulk_tap_to_add_products(self.shop, self.owner, self.branch, [
            {'master_product': master or self.row, 'variant': variant or {},
             'quantity': quantity, 'selling_price': Decimal('3000')}])

    def carried(self):
        return list(Product.objects.filter(shop=self.shop, master_product=self.row)
                    .order_by('created_at'))

    def test_a_size_only_tap_reaches_a_shelf_that_also_carries_a_colour(self):
        # A blank half asks nothing of the shelf: the rep's question is "do I stock a 30L here",
        # and answering it with a second bucket that happens to be colourless is how one product
        # lands on the shelf twice.
        first = self.tap({'size': '30L', 'colour': 'nyekundu'})[0]
        self.assertEqual(self.tap({'size': '30L'})[0].id, first.id)
        self.assertEqual(len(self.carried()), 1)

    def test_a_colour_only_tap_finds_the_shelf_of_that_colour(self):
        first = self.tap({'size': '20L', 'colour': 'nyekundu'})[0]
        self.assertEqual(self.tap({'colour': ' Nyekundu'}, quantity=3)[0].id, first.id)
        self.assertEqual(len(self.carried()), 1)

    def test_two_sizes_of_one_row_still_make_two_shelves(self):
        self.tap({'size': '20L'})
        self.tap({'size': '30L'})
        self.assertEqual([product.size for product in self.carried()], ['20L', '30L'])

    def test_a_tap_naming_no_variant_stocks_the_one_shelf_the_family_has(self):
        # Every electronics row is this shape, and it is the case the keyed query must not
        # disturb: no chips filed, so the family's own shelf is the answer however it is spelled.
        first = self.tap()[0]
        self.assertEqual(self.tap(quantity=2)[0].id, first.id)
        self.assertEqual(len(self.carried()), 1)

    def test_a_shelf_the_merchant_spelled_after_the_tap_is_still_theirs_to_restock(self):
        # The merchant edits "30L" to "30 Litre" on the product form. The key moves with the
        # save, so the next tap still finds that shelf instead of starting a twin beside it.
        first = self.tap({'size': '30L'})[0]
        first.size = '30 Litre'
        first.save()
        self.assertEqual(self.tap({'size': '30 litres'}, quantity=4)[0].id, first.id)
        self.assertEqual(len(self.carried()), 1)
        # One shelf means one row of stock: the split's whole cost is a till that counts the
        # same five buckets twice and cannot tell which of the two rows a sale came off.
        self.assertEqual(
            [inventory.quantity for inventory in
             Inventory.objects.filter(product=first, branch=self.branch)], [5])

    def test_a_hand_typed_shelf_meets_the_tap_that_means_it(self):
        # A shelf typed on the product form yesterday, before the catalogue grew sizes, and a rep
        # tapping the 20L chip today. Compared as typed those are two rows of stock for one
        # bucket, and the till then counts the same buckets twice.
        shelf = Product.objects.create(shop=self.shop, master_product=self.row, name='Ndoo',
                                       size='20 Litres', unit='pcs')
        tapped = self.tap({'size': '20L'})[0]
        self.assertEqual(tapped.id, shelf.id)
        self.assertEqual(len(self.carried()), 1)
        # And it keeps the words the shop typed, because these are what the receipt prints.
        tapped.refresh_from_db()
        self.assertEqual(tapped.size, '20 Litres')

    def test_a_retired_shelf_is_not_restocked(self):
        first = self.tap({'size': '20L'})[0]
        Product.objects.filter(pk=first.pk).update(is_active=False)
        self.assertNotEqual(self.tap({'size': '20L'})[0].id, first.id)

    def test_a_shelf_of_another_family_is_never_the_match(self):
        twin = bucket(name='Ndoo Twin')
        first = self.tap({'size': '20L'})[0]
        other = self.tap({'size': '20L'}, master=twin)[0]
        self.assertNotEqual(other.id, first.id)
        self.assertEqual(other.master_product_id, twin.pk)


class BackfillTests(TestCase):
    def setUp(self):
        self.shop, _branch, _owner = make_shop('Duka la Ndoo')

    def keyed(self):
        return sorted((p.pk, p.size_key, p.colour_key) for p in Product.objects.all())

    def test_a_shelf_written_before_the_columns_gets_keyed(self):
        product = Product.objects.create(shop=self.shop, name='Ndoo', size='20 Litres')
        # ``update()`` skips save(), which is the only way a row can be unkeyed once the
        # columns exist — and it is exactly the shape of the table on the day this deploys.
        Product.objects.filter(pk=product.pk).update(size_key='', colour_key='')
        shelf_keys.backfill_variant_keys(global_apps, None)
        product.refresh_from_db()
        self.assertEqual(product.size_key, variant_key_part('20L'))
        self.assertEqual(product.colour_key, '')

    def test_it_can_run_twice_without_changing_the_answer(self):
        Product.objects.create(shop=self.shop, name='Ndoo', size='30L', color='nyekundu')
        Product.objects.create(shop=self.shop, name='Maji Safi')
        shelf_keys.backfill_variant_keys(global_apps, None)
        before = self.keyed()
        shelf_keys.backfill_variant_keys(global_apps, None)
        self.assertEqual(before, self.keyed())

    def test_the_reverse_clears_and_re_applying_fills(self):
        Product.objects.create(shop=self.shop, name='Ndoo', size='30L')
        shelf_keys.backfill_variant_keys(global_apps, None)
        shelf_keys.clear_variant_keys(global_apps, None)
        self.assertEqual([p.size_key for p in Product.objects.all()], [''])
        shelf_keys.backfill_variant_keys(global_apps, None)
        self.assertEqual(Product.objects.get().size_key, variant_key_part('30L'))


class ShelfSplitAuditTests(TestCase):
    """What the coverage scan has to say before a uniqueness rule can go live on these.

    The rule is the one thing this whole package wants, and adding it over shops that already
    split a shelf fails inside ``migrate`` with the containers not yet started. So the count runs
    first, and it has to be honest: a 20L and a 30L are not a split, and a clean table reads zero
    rather than printing nothing.
    """

    def run_scan(self, *args):
        buffer = StringIO()
        call_command('audit_catalog_duplicates', *args, stdout=buffer)
        return buffer.getvalue()

    def shelf(self, shop, row, **kwargs):
        return Product.objects.create(shop=shop, master_product=row, name='Ndoo', **kwargs)

    def test_two_live_rows_for_one_bucket_are_counted_as_a_split(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        self.shelf(shop, row, size='20 litres')
        self.assertIn('Shelves holding one catalogue row and variant twice: 1',
                      self.run_scan('--coverage'))

    def test_the_other_size_of_the_same_bucket_is_not_a_split(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        self.shelf(shop, row, size='30L')
        self.assertIn('Shelves holding one catalogue row and variant twice: 0',
                      self.run_scan('--coverage'))

    def test_the_same_bucket_in_two_shops_is_not_a_split(self):
        corner, _, _ = make_shop('Phone Corner')
        duka, _, _ = make_shop('Duka la Pili')
        row = bucket()
        self.shelf(corner, row, size='20L')
        self.shelf(duka, row, size='20L')
        self.assertIn('Shelves holding one catalogue row and variant twice: 0',
                      self.run_scan('--coverage'))

    def test_a_retired_twin_is_not_counted_because_no_till_sees_it(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        Product.objects.filter(pk=self.shelf(shop, row, size='20L').pk).update(is_active=False)
        self.assertIn('Shelves holding one catalogue row and variant twice: 0',
                      self.run_scan('--coverage'))

    def test_a_shelf_whose_key_was_never_written_says_so(self):
        # The count above is only honest if the keys are real, and an empty key beside a
        # spelled-out size is the shape of a table where the migration never ran.
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        product = self.shelf(shop, row, size='20L')
        Product.objects.filter(pk=product.pk).update(size_key='')
        self.assertIn('Shelves naming a size with no key written for it: 1',
                      self.run_scan('--coverage'))

    def test_a_shelf_tapped_by_the_service_is_keyed_so_the_audit_reads_clean(self):
        shop, branch, owner = make_shop('Duka la Ndoo')
        row = bucket()
        bulk_tap_to_add_products(shop, owner, branch, [
            {'master_product': row, 'variant': {'size': '20L'}, 'quantity': 1,
             'selling_price': Decimal('3000')}])
        output = self.run_scan('--coverage')
        self.assertIn('Shelves holding one catalogue row and variant twice: 0', output)
        self.assertIn('Shelves naming a size with no key written for it: 0', output)
