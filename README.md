# Kamu İlan MCP

Kamu İlan MCP, başvurusu süren veya henüz başlamamış kamu iş ilanlarını bulur.
Bilgilerinizi bir kez kaydedersiniz; her ilanı bu bilgilerle karşılaştırır ve nedenini yazar.
Bunu kendi yapay zekâ uygulamanızda, konuşarak kullanırsınız.

**Yapmadıkları:**

- Sizin yerinize başvuru yapmaz.
- Resmî bir hizmet değildir. Hiçbir kamu kurumuyla bağlantısı yoktur.
- Son söz her zaman resmî ilandadır. Başvurmadan önce resmî ilanı okuyun.

## 1. Gerekenler

- Linux, macOS veya Windows yüklü bir bilgisayar.
- Yerel MCP sunucusu destekleyen bir yapay zekâ uygulaması. Bu belge **Claude Desktop** için yazıldı.
  - `MCP`: yapay zekâ uygulamasının başka programlardaki işlevleri kullanmasını sağlayan ortak yöntem.
- `uv`: Python programlarını kurup çalıştıran araç. Gerekli Python sürümünü (3.11 veya üstü) kendisi indirebilir.
- İnternet bağlantısı.

Program kendi bilgisayarınızda çalışır. Uygulama programı kendisi başlatır ve onunla `stdio`
üzerinden, yani internete bir adres açmadan konuşur. **Bu sürümde telefonda ve web tarayıcısında
kullanılamaz.**

### Neler denendi?

| Adım | Durum |
|---|---|
| Linux'ta kurulum ve sunucunun bir MCP istemcisiyle çalışması | Denendi |
| Claude Desktop'ta kullanım (Linux dâhil) | **Denenmedi** |
| macOS | **Denenmedi** |
| Windows | **Denenmedi** |

## 2. Kurulum

### 2.1. `uv` kurun

Kurulum adımları: <https://docs.astral.sh/uv/getting-started/installation/>

Sonra `uv` programının tam yolunu öğrenin. Bu yolu birazdan yazacaksınız.

Linux ve macOS:

```bash
command -v uv
```

Windows (PowerShell):

```powershell
where.exe uv
```

### 2.2. Programı hazırlayın

Proje klasörünü bilgisayarınıza alın. Terminalde o klasöre girin ve şunu çalıştırın:

```bash
uv sync --frozen --no-dev
```

### 2.3. Claude Desktop ayar dosyasını açın

Claude Desktop'ta, bilgisayarın üst menüsündeki **Claude** menüsünden **Settings…** → **Developer** →
**Edit Config** yolunu izleyin. Dosya yoksa bu düğme oluşturur.

Dosyanın yeri:

| Sistem | Dosya |
|---|---|
| Linux | `~/.config/Claude/claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |

Değiştirmeden önce dosyanın bir kopyasını alın. Dosyada başka sunucular varsa silmeyin;
`kamu-ilan` bölümünü `mcpServers` içine, onların yanına ekleyin.

**Linux ve macOS:**

```json
{
  "mcpServers": {
    "kamu-ilan": {
      "command": "/UV/TAM/YOLU/uv",
      "args": [
        "--directory",
        "/PROJE/KLASORUNUN/TAM/YOLU",
        "run",
        "--frozen",
        "--no-dev",
        "kamu-ilan-mcp"
      ]
    }
  }
}
```

**Windows:**

```json
{
  "mcpServers": {
    "kamu-ilan": {
      "command": "C:\\UV\\TAM\\YOLU\\uv.exe",
      "args": [
        "--directory",
        "C:\\PROJE\\KLASORUNUN\\TAM\\YOLU",
        "run",
        "--frozen",
        "--no-dev",
        "--with",
        "tzdata",
        "kamu-ilan-mcp"
      ]
    }
  }
}
```

- Büyük harfli yolları kendi yollarınızla değiştirin.
- Windows'ta her `\` işaretini `\\` olarak yazın.
- Windows'ta `--with tzdata` gereklidir. Windows'ta saat dilimi bilgisi hazır gelmez; bu ek olmadan
  program açılmaz.

### 2.4. Çalıştığını kontrol edin

1. Claude Desktop'ı tamamen kapatıp yeniden açın.
2. Mesaj kutusunun yanındaki **+** düğmesinden **Connectors** bölümüne bakın. `kamu-ilan` görünmeli.
3. Şunu yazın: **"Kamu ilanı kaynaklarının durumunu göster."** Her kaynağın durumu gelmeli.

Görünmüyorsa günlük dosyalarına bakın (`mcp.log` ve `mcp-server-kamu-ilan.log`):

| Sistem | Klasör |
|---|---|
| Linux | `~/.config/Claude/logs` |
| macOS | `~/Library/Logs/Claude` |
| Windows | `%APPDATA%\Claude\logs` |

## 3. İlk kullanım

Kendinizi bir iki cümleyle anlatmanız yeter:

> Muhasebe ön lisans mezunuyum, KPSS P93 puanım 74. Ankara'da oturuyorum. Ankara ve Konya'da kendi
> bölümüme, Ankara'da temizlik işlerine bakmak istiyorum.

Yapay zekâ eksikleri sorar:

- Öğrenim durumunuz, bölümünüz ve mezuniyet yılınız
- KPSS puanınız (yıl, puan türü, puan)
- Doğum tarihiniz
- Oturduğunuz il ve ilçe
- Hangi işleri, hangi illerde aradığınız

Genel şartları da bir kez, tek liste hâlinde sorar (vatandaşlık, kamu haklarından mahrum olmamak
gibi). Anladıklarını özetler; siz onaylayınca kaydeder.

İki kavram var:

- **Profil:** sizinle ilgili bilgiler (diploma, puan, doğum tarihi gibi).
- **İş hedefi:** ne aradığınız (iş türü, iller). Birden fazla hedef ekleyebilirsiniz.

Bu bilgileri **bir kez** girersiniz. Sonraki sohbetlerde yeniden sorulmaz. Bilgi vermek
istemezseniz de arama yapabilirsiniz; o zaman uygunluk sonucu yerine ilanın şartlarını görürsünüz.

Program ilk açıldığında ilanları indirir. İlk arama bu yüzden daha uzun sürebilir.

## 4. Örnek cümleler

**Arama**

- "Bana uygun ne var?"
- "Ankara'da KPSS istemeyen temizlik ilanlarını göster."
- "Son başvuru günü yaklaşan ilanlar hangileri?"

**Birden fazla hedef**

- "Muhasebe için ayrı, güvenlik görevlisi için ayrı bir hedef kaydet."
- "Yalnız temizlik hedefime bak."
- "Güvenlik aramasını şimdilik durdur."

**Yalnız bu aramaya özel değişiklik** ("bu sefer")

- "Bu sefer İzmir'e de bak."
- "Bu aramada il filtresini kaldır."
- "Bu sefer yalnız sürekli işçi ilanlarını göster."

**Kalıcı değişiklik** ("artık")

- "Artık Eskişehir'i de temizlik hedefime ekle."
- "Geçici işçi ilanlarını bir daha gösterme."
- "KPSS puanım 78 oldu, güncelle."

**İlan ayrıntısı ve uygunluk**

- "İkinci ilanın şartlarını göster."
- "Bu kadroya uygun muyum, neden?"
- "Bu ilanda hangi şartım eksik?"

**Takip**

- "Bu ilanı kaydet."
- "Bu ilana başvurdum, not ekle: belgeler teslim edildi."
- "Takip ettiğim ilanlarda değişiklik var mı?"

**Yalnız yeniler**

- "Bugün yeni ne var?"
- "Daha önce göstermediklerini getir."
- "Temizlik hedefimde yeni ilan var mı?"

Uygulamada iki hazır komut da vardır: `ilk_kurulum` ve `gunluk_ozet`.

## 5. Sonuçlar ne demek?

| Sonuç | Anlamı |
|---|---|
| **Uygun** | Resmî ilan metni okundu ve bilinen bütün şartları sağlıyorsunuz. |
| **Uygun olabilir** | En az bir şart belli değil, bir bilginiz eksik veya ilan henüz tam değerlendirilmedi. |
| **Uygun değil** | En az bir şartı sağlamıyorsunuz. Nedeni yazılır. |

Karar iki aşamada verilir:

1. **Program** açıkça yazılmış şartları kendisi kontrol eder. Biri sağlanmıyorsa sonuç "Uygun değil"
   olur. Yapay zekâ bunu değiştiremez.
2. **Bağlı yapay zekâ** kalan şart cümlelerini tek tek okur. Program, cevapsız cümle bırakılmasına
   izin vermez.

Yalnız Kamu İK'da bulunan bir ilan için "Uygun" denmez.

**Hata olabilir.** Program bir cümleyi yanlış okuyabilir veya yapay zekâ yanlış yorumlayabilir.
Başvurmadan önce resmî ilanı kendiniz kontrol edin. "Uygun" sonucu işe yerleşeceğiniz anlamına
gelmez.

## 6. Kaynaklar

| Kaynak | Ne | Sınırı |
|---|---|---|
| SBB Kamu İlan | Resmî | Bazı ilanlar taranmış belgedir, metni okunamaz. İlana sitede başlığıyla aramanız gerekir. |
| Kariyer Kapısı | Resmî | Bazı ilanlarda metin veya kadro bilgisi yoktur. |
| Kamu İK | **Resmî değil** | Bilgileri resmî ilandan farklı olabilir. |

- Metni okunamayan ilanlarda program şartları tahmin etmez; bunu söyler.
- İŞKUR'a doğrudan bağlanmaz. İşçi ilanlarının bir kısmı eksik kalabilir.
- Her kamu ilanını bulacağının garantisi yoktur.
- Siteler değişirse bir kaynak okunamaz hâle gelebilir. Durumu "Kaynakların durumunu göster" diye
  sorabilirsiniz.

**Yenileme:** Program açıkken bir kaynağın son güncellemesinin üzerinden 60 dakika geçince o kaynağı
yeniden okur. Claude Desktop kapalıyken güncelleme yapılmaz ve bildirim gelmez.

Kamu İK'yı kullanmak istemiyorsanız 10. bölüme bakın.

## 7. Gizlilik

**Ne saklanır?** Profiliniz, iş hedefleriniz, takip listeniz ve notlarınız, gördüğünüz ilanların
işaretleri, değerlendirme sonuçları. Ayrıca indirilen ilanlar.

**Nerede?** Bilgisayarınızda, `kamu.sqlite3` adlı dosyada (yanında `-wal` ve `-shm` dosyaları
olabilir). Bu dosya şifreli değildir.

| Sistem | Klasör |
|---|---|
| Linux | `~/.local/share/kamu-ilan-mcp` |
| macOS | `~/Library/Application Support/kamu-ilan-mcp` |
| Windows | `%LOCALAPPDATA%\kamu-ilan-mcp\kamu-ilan-mcp` |

**Kime gider?**

- Program, ilan sitelerine **profil bilgisi göndermez**. Yalnız ilanları okur.
- Bağladığınız **yapay zekâ uygulaması**, programın döndürdüğü her şeyi görür. Buna profiliniz,
  hedefleriniz ve notlarınız dâhildir. Bu uygulamanın gizlilik koşulları geçerlidir.

**Nasıl silinir?**

- "Bilgilerimi sil" deyin. Önce neyin silineceği gösterilir; onaylarsanız silinir. İndirilen
  ilanlar kalır. Program eski kopyaların temizlenemediğini yazarsa diğer Claude pencerelerini
  kapatıp silmeyi yeniden isteyin.
- Her şeyi silmek için Claude Desktop'ı kapatın ve yukarıdaki klasörü silin.
- Sohbet geçmişiniz yapay zekâ uygulamasında kalır. Onu uygulamadan ayrıca silmeniz gerekir.

**T.C. kimlik numaranızı ve hiçbir şifrenizi yazmayın.** Program bunları istemez. Kaydetmeye
çalışırsanız reddeder, ama yazdığınız mesajı yapay zekâ uygulaması yine de görür.

Engellilik ve eski hükümlülük bilgisi yalnız siz söylerseniz kaydedilir. Söylemek zorunda değilsiniz.

## 8. Araçlar

Araç, yapay zekânın programda çağırdığı tek bir işlevdir. Adlarını bilmeniz gerekmez.

| Araç | Ne yapar? |
|---|---|
| `kamu_get_profile` | Profilinizi, iş hedeflerinizi ve filtrelerini gösterir. |
| `kamu_update_profile` | Profilinizde söylediğiniz alanları değiştirir. |
| `kamu_save_goal` | İş hedefi ekler, değiştirir, açar veya durdurur. |
| `kamu_delete_goal` | Tek bir iş hedefini siler. |
| `kamu_delete_my_data` | Hakkınızda kayıtlı her şeyi onayınızla siler. |
| `kamu_search_jobs` | Açık ilanları arar. |
| `kamu_list_filter_options` | Bir filtre için ilanlarda geçen değerleri listeler. |
| `kamu_get_job` | İlanın kadrolarını, şart cümlelerini ve kaynağını getirir. |
| `kamu_save_review` | Şart cümlelerinin değerlendirmesini denetleyip kaydeder. |
| `kamu_track_job` | İlanı kaydedildi, başvuruldu, ilgilenmiyorum gibi işaretler. |
| `kamu_list_tracked` | Takip listesini, değişen son günleri ve iptalleri gösterir. |
| `kamu_mark_seen` | Size gösterilen ilanları görüldü sayar. |
| `kamu_source_status` | Kaynakların son güncellemesini ve hatalarını gösterir. |

## 9. Ortam değişkenleri

Ortam değişkeni, programa açılırken verilen ayardır. İkisi de isteğe bağlıdır.

| Değişken | Ne yapar? |
|---|---|
| `KAMU_ILAN_DATA_DIR` | Verilerin saklanacağı klasörü değiştirir. |
| `KAMU_ILAN_DISABLE_KAMU_IK` | `1` yazılırsa Kamu İK kaynağı kapanır. |

Claude Desktop ayarında `kamu-ilan` bölümünün içine eklenir:

```json
"env": {
  "KAMU_ILAN_DISABLE_KAMU_IK": "1"
}
```

## 10. Geliştirme ve testler

Proje klasöründe:

```bash
uv sync --frozen
```

```bash
uv run pytest
```

```bash
uv run ruff check .
```

```bash
uv run ruff format --check .
```

```bash
uv run mypy src
```

Sunucuyu elle başlatmak için:

```bash
uv run --frozen --no-dev kamu-ilan-mcp
```

Sunucu açılınca ekrana bir şey yazmadan bekler; hata ve uyarılar ayrıca yazılır. Kapatmak için
`Ctrl+C` tuşlarına basın.
