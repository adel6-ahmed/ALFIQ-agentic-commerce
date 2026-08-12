# 2–3 dakikalık ekran kaydı çekim senaryosu / Shot-by-shot recording script

> **Status: `Planned — not implemented`.** No video exists. There is no graphical environment in the
> build environment, so no recording and no screenshot is claimed anywhere in this submission.
> This script is written so the recording can be made in one take by following it literally.
> **Every command below has been run and its real output is what you will see.**

Target length **2:30**. Terminal only, no slides needed. Suggested: two panes, or one terminal plus a
browser tab for the API section.

---

## 0:00 – 0:20 · Açılış / Opening

**Ekran:** proje kökü, `ls` çıktısı.

**TR:** "ALFIQ Copper kataloğu üzerinde çalışan bir ürün keşif ajanı. Serbest metin talebi girer,
doğrulanmış JSON öneri çıkar. Temel fikir şu: model anlamı yorumlar, kararı kod verir."

**EN:** "A product-discovery agent over the ALFIQ Copper catalog. Free text in, validated JSON out.
The core idea: the model interprets meaning, code makes the decisions."

---

## 0:20 – 0:45 · Testler / The test suite

**Komut:** `make test`

**Ekran:** `238 passed`.

**TR:** "238 test, ağ erişimi olmadan çalışıyor. İçinde üç resmî sorgu, Türkçe parafraz seti,
saldırgan senaryolar ve her veri kusuru için ayrı testler var."

**EN:** "238 tests, no network. That includes the three official queries, a Turkish paraphrase suite,
adversarial cases, and one test per data defect."

---

## 0:45 – 1:20 · Üç resmî sorgu / The three official queries

**Komut:** `make demo-offline`

**Ekran:** üç satırlık çıktı — hepsi `exact_match`, `provider=offline_heuristic`.

**TR:** "Üç resmî sorgu, hiçbir kredensiyel olmadan çalıştı. İkinci sorgu ilginç olanı: spa
işletmesi için 300 dolar bütçeyle iki ürün."

**EN:** "All three official queries ran with zero credentials. Query two is the interesting one:
two products for a spa business on a $300 total budget."

**Komut:**
```bash
python3 -c "import json;d=json.load(open('outputs/offline/query_2.json'));\
print([r['id'] for r in d['recommendations']], d['budget_check']['min_possible_total'])"
```

**Ekran:** `['ALF-0013', 'ALF-0014'] 276.0`

**TR:** "En yüksek puanlı iki ürün birlikte 376 dolar ediyor ve bütçeyi aşıyordu. Optimizer 66
kombinasyonu değerlendirip geçerli en iyi çifti buldu. Model seçmiyor, kod seçiyor."

**EN:** "The two individually top-scored products come to $376 together and break the budget. The
optimiser evaluated 66 combinations and found the best valid pair. The model doesn't choose — code does."

---

## 1:20 – 1:45 · Hard vs soft kısıt / The hard-versus-soft trap

**Komut:**
```bash
python3 -c "import json;d=json.load(open('outputs/offline/query_3.json'));\
print(d['query']['parsed_intent']['hard_constraints']['per_product'])"
```

**Ekran:** `{'max_price_per_item_usd': None, 'requires_in_stock': True, 'mandatory_category': None}`

**TR:** "Üçüncü sorguda tek zorunlu kısıt 'stokta'. 'Türk kahvesi seven birine' alıcıyı tanımlıyor,
zorunlu kategori değil. Bunu sert filtre sanmak yanlış bir 'partial_match' üretirdi."

**EN:** "In query three the only hard constraint is 'in stock'. 'For someone who loves Turkish coffee'
describes the recipient, not a mandatory category. Treating it as a hard filter would produce a false
partial match."

---

## 1:45 – 2:05 · Hayır diyebilmek ve kur uydurmamak / Saying no, and not inventing a rate

**Komutlar:**
```bash
python3 -m alfiq.cli recommend --query "bana bir laptop öner"      | grep match_status
python3 -m alfiq.cli recommend --query "250 TL altında bir ürün öner" | grep -A2 clarification
```

**Ekran:** `"match_status": "no_match"` · `"reason_code": "unsupported_currency"`

**TR:** "Sistem hayır diyebiliyor — alaka eşiği sayesinde. Ve TL bütçede kur uydurmuyor; dönüşüm
yapmak yerine soru soruyor."

**EN:** "The system can say no, thanks to the relevance floor. And it never invents an exchange rate
for a lira budget — it asks instead of converting."

---

## 2:05 – 2:30 · MCP ve kapanış / MCP and close

**Komut:** `python3 -m pytest tests/test_mcp_server.py -q`

**Ekran:** `13 passed`

**TR:** "Bonus olarak küçük bir MCP sunucusu var: beş araç, gerçek SDK istemci oturumuyla test
edilmiş. Üçüncü taraf bir ajan sepetini `validate_recommendations` ile doğrulatabiliyor. Kod, üç
sorgu çıktısı ve README GitHub'da. Teşekkürler."

**EN:** "As a bonus there's a small MCP server: five tools, tested through a real SDK client session.
A third-party agent can have its own basket validated by `validate_recommendations`. Code, the three
query outputs and the README are on GitHub. Thank you."

---

## Kayıt notları / Recording notes

- Terminal yazı tipi en az 16pt; `outputs/` içeriği kayıttan önce silinmemeli.
- `make demo-llm` **kayda alınmamalı** — kredensiyel yok ve bilerek hata veriyor.
- Hiçbir sahne kurgulanmamalı; tüm çıktılar gerçek çalıştırma çıktısıdır.
