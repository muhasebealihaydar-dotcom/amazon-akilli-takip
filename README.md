# Türkiye Piyasa Kıyaslamalı Akıllı Amazon Fırsat Botu

Amazon.com.tr üzerindeki manuel takip ettiğiniz ürünleri, özel kategori kurallarınızı ve Amazon Depo (kutusu açılmış) fırsatlarını **Akakçe Türkiye piyasa fiyatları** (Hepsiburada, Trendyol, N11, Vatan, MediaMarkt, Teknosa vb.) ile canlı kıyaslayan, sahte indirimleri ve 50–300 TL ufak oynamaları otomatik eleyen akıllı takip sistemi.

## Tek Tıkla Kullanım

1. **Başlatmak için:** `Baslat.bat` dosyasına çift tıklayın.
   - 8765 portunda eski bir süreç varsa otomatik temizler.
   - Paneli otomatik olarak tarayıcınızda açar: `http://127.0.0.1:8765`
2. **Durdurmak için:** `Durdur.bat` dosyasına çift tıklayın (veya siyah komut penceresini kapatın).

## Temel Özellikler

- **Akıllı Fırsat Hakemi (`engine/arbiter.py`):**
  - **Piyasadan Pahalı / Sahte İndirim Koruması:** Amazon fiyatı Türkiye'deki en ucuz rakip mağazanın üstündeyse asla bildirim atmaz.
  - **50–300 TL Ufak Oynama Engeli:** 350 TL'den veya %3'ten küçük fiyat farklarını eler.
  - **Telefon Özel Eşiği:** 50.000 TL üstü telefonlarda en az 5.000 TL, 50.000 TL altı telefonlarda en az 2.000 TL gerçek piyasa altı indirim şartı arar.
  - **🚨 Acil / Fiyat Hatası Alarmı:** Piyasanın %25+ (veya 20.000 TL üstünde %20+ ve 5.000 TL+) altına düşen ekstrem fiyatları acil alarm olarak bildirir.
  - **24 Saat Soğuma & Fiyat Testeresi Koruması:** Aynı ASIN için 24 saat içinde tekrar bildirim atmaz (mevcut bildirilenden en az %5 ve 500 TL daha derin bir yeni düşüş olmadığı sürece).
- **Çift Aşamalı Doğrulama (`scrapers/amazon_scraper.py`):**
  - Stage-1 keşif ve Stage-2 ürün detay sayfası doğrulaması.
  - PS5 kuralında oyun, DualSense kol ve kulaklıkları eler; yalnızca gerçek konsolları ve konsol paketlerini onaylar.
  - 23 inç+ monitör kuralında küçük ekranları ve monitör kollarını/standlarını eler.
  - iPhone ve Amazon Depo telefon kurallarında kılıf, ekran koruyucu, kulaklık, saat ve oyun kolu gibi aksesuarları kesin olarak eler.
  - Amazon veya Akakçe bot doğrulaması / 503 döndürürse aşmaya çalışmadan zarifçe atlar ve sonraki döngüye bırakır.
- **Telegram Uzaktan Komutları (`@AliAmazonTakip_bot`):**
  - `/ekle <amazon_linki> [hedef_fiyat]` — Yeni ürün ekler ve anında Amazon + Akakçe verilerini çeker.
  - `/liste` — Aktif takip listenizi özetler.
  - `/durum` — Canlı bot, son tarama ve elenen sahte indirim sayısını gösterir.
  - `/tara` — Anlık tarama başlatır.
  - `/sustur` / `/devam` — Bildirimleri susturur veya yeniden açar (uzaktan komutlar her zaman çalışır).
  - `/yardim` — Komut listesini gösterir.

## Testleri Çalıştırma

```bash
pytest -v
```

## GitHub Actions ile Bulutta 7/24 Sınırsız Çalıştırma

Bu proje bilgisayarınız kapalıyken de bulutta otomatik çalışacak şekilde `.github/workflows/akilli_takip.yml` ve `run_once.py` ile uyumludur:

1. **Public (Herkese Açık) Repo Oluşturun:** GitHub, Public repolarda standart Linux (`ubuntu-latest`) çalıştırıcıları için **aylık sınırsız ve ücretsiz** dakika sunar. İş akışı saatlik `17 * * * *` tetikleyicisiyle açılan her vardiyada **4 saat 50 dakika (`290 dk`) boyunca 10 dakikada bir (`600 sn`)** kesintisiz tarama yapar (`concurrency` ile vardiyalar birbirini kesmeden devralır).
2. **GitHub Secrets Ekleyin:** Reponuzda **Settings → Secrets and variables → Actions → New repository secret** bölümüne şu gizli anahtarları ekleyin (kodda asla açık token tutulmaz):
   - `TELEGRAM_TOKEN`: Telegram bot tokenınız (`@AliAmazonTakip_bot`)
   - `CHAT_ID`: Bildirim gönderilecek grup/sohbet kimliği (**Amazon İndirim Gravity**)
   - `WORKFLOW_PAT` *(Opsiyonel — 24 saat boşluksuz ~144 sorgu için)*: Yalnızca bu repoya `Actions: Read and write` yetkisi verilmiş Fine-Grained Personal Access Token. Tanımlıysa her 290 dakikalık vardiya bitiminde bir sonraki vardiyayı anında tetikler; istediğiniz zaman **Actions → Akıllı Amazon Fırsat Tarayıcı → Disable workflow** ile tek tıkla durdurabilirsiniz.
3. **İlk Testi Başlatın:** GitHub'da **Actions → Akıllı Amazon Fırsat Tarayıcı → Run workflow** butonuna tıklayarak hızlı tek-tur testi (`0`) veya tam vardiya (`290`) başlatın.
4. **Çifte Bildirim Uyarısı:** GitHub Actions aktifken bilgisayarınızdaki yerel botu **`Durdur.bat`** ile kapatın; böylece hem aynı anda çifte bildirim gelmez hem de Telegram komutları çakışmaz. Veritabanı (`data/akilli_takip.db`) `actions/cache` ile korunur, Public repoya yüklenmez (`.gitignore`).
