import ctypes
import ctypes.wintypes
import http.server
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request

PORT = 8000
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker_config.json")

# Regex para nombres de capturas de Escape from Tarkov:
# Ej: 2026-12-29[12-30]_388.36, 2.64, -114.48_0.00027, 0.98771, -0.00171, 0.15626_8.60 (0).png
SHOT_RE = re.compile(
    r"_\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*_"
    r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)"
)

ALLOWED_SVG_PREFIXES = (
    "https://assets.tarkov.dev/",
    "https://tarkov.dev/",
    "https://raw.githubusercontent.com/",
)

SVG_CACHE = {}


def get_windows_documents_dir():
    """Obtiene la carpeta real de Documentos en Windows (soporta idioma español y OneDrive)."""
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
            # CSIDL_PERSONAL = 5 (Mis Documentos)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def detect_screenshots_folder():
    """Busca la carpeta de capturas configurada o la detecta automáticamente."""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                saved = cfg.get("screenshots_folder", "").strip()
                if saved:
                    return saved
        except Exception:
            pass

    home = os.path.expanduser("~")
    docs = get_windows_documents_dir()
    candidates = [
        os.path.join(docs, "Escape from Tarkov", "Screenshots"),
        os.path.join(home, "Documents", "Escape from Tarkov", "Screenshots"),
        os.path.join(home, "Documentos", "Escape from Tarkov", "Screenshots"),
        os.path.join(home, "OneDrive", "Documents", "Escape from Tarkov", "Screenshots"),
        os.path.join(home, "OneDrive", "Documentos", "Escape from Tarkov", "Screenshots"),
    ]
    for path in candidates:
        if os.path.isdir(path):
            return path
    return candidates[0]


def save_screenshots_folder(folder_path):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump({"screenshots_folder": folder_path.strip()}, f, indent=2)


def get_latest_live_position():
    folder = detect_screenshots_folder()
    if not os.path.isdir(folder):
        return {"found": False, "folder": folder, "folderExists": False}

    latest_file = None
    latest_mtime = -1.0
    latest_match = None

    try:
        for entry in os.scandir(folder):
            if not entry.is_file():
                continue
            name_lower = entry.name.lower()
            if not (name_lower.endswith(".png") or name_lower.endswith(".jpg")):
                continue
            m = SHOT_RE.search(entry.name)
            if not m:
                continue
            mtime = entry.stat().st_mtime
            if mtime > latest_mtime:
                latest_mtime = mtime
                latest_file = entry.name
                latest_match = m
    except Exception as e:
        return {"found": False, "folder": folder, "folderExists": True, "error": str(e)}

    if not latest_match:
        return {"found": False, "folder": folder, "folderExists": True}

    x, y, z, qx, qy, qz, qw = [float(v) for v in latest_match.groups()]
    # Cuaternión de Unity a ángulo de mirada horizontal (yaw en grados)
    s = 2.0 * (qw * qy + qx * qz)
    c = 1.0 - 2.0 * (qy * qy + qz * qz)
    yaw = math.degrees(math.atan2(s, c)) % 360.0

    return {
        "found": True,
        "folder": folder,
        "folderExists": True,
        "filename": latest_file,
        "mtime": latest_mtime,
        "pos": {"x": x, "y": y, "z": z},
        "yaw": round(yaw, 2),
    }


class RouterHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        # Silenciar el spam del polling de live-position en la consola
        if args and isinstance(args[0], str) and "/api/live-position" in args[0]:
            return
        super().log_message(format, *args)

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/api/live-position":
            self.send_json(get_latest_live_position())
            return

        if parsed.path == "/api/config":
            folder = detect_screenshots_folder()
            self.send_json({"screenshots_folder": folder, "exists": os.path.isdir(folder)})
            return

        if parsed.path == "/api/proxy-svg":
            qs = urllib.parse.parse_qs(parsed.query)
            url = (qs.get("url") or [""])[0]
            if not url.startswith(ALLOWED_SVG_PREFIXES):
                self.send_json({"error": "URL no permitida"}, status=403)
                return

            if url in SVG_CACHE:
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(SVG_CACHE[url])
                return

            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0"},
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = resp.read()
                    SVG_CACHE[url] = data
                    self.send_response(200)
                    self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                    self.send_header("Cache-Control", "public, max-age=3600")
                    self.end_headers()
                    self.wfile.write(data)
            except Exception as e:
                self.send_json({"error": str(e)}, status=502)
            return

        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/config":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                folder = data.get("screenshots_folder", "").strip()
                save_screenshots_folder(folder)
                self.send_json({"ok": True, "screenshots_folder": folder, "exists": os.path.isdir(folder)})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, status=400)
            return

        self.send_response(404)
        self.end_headers()


class ReusableThreadingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True


if __name__ == "__main__":
    folder = detect_screenshots_folder()
    print(f"Tarkov Quest Router PRO listo en: http://localhost:{PORT}")
    print(f"Carpeta de capturas detectada: {folder} ({'OK' if os.path.isdir(folder) else 'NO ENCONTRADA'})")
    with ReusableThreadingServer(("", PORT), RouterHandler) as httpd:
        httpd.serve_forever()