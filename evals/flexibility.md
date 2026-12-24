# Esneklik denetimi: 40 istek, gerçek araçlar

Tarih sabiti: 24.12.2026 12:00 (İstanbul). Kod: `09187fd` ve sonrası.
Veri: `plans/samples` (Kamu İK, Kariyer Kapısı, SBB) ve KPSS-2026/2 ÖSYM tabloları ile kod listeleri.
Kaynaklara bağlanılmadı; istekleri bir yapay zekâ değil, elle yazılmış araç çağrıları karşıladı.

Sonuç: 40 isteğin 40'ı araçlarla ifade edildi ve aşağıdaki denetimden geçti.

## Sayımlar nasıl yapıldı

- ÖSYM: tablolar ürünün ayrıştırıcısı yerine `pdftotext -layout` ile ayrıca okundu. 1.822 satırın kodu,
  kişi sayısı, öğrenim düzeyi ve memur/sözleşmeli ayrımı ürünle aynı; il 1.821 satırda aynı, kalan
  satır (302014315) elle doğrulandı.
- Kamu İK: ham dizindeki alanlardan sayıldı (son günü geçmemiş 239 ilan).
- Kariyer Kapısı ve SBB metinleri için bağımsız sayım yoktur.
- Araç sayısı ilan (kurum) sayısıdır; kadro sayısı bağımsız sayımda ayrıca yazıldı.
- Bağımsız sayımı olmayan istekler: 15, 24, 29, 31, 35, 37. Bunlarda yalnız çağrının çalıştığı ve beklenen
  metnin göründüğü denetlendi.
- Örnek klasöründe kılavuz PDF'i olmadığı için "Bakınız" kodlarının açıklaması boştur; bu kodları taşıyan
  satırlarda bazı bilgiler "yazmıyor" sayılır. Canlı okumada kılavuz da indirilir.

## Açık noktalar

1. Resmî kaydında il yazmayan birleşik kadrolar, Kamu İK ili bildirse bile il filtresinde ana listeye
   girmiyor; `section=unknown_place` bölümünde listeleniyor (istek 7).
2. Bölüm filtresi, "herhangi bir program" isteyen ortaöğretim ve ön lisans kadrolarını da not düşerek
   listeliyor; lisans kadroları için öğrenim düzeyi filtresi eklenmeli (istek 27).
3. "(A ve B) veya (C ve D)" tek aramada kurulamaz; `group` yalnız tek tek filtreleri VEYA ile bağlar.
   İki iş hedefiyle yapılır (istek 38), tek seferlik soruda iki arama gerekir.
4. Kamu İK "KPSS şartsız" dediği hâlde resmî ilanda yazmayan kayıtlar ayrıca sayılır (istek 19).

## 1. 4001 kodu isteyen kadroları göster.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001"]}], "ignore_saved_goals": true, "limit": 30}
  → 34 ilan (14096 karakter, 2.7 sn); ilk: DEVLET HAVA MEYDANLARI İŞLETMESİ GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî; YÜKSEKÖĞRETİM KURULU BAŞKANLIĞI — MEMUR
  → Geçici filtre (yalnız bu arama): nitelik kodu 4001.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 14 kadro, 4 kurum; araç 4 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 2. Hem 4001 hem 6506 isteyenler.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001", "6506"], "op": "all"}], "ignore_saved_goals": true, "limit": 30}
  → 1 ilan (642 karakter, 1.2 sn); ilk: Muttaş Muğla Kent A.Ş. — Sistem ve Ağ Uzmanı (3513.06)
  → Geçici filtre (yalnız bu arama): nitelik kodu hepsi birden: 4001, 6506.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 0 kadro, 0 kurum; araç 0 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 3. Yalnız benim kodlarımla başvurabileceklerim: 4001, 6506, 7225.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001, 6506, 7225"], "op": "only"}], "ignore_saved_goals": true, "limit": 30}
  → 2 ilan (915 karakter, 1.0 sn); ilk: YÜKSEKÖĞRETİM KURULU BAŞKANLIĞI — MEMUR; BİLECİK ŞEYH EDEBALİ ÜNİVERSİTESİ — BÜRO PERSONELİ
  → Geçici filtre (yalnız bu arama): nitelik kodu yalnız bunlar: 4001, 6506, 7225.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 2 kadro, 2 kurum; araç 2 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 4. Lisans mezunuyum (4001) ama ehliyet (6506) isteyenler olmasın.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001"]}, {"field": "code", "values": ["6506"], "effect": "exclude"}], "ignore_saved_goals": true, "limit": 30}
  → 33 ilan (14084 karakter, 1.3 sn); ilk: DEVLET HAVA MEYDANLARI İŞLETMESİ GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî; YÜKSEKÖĞRETİM KURULU BAŞKANLIĞI — MEMUR
  → Geçici filtre (yalnız bu arama): nitelik kodu 4001; nitelik kodu 6506 (hariç).
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 14 kadro, 4 kurum; araç 4 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 5. Ehliyetle ilgili kodlar hangileri?

Sonuç: **Karşılandı**

- `kamu_list_filter_options` {"field": "code", "query": "ehliyet", "limit": 30}
  → Nitelik kodu (değer: açık ilan sayısı) / 6514 — D Sınıfı Sürücü Belgesi sahibi olmak.: 6 / 6506 — B Sınıfı Sürücü Belgesi sahibi olmak.: 4
  - Bağımsız sayım: 6514 kodu 6 kurumun satırlarında; araç 6 ilan gösterdi
  - Bağımsız sayım: 6506 kodu 4 kurumun satırlarında; araç 4 ilan gösterdi
  - Bağımsız sayım: 6510 kodu 2 kurumun satırlarında; araç 2 ilan gösterdi
  - Bağımsız sayım: 6516 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi

## 6. İzmir'de ehliyet istemeyen lisans kadroları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["İzmir"]}, {"field": "education", "values": ["lisans"]}, {"field": "code", "values": ["6501", "6502", "6503", "6504", "6505", "6506", "6507", "6508", "6509", "6510", "6511", "6512", "6513", "6514", "6515", "6516", …
  → 8 ilan (4151 karakter, 1.1 sn); ilk: DEVLET DEMİRYOLLARI TAŞIMACILIK A.Ş GENEL MÜDÜRLÜĞÜ — AVUKAT; EGE ÜNİVERSİTESİ — KPSS-2026/2 merkezî yerleştirme (ÖSYM tercihi)
  → Geçici filtre (yalnız bu arama): il İzmir; öğrenim düzeyi lisans; nitelik kodu 6501, 6502, 6503, 6504, 6505, 6506, 6507, 6508, 6509, 6510, 6511, 6512, 6513, 6514, 6515, 6516, 6517, 6519 (hariç); kaynak ÖSYM.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 20 kadro, 8 kurum; araç 8 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 7. Ankara veya İzmir'de memurluk.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["Ankara", "İzmir"]}, {"field": "job_type", "values": ["memur"]}], "ignore_saved_goals": true, "limit": 30}
  → 37 ilan (17205 karakter); ilk: TÜRKİYE İNSAN HAKLARI VE EŞİTLİK KURUMU — KPSS-2026/2 merkezî yerleşti; KAMU GÖZETİMİ, MUHASEBE VE DENETİM STANDARTLARI KURUMU — KPSS-2026/2 m
  → Geçici filtre (yalnız bu arama): il Ankara, İzmir; ilan türü memur.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 84 kadro, 27 kurum; araç 27 kurum listeledi; listelenen satırlarda koşula uymayan: 0
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 12; 9'u ana listede, resmî kaydında il yazmayan 3'ü `section=unknown_place` bölümünde; `include_unknown` gerekmedi. Resmî kaydın ilan türü yazmadığı kadrolarda Kamu İK'nın türü kullanılır ve sonuçta "Kadro bilgisi Kamu İK'dan" notu çıkar (yeniden ölçüm: kılavuz PDF'i dahil).

## 8. İster İzmir'de olsun ister nerede olursa olsun 4611 isteyen.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["İzmir"], "group": "a"}, {"field": "code", "values": ["4611"], "group": "a"}, {"field": "source", "values": ["osym"]}], "ignore_saved_goals": true, "limit": 30}
  → 24 ilan (11132 karakter, 1.1 sn); ilk: ELEKTRİK ÜRETİM A.Ş. GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yerleştirme; TÜRKİYE ELEKTRİK İLETİM A.Ş. GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yer
  → Geçici filtre (yalnız bu arama): il İzmir; nitelik kodu 4611; kaynak ÖSYM.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 179 kadro, 24 kurum; araç 24 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 9. 302010136 numaralı ÖSYM kadrosunu göster.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "osym_code", "values": ["302010136"]}], "ignore_saved_goals": true, "limit": 30}
  → 1 ilan (436 karakter, 1.0 sn); ilk: AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI — MÜHENDİS
  → Geçici filtre (yalnız bu arama): ÖSYM kodu 302010136.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 1 kadro, 1 kurum; araç 1 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 10. Bilgisayarla ilgili nitelik kodları neler?

Sonuç: **Karşılandı**

- `kamu_list_filter_options` {"field": "code", "query": "bilgisayar", "limit": 15}
  → Nitelik kodu (değer: açık ilan sayısı) / 4531 — Bilgisayar Mühendisliği, Bilgisayar Bilimleri Mühendisliği, Bilgisayar Bilimi ve…: 18 / 6225 — MEB onaylı Bilgisayar İşletmenliği Sertifikası sahibi olmak.: 11
  - Bağımsız sayım: 4531 kodu 18 kurumun satırlarında; araç 18 ilan gösterdi
  - Bağımsız sayım: 6225 kodu 11 kurumun satırlarında; araç 11 ilan gösterdi
  - Bağımsız sayım: 3173 kodu 9 kurumun satırlarında; araç 9 ilan gösterdi
  - Bağımsız sayım: 3249 kodu 8 kurumun satırlarında; araç 8 ilan gösterdi
  - Bağımsız sayım: 3366 kodu 7 kurumun satırlarında; araç 7 ilan gösterdi
  - Bağımsız sayım: 3248 kodu 6 kurumun satırlarında; araç 6 ilan gösterdi
  - Bağımsız sayım: 4533 kodu 6 kurumun satırlarında; araç 6 ilan gösterdi
  - Bağımsız sayım: 3359 kodu 4 kurumun satırlarında; araç 4 ilan gösterdi
  - Bağımsız sayım: 4524 kodu 4 kurumun satırlarında; araç 4 ilan gösterdi
  - Bağımsız sayım: 4527 kodu 4 kurumun satırlarında; araç 4 ilan gösterdi
  - Bağımsız sayım: 3238 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi
  - Bağımsız sayım: 4528 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi
  - Bağımsız sayım: 4529 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi
  - Bağımsız sayım: 4532 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi
  - Bağımsız sayım: 4535 kodu 1 kurumun satırlarında; araç 1 ilan gösterdi

## 11. Konya'da ön lisans kadroları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["Konya"]}, {"field": "education", "values": ["onlisans"]}, {"field": "source", "values": ["osym"]}], "ignore_saved_goals": true, "limit": 30}
  → 5 ilan (2174 karakter, 1.0 sn); ilk: TÜRKİYE İSTATİSTİK KURUMU BAŞKANLIĞI — KORUMA VE GÜVENLİK GÖREVLİSİ; DEVLET DEMİRYOLLARI TAŞIMACILIK A.Ş GENEL MÜDÜRLÜĞÜ — MEMUR
  → Geçici filtre (yalnız bu arama): il Konya; öğrenim düzeyi ön lisans; kaynak ÖSYM.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 15 kadro, 5 kurum; araç 5 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 12. Liseyi bitirdim (2001), Bursa'da ne var?

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["2001"]}, {"field": "province", "values": ["Bursa"]}], "ignore_saved_goals": true, "limit": 30}
  → 1 ilan (728 karakter, 1.1 sn); ilk: ÇEVRE, ŞEHİRCİLİK VE İKLİM DEĞİŞİKLİĞİ BAKANLIĞI — DESTEK PERSONELİ
  → Geçici filtre (yalnız bu arama): nitelik kodu 2001; il Bursa.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 1 kadro, 1 kurum; araç 1 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 13. İstanbul, Ankara ve İzmir dışında 4001 kadroları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001"]}, {"field": "province", "values": ["İstanbul", "Ankara", "İzmir"], "effect": "exclude"}], "ignore_saved_goals": true, "limit": 30}
  → 22 ilan (10503 karakter, 1.1 sn); ilk: DEVLET HAVA MEYDANLARI İŞLETMESİ GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî; BİLECİK ŞEYH EDEBALİ ÜNİVERSİTESİ — BÜRO PERSONELİ
  → Geçici filtre (yalnız bu arama): nitelik kodu 4001; il İstanbul, Ankara, İzmir (hariç).
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 10 kadro, 2 kurum; araç 2 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 14. 45 yaşında kadınım, lise mezunuyum; neye başvurabilirim?

Sonuç: **Karşılandı**

- `kamu_update_profile` {"changes": {"educations": [{"level": "lise"}], "gender": "female", "birth_date": "1981-03-02"}}
  → Öğrenim: boş → lise / Doğum tarihi: boş → 02.03.1981 / Cinsiyet: boş → kadın
- `kamu_search_jobs` {"filters": [{"field": "age", "values": ["45"]}, {"field": "gender", "values": ["kadın"]}, {"field": "education", "values": ["lise"]}]}
  → 40 ilan (6044 karakter, 3.2 sn); ilk: DIŞİŞLERİ BAKANLIĞI — KPSS-2026/2 merkezî yerleştirme (ÖSYM tercihi); Mezitli SYDV — Beden İşçisi (Temizlik Personeli)
  → Geçici filtre (yalnız bu arama): yaş 45; cinsiyet kadın; öğrenim düzeyi lise.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 178 kadro, 42 kurum; araç 25 kurum listeledi; listelenen satırlarda koşula uymayan: 0; 17 kurum satırda o bilgi okunamadığı için ayrıca bildirildi, include_unknown=true ile listeleniyor

## 15. Engelli kontenjanındaki ilanlar.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "quota_type", "values": ["engelli"]}], "ignore_saved_goals": true, "limit": 30}
  → 3 ilan (1157 karakter, 1.1 sn); ilk: Tekirdağ Su A.Ş. — Mühendis; Tekirdağ Su A.Ş. — Teknisyen
  → Geçici filtre (yalnız bu arama): özel kontenjan engelli.

## 16. Antalya'da güvenlik görevlisi.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "occupation", "values": ["güvenlik görevlisi"]}, {"field": "province", "values": ["Antalya"]}], "ignore_saved_goals": true, "limit": 30}
  → 0 ilan (463 karakter, 1.1 sn)
  → Geçici filtre (yalnız bu arama): meslek güvenlik görevlisi; il Antalya.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 17. Şoförlük ya da ehliyet isteyen işler.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "occupation", "values": ["şoför"], "group": "x"}, {"field": "licence", "values": ["B"], "group": "x"}], "ignore_saved_goals": true, "limit": 30}
  → 55 ilan (11586 karakter, 1.1 sn); ilk: Tepebaşı SYDV — Eğitmen; TÜRKİYE İSTATİSTİK KURUMU BAŞKANLIĞI — KPSS-2026/2 merkezî yerleştirme
  → Geçici filtre (yalnız bu arama): meslek şoför; ehliyet B.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 48; bunlardan listede 48; yalnız Kamu İK ile gelip koşula uymayan: 0

## 18. Ankara'da sürekli işçi temizlik.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "occupation", "values": ["temizlik"]}, {"field": "job_type", "values": ["sürekli işçi"]}, {"field": "province", "values": ["Ankara"]}], "ignore_saved_goals": true, "limit": 30}
  → 0 ilan (424 karakter, 1.1 sn)
  → Geçici filtre (yalnız bu arama): meslek temizlik; ilan türü sürekli işçi; il Ankara.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 19. KPSS istemeyen ilanlar.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "kpss_required", "values": ["yok"]}], "ignore_saved_goals": true, "limit": 30}
  → 161 ilan (12679 karakter, 1.0 sn); ilk: Mezitli SYDV — Beden İşçisi (Temizlik Personeli); Yeniçağ İlçesi SYDV — Temizlik Personeli
  → Geçici filtre (yalnız bu arama): KPSS şartı yok.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 163; bunlardan listede 163; yalnız Kamu İK ile gelip koşula uymayan: 0; 3 tanesi resmî kaynakta bu bilgi yazmadığı için ayrıca bildirildi ve include_unknown=true ile listeleniyor

## 20. KPSS P93 puanım 70, başvurabileceklerim.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "kpss_type", "values": ["P93"]}, {"field": "kpss_min", "values": ["70"], "op": "lte"}], "ignore_saved_goals": true, "limit": 30}
  → 11 ilan (4998 karakter, 1.2 sn); ilk: SİBER GÜVENLİK BAŞKANLIĞI — 2026 YILI SÖZLEŞMELİ PERSONEL ALIM İLANI; GAZİ ÜNİVERSİTESİ REKTÖRLÜĞÜ — 20 ADET SÖZLEŞMELİ PERSONEL ALIM İLANI 
  → Geçici filtre (yalnız bu arama): KPSS puan türü P93; KPSS taban puanı en çok 70.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 14; bunlardan listede 14; yalnız Kamu İK ile gelip koşula uymayan: 0; 3 tanesi resmî kaynakta bu bilgi yazmadığı için ayrıca bildirildi ve include_unknown=true ile listeleniyor

## 21. Son başvurusu 31 Aralık'a kadar olanlar.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "deadline", "values": ["2026-12-31"], "op": "lte"}], "ignore_saved_goals": true, "limit": 30}
  → 290 ilan (14044 karakter, 1.1 sn); ilk: Mezitli SYDV — Beden İşçisi (Temizlik Personeli); Tepebaşı SYDV — Eğitmen
  → Geçici filtre (yalnız bu arama): son başvuru günü en çok 2026-12-31.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 175; bunlardan listede 175; yalnız Kamu İK ile gelip koşula uymayan: 0

## 22. Son bir haftada yayımlanan ilanlar.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "published", "values": ["2026-12-17"], "op": "gte"}], "ignore_saved_goals": true, "limit": 30}
  → 252 ilan (13954 karakter, 1.0 sn); ilk: Mezitli SYDV — Beden İşçisi (Temizlik Personeli); Tepebaşı SYDV — Eğitmen
  → Geçici filtre (yalnız bu arama): yayın tarihi en az 2026-12-17.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 121; bunlardan listede 121; yalnız Kamu İK ile gelip koşula uymayan: 0; 6 tanesinde resmî kaynağın yayın tarihi 17 Aralık'tan önce (Kamu İK tarihi değil resmî tarih esas)

## 23. En az 5 kişi alan lisans kadroları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "count", "values": ["5"], "op": "gte"}, {"field": "education", "values": ["lisans"]}, {"field": "source", "values": ["osym"]}], "ignore_saved_goals": true, "limit": 30}
  → 23 ilan (10166 karakter, 1.0 sn); ilk: TÜRKİYE ELEKTRİK İLETİM A.Ş. GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yer; TÜRKİYE İSTATİSTİK KURUMU BAŞKANLIĞI — DİĞER TEKNİK HİZMET PERSONELİ
  → Geçici filtre (yalnız bu arama): kişi sayısı en az 5; öğrenim düzeyi lisans; kaynak ÖSYM.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 52 kadro, 23 kurum; araç 23 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 24. Yalnız üniversitelerdeki 4001 kadroları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "institution_type", "values": ["universite", "vakif_universitesi"]}, {"field": "code", "values": ["4001"]}], "ignore_saved_goals": true, "limit": 30}
  → 18 ilan (8656 karakter, 1.3 sn); ilk: BİLECİK ŞEYH EDEBALİ ÜNİVERSİTESİ — BÜRO PERSONELİ; Alanya Alaaddin Keykubat Üniversitesi — Araştırma Görevlisi
  → Geçici filtre (yalnız bu arama): kurum türü üniversite, vakıf üniversitesi; nitelik kodu 4001.

## 25. Devlet Su İşleri ilanları.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "institution", "values": ["Devlet Su İşleri"]}], "ignore_saved_goals": true, "limit": 30}
  → 1 ilan (712 karakter, 1.0 sn); ilk: DEVLET SU İŞLERİ GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yerleştirme (ÖS
  → Geçici filtre (yalnız bu arama): kurum Devlet Su İşleri.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 26. e-Devlet'ten başvurulan sözleşmeli işler.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "application_method", "values": ["e_devlet"]}, {"field": "job_type", "values": ["sozlesmeli"]}], "ignore_saved_goals": true, "limit": 30}
  → 24 ilan (10144 karakter, 1.0 sn); ilk: ÇANAKKALE ONSEKİZ MART ÜNİVERSİTESİ REKTÖRLÜĞÜ — PSİKOLOG (REKTÖRLÜK); MARMARA ÜNİVERSİTESİ REKTÖRLÜĞÜ — D01- Destek Personeli (Şoför)
  → Geçici filtre (yalnız bu arama): başvuru yolu e-Devlet; ilan türü sözleşmeli.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 27. Bilgisayar Mühendisliği mezunlarına ne var?

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "department", "values": ["Bilgisayar Mühendisliği"]}], "ignore_saved_goals": true, "limit": 30}
  → 62 ilan (15863 karakter, 1.3 sn); ilk: TÜRKİYE ELEKTRİK İLETİM A.Ş. GENEL MÜDÜRLÜĞÜ — MÜHENDİS; NEVŞEHİR HACI BEKTAŞ VELİ ÜNİVERSİTESİ — DESTEK PERSONELİ
  → Geçici filtre (yalnız bu arama): bölüm Bilgisayar Mühendisliği.
  - `section=open_to_all` ilk sayfası: 30 ilan, herhangi bir program kodu taşımayan ÖSYM satırı: 0
  - Koşula uymayan sayılan 30 satır ['lise', 'onlisans'] düzeyinde ve hepsi herhangi bir program kodu (2001/3001) taşıyor: True. Araç bunlara "herhangi bir ortaöğretim alanından / ön lisans programından mezunlara açık" notunu yazıyor.
  - Öğrenim düzeyi lisans eklenince: 21 kurum, bağımsız sayım 21, uymayan satır 0
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 35 kadro, 21 kurum; araç 21 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 28. Hemşire veya ebe alımı.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "occupation", "values": ["hemşire", "ebe"]}], "ignore_saved_goals": true, "limit": 30}
  → 11 ilan (3791 karakter, 1.1 sn); ilk: İNÖNÜ ÜNİVERSİTESİ — HEMŞİRE; EGE ÜNİVERSİTESİ — KPSS-2026/2 merkezî yerleştirme (ÖSYM tercihi)
  → Geçici filtre (yalnız bu arama): meslek hemşire, ebe.
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 29. Askerlik şartı olmayan ve tecrübe istemeyen ilanlar.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "military", "values": ["yok"]}, {"field": "experience", "values": ["yok"]}], "ignore_saved_goals": true, "limit": 30}
  → 191 ilan (16896 karakter, 1.5 sn); ilk: Yeniçağ İlçesi SYDV — Temizlik Personeli; İsper İstanbul Personel Yönetim A.Ş. — Makine Mühendisi, İnşaat Mühend
  → Geçici filtre (yalnız bu arama): askerlik yok; deneyim yok.

## 30. Van, Erzurum ya da Kars'ta 4001 veya 4003, 7225 olmasın, en az 2 kişi.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["Van", "Erzurum", "Kars"]}, {"field": "code", "values": ["4001", "4003"]}, {"field": "code", "values": ["7225"], "effect": "exclude"}, {"field": "count", "values": ["2"], "op": "gte"}], "ignore_saved_goals": true, …
  → 0 ilan (532 karakter, 1.7 sn)
  → Geçici filtre (yalnız bu arama): il Van, Erzurum, Kars; nitelik kodu 4001, 4003; nitelik kodu 7225 (hariç); kişi sayısı en az 2.
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 0 kadro, 0 kurum; araç 0 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 31. Sözleşmeli olup metninde 'arşiv' geçenler.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"filters": [{"field": "job_type", "values": ["sozlesmeli"]}, {"field": "text", "values": ["arşiv"]}], "ignore_saved_goals": true, "limit": 30}
  → 29 ilan (11930 karakter, 1.6 sn); ilk: NEVŞEHİR HACI BEKTAŞ VELİ ÜNİVERSİTESİ — KÜTÜPHANECİ; AĞRI İBRAHİM ÇEÇEN ÜNİVERSİTESİ — KÜTÜPHANECİ
  → Geçici filtre (yalnız bu arama): ilan türü sözleşmeli; ilan metninde geçen kelime arşiv.

## 32. Temizlik için Ankara, mühendislik için Konya kayıtlı; bu sefer İzmir'e de bak.

Sonuç: **Karşılandı**

- `kamu_save_goal` {"name": "temizlik", "add_filters": [{"field": "occupation", "values": ["temizlik"]}, {"field": "province", "values": ["Ankara"]}]}
  → Kaydedildi: / temizlik (hedef id: <id>) /   - Meslek: temizlik (şart) (filtre id: <id>)
- `kamu_save_goal` {"name": "harita", "add_filters": [{"field": "code", "values": ["4689"]}, {"field": "province", "values": ["Konya"]}]}
  → Kaydedildi: / harita (hedef id: <id>) /   - Nitelik kodu: 4689 (Jeodezi ve Fotogrametri Mühendisliği,…) (şart) (filtre id: <id>)
- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["İzmir"]}], "add_to_saved": true}
  → 6 ilan (2482 karakter, 1.4 sn); ilk: Yenimahalle SYDV — Temizlik Görevlisi; Akyurt SYDV — Temizlik Personeli
  → Geçici filtre (yalnız bu arama): il İzmir. Yalnız bu aramaya eklendi, kayıtlı hedef değişmedi: temizlik (Ankara + İzmir); harita (Konya + İzmir).
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 1 kadro, 1 kurum; araç 1 kurum listeledi; listelenen satırlarda koşula uymayan: 0
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 5; bunlardan listede 5; yalnız Kamu İK ile gelip koşula uymayan: 0

## 33. Bu sefer yalnız İzmir'e bak.

Sonuç: **Karşılandı**

- `kamu_save_goal` {"name": "temizlik", "add_filters": [{"field": "occupation", "values": ["temizlik"]}, {"field": "province", "values": ["Ankara"]}]}
  → Kaydedildi: / temizlik (hedef id: <id>) /   - Meslek: temizlik (şart) (filtre id: <id>)
- `kamu_search_jobs` {"filters": [{"field": "province", "values": ["İzmir"]}]}
  → 0 ilan (481 karakter, 1.2 sn)
  → Geçici filtre (yalnız bu arama): il İzmir. Yerini aldığı kayıtlı filtre: temizlik (Ankara).
  - Bağımsız sayım (Kamu İK ham dizini, açık ilan): 0; bunlardan listede 0; yalnız Kamu İK ile gelip koşula uymayan: 0

## 34. Kayıtlı kodlarıma 7225'i ekle, artık yalnız bu kodlarla olanları arasın.

Sonuç: **Karşılandı**

- `kamu_save_goal` {"name": "kodlarım", "add_filters": [{"field": "code", "values": ["4001", "6506"]}]}
  → Kaydedildi: / kodlarım (hedef id: <id>) /   - Nitelik kodu: 4001 (Herhangi bir lisans programından mezun…), 6506 (B Sınıfı Sürücü Belgesi sahibi olmak) (şart) (filtre id: <id>)
- `kamu_save_goal` {"goal_id": "<id>", "update_filters": [{"id": "<id>", "values": ["4001", "6506", "7225"], "op": "only"}]}
  → Kaydedildi: / kodlarım (hedef id: <id>) /   - Nitelik kodu: yalnız bunlar: 4001 (Herhangi bir lisans programından mezun…), 6506 (B Sınıfı Sürücü Belgesi sahibi olmak), 7225 (anlamı bu dönemin listesinde yok) (şart) (filtre id: bfd2
- `kamu_search_jobs` {"limit": 30}
  → 2 ilan (835 karakter, 1.1 sn); ilk: YÜKSEKÖĞRETİM KURULU BAŞKANLIĞI — MEMUR; BİLECİK ŞEYH EDEBALİ ÜNİVERSİTESİ — BÜRO PERSONELİ
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 2 kadro, 2 kurum; araç 2 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 35. PDF'ten okuduğum satırlar bana uyuyor mu?

Sonuç: **Karşılandı**

- `kamu_update_profile` {"changes": {"educations": [{"level": "lisans", "department": "Harita Mühendisliği"}], "gender": "male", "driving_licences": ["B"], "birth_date": "1999-05-10", "kpss": [{"type": "P3", "score": 78, "year": 2026}]}}
  → Öğrenim: boş → lisans Harita Mühendisliği / KPSS: boş → 2026 P3 78 / Doğum tarihi: boş → 10.05.1999
- `kamu_explain_codes` {"positions": [{"title": "Harita mühendisi", "codes": ["4689", "7257"]}, {"title": "Memur", "codes": ["4001", "6506"]}, {"title": "Koruma", "codes": ["4001", "1103"]}, {"title": "Yazım hatalı", "codes": ["4001", "650"]}]}
  → 5 nitelik kodu · KPSS-2026/2
  → - 4689: Jeodezi ve Fotogrametri Mühendisliği, Jeodezi ve Haritacılık Mühendisliği, Harita Mühendisliği, Geomatik Mühendisliği lisans programlarının birinden mezun olmak. → sağlıyorsunuz
  → - 7257: Seyahate ve/veya arazide çalışmaya uygun olmak. → belli değil: Nitelik kodu 7257 şartını sağladığınız doğrulanmadı.
  → - 4001: Herhangi bir lisans programından mezun olmak. → sağlıyorsunuz
  → - 6506: B Sınıfı Sürücü Belgesi sahibi olmak. → sağlıyorsunuz
  → - 1103: Cinsiyeti kadın olmak. → sağlamıyorsunuz
  → Okunamayan: “650” (kod 4 hanelidir).
  → Kadro satırları:
  → 1. Harita mühendisi [4689, 7257]: Açık kalan: 7257 (Seyahate ve/veya arazide çalışmaya uygun…)
  → 2. Memur [4001, 6506]: Bütün kodlar profiline uyuyor
  → 3. Koruma [4001, 1103]: Uygun değil: uymayan kod 1103 (Cinsiyeti kadın olmak)
  → 4. Yazım hatalı [4001]: Okunan kodlar profiline uyuyor; okunamayan: “650”

## 36. Sağladığım kodları kaydet (7225 var, 7257 yok) ve uyanları önce göster.

Sonuç: **Karşılandı**

- `kamu_update_profile` {"changes": {"educations": [{"level": "lisans", "department": "Harita Mühendisliği"}], "gender": "male", "driving_licences": ["B"], "birth_date": "1999-05-10", "kpss": [{"type": "P3", "score": 78, "year": 2026}], "codes": ["7225"], "codes_not_met": ["7257"]}}
  → Öğrenim: boş → lisans Harita Mühendisliği / KPSS: boş → 2026 P3 78 / Doğum tarihi: boş → 10.05.1999
- `kamu_search_jobs` {"filters": [{"field": "code", "values": ["4001", "4689"]}], "ignore_saved_goals": true, "limit": 30}
  → 44 ilan (14400 karakter, 2.5 sn); ilk: ERCİŞ BELEDİYE BAŞKANLIĞI — MÜHENDİS; ÇEVRE, ŞEHİRCİLİK VE İKLİM DEĞİŞİKLİĞİ BAKANLIĞI — KPSS-2026/2 merkezî
  → Geçici filtre (yalnız bu arama): nitelik kodu 4001, 4689.
  - Uygun olmadığı için gizlenenler de istenince: 52 ilan (ilk sonuçta 44)
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 74 kadro, 22 kurum; araç 22 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 37. En çok kadrosu olan kurumun bütün kadrolarını sayfa sayfa göster.

Sonuç: **Karşılandı**

- `kamu_search_jobs` {"job_id": "osym:2026-2-060e90a6f8", "limit": 30} (offset ile sayfalanarak)
  → 419 kadronun 419 tanesi listelendi; ilk sayfa 13079 karakter

## 38. Ankara'da sözleşmeli ya da İzmir'de memur (iki ayrı birleşim).

Sonuç: **Karşılandı**

- `kamu_save_goal` {"name": "Ankara sözleşmeli", "add_filters": [{"field": "province", "values": ["Ankara"]}, {"field": "job_type", "values": ["sozlesmeli"]}]}
  → Kaydedildi: / Ankara sözleşmeli (hedef id: <id>) /   - İl: Ankara (şart) (filtre id: <id>)
- `kamu_save_goal` {"name": "İzmir memur", "add_filters": [{"field": "province", "values": ["İzmir"]}, {"field": "job_type", "values": ["memur"]}]}
  → Kaydedildi: / İzmir memur (hedef id: <id>) /   - İl: İzmir (şart) (filtre id: <id>)
- `kamu_search_jobs` {"limit": 30}
  → 38 ilan (16235 karakter, 1.1 sn); ilk: ELEKTRİK ÜRETİM A.Ş. GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yerleştirme; TÜRKİYE ELEKTRİK İLETİM A.Ş. GENEL MÜDÜRLÜĞÜ — KPSS-2026/2 merkezî yer
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 219 kadro, 29 kurum; araç 29 kurum listeledi; listelenen satırlarda koşula uymayan: 0

## 39. 2025/1 dönemi listemde 6506 ve 9999 vardı, ne demek?

Sonuç: **Karşılandı**

- `kamu_explain_codes` {"codes": ["6506", "9999"], "round": "2025/1"}
  → 2 nitelik kodu
  → - 6506: anlamı bilinmiyor
  → - 9999: anlamı bilinmiyor
  → KPSS-2025/1 kod listesi elimde yok, bu yüzden anlam yazmadım. Elimdeki liste KPSS-2026/2; onun anlamlarını görmek için round vermeden çağırın.
  → Profil boş: kodlar profilinizle karşılaştırılmadı.
- `kamu_explain_codes` {"codes": ["6506", "9999"]}
  → 2 nitelik kodu · KPSS-2026/2
  → - 6506: B Sınıfı Sürücü Belgesi sahibi olmak.
  → - 9999: KPSS-2026/2 kod listesinde yok
  → Anlamlar KPSS-2026/2 dönemine ait; kodlar dönemden döneme değişebilir, listeniz başka dönemdense geçerli olmayabilir.
  → Profil boş: kodlar profilinizle karşılaştırılmadı.
  - Bağımsız sayım: en büyük kurumun 419 satırı var

## 40. Hemşirelik lisansı, ehliyet B, sertifika yok; hedefimde lisans ve Ege illeri, İzmir öncelikli.

Sonuç: **Karşılandı**

- `kamu_update_profile` {"changes": {"educations": [{"level": "lisans", "department": "Hemşirelik"}], "driving_licences": ["B"]}}
  → Öğrenim: boş → lisans Hemşirelik / Ehliyet: boş → B
- `kamu_save_goal` {"name": "Ege", "add_filters": [{"field": "province", "values": ["İzmir", "Aydın", "Manisa", "Muğla", "Denizli"]}, {"field": "education", "values": ["lisans"]}, {"field": "province", "values": ["İzmir"], "effect": "prefer"}]}
  → Kaydedildi: / Ege (hedef id: <id>) /   - İl: İzmir, Aydın, Manisa, Muğla, Denizli (şart) (filtre id: <id>)
- `kamu_search_jobs` {}
  → 20 ilan (6693 karakter, 2.5 sn); ilk: EGE ÜNİVERSİTESİ — KPSS-2026/2 merkezî yerleştirme (ÖSYM tercihi); AYDIN ADNAN MENDERES ÜNİVERSİTESİ — HEMŞİRE
  - Bağımsız sayım (ÖSYM, pdftotext): koşulu sağlayan 45 kadro, 16 kurum; araç 16 kurum listeledi; listelenen satırlarda koşula uymayan: 0
