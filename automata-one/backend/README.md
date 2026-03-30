# Automata One Backend

Automata One, bayi ve admin kullanıcılarının tek bir API üzerinden katalog yönetimi, fiyatlama, sepet onayı, sipariş yaşam döngüsü, stok hareketleri, raporlama ve bildirim süreçlerini yönetmesi için geliştirilmiş bir FastAPI backend projesidir.

Repo bugün ağırlıklı olarak `cart` ve `order` alan modeli etrafında çalışır. Kod tabanında ve bazı test isimlerinde eski `project` terminolojisinin izleri görülebilir; kullanıcıya açık API yüzeyi ise güncel olarak sepet/sipariş akışını esas alır.

## Ne Sağlar?

- JWT access token + refresh cookie tabanlı kimlik doğrulama
- Admin ve dealer rollerine göre yetkilendirme
- Sistem, varyant, alt bileşen, profil, cam, aksesuar, kumanda ve ürün kataloğu yönetimi
- Dealer bazlı fiyat çözümleme, fiyat listeleri ve kur yönetimi
- Sepet oluşturma, klasörleme, sistem/ürün ekleme ve onay akışı
- Sipariş oluşturma, durum yönetimi, teslimat, ödeme, iskonto, not, versiyon ve değişiklik talepleri
- Stok kalemleri, manuel hareketler, sepetten stok düşümü ve geri iade akışları
- Aktivite kayıtları, dashboard ve finans/stok/satış raporları
- Uygulama içi bildirimler ve isteğe bağlı e-posta iş kuyruğu
- Profil fotoğrafı, PDF başlıkları ve PDF marka görselleri gibi kullanıcıya özel ayarlar

## Teknoloji Yığını

| Katman | Teknoloji |
| --- | --- |
| API | FastAPI |
| ORM | SQLAlchemy 2.x |
| Migration | Alembic |
| Validation | Pydantic 1.x |
| Database | PostgreSQL |
| Auth | OAuth2 password flow + JWT |
| Test | Pytest, FastAPI TestClient |

## Dizin Yapısı

```text
.
├── app/
│   ├── api/          # dependency ve auth yardımcıları
│   ├── core/         # settings, security, mail, exception tanımları
│   ├── crud/         # veri erişim katmanı
│   ├── db/           # engine, session, metadata
│   ├── models/       # SQLAlchemy modelleri
│   ├── routes/       # API endpoint'leri
│   ├── schemas/      # request/response şemaları
│   ├── services/     # iş kuralları ve domain servisleri
│   └── utils/        # yardımcı araçlar
├── media/            # yüklenen medya dosyaları
├── migrations/       # Alembic migration dosyaları
├── tests/            # route, service, migration ve contract testleri
├── main.py           # FastAPI uygulaması ve router kayıtları
└── requirements.txt
```

## Başlıca API Alanları

| Prefix | İçerik |
| --- | --- |
| `/api/auth` | login, refresh, logout, davet kabulü, şifre işlemleri |
| `/api/dealers`, `/api/customers`, `/api/customer-groups` | kullanıcı ve müşteri yönetimi |
| `/api/catalog`, `/api/systems`, `/api/system-variants`, `/api/subchildren` | katalog ve sistem ağacı |
| `/catalog/*` | public katalog okuma endpoint'leri |
| `/api/carts`, `/api/cart-folders`, `/api/bulk-optimization` | sepet ve optimizasyon akışları |
| `/api/orders` | sipariş, teslimat, ödeme, not, versiyon, üretim |
| `/api/inventory` | stok kalemleri ve hareketleri |
| `/api/price-lists`, `/api/pricing`, `/api/currency-rates` | fiyatlama altyapısı |
| `/api/reports`, `/api/activities`, `/api/notifications` | görünürlük, rapor ve bildirimler |
| `/api/me/*` | kullanıcıya özel görsel, PDF ve kod ayarları |

Swagger arayüzü varsayılan olarak `/docs`, alternatif dokümantasyon `/redoc` adresinde açılır.

## Kurulum

### 1. Gereksinimler

- Python 3.10+
- PostgreSQL

### 2. Sanal ortam ve bağımlılıklar

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

macOS / Linux:

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Ortam değişkenleri

`.env.example` dosyasını kopyalayıp `.env` oluşturun:

```powershell
Copy-Item .env.example .env
```

Minimum örnek:

```env
DATABASE_URL=postgresql+psycopg2://user:password@127.0.0.1:5432/automata_one_db
SECRET_KEY=CHANGE_ME_TO_A_LONG_RANDOM_SECRET
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=30
MEDIA_ROOT=media

FRONTEND_URL=http://localhost:5173
REFRESH_COOKIE_NAME=refresh_token
REFRESH_COOKIE_SECURE=false
REFRESH_COOKIE_SAMESITE=lax
REFRESH_COOKIE_DOMAIN=

BACKEND_CORS_ORIGINS_RAW=http://localhost:5173,http://127.0.0.1:5173
BACKEND_CORS_ORIGIN_REGEX=
```

İsteğe bağlı mail/bildirim ayarları:

```env
BRAND_NAME=Automata One
SMTP_HOST=localhost
SMTP_PORT=1025
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=no-reply@example.com
SMTP_USE_SSL=false
SMTP_STARTTLS=false

NOTIFICATION_EMAIL_WORKER_ENABLED=true
NOTIFICATION_EMAIL_WORKER_INTERVAL_SECONDS=30
NOTIFICATION_EMAIL_WORKER_BATCH_SIZE=100
```

Notlar:

- `MEDIA_ROOT` klasörü uygulama açılırken otomatik oluşturulur ve `/static` altında servis edilir.
- CORS ayarı `BACKEND_CORS_ORIGINS_RAW` içinde hem CSV hem JSON liste formatını destekler.
- E-posta worker'ı test veritabanı kullanılırken varsayılan olarak kapalıdır.

### 4. Migration

```bash
alembic upgrade head
```

### 5. Uygulamayı başlatma

```bash
uvicorn main:app --reload
```

Uygulama varsayılan olarak `http://127.0.0.1:8000` altında çalışır.

## Testler

Testler şu sırayla veritabanı seçer:

1. `DATABASE_URL_TEST`
2. `DATABASE_URL`
3. Geçici bellek içi SQLite

Bu sayede hızlı unit/contract testleri ek kurulum olmadan da koşabilir; PostgreSQL'e bağımlı senaryolar için ayrı bir test bağlantısı vermek daha güvenlidir.

Tüm testler:

```bash
pytest -q
```

Ayrı PostgreSQL test bağlantısı örneği:

```env
DATABASE_URL_TEST=postgresql+psycopg2://user:password@127.0.0.1:5432/automata_one_test_db
```

Belirli bir dosya:

```bash
pytest -q tests/routes/test_order_reactivate.py
```

## Geliştirme Notları

- Router kayıtları `main.py` içinde merkezidir.
- `app/db/session.py` SQLAlchemy engine ve request-scope session üretir.
- `app/services/` klasörü iş kurallarının büyük kısmını taşır; route dosyaları mümkün olduğunca ince tutulmuştur.
- `main.py` içindeki lifespan akışı bildirim e-posta worker'ını başlatıp durdurur.
- Katalog ve fiyat değişiklikleri, sepet fiyatlarının stale işaretlenmesi gibi yan etkiler servis katmanında ele alınır.

## Hızlı Kontrol Listesi

Projeyi sıfırdan ayağa kaldırırken tipik akış:

1. `.venv` oluştur
2. `pip install -r requirements.txt`
3. `.env` dosyasını doldur
4. `alembic upgrade head`
5. `uvicorn main:app --reload`
6. `/docs` üzerinden endpoint'leri doğrula
