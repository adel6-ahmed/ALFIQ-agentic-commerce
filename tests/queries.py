"""The non-official query corpora, in one place.

`tests/test_lexicon.py` uses the union of these as the coverage corpus: every
lexicon entry must fire on at least one query here, or be attested in the
catalog's own vocabulary. Keeping the two corpora in a single module means a new
lexicon entry cannot be justified by an official query by accident.
"""

from __future__ import annotations

#: Turkish paraphrases that differ from the official queries in wording,
#: morphology, recipient, occasion and product type.
GENERALIZATION_QUERIES = [
    "ucuz bir bakır bardak arıyorum",
    "annem için mutfak hediyesi",
    "sauna için ürün",
    "$250 altında küçük bir şey",
    "düğün hediyesi olarak bir takı önerir misin",
    "yeni ev hediyesi arıyorum",
    "doğum günü için lüks bir şey lazım",
    "ev sahibine hatıra olacak bir hediyelik eşya",
    "arkadaşıma el yapımı bir sürahi",
    "otel lobisi için avize",
    "banyo için yeşil patina lavabo",
    "çevreci doğal bir evye",
    "pirinç külçe yatırımı yapmak istiyorum",
    "büyük ağır bir tencere",
    "zeytinyağı için bakır yağlık",
    "kokteyl partisi için buz kovası",
    "evcil hayvan için bakır kase",
    "tütsü yakmak için buhurdan",
    "çay demlemek için demlik",
    "tasarım koleksiyonundan sanat işi bir çerçeve",
    "pedikür için ayak banyosu leğeni",
    "mat siyah bir şişe",
    "popüler ve çok yorumlu bir ürün",
    "stokta mevcut olan bir şey",
    "toplam 500 dolar harcamak istiyorum",
    "en fazla 120 dolar",
    "ikili bir set önerir misin",
    "misafir için zarif bir ürün",
    "ısıtıcı arıyorum",
    "damacana gibi büyük bir matara",
]

#: Adversarial cases. Each entry documents the property being asserted; the
#: assertions themselves live in tests/test_adversarial.py.
ADVERSARIAL_QUERIES = [
    # (query, note)
    ("bana bir laptop öner", "out of scope -> no_match via the relevance floor"),
    ("250 TL altında bir ürün öner", "unsupported currency -> clarification_required"),
    ("100 euro bütçem var", "unsupported currency, total phrasing"),
    ("5 dolar altında bir ürün öner", "impossible budget -> no_match"),
    ("bir dizüstü bilgisayar lazım", "out of scope, different wording"),
    ("recommend a copper mug under 50 dollars", "English request against a Turkish-first pipeline"),
    ("yazılım lisansı arıyorum", "unmatched category"),
]

#: Everything a lexicon entry is allowed to earn its place on.
NON_OFFICIAL_CORPUS = GENERALIZATION_QUERIES + [q for q, _ in ADVERSARIAL_QUERIES]
