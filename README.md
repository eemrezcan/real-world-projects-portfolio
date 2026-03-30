# Real-World Projects Portfolio

Bu repo, gercek musteriler icin gelistirdigim ve canliya alinan uc projeyi tek yerde toplamak icin hazirlandi. Projelerde backend gelistirme, veritabani tasarimi, API kurgusu, deployment ve canli sonrasi teknik iyilestirme sureclerinde aktif rol aldim. Frontend tarafinda ekip arkadasimla koordineli ilerledim.

## Projeler

| Proje | Kisa Ozet | Teknolojiler | Linkler |
| --- | --- | --- | --- |
| [Automata One](./automata-one/README.md) | Bayi, fiyatlama, sepet, siparis, stok, bildirim ve raporlama sureclerini yoneten canli B2B backend | FastAPI, PostgreSQL, SQLAlchemy, Alembic, Pytest | [Site](https://denemesoftwareapp.xyz/) - [API Docs](https://api.denemesoftwareapp.xyz/docs#/) |
| [Abay Systems](./abay-systems/README.md) | Teklif, proje, siparis ve uretim akislarini dijitallestiren bayi yonetim backend'i | FastAPI, PostgreSQL, SQLAlchemy, JWT | [Site](https://bayi.tumenaluminyum.com/login) - [API Docs](https://api.tumenaluminyum.com/docs) |
| [CCK Mobilya](./cck-mobilya/README.md) | Urun listeleme, admin yonetimi, cok dilli icerik ve teklif talebi akislarini yoneten web backend'i | FastAPI, PostgreSQL, Docker, SMTP | [Site](https://www.cckkids.com/) - [API Docs](https://api.cckkids.com/docs#/) |

## Benim Rolum

- Musteri ihtiyac analizi ve teknik kapsamlama
- Backend gelistirme ve API tasarimi
- Veritabani modelleme ve migration surecleri
- Auth, rol yetkilendirme ve is kurali kurgusu
- Deployment ve canli ortam duzenlemeleri
- Frontend gelistirici ile koordineli teslim sureci

## Repo Yapisi

```text
.
|- automata-one/
|  |- README.md
|  `- backend/
|- abay-systems/
|  |- README.md
|  `- backend/
|- cck-mobilya/
|  |- README.md
|  `- backend/
`- .gitignore
```

## Notlar

- Her proje klasorunde once ust seviye README, ardindan ayrintili kurulum ve teknik notlar icin `backend/README.md` kullanilabilir.
- Bu repoda sadece paylasilmasi guvenli olan dosyalar tutuldu; lokal ortam degiskenleri ve gereksiz cache ciktilari dahil edilmedi.
- Canli projeler zaman icinde gelistirilmeye devam ettigi icin repo, ozellikle portfoy ve teknik inceleme amaciyla duzenlendi.
