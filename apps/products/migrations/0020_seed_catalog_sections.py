"""Create the catalogue sections shops are curated by, and link existing rows.

The keys and ``shop_category_ids`` are the setup-wizard vocabulary from the app's
``src/lib/categories.ts`` (top-level group id -> its children), because that is
what lands in ``Shop.productCategories``. A section whose ids no shop carries is
a section nothing would ever show, so the ids are the whole point of the row.

Linking is by ``niche``: every seeded row is stamped ``electronics``, which is
also the one key the picker maps today.
"""

from django.db import migrations

#: key, English name, Swahili name, shop category ids served
SECTIONS = (
    ('electronics', 'Electronics & Technology', 'Elektroniki na Teknolojia',
     ['phones', 'smartphones', 'tablets', 'laptops', 'desktops', 'computer-accessories',
      'audio', 'tv', 'cameras', 'gaming', 'networking', 'wearables', 'power']),
    ('vehicles', 'Vehicles & Transport', 'Gari na Usafiri',
     ['cars', 'motorcycles', 'trucks', 'vehicle-parts', 'tires', 'oils', 'accessories',
      'spare-engines']),
    ('fashion', 'Fashion & Beauty', 'Mitumba na Urembo',
     ['men-clothing', 'women-clothing', 'kids-clothing', 'shoes', 'bags', 'jewelry',
      'watches', 'cosmetics', 'hair-care']),
    ('home', 'Home & Living', 'Nyumba',
     ['furniture', 'kitchen', 'appliances', 'decor', 'bedding', 'cleaning']),
    ('food', 'Food & Grocery', 'Chakula na Vyakula',
     ['fresh-food', 'packaged-food', 'beverages', 'snacks', 'restaurant']),
    ('health', 'Health & Medicine', 'Afya na Dawa',
     ['medicine', 'pharmacy', 'supplements', 'medical-equipment']),
    ('education', 'Education & Office', 'Elimu na Ofisi',
     ['books', 'school-supplies', 'office-supplies', 'stationery']),
    ('construction', 'Construction & Tools', 'Jenzi na Zana',
     ['building-materials', 'tools', 'plumbing', 'electrical']),
    ('agriculture', 'Agriculture', 'Kilimo',
     ['crops', 'fertilizers', 'farm-tools', 'livestock']),
    ('sports', 'Sports & Entertainment', 'Michezo na Burudani',
     ['sports-equipment', 'gym', 'outdoor', 'games']),
    ('services', 'Services', 'Huduma',
     ['repair', 'delivery', 'cleaning-services', 'freelance']),
    ('digital', 'Digital Goods', 'Bidhaa za Kidijitali',
     ['software', 'subscriptions', 'courses', 'digital-products']),
)


def create_sections(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    for order, (key, name, name_sw, category_ids) in enumerate(SECTIONS):
        CatalogSection.objects.update_or_create(
            key=key,
            defaults={
                'name': name,
                'name_sw': name_sw,
                'shop_category_ids': category_ids,
                'sort_order': order,
                'is_active': True,
            },
        )

    MasterProduct = apps.get_model('products', 'MasterProduct')
    for key, _name, _name_sw, _ids in SECTIONS:
        section = CatalogSection.objects.filter(key=key).first()
        MasterProduct.objects.filter(niche=key, section__isnull=True).update(section=section)


def drop_rows(apps, schema_editor):
    MasterProduct = apps.get_model('products', 'MasterProduct')
    MasterProduct.objects.update(section=None)
    apps.get_model('products', 'CatalogSection').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0019_catalog_section'),
    ]

    operations = [
        migrations.RunPython(create_sections, drop_rows),
    ]
