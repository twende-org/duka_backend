"""File each maker once, beside the spelling every row already carries.

``MasterProduct.brand`` is free text typed on every row, so a mistyped maker becomes a new maker:
73 distinct spellings across 279 rows in the rehearsal database, and production holds more. A
curator's brand suggestions, the count standing on a shelf and any filter by maker all split
across spellings of one company, and nothing downstream can tell a maker from a word typed in
its place — "Universal" is filed as a brand by some and as a size by others.

Nothing is renamed, moved or dropped here. ``brand`` stays exactly as it is, because tap-to-add,
the curator desk and the spreadsheet importer all read it today; this adds a table holding each
maker once and a nullable link that ``backfill_brands`` fills where a row's spelling matches a
Brand row under the same folding the duplicate guard already uses. A row whose maker is not in the
table yet — or is not a maker at all — simply has no link, which is the truth rather than a guess
at one.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0038_name_sections_in_english'),
    ]

    operations = [
        migrations.CreateModel(
            name='Brand',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('name', models.CharField(max_length=100)),
                ('name_key', models.CharField(max_length=200, unique=True)),
                ('brand_type', models.CharField(choices=[('genuine', 'Genuine'), ('aftermarket', 'Aftermarket'), ('copy', 'Copy'), ('universal', 'Universal'), ('unbranded', 'Unbranded')], default='genuine', max_length=12)),
                ('is_active', models.BooleanField(default=True)),
            ],
            options={
                'verbose_name_plural': 'brands',
                'ordering': ['name'],
            },
        ),
        migrations.AddField(
            model_name='masterproduct',
            name='brand_ref',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='master_products', to='products.brand'),
        ),
    ]
