# LG Washer Monitor

Monitor dan kontrol mesin cuci LG ThinQ (diuji di FV1409D3V) lewat **LG ThinQ Connect API resmi**. Program ini mengirim notifikasi ke HP kalau mesin macet, error, atau selesai.

- **Monitor**: GitHub Actions membaca status mesin tiap ±5 menit, lalu menyimpan hasilnya di branch `data`.
- **Dashboard**: GitHub Pages di `https://laucan8.github.io/lg-washer-monitor/`.
- **Kontrol**: tombol di dashboard menjalankan workflow `control` untuk START / STOP / WAKE_UP / POWER_OFF.
- **Notifikasi**: [ntfy](https://ntfy.sh) (app Android/iOS, gratis, tanpa akun). Telegram opsional.

## Aturan notifikasi

| Kondisi | Pemicu | Prioritas |
|---|---|---|
| 🔁 Macet | Tahap aktif dan sisa waktu tidak berubah ≥ `STUCK_MINUTES` (default 20 menit). Ini pola "loop isi air". | High, diulang tiap 30 menit |
| ⚠️ Error | `runState = ERROR` atau ada kode error (IE, PE, OE, FE, UE, dE, tE, LE, PF), dengan penjelasan dalam Bahasa Indonesia | Urgent |
| ⏱️ Terlalu lama | Durasi siklus > total program + 30 menit | High |
| ⏸️ Tertahan | PAUSE / RINSE_HOLD ≥ 30 menit | Default |
| ✅ Selesai | Status berubah menjadi END | Default |
| 📡 Gagal baca | 3 kali berturut-turut gagal membaca API | Default |

## Data yang tersedia dari LG

Untuk model ini, ThinQ Connect hanya membuka data berikut: tahap siklus (`runState`), sisa/total waktu, delay end, status remote control, jumlah siklus, dan kode error. Sensor mentah seperti level air, suhu, dan RPM **tidak** dibuka oleh LG. Karena itu, deteksi macet memakai pola timer dan tahap siklus.

## Setup (sekali)

1. **Secrets** (Settings → Secrets and variables → Actions → *New repository secret*):
   - `THINQ_PAT`: token dari https://connect-pat.lgthinq.com (scope: Device List, Device Status, Device Control)
   - `NTFY_TOPIC`: nama topik ntfy yang unik dan sulit ditebak, contoh `lg-washer-xxxxxxxx`
   - opsional: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
2. **Variables** (opsional): `THINQ_COUNTRY` (default `ID`), `STUCK_MINUTES` (default `20`), `THINQ_DEVICE_ID`.
3. **HP**: install app **ntfy**, lalu *Subscribe* ke topik yang sama dengan `NTFY_TOPIC`.
4. **Actions**: jalankan workflow `test-notify`, lalu `monitor`, untuk mengecek semuanya jalan.
5. **Kontrol dari dashboard**: buat *fine-grained personal access token* GitHub dengan akses hanya ke repo ini dan izin **Actions: Read and write**. Tempel token itu di ⚙ Pengaturan dashboard. Token hanya disimpan di browser.
6. **Di mesin**: START/STOP jarak jauh hanya bisa setelah tombol **Remote Start** di mesin ditekan. Ini aturan keamanan LG.

## Jalankan lokal (polling lebih cepat, misalnya tiap 60 detik)

```bash
export THINQ_PAT=thinqpat_xxx NTFY_TOPIC=lg-washer-xxxx
python3 monitor/monitor.py poll --loop 60
python3 monitor/monitor.py control STOP
```

Script ini hanya memakai library standar Python 3.9+, tanpa dependensi tambahan.

## Batasan

- Jadwal cron GitHub Actions sering tertunda 5–15 menit. Notifikasi macet datang sekitar 20–35 menit setelah mesin berhenti maju. Kalau butuh lebih cepat, jalankan mode lokal `--loop 60`.
- Kalau repo tidak ada aktivitas selama 60 hari, GitHub mematikan cron. Step keepalive di workflow menyalakannya kembali.
- Token LG adalah kunci akses ke akun. Simpan hanya sebagai Secret dan cabut di connect-pat.lgthinq.com kalau bocor.
