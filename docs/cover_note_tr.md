# Kapak notu — team@e-trink.com

> Gönderim sırasında e-postanın gövdesine yapıştırılacak kısa not.

**Konu:** Agentic E-Commerce & AI Automation Intern — Case Study Teslimi

Merhaba,

Agentic E-Commerce & AI Automation Intern pozisyonu için hazırladığım case study çalışmasını
paylaşıyorum.

**Ne yaptım.** Serbest metinle gelen bir kullanıcı talebini yorumlayıp ekteki katalog üzerinden uygun
ürünleri gerekçesiyle öneren bir ajan akışı kurdum. Akış; katalogdan veri çekme, normalizasyon ve
doğrulama, deterministik kısıt filtreleme, LLM ile anlamsal puanlama, deterministik sepet kurulumu ve
şema doğrulamasından geçen yapılandırılmış JSON çıktı adımlarından oluşuyor.

**Temel tasarım kararı.** Modelin ne yaptığı ile kodun ne yaptığı arasına net bir sınır koydum.
Model yalnızca anlamsal uygunluğu *puanlar*; ürün varlığı, stok durumu, fiyat aritmetiği, bütçe
kontrolleri, tekillik ve nihai seçim tamamen deterministik koddadır. Model asla sepeti seçmez ve asla
fiyat hesabı yapmaz. Bu sayede uydurma ürün, uydurma fiyat veya bütçeyi aşan sepet gibi hatalar
"prompt ile engellenen" değil, yapısal olarak imkânsız hâle geliyor.

**Üç test sorgusu** değiştirilmeden, Türkçe olarak çalıştırıldı; ham JSON çıktıları
`outputs/offline/` altında. Veri setindeki kusurlar kaynak dosyada değil, normalizasyon katmanında
ele alındı; snapshot dosyası hiç değiştirilmedi ve SHA-256 ile doğrulanıyor.

**Çalıştırma:** `make install && make test && make demo-offline` — kredensiyel gerekmiyor.
238 test ağ erişimi olmadan geçiyor.

**Bonuslar:** hata yönetimi / retry / yapılandırılmış loglama, CSV çıktısı (case study'de Sheets
yerine kabul edildiği belirtilmiş), veri kalitesi ve anomali raporu, FastAPI servis katmanı ve
Model Context Protocol sunucusu (beş araç, gerçek SDK istemci oturumuyla test edildi).

**Dürüstlük notu.** Case study LLM tabanlı bir akış istiyor ve akış tam olarak uygulanmış durumda;
ancak çalışma ortamımda geçerli bir API anahtarı bulunmadığı için **gerçek bir sağlayıcı çağrısı
yapılmadı**. Bu nedenle `outputs/llm/` klasörü yok — offline çıktıları LLM çıktısı gibi sunmayı
doğru bulmadım. Anahtar tanımlandığında tek komutla (`make demo-llm`) çalışıyor. Ayrıca grafik
ortam olmadığı için ekran kaydı alınamadı; bunun yerine birebir uygulanabilir, zamanlanmış bir çekim
senaryosu ekledim (`docs/recording_script.md`).

Kod, README ve tüm çıktılar depoda. Her iddianın karşılığında bir dosya, bir test veya gerçek bir
komut çıktısı var; `docs/requirements_audit.md` bu eşleştirmeyi madde madde veriyor.

Vaktinizi ayırdığınız için teşekkür ederim; sorularınızı memnuniyetle yanıtlarım.

Saygılarımla,
[Ad Soyad]
[Telefon] · [GitHub deposu bağlantısı]
