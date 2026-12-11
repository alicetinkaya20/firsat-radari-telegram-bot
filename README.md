# Fırsat Radarı – Telegram İndirim, Kupon ve Migros Botu

Python + Telethon + python-telegram-bot ile yazılmış, 7/24 çalışan bir Telegram fırsat kanalı otomasyonu.

![Örnek otomatik kampanya kartı](docs/ornek-kart.jpg)

Kaynak indirim kanallarını dinler, linkleri çözüp kendi affiliate linkinle yeniden
paylaşır; Amazon/Hepsiburada kupon kodlarını ve sepet kampanyalarını (2 Al 1 Öde,
1000 TL'ye 300 TL indirim vb.) yakalar; Migros Sanal Market / Tıkla Gel Al
kampanyalarını duyurur. Linkler is.gd ile kısaltılır, tıklamalar `/istatistik` ile izlenir.

## Windows kurulum (ana bilgisayar veya laptop)

1. **Python 3.11 / 3.12** kur → https://www.python.org/downloads/
   Kurulum ekranında **"Add python.exe to PATH"** kutusunu işaretle.
2. Klasördeki **`kurulum.bat`** dosyasına çift tıkla (kütüphaneleri kurar, 1–3 dk).
3. **`ayarlar.example.txt`** dosyasını **`ayarlar.txt`** adıyla kopyala ve Not Defteri ile aç:
   - `BOT_TOKEN=` → @BotFather'dan aldığın bot token
   - `ADMIN_IDS=` → kendi Telegram kullanıcı ID'n
   - `API_ID=` / `API_HASH=` → my.telegram.org → API development tools
4. **`baslat.bat`** dosyasına çift tıkla.
   - İlk açılışta Telethon telefon numaranı ister: `+905xxxxxxxxx` yaz, Enter.
   - Telegram uygulamana gelen kodu yaz, Enter. (İki adımlı doğrulama varsa şifreni ister.)
   - `firsat_radari.session` dosyası oluşur; bir daha sormaz.
5. Telegram'da **@trfirsatradaribot**'a `/start` yaz. Bot önce **onay modunda** çalışır:
   yakalanan her fırsat sana ✅ / ❌ butonlarıyla gelir. Her şey düzgünse `/mod oto`.

> Bot kanala yazabilmek için **@trfirsatradari kanalında yönetici** olmalı.

## Komutlar

| Komut | Görev |
|---|---|
| `/mod oto` / `/mod onay` | Tam otomatik / onaylı yayın |
| `/kaynak_ekle @kanal` | Yeni kaynak kanal dinle |
| `/kaynak_sil @kanal` | Kaynağı çıkar |
| `/kaynaklar` | Dinlenen kanallar |
| `/ekle <link>` | Manuel ürün/kampanya paylaş |
| `/migros_tara`, `/kupon_tara` | Taramayı hemen çalıştır |
| `/duraklat`, `/devam` | Paylaşımı durdur / sürdür |
| `/kisaltma ac` / `kapat` | Link kısaltma |
| `/istatistik` | Son 24 saatte en çok tıklanan linkler |
| `/durum` | Genel durum |

## Laptopa taşıma (7/24)

1. Ana bilgisayarda bot penceresini kapat (**aynı session iki cihazda aynı anda çalışmamalı**).
2. Klasörü laptopa kopyala. **`.venv` klasörünü kopyalama** (her bilgisayarda yeniden kurulur).
   Mutlaka gidecekler: tüm `.py` dosyaları, `ayarlar.txt`, `firsat_radari.session`,
   `firsat_radari.db` (varsa), `requirements.txt`, `.bat` dosyaları.
3. Laptopta Python kur → `kurulum.bat` → `baslat.bat`.
4. Otomatik başlasın: `Win + R` → `shell:startup` → açılan klasöre `baslat.bat`'ın **kısayolunu** koy.
5. Güç ayarları: uyku **Hiçbir zaman**, kapak kapatınca (prizde) **Hiçbir şey yapma**,
   Wi-Fi kartında "güç tasarrufu için kapat" tikini kaldır.

## Ubuntu sunucu (isteğe bağlı)

```bash
sudo apt install -y python3-venv
cd ~/firsat-radari && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python main.py          # ilk girişi bir kez elle yap, sonra Ctrl+C
sudo cp firsat-radari.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now firsat-radari
journalctl -u firsat-radari -f    # loglar
```

## Bilinmesi gerekenler

- **Kalibrasyon:** Migros ve Amazon/HB kupon sayfası tarayıcıları sitelerin o anki yapısına
  göre esnek yazıldı; siteler engellerse veya yapı değişirse `logs/` klasöründeki loglara bak,
  `ayarlar.txt`'deki `MIGROS_URLS` vb. ile sayfa adresi değiştirilebilir.
- **Amazon kısaltma kuralı:** Amazon Gelir Ortaklığı onayı gelince `SHORTEN_AMAZON=false` yap.
- **#reklam etiketi** affiliate linkli paylaşımlara otomatik eklenir.
- `ayarlar.txt` ve `.session` dosyalarını kimseyle paylaşma; session dosyası Telegram hesabına erişim sağlar.

## Amazon Creators API (resmi API) – fırsat + Amazon Depo

API anahtarı olunca bot Amazon'u resmi API ile tarar (engellenmez):
1. Associates Central (gelirortakligi.amazon.com.tr) → Araçlar → **Creators API** → uygulama ve kimlik bilgisi oluştur.
2. `ayarlar.txt` sonuna ekle:
   ```
   AMAZON_API_CLIENT_ID=...
   AMAZON_API_CLIENT_SECRET=...
   AMAZON_API_VERSION=3.2
   ```
3. Botu yeniden başlat. Log'da "Amazon Creators API etkin" yazar. `/depo_tara` ile elle tetiklenir.

Erişim için Amazon kesin onaylı ortaklık hesabı ve son 30 günde belirli sayıda nitelikli satış ister.
