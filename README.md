# Kamu İlan MCP

Kamu iş ilanlarını yapay zekâ asistanınızla konuşarak arayın. Kendinizi bir kez tanıtın; başvurusu açık
ilanları bilgilerinizle karşılaştırsın, size uyanları nedenleriyle göstersin.

- SBB Kamu İlan, Kariyer Kapısı, ÖSYM ve Kamu İK ilanlarını birlikte arar.
- İl, meslek, bölüm, KPSS, yaş ve ehliyet gibi ölçütleri istediğiniz gibi birleştirir, kaydeder.
- ÖSYM nitelik kodlarını açıklar ve bu kodlarla arama yapar.
- Başvurduğunuz ilanları takip eder.

Ücretsizdir ve bilgisayarınızda çalışır. Üyelik gerekmez.

> [!IMPORTANT]
> Resmî bir kamu hizmeti değildir. Başvurmadan önce ilanın resmî metnini okuyun.

## Kurulum

Claude Desktop, Claude Code veya yerel MCP sunucusu destekleyen başka bir masaüstü uygulaması gerekir.
Telefonda ve tarayıcıda çalışmaz.

### Yapay zekâ ile kurulum

Claude Code gibi komut çalıştırabilen bir asistana bu sayfanın bağlantısını verip "Bu projeyi kur" yazın
veya aşağıdaki metni kopyalayıp gönderin.

<details>
<summary><b>Kurulum metnini göster</b></summary>

```text
Görevin, "Kamu İlan MCP" sunucusunu bu bilgisayara kurup kullandığım yapay zekâ uygulamasına
bağlamak. Bu, stdio ile çalışan yerel bir MCP sunucusu.
Depo: https://github.com/menasy/kamu-ilan-mcp

1. İşletim sistemini belirle (Linux, macOS veya Windows).
2. `git` ve `uv` kurulu mu bak. Eksik olanın ne işe yaradığını bir cümleyle anlat, resmî
   kurulum yolunu göster ve kurmadan önce sor.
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
   tut. 15 araç görmelisin. Claude Code için ayrıca `claude mcp list` çıktısına bak.
7. Uygulamayı tamamen kapatıp açmamı ve şunu yazmamı iste: Kamu ilanı kaynaklarının durumunu göster

Kurallar:
- Hata olursa gerçek hata mesajını göster. Tahmin yürütme, dosyalarımı silme, sormadan yönetici
  yetkisi kullanma.
- T.C. kimlik numarası, şifre veya API anahtarı isteme; hiçbiri gerekmiyor.
- Bu bilgisayarda komut çalıştıramıyorsan aynı adımları bana tek tek yaptır.
- Bitince kısaca yaz: nereye kuruldu, hangi dosya değişti, yedek nerede.
```

</details>

### Manuel kurulum

1. İki ücretsiz program kurun:
   - [Git](https://git-scm.com/downloads): projeyi indirir.
   - [uv](https://docs.astral.sh/uv/getting-started/installation/): Python'u ve gerekli paketleri kurup
     programı çalıştırır. Python'u ayrıca kurmanız gerekmez.

2. Projeyi indirin:

   ```bash
   git clone https://github.com/menasy/kamu-ilan-mcp.git
   cd kamu-ilan-mcp
   uv sync --frozen --no-dev
   ```

3. Claude Desktop'ta **Settings → Developer → Edit Config** ile ayar dosyasını açıp şu kaydı ekleyin.
   Dosyadaki diğer ayarları silmeyin.

   ```json
   {
     "mcpServers": {
       "kamu-ilan": {
         "command": "UV_YOLU",
         "args": ["--directory", "PROJE_YOLU", "run", "--frozen", "--no-dev", "kamu-ilan-mcp"]
       }
     }
   }
   ```

   `UV_YOLU` ve `PROJE_YOLU` yerine proje klasöründe şu komutların verdiği yolları yazın:

   | | Linux ve macOS | Windows (PowerShell) |
   |---|---|---|
   | `UV_YOLU` | `command -v uv` | `(Get-Command uv).Source` |
   | `PROJE_YOLU` | `pwd` | `(Get-Location).Path` |

   Windows yollarında her `\` işaretini `\\` olarak yazın.

4. Claude Desktop'tan tamamen çıkıp uygulamayı yeniden açın. Yeni bir sohbete
   "Kamu ilanı kaynaklarının durumunu göster" yazın. Kaynaklar listeleniyorsa kurulum tamamdır.

İlk açılışta ilanların indirilmesi birkaç dakika sürebilir.

<details>
<summary><b>Claude Code için</b></summary>

Ayar dosyasını düzenlemek yerine şu komutu çalıştırın:

```bash
claude mcp add --scope user kamu-ilan -- UV_YOLU --directory PROJE_YOLU run --frozen --no-dev kamu-ilan-mcp
```

</details>

<details>
<summary><b>Güncelleme</b></summary>

Proje klasöründe çalıştırın, sonra uygulamayı yeniden açın:

```bash
git pull --ff-only
uv sync --frozen --no-dev
```

</details>

## Kullanım

Günlük dille yazmanız yeterlidir. İlk kullanımda "Kurulumu yap" yazın: uygulamanız destekliyorsa kısa
bir form açılır, desteklemiyorsa sorular sohbette tek listede gelir; her soru isteğe bağlıdır. Formu
beklemeden kendinizi doğrudan da tanıtabilirsiniz:

> Ön lisans mezunuyum, bölümüm Bilgisayar Programcılığı. KPSS P93 puanım 78, B sınıfı ehliyetim var.
> Ankara'da yaşıyorum ama Eskişehir'de de çalışabilirim. Bu iki ilde bölümüme uygun kamu ilanlarını
> arıyorum.

Böyle yazdığınızda asistan kaydedeceği bilgileri gösterir ve onayınızı ister; formu gönderdiğinizde
bilgiler doğrudan kaydedilir. Sonraki sohbetlerde yeniden yazmanız gerekmez.
Ardından şunları sorabilirsiniz:

| İstediğiniz | Örnek |
|---|---|
| İlan aramak | "Bana uygun hangi ilanlar var?" |
| Şartları öğrenmek | "İlk ilanın şartlarını açıkla, hangilerini sağlıyorum?" |
| Bir seferlik değişiklik | "Bu sefer Konya'ya da bak." |
| Kalıcı değişiklik | "Artık Eskişehir'e bakma." |
| İkinci bir arama eklemek | "Ankara'daki büro personeli ilanlarını da ayrıca takip etmek istiyorum." |
| Başvuruyu kaydetmek | "Bu ilana başvurdum, listeme ekle." |
| Yenilikleri görmek | "Son baktığımdan beri ne değişti?" |

Program kendiliğinden bildirim göndermez; yenilikleri siz sorduğunuzda gösterir.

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
- Kullandığınız yapay zekâ uygulaması sohbeti ve programın cevaplarını görür.
- T.C. kimlik numaranızı ve şifrelerinizi yazmayın; gerekmez.
- Kayıtlarınızı silmek için "Bilgilerimi sil" yazın.

## Geliştirme

Python 3.11 veya üzeri gerekir.

```bash
uv sync --frozen
uv run pytest
uv run ruff check .
uv run mypy src
```

Hata ve öneriler için [GitHub Issues](https://github.com/menasy/kamu-ilan-mcp/issues) sayfasını kullanın.
