# Catalog sheets — how the typing team adds products

One sheet per vertical. Fill it, check it, then it goes into the shared catalogue
where a lead turns it on for shops. Nothing reaches a merchant until a lead says so.

Copy [catalog-template.csv](catalog-template.csv) into Google Sheets
(`File → Import → Upload`), or add the same columns to the sheet you already have.

## The columns

| Column | What goes in it | Swahili |
| --- | --- | --- |
| `name` | The product as a customer would read it. **Required.** | Jina |
| `brand` | The maker. Leave blank only if the product has none. | Chapa |
| `category` | The shelf word, exactly as listed. **Required.** | Kundi |
| `section` | The vertical: `food`, `electronics`, `fashion`, … | Sehemu |
| `barcode` | The code on the packet. Blank is fine. **Never guess one.** | Kodi |
| `image_url` | A link to a photo, if there is one. | Picha |
| `warranty` | e.g. `1 year`, `6 months`. Leave blank for groceries. | Dhamana |
| `requires_imei` | `yes` only for phones and anything with an IMEI. | IMEI |
| `sizes` | Optional. Every size this one product comes in. | Saizi |
| `colours` | Optional. Every colour it comes in. | Rangi |

Example rows:

```csv
name,brand,category,section,barcode,image_url,warranty,requires_imei,sizes,colours
Sunco Cooking Oil,Sunco,Cooking Oil,food,6001234567899,,1 year,,1L · 2L · 5L,
Fresh Pilot Lake Milk,Pilot Lake,Dairy,food,,,,,500ml · 1L,
Tecno Spark 20,Tecno,Smartphones,electronics,,https://example.com/spark20.jpg,1 year,yes,64GB · 128GB,bluu · nyeupe
```

## One row per product, not per size

`Sunco Cooking Oil` is one product that happens to come in three sizes, so it is one
row with `1L · 2L · 5L` in the `sizes` column — **not** three rows called
`Sunco Cooking Oil 1L`, `2L`, `5L`. Separately sized rows split one product in every
shop's picker, and a shop can only stock the half the sheet happened to file.

- Write each size the way it is printed on the packet: `20L`, `500ml`, `UK42`, `128GB`.
- A size goes in `sizes` (or a colour in `colours`) even when the packet also prints it
  in the name. The name stays the plain product name.
- `sizes` and `colours` are two columns; a shop chooses from each, so do not mix them
  (`sizes` = `nyekundu` will confuse the picker).
- Sizes that carry their own barcode take it in the same cell as the size only if a lead
  types it in the catalog tab — a sheet keeps one `barcode` per row for the main pack.

A sheet row that wears a size the catalogue already holds under another row — `Ndoo 50L`
beside an `Ndoo` that lists `20L · 30L` — is refused, and the report names the row and the
sizes it offers, because two hundred pasted rows get fixed in the sheet, not in the queue.

## Which shelf words are allowed

Only words a lead has already listed. A sheet cannot create one, because that word
becomes a real shelf inside every shop that taps a product in — a typo would build a
second shelf next to the first one in a thousand shops.

    python manage.py import_catalog --words food

If the product's word is missing, ask a catalogue lead to add it in the catalog tab.
Leads can also see the words that rows already use but nobody has listed:

    python manage.py propose_catalog_words --section food

## The three runs

Always in this order, from the backend folder (`duka_backend`):

    # 1. check — writes nothing, lists every row it would refuse and why
    python manage.py import_catalog grocery.csv --as typist@twende.co.ke

    # 2. file — rows land pending and inactive, shops cannot see them yet
    python manage.py import_catalog grocery.csv --as typist@twende.co.ke --apply

    # 3. a second account publishes the sheet
    python manage.py import_catalog grocery.csv --as typist@twende.co.ke \
        --publish-by lead@twende.co.ke --apply

Row numbers in the report are spreadsheet line numbers, so the sheet gets fixed rather
than the mistake found later. Run 3 can be skipped: a lead also publishes from the
catalog tab, one row at a time.

## What gets refused, and why

- **The same product twice** — `Sunco 5L` and `sunco 5l` are one product, so is the
  same brand and name in a different vertical, and so is `Sunco 10L` next to a filed row
  that already lists `5L · 10L`. Edit the row that exists instead of filing beside it.
- **A barcode already filed** under another product, or one with a wrong check digit
  (a till would sell the wrong item against it). A shop's own code like `SNK-05` is fine.
- **A shelf word nobody listed**, or one listed in a different vertical.
- **A vertical that is not yours** — an account files only where it was granted.
- **After 150 rows in a day**, the rest of the sheet waits. Re-run it the next day: the
  rows already filed are refused as duplicates, not written twice.

## After the sheet is filed

Rows sit in the review queue until a lead publishes them, and every change names who
did it and when (`python manage.py` is not needed for that — the catalog tab shows it).
A row switched off by mistake can be restored for 7 days.
