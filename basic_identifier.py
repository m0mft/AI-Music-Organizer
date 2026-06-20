import os
import json
import logging
import sys
from pathlib import Path
from tqdm import tqdm
import spotipy
from spotipy.oauth2 import SpotifyOAuth
from shazamio import Shazam

# Configuration (fill in your details)
CONFIG = {
    'music_dir': '/Users/m0mft/Desktop/test',  # Replace with your music folder path
    'spotify_client_id': 'YOUR_SPOTIFY_CLIENT_ID',  # From Spotify Dashboard
    'spotify_client_secret': 'YOUR_SPOTIFY_CLIENT_SECRET',  # From Spotify
    'redirect_uri': 'http://localhost:8888/callback',  # Must match Spotify app settings
    'scope': 'playlist-modify-public playlist-read-private user-read-private',
    'cache_path': '.spotify_cache',  # Spotify token cache file
    'identification_cache': 'identification_cache.json',  # Song ID cache file
    'log_file': 'music_organizer.log',  # Log file
    'dry_run': False,  # Set to True to simulate without making changes
    'supported_formats': ('.mp3', '.wav', '.flac'),  # Supported audio formats
}

# Setup logging to file and console
logging.basicConfig(
    filename=CONFIG['log_file'],
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
console = logging.StreamHandler(sys.stdout)
console.setLevel(logging.INFO)
logging.getLogger('').addHandler(console)

# Load identification cache
identification_cache = {}
cache_file = Path(CONFIG['identification_cache'])
if cache_file.exists():
    with cache_file.open('r') as f:
        identification_cache = json.load(f)
    logging.info("Loaded identification cache.")
else:
    logging.info("No cache found. Starting fresh.")

# Spotify setup
def setup_spotify():
    """Authenticate with Spotify."""
    try:
        auth_manager = SpotifyOAuth(
            client_id=CONFIG['spotify_client_id'],
            client_secret=CONFIG['spotify_client_secret'],
            redirect_uri=CONFIG['redirect_uri'],
            scope=CONFIG['scope'],
            cache_path=CONFIG['cache_path'],
            open_browser=True  # Opens browser for login
        )
        sp = spotipy.Spotify(auth_manager=auth_manager)
        user = sp.me()['display_name']
        logging.info(f"Logged into Spotify as {user}")
        return sp
    except Exception as e:
        logging.error(f"Spotify auth failed: {e}")
        print("Spotify authentication failed. Check CONFIG and internet connection.")
        sys.exit(1)

# Song identification
async def identify_song(file_path):
    """Identify song with Shazam."""
    try:
        shazam = Shazam()
        out = await shazam.recognize(file_path)  # Updated to async call
        if out and 'track' in out:
            title = out['track']['title']
            artist = out['track']['subtitle']
            logging.info(f"Identified {file_path} as {title} by {artist}")
            return title, artist
        logging.warning(f"Could not identify {file_path}")
        return None, None
    except Exception as e:
        logging.error(f"Identification error for {file_path}: {e}")
        return None, None

# User verification
def verify_identification(file_path, title, artist):
    """Ask user to verify or correct song details."""
    print(f"\nFile: {os.path.basename(file_path)}")
    if title and artist:
        print(f"Shazam says: {title} by {artist}")
        response = input("Correct? (y/n/skip): ").strip().lower()
        if response == 'y':
            return title, artist
        elif response == 'n':
            new_title = input("Enter correct title: ").strip()
            new_artist = input("Enter correct artist: ").strip()
            return new_title, new_artist
        else:
            return 'skip', 'skip'
    else:
        print("Shazam couldn’t identify this song.")
        manual_title = input("Enter title (or 'skip'): ").strip()
        if manual_title.lower() != 'skip':
            manual_artist = input("Enter artist: ").strip()
            return manual_title, manual_artist
        return 'skip', 'skip'

# Rename file
def rename_file(file_path, title, artist):
    """Rename file with conflict handling."""
    ext = os.path.splitext(file_path)[1]
    new_name = f"{artist} - {title}{ext}"
    new_path = os.path.join(os.path.dirname(file_path), new_name)
    counter = 1
    while os.path.exists(new_path):
        new_name = f"{artist} - {title} ({counter}){ext}"
        new_path = os.path.join(os.path.dirname(file_path), new_name)
        counter += 1
    try:
        if not CONFIG['dry_run']:
            os.rename(file_path, new_path)
            logging.info(f"Renamed {file_path} to {new_name}")
        else:
            logging.info(f"Dry run: Would rename {file_path} to {new_name}")
        return new_path if not CONFIG['dry_run'] else file_path
    except Exception as e:
        logging.error(f"Rename failed for {file_path}: {e}")
        return None

# Spotify search
def search_spotify(sp, title, artist):
    """Find song on Spotify or ask for URI if not found."""
    query = f"track:{title} artist:{artist}"
    try:
        results = sp.search(q=query, type='track', limit=1)
        if results['tracks']['items']:
            track_id = results['tracks']['items'][0]['id']
            logging.info(f"Found {title} by {artist} on Spotify: {track_id}")
            return track_id
        else:
            print(f"No Spotify match for {title} by {artist}")
            uri = input("Please enter the Spotify URI (e.g., https://open.spotify.com/track/abc123) or 'skip': ").strip()
            if uri.lower() != 'skip':
                # Extract track ID from URI (e.g., "spotify:track:abc123" or "https://open.spotify.com/track/abc123")
                if "spotify.com" in uri:
                    track_id = uri.split('/track/')[-1].split('?')[0]
                elif "spotify:track:" in uri:
                    track_id = uri.split('spotify:track:')[-1]
                else:
                    print("Invalid URI format. Skipping.")
                    return None
                logging.info(f"User provided URI for {title} by {artist}: {track_id}")
                return track_id
            return None
    except Exception as e:
        logging.error(f"Spotify search error: {e}")
        return None

# Playlist management
def get_or_create_playlist(sp):
    """Choose or create a playlist."""
    playlists = sp.current_user_playlists()['items']
    print("\nYour playlists:")
    for i, pl in enumerate(playlists, 1):
        print(f"{i}. {pl['name']}")
    choice = input("Enter number or 'new' for a new playlist: ").strip().lower()
    if choice == 'new':
        name = input("Playlist name: ").strip()
        new_pl = sp.user_playlist_create(sp.me()['id'], name, public=True)
        logging.info(f"Created playlist: {name}")
        return new_pl['id']
    else:
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(playlists):
                pl_id = playlists[idx]['id']
                logging.info(f"Selected playlist: {playlists[idx]['name']}")
                return pl_id
            else:
                print("Invalid choice. Exiting.")
                sys.exit(1)
        except ValueError:
            print("Invalid input. Exiting.")
            sys.exit(1)

# Add to playlist
def add_to_playlist(sp, track_id, playlist_id):
    """Add song to playlist."""
    try:
        if not CONFIG['dry_run']:
            sp.playlist_add_items(playlist_id, [track_id])
            logging.info(f"Added {track_id} to playlist {playlist_id}")
        else:
            logging.info(f"Dry run: Would add {track_id} to {playlist_id}")
    except Exception as e:
        logging.error(f"Playlist add error: {e}")

# Main function
async def main():
    """Process music files."""
    print("""
    Welcome to Your Music Organizer!
    - Ensure music files are in CONFIG['music_dir'].
    - First run: Log into Spotify via browser.
    - Answer prompts in the terminal.
    - Ctrl+C to stop and save progress.
    - Set 'dry_run' to True in CONFIG to test without changes.
    """)

    # Check music directory
    music_dir = Path(CONFIG['music_dir'])
    if not music_dir.exists():
        print(f"Directory {music_dir} not found. Update CONFIG.")
        sys.exit(1)

    # Setup Spotify
    sp = setup_spotify()
    playlist_id = get_or_create_playlist(sp)

    # Find music files
    files = [f for f in music_dir.iterdir() if f.suffix.lower() in CONFIG['supported_formats']]
    if not files:
        print("No music files found.")
        sys.exit(0)

    # Process files
    for file in tqdm(files, desc="Processing"):
        file_str = str(file)
        filename = file.name

        if filename in identification_cache:
            title, artist = identification_cache[filename]['title'], identification_cache[filename]['artist']
            logging.info(f"Cached: {filename} as {title} by {artist}")
        else:
            title, artist = await identify_song(file_str)  # Async call
            title, artist = verify_identification(file_str, title, artist)
            if title != 'skip':
                identification_cache[filename] = {'title': title, 'artist': artist}
                with cache_file.open('w') as f:
                    json.dump(identification_cache, f, indent=4)

        if title != 'skip':
            new_path = rename_file(file_str, title, artist)
            if new_path:
                track_id = search_spotify(sp, title, artist)
                if track_id:
                    add_to_playlist(sp, track_id, playlist_id)

    print("\nDone! Check music_organizer.log for details.")
    logging.info("Processing complete.")

if __name__ == "__main__":
    import asyncio
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped by user. Saving cache...")
        with cache_file.open('w') as f:
            json.dump(identification_cache, f, indent=4)
        sys.exit(0)