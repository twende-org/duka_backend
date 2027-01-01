"""Checking a fit rather than typing one — the desk door on ``MasterProductCompatibility.is_verified``.

A claim answers a customer the moment a shop stocks the row: ``?fits=Hiace`` reads the pair with no
review gate, on purpose, because a lead's backlog must not empty a shelf. That makes this queue the one
place a wrong "fits" is caught, and until now it had no surface — a claim was typed at the filing form
and never looked at again, with no record of who decided it either.

So the tests own three things: who sees the queue (their own verticals, and a lead's read of all of
them), that a tap flips the pair and the queue stops showing it, and that the flip is attributable —
the same person and moment a payout dispute reads out of ``CatalogEdit``. The row itself is *not*
touched here, which is pinned too: confirming a fit is not a licence to republish somebody's typing.
"""
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.core.catalog_policy import writes_left_today
from apps.products.models import (
    CatalogCategory, CatalogEdit, CatalogSection, MasterProduct, MasterProductCompatibility,
)
from apps.products.tests.helpers import catalog, filed_fits
from apps.products.tests.test_catalog_curation_api import curator, person
from django.test import TestCase

QUEUE = '/api/v1/catalog/fitment-claims/'


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class FitmentVerificationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.electronics = CatalogSection.objects.get(key='electronics')
        self.food = CatalogSection.objects.get(key='food')
        self.hiace = filed_fits(self.vehicles, 'Toyota', 'Hiace')
        self.a15 = filed_fits(self.electronics, 'Samsung', 'Galaxy A15', kinds=('make', 'device'))
        self.a05 = filed_fits(self.electronics, 'Samsung', 'Galaxy A05', kinds=('make', 'device'))
        self.shoe = catalog('Hiace Brake Shoe', brand='Bosch', category='Brake Parts',
                            niche='vehicles')
        self.cable = catalog('Type-C Cable', brand='Anker', category='Cables', niche='electronics')
        self.guard = catalog('Tempered Screen Guard', brand='Ferimon', category='Screen Guards',
                             niche='electronics')
        # Two of the three claims are waiting on a judgement and one is already settled, so a queue
        # test cannot pass by showing everything or nothing.
        self.claim = MasterProductCompatibility.objects.create(
            master_product=self.shoe, fitment_target=self.hiace)
        self.phone_claim = MasterProductCompatibility.objects.create(
            master_product=self.guard, fitment_target=self.a05)
        self.done = MasterProductCompatibility.objects.create(
            master_product=self.cable, fitment_target=self.a15, is_verified=True)
        self.bike_desk = curator('bike-curator', 'vehicles')
        self.phone_desk = curator('phone-curator', 'electronics')
        self.grocer = curator('grocery-curator', 'food')
        self.lead = curator('fleet-lead', 'vehicles', lead=True)
        self.merchant = person('shop-owner')
        self.root = person('root', is_superuser=True)

    def decide(self, user, claim, **body):
        return client_for(user).post(f'{QUEUE}{claim.pk}/verify/', body, format='json')

    def queue(self, user, **params):
        return client_for(user).get(QUEUE, params)


class QueueReadTests(FitmentVerificationTests):
    def test_the_queue_names_the_part_the_maker_and_the_whole_fit(self):
        response = self.queue(self.bike_desk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([claim['id'] for claim in response.json()['claims']], [str(self.claim.pk)])
        claim = response.json()['claims'][0]
        # "fits Hiace" is not judgeable. A brake shoe and a fuel filter both claim a Hiace, and the
        # branch is what tells a make's model from another make's.
        self.assertEqual(claim['fitPath'], 'Toyota > Hiace')
        self.assertEqual(claim['rowName'], 'Bosch Hiace Brake Shoe')
        self.assertEqual(claim['brand'], 'Bosch')
        self.assertEqual(claim['sectionKey'], 'vehicles')
        self.assertFalse(claim['verified'])
        self.assertEqual(response.json()['unverified'], 1)

    def test_a_confirmed_fit_leaves_the_queue(self):
        self.assertEqual(
            sorted(claim['id'] for claim in self.queue(self.lead).json()['claims']),
            sorted([str(self.claim.pk), str(self.phone_claim.pk)]))
        self.assertEqual(self.decide(self.bike_desk, self.claim, verified=True).status_code, 200)
        remaining = self.queue(self.lead).json()
        self.assertEqual([claim['id'] for claim in remaining['claims']], [str(self.phone_claim.pk)])
        self.assertEqual(remaining['unverified'], 1)
        # It is still readable, so a second opinion can find what was already decided.
        checked = self.queue(self.lead, status='verified').json()['claims']
        self.assertEqual(sorted(claim['id'] for claim in checked),
                         sorted([str(self.claim.pk), str(self.done.pk)]))

    def test_each_lane_sees_only_its_own_claims(self):
        self.assertEqual([claim['id'] for claim in self.queue(self.phone_desk).json()['claims']],
                         [str(self.phone_claim.pk)])
        self.assertEqual([claim['id'] for claim in self.queue(self.grocer).json()['claims']], [])
        # A settled claim is not "waiting", in the lane that holds it or anywhere else.
        self.assertEqual(
            sorted(claim['id'] for claim in self.queue(self.lead).json()['claims']),
            sorted([str(self.claim.pk), str(self.phone_claim.pk)]))

    def test_a_lead_reads_every_lane_they_lead(self):
        self.assertEqual(
            sorted(claim['id'] for claim in self.queue(self.lead, status='all').json()['claims']),
            sorted([str(self.claim.pk), str(self.phone_claim.pk), str(self.done.pk)]))

    def test_a_claim_hanging_off_a_linked_row_travels_in_that_row_lane(self):
        # The lane comes from the shelf word when the row has one, and from the typed niche otherwise;
        # a queue that read only the link would hide every row filed before the word existed.
        word = CatalogCategory.objects.create(section=self.food, name='Buckets')
        bucket = MasterProduct.objects.create(name='20L Jerrycan', brand='Maua', category=word)
        target = filed_fits(self.food, 'Maua', '20L')
        claim = MasterProductCompatibility.objects.create(master_product=bucket, fitment_target=target)
        listed = self.queue(self.grocer).json()['claims']
        self.assertEqual([line['id'] for line in listed], [str(claim.pk)])
        self.assertEqual(listed[0]['sectionKey'], 'food')
        self.assertEqual(listed[0]['categoryName'], 'Buckets')
        self.assertEqual([line['id'] for line in self.queue(self.bike_desk).json()['claims']],
                         [str(self.claim.pk)])

    def test_the_row_filter_lists_every_fit_on_one_part(self):
        other = filed_fits(self.vehicles, 'Toyota', 'Hiace', '2L')
        MasterProductCompatibility.objects.create(master_product=self.shoe, fitment_target=other)
        response = self.queue(self.bike_desk, row=str(self.shoe.pk), status='all')
        self.assertEqual(sorted(claim['fitPath'] for claim in response.json()['claims']),
                         ['Toyota > Hiace', 'Toyota > Hiace > 2L'])
        self.assertEqual(self.queue(self.bike_desk, row=str(self.cable.pk)).json()['claims'], [])

    def test_a_lane_named_but_not_granted_is_refused(self):
        self.assertEqual(self.queue(self.bike_desk, section='food').status_code, 403)
        self.assertEqual(self.queue(self.lead, section='vehicles').status_code, 200)

    def test_a_merchant_and_a_stranger_reach_nothing(self):
        self.assertEqual(self.queue(self.merchant).status_code, 403)
        self.assertEqual(APIClient().get(QUEUE).status_code, 401)

    def test_an_unknown_status_answers_a_refusal_rather_than_an_empty_list(self):
        # "no claims" and "you asked for a state that does not exist" must not look the same to the
        # person whose job is to notice an empty queue.
        response = self.queue(self.lead, status='maybe')
        self.assertEqual(response.status_code, 400)
        self.assertIn('status', response.data)


class DecisionTests(FitmentVerificationTests):
    def test_confirming_a_fit_names_the_desk_and_leaves_the_row_alone(self):
        before = writes_left_today(self.bike_desk)
        response = self.decide(self.bike_desk, self.claim, verified=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['verified'])
        self.claim.refresh_from_db()
        self.assertTrue(self.claim.is_verified)
        self.shoe.refresh_from_db()
        # The judgement is about the pair, not the typing: a curator checking a fit does not
        # republish, re-approve or take ownership of a row a teammate filed.
        self.assertTrue(self.shoe.is_active)
        self.assertEqual(self.shoe.review_status, 'approved')
        entry = CatalogEdit.objects.filter(master_product=self.shoe, action='verified').get()
        self.assertEqual(entry.editor, str(self.bike_desk.pk))
        self.assertEqual(entry.editor_email, self.bike_desk.email)
        self.assertTrue(entry.created_at)
        self.assertFalse(entry.before['fitVerified'])
        self.assertTrue(entry.after['fitVerified'])
        self.assertEqual(entry.after['fitClaim'], 'Toyota > Hiace')
        # A row's own snapshot rides along, so the same entry answers "what was the row when checked?".
        self.assertEqual(entry.after['name'], 'Hiace Brake Shoe')
        self.assertEqual(writes_left_today(self.bike_desk), before)

    def test_turning_a_fit_back_reopens_the_queue(self):
        self.decide(self.bike_desk, self.claim, verified=True)
        response = self.decide(self.lead, self.claim, verified='false')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['verified'])
        self.claim.refresh_from_db()
        self.assertFalse(self.claim.is_verified)
        self.assertEqual([claim['id'] for claim in self.queue(self.bike_desk).json()['claims']],
                         [str(self.claim.pk)])
        # Both taps are in the trail: turning a fit back is a decision too, and a queue that only
        # recorded confirmations would hide who reopened it.
        self.assertEqual(CatalogEdit.objects.filter(
            master_product=self.shoe, action='verified').count(), 2)

    def test_a_qualifying_note_travels_with_the_decision(self):
        # A fit that is true for the front axle is filed with that sentence rather than refused: the
        # customer asking about the back needs to be told, not handed an empty list.
        response = self.decide(self.bike_desk, self.claim, verified=True, note='   front only  ')
        self.assertEqual(response.status_code, 200)
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.fit_note, 'front only')
        self.assertEqual(response.json()['note'], 'front only')

    def test_a_curator_cannot_confirm_another_lane_s_fit(self):
        response = self.decide(self.grocer, self.claim, verified=True)
        self.assertEqual(response.status_code, 403)
        self.claim.refresh_from_db()
        self.assertFalse(self.claim.is_verified)
        self.assertEqual(CatalogEdit.objects.filter(action='verified').count(), 0)

    def test_a_merchant_cannot_confirm_a_fit(self):
        self.assertEqual(self.decide(self.merchant, self.claim, verified=True).status_code, 403)

    def test_an_undecided_body_is_refused(self):
        # A missing flag must not default to "confirmed": the queue would drain itself.
        for body in ({}, {'verified': 'maybe'}, {'verified': None}):
            response = self.decide(self.bike_desk, self.claim, **body)
            self.assertEqual(response.status_code, 400, body)
            self.claim.refresh_from_db()
            self.assertFalse(self.claim.is_verified)
        self.assertEqual(CatalogEdit.objects.filter(action='verified').count(), 0)

    def test_a_claim_that_is_not_there_answers_a_refusal(self):
        response = client_for(self.bike_desk).post(
            f'{QUEUE}00000000-0000-0000-0000-000000000000/verify/', {'verified': True}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_a_superuser_confirms_any_lane(self):
        self.assertEqual(self.decide(self.root, self.done, verified=False).status_code, 200)
        self.done.refresh_from_db()
        self.assertFalse(self.done.is_verified)
