"""Give every vertical an English name that says what is filed inside it.

The staff desk reads ``CatalogSection.name``; the merchant's picker reads ``name_sw``. That split is
what makes this change safe to make at all — the words typed here are for the people who decide
where a product belongs, and the shopkeeper's Swahili pills are untouched.

Two things were wrong with the old names, and only one of them was vagueness. ``Agriculture``,
``Services`` and ``Fashion`` name an industry rather than a shelf: a curator reading ``Services``
cannot tell whether a bottle of engine oil or a haircut belongs there, and the whole point of the
vertical is that it decides which questions the row is asked. So each name now lists what its words
actually hold.

The wording follows the shopkeeper's own setup wizard (``PRODUCT_CATEGORIES`` in
``src/pages/BusinessSetupWizard.tsx``) wherever the two cover the same trade — ``Automotive & Parts``,
``Home & Furniture``, ``Health & Personal Care`` — because a curator and a merchant reading the same
words for the same trade is the cheaper mistake. ``Repair, Delivery & Salon Services`` has no wizard
counterpart, since no shop picks a services group at setup.
"""
from django.db import migrations

#: section key -> (the name being replaced, the name the desk shows)
NAMES = {
    'electronics': ('Electronics & Technology', 'Electronics & Phones'),
    'vehicles': ('Vehicles & Transport', 'Automotive & Parts'),
    'fashion': ('Fashion', 'Fashion, Shoes & Accessories'),
    'home': ('Home & Living', 'Home & Furniture'),
    'food': ('Food & Grocery', 'Food & Groceries'),
    'health': ('Health & Medicine', 'Health & Personal Care'),
    'education': ('Education & Office', 'Books & Stationery'),
    'construction': ('Construction & Tools', 'Hardware & Tools'),
    'agriculture': ('Agriculture', 'Agriculture & Farming'),
    'sports': ('Sports & Entertainment', 'Sports & Fitness'),
    'services': ('Services', 'Repair, Delivery & Salon Services'),
    'digital': ('Digital Goods', 'Software & Digital Goods'),
}


def rename(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    for key, (_before, after) in NAMES.items():
        # Written by key, not by matching the old string: a database where somebody retitled a
        # vertical at the admin page still ends up on the agreed name instead of silently skipping.
        CatalogSection.objects.filter(key=key).update(name=after)


def undo(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    for key, (before, _after) in NAMES.items():
        CatalogSection.objects.filter(key=key).update(name=before)


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0037_split_beauty_and_fix_lanes'),
    ]

    operations = [
        migrations.RunPython(rename, undo),
    ]
