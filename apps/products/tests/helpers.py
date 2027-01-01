"""Row factories shared by the products and sales test packages.

Deliberately outside any one test module: POS checkout needs a shop, a branch and
a catalogue row exactly as much as tap-to-add does, and a third copy of that
fixture would be the first thing to drift.
"""
from itertools import count

from apps.products.models import MasterProduct
from apps.shops.models import Branch, Shop, UserRole
from apps.users.models import User

# ``User.email`` is unique, and one test routinely needs three attendants in the
# same shop, so every staff row takes the next number rather than a name-derived
# address that would collide on the second call.
_staff_seq = count()


def shop_with_branch(name):
    """A shop and its main branch, with no staff attached."""
    shop = Shop.objects.create(name=name, isPublic=True)
    branch = Branch.objects.create(shop=shop, name='Main Branch', is_main=True)
    return shop, branch


def add_staff(shop, name, role='attendant'):
    """A user holding ``role`` in ``shop``; the name only has to be unique per shop."""
    slug = f'{name.lower().replace(" ", "_")}_{role}_{next(_staff_seq)}'
    user = User.objects.create_user(username=slug, email=f'{slug}@example.com')
    UserRole.objects.create(user=user, shop=shop, role=role)
    return user


def make_shop(name, owner_role='owner'):
    """``(shop, main branch, one staff user)`` — the fixture nearly every test starts from.

    ``owner_role`` is the role that user holds, so passing ``'attendant'`` yields a
    caller the management-only rules are meant to block.
    """
    shop, branch = shop_with_branch(name)
    return shop, branch, add_staff(shop, name, owner_role)


def catalog(name, brand='Tecno', category='Smartphones', **kwargs):
    """A shared-catalogue row, active and verified unless the test says otherwise."""
    return MasterProduct.objects.create(
        name=name, brand=brand, category_name=category, **kwargs
    )


def filed_makers(*names):
    """The makers a sheet or a desk is then allowed to name.

    Nothing in the catalogue creates a ``Brand`` from typing — the importer refuses an unfiled maker and
    the filing desk asks a lead instead — so a test that types "Sunco" has to file Sunco first. One
    helper, because that rule reaches every door that reads a brand.
    """
    from apps.products.models import Brand

    return [Brand.objects.create(name=name) for name in names]


def filed_fits(section, *branch, kinds=('make', 'model', 'engine', 'device')):
    """File a fitment chain in one vertical and hand back the deepest node.

    ``filed_fits(food, 'Toyota', 'Hiace', '2.8L')`` is how a row comes to be allowed to claim
    "Toyota > Hiace > 2.8L". The type walks down the ladder the tree's own shape uses — a make, then a
    model, then what hangs off a model — so a fixture reads like the filing door rather than inventing a
    fourth kind for a leaf.

    Existing branches are reused, not recreated: a make is unique at the top of the tree by the table's
    own rule, and a fixture that files "TVS" twice to build two models is a fixture that cannot state
    the case it means to test.
    """
    from apps.products.models import FitmentTarget

    parent = None
    for depth, name in enumerate(branch):
        parent, _ = FitmentTarget.objects.get_or_create(
            name=name, parent=parent,
            target_type=kinds[0] if depth == 0 else kinds[min(depth, len(kinds) - 1)],
            defaults={'section': section})
    return parent


def asked(row, shop, value, kind='size', user=None):
    """One shop's ask for a variant the catalogue never filed, filed the way the tap files it.

    Written through ``log_catalog_edit`` rather than ``CatalogEdit.objects.create`` on purpose: the row
    is open because the writer says so, and a factory that set the state by hand would keep passing on
    the day a door forgets to — which is exactly how a shop's question ends up invisible to the desk
    that answers it, shouted again every week and never closed.
    """
    from apps.products.catalog_fields import variant_key_part
    from apps.products.services import log_catalog_edit

    return log_catalog_edit(row, user, action='requested', before={}, after={
        'shop': str(shop.pk), 'shop_name': shop.name, 'kind': kind, 'value': value,
        'key': variant_key_part(value),
    })
