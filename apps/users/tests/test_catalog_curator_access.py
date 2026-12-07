"""Curation rights: narrow, grantable, and never a back door to the admin surface.

Phase 2 exists so a typing team can be hired without handing anyone ``is_staff``.
So these tests aim at the two ways that goes wrong in practice: a grant that
leaks platform-admin power, and an account that can widen its own rights — which
before this change any ``is_staff`` login could do to itself with one POST.
"""
from datetime import date, timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.catalog_policy import can_write_row, curator_section_keys, is_curator, is_lead
from apps.products.models import CatalogSection, MasterProduct
from apps.users.models import User
from django.test import TestCase


def curator_user(username, **flags):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com', **flags
    )


def grant(user, *section_keys, lead=False, until=None):
    user.is_catalog_curator = True
    user.is_catalog_lead = lead
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(section_keys)))
    user.curator_until = until
    user.save()
    return user


class CuratorPolicyTests(TestCase):
    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.electronics = CatalogSection.objects.get(key='electronics')

    def test_no_grant_means_no_vertical_at_all(self):
        # The dangerous default would be "empty means everything".
        self.assertEqual(curator_section_keys(curator_user('plain')), [])

    def test_a_curator_only_holds_the_sections_they_were_given(self):
        user = grant(curator_user('grocer'), 'food')
        self.assertEqual(curator_section_keys(user), ['food'])

    def test_an_expired_grant_stops_working_without_anyone_revoking_it(self):
        user = grant(curator_user('left-team'), 'food',
                     until=timezone.now() - timedelta(seconds=5))
        self.assertFalse(is_curator(user))
        self.assertEqual(curator_section_keys(user), [])

    def test_a_lead_flag_without_a_curator_grant_is_nothing(self):
        # Publishing rights are a modifier on the curator grant, never a way in
        # on their own.
        user = curator_user('quiet')
        user.is_catalog_lead = True
        user.save()
        self.assertFalse(is_lead(user))
        self.assertEqual(curator_section_keys(user), [])

    def test_a_superuser_covers_every_live_section(self):
        boss = User.objects.create_superuser(
            username='boss', email='boss@example.com', password='boss-pw-1')
        self.assertEqual(len(curator_section_keys(boss)), CatalogSection.objects.count())

    def test_writing_is_limited_to_the_curator_s_own_vertical(self):
        user = grant(curator_user('grocer'), 'food')
        beans = MasterProduct.objects.create(name='Fabao', brand='Fabao',
                                             category_name='Beverages', niche='food',
                                             section=self.food)
        phone = MasterProduct.objects.create(name='Spark 20', brand='Tecno',
                                             category_name='Smartphones',
                                             niche='electronics', section=self.electronics)
        self.assertTrue(can_write_row(user, beans))
        self.assertFalse(can_write_row(user, phone))

    def test_a_row_only_named_by_niche_still_counts_as_that_vertical(self):
        # ``section`` is derived from the category pick, so imported rows can exist
        # without it; treating them as nobody's would lock a curator out of them.
        user = grant(curator_user('grocer'), 'food')
        loose = MasterProduct.objects.create(name='Maji Safi', brand='Kilimanjaro',
                                            category_name='Beverages', niche='food')
        self.assertTrue(can_write_row(user, loose))


class CuratorGrantEndpointTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='owner-root', email='root@example.com', password='root-pw-1')
        self.staff = User.objects.create_user(
            username='staff-admin', email='staff@example.com', is_staff=True)
        self.hire = curator_user('typist')
        self.client = APIClient()

    def url(self, user, action='catalog-curator'):
        return f'/api/v1/users/{user.pk}/{action}/'

    def test_an_ordinary_staff_account_cannot_grant_curation(self):
        self.client.force_authenticate(self.staff)
        response = self.client.post(self.url(self.hire),
                                   {'isCurator': True, 'sections': ['food']}, format='json')
        self.assertEqual(response.status_code, 403)
        self.hire.refresh_from_db()
        self.assertFalse(self.hire.is_catalog_curator)

    def test_an_ordinary_staff_account_cannot_make_itself_a_platform_admin(self):
        # The hole this closes: ``is_staff`` already reached this endpoint, so any
        # staff login could hand out the whole admin surface.
        self.client.force_authenticate(self.staff)
        response = self.client.post(self.url(self.staff), {'isSystemAdmin': True}, format='json')
        self.assertEqual(response.status_code, 403)
        self.hire.refresh_from_db()
        self.assertFalse(self.hire.is_staff)

    def test_a_superuser_grants_curation_without_touching_is_staff(self):
        self.client.force_authenticate(self.superuser)
        response = self.client.post(
            self.url(self.hire),
            {'isCurator': True, 'sections': ['food', 'health'], 'curatorUntil': '2026-12-31'},
            format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.hire.refresh_from_db()
        self.assertTrue(self.hire.is_catalog_curator)
        self.assertFalse(self.hire.is_staff)
        self.assertEqual(
            sorted(self.hire.catalog_sections.values_list('key', flat=True)), ['food', 'health'])
        self.assertIsNotNone(self.hire.curator_until)
        self.assertTrue(timezone.is_aware(self.hire.curator_until))
        # A date alone means "the day is still workable", not midnight.
        self.assertEqual(self.hire.curator_until.date(), date(2026, 12, 31))
        self.assertEqual(self.hire.curator_until.hour, 23)
        self.assertEqual(response.data['isCatalogCurator'], True)

    def test_an_unparseable_deadline_is_refused_not_stored_as_never_ending(self):
        self.client.force_authenticate(self.superuser)
        response = self.client.post(self.url(self.hire),
                                   {'isCurator': True, 'curatorUntil': 'end of the year'},
                                   format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('curatorUntil', response.data)

    def test_an_unknown_vertical_is_refused(self):
        self.client.force_authenticate(self.superuser)
        response = self.client.post(self.url(self.hire),
                                   {'isCurator': True, 'sections': ['hardware']}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_revoking_clears_the_verticals_and_the_lead_flag(self):
        grant(self.hire, 'food', lead=True)
        self.client.force_authenticate(self.superuser)
        response = self.client.post(self.url(self.hire), {'isCurator': False}, format='json')
        self.assertEqual(response.status_code, 200)
        self.hire.refresh_from_db()
        self.assertFalse(self.hire.is_catalog_curator)
        self.assertFalse(self.hire.is_catalog_lead)
        self.assertIsNone(self.hire.curator_until)
        self.assertEqual(self.hire.catalog_sections.count(), 0)


class ProfileSurfaceTests(TestCase):
    def setUp(self):
        self.hire = grant(curator_user('typist'), 'food')
        self.client = APIClient()
        self.client.force_authenticate(self.hire)

    def test_the_profile_answers_the_grant_the_app_needs_to_gate_the_tab(self):
        response = self.client.get('/api/users/me/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['isCatalogCurator'], True)
        self.assertEqual(response.data['catalogSections'], ['food'])
        self.assertFalse(response.data['is_staff'])

    def test_a_curator_reaches_no_platform_admin_route(self):
        # Curation must not read as admin: this list is every account on the
        # platform, and a curator's own profile is already answered by /users/me/.
        response = self.client.get('/api/v1/users/')
        self.assertEqual(response.status_code, 403)
