# Brand Autopsy — ekip tasarımı (yalnızca tasarım, uygulama yok)

Amaç: `autopilot.produce()` içindeki tek parça akışı, her biri tek sorumluluklu ve JSON şemalı 9 role bölmek. Her rolün çıktısı `videos/<id>/script.json` altında kendi bölümüne yazılır (denetlenebilir kayıt). Hedef değerler `style_targets.json`'dan okunur; rol kodu sabit sayı taşımaz.

Maliyet notu: Gemini fiyatını doğrulamadım, bu yüzden token veriyorum. Ölçülen: 47 sn'lik video bağlantısı ≈ 4,2 bin video tokeni (≈ 90 token/sn) + istem ≈ 0,5 bin + çıktı/düşünme ≈ 1,9 bin ≈ **6–7 bin token / video analizi** (16 referans + 2 kendi video toplam ≈ 125 bin token). Görsel üretim: ≈ 0,0336 $/görsel (doküman özeti, doğrulanmadı), mevcut sınır 3/video. Aşağıdaki "tur" = bir Gemini çağrısı (metin).

## Rol şemaları

### 1. Araştırmacı
- **Girdi:** `{area, used_subjects[], lang}`.
- **Çıktı:** `{subject, wikipedia:{title,verified,extract,url}, facts:[{claim,source_span}], timeline:[{date,event}], numbers:[{value,unit,what}], people:[{name,role,own_article?}], angle_candidates:[str]}` — yalnızca Wikipedia kaynağına dayalı olgular.
- **Referans hedefleri:** ekranda 2–6 sayı → ≥4 doğrulanabilir sayı çıkarmak; kanca için "şaşırtıcı iddia" adayı.
- **Geri çevirme:** konu doğrulanmadı (tam/arama eşleşmesi yok); <4 sayı; <5 tarihli olay; kişiler için makale yok (kişi sahnesi riski işaretlenir).
- **Ek maliyet:** mevcut çağrıların aynısı (`pick_subject` + `subject_fits`), +1 tur (olgu/sayı çıkarma) ≈ 2–3 bin token.

### 2. Senarist
- **Girdi:** Araştırmacı çıktısı + `style_targets` (süre, wpm, kanca türü, bitiş).
- **Çıktı:** `{title_candidates[], hook:{text,type}, scenes:[{narration, beat:"hook|setup|escalation|turn|payoff|loop", numbers_on_screen[], people[]}], ending:{type,text}, word_count}`.
- **Hedefler:** süre 45–55 sn, ~165 wpm → 125–150 kelime; kanca ilk cümlede marka + sayı/iddia; kanca türü dağılımı (iddia %60, soru %25, hikâye %15); bitiş özet+ders, istenirse döngü.
- **Geri çevirme:** kelime sayısı bandı dışında; ilk cümlede marka veya sayı yok; her sayı Araştırmacı listesinde yok (uydurma); başlık-içerik tutarsız (mevcut kapı); anlatım >2 sahne boyunca "beat" tekrarı.
- **Ek maliyet:** mevcut `script.generate` ≈ aynı; +1 onarım turu olasılığı ≈ +3 bin token.

### 3. Yönetmen
- **Girdi:** Senaryo.
- **Çıktı:** `shot_list:[{scene, beats:[{t_start,t_end,shot_type:"b_roll|real_photo|illustration|text_card|number_card|archive", subject_query, motion:"zoom_in|slow_pan|split_screen|pop_in|cut", on_screen_text?}]}]`, her ~2,3 sn'ye bir kayıt, toplam kesim ≥18.
- **Hedefler:** sn/kesim 1,7–2,6; ilk 5 sn'de 2–4 kesim; ilk 2 sn'de görsel değişim; b-roll payı ≥%30, düz arka plan ≤%10, hareketli grafik ≤%14; sayı sahnelerinde büyük metin kartı.
- **Geri çevirme:** ortalama kesim >2,6 sn; ardışık 2 sahne aynı çekim türü; hiç b-roll planlanmamış; sayı sahnesi karta bağlanmamış.
- **Ek maliyet:** +1 tur ≈ 3 bin token (çıktı büyük).

### 4. Görsel sanatçı
- **Girdi:** Yönetmenin çekim listesi + kişi politikası.
- **Çıktı:** `assets:[{beat_id, file, kind, source, credit, synthetic, ai_check, prompt?}]` (mevcut `visuals` yapısıyla uyumlu), eksik kalan çekimler için `fallback:"motion"`.
- **Hedefler:** gerçek görsel zinciri (makale→Wikimedia→Openverse→NASA), sahne başına en fazla 3 Gemini çizimi, hareketli arka plan ≤%10; kişi sahnelerinde yalnızca kişinin makalesi/çizim.
- **Geri çevirme:** Gemini kontrolü reddetti ve yerine konu dışı görsel kaldı; tekrar eden görsel; hareketli arka plan payı >%10; çözünürlük/kırpma kötü.
- **Ek maliyet:** bugünkü maliyetle aynı: görsel başına ≈ 0,034 $ (≤3) + foto kontrolü başına ≈ 1,7 bin token (b-0018'de 10 kontrol = 17 bin token). Daha fazla b-roll için aday havuzunu büyütmek kontrol sayısını artırır; kontrol limiti (`max_checks_per_video`) bütçeyi sınırlar.

### 5. Editör
- **Girdi:** Çekim listesi + görseller + ses.
- **Çıktı:** `final.mp4`, `edit_report:{cuts, sec_per_cut, caption_style, wpm_measured, dur}` (ffprobe + kendi sayacı).
- **Hedefler:** Ken-Burns/pan/zoom her fotoya, altyazı 1–3 kelime + aktif kelime vurgusu (bizde var), ilk saniyede ekran metni, sayı kartları büyük, müzik −18 dB altında.
- **Geri çevirme:** ölçülen kesim sayısı hedef bandın dışında; altyazı taşması; ilk saniyede metin yok.
- **Ek maliyet:** Gemini yok (yerel ffmpeg).

### 6. Ses tasarımcısı
- **Girdi:** Senaryo metni + dakika başına kelime hedefi.
- **Çıktı:** `{voice, rate, voiceover.wav, music_track, sfx_cues:[{t,kind}] , wpm_measured}`.
- **Hedefler:** 150–175 wpm (bizde 105–120: Edge hız artışı + en doğal Türkçe ses karşılaştırması), 15/16 referansta müzik, SFX düşük–orta (kesimde "whoosh", sayıda vurgu).
- **Geri çevirme:** ölçülen wpm bandın dışında; sessizlik >0,8 sn; müzik sesi konuşmayı bastırıyor.
- **Ek maliyet:** Gemini yok (TTS Edge ücretsiz); isteğe bağlı kulaktan kontrol Eleştirmende.

### 7. Başlık/Küçük resim uzmanı
- **Girdi:** Senaryo, kanca, doğrulanmış başlık/konu.
- **Çıktı:** `{title, alt_titles[3], description, tags[], thumbnail:{text(≤4 kelime), frame_time, image?}}`; Shorts'ta küçük resim ana akışta kare seçimi.
- **Hedefler:** başlık = marka + sayı/iddia, ≤55 karakter; içerikle tutarlılık kapısı (mevcut); kanca ile aynı hikâye; ekran kancası ≤4 kelime.
- **Geri çevirme:** başlıkta içerikte olmayan iddia; kanca-başlık uyumsuz; klişe/“şok” abartısı; marka adı yok.
- **Ek maliyet:** mevcut başlık turu + 1 tur ≈ 2 bin token.

### 8. Eleştirmen (QC)
- **Girdi:** `final.mp4` (küçültülmüş), senaryo, `style_targets`, tüm önceki raporlar.
- **Çıktı:** `{verdict:"pass|revise|reject", scores:{hook,pace,visual_variety,sync,captions,audio,accuracy}, measured:{...aynı metrikler}, fixes:[{role,issue,action}]}` — Gemini videoyu izleyip bu çalışmadaki aynı şemayla ölçer, referans bandıyla karşılaştırır.
- **Geri çevirme ölçütleri (ret/revise):** kesim, wpm, b-roll payı veya düz arka plan hedef dışında; kanca ilk 3 sn'de yok; görsel-anlatım uyumsuz (ör. konu dışı foto); sayılar anlatımla çelişiyor; kişi politikası ihlali; senkron kayması >0,3 sn.
- **Döngü:** en fazla 2 revizyon, sonra `reject` (yayınlanmaz, kayıt tutulur).
- **Ek maliyet:** video başına 1–3 geçiş × ≈ 7 bin token = **7–21 bin token**; en büyük yeni kalem.

### 9. Analist
- **Girdi:** Yayın sonrası metrikler (mevcut `scoring`/`harvest`), her videonun `script.json`'u ve QC ölçümleri.
- **Çıktı:** `style_targets` önerisi (hangi ölçüt gerçek tutma ile ilişkili), kanca/başlık şablonu skorları, haftalık rapor.
- **Hedefler:** ölçülen QC metriği ↔ gerçek tutma süresi korelasyonu; referans bandını kanalın kendi verisiyle günceller.
- **Geri çevirme:** n<20 videoyla hedef değiştirme önerisi yok (gürültü).
- **Ek maliyet:** haftada 1 tur ≈ 5–10 bin token → video başına ihmal edilebilir.

## Mevcut `autopilot.py` akışına oturma

Bugün: `tick → pick_subject → script.generate/validate → sahne döngüsü(pick_many) → render → choose_title → save_script`.

Önerilen: `produce()` bir **orkestratör** olur, roller ayrı fonksiyonlar (`yt_growth/team/<rol>.py`), her biri `Deps` ile enjekte edilebilir (testler sahte I/O ile çalışmaya devam eder):

```
Araştırmacı ─► Senarist ─► Yönetmen ─┬─► Görsel sanatçı (sahne/çekim başına paralel)
                                      ├─► Ses tasarımcısı (TTS + müzik + SFX)      } paralel
                                      └─► Başlık/Küçük resim (yalnızca senaryoya bağlı)
                                                   └────────────┬───────────────┘
                                                              Editör ─► Eleştirmen ──pass──► kaydet/yükle(dry-run)
                                                                              └─revise(≤2)─► ilgili role geri döner
Analist: yayın sonrası, asenkron
```

**Paralel çalışabilir:** Görsel sanatçı (sahneler arası bağımsız, ağ-yoğun; mevcut Gemini/Openverse bütçe sayacı kilitle korunmalı), Ses tasarımcısı ve Başlık uzmanı (yalnızca senaryo/yönetmen çıktısına bağlı), ayrıca Eleştirmenin metin tabanlı ön kontrolleri (başlık-içerik, sayı doğrulama) render beklemeden. **Sıralı:** Araştırma→Senaryo→Yönetmen, sonra Editör (tüm varlıklar gerekli), sonra Eleştirmen.

**Yeni kayıt:** `script.json` içinde `team:{role: {input_hash, output, cost_tokens, verdicts}}` ve `revisions:[]`; mevcut `visuals`/`ai_usage` alanları korunur.

**Güvenlik/uyumluluk korunur:** kişi politikası, Gemini fotoğraf kontrolü, sentetik işaret, `containsSyntheticMedia`, günlük görsel/kontrol sınırları, anahtarların yalnızca ortam değişkeninde olması, yükleme varsayılan kapalı (dry-run).

## Toplam ek maliyet (video başı, tahmini)
| Kalem | Token (≈) |
|---|---|
| Araştırmacı +1 tur | 2–3 bin |
| Senarist onarım turu (olasılıklı) | 0–3 bin |
| Yönetmen | 3 bin |
| Başlık/Küçük resim +1 tur | 2 bin |
| Eleştirmen (1–3 geçiş) | 7–21 bin |
| Analist (amortize) | <0,5 bin |
| **Toplam ek** | **≈ 15–32 bin token** (b-0018'in bugünkü 17 bin kontrol tokeninin 1–2 katı) |
| Görsel üretim (değişmez) | ≤3 × 0,0336 $ ≈ 0,10 $ |
Fiyat birimi doğrulanmadığı için dolar karşılığını vermiyorum; onaydan sonra ilk gerçek çalıştırmada `usageMetadata`'dan ölçüp raporlarım.

## Riskler
- Gemini'nin video ölçümü tahmindir; Eleştirmen eşikleri ilk 10 videoyla kalibre edilmeli.
- Referans örneklemi küçük ve Hint-İngilizce ağırlıklı; Türkçe hedefler için 10+ Türkçe referans eklemek gerekir.
- b-roll payı için yeterli gerçek video kaynağı yok (Pexels anahtarı yok, Pixabay kaldırıldı); ≥%30 hedefi için Ken-Burns'lü foto serileri, Wikimedia Commons videoları veya Pexels anahtarı gerekir — bu bir karar noktası.
- Rolleri ayırmak çağrı ve gecikmeyi artırır (video başına tahminen +1–2 dk).
