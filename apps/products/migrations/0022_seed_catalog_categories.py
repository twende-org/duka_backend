"""Fill the allowed category names from what the catalogue already uses.

Seeding from the rows themselves is what makes this step safe: every name a live
row already carries exists as a choice, so no curator opens an existing item and
finds its own category missing from the menu. The hardcoded extras cover a
database that has been migrated but not yet seeded, where the deploy's seeder
would otherwise create names nobody listed.

Matching is case-insensitive because the unique rule is: "Laptops" typed twice in
two spellings would otherwise abort this migration.
"""

from django.db import migrations, models

#: Names the electronics seeder writes, for a database migrated before it is seeded.
ELECTRONICS_CATEGORIES = (
    'Smartphones', 'Feature Phones', 'Laptops', 'Chargers & Cables', 'Audio', 'Power Banks',
    'Tablets', 'Memory Cards', 'Smartwatches', 'Screen Protectors', 'Flash Drives',
    'Networking', 'Phone Cases', 'Laptop Accessories',
)


def _add(CatalogCategory, seen, section_id, name, order):
    if not section_id or not (name or '').strip():
        return
    key = (str(section_id), name.strip().lower())
    # Checked against the table too, not just this run: a curator who listed a
    # word before this migration reached their database must not abort the deploy.
    if key in seen or CatalogCategory.objects.filter(
            section_id=section_id, name__iexact=name.strip()).exists():
        return
    seen.add(key)
    CatalogCategory.objects.create(section_id=section_id, name=name.strip(), sort_order=order)


def create_categories(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')
    MasterProduct = apps.get_model('products', 'MasterProduct')

    seen = set()
    orders = {}
    # Most-used spelling of each name first, so a typo variant loses the tie.
    rows = (
        MasterProduct.objects.exclude(section__isnull=True).exclude(category_name='')
        .values('section', 'category_name').annotate(hits=models.Count('id'))
        .order_by('section', '-hits', 'category_name')
    )
    for row in rows:
        order = orders.get(row['section'], 0)
        _add(CatalogCategory, seen, row['section'], row['category_name'], order)
        orders[row['section']] = order + 1

    electronics = CatalogSection.objects.filter(key='electronics').first()
    if electronics is not None:
        for name in ELECTRONICS_CATEGORIES:
            order = orders.get(str(electronics.pk), 0)
            _add(CatalogCategory, seen, electronics.pk, name, order)
            orders[str(electronics.pk)] = order + 1


def drop_categories(apps, schema_editor):
    apps.get_model('products', 'CatalogCategory').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0021_catalog_category'),
    ]

    operations = [
        migrations.RunPython(create_categories, drop_categories),
    ]
