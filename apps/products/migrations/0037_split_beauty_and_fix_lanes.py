"""Match every section to the picks the setup wizard really saves, and split Beauty out.

Two fixes that belong in the same commit because they touch the same rows.

**The lane ids were written against the wrong list.** 0020 read its ids out of
``src/lib/categories.ts`` (a top-level group and its children), but neither wizard saves those.
Both save the top-level ids of their own ``PRODUCT_CATEGORIES`` list
(``src/pages/BusinessSetupWizard.tsx``, mirrored in ``Onboarding.tsx``): ``fashion``, ``cosmetics``,
``food``, ``health``… Nine of those sixteen belonged to no section at all, so such a shop resolved
to no lanes, and the picker's no-scope branch answered with the whole catalogue — a food shop
handed 222 handsets, which the merchant reads as the platform's offer for their trade. Electronics
looked healthy only because ``phones`` happens to appear in both lists.

Additive rather than a rewrite: the child ids stay, since nothing is lost by carrying a spelling no
shop holds yet, and the old list is what a later wizard revision may still save. The one exception
is ``cosmetics``, which moves to beauty instead of sitting in two sections —
``test_no_shop_category_id_serves_two_sections`` refuses an id claimed twice, and a pick that lit up
two verticals would show a beautician the clothes rows.

**Beauty becomes its own vertical.** The branch was two trades wearing one name: eight words of
clothes, shoes, bags, jewellery and watches beside four of cosmetics, hair care, perfumes and
beauty tools. Now that beauty stands alone, the clothes section is named for what it holds.

The split happens today because fashion holds no filed rows. Once a team starts typing, moving a
word re-keys every row linked to it — ``MasterProduct.save()`` copies the word's section onto
``section`` and ``niche`` — so the same change later means editing other people's catalogue.
"""
from django.db import migrations, models

#: section key -> wizard pick ids to add beside whatever the row already carries
LANE_IDS = {
    'electronics': ['electronics'],
    'vehicles': ['vehicles'],
    'fashion': ['fashion'],
    'home': ['furniture'],
    'food': ['food'],
    'health': ['health'],
    'education': ['books'],
    'construction': ['construction'],
    'agriculture': ['agriculture'],
    'sports': ['sports'],
}

#: The vertical's words, spelled exactly as 0024 filed them so a fresh database and production
#: land on the same pills — a word moving verticals is not a reason to rename what merchants read.
BEAUTY_WORDS = {
    'Cosmetics': 'Kosmetiki',
    'Hair Care Products': 'Nywele na Bidhaa za Wele',
    'Perfumes': 'Manukizu',
    'Beauty Tools': 'Vifaa vya Urembo',
}

BEAUTY_KEY = 'beauty'
FASHION_KEY = 'fashion'


def _move_rows(apps, word, source, target):
    """Re-key the rows standing on a word, through both doors that name it.

    The link added in 0032 is what a row filed at the desk answers on, but a row typed before
    that link — and every row the spreadsheet import wrote — carries only the words ``save()``
    would have copied from it. Without the second pass those rows would keep pointing at the
    vertical their word just left.
    """
    MasterProduct = apps.get_model('products', 'MasterProduct')
    MasterProduct.objects.filter(category=word).update(section_id=target.pk, niche=target.key)
    MasterProduct.objects.filter(
        niche=source.key, category_name__iexact=word.name,
    ).update(section_id=target.pk, niche=target.key)


def reshape(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')

    for key, extra in LANE_IDS.items():
        section = CatalogSection.objects.filter(key=key).first()
        if section is None:
            continue
        ids = list(section.shop_category_ids or [])
        added = [pick for pick in extra if pick not in ids]
        if not added:
            continue
        section.shop_category_ids = ids + added
        section.save(update_fields=['shop_category_ids'])

    fashion = CatalogSection.objects.filter(key=FASHION_KEY).first()
    if fashion is None:
        return

    beauty = CatalogSection.objects.filter(key=BEAUTY_KEY).first()
    if beauty is None:
        # Sit beside fashion rather than at the end: the desk's vertical tree and the picker's
        # rails both order by this column, and beauty is clothes' neighbour in every shop's mind.
        CatalogSection.objects.filter(
            sort_order__gt=fashion.sort_order).exclude(pk=fashion.pk).update(
                sort_order=models.F('sort_order') + 1)
        beauty = CatalogSection.objects.create(
            key=BEAUTY_KEY, name='Beauty & Cosmetics', name_sw='Urembo na Vipodozi',
            shop_category_ids=['cosmetics'], sort_order=fashion.sort_order + 1, is_active=True)

    for order, (word_name, label) in enumerate(BEAUTY_WORDS.items()):
        word = CatalogCategory.objects.filter(name__iexact=word_name).first()
        if word is None:
            # A database whose 0024 ran before beauty was a name anyone could file into: the
            # vertical is created here, so its words arrive with it instead of waiting for
            # somebody at the desk to invent them.
            CatalogCategory.objects.create(
                section=beauty, name=word_name, name_sw=label,
                sort_order=order, is_active=True)
            continue
        if word.section_id == beauty.pk:
            continue
        if word.section_id != fashion.pk:
            # Filed under a third vertical by somebody who meant it. Pulling it in here would
            # move rows they are still working on, on the strength of a name match.
            continue
        _move_rows(apps, word, fashion, beauty)
        word.section = beauty
        word.name_sw = word.name_sw or label
        word.save(update_fields=['section', 'name_sw'])

    fashion.name = 'Fashion'
    fashion.name_sw = 'Mitindo'
    fashion.shop_category_ids = [
        pick for pick in (fashion.shop_category_ids or []) if pick != 'cosmetics']
    fashion.save(update_fields=['name', 'name_sw', 'shop_category_ids'])


def undo(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')

    fashion = CatalogSection.objects.filter(key=FASHION_KEY).first()
    beauty = CatalogSection.objects.filter(key=BEAUTY_KEY).first()

    if beauty is not None and fashion is not None:
        # Rows go back with their words, never deleted: a reverse that dropped the vertical would
        # also drop whatever anybody filed into it.
        for word in CatalogCategory.objects.filter(section=beauty):
            _move_rows(apps, word, beauty, fashion)
            word.section = fashion
            word.save(update_fields=['section'])
        CatalogSection.objects.filter(sort_order__gt=beauty.sort_order).update(
            sort_order=models.F('sort_order') - 1)
        beauty.delete()

    for key, extra in LANE_IDS.items():
        section = CatalogSection.objects.filter(key=key).first()
        if section is None:
            continue
        section.shop_category_ids = [
            pick for pick in (section.shop_category_ids or []) if pick not in extra]
        section.save(update_fields=['shop_category_ids'])

    if fashion is not None:
        fashion.name = 'Fashion & Beauty'
        fashion.name_sw = 'Mitumba na Urembo'
        picks = list(fashion.shop_category_ids or [])
        if 'cosmetics' not in picks:
            picks.append('cosmetics')
        fashion.shop_category_ids = picks
        fashion.save(update_fields=['name', 'name_sw', 'shop_category_ids'])


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0036_catalog_ask_state'),
    ]

    operations = [
        migrations.RunPython(reshape, undo),
    ]
