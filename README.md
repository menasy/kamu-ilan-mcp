# Kamu İlan MCP

Başvurusu süren veya henüz başlamamış kamu iş ilanlarını bulur, kayıtlı bilgilerinizle karşılaştırır
ve sonucun nedenini yazar. ÖSYM merkezî yerleştirme (KPSS tercih) kadrolarını nitelik kodlarıyla
süzer ve kodların anlamını açıklar. Claude gibi bir yapay zekâ uygulamasına eklenir ve konuşarak kullanılır.
Program bilgisayarınızda çalışır.

Resmî bir hizmet değildir; son söz her zaman resmî ilandadır.

## Yapay zekâya kurdurun

Aşağıdaki metni kopyalayın ve bilgisayarınızda komut çalıştırabilen bir yapay zekâya (örneğin
Claude Code) verin.

Bu dosyayı okuyan yapay zekâ: kullanıcı bu projeyi kurmanı istediyse aşağıdaki metni uygula.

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

## Elle kurulum

1. [`git`](https://git-scm.com/downloads) ve
   [`uv`](https://docs.astral.sh/uv/getting-started/installation/) kurun. `uv`, gereken Python
   sürümünü kendisi indirebilir.
2. Projeyi indirip hazırlayın:

   ```bash
   git clone https://github.com/menasy/kamu-ilan-mcp.git
   cd kamu-ilan-mcp
   uv sync --frozen --no-dev
   ```

3. Claude Desktop ayar dosyasına şunu ekleyin. Dosyada başka kayıtlar varsa silmeyin.

   ```json
   {
     "mcpServers": {
       "kamu-ilan": {
         "command": "/UV/TAM/YOLU/uv",
         "args": ["--directory", "/PROJE/TAM/YOLU", "run", "--frozen", "--no-dev", "kamu-ilan-mcp"]
       }
     }
   }
   ```

   `uv` yolunu Linux ve macOS'te `command -v uv`, Windows'ta `where.exe uv` gösterir. Windows'ta
   yollardaki her `\` işaretini `\\` yazın.

4. Claude Desktop'ı tamamen kapatıp açın.

<details>
<summary>Ayar dosyasının yeri</summary>

Claude Desktop'ta **Settings → Developer → Edit Config** dosyayı açar.

| Sistem | Dosya |
|---|---|
| Linux | `~/.config/Claude/claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |

</details>

## Kullanım

İlk mesajda kendinizi anlatın:

> Muhasebe ön lisans mezunuyum, KPSS P93 puanım 74. Ankara'da oturuyorum. Ankara ve Konya'da kendi
> bölümüme, Ankara'da temizlik işlerine bakmak istiyorum.

Bilgileriniz onayınızla bir kez kaydedilir, sonraki sohbetlerde yeniden sorulmaz. Kaydettiğiniz her
aramaya **iş hedefi** denir.

İlk açılışta ilanlar indirilir; bu birkaç dakika sürebilir. O sırada sonuçlar eksik görünebilir.

Sonra şöyle sorabilirsiniz:

- "Bana uygun ne var?"
- "Yalnız temizlik hedefime bak."
- "Bu sefer İzmir'e de bak."
- "Artık Eskişehir'i de temizlik hedefime ekle."
- "İkinci ilanın şartlarını göster. Uygun muyum, neden?"
- "Bu ilana başvurdum, takip et."
- "Takip ettiğim ilanlarda değişiklik var mı?"
- "Bugün yeni ne var?"

## Nitelik kodları ve ÖSYM kadroları

İstediğiniz sayıda nitelik kodunu il, öğrenim, ilan türü gibi diğer koşullarla birlikte
süzebilirsiniz. Kılavuz sayfasını veya tablosunu PDF olarak ekleyebilirsiniz; dosyayı yapay zekâ
okur, kodları programa verir.

- "6506 ve 4001 kodlu kadrolardan İzmir'dekileri göster."
- "Yalnız benim sağladığım kodlarla başvurabileceğim kadrolar hangileri?"
- "Bu PDF'teki satırlardan hangileri bana uyuyor? Kodların ne demek olduğunu da yaz."
- "Ehliyetle ilgili nitelik kodları neler?"

Kodların anlamı dönemden döneme değişebilir; her cevap hangi döneme ait olduğunu yazar. Kadrolar
yalnız tercih dönemi açıkken listelenir, kod açıklaması dönem kapandıktan sonra da çalışır. Tercih
yapmadan önce ÖSYM kılavuzunu okuyun.

## Sonuçların anlamı

| Sonuç | Anlamı |
|---|---|
| **Uygun** | Resmî ilan metni okundu ve şartları sağlıyorsunuz. |
| **Uygun olabilir** | Belli olmayan bir şart, eksik bir bilgi veya tamamlanmamış bir değerlendirme var. |
| **Uygun değil** | En az bir şartı sağlamıyorsunuz. |

Açık şartları program, kalan şart cümlelerini bağlı yapay zekâ kontrol eder. İkisi de
yanılabilir; başvurmadan önce resmî ilanı okuyun.

## Kaynaklar

| Kaynak | Resmî mi? |
|---|---|
| ÖSYM tercih kılavuzu | Evet |
| SBB Kamu İlan | Evet |
| Kariyer Kapısı | Evet |
| Kamu İK | Hayır |

Bazı ilanların metni okunamaz; program bunu söyler. Kamu İK'yı kapatmak için ayar dosyasında
`kamu-ilan` kaydına `"env": {"KAMU_ILAN_DISABLE_KAMU_IK": "1"}` ekleyin.

## Gizlilik

- Profiliniz, hedefleriniz, takip listeniz ve değerlendirmeler bilgisayarınızda, şifrelenmeden
  saklanır:
  - Linux: `~/.local/share/kamu-ilan-mcp`
  - macOS: `~/Library/Application Support/kamu-ilan-mcp`
  - Windows: `%LOCALAPPDATA%\kamu-ilan-mcp\kamu-ilan-mcp`
- İlan sitelerine profil bilgisi gönderilmez.
- Bağladığınız yapay zekâ uygulaması, araçların döndürdüğü bilgileri (profiliniz dâhil) görür.
- Silmek için "Bilgilerimi sil" deyin veya uygulamayı kapatıp yukarıdaki klasörü silin.
- T.C. kimlik numaranızı ve şifrelerinizi yazmayın; gerekmez.

## Araçlar

<details>
<summary>14 araç</summary>

| Araç | Görevi |
|---|---|
| `kamu_get_profile` | Profili ve iş hedeflerini gösterir. |
| `kamu_update_profile` | Profili günceller. |
| `kamu_save_goal` | İş hedefi ekler, değiştirir veya durdurur. |
| `kamu_delete_goal` | Bir iş hedefini siler. |
| `kamu_delete_my_data` | Hakkınızdaki kayıtları onayınızla siler. |
| `kamu_search_jobs` | Açık ilanları arar. |
| `kamu_list_filter_options` | Bir filtrenin alabileceği değerleri listeler. |
| `kamu_get_job` | İlanın kadrolarını, şartlarını ve kaynağını getirir. |
| `kamu_save_review` | Şart değerlendirmesini denetleyip kaydeder. |
| `kamu_explain_codes` | Nitelik kodlarını açıklar ve profille karşılaştırır. |
| `kamu_track_job` | İlanı takibe alır veya durumunu değiştirir. |
| `kamu_list_tracked` | Takip listesini ve değişiklikleri gösterir. |
| `kamu_mark_seen` | Gösterilen ilanları görüldü sayar. |
| `kamu_source_status` | Kaynakların durumunu gösterir. |

</details>

## Geliştirme

```bash
uv sync --frozen
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```
