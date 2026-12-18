# agent-anchor

English: [README.md](README.md)

Kodlama ajanları (Claude Code vb.) için deterministik, ücretsiz ve yerel bir yardımcı: **snapshot / geri alma**, **kalıcı kurallar**, **uzun çıktıyı kırpma**. LLM çağrısı yapmaz, bulut servisi gerektirmez, Python standart kütüphanesi dışında bağımlılığı yoktur.

## Neyi çözer, neyi çözmez

- **Çözer:** Ajan bir Bash komutuyla (`rm`, `git reset --hard`, `sed -i`, `>` yönlendirme vb.) dosyaları bozarsa, komuttan hemen önce otomatik snapshot alınır ve `anchor restore` ile geri dönülür. Claude Code'un `/rewind` özelliği resmi dokümanına göre Bash ile yapılan değişiklikleri geri almaz; bu boşluğu hedefler.
- **Çözer:** Kurallarınız (`anchor rule add`) bir dosyada tutulur; `anchor brief` ile compaction sonrası aynen yeniden yapıştırabilirsiniz.
- **Çözer:** `anchor run -- <komut>` tam çıktıyı bir log dosyasına yazar, ekrana yalnızca baş, son ve hata satırlarını basar.
- **Çözmez:** Token maliyetini ölçmez veya garanti etmez. Gösterilen çıktının boyutunu azaltır; modelin gördüğü toplam bağlam için bir garanti değildir.
- **Çözmez:** Dış etkileri (e-posta, ödeme, uzak API çağrıları, `git push`) geri almaz. Bunları yalnızca snapshot dışında kalan yan etki olarak bilin.
- **Çözmez:** Edit/Write ile yapılan değişiklikler için Claude Code'un kendi checkpoint'i zaten var; bu araç ayrıca Bash'i kapsar.
- **Sınır:** Snapshot, proje klasöründeki dosyaları tarar. `node_modules`, `.git`, `dist`, `build`, `.venv` atlanır; 10 MB üstü dosyalar kaydedilmez.
- **Performans (ölçüm, 5000 dosya / ~100 MB, bu makine):** Soğuk snapshot ~4,9 sn, değişiklik olmayan sıcak snapshot ~0,36 sn. Hash önbelleği `.anchor/hashes.json` boyut ve değişiklik zamanına (mtime) bakar. Sınır: içerik değişip boyut ve mtime aynı kalırsa (bilerek mtime korunursa) eski hash kullanılır.
- **Sınır:** `restore` var olan dosyaları snapshot içeriğine döndürür, snapshot'tan sonra eklenen dosyaları **silmez**; onları raporlar.

## Kurulum

Python 3.10, 3.11, 3.12 ve 3.14 ile (Windows) 51/51 test geçti.

```
python -m agent_anchor --help
```

Kurulu bir komut için: `pip install -e .` (proje klasöründe) sonra `anchor --help`.

## Kullanım

```
anchor init                      # .anchor klasörünü oluştur
anchor snapshot -m "baslangic"   # anlık kopya al
anchor status                    # snapshot'tan bu yana değişenler
anchor snapshots                 # snapshot listesi
anchor prune --keep 50          # eski snapshot'lari sil, kullanilmayan blob'lari temizle
anchor restore <id> --dry-run    # sadece neyin değişeceğini göster, hiçbir şey yazma
anchor restore <id> [--clean]    # geri dön (önce otomatik yedek alır; --clean eklenen çöp dosyaları da siler)
anchor rule add "config.json'a dokunma"
anchor rule list
anchor rule rm 1
anchor brief                     # compaction sonrası yapıştırılacak özet
anchor run -- npm test           # uzun çıktıyı kırp, tam logu sakla
anchor wrap [--auto-rollback] [--clean] -- npm test   # komutu korumalı çalıştır, hata olursa geri al
anchor claude install            # Claude Code için otomatik snapshot kancası
anchor claude uninstall          # yalnızca bu aracın kancasını kaldırır
anchor codex install             # OpenAI Codex CLI için otomatik snapshot kancası
anchor codex uninstall           # OpenAI Codex CLI kancasını kaldırır

> **Uyarı:** `restore --clean`, snapshot'tan sonra oluşturulmuş TÜM yeni dosyaları siler (senin yeni yazdığın dosyalar dahil). Önce `--dry-run` ile kontrol et. Silinenler de güvenlik yedeğinden geri alınabilir, ama yine de dikkatli kullan.

**Codex notu:** Codex, proje içi `.codex/hooks.json` dosyasını yalnızca projeyi "trusted" olarak işaretlediğinde çalıştırır (Codex bunu ilk açılışta sorar). `anchor codex install` sonrası Codex'te projeyi onaylamayı unutma; aksi halde kanca sessizce çalışmaz.
```

`--root <klasor>` ile proje klasörünü elle seçebilirsiniz; belirtilmezse mevcut klasörden yukarı doğru `.anchor` klasörü aranır.

## Claude Code kancası

`anchor claude install` proje içindeki `.claude/settings.json` dosyasına bir `PreToolUse` kancası ekler (matcher: `Bash|PowerShell`). Kanca yalnızca yıkıcı görünen komutlarda snapshot alır, komutu engellemez. Mevcut ayarlarınız ve diğer kancalarınız korunur; ayar dosyası geçersiz JSON ise hiçbir şeye dokunulmaz. `anchor claude uninstall` yalnızca bu aracın eklediği kancayı siler.

Kanca, kurulum sırasındaki Python yorumlayıcısının tam yolunu kullanır. Python'u taşırsanız `anchor claude install` komutunu yeniden çalıştırın.

## Bilinen sınırlar

- **OpenCode desteklenmiyor.** Denenen eklenti yüklenmiş görünüyor ama kanca tetiklenmedi. Bu yüzden OpenCode için kurulum komutu yok.
- **Claude Code ve Codex kancaları sentetik testlerle doğrulandı.** Gerçek bir oturumda canlı test henüz yapılmadı.
- **Codex** kancası, projenin Codex'te "trusted" olarak işaretlenmesini gerektirir.

## Geliştirme

```
python -m unittest discover -s tests -t .
```

## Lisans

MIT.
- **Sınır:** `prune` yalnızca snapshot ve blob'ları siler; proje dosyalarına dokunmaz.

## Kota ve baglam koruyucu (`anchor budget`)

Claude planinin daha uzun yetmesini saglar. Limiti arttirmaz ve asmaz; sadece israfi keser.

```bash
anchor budget install     # .claude/settings.json icine hook + statusline ekler (--no-statusline: kendi statusline'in kalsin)
anchor budget status      # son ctx / 5 saat / haftalik oranlar + bu projenin son oturumu
anchor budget report      # oturum basina token, cache orani, tekrar okunan dosyalar
anchor budget uninstall
```

- **Read guard:** bu oturumda zaten okunmus ve degismemis dosyanin tekrar okunmasini engeller. `/clear` ve `/compact` sonrasi sifirlanir. Ajan ayni okumayi hemen tekrar isterse izin verilir, yani takilmaz.
- **Prompt guard:** baglam buyuyunce (120k/200k token veya %60/%80) ya da 5 saatlik/haftalik limit %75/%90'i gecince Claude'a tasarruflu olmasini ve `/compact` ya da yeni oturum onermesini soyler.
- **Statusline:** `ctx`, `5h`, `7d`, cache orani ve maliyeti gosterir. Kota oranlari sadece Pro/Max aboneliginde gelir.
- **Session start:** yeni oturumda sabitlenmis `anchor rule` kurallari tekrar yuklenir.
- **Bash guard:** gurultulu build/test/kurulum komutlari (pytest, npm test/build, cargo, make, pip install ...) ilk seferde `anchor run --` ile calistirilmasi icin Claude'a bildirilir: baglama kisa cikti girer, tam log diskte kalir. Ayni komut tekrarlanirsa izin verilir; `ANCHOR_NO_TRIM=1` kapatir.
- **Buyuk dosya korumasi:** 150 KB ustu dosyanin tamamini okumak bir kez engellenir, Grep veya offset/limit onerilir.
- **Handoff (`.anchor/handoff.md`):** `/compact` aninda ve baglam kritik olunca yazilir (son istekler, son cevap, branch ve degisen dosyalar, kurallar). Yeni oturum 12 saat icindeyse tek satirlik isaret alir; "continue from .anchor/handoff.md" demen yeter.

### Telefon + PC (tasinabilir kurulum)

Hook'lar Claude Code'un calistigi her yerde calisir: PC'n (terminal/masaustu) **ve web/telefon uygulamasindaki Claude Code**. Telefondaki duz claude.ai sohbetinde hook yoktur; orada sadece aliskanlik: konu basina yeni sohbet, buyuk dosya/log yapistirma, basit isler icin kucuk model.

```bash
pip install git+https://github.com/<sen>/agent-anchor      # `anchor` komutunu PATH'e koyar
anchor budget install --global      # PC'deki tum projeler (~/.claude/settings.json)
anchor budget install --portable    # tek repo: .claude/settings.json'u commit et, mutlak yol yok
```

- **PC:** bir kez `--global`.
- **Web/telefon Claude Code:** `--portable` ayarini repoya commit et, ortamin kurulum betigine `pip install git+...` satirini ekle. `anchor` yoksa hook'lar zararsizca basarisiz olur.
- Kota sayilari (`5h`, `7d`) statusline'dan gelir; o sadece terminal uygulamasinda var. Bulut oturumlarinda read/bash/buyuk dosya korumalari yine calisir.

- **Tasarruf sayaci:** `anchor budget stats [--days N]` her korumanin tahmini token tasarrufunu gosterir (engellenen tekrar okuma, kacinilan buyuk dosya, kirpilan cikti). Ajan engeli asarsa dusulur. Tahminler ~4 karakter = 1 token esasina dayanir.

## Gece vardiyasi (`anchor shift`)

Yerelde calisan, hesap verebilir bir arka plan ajani. Gorev kuyruga alirsin, sen yokken gozetimsiz bir ajan calisir, donunce deterministik bir ozet okursun. Claude Duet gibi proaktif ajanlardan esinlenildi; ama her sey kendi makinende kalir, plan limitlerine saygi duyar ve geri alinabilir. anchor kendisi LLM cagirmaz: ajan sadece bir komuttur (varsayilan: headless Claude Code).

```bash
anchor shift add "calc.py icin birim testleri ekle" --scope "src/**" --scope "tests/**" --daily 03:30
anchor shift add "TODO'lari issues.md'ye ayikla" --scope issues.md --every 6h --max-minutes 20
anchor shift list
anchor shift run                 # zamani gelenleri bir kez calistirir (cron / Gorev Zamanlayici'ya koy) ya da:
anchor shift run --watch         # 60 sn'de bir kontrol eder
anchor shift brief               # sabah ozeti: kota, onay bekleyen kosular, hatalar, siradaki isler
anchor shift show 3              # tek kosu: degisen dosyalar, log, engellenen degisiklikler
anchor shift approve 3           # degisiklikleri koru
anchor shift reject 3            # 3 numarali kosunun yaptigini birebir geri al
```

- **Kota farkindaligi:** her isten once `anchor budget`'in kaydettigi sayilara bakar; 5 saatlik pencere %60'i ya da haftalik pencere %80'i gecmisse isi erteler (`ANCHOR_SHIFT_5H_MAX`, `ANCHOR_SHIFT_7D_MAX` ya da `--ignore-quota`). Kullanim penceresi sifirlanana kadar sadece artar; bu yuzden eski bir okuma bile sifirlanma zamani gelecekteyse gecerlidir. Bilinmeyen sayi asla engellemez.
- **Kapsamli:** `--scope` ajanin degistirebilecegi tek yollari, `--deny` dokunamayacagi yollari belirler. `.env*`, `*.pem`, `*.key` ve ssh anahtarlari her zaman yasaktir. Kapsam disi her degisiklik otomatik geri alinir ve ozette "engellendi" diye gorunur. Sabitlenmis `anchor rule` kurallari ve kapsam ajanin istemine eklenir.
- **Onay bekler:** basarili degisiklikler calisma klasorunde kalir ve "onay bekliyor" diye isaretlenir. Tekrarlayan is, onceki kosusu onaylanmadan ya da reddedilmeden yeniden baslamaz.
- **Guvenli geri alma:** her kosunun oncesi ve sonrasi snapshot'i vardir. Basarisiz ya da zaman asimina ugrayan kosu otomatik geri alinir ama yarim isi "sonra" snapshot'inda saklanir (`anchor restore <id>`). `reject` yalnizca hala kosunun icerigini tasiyan dosyalari geri alir; sonradan senin yaptigin duzenlemelerin ustune asla yazmaz (onlar "conflict" diye raporlanir).
- **Sinirli:** `--max-minutes` (varsayilan 30) ajani ve alt islemlerini oldurur. Ayni anda tek kosucu (kilit dosyasi); coken kosucunun "running" biraktigi kosu "interrupted" olarak isaretlenir.
- **Oturum ipucu:** onay bekleyen kosu varsa yeni Claude Code oturumu tek satirlik hatirlatma alir (`anchor budget install` gerekir).
- **Ajan komutu:** `--agent "aracim --task {prompt}"` ya da `ANCHOR_SHIFT_AGENT`; `{prompt}` gorevle degisir (komut kabuk olmadan bolunur, gorev metni komut enjekte edemez). Varsayilan: `claude -p --permission-mode acceptEdits {prompt}`; Claude Code'un dosya duzenlemesine izin verir, gozetimsiz keyfi kabuk komutuna vermez.

Notlar: `anchor prune` hala onay bekleyen kosularin snapshot'larini her zaman korur. `.anchor/shift/shift.json` ajan komutunu saklar; `.anchor/` yerel durumdur, guvenilmeyen bir kaynaktan gelen `.anchor/` klasorunu asla commit'leme / calistirma.

Sinirlar: kapsam snapshot'larla aynidir (`.git` gecmisi, `node_modules`, `build`, `dist`, 10 MB ustu dosyalar ve symlink'ler yok); commit, push ya da proje disindaki seyler geri alinmaz. Yalnizca dosya degisiklikleri geri alinabilir, gonderilmis mesaj ya da cagrilmis API degil; varsayilan ajan komutunun kabuk erisimi vermemesinin sebebi budur. Linux'ta sahte ajanla (birim ve CLI testleri) test edildi; gercek `claude -p` kosusu ve Windows'ta surec agaci sonlandirma (`taskkill`) henuz test edilmedi.
