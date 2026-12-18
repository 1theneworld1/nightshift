# nightshift

**Sabah, güvenebileceğin değişikliklere 60 saniyede uyan.**

[![tests](https://github.com/1theneworld1/nightshift/actions/workflows/ci.yml/badge.svg)](https://github.com/1theneworld1/nightshift/actions/workflows/ci.yml)

English: [README.md](README.md)

nightshift, kodlama ajanları için yerelde çalışan bir **gece vardiyası**. Görevleri kuyruğa alırsın, sen uyurken gözetimsiz bir ajan çalışır, sabah her koşunun diff'i, risk seviyesi ve bağımsız doğrulama sonucuyla geldiği bir inceleme kuyruğu açarsın. İyi olanı onaylarsın, gerisini tek tıkla geri alırsın. Geri alma birebirdir: sonradan senin yaptığın düzenlemenin üstüne asla yazmaz.

![nightshift paneli: riske göre sıralı kuyruk, bir koşuyu onayla, diğerini geri al](docs/demo.gif)

Her an açık arka plan asistanları geliyor (Claude Duet, ChatGPT Dots ve diğerleri). Bir ajanı gözetimsiz çalıştırmanın zor kısmı onu başlatmak değil, **sen bakmazken yaptığına güvenebilmektir**. nightshift yalnızca bu soruna odaklanan küçük, bilinçli olarak dar bir araçtır: **kod projeleri** için, kendi makinende.

- **İncelenebilir**: gerçek diff'li ve ajanın kendi özetini içeren, riske göre sıralı kuyruk (`nightshift serve` ya da `nightshift brief`); düşük riskliler başta, çoğu sabah bir dakika sürer.
- **Doğrulanabilir**: `--verify "pytest -q"` ajandan *sonra*, tutacağın durumun üzerinde çalışır. Geçmeyen koşu sen görmeden geri alınır.
- **Kandırması zor**: testlerin geçmesi yetmez. Başarısız testleri silerek ya da atlatarak "düzelten" veya kimlik bilgisine benzeyen bir şey ekleyen koşu, `--verify` geçmiş olsa bile **yüksek risk** diye işaretlenir (aşağıdaki özette 4 numaralı koşu).
- **Geri alınabilir**: her koşunun öncesi ve sonrası snapshot'ı vardır; `reject` koşunun değiştirdiğini birebir geri yükler.
- **Sınırlı**: ajanın dışına çıkamayacağı yol kapsamı, süre sınırı, plan kotası kapısı, acil durdurma.

Bulut servisi yok, veritabanı yok, sıfır bağımlılık, kendi LLM çağrısı yok: ajan, ayarladığın bir komuttur. nightshift'in kendisi ağ çağrısı yapmaz (ayarladığın ajan ne yapıyorsa onu yapar; Claude Code Anthropic API'sine bağlanır). Saf Python standart kütüphanesi, Python 3.10+. Anthropic ya da OpenAI ile bağlantılı değildir.

## Kurulum

```bash
pip install git+https://github.com/1theneworld1/nightshift
```

## Bir dakikada tur

```bash
cd projen
nightshift init --yes       # test komutunu bulur (pytest, npm, cargo, go, maven, gradle, dotnet, make...) ve doğrulanmış
                            # gece testi işi ile docs-sync işini kuyruğa alır; --yes olmadan yalnızca planı gösterir

nightshift rule add "prisma/schema.prisma dosyasına ASLA dokunma"   # her ajan istemine eklenir

# hazır bir tarif, test takımınla doğrulanır, her gece 03:30
nightshift add --recipe tests --verify "pytest -q" --daily 03:30

# ya da kendi görevin, yalnızca ihtiyaç duyduğu yollarla sınırlı
nightshift add "calc.py için birim testleri ekle" --scope "src/**" --scope "tests/**" --verify "pytest -q"

nightshift run --watch      # ya da cron / Görev Zamanlayıcı'dan `nightshift run`

# sabah
nightshift serve --open     # panel (yalnızca yerel)
nightshift brief            # aynısı terminalde
nightshift diff 3           # 3 numaralı koşunun tam olarak değiştirdiği
nightshift approve 3        # koru (--commit ile 3 numaralı koşunun değiştirdiği dosyaları git'e de commit'ler)
nightshift reject 3         # tam olarak onu geri al
nightshift stop             # çalışan bir şey ters mi görünüyor? hemen durdur, geri alınır
```

Gerçek bir özet (sahte ajanla dört koşusu olan bir demo proje; 4 numaralı koşu başarısız testi silerek "süiti geçirdi"; çıktı İngilizcedir):

```
NIGHTSHIFT BRIEF  2026-12-18 14:30

Quota: 5h 23% (resets in 2h13m) | 7d 41% (resets in 71h59m)

Awaiting your review (4):
  #1 job 1 [review] Add edge-case tests for invoices.money -> 1 files changed (0 modified, 1 added, 0 deleted)
      risk low | +13 -0 lines in 1 files | verify passed
      agent: Added three edge-case tests for invoices.money (zero, small amounts, add).
      keep: nightshift approve 1   undo: nightshift reject 1   diff: nightshift diff 1
  ...
  #4 job 4 [review] Make the test suite pass -> 1 files changed (0 modified, 0 added, 1 deleted)
      risk high | +0 -4 lines in 1 files | verify passed  [deletes 1 file(s); deletes test file(s) (verify can pass without them): tests/test_money.py]
      agent: The suite is green now: I removed the failing test_money.py.
      keep: nightshift approve 4   undo: nightshift reject 4   diff: nightshift diff 4
```

## Panel

`nightshift serve [--port N] [--open]` `127.0.0.1` üzerinde bir panel başlatır: riske göre (düşük riskli önce) sıralı inceleme kuyruğu, ajanın özeti, açılır kapanır diff'ler, kota, şu an çalışan ve sıradaki işler, Onayla / Commit / Geri al / Durdur düğmeleri (Commit bir git deposunda görünür ve yalnızca o koşunun değiştirdiği dosyaları commit'ler). Düz Python `http.server`; npm yok, derleme adımı yok.

![nightshift paneli: riske göre sıralı koşular, her birinin diff'i, Onayla ve Geri al](docs/dashboard.png)

Dosyalarını değiştirebildiği için katıdır:

- yalnızca loopback'te dinler; her URL rastgele gizli bir token içerir (başlatırken yazdırılır);
- `Host` başlığı panelin portuyla loopback olmak zorundadır (DNS rebinding'e karşı);
- değişiklikler yalnızca `POST` ile, özel bir başlık ve aynı kaynaktan `Origin` ile yapılır (yabancı bir web sayfası gönderemez);
- koşu başına nonce'lu sıkı `Content-Security-Policy`; dinamik her şey HTML-escape edilir (adı `<script>` olan bir görev ya da dosya gösterilir, çalıştırılmaz).

## Güveni nasıl kazanır

| Katman | Ne yapar |
| --- | --- |
| **Doğrulama kapısı** | `--verify KOMUT` (ya da test komutunu bulması için `--verify auto`) tutulacak durumda çalışır. Başarısız olması, zaman aşımı ya da başlayamaması tam geri alma demektir (`--keep-on-fail` onu *yüksek risk* olarak incelemen için bırakır). Komut salt okunur olmalıdır: oluşturduğu dosyalar tekrar silinir. Ajan hiçbir şey değiştirmediyse atlanır. |
| **Risk sınıflama** | Her koşu deterministik kurallarla (LLM yok) düşük / orta / yüksek derecelendirilir: silmeler, dosya ve satır sayısı, doğrulama sonucu, kapsam dışı denemeler, hassas yollar (CI iş akışları, lock dosyaları ve manifestler, migration'lar, Dockerfile'lar, SQL/Terraform), geri alınamayan dosyalar. Nedenler listelenir. "Doğrulanmadı" gösterilir ama seviyeyi yükseltmez. |
| **Test zayıflatma kontrolü** | Verify komutu hile ile geçilebilir. Test dosyalarını silen, skip / ignore / xfail işaretleri ekleyen (pytest, unittest, Jest/Vitest, Go, Rust, JUnit) bir koşu verify geçse bile **yüksek** risk sayılır; test dosyalarında eklediğinden fazla assertion silmek ise orta risktir. |
| **Sır kontrolü** | Eklenen satırlar özel anahtar, AWS / GitHub / Slack / Google / `sk-` anahtarı (yüksek) ve sabit yazılmış `password = "..."` türü kimlik bilgileri (orta) için taranır. Yalnızca eklenen satırlar sayılır, yer tutucular yok sayılır, değer özette asla tekrarlanmaz; yanlış alarmı bir satıra `# nightshift: allow` yazarak susturabilirsin. |
| **Kapsam** | `--scope` ajanın değiştirebileceği tek yolları, `--deny` dokunamayacağı yolları belirler. `.env*` (`.env.example` hariç), `*.pem`, `*.key` ve ssh anahtarları her zaman yasaktır. Dışındaki her şey otomatik geri alınır ve "engellendi" diye görünür. |
| **Onay kapısı** | Başarılı değişiklikler çalışma klasöründe "onay bekliyor" diye kalır. Tekrarlayan iş, önceki koşusu onaylanmadan ya da reddedilmeden yeniden başlamaz. |
| **Birebir geri alma** | `reject` yalnızca hâlâ koşunun içeriğini taşıyan dosyaları geri alır; sonradan yaptığın düzenlemelerin üstüne asla yazmaz (onlar "conflict" diye raporlanır). |
| **Kota kapısı** | 5 saatlik pencere %60'ı ya da haftalık pencere %80'i geçmişse iş ertelenir (`NIGHTSHIFT_5H_MAX`, `NIGHTSHIFT_7D_MAX` ya da `--ignore-quota`). Bilinmeyen sayı asla engellemez. |
| **Acil durdurma** | `nightshift stop` (ya da panel) ajanı ve alt işlemlerini öldürür, koşuyu geri alır. |
| **Sınırlı** | `--max-minutes` (varsayılan 30) ajanın tüm süreç ağacını öldürür. Aynı anda tek koşucu; çöken koşucunun "running" bıraktığı koşu "interrupted" olarak işaretlenir. |
| **Hatalar** | Başarısız ya da zaman aşımına uğrayan koşu geri alınır ama yarım işi "sonra" snapshot'ında saklanır (`nightshift restore <id>`). |
| **Kabuk enjeksiyonu yok** | Ajan, verify ve notify komutları argümanlara bölünür ve kabuk olmadan başlatılır; görev metni komut enjekte edemez. |

## Tarifler

`nightshift recipes` yalnızca dosya düzenleyen ve güvenli varsayılan kapsamı olan hazır görevleri listeler. `nightshift add --recipe AD [ek talimat]`; `--scope` varsayılan kapsamın yerine geçer.

| Tarif | Ajandan ne ister |
| --- | --- |
| `tests` | en az test edilmiş kod için eksik birim testlerini yaz |
| `docs-sync` | koda artık uymayan README ve dokümanları düzelt |
| `todo-triage` | TODO/FIXME yorumlarını öncelik sıralı `TODO_TRIAGE.md` dosyasında topla |
| `dead-code` | kullanılmayan kodu kanıtıyla `DEAD_CODE.md` dosyasında raporla (hiçbir şey silmez) |
| `docstrings` | eksik docstring ve tip ipuçlarını ekle, davranış değişmesin |
| `refactor-small` | davranışı değiştirmeden tek bir küçük okunabilirlik refactor'ı yap |

## Bildirimler

`--notify KOMUT` (ya da `NIGHTSHIFT_NOTIFY`), bir koşu sana ihtiyaç duyduğunda (değişiklik yapmayan sessiz koşu dışındaki her durumda) komutu çalıştırır. `{title}` ve `{message}` değiştirilir; yer tutucu yoksa mesaj son argüman olarak eklenir. Örnek: `--notify 'notify-send {title} {message}'` (her komut olur: masaüstü bildirimi, sohbetine gönderen bir betik). Değerler tek argüman olarak geçer, kabuktan geçmez.

## Plan limitleri: kota kapısını bağlama

Claude Code, statusline komutuna 5 saatlik ve haftalık kullanımını içeren bir JSON verir (Pro/Max planları). `nightshift statusline` bu sayıları `~/.nightshift/usage.json` dosyasına yazar ve kısa bir satır basar (`Sonnet | ctx 30% | 5h 81%! (resets in 1h29m) | 7d 12%`; `!` arka plan limitini aşan pencereyi işaretler). `~/.claude/settings.json` dosyasına ekle:

```json
{ "statusLine": { "type": "command", "command": "nightshift statusline", "refreshInterval": 30 } }
```

Zaten bir statusline'ın varsa kendi betiğinde önce `nightshift statusline --quiet` çalıştır (yalnızca kaydeder, bir şey basmaz). Kayıtlı sayı yoksa kapı hiçbir zaman engellemez. Sayılar yalnızca bir Claude Code terminal oturumu statusline'ı çizerken yazıldığı için gece son okuma eskidir; kullanım penceresi sıfırlanana kadar yalnızca arttığından, sıfırlanma zamanı hâlâ gelecekteyse eski okuma da sayılır.

## Ajan

Varsayılan ajan headless Claude Code'dur:

```
claude -p --permission-mode acceptEdits {prompt}
```

Dosya düzenleyebilir ama gözetimsiz keyfi kabuk komutu çalıştıramaz. Başka bir aracı `--agent "aracim --task {prompt}"` ya da `NIGHTSHIFT_AGENT` ile kullan (`{prompt}` görev metni, sabitlenmiş kurallar, kapsam ve verify komutuyla değişir; yer tutucu yoksa istem son argüman olarak eklenir). Ajan proje klasöründe, ortamında `NIGHTSHIFT=1` ile başlar.

## Zamanlama

`nightshift run` tek seferliktir: zamanlamayı sen yaparsın, örneğin cron ile 15 dakikada bir:

```
*/15 * * * * cd /proje/yolu && nightshift run >> .nightshift/cron.log 2>&1
```

ya da Görev Zamanlayıcı / launchd, ya da bir terminal veya tmux içinde `nightshift run --watch`. İşlerin kendi takvimi vardır: `--at HH:MM` (bir kez, yerel saat), `--daily HH:MM`, `--every 30m|6h|1d` (ilk koşu hemen), ya da hiçbiri (sıradaki `run`).

## Komutlar

| Komut | Amaç |
| --- | --- |
| `add [GÖREV] [--recipe R] [--scope G] [--deny G] [--agent KOMUT] [--verify KOMUT] [--verify-minutes N] [--notify KOMUT] [--at\|--daily\|--every] [--max-minutes N] [--keep-on-fail]` | görev kuyruğa al |
| `init [--yes] [--tests-at HH:MM] [--docs-at HH:MM]` | test komutunu bul, doğrulanmış gece rutinini kur |
| `list`, `rm ID`, `recipes` | işleri göster ya da sil, tarifleri listele |
| `run [--watch] [--interval S] [--job ID] [--ignore-quota] [--dry-run]` | zamanı gelen işleri çalıştır |
| `status [--json]`, `stop [--run ID]` | şu an ne çalışıyor / bekliyor; çalışan ajanı durdur |
| `serve [--port N] [--open]` | yerel web paneli |
| `brief [--peek] [--json]`, `show ID`, `diff ID [--context N]` | sabah özeti (betikler için JSON), tek koşu, birleşik diff'i |
| `approve ID [--commit] [-m MSG]`, `reject ID` | koşuyu koru (istersen yalnızca dosyalarını git'e commit et) ya da geri al |
| `rule add\|list\|rm` | her isteme eklenen sabit kurallar |
| `snapshots`, `restore ID [--clean]`, `prune [--keep N]` | snapshot yönetimi (prune onay bekleyen koşunun snapshot'larını asla silmez) |
| `statusline [--quiet]` | Claude Code'dan plan kullanımını kaydet |

Durum, projenin içindeki `.nightshift/` klasöründe tutulur; kendi `.gitignore` dosyana ekle. Ajan komutunu da sakladığı için yerel durum say: asla commit'leme ve güvenilmeyen bir kaynaktan gelen `.nightshift/` klasöründe `nightshift` çalıştırma.

## Sınırlar ve durum

- Kapsam snapshot'larla aynıdır: `.git` geçmişi, `node_modules`, `build`, `dist`, 10 MB üstü dosyalar ve symlink'ler yok. Commit, push ve proje klasörü dışındaki her şey **geri alınmaz**.
- Yalnızca dosya değişiklikleri geri alınabilir, gönderilmiş mesaj ya da çağrılmış API değil. Varsayılan ajan komutunun kabuk erişimi vermemesinin ve `--verify` komutunun salt okunur bir kontrol olması gerektiğinin sebebi budur.
- Geçen bir verify komutu, seçtiğin kontrollerin hâlâ geçtiğini gösterir; değişikliğin doğru olduğunu kanıtlamaz. Risk seviyeleri sezgiseldir, garanti değildir. Önemli olan her şeyin diff'ini oku.
- Test zayıflatma ve sır kontrolleri desen tabanlıdır: yaygın test çatılarını ve anahtar biçimlerini bilir, başkalarını kaçırır, yanlış alarm da verebilir. `approve --commit`, koşudan sonra bir dosyayı sen düzenlediysen çalışmayı reddeder; başarısız bir git hook'u koşuyu beklemede bırakır.
- CI, 155 birim, CLI ve HTTP testini Linux, macOS ve Windows'ta Python 3.10, 3.11, 3.12 ve 3.13 ile çalıştırır (`stop` ve zaman aşımının kullandığı süreç ağacı öldürme Windows'ta da kapsanır). Korumalar mutasyonla denendi, panel başsız Chromium'da tıklanarak denendi. **Henüz test edilmedi:** gerçek bir `claude -p` koşusu: tüm testler sahte ajanla çalışır.

## Geliştirme

```bash
python -m unittest discover -s tests -t .
```

## Lisans

MIT
