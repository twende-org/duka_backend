"""Shop access for platform field staff: what an ``agent`` grant opens, and when it closes.

The grant is an ordinary ``UserRole`` row rather than a side table, so the whole
test module is really about two promises: that the existing shop doors honour it
without a special case anywhere, and that the expiry is read in the one place that
decides it — an expiry only some of the readers obey is worse than no expiry.
"""
from datetime import date, timedelta

from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from apps.products.models import Product
from apps.shops.models import Branch, Shop, UserRole
from apps.shops.permissions import assert_shop_access, get_user_shop_ids
from apps.shops.selectors import get_user_shops
from apps.users.models import User
from rest_framework.exceptions import PermissionDenied


def _person(name, **flags):
    return User.objects.create_user(username=name, email=f'{name}@example.com', **flags)


class AgentGrantTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name='Duka la Mama Ntilie')
        Branch.objects.create(shop=self.shop, name='Main Branch', is_main=True)
        self.owner = _person('owner_ntilie')
        UserRole.objects.create(user=self.owner, shop=self.shop, role='owner')
        self.rep = _person('rep_juma')

    def grant(self, **kwargs):
        return UserRole.objects.create(user=self.rep, shop=self.shop, role='agent', **kwargs)

    def test_a_live_grant_opens_the_shop_through_every_door(self):
        """The point of a membership row: no door needed a new branch to accept it."""
        self.grant()
        assert_shop_access(self.rep, self.shop.id)
        self.assertEqual(get_user_shop_ids(self.rep), {self.shop.id})
        self.assertEqual(list(get_user_shops(user=self.rep)), [self.shop])

    def test_a_grant_stands_for_the_whole_of_its_last_day(self):
        today = timezone.localdate()
        self.grant(until=today)
        self.assertEqual(list(get_user_shops(user=self.rep)), [self.shop])
        assert_shop_access(self.rep, self.shop.id)

    def test_a_grant_closes_the_morning_after_its_last_day(self):
        self.grant(until=timezone.localdate() - timedelta(days=1))
        self.assertEqual(list(get_user_shops(user=self.rep)), [])
        self.assertEqual(get_user_shop_ids(self.rep), set())
        with self.assertRaises(PermissionDenied):
            assert_shop_access(self.rep, self.shop.id)

    def test_an_expired_grant_cannot_be_used_to_read_the_shelf(self):
        self.grant(until=timezone.localdate() - timedelta(days=1))
        Product.objects.create(shop=self.shop, name='Hoe', selling_price=4000)
        client = APIClient()
        client.force_authenticate(self.rep)
        response = client.get('/api/v1/products/', {'shop': self.shop.id})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['results'], [])

    def test_the_rep_is_the_only_role_the_merchant_cannot_mint(self):
        """``agent`` is the platform's own label; a shop may still add its own staff."""
        client = APIClient()
        client.force_authenticate(self.owner)
        refused = client.post('/api/v1/user-roles/', {
            'shopId': self.shop.id, 'userId': str(self.rep.id), 'role': 'agent',
        })
        self.assertEqual(refused.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(UserRole.objects.filter(user=self.rep, shop=self.shop).exists())

        allowed = client.post('/api/v1/user-roles/', {
            'shopId': self.shop.id, 'userId': str(self.rep.id), 'role': 'attendant',
        })
        self.assertEqual(allowed.status_code, status.HTTP_200_OK)

    def test_a_rep_types_products_into_the_shop_they_were_sent_to(self):
        """The job itself: an attendant cannot file the shelf, a rep can."""
        self.grant()
        client = APIClient()
        client.force_authenticate(self.rep)
        response = client.post('/api/v1/products/', {
            'shopId': self.shop.id, 'name': 'Jamvi', 'sellingPrice': '12000',
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertTrue(Product.objects.filter(shop=self.shop, name='Jamvi').exists())

    def test_a_rep_cannot_erase_a_product_the_owner_had_listed(self):
        """Adding to the shelf is the visit; removing from it is the owner's call."""
        self.grant()
        product = Product.objects.create(shop=self.shop, name='Paa la zamani', selling_price=9000)
        client = APIClient()
        client.force_authenticate(self.rep)
        self.assertEqual(
            client.delete(f'/api/v1/products/{product.id}/').status_code,
            status.HTTP_403_FORBIDDEN)

    def test_an_expired_grant_cannot_type_a_new_product(self):
        self.grant(until=timezone.localdate() - timedelta(days=1))
        client = APIClient()
        client.force_authenticate(self.rep)
        response = client.post('/api/v1/products/', {
            'shopId': self.shop.id, 'name': 'Embe', 'sellingPrice': '800',
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_the_session_role_list_drops_a_grant_that_has_closed(self):
        """Otherwise the app paints an editing UI for a rep the server has locked out."""
        self.grant()
        client = APIClient()
        client.force_authenticate(self.rep)
        self.assertEqual(client.get('/api/v1/user-roles/?mine=true').data['results'][0]['role'], 'agent')
        UserRole.objects.filter(user=self.rep, shop=self.shop).update(
            until=timezone.localdate() - timedelta(days=1))
        self.assertEqual(client.get('/api/v1/user-roles/?mine=true').data['results'], [])


class PlatformAdminGrantTests(APITestCase):
    """Granting and revoking a visit from the platform side."""

    def setUp(self):
        self.shop = Shop.objects.create(name='Samaki Fresh')
        self.owner = _person('owner_samaki')
        UserRole.objects.create(user=self.owner, shop=self.shop, role='owner')
        self.rep = _person('rep_aisha')
        # Staff, not superuser: the panel this feeds must work for a platform
        # account that holds no role in any shop.
        self.admin = User.objects.create_user(username='ops_lead', email='ops@example.com', is_staff=True)
        self.url = f'/api/v1/shops/{self.shop.id}/agent-grants/'

    def test_a_platform_admin_can_place_a_rep_in_a_shop_they_do_not_belong_to(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        response = client.post(self.url, {'userId': str(self.rep.id), 'until': '2030-01-31'})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['until'], '2030-01-31')
        self.assertTrue(response.data['live'])
        grant = UserRole.objects.get(user=self.rep, shop=self.shop)
        self.assertEqual(grant.role, 'agent')
        self.assertEqual(grant.granted_by_id, self.admin.id)
        self.assertEqual(list(get_user_shops(user=self.rep)), [self.shop])

    def test_a_rep_filing_the_shelf_cannot_book_the_shops_expenses(self):
        UserRole.objects.create(user=self.rep, shop=self.shop, role='agent',
                                granted_by=self.admin)
        client = APIClient()
        client.force_authenticate(self.rep)
        response = client.post('/api/v1/expenses/', {
            'shop': self.shop.id, 'description': 'Fuel', 'amount': 20000,
            'date': date.today().isoformat(), 'category': 'Transport',
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_an_expired_grant_still_appears_for_the_platform_to_clean_up(self):
        UserRole.objects.create(user=self.rep, shop=self.shop, role='agent',
                                until=timezone.localdate() - timedelta(days=2))
        client = APIClient()
        client.force_authenticate(self.admin)
        rows = client.get(self.url).data
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]['live'])

    def test_revoking_takes_the_shop_away_immediately(self):
        UserRole.objects.create(user=self.rep, shop=self.shop, role='agent', granted_by=self.admin)
        client = APIClient()
        client.force_authenticate(self.admin)
        removed = client.delete(f'{self.url}?userId={self.rep.id}')
        self.assertEqual(removed.status_code, status.HTTP_200_OK)
        self.assertFalse(UserRole.objects.filter(user=self.rep, shop=self.shop).exists())
        self.assertEqual(list(get_user_shops(user=self.rep)), [])

    def test_the_panel_listing_needs_the_platform_flag_and_no_membership(self):
        """A staff account arranges visits for shops it does not belong to."""
        Shop.objects.create(name='Mahali Paka Bora')
        client = APIClient()
        client.force_authenticate(self.admin)
        plain = client.get('/api/v1/shops/').data['results']
        flagged = client.get('/api/v1/shops/?admin=true').data['results']
        self.assertEqual([s['name'] for s in plain], [])
        self.assertEqual(sorted(s['name'] for s in flagged), ['Mahali Paka Bora', 'Samaki Fresh'])

    def test_a_merchant_cannot_ask_the_same_flag_for_every_shop(self):
        Shop.objects.create(name='Mahali Paka Bora')
        client = APIClient()
        client.force_authenticate(self.owner)
        flagged = client.get('/api/v1/shops/?admin=true').data['results']
        self.assertEqual([s['name'] for s in flagged], ['Samaki Fresh'])

    def test_a_merchant_cannot_call_the_grant_route(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        self.assertEqual(client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            client.post(self.url, {'userId': str(self.rep.id)}).status_code,
            status.HTTP_403_FORBIDDEN)

    def test_a_past_end_date_is_refused_rather_than_minting_a_dead_grant(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        response = client.post(self.url, {'userId': str(self.rep.id), 'until': '2020-01-01'})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(UserRole.objects.filter(user=self.rep, shop=self.shop).exists())

    def test_a_grant_will_not_quietly_downgrade_the_owner(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        response = client.post(self.url, {'userId': str(self.owner.id)})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(UserRole.objects.get(user=self.owner, shop=self.shop).role, 'owner')
