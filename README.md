# Kamu İlan MCP

Kamu iş ilanlarını yapay zekâ asistanınızla konuşarak arayın. Kendinizi bir kez tanıtın; başvurusu açık
ilanları bilgilerinizle karşılaştırsın, size uyanları nedenleriyle göstersin.

- SBB Kamu İlan, Kariyer Kapısı, ÖSYM ve Kamu İK ilanlarını birlikte arar.
- İl, meslek, bölüm, KPSS, yaş ve ehliyet gibi ölçütleri istediğiniz gibi birleştirir, kaydeder.
- ÖSYM nitelik kodlarını açıklar ve bu kodlarla arama yapar.
- Başvurduğunuz ilanları takip eder.
- Aynı bilgisayarda birden çok kişinin bilgilerini ayrı ayrı saklar.

Ücretsizdir ve bilgisayarınızda çalışır. Üyelik gerekmez.

> [!IMPORTANT]
> Resmî bir kamu hizmeti değildir. Başvurmadan önce ilanın resmî metnini okuyun.

## Kurulum

İki yoldan birini seçin; ikisi de aynı programı kurar.

| Yol | Hangi uygulamalar | Gerekenler |
|---|---|---|
| [Dosyayla](#dosyayla-kurulum) | Claude Desktop | Yok |
| [Komutla](#komutla-kurulum) | Claude Desktop, Claude Code, Codex, Antigravity ve diğerleri | Git ve uv |

İki yolda da yeni sürümler kendiliğinden gelir. Telefonda ve tarayıcıda çalışmaz.

### Dosyayla kurulum

1. [kamu-ilan-mcp.mcpb](https://github.com/menasy/kamu-ilan-mcp/releases/latest/download/kamu-ilan-mcp.mcpb)
   dosyasını indirin.
2. Claude Desktop'ta **Settings → Extensions** sayfasını açın, dosyayı sayfaya sürükleyin ve
   **Install** düğmesine basın.
3. Yeni bir sohbete "Bana uygun kamu ilanı var mı?" yazın.

**Settings** menüsünde **Extensions** yoksa **Desktop app** bölümündeki **Extensions → Manage** yolunu
izleyin.

Program açılırken yeni sürüm olup olmadığına bakar, varsa arka planda indirir ve sonraki açılışta kullanır.
İstemezseniz eklentinin ayarlarından **Otomatik güncelleme** seçeneğini kapatın.

### Komutla kurulum

Önce iki ücretsiz programı kurun: [Git](https://git-scm.com/downloads) ve
[uv](https://docs.astral.sh/uv/getting-started/installation/). uv, Python'u ve gerekli paketleri kendisi
indirir. Sonra uygulamanıza uygun adımı uygulayın.

**Claude Code**

```bash
claude mcp add --scope user kamu-ilan -- uvx --from git+https://github.com/menasy/kamu-ilan-mcp@stable kamu-ilan-mcp
```

**Codex ve ChatGPT masaüstü uygulaması**

```bash
codex mcp add kamu-ilan -- uvx --from git+https://github.com/menasy/kamu-ilan-mcp@stable kamu-ilan-mcp
```

**Claude Desktop, Antigravity ve diğerleri**

Uygulamanın MCP ayar dosyasına şu kaydı ekleyin, sonra uygulamayı tamamen kapatıp açın. Claude
Desktop'ta dosyayı **Settings → Developer → Edit Config** açar. Antigravity'de dosya
`~/.gemini/config/mcp_config.json` yolundadır.

```json
{
  "mcpServers": {
    "kamu-ilan": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/menasy/kamu-ilan-mcp@stable", "kamu-ilan-mcp"]
    }
  }
}
```

Uygulama `uvx` komutunu bulamazsa `command` değerine tam yolunu yazın. Yolu Linux ve macOS'ta
`command -v uvx`, Windows PowerShell'de `(Get-Command uvx).Source` komutu gösterir.

<details>
<summary><b>Kurulumu yapay zekâya yaptırma</b></summary>

Komut çalıştırabilen asistanınıza şu metni gönderin:

```text
"Kamu İlan MCP" sunucusunu bu bilgisayarda kullandığım yapay zekâ uygulamasına ekle.
Belge: https://github.com/menasy/kamu-ilan-mcp

1. Hangi uygulamaya ekleyeceğini bilmiyorsan sor. Claude Desktop ise önce belgedeki "Dosyayla
   kurulum" yolunu öner; onu seçersem adımları anlat ve dur.
2. `git` ve `uv` kurulu mu bak. Eksikse ne işe yaradığını bir cümleyle anlat ve onayımla resmî
   sitesinden kur.
3. Yapacağın değişikliği göster ve bir kez onay al. Sonra sunucuyu ekle:
   ad: kamu-ilan
   komut: uvx (uygulama bulamazsa tam yolu)
   argümanlar: --from git+https://github.com/menasy/kamu-ilan-mcp@stable kamu-ilan-mcp
   Uygulamanın kendi ekleme komutu varsa onu kullan. Ayar dosyasını düzenlemen gerekirse önce
   yedeğini al, yalnız bu kaydı ekle ve dosyanın geçerli JSON kaldığını denetle.
4. Sunucuyu bir kez başlatıp 15 araç geldiğini kontrol et.
5. Uygulamayı yeniden açmamı ve "Bana uygun kamu ilanı var mı?" yazmamı söyle.

T.C. kimlik numarası, şifre veya API anahtarı isteme. Hata olursa gerçek hata mesajını göster.
```

</details>

### İlk açılış

Gerekli dosyalar ve ilanlar indirildiği için birkaç dakika bekleyebilirsiniz.

> [!TIP]
> Claude bir aracı ilk kez kullanırken izin isteyebilir. **Always allow** seçerseniz aynı araç için
> yeniden sormaz.

## Kullanım

Günlük dille yazmanız yeterlidir. İlk kullanımda program sizi tanımak için birkaç kısa soru sorar;
uygulamanız destekliyorsa bunlar form olarak açılır. Hiçbir soru zorunlu değildir, bilgilerinizi sonradan
ekleyip değiştirebilirsiniz.

İsterseniz soruları beklemeden kendinizi tanıtın:

> Ön lisans mezunuyum, bölümüm Bilgisayar Programcılığı. KPSS P93 puanım 78, B sınıfı ehliyetim var.
> Ankara'da yaşıyorum ama Eskişehir'de de çalışabilirim. Bu iki ilde bölümüme uygun kamu ilanlarını
> arıyorum.

Bilgileriniz bir kez kaydedilir, sonraki sohbetlerde yeniden yazmanız gerekmez. Ardından şunları
sorabilirsiniz:

| İstediğiniz | Örnek |
|---|---|
| İlan aramak | "Bana uygun hangi ilanlar var?" |
| Şartları öğrenmek | "İlk ilanın şartlarını açıkla, hangilerini sağlıyorum?" |
| Bir seferlik değişiklik | "Bu sefer Konya'ya da bak." |
| Kalıcı değişiklik | "Artık Eskişehir'e bakma." |
| İkinci bir arama eklemek | "Ankara'daki büro personeli ilanlarını da ayrıca takip etmek istiyorum." |
| Başvuruyu kaydetmek | "Bu ilana başvurdum, listeme ekle." |
| Bilgi eklemek | "Ehliyetime C sınıfını da ekle." |
| Yenilikleri görmek | "Son baktığımdan beri ne değişti?" |

Program kendiliğinden bildirim göndermez; yenilikleri siz sorduğunuzda gösterir.

### İlan listesi

İlanlar tablo olarak gelir. İsterseniz "kart olarak göster" ya da "tek satır halinde yaz" deyin; hep öyle
görmek için "bundan sonra kart olarak göster" yazın.

Bilgilerinize uymayan ilanlar listeye girmez. Profilinizde yazmayan ehliyet, sertifika, deneyim veya dil
puanı da yok sayılır; bunları şart koşan ilanlar gösterilmez. Listenin altında kaç ilanın neden
gösterilmediği yazar, isterseniz onları da açabilirsiniz.

### Birden çok kişi

Aynı bilgisayarı kullanan herkesin profili, aramaları ve takip listesi ayrı tutulur:

> Yusuf için kayıt aç.

> Yusuf'a uygun ilanları göster.

> Yusuf için artık İzmir'e de bak.

Kimin için olduğunu yazmazsanız program kayıtlı kişileri sıralayıp sorar. Tek kişi kayıtlıysa sormaz.
Kişiler arasında şifre yoktur; bilgisayarı kullanan herkes kayıtlı profilleri görebilir.

### Nitelik kodları

ÖSYM, KPSS tercihlerinde kadroların şartlarını dört haneli kodlarla yazar. Kodların anlamını sorabilir,
istediğiniz kadar kodla arama yapabilirsiniz:

> 3249, 6506 ve 7257 ne demek? Hangilerini sağlıyorum?

> 3249 veya 3001 kodlu kadroları göster ama 7300 kodlu olanları çıkar.

Elinizde bir kadro tablosunun PDF'i varsa sohbete ekleyip "Hangi kadrolar bana uyuyor?" diye sorun.
Yukarıdaki kişi için örnek bir değerlendirme:

| Kadro | Kodlar | Sonuç |
|---|---|---|
| Tekniker | 3249, 6506 | Bütün kodlar uyuyor. |
| Büro personeli | 3001, 7257 | Seyahate ve arazide çalışmaya uygun olup olmadığı sorulmalı. |
| Şoför | 3001, 6514 | Uymuyor: D sınıfı ehliyet gerekiyor. |
| Mühendis | 4531 | Uymuyor: mühendislik lisansı gerekiyor. |

Kodlar dönemden döneme değişebilir; cevapta hangi dönemin listesinin kullanıldığı yazar. ÖSYM kadroları
yalnız tercih dönemi açıkken listelenir.

## Sonuçlar

| Sonuç | Anlamı |
|---|---|
| **Uygun** | Resmî ilandaki şartlar değerlendirildi, hepsini sağlıyorsunuz. |
| **Uygun olabilir** | Eksik bilgi veya henüz netleşmemiş bir şart var. |
| **Uygun değil** | En az bir şartı sağlamıyorsunuz. |

Bazı şartları yapay zekâ yorumlar ve yanılabilir. Kamu İK resmî bir kaynak değildir; yalnız oradan gelen
ilanlar cevapta belirtilir.

## Gizlilik

- Bilgileriniz bilgisayarınızda, şifrelenmeden saklanır; ilan sitelerine gönderilmez.
- Yeni sürümler GitHub'dan indirilir; bu sırada kişisel bilgileriniz gönderilmez.
- Kullandığınız yapay zekâ uygulaması sohbeti ve programın cevaplarını görür.
- T.C. kimlik numaranızı ve şifrelerinizi yazmayın; gerekmez.
- Kayıtlarınızı silmek için "Bilgilerimi sil" yazın. Birden çok kişi kayıtlıysa yalnız adını yazdığınız
  kişinin kayıtları silinir.

## Geliştirme

Python 3.11 veya üzeri gerekir.

```bash
git clone https://github.com/menasy/kamu-ilan-mcp.git
cd kamu-ilan-mcp
uv sync --frozen
uv run pytest
uv run ruff check .
uv run mypy src
```

Hata ve öneriler için [GitHub Issues](https://github.com/menasy/kamu-ilan-mcp/issues) sayfasını kullanın.

## Lisans

[MIT](LICENSE)
