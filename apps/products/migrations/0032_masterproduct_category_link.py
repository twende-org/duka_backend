"""Link every catalogue row to the shelf word it was filed under.

``MasterProduct.category_name`` has always been copied text: the desk resolves the word a
curator picks and writes its name onto the row. That is fine until a lead renames the word —
every row typed under the old spelling keeps it, the picker filters on the text, and one product
is suddenly filed under two shelves in a thousand shops. So the pick is stored as a link now, and
the text becomes something the row derives.

The backfill matches the way the desk already resolves a word (this section's own spelling
first, then the vertical's), ignoring case and spacing, and accepts a row answered by its
Swahili label. Rows that match nothing keep ``category`` empty rather than being forced onto
the nearest word: a wrong link is worse than a missing one, because ``save()`` would then
overwrite the row's own text with it. Run ``audit_catalog_duplicates --coverage`` afterwards to
see what is still unlinked.
"""
from django.db import migrations, models
import django.db.models.deletion


def _fold(text):
    return ' '.join(str(text or '').lower().split())


def link_rows_to_words(apps, schema_editor):
    MasterProduct = apps.get_model('products', 'MasterProduct')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')
    CatalogSection = apps.get_model('products', 'CatalogSection')

    section_keys = {row['pk']: row['key'] for row in CatalogSection.objects.values('pk', 'key')}
    by_section, by_key, words = {}, {}, {}
    for word in CatalogCategory.objects.filter(is_active=True).select_related('section'):
        words[word.pk] = word
        for text in (word.name, word.name_sw):
            folded = _fold(text)
            if not folded:
                continue
            by_section.setdefault((word.section_id, folded), word.pk)
            by_key.setdefault((section_keys.get(word.section_id, ''), folded), word.pk)

    rows = []
    for row in MasterProduct.objects.select_related('section').exclude(category_name=''):
        folded = _fold(row.category_name)
        pk = by_section.get((row.section_id, folded)) or by_key.get((row.niche, folded))
        if pk:
            row.category = words[pk]
            rows.append(row)
    if rows:
        MasterProduct.objects.bulk_update(rows, ['category'], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0031_masterproduct_identity_key'),
    ]

    operations = [
        migrations.AddField(
            model_name='masterproduct',
            name='category',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='master_products', to='products.catalogcategory',
            ),
        ),
        migrations.RunPython(link_rows_to_words, migrations.RunPython.noop),
    ]
