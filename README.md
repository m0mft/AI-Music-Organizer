# AI Music Organizer & Identifier

A collection of automated, AI-powered music identification and organization scripts. 
These scripts use various strategies—from basic metadata matching to advanced Audio Fingerprinting and NLP—to parse messy music directories, identify the songs, update their metadata, and sort them.

---

## 🇬🇧 English

### Included Scripts

Each script represents a different architectural approach to identifying music files:

1. **`basic_identifier.py`**: The baseline approach. Uses basic `shazamio` to identify songs and `spotipy` to create/add them to a Spotify playlist. Simple and fast.
2. **`mutagen_essentia_organizer.py`**: Uses `mutagen` for extensive local metadata writing (ID3, FLAC, MP4 tags), `essentia.standard` for advanced audio feature extraction, and `rapidfuzz` for fuzzy text matching against APIs.
3. **`advanced_nlp_acoustid.py`**: A highly advanced approach that integrates `acoustid` & `musicbrainzngs` for audio fingerprinting, alongside `flair` for Natural Language Processing (NLP) to parse tricky filenames.
4. **`proxy_identifier.py`**: Designed for restrictive networks. Routes requests through a Cloudflare Worker proxy (`aiohttp` custom routing) to bypass regional blocks.

### ⚠️ IMPORTANT: API Keys Required

**For security reasons, the API keys have been removed from this public repository.** You **must** provide your own Spotify API keys for the scripts to work. 

1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard/).
2. Create a new App to get your `Client ID` and `Client Secret`.
3. Set your Redirect URI in the dashboard (default is `http://localhost:8888/callback`).
4. Open your chosen script and replace the placeholders:

```python
CONFIG = {
    'music_dir': '/path/to/your/music',
    'spotify_client_id': 'YOUR_SPOTIFY_CLIENT_ID',
    'spotify_client_secret': 'YOUR_SPOTIFY_CLIENT_SECRET',
    # ...
}
```

*For the proxy script, you will also need to configure your own Cloudflare Worker URL and Token.*

### Installation
1. Clone the repository.
2. Install dependencies: `pip install -r requirements.txt` (Note: `essentia` and `flair` may require additional system-level libraries depending on your OS).
3. Update the `CONFIG` dictionary in the script you wish to use.
4. Run the script!

---

## 🇮🇷 فارسی (Persian)

### اسکریپت‌های موجود

این مخزن شامل چندین روش مختلف برای شناسایی و مرتب‌سازی فایل‌های موسیقی است:

۱. **`basic_identifier.py`**: روش پایه. استفاده از `shazamio` برای تشخیص آهنگ و `spotipy` برای ذخیره در پلی‌لیست اسپاتیفای.
۲. **`mutagen_essentia_organizer.py`**: استفاده از `mutagen` برای نوشتن تگ‌های فایل صوتی (ID3 و غیره)، و `essentia` برای استخراج ویژگی‌های صوتی.
۳. **`advanced_nlp_acoustid.py`**: روش بسیار پیشرفته شامل `acoustid` برای انگشت‌نگاری صوتی (Audio Fingerprinting) و مدل‌های هوش مصنوعی `flair` (NLP) برای درک و پردازش نام فایل‌های نامنظم.
۴. **`proxy_identifier.py`**: مناسب برای شبکه‌های محدود شده. عبور دادن ترافیک از یک پروکسی اختصاصی Cloudflare Worker.

### ⚠️ بسیار مهم: کلیدهای API (احراز هویت)

**به دلایل امنیتی، کلیدهای API من از این مخزن عمومی حذف شده‌اند.** برای استفاده از این اسکریپت‌ها، شما **باید** کلیدهای API اسپاتیفای خود را جایگزین کنید.

۱. به [پنل توسعه‌دهندگان اسپاتیفای](https://developer.spotify.com/dashboard/) بروید و یک برنامه جدید بسازید.
۲. مقادیر `Client ID` و `Client Secret` خود را کپی کنید.
۳. در تنظیمات اسپاتیفای، آدرس `Redirect URI` را روی `http://localhost:8888/callback` تنظیم کنید.
۴. اسکریپت مورد نظر خود را باز کرده و کلیدها را جایگزین کنید:

```python
CONFIG = {
    'music_dir': '/path/to/your/music',
    'spotify_client_id': 'YOUR_SPOTIFY_CLIENT_ID',
    'spotify_client_secret': 'YOUR_SPOTIFY_CLIENT_SECRET',
    # ...
}
```
