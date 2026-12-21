"""A shelf's size and colour as a key, and the table refusing one bucket twice.

``Product.size`` keeps the rep's spelling because a receipt should read the way the shop typed it,
and the fold that decides whether a tap restocks a shelf or builds a twin of it used to run in
Python, once per shelf of the family per line of a bulk tap. Right, and slow — and it left the answer
with no shape a rule could sit on, so nothing anywhere refused a shop holding two rows of stock for
one bucket.

These tests hold both halves of what replaced it. The folded columns, written by the row's own
``save()``: the matching behaviour untouched, spellings and all, because a rewrite that answered from
a column nobody filled would silently start twins again. Then the rule over them, which is the part
that turns "the tap usually finds the right line" into "a second line cannot be written" — including
the two doors that have to say the refusal in words rather than as a server error, and the audit
count that has to keep telling the truth once the rule makes its own obvious case impossible.
"""
import importlib
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.apps import apps as global_apps
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations import AddConstraint, RunPython
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.catalog_fields import variant_key_part
from apps.products.models import Inventory, Product
from apps.products.services import bulk_tap_to_add_products
from apps.products.tests.helpers import catalog, make_shop

shelf_keys = importlib.import_module('apps.products.migrations.0034_shelf_variant_keys')
shelf_rule = importlib.import_module('apps.products.migrations.0035_shelf_line_uniqueness')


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
    """What the coverage scan says about one bucket held twice, now that the rule exists.

    The rule refuses a twin written through ``save()``, so the twin left for the scan to find is the
    one the rule is blind to: a row whose stored key fell behind the words on it, which is how a
    restore, a raw write or a stray ``update()`` puts two live lines on one bucket anyway. A scan
    that grouped on the stored keys reads a clean table for that shop, and the till still counts the
    buckets twice.
    """

    SPLIT = 'Shelves holding one catalogue row and variant twice: '
    DRIFT = 'Shelves whose stored key disagrees with their own words: '

    def run_scan(self, *args):
        buffer = StringIO()
        call_command('audit_catalog_duplicates', *args, stdout=buffer)
        return buffer.getvalue()

    def shelf(self, shop, row, **kwargs):
        return Product.objects.create(shop=shop, master_product=row, name='Ndoo', **kwargs)

    def drift(self, product, **columns):
        """Move a column behind ``save()``, which is the only way a key stops matching its words."""
        Product.objects.filter(pk=product.pk).update(**columns)

    def test_one_bucket_on_two_lines_is_counted_even_when_the_keys_differ(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        twin = self.shelf(shop, row, size='45L')
        # A legal second bucket until somebody retypes its words and leaves the key behind: the rule
        # reads the key, so this pair is exactly the split it cannot refuse.
        self.drift(twin, size='20 litres')
        output = self.run_scan('--coverage')
        self.assertIn(self.SPLIT + '1', output)
        self.assertIn(self.DRIFT + '1', output)
        self.assertIn('"Ndoo" x2', output)

    def test_the_other_size_of_the_same_bucket_is_not_a_split(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        self.shelf(shop, row, size='30L')
        self.assertIn(self.SPLIT + '0', self.run_scan('--coverage'))

    def test_the_same_bucket_in_two_shops_is_not_a_split(self):
        corner, _, _ = make_shop('Phone Corner')
        duka, _, _ = make_shop('Duka la Pili')
        row = bucket()
        self.shelf(corner, row, size='20L')
        self.shelf(duka, row, size='20L')
        self.assertIn(self.SPLIT + '0', self.run_scan('--coverage'))

    def test_a_retired_twin_is_not_counted_because_no_till_sees_it(self):
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        self.shelf(shop, row, size='20L')
        self.shelf(shop, row, size='20L', is_active=False)
        self.assertIn(self.SPLIT + '0', self.run_scan('--coverage'))

    def test_a_key_that_was_never_written_is_reported_as_drift(self):
        # The split count only means anything if the keys are real, and an empty key beside a
        # spelled-out size is the shape of a table where the backfill never ran.
        shop, _branch, _owner = make_shop('Duka la Ndoo')
        row = bucket()
        product = self.shelf(shop, row, size='20L')
        self.drift(product, size_key='')
        output = self.run_scan('--coverage')
        self.assertIn(self.DRIFT + '1', output)
        self.assertIn(self.SPLIT + '0', output)

    def test_a_shelf_tapped_by_the_service_reads_clean_on_both_lines(self):
        shop, branch, owner = make_shop('Duka la Ndoo')
        row = bucket()
        bulk_tap_to_add_products(shop, owner, branch, [
            {'master_product': row, 'variant': {'size': '20L'}, 'quantity': 1,
             'selling_price': Decimal('3000')}])
        output = self.run_scan('--coverage')
        self.assertIn(self.SPLIT + '0', output)
        self.assertIn(self.DRIFT + '0', output)


class ShelfLineRuleTests(TestCase):
    """The table refusing one bucket twice, which is the whole point of the keys.

    The tap has aimed at the right line for a while; aiming is not promising. These are the writes
    a promise has to cover — a differently spelled twin, the same family carried twice with nothing
    named, and the two states that must stay legal: a re-tap after a soft delete, and a merchant's
    own product with no catalogue row behind it.
    """

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Ndoo')
        self.row = bucket()

    def shelf(self, **kwargs):
        return Product.objects.create(
            shop=self.shop, master_product=self.row, name='Ndoo', **kwargs)

    def test_a_second_line_for_one_bucket_is_refused_by_the_table(self):
        self.shelf(size='20L')
        with self.assertRaises(IntegrityError):
            self.shelf(size='20 litres')

    def test_a_colour_spelled_differently_is_the_same_line(self):
        self.shelf(size='20L', color='nyekundu')
        with self.assertRaises(IntegrityError):
            self.shelf(size='20 litre', color='Nyekundu ')

    def test_a_family_carried_twice_with_nothing_named_is_refused_too(self):
        # Chip-less families are every electronics row in production, and two unnamed lines for one
        # phone split its stock just as a 20L bucket does.
        self.shelf()
        with self.assertRaises(IntegrityError):
            self.shelf()

    def test_the_other_size_colour_and_shop_stay_legal(self):
        self.shelf(size='20L')
        self.shelf(size='30L')
        self.shelf(size='20L', color='nyekundu')
        other, _, _ = make_shop('Duka la Pili')
        Product.objects.create(shop=other, master_product=self.row, name='Ndoo', size='20L')
        self.assertEqual(Product.objects.filter(master_product=self.row).count(), 4)

    def test_a_line_retired_then_tapped_again_starts_fresh(self):
        first = self.shelf(size='20L')
        Product.objects.filter(pk=first.pk).update(is_active=False)
        again = self.shelf(size='20L')
        self.assertNotEqual(again.pk, first.pk)

    def test_a_merchants_own_product_is_outside_the_rule(self):
        # No catalogue row behind it, so there is nothing here for it to be a twin of — a shop can
        # type "Ndoo" as many times as it likes, the way it always could.
        Product.objects.create(shop=self.shop, name='Ndoo', size='20L')
        Product.objects.create(shop=self.shop, name='Ndoo', size='20L')
        self.assertEqual(Product.objects.filter(master_product__isnull=True).count(), 2)

    def test_the_gate_passes_a_table_the_rule_keeps_clean(self):
        self.shelf(size='20L')
        self.shelf(size='30L')
        self.assertIsNone(shelf_rule.assert_no_split_shelves(global_apps, None))
        # The state it exists to catch is a table written before the rule landed, which the rule
        # itself now makes unwritable — so what the gate is really checked against here is the
        # drifted pair above: two lines a merchant reads as one bucket, with keys the rule trusts.
        twin = self.shelf(size='45L')
        Product.objects.filter(pk=twin.pk).update(size='20 litres')
        self.assertIsNone(shelf_rule.assert_no_split_shelves(global_apps, None))

    def test_the_gate_names_the_shop_and_bucket_it_caught(self):
        # The gate exists for a table that already holds a split, and since the rule landed that state
        # cannot be written at all — ``update()`` meets the index just as ``save()`` does, which is
        # the rule working. So the index comes off first, the way it was off on the night of the
        # deploy, and goes back on so every other test here still meets a guarded table.
        self.shelf(size='20L')
        with connection.cursor() as cursor:
            cursor.execute('DROP INDEX uniq_shelf_line_per_shop_row_and_variant')
        twin = self.shelf(size='20 litres')
        self.assertEqual(twin.size_key, '20litre')
        self.addCleanup(self._rehang_rule, twin)
        with self.assertRaises(RuntimeError) as ctx:
            shelf_rule.assert_no_split_shelves(global_apps, None)
        self.assertIn('Duka la Ndoo holds Ndoo as "20litre" on 2 live lines', str(ctx.exception))
        # Four column names and a uuid fix nobody's shelf; a deploy held by this has to read as an
        # instruction from the log alone.
        self.assertNotIn(str(self.row.pk), str(ctx.exception))
        self.assertIn('audit_catalog_duplicates', str(ctx.exception))
        # Put the guard back and prove it holds, since every test after this one assumes a guarded
        # table and a silently dropped index would let them all pass for nothing. The savepoint is
        # the same one the tap writes under, so a refused twin leaves the test's transaction usable.
        self._rehang_rule(twin)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.shelf(size='20 litre')

    def test_the_gate_runs_inside_the_migration_that_adds_the_rule(self):
        # Calling the check from a test proves it reads the table; only this proves a deploy runs it.
        # Without the ordering the failure mode is the database's own — a constraint added over rows
        # that collide, reported as four column names, with the containers already half started.
        guarded = [op for op in shelf_rule.Migration.operations if isinstance(op, RunPython)]
        self.assertEqual([op.code for op in guarded], [shelf_rule.assert_no_split_shelves])
        added = [op for op in shelf_rule.Migration.operations if isinstance(op, AddConstraint)]
        self.assertEqual(len(added), 1)
        self.assertLess(shelf_rule.Migration.operations.index(guarded[0]),
                        shelf_rule.Migration.operations.index(added[0]))

    @staticmethod
    def _rehang_rule(twin=None):
        # The twin goes first: building the index checks the rows already on the table, and the split
        # is precisely what it refuses — the same reason the migration cannot simply be re-run here.
        if twin is not None:
            # Retired, not deleted — the instruction the gate itself prints, and the partial index's own
            # condition is what excludes it, so this proves the exemption and the rebuild at once.
            Product.objects.filter(pk=twin.pk).update(is_active=False)
        with connection.cursor() as cursor:
            cursor.execute('DROP INDEX IF EXISTS uniq_shelf_line_per_shop_row_and_variant')
            if connection.vendor == 'postgresql':
                # Django builds Postgres foreign keys ``DEFERRABLE INITIALLY DEFERRED``, so every write
                # this transaction made is still waiting for its check at commit, and an index build over
                # the table is refused until those events run. SQLite has no such statement.
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            cursor.execute(
                'CREATE UNIQUE INDEX "uniq_shelf_line_per_shop_row_and_variant" ON "products_product" '
                '("shop_id", "master_product_id", "size_key", "colour_key") '
                # The bare column, not ``= 1``: SQLite stores a boolean as an integer and Postgres has a
                # real boolean, so the comparison is the thing that runs on one engine and not the other.
                'WHERE ("is_active" AND NOT ("master_product_id" IS NULL))')


class TwinRefusalDoorTests(TestCase):
    """The two doors a person is standing at when the rule fires, and what they are told.

    A rep and a merchant can each be the second writer: the tap locks the shop, a product-form edit
    does not, so a bucket retyped while a tap lands collides with the line that got there first. Both
    have to be answered with the line to go back to, because a database constraint message names four
    columns and no product.
    """

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Ndoo')
        self.row = bucket()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def line(self, name, **kwargs):
        return Product.objects.create(shop=self.shop, master_product=self.row, name=name, **kwargs)

    def test_the_product_form_names_the_line_to_edit(self):
        self.line('Ndoo 20L', size='20L')
        twin = self.line('Ndoo 45L', size='45L')
        response = self.client.patch(f'/api/v1/products/{twin.id}/',
                                     {'size': '20 litres'}, format='json')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('"Ndoo 20L" is already one line on this shelf', str(response.data))
        twin.refresh_from_db()
        self.assertEqual(twin.size, '45L')

    def test_the_tap_answers_the_same_way_when_its_look_up_loses(self):
        # The tap checks what the shop carries and then writes, so anything that lands between those
        # two statements is the twin it could not have seen — which is what the rule is for.
        first = self.line('Ndoo 20L', size='20L')
        with patch('apps.products.services._carried_variant', return_value=None):
            with self.assertRaises(ValidationError) as ctx:
                bulk_tap_to_add_products(self.shop, self.owner, self.branch, [
                    {'master_product': self.row, 'variant': {'size': '20L'}, 'quantity': 3,
                     'selling_price': Decimal('3000')}])
        self.assertIn('"Ndoo 20L" is already one line on this shelf', str(ctx.exception))
        # Refused out loud, and the batch still rolls back whole: a rep told one line failed must
        # not find the rest of the order stocked behind the message.
        self.assertEqual(Product.objects.filter(master_product=self.row).count(), 1)
        self.assertEqual(Inventory.objects.filter(product=first).count(), 0)

    def test_an_edit_that_means_the_same_line_is_still_allowed(self):
        # The row being saved must not collide with itself: correcting "20 Litres" to "20L" is the
        # ordinary tidy-up the merchant is being asked to do.
        shelf = self.line('Ndoo 20L', size='20 Litres')
        response = self.client.patch(f'/api/v1/products/{shelf.id}/', {'size': '20L'},
                                     format='json')
        self.assertEqual(response.status_code, 200, response.data)
        shelf.refresh_from_db()
        self.assertEqual(shelf.size, '20L')
