"""Give every vertical the shelf words its curator is allowed to file into.

Words exist for electronics only (0022), so a food or fashion curator opens the
form and finds an empty dropdown: the vertical cannot be filled until someone
with admin access invents the words first. This migration names them for all
twelve sections up front, which is what makes the picker's pill set the same for
every shop in that trade.

The English ``name`` is the wizard's own wording from the app's category tree,
because ``MasterProduct.category_name`` resolves into (or creates) the shop's own
``Category`` row on a tap — a word that disagrees with the wizard builds a second
shelf for the same thing. ``name_sw`` is the label people read; it lives on the
row so adding a vertical never needs a client release to get its Swahili names.

Idempotent the way 0022 is: a word a curator listed first is kept, and an
existing row only gains the label it was missing. Matching is case-insensitive
because the unique rule is ``(section, Lower(name))``.
"""
from django.db import migrations

#: section key -> [(shelf name, Swahili label), ...]
WORDS = {
    'electronics': [
        ('Smartphones', 'Simu Janja'),
        ('Feature Phones', 'Simu za Kawaida'),
        ('Tablets', 'Tablet'),
        ('Laptops', 'Laptop'),
        ('Chargers & Cables', 'Chaja na Kebo'),
        ('Power Banks', 'Chaji za Nje'),
        ('Audio', 'Vifaa vya Sauti'),
        ('Smartwatches', 'Saa Janja'),
        ('Memory Cards', 'Kadi za Kumbukumbu'),
        ('Flash Drives', 'Pendrive'),
        ('Screen Protectors', 'Kinga Skrini'),
        ('Phone Cases', 'Maganda ya Simu'),
        ('Networking', 'Vifaa vya Mtandao'),
        ('Laptop Accessories', 'Vifaa vya Laptop'),
        ('Televisions', 'Televisheni'),
        ('Cameras & Photography', 'Kamera na Picha'),
    ],
    'vehicles': [
        ('Cars', 'Magari'),
        ('Motorcycles', 'Pikipiki'),
        ('Trucks & Heavy Vehicles', 'Lori na Mavazi'),
        ('Vehicle Parts', 'Vipuri vya Gari'),
        ('Tires & Wheels', 'Tai na Gurudumu'),
        ('Oils & Lubricants', 'Mafuta na Viminwa'),
        ('Vehicle Accessories', 'Vifaa vya Gari'),
        ('Spare Engines', 'Injini za Akiba'),
        ('Car Batteries', 'Betri za Gari'),
        ('Car Paint', 'Rangi ya Gari'),
        ('Bicycles', 'Baisini'),
        ('Car Audio', 'Sauti ya Gari'),
    ],
    'fashion': [
        ('Men Clothing', 'Nguo za Wanaume'),
        ('Women Clothing', 'Nguo za Wanawake'),
        ('Children Clothing', 'Nguo za Watoto'),
        ('Shoes', 'Viatu'),
        ('Bags & Luggage', 'Mikoba na Mizigo'),
        ('Jewelry', 'Vito'),
        ('Watches', 'Saa za Mkononi'),
        ('Undergarments', 'Nguo za Ndani'),
    ],
    # Cosmetics and hair care are their own trade with their own typing team, so they left
    # fashion's list instead of standing in two verticals at once. The section row itself is
    # written by 0037: on a database older than that migration this key names nothing and is
    # skipped, and 0037 files these same words as it creates the vertical. A database that ran
    # this file while they sat under fashion has them moved, never re-created.
    'beauty': [
        ('Cosmetics', 'Kosmetiki'),
        ('Hair Care Products', 'Nywele na Bidhaa za Wele'),
        ('Perfumes', 'Manukizu'),
        ('Beauty Tools', 'Vifaa vya Urembo'),
    ],
    'home': [
        ('Furniture', 'Samani'),
        ('Kitchen Equipment', 'Vifaa vya Jikoni'),
        ('Home Appliances', 'Vifaa vya Umeme Nyumbani'),
        ('Home Decoration', 'Mapambo ya Nyumba'),
        ('Bedding & Mattress', 'Mabatoo na Malazi'),
        ('Cleaning Supplies', 'Vifaa vya Usafi'),
        ('Crockery & Cutlery', 'Vikombe na Vyunguko'),
        ('Lighting', 'Mwanga'),
        ('Curtains & Blinds', 'Viteba'),
        ('Storage & Organisers', 'Vifaa vya Kuhifadhi'),
        ('Rugs & Carpets', 'Mati'),
        ('Gardening Tools', 'Zana za Bustani'),
    ],
    'food': [
        ('Fresh Food', 'Nyogoo'),
        ('Packaged Food', 'Chakula Kavu'),
        ('Beverages', 'Vinywaji'),
        ('Snacks', 'Vitafunwa'),
        ('Restaurants & Takeaway', 'Chakula Tayari'),
        ('Meat & Fish', 'Nyama na Samaki'),
        ('Dairy', 'Maziwa na Jibini'),
        ('Cooking Oil', 'Mafuta ya Kupikia'),
        ('Spices', 'Viungo'),
        ('Bread & Cakes', 'Mkate na Keki'),
        ('Water & Soft Drinks', 'Maji na Vinywaji Baridi'),
        ('Sugar & Salt', 'Sukari na Chumvi'),
    ],
    'health': [
        ('Medicine', 'Dawa'),
        ('Pharmacy Products', 'Bidhaa za Duka la Dawa'),
        ('Vitamins & Supplements', 'Virutubisho'),
        ('Medical Equipment', 'Vifaa vya Hospitali'),
        ('Hygiene Products', 'Bidhaa za Usafi'),
        ('Mother & Baby', 'Mama na Mtoto'),
        ('Health Monitors', 'Vipimo vya Afya'),
        ('First Aid', 'Huduma ya Kwanza'),
        ('Personal Care', 'Utunzaji wa Mwili'),
        ('Sanitary Pads', 'Pedi'),
        ('Family Planning', 'Kuzuza Mimba'),
        ('Bandages & Syringes', 'Unde na Sindano'),
    ],
    'education': [
        ('Books', 'Vitabu'),
        ('School Supplies', 'Vifaa vya Shuleni'),
        ('Office Supplies', 'Vifaa vya Ofisini'),
        ('Stationery', 'Vifaa vya Kuandikia'),
        ('Exercise Books', 'Daftari'),
        ('Uniforms', 'Sare za Shuleni'),
        ('School Bags', 'Mikoba ya Shuleni'),
        ('Desks & Chairs', 'Meza na Viti vya Shuleni'),
        ('Lab Equipment', 'Vifaa vya Maabara'),
        ('Printer Ink', 'Tuja za Printer'),
        ('Past Papers', 'Mitihani Iliyopita'),
        ('Musical Instruments', 'Vifaa vya Muziki'),
    ],
    'construction': [
        ('Building Materials', 'Vifaa vya Ujenzi'),
        ('Hand & Power Tools', 'Zana'),
        ('Plumbing Materials', 'Vifaa vya Mabomba'),
        ('Electrical Supplies', 'Vifaa vya Umeme'),
        ('Cement & Steel', 'Simenti na Chuma'),
        ('Paint', 'Rangi'),
        ('Timber', 'Mbao'),
        ('Bricks & Blocks', 'Bata na Blocs'),
        ('Roofing', 'Vifaa vya Paa'),
        ('Tiles', 'Taillari'),
        ('Nails & Screws', 'Misamari'),
        ('Welding Materials', 'Vifaa vya Muzingi'),
    ],
    'agriculture': [
        ('Crops & Seeds', 'Mbegu na Mazao'),
        ('Fertilizers', 'Mbolea'),
        ('Farm Tools', 'Zana za Kilimi'),
        ('Livestock Supplies', 'Vifaa vya Mifugo'),
        ('Pesticides', 'Dawa za Wadudu'),
        ('Irrigation', 'Vifaa vya Kumwagilia'),
        ('Animal Feed', 'Foddo'),
        ('Greenhouse Materials', 'Vifaa vya Glawusi'),
        ('Water Pumps', 'Pampu za Maji'),
        ('Poultry Supplies', 'Bidhaa za Kuku'),
        ('Fish Supplies', 'Bidhaa za Uvuvi'),
        ('Fencing & Gates', 'Zizi na Milango'),
    ],
    'sports': [
        ('Sports Equipment', 'Vifaa vya Michezo'),
        ('Gym & Fitness', 'Zoezi la Mwili'),
        ('Outdoor Activities', 'Shughuli za Nje'),
        ('Games & Toys', 'Vichekesho'),
        ('Balls', 'Mipira'),
        ('Sportswear', 'Nguo za Michezo'),
        ('Football Boots', 'Viatu vya Mpira'),
        ('Swimming Gear', 'Vifaa vya Kuogelea'),
        ('Camping Equipment', 'Vifaa vya Kamping'),
        ('Bats & Rackets', 'Fyeka na Raketi'),
        ('Fitness Machines', 'Mashine za Zoezi'),
        ('Trophies & Medals', 'Trofei na Medali'),
    ],
    'services': [
        ('Repair Services', 'Huduma za Ukarabati'),
        ('Delivery Services', 'Huduma za Ufikishaji'),
        ('Cleaning Services', 'Huduma za Usafi'),
        ('Freelance Services', 'Huduma za Wataalamu'),
        ('Tailoring', 'Huduma za Ukataji'),
        ('Transport', 'Huduma za Usafiri'),
        ('Salon & Barber', 'Huduma za Nywele'),
        ('Photography', 'Huduma za Picha'),
        ('Events & Catering', 'Huduma za Matukio'),
        ('Printing Services', 'Huduma za Upigaji'),
        ('Consulting', 'Huduma za Ushauri'),
        ('Security Services', 'Huduma za Usalama'),
    ],
    'digital': [
        ('Software', 'Programu'),
        ('Subscriptions', 'Usajili wa Huduma'),
        ('Online Courses', 'Kozi za Mtandaoni'),
        ('Digital Products', 'Bidhaa za Kidijitali'),
        ('Airtime & Utilities', 'Airtime na Minjari'),
        ('Vouchers', 'Vocha'),
        ('Gift Cards', 'Kadi za Zawadi'),
        ('E-books', 'Vitabu vya Electroniki'),
        ('Domains & Hosting', 'Domain na Hosting'),
        ('Antivirus', 'Programu ya Kinga'),
        ('Design Services', 'Huduma za Ubunifu'),
        ('Digital Art', 'Sanaa ya Kidijitali'),
    ],
}


def _label_existing(CatalogCategory, section, name, name_sw):
    """Stamp the Swahili label onto a word a curator or 0022 already listed."""
    row = CatalogCategory.objects.filter(section=section, name__iexact=name).first()
    if row is None:
        return False
    if not row.name_sw:
        row.name_sw = name_sw
        row.save(update_fields=['name_sw'])
    return True


def seed_words(apps, schema_editor):
    CatalogSection = apps.get_model('products', 'CatalogSection')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')

    for key, pairs in WORDS.items():
        section = CatalogSection.objects.filter(key=key).first()
        if section is None:
            continue
        for order, (name, name_sw) in enumerate(pairs):
            if _label_existing(CatalogCategory, section, name, name_sw):
                continue
            CatalogCategory.objects.create(
                section=section, name=name, name_sw=name_sw,
                sort_order=order, is_active=True,
            )


def drop_words(apps, schema_editor):
    """Reverse only what this migration listed; 0022's words stay untouched."""
    CatalogSection = apps.get_model('products', 'CatalogSection')
    CatalogCategory = apps.get_model('products', 'CatalogCategory')
    for key, pairs in WORDS.items():
        section = CatalogSection.objects.filter(key=key).first()
        if section is None:
            continue
        CatalogCategory.objects.filter(
            section=section, name__in=[name for name, _ in pairs]
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0023_catalogcategory_name_sw'),
    ]

    operations = [
        migrations.RunPython(seed_words, drop_words),
    ]
