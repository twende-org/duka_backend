# Fitment backfill audit — Prompt 7 (read-only, dry-run)

Audited 2027-01-01 against **`duka_backend/db.sqlite3`** (the local dev catalogue the vehicles sheet was
filed into): 279 `MasterProduct` rows — 223 electronics, 51 vehicles, 4 food, 1 unsectioned.

**Nothing was changed.** No migration ran, no row was edited or deleted, no `FitmentTarget` or
`MasterProductCompatibility` was created. Confirmed after the reads:
`FitmentTarget.objects.count() = 0`, `MasterProductCompatibility.objects.count() = 0`,
`MasterProduct.objects.count() = 279` — the same figures as before. The sweep was three throwaway
scripts in `/tmp`, not commands in the repo.

**Read "[What actually ran, and where](#what-actually-ran-and-where-2027-01-01)" before acting on any
table below.** This document is the audit that preceded the run; the counts and the open questions
changed once it was applied in dev and then in production.

Two facts that shape every table below:

1. **This database holds no fitment vocabulary at all.** 0 targets, so the column
   `proposed full_path` is `(new)` on every row — nothing here can be matched to an existing branch.
   Production may differ: the desk has been live since Build 2 and a curator may have filed branches
   there. Re-run this sweep against production before any move is applied.
2. **No typist has asked for a fit yet either** — 0 `CatalogEdit` rows of kind `fitment`, so the
   "someone already said this is a model" signal that `backfill_variants` uses is silent here.
   Every judgement below comes from the word, its field, and the product it sits on.

A value appears in **exactly one** table. Engine-shaped values (2L, D4D, 2KD) go to Table 4 even when
they ride inside a model word, so an engine is never counted as a vehicle.

Confidence means: *how sure the proposed action is*, not how sure the word is a name.

**How the brief was read.** `【entity-Samsung¦canonical_name=Samsung】` in the examples was taken as the
brand word **Samsung**. "Product name" was read as the master catalogue row's name; the shop's own
shelves were checked too and are covered under "What a backfill cannot reach".

---

## The approval (2027-01-01) and what the lead corrected

Approved to build, with four corrections that overrule the tables above. They live in
`apps/products/fitment_backfill.py`, which is now the single mapping the commands read:

- **Canter** is a **Mitsubishi Fuso**, not an Isuzu. Isuzu gets no branch.
- **Boxer** is a **Bajaj**, not a TVS. **Ax100** is a **Suzuki**, not a TVS.
- **Mazda** and **Nissan** are filed as *makes only* — no model was ever named on those rows.
- The **Apple** branch (iPhone 11, 12, 13, 15) is **tree only**: a claim needs a person to measure the
  glass. **Super Series**, **Super Custom** and **Fieldviz** get no branch at all — decision pending.
  Bare `1.4`, `2.2`, `3.0` and a maker with no model (`Tecno`, `Infinix`) are not claimed either.

The commands, in the order they must run — each reports before it writes, and none writes without
`--apply`:

```
python manage.py seed_fitment_targets            # the approved branches, no writes
python manage.py seed_fitment_targets --apply
python manage.py backfill_fitment                # every move, keep and skip on this database
python manage.py backfill_fitment --apply        # claims filed unverified, sizes pruned, ledger written
python manage.py backfill_variants --apply       # refuses while an approved model word is still a size
```

A value the mapping does not name is left exactly as filed. Where production differs from this
database — the desk has been live, and a curator may have filed a branch or renamed one — the seed
reports the branch it found and leaves it alone rather than overwriting it.

---

## What actually ran, and where (2027-01-01)

**Dev — applied, in the order above.** `db.sqlite3`: 29 branches filed, **30 claims** written
`is_verified=False`, 25 size spellings pruned out of `size_options`, an audit row per changed row, and
`backfill_variants --apply` clean. A second `backfill_fitment --dry-run` after the write reported
**0 moves**, which is the proof the pass is finished rather than merely run. Names and attributes were
left alone; every barcode and every code claim is byte-identical to the pre-run backup.

**Production — deployed and applied the same day.** CI run #70, commit `bb0d0e7`:
migrations `0039_brands`, `0040_fitment`, `0041_masterproduct_warranty_months` and
`0042_masterproductvariant` applied in the one-off container; `seed_electronics_catalog` now runs
**dry-run in the pipeline** and reported `222 catalog entries: 0 to create, 222 already present`;
all three api replicas answered the health loop. The lead then ran the seed, the backfill and the brand
backfill by hand against a verified backup
(`~/backups/duka-pre-fitment-2027-01-01.dump`, 338K, sha256 recorded in the release note). Final
production state: **222 masters, all 222 linked to 29 brands, 29 fitment targets, 5 unverified claims,
0 variant rows.**

**The gap that matters.** Production holds only the 222 seeded electronics rows. The 51 vehicles rows
and 4 food rows this audit is mostly about — every `Hiace`, `Canter`, `Boxer` and `2.5 D4D` in Tables 1
to 4 — exist **only in the dev database**, so 30 of dev's moves had nothing to act on in production.
Production's 5 claims are the handset words inside glass and case names, and nothing was pruned, because
no production row carries a size chip. The tables above are therefore the dev record and the reading a
curator needs when the vehicles sheet lands, not a production backlog.

**How vehicle and food content enters production: the catalogue sheet, never the dev database.**
`import_catalog` judges a line against the words the vertical holds and refuses what it cannot place, so
the rows arrive reviewed, credited and auditable. Copying `db.sqlite3` or restoring a dev dump into
production would carry dev's test stock, hand-typed shelves, typist credit rows and curator grants along
with the catalogue, and because a row's identity is folded brand plus name, a copied row silently claims
a barcode and a code that a production row already owns.

### Next at the desk, in order

1. **Verify the 5 claims.** They were filed unverified by the backfill with the column they came from in
   `fit_note`. A tempered glass for four different handsets is a promise the till cannot keep — see
   "Claims that read wrong" — so a curator measures the glass or turns the claim down.
2. **Set the brand types.** All 29 filed makers default to `genuine`. The box says otherwise for the
   Masuma, KingLine and Universal rows, and a part filed as genuine that is not is a warranty dispute.
3. **Review `Universal` as a maker.** It sits on 14 rows. It is a claim about fitment, not a company, and
   it is the one brand a shop filter will get wrong if it is left looking like the others.
4. **Review the refusals the mapping recorded.** `iPhone 11-15` (a range), `Samsung A-Series` (one word,
   roughly fifteen handsets) and `Tecno` / `Infinix` alone (a maker with no model) were deliberately left
   as text. Filing them is a person's call, made with the glass in hand.

`backfill_variants` has not been applied to production, and it does not need to be yet: the variant
mirror fills itself from the option lists on the next full save of a row, so it starts to matter when
someone files sizes, not before.

---

## Table 1 — a vehicle or handset hiding in `size_options`

| master_id | name | brand | category | field | value | proposed FitmentTarget full_path | conf | action |
|---|---|---|---|---|---|---|---|---|
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Hiace 2L` | Toyota > Hiace (new) + engine 2L (new) | medium | move-to-compatibility (split: model + engine) |
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Hiace D4D` | Toyota > Hiace (new) + engine D4D (new) | medium | move-to-compatibility (split; D4D covers 2.5 and 3.0) |
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Vitz` | Toyota > Vitz (new) | high | move-to-compatibility |
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Ipsum` | Toyota > Ipsum (new) | high | move-to-compatibility |
| 7b1f9cd2 | Brake Shoe Set | Ferodo | Vehicle Parts | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| 7b1f9cd2 | Brake Shoe Set | Ferodo | Vehicle Parts | size_options | `Super Custom` | Toyota > Hiace > Super Custom (new) | medium | needs-lead-decision (a grade, or a model of its own?) |
| 7b1f9cd2 | Brake Shoe Set | Ferodo | Vehicle Parts | size_options | `Mazda` | Mazda (new, make) | medium | move-to-compatibility at make level (a model was never named) |
| 7b1f9cd2 | Brake Shoe Set | Ferodo | Vehicle Parts | size_options | `Nissan` | Nissan (new, make) | medium | move-to-compatibility at make level |
| d3023f5f | Clutch Kit | Masuma | Vehicle Parts | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| d3023f5f | Clutch Kit | Masuma | Vehicle Parts | size_options | `Canter` | Isuzu > Canter (new) | high | move-to-compatibility |
| d3023f5f | Clutch Kit | Masuma | Vehicle Parts | size_options | `Mazda` | Mazda (new, make) | medium | move-to-compatibility at make level |
| 431586e5 | Oil Filter | Masuma | Vehicle Parts | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| 431586e5 | Oil Filter | Masuma | Vehicle Parts | size_options | `Prado` | Toyota > Prado (new) | high | move-to-compatibility |
| 431586e5 | Oil Filter | Masuma | Vehicle Parts | size_options | `Canter` | Isuzu > Canter (new) | high | move-to-compatibility |
| 431586e5 | Oil Filter | Masuma | Vehicle Parts | size_options | `Fieldviz` | ? > Fieldviz (new) | medium | move-to-compatibility — parent make is a lead call |
| d5842815 | Radiator | KPT | Vehicle Parts | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| d5842815 | Radiator | KPT | Vehicle Parts | size_options | `Prado` | Toyota > Prado (new) | high | move-to-compatibility |
| d5842815 | Radiator | KPT | Vehicle Parts | size_options | `Noah` | Toyota > Noah (new) | high | move-to-compatibility |
| d5842815 | Radiator | KPT | Vehicle Parts | size_options | `Fieldviz` | ? > Fieldviz (new) | medium | move-to-compatibility — parent make is a lead call |
| eaddde5a | Mud Flap Set | KingLine | Vehicle Accessories | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| eaddde5a | Mud Flap Set | KingLine | Vehicle Accessories | size_options | `Mazda` | Mazda (new, make) | medium | move-to-compatibility at make level |
| eaddde5a | Mud Flap Set | KingLine | Vehicle Accessories | size_options | `Isuzu` | Isuzu (new, make) | medium | move-to-compatibility at make level — `Canter` sits on two other rows |
| 7980b505 | Rubber Floor Mat | KingLine | Vehicle Accessories | size_options | `Hiace` | Toyota > Hiace (new) | high | move-to-compatibility |
| 7980b505 | Rubber Floor Mat | KingLine | Vehicle Accessories | size_options | `Fieldviz` | ? > Fieldviz (new) | medium | move-to-compatibility — parent make is a lead call |
| 7980b505 | Rubber Floor Mat | KingLine | Vehicle Accessories | size_options | `Mazda` | Mazda (new, make) | medium | move-to-compatibility at make level |
| 7980b505 | Rubber Floor Mat | KingLine | Vehicle Accessories | size_options | `Universal` | Universal (no section) | high | keep-as-size — it names no vehicle, and that is the honest answer |
| f311d40e | Motorcycle Brake Shoe | TVS | Motorcycles | size_options | `Boxer` | TVS > Boxer (new) | high | move-to-compatibility |
| f311d40e | Motorcycle Brake Shoe | TVS | Motorcycles | size_options | `Ax100` | TVS > Ax100 (new) | high | move-to-compatibility |
| f311d40e | Motorcycle Brake Shoe | TVS | Motorcycles | size_options | `Super Series` | TVS > Super Series (new) | medium | needs-lead-decision — a range (Super 100, Super MX), not one bike |
| caf6cbd5 | Kesi ya Silikoni | Oraimo | Phone Cases | size_options | `iPhone 15` | Apple > iPhone 15 (new) | high | move-to-compatibility |
| caf6cbd5 | Kesi ya Silikoni | Oraimo | Phone Cases | size_options | `iPhone 16` | Apple > iPhone 16 (new) | high | move-to-compatibility |
| caf6cbd5 | Kesi ya Silikoni | Oraimo | Phone Cases | size_options | `Spark 20` | Tecno > Spark > Spark 20 (new) | high | move-to-compatibility |
| ea3b857b | Valve Stem | Tyrex | Tires & Wheels | size_options | `Car` | — | high | keep-as-size — a vehicle class, not a fitment |
| ea3b857b | Valve Stem | Tyrex | Tires & Wheels | size_options | `Motorcycle` | — | high | keep-as-size |
| ea3b857b | Valve Stem | Tyrex | Tires & Wheels | size_options | `Bicycle` | — | high | keep-as-size |

35 values on 10 master rows. `Hiace` is the single worst offender: **6 approved rows** carry it as a
size, and none of them name Toyota anywhere a query can look.

## Table 2 — a model inside the product name (brackets or slashes)

| master_id | name | brand | category | field | value | proposed FitmentTarget full_path | conf | action |
|---|---|---|---|---|---|---|---|---|
| 16c19d5b | Clear Tempered Glass (Samsung A15/A25/A54) | Universal | Screen Protectors | name | `A15` | Samsung > Galaxy A > A15 (new) | high | move-to-compatibility |
| 16c19d5b | Clear Tempered Glass (Samsung A15/A25/A54) | Universal | Screen Protectors | name | `A25` | Samsung > Galaxy A > A25 (new) | high | move-to-compatibility |
| 16c19d5b | Clear Tempered Glass (Samsung A15/A25/A54) | Universal | Screen Protectors | name | `A54` | Samsung > Galaxy A > A54 (new) | high | move-to-compatibility |
| 4aaa1601 | Clear Tempered Glass (Tecno Spark 20 / Infinix Hot 40) | Universal | Screen Protectors | name | `Spark 20` | Tecno > Spark > Spark 20 (new) | high | move-to-compatibility |
| 4aaa1601 | Clear Tempered Glass (Tecno Spark 20 / Infinix Hot 40) | Universal | Screen Protectors | name | `Hot 40` | Infinix > Hot > Hot 40 (new) | high | move-to-compatibility |
| e0288c32 | Clear Tempered Glass (iPhone 11/12/13/15) | Universal | Screen Protectors | name | `iPhone 11` | Apple > iPhone 11 (new) | high | move-to-compatibility |
| e0288c32 | Clear Tempered Glass (iPhone 11/12/13/15) | Universal | Screen Protectors | name | `iPhone 12` | Apple > iPhone 12 (new) | high | move-to-compatibility |
| e0288c32 | Clear Tempered Glass (iPhone 11/12/13/15) | Universal | Screen Protectors | name | `iPhone 13` | Apple > iPhone 13 (new) | high | move-to-compatibility |
| e0288c32 | Clear Tempered Glass (iPhone 11/12/13/15) | Universal | Screen Protectors | name | `iPhone 15` | Apple > iPhone 15 (new) | high | move-to-compatibility — but see "claims that read wrong" |
| e2c82be5 | Clear Silicone Case (iPhone 11-15) | Universal | Phone Cases | name | `iPhone 11-15` | — | medium | needs-lead-decision — a range is not a target; expand to five models or file a family |
| 94d1bb17 | Clear Silicone Shockproof Case (Samsung A-Series) | Universal | Phone Cases | name | `A-Series` | Samsung > Galaxy A (new, family) | medium | needs-lead-decision — claim the family, or the models it actually covers |
| fbfb71d8 | Clear Silicone Case (Tecno / Infinix) | Universal | Phone Cases | name | `Tecno / Infinix` | Tecno (new, make) / Infinix (new, make) | medium | needs-lead-decision — two makers, no model: nothing a customer can be promised |
| 6f2fd4b5 | Leather Flip Wallet Cover (Universal/Popular Models) | Universal | Phone Cases | name | `Universal/Popular Models` | — | high | keep-as-name — no model is named, so there is nothing to move |
| d71f6d7b | Car Tyre 185/65 R15 | Goodyear | Tires & Wheels | name | `185/65 R15` | — | high | keep-as-part-code — the slash is a tyre spec, not a list |

14 values on 8 master rows. All 7 accessory rows with a bracket already say `type = 'Model-fit glass'`
or `'Clear silicone'` in `attributes` — the typist knew the bracket was a fit list.

## Table 3 — free text in `attributes`

**No row in this database has an attribute key named `fitment`, `compatibility` or `fits`.** The 279
rows use 20 keys, all specifications: `storage` (137), `ram` (117), `type` (40), `network` (37),
`capacity` (20), `cpu` (15), `camera` (15), `output` (12), `condition` (12), `port` (9), `length` (6),
`battery` (6), and 8 more. The vehicles lane carries **no attributes at all** — every fit claim there is
in `size_options` or the name.

| master_id | name | brand | category | field | value | proposed FitmentTarget full_path | conf | action |
|---|---|---|---|---|---|---|---|---|
| 16c19d5b | Clear Tempered Glass (Samsung A15/A25/A54) | Universal | Screen Protectors | attributes.type | `Model-fit glass` | — | high | keep-as-attribute — the models are already in the name (Table 2) |
| 4aaa1601 | Clear Tempered Glass (Tecno Spark 20 / Infinix Hot 40) | Universal | Screen Protectors | attributes.type | `Model-fit glass` | — | high | keep-as-attribute |
| e0288c32 | Clear Tempered Glass (iPhone 11/12/13/15) | Universal | Screen Protectors | attributes.type | `Model-fit glass` | — | high | keep-as-attribute |
| 39c2c698 | Tempered Glass Screen Protector | Oraimo | Screen Protectors | attributes.type | `Universal fit` | Universal (no section) | high | keep-as-attribute — it names nothing to claim |
| 1477766d | Privacy Tempered Glass | Universal | Screen Protectors | attributes.type | `Privacy, universal fit` | Universal (no section) | high | keep-as-attribute |
| 79387deb | 3-in-1 Multi Charging Cable | Universal | Chargers & Cables | attributes.connectors | `USB-C / micro-USB / Lightning` | — | high | keep-as-attribute — the cable's own ends, not what it fits |

## Table 4 — engine codes and displacements, kept apart from models

These are **not** vehicles and must never be moved as if they were. `2L` is a Toyota engine; `2L` on a
jerrycan is two litres. Nothing in the value tells them apart — only the product does.

| master_id | name | brand | category | field | value | reading | conf | action |
|---|---|---|---|---|---|---|---|---|
| 39fa1905 | Salvage Engine 2.5 D4D | Toyota | Spare Engines | size_options | `2KD` | engine code | high | keep-as-size — the engine *is* the item |
| 39fa1905 | Salvage Engine 2.5 D4D | Toyota | Spare Engines | size_options | `1KD` | engine code | high | keep-as-size |
| 39fa1905 | Salvage Engine 2.5 D4D | Toyota | Spare Engines | size_options | `2L` | engine code | high | keep-as-size |
| f670126d | Salvage Engine 2L | Toyota | Spare Engines | size_options | `2C` | engine code | high | keep-as-size |
| f670126d | Salvage Engine 2L | Toyota | Spare Engines | size_options | `3Y` | engine code | high | keep-as-size |
| f670126d | Salvage Engine 2L | Toyota | Spare Engines | size_options | `7A` | engine code | high | keep-as-size |
| f670126d | Salvage Engine 2L | Toyota | Spare Engines | size_options | `4A` | engine code | high | keep-as-size |
| e8cf6704 | Water Pump | SKF | Vehicle Parts | size_options | `2L` | engine code | medium | move-to-compatibility as an engine node — under a model the lead names |
| e8cf6704 | Water Pump | SKF | Vehicle Parts | size_options | `2.5 D4D` | engine code | medium | move-to-compatibility as an engine node |
| e8cf6704 | Water Pump | SKF | Vehicle Parts | size_options | `3.0` | displacement | low | needs-lead-decision — a litre figure names no vehicle |
| 8e686096 | Fuel Filter | Bosch | Vehicle Parts | size_options | `2.5 D4D` | engine code | medium | move-to-compatibility as an engine node |
| 8e686096 | Fuel Filter | Bosch | Vehicle Parts | size_options | `1.4` | displacement | low | needs-lead-decision |
| 8e686096 | Fuel Filter | Bosch | Vehicle Parts | size_options | `2.2` | displacement | low | needs-lead-decision |
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Hiace 2L` → the `2L` half | engine code | medium | move as Toyota > Hiace > 2L (new); the model half is in Table 1 |
| a39a8383 | Air Filter | Masuma | Vehicle Parts | size_options | `Hiace D4D` → the `D4D` half | engine family | medium | move as Toyota > Hiace > D4D (new); D4D spans 2.5 and 3.0, so the lead picks the code |

15 values on 5 master rows. Both salvage-engine rows keep their lists entirely: a second-hand engine is
sold **by** engine code, so `2KD` there is a size in the real sense — while the same `2KD` on a filter or
a pump would be a fitment claim.

## Table 5 — read and cleared: real sizes and part codes that stay

Every value was read, not sampled: **156 `size_options` entries on 49 rows (112 distinct values)** and
**48 `colour_options` entries on 18 rows (17 distinct values)**. These are the shapes found and left
alone:

| shape | values found | on | verdict |
|---|---|---|---|
| garment / helmet | `S`, `M`, `L`, `XL` | RCB Motorcycle Helmet | keep-as-size |
| capacity / volume | `0.8L`, `1L`, `4L`, `5L`, `20L`, `50L`, `60L`, `208L`, `209L`, `250ml`, `500ml`, `500g`, `1kg`, `3kg`, `5kg`, `15L`, `25L` | oils, thinner, putty, grease, buckets | keep-as-size |
| battery capacity | `45Ah`, `60Ah`, `75Ah`, `85Ah`, `100Ah`, `5Ah`, `7Ah`, `9Ah`, `12Ah` | car + motorcycle batteries | keep-as-size |
| belt / section code | `A-32`, `A-34`, `A-38`, `A-42`, `A-46` | Gates + Mitsuboshi Fan Belt | keep-as-part-code |
| chain pitch | `420`, `428`, `428H`, `520` | CHOHO Chain Sprocket Kit | keep-as-part-code |
| spark plug code | `BPR6ES`, `BP6HS`, `CPR8EA-9` | NGK Spark Plug | keep-as-part-code |
| tyre / tube designation | `185/65 R15`, `195/65 R15`, `205/55 R16`, `215/60 R16`, `275-19`, `300-17`, `300-18`, `325-19`, `350-19`, `26 x 1.75`, `26 x 2.125`, `27.5 x 1.95`, `116 links`, `136 links` | tyres, tubes, chains | keep-as-part-code |
| audio fitment-by-dimension | `4 inch`, `6.5 inch`, `6x9 inch`, `10 inch`, `12 inch`, `15 inch`, `Single DIN`, `Double DIN`, `2 Channel`, `4 Channel` | Pioneer, Boss | keep-as-size — this is what the head unit accepts, not what vehicle it goes in |
| position / seating | `Front`, `Rear`, `Left`, `Right`, `5 Seater`, `7 Seater`, `14 Seater` | KYB, Depo, Everest | keep-as-size |
| length / area | `35cm`, `38cm`, `40cm x 5m`, `152cm x 30m` | steering cover, tint film | keep-as-size |
| colours | `nyekundu`, `buluu`, `njeusi`, `Black`, `White`, `Red`, `Blue`, `Green`, `Silver`, `Yellow`, `Beige`, `Brown`, `Grey`, `Chrome`, `Smoke`, `Bronze`, `Gold` | 18 rows, 48 entries | keep-as-size — no colour list hides a vehicle |

`38T`, `41T`, `STD` and `0.25` from the brief **do not occur in this database**. Their shapes are
recorded so a production run reads them the same way: a digit pair with a `T` suffix and no unit is a
tyre or rim designation, `STD` is a trim level, a bare decimal is a measure — all keep-as-size, none a
model.

---

## Summary

### By lane

| lane | values reported | move-to-compatibility | keep | needs-lead-decision |
|---|---|---|---|---|
| vehicles | 48 | 31 | 12 | 5 |
| electronics | 22 | 12 | 7 | 3 |
| food / unsectioned | 0 | 0 | 0 | 0 |
| **total** | **70** | **43** | **19** | **8** |

### By confidence

| confidence | values | what it means |
|---|---|---|
| high | 46 | the word is a name this trade sells against, or is plainly a measure — a curator should not have to re-read it |
| medium | 21 | a real product line whose parent, depth or exact engine code is a judgement |
| low | 3 | a bare displacement (`1.4`, `2.2`, `3.0`) that names no vehicle at all |

25 distinct master rows are involved — all of them `review_status=approved` and `is_active=True`, so
every compatibility row a curator files from this table will surface in the picker on the same save
(`fitting_master_ids` gates on exactly those two columns).

### Values with no matching FitmentTarget

**All 43 move-to-compatibility values.** Nothing exists to match against in this database, so the tree
below is the whole ask. It is not created by this audit — it is for a lead to approve, then file under
Catalogue → Fitments.

**vehicles**

| make | model | engine (deepest the desk can name) |
|---|---|---|
| Toyota | Hiace, Prado, Vitz, Ipsum, Noah | Hiace > 2L, Hiace > D4D |
| Isuzu | Canter | — |
| TVS | Boxer, Ax100, Super Series *(series or per-model?)* | Boxer > BM150 *(named in Build 1's docs, not in this data)* |
| Mazda | *(no model on any row — 4 claims sit at make level)* | — |
| Nissan | *(no model on any row)* | — |
| **undecided parent** | Fieldviz (3 rows) — a Mitsubishi in the trade, but nothing here says so | — |

**electronics** (device targets; only the models an accessory row actually claims)

| make | family | model |
|---|---|---|
| Apple | iPhone | iPhone 11, iPhone 12, iPhone 13, iPhone 15, iPhone 16 |
| Samsung | Galaxy A | A15, A25, A54 |
| Tecno | Spark | Spark 20 |
| Infinix | Hot | Hot 40 |

**shared**: `Universal` — one target filed with no section, which is how the tree already means
"nobody's and therefore everyone's". `Car` / `Motorcycle` / `Bicycle` stay sizes unless the lead wants
vehicle *classes* as targets; that is a design decision, not a backfill.

Depth note before a lead approves: the desk's own read walks three parent joins, so
`make > model > engine` is the deepest address this app can name in a picker. Every branch proposed
above fits inside it; a fourth level (`Toyota > Hiace > 2L > 2005-2012`) would be unfileable and must
go into `fit_note` instead.

## Claims that read wrong (a person, not a script)

1. `e0288c32` — one tempered glass for iPhone 11/12/13/15. Those four handsets have different glass
   sizes. The models are real fitment words, but the claim itself is probably false as filed.
2. `e2c82be5` — "iPhone 11-15" as a case size: four or five models depending on how the dash is read,
   and a 11 case does not fit a 15.
3. `fbfb71d8` — "Tecno / Infinix" is two manufacturers and no product. A customer searching a Spark 20
   must not be sent here on the strength of a make.
4. `7b1f9cd2` — `Mazda`, `Nissan`, `Super Custom` share one brake shoe list with `Hiace`. Either the
   set really covers three makes (plausible for a drum shoe) or a typist copied a price-list header.
5. `94d1bb17` — "Samsung A-Series" would claim roughly fifteen handsets from one word.

## What a backfill cannot reach

- **A shop's own shelf name is not migratable.** Locally there are 4 shelves linked to a catalogue row
  and 3 hand-typed shelves; none of the hand-typed ones carry a bracketed model, so nothing is stranded
  today. But a shop that has typed "Glass ya Hiace" into its own product keeps that word in its own name
  whatever the catalogue does — the backfill moves master rows, and Build 4's shelf search reaches those
  hand-named rows only through the master link, not the text.
- **`condition` words sitting in a name are a different mistake.** `Galaxy S21 Ultra (Refurb)`,
  `Galaxy S22 Ultra (Refurb)`, `Galaxy S23 Ultra (Refurb)` and `iPhone SE (2020)` were examined and
  rejected as fitments: the bracket is the item's own condition or generation, not what it fits. A
  handset row is a product, not a promise about another product — none of the 115 smartphone, 13 feature
  phone, 15 laptop, 7 tablet or 6 smartwatch rows are in Table 1 or 2 for that reason. `(Refurb)` does
  belong in the row's `condition`, which is a separate cleanup and not part of this ask.
- **Words that mean two things in two lanes.** `Spark` is a Chevrolet and a Tecno; `Note` is a Nissan and
  an Infinix; "Spark Plug" is a part, not a handset. The sweep matched them and this audit threw them
  out — which is why the proposed tree is filed **per section**, and a `Spark 20` target that is not
  scoped to the electronics lane would answer a vehicle search with a phone case.
- **A `--apply` from `backfill_variants` must not be run first.** It writes every size into the variant
  mirror, models included, and the model words would then look like approved sizes on a thousand shop
  pickers. The suspicious list it prints is the same list as Table 1; the decision stays with a curator.

## Appendix — the 25 master rows in full

| id (short) | full master_id | row |
|---|---|---|
| a39a8383 | a39a8383-16b3-496a-a6c5-b69e744e73bb | Masuma Air Filter |
| 7b1f9cd2 | 7b1f9cd2-149a-4f90-a910-7fb045adc495 | Ferodo Brake Shoe Set |
| d3023f5f | d3023f5f-7e26-4d42-bde0-49143a291c91 | Masuma Clutch Kit |
| 431586e5 | 431586e5-619e-440b-8e20-d5f93dc965c5 | Masuma Oil Filter |
| d5842815 | d5842815-366c-4b98-b706-81fd9816594d | KPT Radiator |
| eaddde5a | eaddde5a-7a16-4158-b848-d1c85d544c1f | KingLine Mud Flap Set |
| 7980b505 | 7980b505-1bf9-44f6-92af-ffb772ec6a90 | KingLine Rubber Floor Mat |
| f311d40e | f311d40e-fe51-4735-b4b9-04d11dc691f3 | TVS Motorcycle Brake Shoe |
| caf6cbd5 | caf6cbd5-2372-4d2f-9c0c-c82292e0d916 | Oraimo Kesi ya Silikoni |
| ea3b857b | ea3b857b-6a11-42bc-b0ed-335b32e8b85d | Tyrex Valve Stem |
| 8e686096 | 8e686096-ec18-4f24-b813-12fbf4024c62 | Bosch Fuel Filter |
| e8cf6704 | e8cf6704-5446-41a1-a844-2837ea5921c5 | SKF Water Pump |
| 39fa1905 | 39fa1905-ed75-4d64-adaf-e86e722fe14f | Toyota Salvage Engine 2.5 D4D |
| f670126d | f670126d-df7b-4e24-9c15-4945d35272cc | Toyota Salvage Engine 2L |
| d71f6d7b | d71f6d7b-4a41-42e7-bc9c-3973f6d8d500 | Goodyear Car Tyre 185/65 R15 |
| 16c19d5b | 16c19d5b-0503-4cb9-bf90-b96f53cddeda | Clear Tempered Glass (Samsung A15/A25/A54) |
| 4aaa1601 | 4aaa1601-c774-4025-ae21-6125e02b4bc9 | Clear Tempered Glass (Tecno Spark 20 / Infinix Hot 40) |
| e0288c32 | e0288c32-b49e-40a0-bb15-096139c3b685 | Clear Tempered Glass (iPhone 11/12/13/15) |
| e2c82be5 | e2c82be5-de87-4c9c-8ebe-fb71133c555b | Clear Silicone Case (iPhone 11-15) |
| 94d1bb17 | 94d1bb17-0daa-4938-baf7-fbad660630e9 | Clear Silicone Shockproof Case (Samsung A-Series) |
| fbfb71d8 | fbfb71d8-5020-4e59-8289-dde8514498d4 | Clear Silicone Case (Tecno / Infinix) |
| 6f2fd4b5 | 6f2fd4b5-e972-4488-9b11-efa21dfbd95e | Leather Flip Wallet Cover (Universal/Popular Models) |
| 39c2c698 | 39c2c698-fa52-49ba-a936-935241c00da0 | Oraimo Tempered Glass Screen Protector |
| 1477766d | 1477766d-9158-41c1-aed4-90dff9648da7 | Universal Privacy Tempered Glass |
| 79387deb | 79387deb-2248-4c30-9887-9fefa47c8c6c | Universal 3-in-1 Multi Charging Cable |

## What made this repeatable on production

The mapping, not the scripts, is what carries over. `apps/products/fitment_backfill.py` holds the approved
tree, the moves, the refusals and the sizes that stay, and `seed_fitment_targets`, `backfill_fitment` and
`backfill_variants` all read that one module, so the judgement recorded above is a command a curator can
re-run rather than a note in a document. Both dry-run and `--apply` are behind an explicit flag, and
`--dry-run` prints the same table the /tmp sweep did.

Before the production run the dry-run was predicted from a copy of the production dump through the real
matcher, which said 5 moves — and the run reported 5. That is the check to repeat when the vehicles sheet
lands, because production's rows will be the ones the sheet filed, not the ones the seeder knows.

`audit_fitment_backfill` as a standalone read-only command was not built; nothing needed it once the
dry-run branches of the three commands existed. It is still worth having if the lead wants a sweep that
reports near misses without the backfill module's move list being the filter.
