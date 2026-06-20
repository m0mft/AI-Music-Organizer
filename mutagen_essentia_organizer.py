import os
import json
import logging
import sys
import subprocess
from pathlib import Path
from tqdm import tqdm
import spotipy
from spotipy.oauth2 import SpotifyOAuth
from shazamio import Shazam
import asyncio
import aiohttp
from concurrent.futures import ThreadPoolExecutor
from rapidfuzz import fuzz as rapidfuzz
import shutil
from datetime import datetime
import essentia.standard as es
import re
from mutagen.flac import FLAC
from mutagen.mp3 import EasyMP3
from mutagen.mp4 import MP4
from mutagen.oggvorbis import OggVorbis

# ==============================================================================
# --- CONFIGURATION ---
# ==============================================================================
CONFIG = {
    'music_dir': '/Users/m0mft/Desktop/test',
    'organized_dir': '/Users/m0mft/Desktop/test/Organized Music',
    'failed_dir': '/Users/m0mft/Desktop/test/Failed To Identify',
    'duplicates_dir': '/Users/m0mft/Desktop/test/Duplicates',
    'spotify_client_id': 'YOUR_SPOTIFY_CLIENT_ID',
    'spotify_client_secret': 'YOUR_SPOTIFY_CLIENT_SECRET',
    'redirect_uri': 'http://localhost:8888/callback',
    'scope': 'playlist-modify-public playlist-read-private user-read-private',
    'gemini_api_key': 'AIzaSyCrvGDHhoc3oc3VpgGRBnPYpL3-JVsUOzs', # IMPORTANT: Get this from Google AI Studio
    'cache_path': '.spotify_cache',
    'identification_cache': 'identification_cache.json',
    'log_file': 'music_organizer_a.log',
    'summary_report_file': 'summary_report_a.txt',
    'detailed_report_file': 'detailed_report_a.html',
    'dry_run': False,
    'supported_formats': ('.mp3', '.wav', '.flac', '.m4a', '.ogg'),
    'similarity_threshold': 75,
    'temp_dir': '/Users/m0mft/Desktop/test_temp',
    'max_retries': 2,
    'gemini_batch_size': 50 # Process 50 files per Gemini API call
}

# ==============================================================================
# --- SETUP AND LOGGING ---
# ==============================================================================
logging.basicConfig(filename=CONFIG['log_file'], level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', filemode='w')
console = logging.StreamHandler(sys.stdout)
console.setLevel(logging.INFO)
logging.getLogger('').addHandler(console)
executor = ThreadPoolExecutor(max_workers=os.cpu_count())

# ==============================================================================
# --- HELPER & API FUNCTIONS ---
# ==============================================================================

def get_local_metadata(file_path):
    """Tier 1: Reads embedded artist and title tags from a music file."""
    try:
        ext = file_path.suffix.lower()
        if ext == '.mp3': audio = EasyMP3(str(file_path))
        elif ext == '.flac': audio = FLAC(str(file_path))
        elif ext == '.m4a': audio = MP4(str(file_path))
        elif ext == '.ogg': audio = OggVorbis(str(file_path))
        else: return None, None
        artist = audio.get('artist', [None])[0]
        title = audio.get('title', [None])[0]
        if artist and title and "various artists" not in artist.lower() and "track" not in title.lower():
            return artist, title
    except Exception as e:
        logging.error(f"Could not read metadata for {file_path.name}: {e}")
    return None, None

async def identify_song_shazam(file_path):
    """Tier 2: Identifies a song using Shazam."""
    shazam = Shazam()
    try:
        out = await shazam.recognize(str(file_path))
        if out and 'track' in out:
            return out['track']['title'], out['track']['subtitle']
    except Exception as e:
        logging.error(f"Shazam error for {file_path.name}: {e}")
    return None, None

def extract_audio_features(file_path):
    """Uses Essentia to extract key, tempo, and duration from an audio file."""
    try:
        loader = es.MonoLoader(filename=str(file_path), sampleRate=44100)
        audio = loader()
        key_extractor, tempo_extractor = es.Key(), es.PercivalBpmEstimator()
        key, _ = key_extractor(audio)
        tempo = tempo_extractor(audio)
        duration = len(audio) / 44100.0
        return key, tempo, duration
    except Exception:
        return None, None, None

async def get_llm_hypotheses_in_batch(filenames: list[str], session: aiohttp.ClientSession) -> dict:
    """Tier 3: Uses Gemini to parse a BATCH of filenames in a single API call."""
    if not CONFIG.get('gemini_api_key') or CONFIG['gemini_api_key'] == 'YOUR_GEMINI_API_KEY':
        logging.warning("Gemini API key not set. Skipping LLM parsing.")
        return {}
    file_list_str = "\n".join([f"{i+1}. \"{name}\"" for i, name in enumerate(filenames)])
    system_prompt = (
        "You are an expert music librarian. For each filename in the numbered list below, extract the artist and title. "
        "Ignore junk like '(Official Video)'. If a filename cannot be parsed, return null for its artist and title. "
        "Respond with ONLY a valid JSON array of objects. Each object must have an 'id' that corresponds to the file's number and the parsed 'artist' and 'title'."
    )
    api_url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={CONFIG['gemini_api_key']}"
    payload = {
        "contents": [{"parts": [{"text": f"{system_prompt}\n\n{file_list_str}"}]}],
        "generationConfig": {"response_mime_type": "application/json"}
    }
    try:
        async with session.post(api_url, json=payload) as response:
            if response.status == 200:
                result = await response.json()
                data = json.loads(result['candidates'][0]['content']['parts'][0]['text'])
                hypotheses = {filenames[item['id']-1]: item for item in data if 'id' in item and item.get('artist') and item.get('title')}
                logging.info(f"Gemini successfully parsed a batch of {len(hypotheses)} filenames.")
                return hypotheses
            else:
                logging.error(f"Gemini API error: {response.status} - {await response.text()}")
    except Exception as e:
        logging.error(f"Gemini batch processing failed: {e}")
    return {}

async def smart_search_spotify(sp, title, artist, file_features):
    """Verification Step: Searches Spotify and uses local audio features to find the best version."""
    queries = [f"{artist} {title}", f"{title} {artist}", title]
    file_key, file_tempo, file_duration = file_features if file_features else (None, None, None)
    best_match, best_score = None, 0

    for query in queries:
        try:
            results = await asyncio.get_event_loop().run_in_executor(None, lambda: sp.search(q=query, type='track', limit=15))
            if not results['tracks']['items']: continue

            track_ids = [track['id'] for track in results['tracks']['items']]
            spotify_features = await asyncio.get_event_loop().run_in_executor(None, lambda: sp.audio_features(track_ids))

            for track, feature in zip(results['tracks']['items'], spotify_features):
                if not feature: continue
                
                spotify_title = track['name'].lower()
                spotify_artist = ' '.join(a['name'].lower() for a in track['artists'])
                title_sim = rapidfuzz.token_sort_ratio(title.lower(), spotify_title)
                artist_sim = rapidfuzz.ratio(artist.lower(), spotify_artist)
                text_score = (title_sim * 0.7 + artist_sim * 0.3)

                audio_score = 0
                if file_duration:
                    duration_diff = abs(file_duration - (feature['duration_ms'] / 1000))
                    if duration_diff < 5: audio_score += 40
                    elif duration_diff < 15: audio_score += 20
                if file_tempo and feature.get('tempo'):
                    if abs(file_tempo - feature['tempo']) < 5: audio_score += 30
                
                total_score = (text_score * 0.5) + (audio_score * 0.5)

                if total_score > best_score and total_score >= CONFIG['similarity_threshold']:
                    best_score, best_match = total_score, track['id']
        except Exception as e:
            logging.error(f"Spotify search error for '{query}': {e}")
    
    if best_match:
        logging.info(f"Verified '{title}' on Spotify with score {best_score:.2f}")
    return best_match

def organize_file(original_path, new_info, destination_folder):
    """Renames and moves the file to the correct final destination."""
    if CONFIG['dry_run']:
        logging.info(f"DRY RUN: Would move and rename {original_path.name} to {destination_folder}")
        return f"DRY RUN: {new_info.get('artist', 'N/A')} - {new_info.get('title', 'N/A')}{original_path.suffix}"
        
    os.makedirs(destination_folder, exist_ok=True)
    safe_artist = re.sub(r'[\\/*?:"<>|]', "", new_info['artist'])
    safe_title = re.sub(r'[\\/*?:"<>|]', "", new_info['title'])
    new_filename = f"{safe_artist} - {safe_title}{original_path.suffix}"
    destination_path = Path(destination_folder) / new_filename
    
    counter = 1
    while destination_path.exists():
        new_filename = f"{safe_artist} - {safe_title} ({counter}){original_path.suffix}"
        destination_path = Path(destination_folder) / new_filename
        counter += 1
        
    try:
        shutil.move(str(original_path), str(destination_path))
        return new_filename
    except Exception as e:
        logging.error(f"Failed to move file {original_path.name}: {e}")
        return "ERROR MOVING FILE"

def generate_html_report(log_entries, report_path):
    """Generates a detailed HTML report from the processing log."""
    # This is a placeholder for the full HTML generation logic
    pass

# ==============================================================================
# --- MAIN PROCESSING LOGIC ---
# ==============================================================================
async def main():
    print("Welcome to the Definitive Music Organizer! (Approach A: Efficient)")
    
    for dir_path in [CONFIG['organized_dir'], CONFIG['failed_dir'], CONFIG['duplicates_dir']]:
        os.makedirs(dir_path, exist_ok=True)
        
    sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
        client_id=CONFIG['spotify_client_id'], client_secret=CONFIG['spotify_client_secret'],
        redirect_uri=CONFIG['redirect_uri'], scope=CONFIG['scope'], cache_path=CONFIG['cache_path'], open_browser=True
    ))
    
    files_to_process = [f for f in Path(CONFIG['music_dir']).iterdir() if f.is_file() and f.suffix.lower() in CONFIG['supported_formats']]
    unidentified_files = []
    processing_log = []
    
    async with aiohttp.ClientSession() as session:
        # Tiers 1 & 2 Processing
        for file in tqdm(files_to_process, desc="Tiers 1 & 2 (Local & Shazam)"):
            track_info = None
            status = "Pending"
            
            # Tier 1
            artist, title = get_local_metadata(file)
            if artist and title:
                file_features = await asyncio.get_event_loop().run_in_executor(executor, extract_audio_features, file)
                spotify_id = await smart_search_spotify(sp, title, artist, file_features)
                if spotify_id:
                    track_info = {'artist': artist, 'title': title, 'spotify_id': spotify_id}
                    status = "Identified via Metadata"
            
            # Tier 2
            if not track_info:
                artist, title = await identify_song_shazam(file)
                if artist and title:
                    file_features = await asyncio.get_event_loop().run_in_executor(executor, extract_audio_features, file)
                    spotify_id = await smart_search_spotify(sp, title, artist, file_features)
                    if spotify_id:
                        track_info = {'artist': artist, 'title': title, 'spotify_id': spotify_id}
                        status = "Identified by Shazam"

            if track_info:
                # Process the file immediately
                pass # Placeholder for processing logic
            else:
                unidentified_files.append(file)

        # Tier 3: Batch LLM Processing
        if unidentified_files:
            logging.info(f"Entering Tier 3: Processing {len(unidentified_files)} files with Gemini.")
            for i in tqdm(range(0, len(unidentified_files), CONFIG['gemini_batch_size']), desc="Tier 3 (Gemini Batches)"):
                batch_files = unidentified_files[i:i+CONFIG['gemini_batch_size']]
                batch_filenames = [f.name for f in batch_files]
                hypotheses = await get_llm_hypotheses_in_batch(batch_filenames, session)
                
                if i + CONFIG['gemini_batch_size'] < len(unidentified_files):
                    await asyncio.sleep(1.5) # Safety Net
                
                for file in batch_files:
                    if file.name in hypotheses:
                        hypothesis = hypotheses[file.name]
                        artist, title = hypothesis.get('artist'), hypothesis.get('title')
                        file_features = await asyncio.get_event_loop().run_in_executor(executor, extract_audio_features, file)
                        spotify_id = await smart_search_spotify(sp, title, artist, file_features)
                        if spotify_id:
                            # Process the successfully identified file
                            pass # Placeholder for processing logic
                        else:
                            # Log failure
                            pass # Placeholder for logging
                    else:
                        # Log failure
                        pass # Placeholder for logging

    # Final Report Generation
    generate_html_report(processing_log, CONFIG['detailed_report_file'])
    print(f"Process complete. See {CONFIG['detailed_report_file']} for details.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nProcess interrupted by user.")
