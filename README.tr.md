# nightshift

English: [README.md](README.md)

Kodlama ajanları için yerelde çalışan, plan limitlerine saygılı bir **gece vardiyası**. Görevleri kuyruğa alırsın, sen yokken gözetimsiz bir ajan çalışır, döndüğünde deterministik bir sabah özeti okursun. Hiçbir şey makinenden çıkmaz, arka plan işi plan limitlerine saygı duyar ve her değişiklik birebir geri alınabilir.

Claude Duet gibi proaktif arka plan ajanlarından esinlendi. nightshift Anthropic ile bağlantılı değildir ve onların yerine geçmez: **kod projeleri** için küçük, yerel bir araçtır ve o ajanlarda olmayan korumaları kendi dosyalarında sağlar.

Bulut servisi yok, veritabanı yok, sıfır bağımlılık, kendi LLM çağrısı yok (ajan, ayarladığın bir komuttur). Saf Python standart kütüphanesi, Python 3.10+.

## Kurulum

```bash
pip install git+https://github.com/1theneworld1/nightshift
```

## Hızlı başlangıç

```bash
cd projen
nightshift rule add "prisma/schema.prisma dosyasına ASLA dokunma"   # her ajan istemine eklenir
nightshift add "calc.py için birim testleri ekle" --scope "src/**" --scope "tests/**" --daily 03:30
nightshift add "TODO yorumlarını issues.md'ye ayıkla" --scope issues.md --every 6h --max-minutes 20
nightshift list

nightshift run              # zamanı gelenleri bir kez çalıştırır (cron / Görev Zamanlayıcı'ya koy)
nightshift run --watch      # ya da 60 sn'de bir kontrol eder

nightshift brief            # sabah özeti
nightshift show 3           # tek koşu: değişen dosyalar, log, engellenenler
nightshift approve 3        # değişiklikleri koru
nightshift reject 3         # 3 numaralı koşunun yaptığını birebir geri al
```

## Seni nasıl korur

| Koruma | Ne yapar |
| --- | --- |
| **Kota kapısı** | Her işten önce plan kullanımına bakar; 5 saatlik pencere %60'ı ya da haftalık pencere %80'i geçmişse işi erteler (`NIGHTSHIFT_5H_MAX`, `NIGHTSHIFT_7D_MAX` ya da `--ignore-quota`). Kullanım penceresi sıfırlanana kadar yalnızca artar; bu yüzden sıfırlanma zamanı gelecekteyse eski bir okuma bile geçerlidir. Bilinmeyen sayı asla engellemez. |
| **Kapsam** | `--scope` ajanın değiştirebileceği tek yolları, `--deny` dokunamayacağı yolları belirler. `.env*` (`.env.example` hariç), `*.pem`, `*.key` ve ssh anahtarları her zaman yasaktır. Kapsam dışı her değişiklik otomatik geri alınır ve özette "engellendi" diye görünür. |
| **Onay kapısı** | Başarılı değişiklikler çalışma klasöründe kalır ve "onay bekliyor" diye işaretlenir. Tekrarlayan iş, önceki koşusu onaylanmadan ya da reddedilmeden yeniden başlamaz. |
| **Birebir geri alma** | Her koşunun öncesi ve sonrası snapshot'ı vardır. `reject` yalnızca hâlâ koşunun içeriğini taşıyan dosyaları geri alır; sonradan senin yaptığın düzenlemelerin üstüne asla yazmaz (onlar "conflict" diye raporlanır). |
| **Hatalar** | Başarısız ya da zaman aşımına uğrayan koşu otomatik geri alınır ama yarım işi "sonra" snapshot'ında saklanır (`nightshift restore <id>`). `--keep-on-fail` onu incelemen için klasörde bırakır. |
| **Sınırlı** | `--max-minutes` (varsayılan 30) ajanı ve alt işlemlerini öldürür. Aynı anda tek koşucu (kilit dosyası); çöken koşucunun "running" bıraktığı koşu "interrupted" olarak işaretlenir. |
| **Kabuk enjeksiyonu yok** | Ajan komutu argümanlara bölünür ve kabuk olmadan başlatılır; görev metni komut enjekte edemez. |

## Plan limitleri: kota kapısını bağlama

Claude Code, statusline komutuna 5 saatlik ve haftalık kullanımını içeren bir JSON verir (Pro/Max planları). `nightshift statusline` bu sayıları `~/.nightshift/usage.json` dosyasına yazar ve kısa bir satır basar (`Sonnet | ctx 30% | 5h 81%! (resets in 1h29m) | 7d 12%`; `!` arka plan limitini aşan pencereyi işaretler). `~/.claude/settings.json` dosyasına ekle:

```json
{ "statusLine": { "type": "command", "command": "nightshift statusline", "refreshInterval": 30 } }
```

Zaten bir statusline'ın varsa kendi betiğinde önce `nightshift statusline --quiet` çalıştır (yalnızca kaydeder, bir şey basmaz). Kayıtlı sayı yoksa kapı hiçbir zaman engellemez. Sayılar yalnızca bir Claude Code terminal oturumu statusline'ı çizerken yazıldığı için gece son okuma eskidir; sıfırlanma zamanı hâlâ geçerliyse eski okumanın sayılmasının sebebi budur.

## Ajan

Varsayılan ajan headless Claude Code'dur:

```
claude -p --permission-mode acceptEdits {prompt}
```

Dosya düzenleyebilir ama gözetimsiz keyfi kabuk komutu çalıştıramaz. Başka bir aracı `--agent "aracim --task {prompt}"` ya da `NIGHTSHIFT_AGENT` ile kullan (`{prompt}` görev metni, kurallar ve kapsamla değişir; yer tutucu yoksa istem son argüman olarak eklenir). Ajan proje klasöründe, ortamında `NIGHTSHIFT=1` ile başlar.

## Zamanlama

`nightshift run` tek seferliktir: zamanlamayı sen yaparsın, örneğin cron ile 15 dakikada bir:

```
*/15 * * * * cd /proje/yolu && nightshift run >> .nightshift/cron.log 2>&1
```

ya da Görev Zamanlayıcı / launchd, ya da bir terminal veya tmux içinde `nightshift run --watch`. İşlerin kendi takvimi vardır: `--at HH:MM` (bir kez, yerel saat), `--daily HH:MM`, `--every 30m|6h|1d` (ilk koşu hemen), ya da hiçbiri (sıradaki `run`).

## Komutlar

`add`, `list`, `rm`, `run`, `brief`, `show`, `approve`, `reject`, `rule add|list|rm`, `snapshots`, `restore ID [--clean]`, `prune [--keep N]` (onay bekleyen koşunun snapshot'larını asla silmez), `statusline [--quiet]`. Ayrıntı için `nightshift <komut> --help`.

Durum, projenin içindeki `.nightshift/` klasöründe tutulur; kendi `.gitignore` dosyana ekle. Ajan komutunu da sakladığı için yerel durum say: asla commit'leme ve güvenilmeyen bir kaynaktan gelen `.nightshift/` klasöründe `nightshift` çalıştırma.

## Sınırlar ve durum

- Kapsam snapshot'larla aynıdır: `.git` geçmişi, `node_modules`, `build`, `dist`, 10 MB üstü dosyalar ve symlink'ler yok. Commit, push ve proje klasörü dışındaki her şey **geri alınmaz**.
- Yalnızca dosya değişiklikleri geri alınabilir, gönderilmiş mesaj ya da çağrılmış API değil. Varsayılan ajan komutunun kabuk erişimi vermemesinin sebebi budur.
- Linux'ta sahte ajanla test edildi (Python 3.11, 3.12 ve 3.13'te 60 birim ve CLI testi, mutasyonla doğrulanmış korumalar). **Henüz test edilmedi:** gerçek bir `claude -p` koşusu, Windows (süreç ağacını öldüren `taskkill` dahil) ve Python 3.10.

## Geliştirme

```bash
python -m unittest discover -s tests -t .
```

## Lisans

MIT
