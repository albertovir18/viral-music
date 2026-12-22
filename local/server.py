#!/usr/bin/env python3
"""Viral Music: web local para descubrir musica viral por estado de animo.
Solo escucha en 127.0.0.1 (nadie mas en tu red puede acceder).
Fuentes: Deezer (sin clave) y, opcional, Last.fm (LASTFM_API_KEY gratis).
"""
import json, os, re, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST, PORT = "127.0.0.1", int(os.environ.get("PORT", 8000))
LASTFM_KEY = os.environ.get("LASTFM_API_KEY", "")
CACHE_TTL = 30 * 60
HERE = os.path.dirname(os.path.abspath(__file__))
_cache = {}

# estado de animo -> (etiqueta ES, palabras de busqueda EN/ES, tag Last.fm)
MOODS = {
    "tristeza":    ("Tristeza", ["sad", "triste", "heartbreak"], "sad"),
    "desamor":     ("Desamor", ["breakup", "desamor", "broken heart"], "heartbreak"),
    "nostalgia":   ("Nostalgia", ["nostalgia", "nostalgic"], "nostalgic"),
    "amor":        ("Amor", ["love", "romantic", "amor"], "love"),
    "fiesta":      ("Fiesta", ["party", "fiesta", "club"], "party"),
    "energia":     ("Energía", ["workout", "energy", "hype"], "energetic"),
    "relax":       ("Relax", ["chill", "relax", "lofi"], "chill"),
    "rabia":       ("Rabia", ["angry", "rage", "rap rage"], "angry"),
    "motivacion":  ("Motivación", ["motivation", "motivacion", "inspirational"], "motivational"),
}

def get_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "viral-music-local/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def norm(artist, title):
    t = re.sub(r"[\(\[].*?[\)\]]|\s-\s.*$", "", title.lower())
    return re.sub(r"[^a-z0-9]+", " ", f"{artist.lower()} {t}").strip()

def deezer_playlists(query, n=6):
    q = urllib.parse.quote(query)
    return get_json(f"https://api.deezer.com/search/playlist?q={q}&limit={n}").get("data", [])

def deezer_tracks(pid, n=50):
    return get_json(f"https://api.deezer.com/playlist/{pid}/tracks?limit={n}").get("data", [])

def lastfm_tag(tag, n=50):
    if not LASTFM_KEY:
        return []
    u = ("https://ws.audioscrobbler.com/2.0/?method=tag.gettoptracks&format=json"
         f"&limit={n}&tag={urllib.parse.quote(tag)}&api_key={LASTFM_KEY}")
    return get_json(u).get("tracks", {}).get("track", [])

def collect(queries, kind, tracks):
    """Suma apariciones de cada cancion en playlists de una busqueda."""
    with ThreadPoolExecutor(6) as ex:
        pls = [p for res in ex.map(deezer_playlists, queries) for p in res]
        seen, uniq = set(), []
        for p in pls:
            if p["id"] not in seen:
                seen.add(p["id"]); uniq.append(p)
        for pl_tracks in ex.map(lambda p: deezer_tracks(p["id"]), uniq[:12]):
            for t in pl_tracks:
                if not t.get("title"): continue
                k = norm(t["artist"]["name"], t["title"])
                e = tracks.setdefault(k, {
                    "title": t["title"], "artist": t["artist"]["name"],
                    "cover": t.get("album", {}).get("cover_medium", ""),
                    "preview": t.get("preview", ""), "link": t.get("link", ""),
                    "rank": t.get("rank", 0), "tiktok": 0, "mood": 0, "lastfm": 0.0})
                e[kind] += 1

def trending(mood, limit=25):
    label, words, tag = MOODS.get(mood, (mood.title(), [mood], mood))
    tracks = {}
    # "viral" en TikTok: playlists curadas de TikTok + estado de animo
    collect([f"tiktok {w}" for w in words] + [f"tiktok viral {words[0]}"], "tiktok", tracks)
    collect([f"{w} songs" for w in words], "mood", tracks)
    try:
        for i, t in enumerate(lastfm_tag(tag)):
            k = norm(t["artist"]["name"], t["name"])
            if k in tracks:
                tracks[k]["lastfm"] = 1 - i / 50
    except Exception:
        pass
    out = []
    for e in tracks.values():
        score = (40 * min(e["tiktok"], 3) / 3 + 20 * min(e["mood"], 3) / 3
                 + 25 * min(e["rank"] / 900000, 1) + 15 * e["lastfm"])
        e["score"] = round(score, 1)
        out.append(e)
    # solo canciones que encajan con el animo (aparecen en playlists de ese animo)
    out = [e for e in out if e["tiktok"] + e["mood"] > 0]
    out.sort(key=lambda e: e["score"], reverse=True)
    return out[:limit]

DEMO = [  # solo para comprobar la interfaz si no hay internet
    ("Someone You Loved", "Lewis Capaldi"), ("drivers license", "Olivia Rodrigo"),
    ("Happier Than Ever", "Billie Eilish"), ("Lovely", "Billie Eilish & Khalid"),
    ("Sweater Weather", "The Neighbourhood")]

def api_trending(mood, limit):
    key = (mood, limit)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        data = {"demo": False, "lastfm": bool(LASTFM_KEY), "tracks": trending(mood, limit)}
        if not data["tracks"]:
            raise RuntimeError("sin resultados")
    except Exception as ex:
        data = {"demo": True, "error": str(ex), "lastfm": False, "tracks": [
            {"title": t, "artist": a, "cover": "", "preview": "", "link": "", "score": 0,
             "tiktok": 0, "mood": 0} for t, a in DEMO]}
    else:
        _cache[key] = (time.time(), data)
    return data

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/moods":
            body = {k: v[0] for k, v in MOODS.items()}
            return self.send(200, json.dumps(body).encode(), "application/json")
        if u.path == "/api/trending":
            mood = q.get("mood", ["tristeza"])[0].strip().lower()[:40]
            limit = max(5, min(int(q.get("limit", ["25"])[0]), 50))
            return self.send(200, json.dumps(api_trending(mood, limit)).encode(), "application/json")
        self.send(404, b"not found", "text/plain")

if __name__ == "__main__":
    print(f"Viral Music en http://{HOST}:{PORT}  (Last.fm: {'si' if LASTFM_KEY else 'no, opcional'})")
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
