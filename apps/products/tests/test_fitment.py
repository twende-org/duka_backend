"""A fit as a row: this product, that thing, and the tree that places it.

Nothing else in the schema answers "what fits a Hiace" today — every model name in the rehearsal
database is typed inside ``size_options``, next to ``XL``, ``38T`` and ``A-32`` — so these tests own
the shape 1C will extract into. The tree is the part that can be gotten quietly wrong: a child that
survives its parent, or a make filed twice because both writers passed a Python check, is a fitment
list nobody trusts. The uniqueness rules are therefore asserted against the database, and the
uniqueness of the roots needs its own test, because a NULL parent is exactly what Postgres and
SQLite both decline to compare.

The read is pinned too, since a merchant's answer is built from it: asking for a make has to return
what was filed under its models, a row a lead rejected must never surface, and a product filed
against two siblings must arrive once.
"""
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.products.models import (
    CatalogSection, FitmentTarget, MasterProduct, MasterProductCompatibility,
)
from apps.products.selectors import fitment_descendants, products_fitting
from apps.products.tests.helpers import catalog


def fits(target, *products, **kwargs):
    """Links filed the way a curator files them, so a test reads as claims rather than rows."""
    return [MasterProductCompatibility.objects.create(master_product=row, fitment_target=target,
                                                      **kwargs) for row in products]


class FitmentTreeTests(TestCase):
    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')

    def test_a_row_files_under_a_make_and_carries_the_folded_key(self):
        bajaj = FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Bajaj')
        boxer = FitmentTarget.objects.create(section=self.vehicles, parent=bajaj,
                                             target_type='model', name='  Boxer  BM 150 ')
        self.assertEqual(list(bajaj.children.all()), [boxer])
        # Pinned as the literal string, because the ordering is the point: "Boxer BM 150" and
        # "150 BM Boxer" are one model, and a key that merely lowercased the typing would not know it.
        self.assertEqual(boxer.name_key, '150 bm boxer')
        # The spaces a typist leaves behind do not travel into the dropdown every curator opens.
        self.assertEqual(boxer.name, 'Boxer BM 150')
        self.assertEqual(str(boxer), 'Bajaj Boxer BM 150')

    def test_a_make_filed_twice_is_refused_by_the_database(self):
        # The root case is the one a bare constraint misses: both rows carry a NULL parent, which
        # Postgres and SQLite each treat as distinct from the other, so roots need their own rule.
        FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Toyota')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FitmentTarget.objects.create(section=self.vehicles, target_type='make', name=' toyota ')

    def test_the_same_name_under_two_makes_is_two_targets(self):
        # "GL" is a Toyota model and someone else's; refusing the second filing would be a rule
        # against reality, and the parent is what tells them apart.
        toyota = FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Toyota')
        benzing = FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Mercedes')
        FitmentTarget.objects.create(parent=toyota, target_type='model', name='GL')
        FitmentTarget.objects.create(parent=benzing, target_type='model', name='GL')
        self.assertEqual(FitmentTarget.objects.filter(name='GL').count(), 2)

    def test_the_same_model_typed_twice_under_one_make_is_refused(self):
        toyota = FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Toyota')
        FitmentTarget.objects.create(parent=toyota, target_type='model', name='Hiace')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FitmentTarget.objects.create(parent=toyota, target_type='model', name='HIACE')

    def test_a_make_removed_takes_its_branch_with_it(self):
        # A model with no make answers for nothing, and a second make spelled differently would then
        # own it silently — so the child and its compatibility rows go with the parent.
        bajaj = FitmentTarget.objects.create(section=self.vehicles, target_type='make', name='Bajaj')
        boxer = FitmentTarget.objects.create(parent=bajaj, target_type='model', name='Boxer')
        fits(boxer, catalog('Motorcycle Brake Shoe', brand='TVS'))
        bajaj.delete()
        self.assertEqual(FitmentTarget.objects.filter(name='Boxer').count(), 0)
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)


class CompatibilityTests(TestCase):
    def setUp(self):
        self.boxer = FitmentTarget.objects.create(target_type='model', name='Boxer')

    def test_one_product_can_claim_one_target_only_once(self):
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        fits(self.boxer, shoe)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                fits(self.boxer, shoe, fit_note='front')

    def test_a_product_deleted_from_the_catalogue_leaves_no_claim_behind(self):
        # The pair is nothing without both ends, so unlike ``brand_ref`` this is not a link that may
        # outlive its row — a fit pointing at a retired product is an answer the till cannot honour.
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        fits(self.boxer, shoe)
        shoe.delete()
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)

    def test_a_note_qualifies_a_fit_without_splitting_it(self):
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        link = fits(self.boxer, shoe, fit_note='front only, 2019 up')[0]
        self.assertTrue(link.fit_note.startswith('front only'))
        self.assertFalse(link.is_verified)


class ProductsFittingTests(TestCase):
    def setUp(self):
        self.bajaj = FitmentTarget.objects.create(target_type='make', name='Bajaj')
        self.boxer = FitmentTarget.objects.create(parent=self.bajaj, target_type='model',
                                                  name='Boxer')
        self.bm150 = FitmentTarget.objects.create(parent=self.boxer, target_type='model',
                                                  name='Boxer BM150')

    def test_asking_for_a_make_answers_for_what_was_filed_under_its_models(self):
        # A shop owner searches the bike on their gate. The fit was filed two levels down, because
        # that is the level the box states, so the read has to walk there rather than one step.
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        fits(self.boxer, shoe)
        fits(self.bm150, catalog('Clutch Cable', brand='TVS'))
        self.assertEqual(list(products_fitting(self.bajaj).values_list('name', flat=True)),
                         ['Clutch Cable', 'Motorcycle Brake Shoe'])

    def test_a_product_filed_under_two_siblings_arrives_once(self):
        # One shoe fitting Boxer and Boxer BM150 is one row on the merchant's screen, not the same
        # part offered twice — which is how a picker starts looking like two products.
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        fits(self.boxer, shoe)
        fits(self.bm150, shoe)
        self.assertEqual(products_fitting(self.bajaj).count(), 1)

    def test_a_row_a_lead_has_not_approved_never_surfaces(self):
        fits(self.boxer,
             catalog('Approved shoe', brand='TVS'),
             catalog('Pending shoe', brand='TVS', review_status='pending'),
             catalog('Rejected shoe', brand='TVS', review_status='rejected'))
        self.assertEqual(list(products_fitting(self.boxer).values_list('name', flat=True)),
                         ['Approved shoe'])

    def test_a_row_switched_out_of_the_catalogue_never_surfaces(self):
        fits(self.boxer, catalog('Live shoe', brand='TVS'),
             catalog('Retired shoe', brand='TVS', is_active=False))
        self.assertEqual(list(products_fitting(self.boxer).values_list('name', flat=True)),
                         ['Live shoe'])

    def test_a_target_switched_off_answers_with_nothing(self):
        fits(self.boxer, catalog('Motorcycle Brake Shoe', brand='TVS'))
        self.boxer.is_active = False
        self.boxer.save()
        self.assertEqual(products_fitting(self.boxer).count(), 0)
        # The make above it must not reach it either, or switching a model off hides nothing.
        self.assertEqual(list(products_fitting(self.bajaj)), [])
        self.assertNotIn(self.boxer.pk, fitment_descendants(self.bajaj))

    def test_a_fit_nobody_has_confirmed_yet_is_still_returned(self):
        # ``is_verified`` says a lead checked the pair. Waiting on it would make every answer empty
        # the week this opens, which reads to a merchant as an unstocked catalogue.
        shoe = catalog('Motorcycle Brake Shoe', brand='TVS')
        fits(self.boxer, shoe, is_verified=False)
        self.assertEqual(list(products_fitting(self.boxer)), [shoe])

    def test_a_target_that_is_not_in_the_tree_answers_with_nothing(self):
        self.assertEqual(list(products_fitting(None)), [])
        self.assertEqual(list(products_fitting(FitmentTarget(target_type='make', name='Unsaved'))), [])
