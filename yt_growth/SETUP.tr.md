# Kurulum (Windows PC, hepsi ücretsiz)

1. **Python 3.10+** ve **ffmpeg**: `winget install Python.Python.3.12` ve `winget install Gyan.FFmpeg`
2. **Ses (TTS)**: Piper indir (github.com/rhasspy/piper), Türkçe model `tr_TR-dfki-medium.onnx`. `channels.json` içinde `tts.bin` ve `tts.model` yollarını ver. Alternatif: `pip install edge-tts` ve `"backend": "edge"` (resmi olmayan ücretsiz servis).
3. **Yazar (LLM)**: Ollama kur (ollama.com), `ollama pull llama3.1`. GPU yoksa Gemini ücretsiz katmanı: `"provider": "gemini"`, `"model": "gemini-flash-latest"`, ortam değişkeni `GEMINI_API_KEY`.
4. **Gerçek görüntü (en önemlisi)**: pexels.com/api ücretsiz anahtar al, `setx PEXELS_API_KEY ...`. Anahtar yoksa sistem hareketli grafik arka planlara düşer; profesyonel görünüm için anahtar şart.
5. **Müzik**: telifsiz (CC0) parçaları bir klasöre koy, `assets.music_dir` olarak ver.
6. **YouTube API**: console.cloud.google.com, ücretsiz proje, "YouTube Data API v3" ve "YouTube Analytics API" aç, OAuth istemcisi (Masaüstü) oluştur, `client_secret.json` indir. **Her kanal için ayrı proje** önerilir (kota ayrı olur).
7. Kanal başına bir kez: `python -m yt_growth auth <kanal-slug>` tarayıcıda o kanalı seç.
8. Deneme: `python -m yt_growth --dir .ytgrowth make <kanal-slug>`. Video `.ytgrowth/<kanal>/videos/` altına çıkar, YÜKLENMEZ. Önce bunları izle.
9. Gerçek yükleme: `python -m yt_growth --dir .ytgrowth autopilot --live --every 180`. Windows Görev Zamanlayıcı ile oturum açılışında başlat.
10. Acil durdurma: `.ytgrowth/PAUSE` adlı boş dosya oluştur.

## Bilmen gerekenler (dürüst liste)
- **Yükleme kodu gerçek YouTube'a karşı denenmedi**; yerel sahte sunucuya karşı test edildi. İlk `--live` çalıştırmayı tek kanalda, tek videoyla yap.
- Benim bilgime göre (doğrulamadım): yeni/denetlenmemiş API projeleriyle yüklenen videolar özel (private) kilitli kalabilir. Google'ın API denetim formunu doldurman gerekebilir. Günlük API kotası da proje başına yaklaşık 6 yüklemeye yeter, bu yüzden proje başına ayrı kota.
- Videolar `private + publishAt` ile zamanlanır, sentetik içerik bildirimi varsayılan açık.
- Atlas Unfolded kanalının kaldırılma sebebini bilmiyorum. Toplu, tekrarlayan, özgün katkısız içerik bu riski artırır. Bu yüzden: her video kaynağa dayanıyor (Wikipedia), uydurma sayı reddediliyor, kredi otomatik ekleniyor, benzer içerik engelleniyor. İlk iki hafta 2 kanalla başla, 7 kanalla değil.
