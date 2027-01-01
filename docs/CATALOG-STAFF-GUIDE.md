# Mwongozo wa wafanyakazi — kukamilisha katalogu
# Staff guide — filing the shared catalogue

Waandishi (typists) na waendeshaji wa duka (curators) wanatumia skrini hii:
**Eno la wafanyakazi → Katalogu → Sajili Bidhaa Mpya**.

---

## 1. Kazi yako

Ukoandika bidhaa **moja** kwenye katalogu ya taifa. Duka elfu moja zitasoma mstari
wako. Kila makosa unalopakwa mara elfu moja.

You are writing one product into the national catalogue. A thousand shops read your
row, so every mistake you make is copied a thousand times.

---

## 2. Lazima ujaze (mbili tu)

| Sehemu | Kujaza |
|---|---|
| **Jina la Bidhaa** | Jina kamili kama lilivyo kwenye kifurushi. Tupu = hukifungwa. |
| **Kundi** | **Chagua** kutoka orodha. Usiandike jina la kundi wewe mwenyewe. |

Only two boxes are compulsory: the product name, and the category — and the category
is **picked from the list**, never typed. The word you pick becomes the real shelf
name inside every shop that taps your row in.

---

## 3. Jaza ukipata habari (si lazima, lakini iwe sawa)

Ziko chini ya kichwa **"Maelezo zaidi · si lazima"**.

| Sehemu | "Sawa" maana yake | Mfano |
|---|---|---|
| **Chapa** | Kama ilivyo chapishwa. Usivumbue chapa. | `Saaf` |
| **Saizi zinazopatikana** | Saizi **zote** za kitu hiki kwenye mstari **mmoja**. | `20L, 30L, 50L` |
| **Rangi zinazopatikana** | Rangi zote, kwa Kiswahili kifurushi kilivyoandika. | `nyekundu, bluu` |
| **Kodi ya kila saizi** | Kodi iliyo chapishwa kwenye kifurushi cha saizi hiyo. | `61891041500213` |
| **Kodi ya Paa (Barcode)** | Nambari halisi iliyo kwenye boksi. Nambari zisizo kamili = acha tupu. | `6001234567899` |
| **Dhamana** | Kama kivuti/chapa kinavyosema. Usiweke wako mwenyewe. | `Mwaka 1` |
| **Kiungo cha Picha** | Anwani halisi ya picha ya bidhaa hiyo. | |
| **Maelezo ya kundi** | Majibu ya maswali ambayo kundi linauliza (storage, voltage, n.k.). | `8/256GB` |
| **Hufuatiliwa moja moja** | Washa tu kama kila kipande kina IMEI/nambari ya mfululizo. | |

---

## 4. Acha tupu — tupu ni bora kuliko kisia

Acha tupu kodi, dhamana, picha au kipimo ambacho kifurushi hakisiksi.
Sistemi hukuuliza tena; lakini msomaji wa duka atamwamini mtu aliyeandika.

Leave blank any barcode, warranty, image or measurement the pack does not state.
Blank gets asked again later. A made-up value is sold as truth from day one.
**Usivumbue kambari, bei, chapa wala nambari.**

---

## 5. Sheria sita za uandishi

1. **Bidhaa moja = mstari mmoja.** 20L na 30L si mstari mbili; ni saizi mbili.
2. **Usiweke saizi kwenye jina.** Andika `Ndoo`, usiandike `Ndoo 50L`.
3. **Ishara moja kwa kila kipimo.** `20L` tu — usichanganye `20L` / `lita 20` / `20 Litres`.
4. **Jina la chapa kama lilivyo chapishwa**, bila kubadilisha herufi kubwa ndogo kwa makusudi.
5. **Usiandike kundi wako mwenyewe.** Hakipo kwenye orodha → muulize kiongozi.
6. **Maelezo: tumia majina ya maswali ambayo kundi limekata**, usiunde mapya.

---

## 6. Ukikataliwa na mfumo

| Ujumbe unaouona | Kufanya |
|---|---|
| `"<x>" is already in the catalogue as ...` | Hifadhi umeshafanywa. **Hariri mstari ule**, usiogeuze mpya. |
| `That code is already on "<x>"` | Kodi ni ya kitu kingine. Ondoa kodi yako au sahihisha. |
| `Pick a category from the list` | Chagua kundi. |
| `That category is no longer listed. Ask a catalogue lead to add the word` | Wasiliana na kiongozi; aweke jina jipya. |
| `"<x>" belongs to "<y>", which is not one of your verticals` | Hilo kundi silo kazi yako. ombea ruhusa. |

---

## 7. Baada ya kubofya "Tuma kwa Idhini"

Ujumbe unakuja: *"Imehifadhiwa — inasubiri idhini ya kiongozi."*

Mstari unafika kama **"Inasubiri Idhini"**. **Huonekani kwa wafanyabiashara** hadi
kiongozi aidhinisha. Wewe hauweji kujidhinisha mwenyewe.

A saved row arrives as "Awaiting Approval" and is invisible to merchants until a lead
publishes it — and you cannot approve your own typing.

---

## 8. Malipo

Malipo huhesabiwa **wakati kiongozi anapochapisha**, sio unapohifadhi:
10,000 TZS kwa bidhaa 100 zilizoidhinishwa (mstari ulioandikwa kwa mkono = 100 TZS;
uliosomwa na kamera = 50 TZS). Bidhaa zilizokataliwa hazilipi.

Credits are minted when a lead publishes, not when you save. Rejected rows earn nothing.

---

## 9. Kutumia AI ya nje kupata maelezo

Prompt fupi iko hapa: [`CATALOG-STAFF-PROMPTS.md`](CATALOG-STAFF-PROMPTS.md) — ujumbe mmoja,
sehemu tatu kujaza: **FIELDS**, **PRODUCT**, **PACK TEXT**. Haihitaji kumbukumbu yoyote.

Kanuni moja: AI hujibu **maswali ya kundi** pekee, na kila jibu lisilo na chanzo
kifurushini huja na ` ?`. Majibu hayo ni ya kuangalia, si ya kunakilia.

**Vitu vitatu ambavyo AI haiwezi kupewa:** barcode, dhamana, bei. Yakiingia bila
kifurushi kusema — mstari hukataliwa, na kadi iliyokataliwa hulipiwi.

Kiongozi anayetaka kuunda **maswali mapya** ya kundi: aiulize upange maswali 3-5
(key, Kiswahili, Kiingereza, aina ya jibu), kisha ayapungue na aweke kwenye hariri ya kundi.
