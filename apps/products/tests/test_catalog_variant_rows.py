"""Every size a row offers, written down as a row the database can be asked about (Build 3).

The option lists answered "what does this come in" and nothing else. A value inside JSON has no key, no
index and no constraint, so "which shelves stand on 30L" had no answer, and a typist could file ``20L``
beside ``20 litres`` as two sizes of one product with nothing to refuse them. This table holds one row
per bucket, and these tests hold the four things that make it safe to have:

* the mirror follows the JSON rather than replacing it — a value removed goes inactive, a value restored
  comes back as the *same row*, and a partial save touches nothing;
* the database refuses a bucket twice, on the fold rather than on the typing;
* the command that seeds the rows filed before the table existed writes nothing until told to, reports
  the words that are really vehicle models, and never moves one of them into the fits table by itself;
* a shop's tap still builds exactly the shelf row it built before any of this existed.
"""
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.catalog_fields import variant_key_part
from apps.products.models import (
    CatalogCategory, CatalogSection, FitmentTarget, MasterProduct, MasterProductCompatibility,
    MasterProductVariant, Product,
)
from apps.products.services import bulk_tap_to_add_products
from apps.products.tests.helpers import catalog, make_shop
from apps.users.models import User


def curator(username, *sections, lead=False):
    user = User.objects.create_user(username=username, email=f'{username}@example.com',
                                    is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


def sizes(*values):
    return [{'value': value, 'barcode': ''} for value in values]


def rows_of(row):
    """This product's variant rows as ``{(type, key): (value, barcode, active)}``."""
    return {(v.variant_type, v.value_key): (v.value, v.barcode, v.is_active)
            for v in MasterProductVariant.objects.filter(master_product=row)}


def keys_of(row):
    """The buckets a row currently offers — retired ones keep a row, so they are not in this list."""
    return sorted(key for key, entry in rows_of(row).items() if entry[2])


class VariantMirrorTests(TestCase):
    """The JSON lists stay what the doors write; this is what they are mirrored into."""

    def setUp(self):
        self.row = catalog('Ndoo', brand='Dawid', category='Buckets',
                           size_options=[{'value': '20L', 'barcode': '6181'},
                                         {'value': '30L', 'barcode': ''}],
                           colour_options=sizes('nyekundu'))

    def keys(self, row=None):
        return keys_of(row or self.row)

    def test_the_lists_a_row_is_filed_with_become_variant_rows(self):
        self.assertEqual(self.keys(), [('colour', 'nyekundu'), ('size', '20litre'), ('size', '30litre')])
        self.assertEqual(rows_of(self.row)[('size', '20litre')], ('20L', '6181', True))
        # The family's own code is not copied onto a size that has none: the mirror says which bucket
        # a code belongs to, and inventing a second claim would read as a box nobody printed.
        self.assertEqual(rows_of(self.row)[('size', '30litre')][1], '')

    def test_the_key_is_the_fold_the_shelf_match_already_runs_on(self):
        # "20 lita" is what the typist typed; the shelf's uniqueness rule reads "20litre". One fold for
        # both, or a shop ends up with two stock rows for one bucket and the mirror points at neither.
        self.row.size_options = sizes('20 lita', '50 litres')
        self.row.save()
        self.assertEqual(self.keys(), [('colour', 'nyekundu'), ('size', '20litre'), ('size', '50litre')])
        self.assertEqual(rows_of(self.row)[('size', '20litre')][0], '20 lita')

    def test_a_size_and_a_colour_are_kept_apart(self):
        self.row.size_options = sizes('nyekundu')
        self.row.save()
        self.assertIn(('size', 'nyekundu'), self.keys())
        self.assertIn(('colour', 'nyekundu'), self.keys())

    def test_removing_a_size_retires_it_and_restoring_it_gains_the_same_row(self):
        # A merchant may be stocked at 20L right now, so the row a shelf points at cannot vanish when a
        # curator tidies a list — and it must not be re-created either, or the same bucket accumulates a
        # new id on every edit and nothing can be asked about it across time.
        before = MasterProductVariant.objects.get(master_product=self.row, value='20L').pk
        self.row.size_options = sizes('30L')
        self.row.save()
        self.assertEqual(self.keys(), [('colour', 'nyekundu'), ('size', '30litre')])
        self.assertFalse(rows_of(self.row)[('size', '20litre')][2])
        self.row.size_options = [{'value': '20L', 'barcode': '6181'}, {'value': '30L', 'barcode': ''}]
        self.row.save()
        self.assertEqual(rows_of(self.row)[('size', '20litre')], ('20L', '6181', True))
        self.assertEqual(MasterProductVariant.objects.get(
            master_product=self.row, value_key='20litre').pk, before)

    def test_a_partial_save_leaves_the_mirror_alone(self):
        # Half the doors patch one column — a publish flips ``is_active``, a lead turns a row off. The
        # option lists were never in that write, so the mirror keeps the last full picture rather than
        # reading an empty attribute off a half-loaded object.
        MasterProduct.objects.filter(pk=self.row.pk).update(is_active=False)
        self.row.refresh_from_db()
        self.row.is_active = True
        self.row.save(update_fields=['is_active'])
        self.assertEqual(len(self.keys()), 3)

    def test_nothing_is_invented_from_a_name_or_a_spec(self):
        # A row filed "Ndoo 20L" before variants existed does hold a size in its name, but the lists are
        # the source and they are empty. Guessing a variant from a name would put a chip on a picker
        # that a merchant cannot restock, and the desk has no way to retire it.
        plain = catalog('Ndoo 20L', brand='Dawid', category='Buckets',
                        attributes={'size': '20L'})
        self.assertEqual(list(MasterProductVariant.objects.filter(master_product=plain)), [])

    def test_the_filing_door_syncs_without_being_told_to(self):
        food = CatalogSection.objects.get(key='food')
        word = CatalogCategory.objects.get(section=food, name='Cooking Oil')
        desk = APIClient()
        desk.force_authenticate(curator('mirror-typist', 'food'))
        created = desk.post('/api/v1/catalog/master-products/', {
            'name': 'Maji ya kupikia', 'brand': 'Tambarare', 'category': str(word.pk),
            'sizeOptions': ['5L', '20L'], 'colourOptions': ['buluu'],
        }, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        row = MasterProduct.objects.get(pk=created.data['id'])
        self.assertEqual(keys_of(row), [('colour', 'buluu'), ('size', '20litre'), ('size', '5litre')])

        edited = desk.patch(f"/api/v1/catalog/master-products/{row.pk}/",
                            {'sizeOptions': ['5L']}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(rows_of(row)[('size', '20litre')], ('20L', '', False))


class VariantUniquenessTests(TestCase):
    """The rule the JSON could never carry: one bucket, one row."""

    def setUp(self):
        self.row = catalog('Ndoo', brand='Dawid', category='Buckets')

    def file(self, kind, value, **extra):
        return MasterProductVariant.objects.create(
            master_product=self.row, variant_type=kind, value=value, **extra)

    def test_one_bucket_per_row_and_type_is_filed_once(self):
        self.file('size', '20L')
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                # Two spellings, one bucket: the key is the fold, so this is the duplicate that used to
                # reach a picker as two chips.
                self.file('size', '20 lita')
        self.assertEqual(MasterProductVariant.objects.filter(master_product=self.row).count(), 1)

    def test_the_same_word_on_two_products_is_two_rows(self):
        other = catalog('Ndoo kubwa', brand='Dawid', category='Buckets')
        self.file('size', '30L')
        other_row = MasterProductVariant.objects.create(
            master_product=other, variant_type='size', value='30 litres')
        self.assertEqual(other_row.value_key, '30litre')
        self.assertEqual(MasterProductVariant.objects.filter(value_key='30litre').count(), 2)

    def test_a_value_keeps_the_typists_spelling_and_loses_its_padding(self):
        row = self.file('size', '   UK   43   ')
        row.refresh_from_db()
        self.assertEqual(row.value, 'UK 43')
        self.assertEqual(row.value_key, variant_key_part('UK 43'))


class BackfillVariantsTests(TestCase):
    """Seeding the rows filed before the table existed — and what that walk refuses to decide."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        # Two products of one vertical naming the same van as a size: this is what the rehearsal
        # database actually holds, and the reason a migration could not simply copy the lists across.
        self.shoe = catalog('Ferodo Brake Shoe Set', brand='Ferodo', category='Brake Parts',
                            section=self.vehicles, size_options=sizes('Hiace', 'Prado', '30L'))
        self.filter = catalog('Bosch Oil Filter', brand='Bosch', category='Filters',
                              section=self.vehicles, size_options=sizes('Hiace', '275-19'))
        self.belt = catalog('Gates Fan Belt', brand='Gates', category='Belts',
                            section=self.vehicles, size_options=sizes('A-32', '275-19'))
        # Filed before the table existed: the mirror is what the save hook maintains, so empty it and
        # the command has a real job to do.
        MasterProductVariant.objects.all().delete()

    def run_command(self, *args):
        out = StringIO()
        call_command('backfill_variants', *args, stdout=out)
        return out.getvalue()

    def clear_approved_words(self):
        """Take the sizes the fitment mapping owns off the rows, leaving plain ones in their place.

        ``--apply`` refuses while ``Hiace`` and ``Prado`` are still sizes — the order the two backfills
        have to run in — so a test of the mirror itself starts from the state after the fitment step.
        """
        self.shoe.size_options = sizes('Kombi', 'Saloon', '30L')
        self.shoe.save()
        self.filter.size_options = sizes('Kombi', '275-19')
        self.filter.save()
        MasterProductVariant.objects.all().delete()

    def test_a_size_the_mapping_owns_stops_the_walk_until_the_fitment_is_filed(self):
        # Not a warning this time. ``Hiace`` filed as a variant is a van model in front of every shop
        # picker as a size, and the mirror is the one table nobody re-reads after it looks populated.
        with self.assertRaises(CommandError) as raised:
            self.run_command('--apply')
        self.assertIn('refused: 3 size(s) are fitment claims the mapping approved', str(raised.exception))
        self.assertIn('backfill_fitment --apply', str(raised.exception))
        self.assertEqual(MasterProductVariant.objects.count(), 0)
        # The dry run still reports the same order, because a curator deciding what to run needs the list.
        self.assertIn('are fitment claims the mapping approved', self.run_command())

    def test_a_dry_run_reports_and_writes_nothing(self):
        report = self.run_command()
        self.assertIn('DRY RUN', report)
        self.assertIn('3 row(s) name options', report)
        self.assertEqual(MasterProductVariant.objects.count(), 0)
        # The explicit flag is the same run, so a log can name the mode it was asked for.
        self.assertIn('DRY RUN', self.run_command('--dry-run'))
        self.assertEqual(MasterProductVariant.objects.count(), 0)

    def test_apply_files_every_value_the_lists_hold(self):
        self.clear_approved_words()
        self.run_command('--apply')
        self.assertEqual(sorted(rows_of(self.shoe)),
                         [('size', '30litre'), ('size', 'kombi'), ('size', 'saloon')])
        # The mirror is a mirror: even a value under review is filed, because a table that quietly
        # disagrees with the JSON is a table nobody can use.
        self.assertEqual(rows_of(self.filter)[('size', 'kombi')], ('Kombi', '', True))

    def test_apply_leaves_the_products_themselves_untouched(self):
        # A backfill that edited the catalogue in order to index it would rewrite ``updated_at`` on
        # every row and re-run the identity fold, so a curator's audit trail would show a change
        # nobody made.
        self.clear_approved_words()
        before = list(MasterProduct.objects.order_by('pk').values_list(
            'pk', 'size_options', 'colour_options', 'identity_key', 'updated_at'))
        self.run_command('--apply')
        after = list(MasterProduct.objects.order_by('pk').values_list(
            'pk', 'size_options', 'colour_options', 'identity_key', 'updated_at'))
        self.assertEqual(before, after)

    def test_a_word_used_as_a_size_across_products_is_reported_as_a_model(self):
        report = self.run_command()
        self.assertIn('Suspicious values (', report)
        self.assertIn('Ferodo Brake Shoe Set · Hiace', report)
        self.assertIn('as a size on 2 products', report)
        self.assertIn('Nothing above was moved into the fits table', report)
        # The promise of the whole command: nothing is moved into compatibility on a guess. A fit is a
        # curator's claim, filed against a tree that names the make above it.
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)
        self.assertEqual(FitmentTarget.objects.count(), 0)

    def test_a_word_the_fitment_tree_already_holds_is_named_with_the_door(self):
        FitmentTarget.objects.create(name='Boxer', target_type='model', section=self.vehicles)
        self.shoe.size_options = sizes('Boxer')
        self.shoe.save()
        report = self.run_command()
        self.assertIn('Ferodo Brake Shoe Set · Boxer', report)
        self.assertIn('Catalogue → Fitments', report)

    def test_a_size_two_products_genuinely_share_is_not_reported(self):
        # ``275-19`` is a tyre size and ``A-32`` is a belt code: both belong to more than one product
        # because they are dimensions, not vocabularies. A report full of these is how a curator stops
        # reading it, so the rule asks for a word rather than a count.
        report = self.run_command()
        self.assertNotIn('275-19', report)
        self.assertNotIn('A-32', report)
        self.assertIn('Hiace', report)

    def test_the_two_modes_refuse_to_be_asked_for_at_once(self):
        report = self.run_command('--apply', '--dry-run')
        self.assertIn('Choose one', report)
        self.assertEqual(MasterProductVariant.objects.count(), 0)

    def test_a_row_with_no_option_lists_is_left_out_of_the_count(self):
        catalog('Simu', brand='Tecno', category='Phones')
        report = self.run_command()
        self.assertIn('3 row(s) name options', report)


class ShelfVariantReadTests(TestCase):
    """What a shop's own product row says about the catalogue it came from."""

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Ndoo')
        self.row = catalog('Ndoo', brand='Dawid', category='Buckets', size_options=[
            {'value': '20L', 'barcode': '6181000000017'}, {'value': '30L', 'barcode': ''}],
            colour_options=sizes('nyekundu'))
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def tap(self, size, colour=''):
        return bulk_tap_to_add_products(self.shop, self.owner, self.branch, [{
            'master_product': self.row, 'variant': {'size': size, 'colour': colour},
            'selling_price': Decimal('3000'), 'quantity': 2,
        }])[0]

    def test_a_tap_builds_the_shelf_it_always_built(self):
        # Every variant column the catalogue gained, the price rules and the ledger aside, the row a
        # merchant gets has to be the row they got before: named after the size, coded with the size's
        # own code, stocked twice.
        shelf = self.tap('30L')
        # 30L was filed with no code of its own, so the shelf carries the family's — blank here, which is
        # what every row of this catalogue holds today and the reason a code index was needed.
        self.assertEqual([shelf.name, shelf.size, shelf.color, shelf.barcode],
                         ['Ndoo 30L', '30L', None, ''])
        self.assertEqual(shelf.master_product_id, self.row.pk)
        self.assertEqual(shelf.selling_price, Decimal('3000'))
        self.assertEqual(shelf.unit, 'pcs')
        again = self.tap('30L')
        self.assertEqual(again.pk, shelf.pk)

    def test_the_read_names_the_row_and_the_variant_the_shelf_is_stocked_at(self):
        shelf = self.tap('20L')
        listed = self.client.get('/api/v1/products/', {'shop_id': str(self.shop.pk)})
        self.assertEqual(listed.status_code, 200)
        hit = [row for row in listed.data['results'] if row['id'] == str(shelf.pk)]
        self.assertEqual(len(hit), 1)
        self.assertEqual(str(hit[0]['masterProductId']), str(self.row.pk))
        variant = MasterProductVariant.objects.get(master_product=self.row, value='20L')
        self.assertEqual(hit[0]['masterVariantId'], str(variant.pk))
        self.assertEqual(str(hit[0]['masterProduct']), str(self.row.pk))

    def test_the_size_row_decides_when_a_shelf_carries_both(self):
        # "30L, nyekundu" is one shelf of two dimensions, and the size is the one carrying its own box,
        # so that is the variant the shelf is pointed at. The colour answers only when no size was named.
        shelf = self.tap('20L', 'nyekundu')
        size_row = MasterProductVariant.objects.get(master_product=self.row, value='20L')
        self.assertEqual(self.client.get(f'/api/v1/products/{shelf.pk}/').data['masterVariantId'],
                         str(size_row.pk))
        colour_only = catalog('Kitambaa', brand='Dawid', category='Cloth',
                              size_options=[], colour_options=sizes('buluu'))
        line = Product.objects.create(shop=self.shop, name='Kitambaa buluu', color='buluu',
                                      master_product=colour_only)
        self.assertEqual(self.client.get(f'/api/v1/products/{line.pk}/').data['masterVariantId'],
                         str(MasterProductVariant.objects.get(
                             master_product=colour_only, value='buluu').pk))

    def test_a_merchants_own_product_carries_neither(self):
        own = Product.objects.create(shop=self.shop, name='Bara mchuzi', size='kubwa')
        read = self.client.get(f'/api/v1/products/{own.pk}/').data
        self.assertIsNone(read['masterProductId'])
        self.assertIsNone(read['masterVariantId'])

    def test_a_size_the_catalogue_retired_points_at_no_variant(self):
        shelf = self.tap('30L')
        self.row.size_options = sizes('20L')
        self.row.save()
        read = self.client.get(f'/api/v1/products/{shelf.pk}/').data
        self.assertEqual(str(read['masterProductId']), str(self.row.pk))
        self.assertIsNone(read['masterVariantId'])

    def test_a_product_patch_cannot_repoint_the_catalogue(self):
        # A shop role can send this endpoint anything. If a variant id were writable here, a merchant
        # could move their shelf onto a bucket the catalogue never filed — or onto another product's.
        shelf = self.tap('20L')
        other = catalog('Ndoo kubwa', brand='Dawid', category='Buckets', size_options=sizes('50L'))
        reply = self.client.patch(f'/api/v1/products/{shelf.pk}/', {
            'masterProductId': str(other.pk),
            'masterVariantId': str(MasterProductVariant.objects.get(
                master_product=other, value='50L').pk),
        }, format='json')
        self.assertEqual(reply.status_code, 200, reply.data)
        shelf.refresh_from_db()
        self.assertEqual(shelf.master_product_id, self.row.pk)
        self.assertEqual(self.client.get(f'/api/v1/products/{shelf.pk}/').data['masterVariantId'],
                         str(MasterProductVariant.objects.get(
                             master_product=self.row, value='20L').pk))
