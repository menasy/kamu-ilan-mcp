# Kamu İlan MCP

**Kamu iş ilanlarını yapay zekâ asistanınızla konuşarak arayın.**

Öğrenim durumunuzu, KPSS puanınızı ve aradığınız işi bir kez anlatırsınız. Kamu İlan MCP başvurusu
kapanmamış ilanları tarar, şartları bilgilerinizle karşılaştırır ve size uyanları nedenleriyle gösterir.

Program kendi bilgisayarınızda çalışır. Üyelik, API anahtarı veya T.C. kimlik numarası istemez.

> [!IMPORTANT]
> Bu proje resmî bir kamu hizmeti değildir. Başvurmadan önce ilanın resmî metnini mutlaka okuyun.

[Özellikler](#özellikler) · [Kurulum](#kurulum) · [Kullanım](#kullanım) ·
[Nitelik kodları](#nitelik-kodları) · [Sonuçlar](#sonuçlar-ne-anlama-gelir) ·
[Kaynaklar](#kaynaklar) · [Gizlilik](#gizlilik) · [Sorun giderme](#sorun-giderme)

## Özellikler

- **Dört kaynak, tek arama:** SBB Kamu İlan, Kariyer Kapısı, ÖSYM ve Kamu İK ilanları birlikte aranır.
- **Kişisel değerlendirme:** Her ilanın size uyup uymadığı, hangi şart yüzünden uymadığıyla birlikte yazılır.
- **Birden fazla iş hedefi:** Kendi bölümünüzdeki ilanları ve başka bir mesleği ayrı ayrı izleyebilirsiniz.
- **Serbest filtreleme:** İl, meslek, bölüm, KPSS, yaş, ehliyet, kurum, son başvuru tarihi ve daha
  fazlasını dilediğiniz gibi birleştirip kaydedebilirsiniz.
- **Nitelik kodları:** ÖSYM kodlarının anlamını öğrenebilir, istediğiniz kadar kodla arama yapabilirsiniz.
- **İlan takibi:** Kaydettiğiniz ilanların uzayan başvuru süresini ve iptalini görürsünüz.

## Kurulum

Kamu İlan MCP, yerel MCP sunucusu çalıştırabilen masaüstü uygulamalarıyla kullanılır. Aşağıda Claude
Desktop ve Claude Code için kurulum anlatılıyor. Telefon uygulamalarında ve tarayıcıda çalışmaz.

İki yoldan birini seçin:

- [Yapay zekâ ile kurulum](#yapay-zekâ-ile-kurulum): Claude Code gibi komut çalıştırabilen bir asistanınız varsa.
- [Manuel kurulum](#manuel-kurulum): Adımları kendiniz uygulamak isterseniz.

### Yapay zekâ ile kurulum

Asistanınıza bu sayfanın bağlantısını verip "Bu projeyi kur" yazın veya aşağıdaki metni kopyalayıp
gönderin. Asistan bu metindeki adımları uygular; program kurmadan ve ayar değiştirmeden önce size sorar.

```text
Görevin, "Kamu İlan MCP" sunucusunu bu bilgisayara kurup kullandığım yapay zekâ uygulamasına
bağlamak. Bu, stdio ile çalışan yerel bir MCP sunucusu.
Depo: https://github.com/menasy/kamu-ilan-mcp

1. İşletim sistemini belirle (Linux, macOS veya Windows).
2. `git` ve `uv` kurulu mu bak. Eksik olanın resmî kurulum yolunu göster ve kurmadan önce sor.
   - uv, Linux/macOS: curl -LsSf https://astral.sh/uv/install.sh | sh
   - uv, Windows: powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   - git: https://git-scm.com/downloads
3. Nereye kuracağını sor. Varsayılan, ana klasörümdeki `kamu-ilan-mcp` klasörü.
   Klasör yoksa depoyu oraya `git clone` ile indir. Varsa `git pull --ff-only` ile güncelle;
   yerel değişikliklerin üzerine asla yazma. Klasörde başka bir şey varsa veya güncelleme
   başarısız olursa dur ve bana söyle.
4. Proje klasöründe `uv sync --frozen --no-dev` çalıştır. `uv`nin tam yolunu bul (yeni kurulduysa
   `PATH`te olmayabilir; ev klasöründeki `.local/bin` içine bak).
5. Hangi uygulamayı kullandığımı sor (belli değilse). Sunucunun adı `kamu-ilan`, komutu `uv`nin tam
   yolu, argümanları: --directory <proje klasörünün tam yolu> run --frozen --no-dev kamu-ilan-mcp
   - Claude Desktop: ayar dosyası `claude_desktop_config.json`.
     Linux: ~/.config/Claude/   macOS: ~/Library/Application Support/Claude/   Windows: %APPDATA%\Claude\
     Dosya varsa önce yedeğini al, yoksa oluştur. `kamu-ilan` kaydı zaten varsa onu güncelle.
     Yalnız `mcpServers.kamu-ilan` kaydını ekle; diğer her şeyi koru.
     Sonra dosyanın geçerli JSON olduğunu denetle. Dosya geçerli JSON değilse dokunma ve bana söyle.
   - Claude Code: claude mcp add --scope user kamu-ilan -- <uv tam yolu> <argümanlar>
     Önce `claude mcp add --help` ile yazımı doğrula.
   - Yerel MCP sunucusu destekleyen başka bir uygulama: aynı komut ve argümanlarla o uygulamanın
     kendi belgesini izle.
   Ayar dosyasını değiştirmeden veya komutu çalıştırmadan önce ne yapacağını göster ve onayımı al.
6. Kontrol et: sunucuyu 5. maddedeki komut ve argümanlarla başlat, stdin'den MCP `initialize`,
   `notifications/initialized` ve `tools/list` mesajlarını gönder, cevap gelene kadar stdin'i açık
   tut. 14 araç görmelisin. Claude Code için ayrıca `claude mcp list` çıktısına bak.
7. Uygulamayı tamamen kapatıp açmamı ve şunu yazmamı iste: Kamu ilanı kaynaklarının durumunu göster

Kurallar:
- Hata olursa gerçek hata mesajını göster. Tahmin yürütme, dosyalarımı silme, sormadan yönetici
  yetkisi kullanma.
- T.C. kimlik numarası, şifre veya API anahtarı isteme; hiçbiri gerekmiyor.
- Bu bilgisayarda komut çalıştıramıyorsan aynı adımları bana tek tek yaptır.
- Bitince kısaca yaz: nereye kuruldu, hangi dosya değişti, yedek nerede.
```

### Manuel kurulum

#### 1. Gerekli programları kurun

- [Git](https://git-scm.com/downloads)
- [uv](https://docs.astral.sh/uv/getting-started/installation/): Python paket yöneticisi. Gereken Python
  sürümü yoksa onu da indirir.

#### 2. Projeyi indirin

```bash
git clone https://github.com/menasy/kamu-ilan-mcp.git
cd kamu-ilan-mcp
uv sync --frozen --no-dev
```

#### 3. İki tam yolu not edin

| | Linux ve macOS | Windows (PowerShell) |
|---|---|---|
| `uv` programının yolu | `command -v uv` | `(Get-Command uv).Source` |
| Proje klasörünün yolu | `pwd` | `(Get-Location).Path` |

#### 4. Uygulamanıza ekleyin

**Claude Desktop**

**Settings → Developer → Edit Config** yolunu izleyip `claude_desktop_config.json` dosyasını açın.
`command` ve `--directory` değerlerine 3. adımdaki yolları yazın:

```json
{
  "mcpServers": {
    "kamu-ilan": {
      "command": "/home/ayse/.local/bin/uv",
      "args": [
        "--directory", "/home/ayse/kamu-ilan-mcp",
        "run", "--frozen", "--no-dev", "kamu-ilan-mcp"
      ]
    }
  }
}
```

Dosyada başka ayarlar varsa silmeyin; yalnız `kamu-ilan` kaydını `mcpServers` içine ekleyin. Windows'ta
yolları çift ters eğik çizgiyle yazın: `C:\\Users\\Ayse\\kamu-ilan-mcp`.

**Claude Code**

```bash
claude mcp add --scope user kamu-ilan -- /UV/YOLU --directory /PROJE/YOLU run --frozen --no-dev kamu-ilan-mcp
```

#### 5. Kurulumu kontrol edin

Uygulamayı tamamen kapatıp yeniden açın ve yeni bir sohbete şunu yazın:

> Kamu ilanı kaynaklarının durumunu göster

Kaynakların listesi geliyorsa kurulum tamamdır. İlk açılışta ilanlar indirilir; birkaç dakika sürebilir.

### Güncelleme

Proje klasöründe şu komutları çalıştırın, sonra uygulamayı yeniden başlatın:

```bash
git pull --ff-only
uv sync --frozen --no-dev
```

## Kullanım

Özel bir komut öğrenmeniz gerekmez, günlük dille yazmanız yeterlidir. Aşağıdaki örneklerde Ankara'da
oturan bir muhasebe mezunu iş arıyor.

### 1. Kendinizi tanıtın

> Muhasebe ön lisans mezunuyum. KPSS P93 puanım 74, B sınıfı ehliyetim var, Ankara'da oturuyorum.
> Ankara ve Konya'da kendi bölümüme uygun ilanlara, Ankara'da da KPSS istemeyen temizlik işlerine
> bakmak istiyorum.

Asistan eksik bilgileri sorar, kaydedeceklerini özetler ve onayınızı alır. Bu örnekte iki **iş hedefi**
oluşur: biri muhasebe, diğeri temizlik. Bilgileriniz sonraki sohbetlerde de geçerlidir.

### 2. İlan arayın

> Bana uygun hangi ilanlar var?

> Yalnız temizlik hedefime bak, son başvurusu en yakın olanları önce göster.

### 3. Bir ilanı inceleyin

> İkinci ilanın şartlarını tek tek açıkla. Hangilerini sağlıyorum?

### 4. Aramayı değiştirin

| Ne yazarsınız? | Ne olur? |
|---|---|
| "Bu sefer Eskişehir'e de bak." | Eskişehir yalnız o aramaya eklenir. |
| "Bu sefer yalnız Eskişehir'e bak." | O aramada kayıtlı iller yerine Eskişehir kullanılır. |
| "Artık temizlik hedefimde Eskişehir de olsun." | Hedefiniz kalıcı olarak değişir. |
| "Muhasebe hedefimi şimdilik durdur." | Hedef silinmez, aramalara katılmaz. |

### 5. Başvurularınızı takip edin

> Bu ilanı kaydet.

> Bu ilana başvurdum, sınav sonucunu bekliyorum.

> Takip ettiğim ilanlarda değişiklik var mı?

> Son baktığımdan beri hangi yeni ilanlar çıktı?

Program kendiliğinden bildirim göndermez; değişiklikleri siz sorduğunuzda gösterir.

## Nitelik kodları

KPSS merkezî yerleştirmelerinde kadroların şartları dört haneli **nitelik kodlarıyla** yazılır. Örneğin
`3173` muhasebe ön lisans programlarını, `6506` B sınıfı sürücü belgesini gösterir.

### Kodlarla arama

| Ne yazarsınız? | Hangi kadrolar gelir? |
|---|---|
| "3173 veya 3001 kodlu kadroları göster." | Bu kodlardan en az biri olanlar |
| "Hem 3001 hem 6551 isteyenleri göster." | İkisi birden olanlar |
| "Bende yalnız 3173 ve 6506 var, başka kod istemeyenleri bul." | Başka özel şart aramayanlar |
| "7300 kodlu olanları çıkar." | Bu kodu taşımayanlar |
| "3173 kodlu olsun, Ankara veya Konya'da olsun." | İki koşula birden uyanlar |

### Kılavuzdaki kodları sorma

> Ehliyetle ilgili nitelik kodları neler?

> 3173, 6506 ve 7257 ne demek? Hangilerini sağlıyorum?

### PDF'teki kadroları değerlendirme

Kadro tablosunun PDF'ini sohbete ekleyip sorun:

> Bu PDF'teki kadrolardan hangileri bana uyuyor?

PDF'i asistanınız okur, kodları Kamu İlan MCP açıklar ve profilinizle karşılaştırır. Yukarıdaki muhasebe
mezunu için sonuç şöyle olur:

| Kadro | Kodlar | Değerlendirme |
|---|---|---|
| Büro personeli | 3173, 6506 | Bütün kodlar uyuyor |
| Büro personeli | 3173, 7257 | Belli değil: seyahate veya arazide çalışmaya uygunluk sorulmalı |
| Şoför | 3001, 6514 | Uygun değil: D sınıfı ehliyet gerekiyor |
| Memur | 4001 | Uygun değil: lisans mezuniyeti gerekiyor |

Asistanın okuduğu kodları PDF ile karşılaştırın. Kodların anlamı dönemden döneme değişebilir; cevapta
hangi dönemin listesinin kullanıldığı yazar.

ÖSYM kadroları yalnız tercih dönemi açıkken listelenir. Kodların anlamını dönem kapalıyken de sorabilirsiniz.

## Sonuçlar ne anlama gelir?

| Sonuç | Anlamı |
|---|---|
| **Uygun** | Resmî ilan metnindeki şartlar değerlendirildi ve hepsini sağlıyorsunuz. |
| **Uygun olabilir** | Eksik bir bilgi, belirsiz bir şart veya henüz değerlendirilmemiş bir bölüm var. |
| **Uygun değil** | En az bir şartı sağlamıyorsunuz. |

Öğrenim düzeyi, yaş ve KPSS gibi açık şartları program karşılaştırır. Yoruma açık cümleleri asistanınız
değerlendirir. İkisi de yanılabilir; kesin bilgi resmî ilandadır.

## Kaynaklar

| Kaynak | Resmî mi? | İçerik |
|---|---|---|
| [SBB Kamu İlan](https://kamuilan.sbb.gov.tr/) | Evet | Kamu kurumlarının personel alım ilanları |
| [Kariyer Kapısı](https://kariyerkapisi.gov.tr/) | Evet | Kariyer Kapısı'nda yayımlanan ilanlar |
| [ÖSYM](https://www.osym.gov.tr/) | Evet | KPSS merkezî yerleştirme kadroları ve nitelik kodları |
| [Kamu İK](https://kamuik.com/) | Hayır | Tamamlayıcı ilan bilgileri ve işçi alımları |

Aynı ilan birden fazla kaynakta varsa tek sonuçta birleştirilir. Metni okunamayan ilanlar ayrıca
belirtilir. Kaynaklardan biri açılmazsa arama diğerleriyle sürer.

<details>
<summary>Kamu İK kaynağını kapatma</summary>

Claude Desktop ayar dosyasında `kamu-ilan` kaydına şu satırı ekleyin:

```json
"env": { "KAMU_ILAN_DISABLE_KAMU_IK": "1" }
```

</details>

## Gizlilik

- Profiliniz, iş hedefleriniz, takip listeniz ve değerlendirmeleriniz yalnız bilgisayarınıza kaydedilir.
  Kayıtlar şifrelenmez.
- İlan sitelerine profil bilgileriniz gönderilmez.
- Kullandığınız yapay zekâ uygulaması, sohbette geçen bilgileri ve programın cevaplarını görür. Bu veriler
  o uygulamanın gizlilik koşullarına tabidir.
- T.C. kimlik numaranızı veya şifrelerinizi yazmayın; program bunlara ihtiyaç duymaz.

Kayıtlarınızı silmek için sohbete "Bilgilerimi sil" yazın. Silmeden önce onayınız istenir.

<details>
<summary>Kayıtların bulunduğu klasör</summary>

| Sistem | Klasör |
|---|---|
| Linux | `~/.local/share/kamu-ilan-mcp` |
| macOS | `~/Library/Application Support/kamu-ilan-mcp` |
| Windows | `%LOCALAPPDATA%\kamu-ilan-mcp\kamu-ilan-mcp` |

</details>

## Sorun giderme

| Sorun | Çözüm |
|---|---|
| Kamu İlan uygulamada görünmüyor | Uygulamayı pencereyi kapatarak değil, tamamen çıkarak yeniden açın. Ayar dosyasındaki yolların tam yol olduğunu kontrol edin. |
| Ayar dosyası hata veriyor | Virgül, tırnak ve süslü ayraçları kontrol edin. Windows yollarında `\\` kullanın. |
| Sonuç az veya boş | İlk indirme sürüyor olabilir. "Kamu ilanı kaynaklarının durumunu göster" yazın. |
| Asistan ilanları internetten arıyor | "Kamu İlan ile ara" yazın. |
| Bir kaynak güncellenmiyor | Site geçici olarak kapalı olabilir. Program daha sonra yeniden dener. |

## Geliştiriciler için

<details>
<summary>MCP araçları (14)</summary>

| Araç | Görevi |
|---|---|
| `kamu_get_profile` | Profili ve iş hedeflerini gösterir. |
| `kamu_update_profile` | Profili günceller. |
| `kamu_save_goal` | İş hedefi ekler, değiştirir veya durdurur. |
| `kamu_delete_goal` | İş hedefini siler. |
| `kamu_delete_my_data` | Kullanıcıya ait kayıtları iki aşamalı onayla siler. |
| `kamu_search_jobs` | Açık ilanları arar. |
| `kamu_list_filter_options` | Bir filtrede kullanılabilecek değerleri listeler. |
| `kamu_get_job` | İlanın kadrolarını, şartlarını ve kaynağını getirir. |
| `kamu_save_review` | Şart değerlendirmesini denetleyip kaydeder. |
| `kamu_explain_codes` | Nitelik kodlarını açıklar ve profille karşılaştırır. |
| `kamu_track_job` | İlanı takibe alır veya durumunu değiştirir. |
| `kamu_list_tracked` | Takip listesini ve değişiklikleri gösterir. |
| `kamu_mark_seen` | Gösterilen ilanları görüldü olarak işaretler. |
| `kamu_source_status` | Kaynakların durumunu gösterir. |

Hazır komutlar: `ilk_kurulum`, `gunluk_ozet`.

</details>

Sunucu Python 3.11 veya üzeriyle ve stdio üzerinden çalışır. Kontroller:

```bash
uv sync --frozen
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

Hata ve önerileriniz için [GitHub Issues](https://github.com/menasy/kamu-ilan-mcp/issues) sayfasını kullanın.
