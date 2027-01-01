"""Give each size and colour a row of its own, beside the list that still holds it.

A catalogue row's sizes live inside a JSON column, which is fine for showing a picker and useless for
asking a question: no index, no constraint and no join reaches a value inside a list, so "which shelf
lines stand on 30L" and "whose code is this" have no answer. This table holds one row per bucket, keyed
on the same fold a shop's shelf line is matched on, so the duplicate a typist can currently file —
``20L`` and ``20 lita`` as two sizes of one product — is refused by the database instead of by care.

Empty on purpose. Every row already filed gains its variants the next time its product saves, and
``backfill_variants`` is what seeds the rest deliberately: the rehearsal database holds size entries that
are really vehicle models — ``Hiace``, ``Boxer`` — and a migration that copied them across would move
a filing mistake into a table a thousand shops read. Those values are reported for a person to judge.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0041_masterproduct_warranty_months'),
    ]

    operations = [
        migrations.CreateModel(
            name='MasterProductVariant',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('variant_type', models.CharField(choices=[('size', 'Size'), ('colour', 'Colour'), ('storage', 'Storage'), ('capacity', 'Capacity'), ('other', 'Other')], default='size', max_length=12)),
                ('value', models.CharField(max_length=40)),
                ('value_key', models.CharField(db_index=True, max_length=120)),
                ('barcode', models.CharField(blank=True, db_index=True, default='', max_length=100)),
                ('is_active', models.BooleanField(default=True)),
                ('master_product', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='variants', to='products.masterproduct')),
            ],
            options={
                'verbose_name': 'catalogue variant',
                'verbose_name_plural': 'catalogue variants',
                'ordering': ['master_product', 'variant_type', 'value'],
                'constraints': [models.UniqueConstraint(fields=('master_product', 'variant_type', 'value_key'), name='uniq_variant_per_row_type_and_key')],
            },
        ),
    ]
