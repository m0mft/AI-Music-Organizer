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
from flair.models import SequenceTagger
from flair.data import Sentence
from rapidfuzz import fuzz as rapidfuzz
import musicbrainzngs
import acoustid
import shutil
from datetime import datetime
import essentia.standard as es
from pydub import AudioSegment
import re

# Configuration
CONFIG = {
    'music_dir': '/Users/m0mft/Desktop/test',
    'spotify_client_id': 'YOUR_SPOTIFY_CLIENT_ID',
    'spotify_client_secret': 'YOUR_SPOTIFY_CLIENT_SECRET',
    'redirect_uri': 'http://localhost:8888/callback',
    'scope': 'playlist-modify-public playlist-read-private user-read-private',
    'cache_path': '.spotify_cache',
    'identification_cache': 'identification_cache.json',
    'log_file': 'music_organizer.log',
    'report_file': 'unmatched_report.txt',
    'failure_log_file': 'failed_songs.log',
    'dry_run': False,
    'supported_formats': ('.mp3', '.wav', '.flac'),
    'similarity_threshold': 70,
    'shazam_chunk_duration': 15,
    'shazam_max_concurrent': 4,
    'acoustid_api_key': 'af2wcWRdrR',  # Replace with your AcoustID API key
    'theaudiodb_api_key': '2',  # Replace with your TheAudioDB API key
    'temp_dir': '/Users/m0mft/Desktop/test_temp',
    'batch_size': 10,
    'max_retries': 3  # Max retries for each identification method
}

# Setup logging
logging.basicConfig(
    filename=CONFIG['log_file'],
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
console = logging.StreamHandler(sys.stdout)
console.setLevel(logging.INFO)
logging.getLogger('').addHandler(console)

# Setup failure logging
failure_handler = logging.FileHandler(CONFIG['failure_log_file'])
failure_handler.setLevel(logging.INFO)
failure_handler.setFormatter(logging.Formatter('%(asctime)s - %(message)s'))
failure_logger = logging.getLogger('failure_logger')
failure_logger.addHandler(failure_handler)

# Load Flair NER model
tagger = SequenceTagger.load('ner-fast')  # Faster model

# Initialize MusicBrainz
musicbrainzngs.set_useragent("MusicOrganizer", "1.0", "your_email@example.com")  # Replace with your email

# Load or initialize caches
identification_cache = {}
shazam_cache = {}
audiotag_cache = {}
acoustid_cache = {}
theaudiodb_cache = {}
feature_cache = {}
cache_file = Path(CONFIG['identification_cache'])
if cache_file.exists():
    with cache_file.open('r') as f:
        identification_cache = json.load(f)
    logging.info("Loaded identification cache.")
else:
    logging.info("No cache found. Starting fresh.")

# Thread pool for CPU-bound tasks
executor = ThreadPoolExecutor(max_workers=os.cpu_count() * 2)  # Doubled for parallel tasks

# Re-encode files with ffmpeg
async def reencode_files(music_dir, temp_dir):
    os.makedirs(temp_dir, exist_ok=True)
    files = [f for f in Path(music_dir).iterdir() if f.suffix.lower() in CONFIG['supported_formats']]
    
    async def reencode_file(file):
        input_path = str(file)
        output_path = os.path.join(temp_dir, file.name)
        try:
            cmd = ['ffmpeg', '-i', input_path, '-c:a', 'mp3', '-b:a', '192k', '-y', output_path]
            result = await asyncio.get_event_loop().run_in_executor(None, lambda: subprocess.run(cmd, capture_output=True, text=True, check=True))
            logging.info(f"Re-encoded {input_path} to {output_path}")
            shutil.move(output_path, input_path)
        except subprocess.CalledProcessError as e:
            logging.error(f"ffmpeg failed for {input_path}: {e.stderr}")
        except Exception as e:
            logging.error(f"Re-encoding error for {input_path}: {e}")

    tasks = [reencode_file(file) for file in files]
    for batch in tqdm([tasks[i:i + CONFIG['batch_size']] for i in range(0, len(tasks), CONFIG['batch_size'])], desc="Re-encoding files"):
        await asyncio.gather(*batch)
    if not os.listdir(temp_dir):
        shutil.rmtree(temp_dir)

# Spotify setup
def setup_spotify():
    try:
        auth_manager = SpotifyOAuth(
            client_id=CONFIG['spotify_client_id'],
            client_secret=CONFIG['spotify_client_secret'],
            redirect_uri=CONFIG['redirect_uri'],
            scope=CONFIG['scope'],
            cache_path=CONFIG['cache_path'],
            open_browser=True
        )
        sp = spotipy.Spotify(auth_manager=auth_manager)
        user = sp.me()['display_name']
        logging.info(f"Logged into Spotify as {user}")
        return sp
    except Exception as e:
        logging.error(f"Spotify auth failed: {e}")
        sys.exit(1)

# Flair NLP parsing
def flair_nlp_parse(filename):
    clean_name = re.sub(r'\(mp3.*?\)|@[\w\d]+|\d+\.', '', filename).replace('_', ' ').replace('-', ' ').strip()
    sentence = Sentence(clean_name)
    tagger.predict(sentence)
    
    artist = None
    title_parts = []
    
    for entity in sentence.get_spans('ner'):
        if entity.tag in ['PER', 'PERSON']:
            if not artist or rapidfuzz.ratio(entity.text.lower(), artist.lower()) < 80:
                artist = entity.text
        else:
            title_parts.append(entity.text)
    
    if not artist or not title_parts:
        tokens = clean_name.split()
        for i in range(len(tokens)):
            potential_artist = ' '.join(tokens[:i+1])
            potential_title = ' '.join(tokens[i+1:]) if i+1 < len(tokens) else None
            if potential_title and len(potential_artist) > 2:
                artist = potential_artist
                title_parts = [potential_title]
                break
    
    if not artist or not title_parts:  # Regex fallback
        match = re.match(r'^(.*?)\s*[-–]\s*(.*)$', clean_name)
        if match:
            artist, title = match.groups()
            title_parts = [title]
    
    title = ' '.join(title_parts).strip() if title_parts else clean_name
    title = re.sub(r'op\.\s*\d+|no\.|\d+|major|minor', '', title).strip()
    return artist, title if title else None

# Shazam identification with chunking
async def identify_song_shazam(file_path):
    shazam = Shazam()
    file_key = f"{file_path}:{os.path.getmtime(file_path)}"
    
    if file_key in shazam_cache:
        title, artist = shazam_cache[file_key]
        logging.info(f"Using cached Shazam result for {file_path}: {title} by {artist}")
        return title, artist

    for attempt in range(CONFIG['max_retries']):
        try:
            out = await shazam.recognize(file_path)
            if out and 'track' in out:
                title = out['track']['title']
                artist = out['track']['subtitle']
                logging.info(f"Shazam identified {file_path}: {title} by {artist}")
                shazam_cache[file_key] = (title, artist)
                return title, artist
        except Exception as e:
            logging.error(f"Shazam full-file error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
        
        # Chunking fallback
        try:
            audio = AudioSegment.from_file(file_path)
            duration_s = len(audio) / 1000
            if duration_s < CONFIG['shazam_chunk_duration']:
                continue
            
            for offset in range(0, int(duration_s) - CONFIG['shazam_chunk_duration'], CONFIG['shazam_chunk_duration'] // 2):
                chunk = audio[offset * 1000:(offset + CONFIG['shazam_chunk_duration']) * 1000]
                chunk_bytes = chunk.export(format="mp3").read()
                out = await shazam.recognize(chunk_bytes)
                if out and 'track' in out:
                    title = out['track']['title']
                    artist = out['track']['subtitle']
                    logging.info(f"Shazam identified {file_path} at offset {offset}s: {title} by {artist}")
                    shazam_cache[file_key] = (title, artist)
                    return title, artist
        except Exception as e:
            logging.error(f"Shazam chunking error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
    
    failure_logger.info(f"{os.path.basename(file_path)} failed at Shazam after all attempts")
    return None, None

# AudioTag identification
async def identify_song_audiotag(file_path):
    file_key = f"{file_path}:{os.path.getmtime(file_path)}"
    
    if file_key in audiotag_cache:
        title, artist = audiotag_cache[file_key]
        logging.info(f"Using cached AudioTag result for {file_path}: {title} by {artist}")
        return title, artist

    url = 'https://audiotag.info/api'
    for attempt in range(CONFIG['max_retries']):
        async with aiohttp.ClientSession() as session:
            try:
                with open(file_path, 'rb') as f:
                    data = {'action': 'identify'}
                    files = {'file': f}
                    async with session.post(url, data=data, files=files) as resp:
                        result = await resp.json()
                        if result.get('success'):
                            title = result['title']
                            artist = result['artist']
                            logging.info(f"AudioTag identified {file_path}: {title} by {artist}")
                            audiotag_cache[file_key] = (title, artist)
                            return title, artist
            except Exception as e:
                logging.error(f"AudioTag error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
    
    failure_logger.info(f"{os.path.basename(file_path)} failed at AudioTag after all attempts")
    return None, None

# AcoustID identification
def identify_song_acoustid(file_path):
    file_key = f"{file_path}:{os.path.getmtime(file_path)}"
    
    if file_key in acoustid_cache:
        title, artist = acoustid_cache[file_key]
        logging.info(f"Using cached AcoustID result for {file_path}: {title} by {artist}")
        return title, artist

    for attempt in range(CONFIG['max_retries']):
        try:
            results = acoustid.match(CONFIG['acoustid_api_key'], file_path)
            for score, rid, title, artist in results:
                if score > 0.7:
                    logging.info(f"AcoustID identified {file_path}: {title} by {artist} (score: {score})")
                    acoustid_cache[file_key] = (title, artist)
                    return title, artist
        except Exception as e:
            logging.error(f"AcoustID error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
    
    failure_logger.info(f"{os.path.basename(file_path)} failed at AcoustID after all attempts")
    return None, None

# TheAudioDB lookup
async def theaudiodb_lookup(title, artist=None):
    file_key = f"{title}:{artist}" if artist else title
    
    if file_key in theaudiodb_cache:
        title, artist = theaudiodb_cache[file_key]
        logging.info(f"Using cached TheAudioDB result: {title} by {artist}")
        return title, artist

    url = f"https://www.theaudiodb.com/api/v1/json/{CONFIG['theaudiodb_api_key']}/searchtrack.php"
    params = {'s': artist, 't': title} if artist else {'t': title}
    for attempt in range(CONFIG['max_retries']):
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(url, params=params) as resp:
                    result = await resp.json()
                    if result.get('track'):
                        track = result['track'][0]
                        tadb_title = track.get('strTrack', title)
                        tadb_artist = track.get('strArtist', artist)
                        logging.info(f"TheAudioDB refined '{title}' by '{artist}' to '{tadb_title}' by '{tadb_artist}'")
                        theaudiodb_cache[file_key] = (tadb_title, tadb_artist)
                        return tadb_title, tadb_artist
            except Exception as e:
                logging.error(f"TheAudioDB error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
    
    return title, artist

# Essentia audio feature extraction
def extract_audio_features(file_path):
    file_key = f"{file_path}:{os.path.getmtime(file_path)}"
    if file_key in feature_cache:
        return feature_cache[file_key]
    
    try:
        loader = es.MonoLoader(filename=file_path, sampleRate=44100)
        audio = loader()
        key_extractor = es.Key()
        tempo_extractor = es.PercivalBpmEstimator()
        key, _ = key_extractor(audio)
        tempo = tempo_extractor(audio)
        duration = len(audio) / 1000
        features = (key, tempo, duration)
        feature_cache[file_key] = features
        return features
    except Exception as e:
        logging.error(f"Essentia feature extraction failed for {file_path}: {e}")
        return None, None, None

# MusicBrainz lookup
async def musicbrainz_lookup(title, artist=None):
    for attempt in range(CONFIG['max_retries']):
        try:
            if artist:
                result = await asyncio.get_event_loop().run_in_executor(None, lambda: musicbrainzngs.search_recordings(query=f'artist:"{artist}" "{title}"', limit=5))
            else:
                result = await asyncio.get_event_loop().run_in_executor(None, lambda: musicbrainzngs.search_recordings(query=f'"{title}"', limit=5))
            
            if result['recording-list']:
                best = result['recording-list'][0]
                mb_title = best.get('title', title)
                mb_artist = best['artist-credit'][0]['artist']['name'] if best.get('artist-credit') else artist
                logging.info(f"MusicBrainz refined '{title}' by '{artist}' to '{mb_title}' by '{mb_artist}'")
                return mb_title, mb_artist
        except Exception as e:
            logging.error(f"MusicBrainz lookup error (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
    return title, artist

# Enhanced Spotify search with audio features
async def smart_search_spotify(sp, title, artist=None, file_key=None, file_tempo=None, file_duration=None):
    queries = [
        f"{artist} {title}" if artist else title,
        f"{title} {artist}" if artist else title,
        title,
        f"{title} live" if "live" not in title.lower() else title,
        f"{title} remix" if "remix" not in title.lower() else title
    ]
    
    best_match = None
    best_score = 0
    
    async with aiohttp.ClientSession() as session:
        for attempt in range(CONFIG['max_retries']):
            for query in queries:
                try:
                    results = await asyncio.get_event_loop().run_in_executor(None, lambda: sp.search(q=query, type='track', limit=25))
                    tracks = results['tracks']['items']
                    if not tracks:
                        continue
                    
                    track_ids = [track['id'] for track in tracks]
                    features = await asyncio.get_event_loop().run_in_executor(None, lambda: sp.audio_features(track_ids))
                    
                    for track, feature in zip(tracks, features):
                        spotify_title = track['name'].lower()
                        spotify_artist = ' '.join(a['name'].lower() for a in track['artists'])
                        
                        title_sim = rapidfuzz.token_sort_ratio(title.lower(), spotify_title)
                        artist_sim = rapidfuzz.ratio(artist.lower(), spotify_artist) if artist else 100
                        text_score = (title_sim * 0.5 + artist_sim * 0.3)
                        
                        audio_score = 0
                        if feature and (file_key or file_tempo or file_duration):
                            spotify_key = feature.get('key', -1)
                            spotify_tempo = feature.get('tempo', 0)
                            spotify_duration = feature['duration_ms'] / 1000

                            key_map = {0: 'C', 1: 'C#', 2: 'D', 3: 'D#', 4: 'E', 5: 'F', 6: 'F#', 7: 'G', 8: 'G#', 9: 'A', 10: 'A#', 11: 'B'}
                            spotify_key_str = key_map.get(spotify_key, '')
                            key_match = (file_key and spotify_key_str.lower() in file_key.lower()) or (file_key == spotify_key_str)
                            if key_match:
                                audio_score += 40

                            if file_tempo and spotify_tempo:
                                tempo_diff = abs(file_tempo - spotify_tempo)
                                if tempo_diff < 5:
                                    audio_score += 30
                                elif tempo_diff < 15:
                                    audio_score += 15

                            if file_duration and spotify_duration:
                                duration_diff = abs(file_duration - spotify_duration)
                                duration_ratio = min(file_duration, spotify_duration) / max(file_duration, spotify_duration)
                                if duration_ratio > 0.9 or duration_diff < 15:
                                    audio_score += 20
                                elif duration_ratio > 0.8 or duration_diff < 30:
                                    audio_score += 10

                        score = text_score * 0.6 + audio_score * 0.4
                        
                        if score > best_score and score >= CONFIG['similarity_threshold']:
                            best_score = score
                            best_match = track['id']
                            logging.info(f"Matched '{query}' to '{track['name']}' by '{track['artists'][0]['name']}' (score: {score}, audio_score: {audio_score})")
                            if best_score > 95:  # Early exit only for very high confidence
                                return best_match
                    
                    if best_match and best_score > 95:
                        return best_match
                except Exception as e:
                    logging.error(f"Spotify search error for '{query}' (attempt {attempt+1}/{CONFIG['max_retries']}): {e}")
                    failure_logger.info(f"{os.path.basename(file_path)} failed at Spotify search: {str(e)}")
    
    if not best_match:
        failure_logger.info(f"{os.path.basename(file_path)} failed at Spotify search: No match found after all attempts")
    return best_match

# Add to playlist
async def add_to_playlist(sp, track_id, playlist_id):
    try:
        if not CONFIG['dry_run']:
            await asyncio.get_event_loop().run_in_executor(None, lambda: sp.playlist_add_items(playlist_id, [track_id]))
            logging.info(f"Added {track_id} to playlist {playlist_id}")
    except Exception as e:
        logging.error(f"Playlist add error: {e}")

# Write to report file
def write_to_report(filename, reason, title=None, artist=None):
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with open(CONFIG['report_file'], 'a') as f:
        if title and artist:
            f.write(f"[{timestamp}] {filename}: {reason} (Identified: '{title}' by '{artist}')\n")
        else:
            f.write(f"[{timestamp}] {filename}: {reason}\n")

# Get or create a Spotify playlist
def get_or_create_playlist(sp):
    playlist_name = "My Music Organizer Playlist"
    user_id = sp.me()['id']
    
    playlists = sp.user_playlists(user_id)
    while playlists:
        for playlist in playlists['items']:
            if playlist['name'] == playlist_name:
                logging.info(f"Found existing playlist: {playlist_name}")
                return playlist['id']
        if playlists['next']:
            playlists = sp.next(playlists)
        else:
            break
    
    new_playlist = sp.user_playlist_create(user_id, playlist_name, public=True)
    logging.info(f"Created new playlist: {playlist_name}")
    return new_playlist['id']

# Process a single file
async def process_file(file, sp, playlist_id):
    filename = file.name
    file_path = str(file)
    
    # Parallel audio identification
    shazam_task = asyncio.create_task(identify_song_shazam(file_path))
    audiotag_task = asyncio.create_task(identify_song_audiotag(file_path))
    acoustid_task = asyncio.get_event_loop().run_in_executor(executor, identify_song_acoustid, file_path)
    
    title, artist = None, None
    for task in await asyncio.gather(shazam_task, audiotag_task, acoustid_task):
        if task and task[0] and task[1]:
            title, artist = task
            break
    
    track_id = None
    if title and artist:
        mb_title, mb_artist = await musicbrainz_lookup(title, artist)
        file_key, file_tempo, file_duration = await asyncio.get_event_loop().run_in_executor(executor, extract_audio_features, file_path)
        track_id = await smart_search_spotify(sp, mb_title, mb_artist, file_key, file_tempo, file_duration)
    
    if track_id:
        identification_cache[filename] = {"title": mb_title, "artist": mb_artist, "spotify_id": track_id, "identified": True}
        await add_to_playlist(sp, track_id, playlist_id)
    
    return file, track_id

# Process unmatched files
async def process_unmatched_file(file, file_key, file_tempo, file_duration, sp, playlist_id):
    filename = file.name
    artist, title = flair_nlp_parse(filename)
    if not (title and artist):
        title, artist = await theaudiodb_lookup(filename)  # Try TheAudioDB as fallback
    
    if title or artist:
        mb_title, mb_artist = await musicbrainz_lookup(title or filename, artist)
        tadb_title, tadb_artist = await theaudiodb_lookup(mb_title, mb_artist)
        track_id = await smart_search_spotify(sp, tadb_title, tadb_artist, file_key, file_tempo, file_duration)
        
        if track_id:
            identification_cache[filename] = {"title": tadb_title, "artist": tadb_artist, "spotify_id": track_id, "identified": True}
            await add_to_playlist(sp, track_id, playlist_id)
        else:
            logging.warning(f"No match for {filename} after smart search")
            write_to_report(filename, "No match found after smart search")
            failure_logger.info(f"{filename} failed at smart search after name parsing")
    else:
        write_to_report(filename, "Unable to parse filename")
        failure_logger.info(f"{filename} failed at name parsing")

# Main function
async def main():
    print("""
    Welcome to Your Music Organizer!
    - Ensure files are in CONFIG['music_dir'].
    - Ctrl+C to stop and save progress.
    - Set 'dry_run' to True in CONFIG to test without changes.
    """)

    music_dir = Path(CONFIG['music_dir'])
    if not music_dir.exists():
        print(f"Directory {music_dir} not found. Update CONFIG.")
        sys.exit(1)

    if os.path.exists(CONFIG['failure_log_file']):
        os.remove(CONFIG['failure_log_file'])
        logging.info("Cleared previous failure log.")

    reencode = input("Re-encode files to fix encoding issues? (y/n): ").strip().lower()
    if reencode == 'y':
        await reencode_files(music_dir, CONFIG['temp_dir'])
        print("Re-encoding complete.")

    files = [f for f in music_dir.iterdir() if f.suffix.lower() in CONFIG['supported_formats']]
    if not files:
        print("No music files found.")
        sys.exit(0)

    sp = setup_spotify()
    playlist_id = get_or_create_playlist(sp)

    reidentify_all = input("Re-identify all songs (y) or process only unidentified ones (n)? (y/n): ").strip().lower() == 'y'
    add_identified = False
    if not reidentify_all:
        add_identified = input("Add already identified songs to the playlist? (y/n): ").strip().lower() == 'y'

    files_to_process = files if reidentify_all else [f for f in files if f.name not in identification_cache or not identification_cache[f.name].get("identified", False)]
    unmatched_files = []

    if not reidentify_all and add_identified:
        identified_files = [f for f in files if f.name in identification_cache and identification_cache[f.name].get("identified", False)]
        print(f"\nAdding {len(identified_files)} already identified songs to playlist...")
        tasks = [add_to_playlist(sp, identification_cache[f.name].get("spotify_id"), playlist_id) for f in identified_files]
        await asyncio.gather(*tasks)

    print(f"Processing {len(files_to_process)} files initially...")
    for batch in tqdm([files_to_process[i:i + CONFIG['batch_size']] for i in range(0, len(files_to_process), CONFIG['batch_size'])], desc="Initial processing"):
        tasks = [process_file(file, sp, playlist_id) for file in batch]
        results = await asyncio.gather(*tasks)
        for file, track_id in results:
            if not track_id:
                file_key, file_tempo, file_duration = await asyncio.get_event_loop().run_in_executor(executor, extract_audio_features, str(file))
                unmatched_files.append((file, file_key, file_tempo, file_duration))

    if unmatched_files:
        print(f"\nSmart searching {len(unmatched_files)} unmatched files...")
        for batch in tqdm([unmatched_files[i:i + CONFIG['batch_size']] for i in range(0, len(unmatched_files), CONFIG['batch_size'])], desc="Smart search"):
            tasks = [process_unmatched_file(file, file_key, file_tempo, file_duration, sp, playlist_id) for file, file_key, file_tempo, file_duration in batch]
            await asyncio.gather(*tasks)

    with cache_file.open('w') as f:
        json.dump(identification_cache, f, indent=4)
    identified_count = sum(1 for v in identification_cache.values() if v.get('identified', False))
    print(f"Done! Identified {identified_count}/{len(files)} files. Check {CONFIG['log_file']}, {CONFIG['report_file']}, and {CONFIG['failure_log_file']}.")
    logging.info(f"Processed {len(files)} files, identified {identified_count}")
    if identified_count < len(files):
        print(f"WARNING: {len(files) - identified_count} files failed. See {CONFIG['failure_log_file']} for details.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped by user. Saving cache...")
        with cache_file.open('w') as f:
            json.dump(identification_cache, f, indent=4)
        sys.exit(0)