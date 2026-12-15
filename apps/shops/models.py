from django.db import models
from django.conf import settings
from django.utils import timezone
# pyrefly: ignore [missing-import]
from apps.core.models import CoreModel

class Shop(CoreModel):
    name = models.CharField(max_length=255)
    # Firestore document id from the pre-Django era; the app keeps using it as the
    # visible id so mirrors, inventory docs and public readers stay keyed the same.
    legacy_id = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True)
    description = models.TextField(blank=True)
    country = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)
    district = models.CharField(max_length=100, blank=True)
    
    # Basic & Contact
    slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    whatsapp = models.CharField(max_length=20, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    website = models.URLField(blank=True, null=True)
    slogan = models.CharField(max_length=255, blank=True, null=True)
    operatingHours = models.TextField(blank=True, null=True)
    businessType = models.CharField(max_length=100, blank=True, null=True)
    productCondition = models.CharField(max_length=50, blank=True, null=True)
    instagramUrl = models.URLField(blank=True, null=True)
    facebookUrl = models.URLField(blank=True, null=True)
    tiktokUrl = models.URLField(blank=True, null=True)
    inventoryModel = models.CharField(max_length=50, blank=True, null=True)
    language = models.CharField(max_length=50, blank=True, null=True)
    
    # Legal Fields
    tin_number = models.CharField(max_length=50, blank=True, null=True)
    vrn_number = models.CharField(max_length=50, blank=True, null=True)
    license_number = models.CharField(max_length=100, blank=True, null=True)
    registration_number = models.CharField(max_length=100, blank=True, null=True)

    # Booleans
    keepsStock = models.BooleanField(default=False)
    isPublic = models.BooleanField(default=False)
    trackInventory = models.BooleanField(default=False)
    isWholesaleSupplier = models.BooleanField(default=False)
    
    # Location
    address = models.TextField(blank=True, null=True)
    location = models.CharField(max_length=255, blank=True, null=True)
    lat = models.FloatField(blank=True, null=True)
    lon = models.FloatField(blank=True, null=True)
    
    # Arrays
    shopTypes = models.JSONField(default=list, blank=True, null=True)
    productCategories = models.JSONField(default=list, blank=True, null=True)
    customerTypes = models.JSONField(default=list, blank=True, null=True)
    salesChannels = models.JSONField(default=list, blank=True, null=True)
    pricingModels = models.JSONField(default=list, blank=True, null=True)
    stockLocations = models.JSONField(default=list, blank=True, null=True)
    fulfillmentMethods = models.JSONField(default=list, blank=True, null=True)
    serviceCoverage = models.JSONField(default=list, blank=True, null=True)
    businessCategories = models.JSONField(default=list, blank=True, null=True)
    
    # Nested Objects
    productCapabilities = models.JSONField(default=dict, blank=True, null=True)
    online_store_settings = models.JSONField(default=dict, blank=True, null=True)
    store_policies = models.JSONField(default=dict, blank=True, null=True)
    ai_marketing_settings = models.JSONField(default=dict, blank=True, null=True)
    social_links = models.JSONField(default=dict, blank=True, null=True)
    # Payout target collected by the business setup wizard (provider, account name,
    # account number, bank name, branch code). Firestore kept it in the
    # shops/{id}/settings/default doc; here it is a shop column.
    payout_details = models.JSONField(default=dict, blank=True, null=True)
    
    # Media — TextField because the shop form stores base64 data URLs directly
    # (Firebase accepted any string; URLField would reject them on write).
    imageUrl = models.TextField(blank=True, null=True)
    coverImage = models.TextField(blank=True, null=True)
    
    currency = models.CharField(max_length=10, default='TZS')
    timezone = models.CharField(max_length=50, default='Africa/Dar_es_Salaam')

    # Setup wizard / moderation state. Firestore wrote these through the generic
    # shop update path; the wizard gate (setupStatus !== 'completed') and the
    # admin verification badge both read them back, so they must round-trip.
    setupStatus = models.CharField(max_length=20, default='pending')
    setupProgress = models.PositiveIntegerField(default=0)
    verificationStatus = models.CharField(max_length=20, default='unverified')

    # Public storefront social proof. Firestore allowed any authenticated user to
    # bump this one field (affectedKeys().hasOnly(['followerCount'])), so it is
    # exposed via follow/unfollow actions rather than the general update path.
    follower_count = models.PositiveIntegerField(default=0)

    # AI intake photo allowance override for this shop (admin-settable):
    # null follows the AI_INTAKE_MONTHLY_LIMIT_PER_SHOP default, 0 = unlimited.
    ai_intake_monthly_limit = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.name

class Branch(CoreModel):
    legacy_id = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True)
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='branches')
    name = models.CharField(max_length=255) # E.g. Main Branch
    location = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    is_main = models.BooleanField(default=False)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    branch_type = models.CharField(max_length=100, default='Storefront')
    timezone = models.CharField(max_length=50, blank=True, null=True)
    operating_hours = models.TextField(blank=True, null=True)
    features = models.JSONField(default=dict, blank=True, null=True)
    
    def __str__(self):
        return f"{self.name} - {self.shop.name}"

class UserRoleQuerySet(models.QuerySet):
    """Where a membership grant's lifetime is interpreted — the only place.

    Shop access is decided in three separate readers (``assert_shop_access``,
    ``get_user_shop_ids``, ``get_user_shops``), so an expiry rule written into any
    one of them would leave the other two handing out access the first has
    withdrawn. Every reader takes its rows from ``active()`` instead.
    """

    def active(self, *, today=None):
        """Grants that still stand, ignoring any whose last day has passed.

        ``until`` is inclusive and date-grained, so a rep whose visit ends on the
        31st works through the whole of the 31st (server day, UTC) rather than
        being cut off at midnight.
        """
        return self.filter(models.Q(until__isnull=True) | models.Q(until__gte=today or timezone.localdate()))


class UserRole(CoreModel):
    ROLE_CHOICES = (
        ('owner', 'Owner'),
        ('manager', 'Manager'),
        ('attendant', 'Attendant'),
        # Platform field staff setting a merchant up inside the merchant's own
        # shop. A real membership row rather than a side table: every existing
        # shop-scope check then honours it, and honours its expiry, for free.
        ('agent', 'Agent'),
    )
    # The shop's own team. Merchant-facing staff screens may only write these, so
    # an owner cannot label their cousin as platform staff; 'agent' is granted
    # exclusively through the admin-only route.
    MERCHANT_ROLES = ('owner', 'manager', 'attendant')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shop_roles')
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='user_roles')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    # Last calendar day the grant works; null = no expiry. Field staff are let in
    # for a visit, not permanently, and an open-ended grant into someone else's
    # till is the thing this whole feature has to be careful about.
    until = models.DateField(blank=True, null=True)
    # Who put the grant there. A shop owner can already add their own staff, so a
    # row claiming to be platform staff has to be traceable to a platform account.
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='role_grants',
    )
    objects = UserRoleQuerySet.as_manager()

    class Meta:
        unique_together = ('user', 'shop')
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} - {self.role} at {self.shop.name}"

def live_membership(user):
    """``user``'s shop grants that still stand.

    Anything that reaches shops *through* the role rows — branches, invitations,
    the shop list — joins on this rather than on ``user_roles__user=user``, so the
    expiry decided in ``UserRoleQuerySet.active`` cannot be honoured by one query
    and forgotten by the next.
    """
    return UserRole.objects.active().filter(user=user)


class Invitation(CoreModel):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('accepted', 'Accepted'),
        ('declined', 'Declined'),
        ('cancelled', 'Cancelled'),
    )
    email = models.EmailField()
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='invitations')
    role = models.CharField(max_length=20, choices=[c for c in UserRole.ROLE_CHOICES if c[0] in UserRole.MERCHANT_ROLES])
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sent_invitations')
    
    class Meta:
        unique_together = ('email', 'shop')
        ordering = ['-created_at']

    def __str__(self):
        return f"Invite {self.email} to {self.shop.name} as {self.role}"
