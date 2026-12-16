# Brand Autopsy — Shorts stil rehberi (v1)

Kaynak: niş anahtar kelimeleriyle YouTube Data API araması → 16 Short / 15 kanal → her biri `gemini-flash-latest` ile bağlantı üzerinden analiz edildi (indirme yok). Rakamlar Gemini'nin ölçümü/tahminidir, kesin değildir; örneklem küçüktür (n=16) ve ağırlıklı olarak Hint-İngilizce iş/girişim kanallarıdır. Türkçe örnek yalnızca 3 kanal (Yükseliş & Çöküş, Gizli Garaj, Emre Özen). Hedef değerler `style_targets.json` içinde.

## Referans seti
| Kanal | Abone | Video | İzlenme | İzl/abone | Hf. yükleme |
|---|---|---|---|---|---|
| Anubhav Decoded | 3,97 B | Jaguar's Suicide (34 sn) | 7,4 M | 1864 | 2,6 |
| Revenue Recipes | 8,3 B | How Amazon DESTROYED Toys R Us (59) | 1,48 M | 177 | 0,6 |
| Shop Humor | 42 B | Harbor Freight's Jack Stand Disaster (49) | 7,5 M | 177 | 0,3 |
| Yükseliş & Çöküş (TR) | 1,1 B | CZN Burak Markasını Neden Kaybetti? (51) | 104 B | 94 | 5,1 |
| Pinkesh Srivastava | 12 B | Why Priyanka Sold Anomaly (55) / Why Celebrity Brands Fail (47) | 1,15 M / 0,5 M | 94 / 41 | 2,9 |
| Reality of Revenue | 217 B | Milk Brand Broke Amul's Backbone (75) | 14,7 M | 68 | 5,5 |
| Emre Özen (TR) | 2,1 B | Nokia Neden Battı? (24) | 116 B | 54 | 1,7 |
| Beyond Salary | 6 B | Hindustan Motors Story (27) | 229 B | 38 | 6,8 |
| Rahi Malik | 2,9 B | Tata's Biggest Marketing Mistake (39) | 65 B | 22 | 6,4 |
| mr.marketar | 38,6 B | Failed After 5 Shark Deals (57) | 378 B | 9,8 | 3,2 |
| Shubham Rajput | 88,7 B | PepsiCo Failed… Uncle Chipps (75) | 528 B | 5,9 | 0,8 |
| Priyanshu Rax | 130 B | How Micromax Went To Zero (43) | 709 B | 5,5 | 1,4 |
| Gizli Garaj (TR) | 122 B | Renault Megane II'nin Arkası Neden Dik Kesildi (25) | 507 B | 4,2 | 4,8 |
| Divyansh Bhardwaj | 184 B | Rise & Fall of Rajdoot (70) | 556 B | 3,0 | 2,7 |
| Harsh Solanki | 285 B | Kellogg's FAILED Badly In India (70) | 409 B | 1,4 | 3,8 |

Seçim notları: kanal orijinal anlatım yapıyor mu diye açıklama + başlıklara bakıldı; API bunu kesin doğrulayamaz. Dışarıda bırakılanlar: Zlippo Kurgu (kendi açıklamasına göre viral videoları yeniden kurguluyor), 100xClips (klip kanalı), PDS Business (2025'ten beri yüklemiyor), Revenue Recipes ve Shop Humor düzenli değil (0,3–0,6/hf) ama izlenme/abone çok yüksek olduğu için tutuldu. Shop Humor ve Reality of Revenue tam "marka çöküşü" değil, komşu nişler.

## Ölçülen ortak kalıp (medyan, p25–p75)
- **Süre** 49 sn (35–67).
- **Kesim** ~21 kesim, ortalama **2,3 sn/kesim** (1,7–2,6); ilk 5 sn'de 3 kesim.
- **Tempo** ~165 kelime/dk (150–174). 16/16 insan sesi, 15/16 arka plan müziği, SFX düşük-orta.
- **Görsel karışım** medyan: %42 stok/b-roll video (13/16 videoda ≥%30), %27 sunucu (talking head), %8 gerçek foto, %8 hareketli grafik/metin kartı. Düz arka plan neredeyse yok. Grafik/chart ≈ 0.
- **Ekranda sayı** 4 adet (2–6); 16/16 videoda marka logosu görünüyor (2–3).
- **Kanca** 10/16 "şaşırtıcı iddia", 4/16 soru, 2/16 hikâye başlangıcı; 9/16 ilk saniyede ekran metni.
- **Altyazı** 8/16'da var; kelime vurgulayan 1/16.
- **Bitiş** 10/16 özet cümlesi, 5/16 CTA, 1/16 döngü.
- Hareket: yaklaşık her 2 sn'de b-roll/zoom değişimi, bölünmüş ekran, yavaş pan, metin pop-in.

## Güçlü yanlar (referanslarda tekrar eden)
Tanıdık marka + şaşırtıcı sayı ile açılış; her 2 sn'de görsel değişim; her anlatım cümlesini destekleyen somut görsel kanıt; hızlı anlatı, ölü hava yok.

## Zayıf yanlar (referanslarda tekrar eden)
Altyazı yok (sessiz izlemede kayıp); CTA/etkileşim çağrısı eksik; bazı videolarda bağlamsız alakasız klip; bölünmüş ekran kalabalığı; çok bilinen vaka, yeni bilgi yok.

## Bizim videolarla fark (b-0017, b-0018) — ayrıntı rapor tablosunda
En büyük boşluklar: **kesim sıklığı** (5 sn/kesim vs 2,3), **konuşma temposu** (105–120 vs 165 wpm), **stok/b-roll yok** (%0 vs %42), **düz/gradyan arka plan ve metin kartı çok** (b-0017 %55, b-0018'de %64 "diğer"), **robotik TTS**. Bizim üstün yanlarımız: kelime vurgulu altyazı, ilk saniyede ekran metni, döngü/cliffhanger bitiş, net rakam çerçevesi.

## Uygulama için hedefler (özet)
1. Ortalama kesim ≤ 2,6 sn; 45–55 sn'lik videoda ≥ 18 kesim.
2. ≥ 150 wpm; en hızlı doğal Edge sesi + hız artışı.
3. Görsel: ≥ %30 b-roll/video-benzeri hareket (kayıtlı gerçek görüntü, Ken-Burns'lü foto seri, ekran kaydı tarzı), düz arka plan ≤ %10.
4. Kanca: ilk cümlede marka + sayı/iddia, ilk 2 sn'de görsel değişim, ilk saniyede ekran metni.
5. Bitiş: tek satır ders; istenirse döngü cümlesi.
6. Sayılar büyük metin olarak 2–6 kez; grafik gerekmiyor.

## Sınırlar
Örneklem küçük ve çoğunlukla Hint-İngilizce; Türkçe referans yalnızca 3 video. Gemini ölçümleri tek çalıştırma, ±; hedefler bir aralık olarak okunmalı. İzlenme verisi tutma süresi değil — bu tutma süresini ölçmez.
