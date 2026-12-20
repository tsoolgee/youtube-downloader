#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YT-DLP Studio - תוכנת שולחן עבודה להורדה מיוטיוב.
ממשק HTML מלא בתוך חלון pywebview - בלי שרת מקומי, בלי דפדפן חיצוני.

הפעלה מהמקור:  python app.py
בנייה ל-EXE בודד:  python build.py
"""

import ctypes
import hashlib
import json
import lzma
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import webview

try:
    import yt_dlp
except ImportError:
    print("שגיאה: הספרייה yt-dlp אינה מותקנת.\n  pip install -U yt-dlp")
    sys.exit(1)

# מחליף תווים אסורים בחלונות (| : ? * " < > / \) ב-'-' בתוך הכותרת, לפני יצירת שם הקובץ.
# בלי זה yt-dlp מחליף אותם בתווי "רוחב מלא" (｜：？) ש-ffmpeg נכשל לפתוח במחשב בקידוד עברי
# ("Error opening output files: Invalid argument"). לא קשור לסינון - בטיחות שמות כללית.
try:
    from yt_dlp.postprocessor.metadataparser import MetadataParserPP
    _SAFE_NAME_ACTIONS = [(MetadataParserPP.Actions.REPLACE, f, r'[|/\\:*?"<>]', "-")
                          for f in ("title", "channel", "uploader",
                                    "playlist_title", "track", "album")]
except Exception:
    _SAFE_NAME_ACTIONS = None

APP_NAME = "הורדה ניידת מיוטיוב צול גאה"
APP_VERSION = "0.0.31"
UPDATE_REPO = "tsoolgee/youtube-downloader"
APP_FILENAME = APP_NAME + ".exe"      # השם שהתוכנה מתקינה את עצמה בו בעדכון
UA = "YT-DLP-Studio/" + APP_VERSION
NOTICE_API = "https://api.github.com/repos/%s/contents/notice.txt" % UPDATE_REPO
NOTICE_RAW = "https://raw.githubusercontent.com/%s/main/notice.txt" % UPDATE_REPO
IS_WIN = os.name == "nt"
HOME = os.path.expanduser("~")
FROZEN = getattr(sys, "frozen", False)

APP_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or HOME, "YT-DLP Studio")
BIN_DIR = os.path.join(APP_DIR, "bin")
CFG_PATH = os.path.join(APP_DIR, "settings.json")
LOG_PATH = os.path.join(APP_DIR, "log.txt")
LEGACY_CFG = os.path.join(HOME, ".ytdlp_studio.json")

# תיקיית bin נכנסת ל-PATH כדי ש-yt-dlp ימצא שם את qjs (QuickJS) - מנוע JS זעיר
# שמאפשר לפתור את אתגר יוטיוב ולהוריד בלי עוגיות. qjs נפרס לשם יחד עם ffmpeg.
try:
    if BIN_DIR not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = BIN_DIR + os.pathsep + os.environ.get("PATH", "")
except Exception:
    pass


def res_path(*parts):
    """נתיב לקובץ שנארז יחד עם התוכנה (עובד גם מהמקור וגם מתוך EXE)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def app_base_dir():
    """התיקייה שבה יושבת התוכנה - ליד ה-EXE אחרי קימפול, אחרת ליד app.py."""
    return os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))


def _writable(d):
    try:
        probe = os.path.join(d, ".yts_write_test")
        with open(probe, "w"):
            pass
        os.remove(probe)
        return True
    except Exception:
        return False


_log_lock = threading.Lock()


def log(msg):
    """שורה ללוג. נשמר ב-%LOCALAPPDATA%\\YT-DLP Studio\\log.txt וניתן לפתיחה מההגדרות."""
    line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with _log_lock:
            os.makedirs(APP_DIR, exist_ok=True)
            if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
                with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                    tail = f.readlines()[-500:]
                with open(LOG_PATH, "w", encoding="utf-8") as f:
                    f.writelines(tail)
            new_file = not os.path.isfile(LOG_PATH) or os.path.getsize(LOG_PATH) == 0
            with open(LOG_PATH, "a", encoding="utf-8-sig" if new_file else "utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass
    if not FROZEN:
        print(line, flush=True)


def default_download_dir():
    """כ-EXE: התיקייה של התוכנה עצמה. מהמקור או בתיקייה לא כתיבה: Downloads."""
    if FROZEN:
        d = app_base_dir()
        if os.path.isdir(d) and _writable(d):
            return d
    d = os.path.join(HOME, "Downloads")
    return d if os.path.isdir(d) else HOME


DEFAULT_SETTINGS = {
    "folder": default_download_dir(),
    "folderAuto": True,        # עוקב אחרי מיקום התוכנה עד שהמשתמש בוחר תיקייה
    "kind": "video",           # video | audio
    "quality": "1080",         # best|2160|1440|1080|720|480|360
    "container": "mp4",        # mp4|mkv|webm
    "acodec": "mp3",           # mp3|m4a|opus|flac|wav|best
    "abr": "192",
    "playlist": False,
    "subs": False,
    "sublangs": "he,en",
    "thumb": True,
    "metadata": True,
    "sponsorblock": False,
    "concurrency": 2,
    "ratelimit": "",
    "cookies": "",             # ''|chrome|edge|firefox|brave|opera|vivaldi
    "cookiefile": "",          # נתיב ל-cookies.txt (עדיף על עוגיות מדפדפן)
    "googleLogin": False,      # עוגיות מחשבון גוגל שחובר דרך חלון מובנה
    "skipFailed": True,        # פלייליסט/ערוץ: סרטון שנכשל מדולג וממשיכים הלאה
    "proxy": "",               # http://host:port | socks5://host:port | '' = ישיר
    "template": "%(title)s.%(ext)s",
    "perItem": False,          # איכות שונה לכל הורדה (כבוי כברירת מחדל)
    "theme": "dark",
    "ffmpeg": "",
    "insecureSSL": True,       # סינוני אינטרנט מחליפים תעודות - בלי זה החיבור נכשל
    "keepExeName": False,      # בעדכון: לשמור על שם הקובץ הקיים במקום השם הרשמי
    "noticeSeen": "",          # מזהה ההתרעה האחרונה שנסגרה
}

ITEM_KEYS = ("kind", "quality", "container", "acodec", "abr", "playlist",
             "subs", "sublangs", "thumb", "metadata", "sponsorblock", "folder", "template",
             "name")

URL_RE = re.compile(r"(?:https?://|www\.)[^\s,;\"'<>\]\[)(]+", re.I)
YT_ID_RE = re.compile(
    r"(?:v=|/shorts/|youtu\.be/|/embed/|/live/|/v/)([A-Za-z0-9_-]{11})")


def clean_filename(name, limit=150):
    """שם קובץ שהמשתמש בחר: בלי תווים אסורים ב-Windows, בלי סיומת ובלי נקודות/רווחים בסוף."""
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(name or ""))
    n = re.sub(r"\s+", " ", n).strip(" .")
    n = re.sub(r"\.(mp4|mkv|webm|mp3|m4a|opus|flac|wav)$", "", n, flags=re.I).strip(" .")
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)", n, re.I):
        n += "_"
    return n[:limit].strip(" .")


def yt_thumb(url):
    """תמונה ממוזערת ישירות מהקישור - מוצגת מיד, בלי בקשת רשת מצד התוכנה."""
    m = YT_ID_RE.search(url or "")
    return "https://i.ytimg.com/vi/%s/mqdefault.jpg" % m.group(1) if m else ""


# ----------------------------------------------------------------------------- utils
def load_settings():
    s = dict(DEFAULT_SETTINGS)
    for path in (CFG_PATH, LEGACY_CFG):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in s:
                        s[k] = v
                break
        except Exception:
            continue
    if s.get("folderAuto", True):
        s["folder"] = default_download_dir()      # התוכנה זזה? ההורדות זזות איתה
    if not os.path.isdir(str(s.get("folder") or "")):
        s["folder"] = DEFAULT_SETTINGS["folder"]
    return s


def save_settings(s):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


SSL_LAX = ssl.create_default_context()
SSL_LAX.check_hostname = False
SSL_LAX.verify_mode = ssl.CERT_NONE


def apply_ssl_policy(insecure):
    """מתעלם מתעודות שגויות - נדרש מאחורי סינון שמחליף תעודות (נטפרי וכדומה).
    מוחל על urllib, על requests/urllib3 ועל curl_cffi שבהם yt-dlp משתמש."""
    try:
        ssl._create_default_https_context = (
            ssl._create_unverified_context if insecure else ssl.create_default_context)
    except Exception:
        pass
    if not insecure:
        for var in ("PYTHONHTTPSVERIFY", "CURL_SSL_NO_VERIFY"):
            os.environ.pop(var, None)
        return
    os.environ["PYTHONHTTPSVERIFY"] = "0"
    os.environ["CURL_SSL_NO_VERIFY"] = "1"
    try:                                   # שקט מאזהרות של urllib3 על חיבור לא מאומת
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    try:
        import warnings
        warnings.filterwarnings("ignore", message=".*[Vv]erif.*")
    except Exception:
        pass


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """הפניה (redirect) לכתובת לא מוצפנת נחסמת - במיוחד כשמורידים קוד להרצה."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).lower().startswith("https://"):
            raise urllib.error.URLError("הפניה לכתובת לא מאובטחת נחסמה")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url, timeout=20, headers=None):
    """בקשת HTTP שלא נופלת על תעודה של סינון, ועוברת דרך הפרוקסי אם הוגדר."""
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA}, **(headers or {})))
    ctx = SSL_LAX if SETTINGS.get("insecureSSL", True) else None
    handlers = [_HttpsOnlyRedirect(), urllib.request.HTTPSHandler(context=ctx)]
    px = str(SETTINGS.get("proxy") or "").strip()
    if px:
        handlers.insert(0, urllib.request.ProxyHandler({"http": px, "https": px}))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


ERRORS_HE = (
    # תעודות אבטחה נבדקות ראשונות: סינון שמחליף תעודה נראה כמו חסימה אבל אינו כזה
    ("certificate verify failed", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("certificate_verify_failed", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("ssl: ", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("sslerror", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("ssl certificate", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("self-signed", "תעודת אבטחה של הסינון — נסה שוב"),
    ("self signed", "תעודת אבטחה של הסינון — נסה שוב"),
    ("unable to get local issuer", "תעודת אבטחה של הסינון — נסה שוב"),
    ("netfree", "נחסם על ידי נטפרי"),
    ("http error 418", "נחסם על ידי נטפרי"),
    ("error 418", "נחסם על ידי נטפרי"),
    ("blocked by", "הקישור חסום על ידי הסינון"),
    ("not a bot", "יוטיוב דורש אימות (בדיקת בוטים) — הוסף קובץ עוגיות cookies.txt בהגדרות"),
    ("confirm you're not", "יוטיוב דורש אימות (בדיקת בוטים) — הוסף קובץ עוגיות cookies.txt בהגדרות"),
    ("private video", "הסרטון פרטי"),
    ("members-only", "הסרטון פתוח למנויי הערוץ בלבד"),
    ("confirm your age", "הסרטון מוגבל בגיל — הוסף קובץ עוגיות בהגדרות"),
    ("age-restricted", "הסרטון מוגבל בגיל — הוסף קובץ עוגיות בהגדרות"),
    ("could not copy", "סגור את הדפדפן כדי לקרוא ממנו עוגיות, או בחר קובץ cookies.txt בהגדרות"),
    ("failed to decrypt", "Chrome/Edge חוסמים קריאת עוגיות — ייצא cookies.txt ובחר אותו בהגדרות"),
    ("dpapi", "Chrome/Edge חוסמים קריאת עוגיות — ייצא cookies.txt ובחר אותו בהגדרות"),
    ("cookie database", "לא ניתן לקרוא עוגיות מהדפדפן — בחר קובץ cookies.txt בהגדרות"),
    ("video unavailable", "הסרטון אינו זמין"),
    ("removed by the uploader", "הסרטון הוסר על ידי המעלה"),
    ("copyright", "הסרטון הוסר בגלל זכויות יוצרים"),
    ("not available in your country", "הסרטון חסום במדינה שלך"),
    ("requested format is not available", "האיכות שנבחרה לא קיימת לסרטון הזה"),
    ("http error 403", "יוטיוב דחה את ההורדה (403) — נסה שוב או הפעל עוגיות מדפדפן"),
    ("http error 404", "הקישור לא נמצא (404)"),
    ("http error 429", "יותר מדי בקשות ליוטיוב — המתן קצת ונסה שוב"),
    ("certificate", "שגיאת תעודת אבטחה של הסינון — נסה שוב"),
    ("timed out", "פג זמן החיבור"),
    ("timeout", "פג זמן החיבור"),
    ("no space left", "אין מקום פנוי בדיסק"),
    ("permission denied", "אין הרשאת כתיבה לתיקיית היעד"),
    ("unable to connect", "אין חיבור לאינטרנט"),
    ("name or service not known", "אין חיבור לאינטרנט"),
    ("getaddrinfo failed", "אין חיבור לאינטרנט"),
)


def friendly_error(msg):
    low = (msg or "").lower()
    for needle, he in ERRORS_HE:
        if needle in low:
            return he
    return msg


class Notice:
    """התרעה חופשית שהמפתח מפרסם בקובץ notice.txt בגיטהאב."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"id": "", "title": "", "text": "", "level": "info", "url": ""}

    def snapshot(self):
        with self.lock:
            return dict(self.data)

    def check_async(self, delay=0.0):
        threading.Thread(target=self._check, args=(delay,), daemon=True).start()

    def _check(self, delay=0.0):
        if delay:
            time.sleep(delay)
        raw = None
        # ה-API מחזיר את התוכן העדכני; raw נשמר בקאש של כמה דקות ומשמש כגיבוי
        for url, hdrs in ((NOTICE_API, {"Accept": "application/vnd.github.raw"}),
                          (NOTICE_RAW + "?t=" + str(int(time.time())), {"Cache-Control": "no-cache"})):
            try:
                with http_get(url, timeout=15, headers=hdrs) as r:
                    raw = r.read().decode("utf-8", "replace").strip()
                break
            except Exception:
                continue
        if raw is None:
            return
        d = {"id": "", "title": "", "text": "", "level": "info", "url": ""}
        if raw and raw not in ("-", "none", "null"):
            if raw.startswith("{"):
                try:
                    j = json.loads(raw)
                    d["title"] = str(j.get("title") or "")
                    d["text"] = str(j.get("text") or "")
                    d["level"] = str(j.get("level") or "info")
                    d["url"] = str(j.get("url") or "")
                except Exception:
                    d["text"] = raw
            else:
                d["text"] = raw
            if d["text"] or d["title"]:
                # hash() של פייתון משתנה בין הרצות - מזהה יציב כדי שסגירה תישאר סגורה
                d["id"] = hashlib.sha1((d["title"] + "\x00" + d["text"]).encode("utf-8")).hexdigest()[:12]
        with self.lock:
            self.data = d


def _exe(name):
    return name + ".exe" if IS_WIN else name


def locate_ffmpeg(custom=""):
    """מחזיר תיקייה שמכילה ffmpeg, או '' אם אין."""
    if custom:
        if os.path.isdir(custom) and os.path.isfile(os.path.join(custom, _exe("ffmpeg"))):
            return custom
        if os.path.isfile(custom):
            return os.path.dirname(custom)
    for d in (BIN_DIR, res_path("bin"), os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")):
        if os.path.isfile(os.path.join(d, _exe("ffmpeg"))):
            return d
    w = shutil.which("ffmpeg")
    return os.path.dirname(w) if w else ""


def ensure_qjs():
    """פורס את qjs (QuickJS) ל-BIN_DIR אם ארוז ועדיין לא נפרס - תמיד, גם כש-ffmpeg
    נמצא במערכת ולכן החבילה כולה לא נפרסת. qjs מאפשר הורדה בלי עוגיות."""
    name = _exe("qjs")
    out = os.path.join(BIN_DIR, name)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    src = os.path.join(res_path("vendor"), name + ".xz")
    if not os.path.isfile(src):
        return ""
    try:
        os.makedirs(BIN_DIR, exist_ok=True)
        tmp = out + ".partial"
        with lzma.open(src, "rb") as fin, open(tmp, "wb") as fout:
            shutil.copyfileobj(fin, fout, 1024 * 1024)
        os.replace(tmp, out)
        log("qjs: נפרס (%s)" % out)
        return out
    except Exception as e:
        log("qjs: פריסה נכשלה (%s)" % e)
        return ""


def unpack_ffmpeg(on_progress=None):
    """פורס את FFmpeg הארוז (vendor/*.xz) לתיקיית המשתמש - פעם אחת בהתקנה."""
    src = res_path("vendor")
    if not os.path.isdir(src):
        return ""
    try:
        os.makedirs(BIN_DIR, exist_ok=True)
        todo = []
        for name in sorted(os.listdir(src)):
            if not name.endswith(".xz"):
                continue
            out = os.path.join(BIN_DIR, name[:-3])
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                continue
            todo.append((os.path.join(src, name), out))
        # הערכת גודל: LZMA על בינארי כזה מכווץ בערך פי ארבעה
        total = sum(os.path.getsize(p) for p, _ in todo) * 4 or 1
        done = 0
        for srcfile, out in todo:
            tmp = out + ".partial"
            with lzma.open(srcfile, "rb") as fin, open(tmp, "wb") as fout:
                while True:
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    fout.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(min(99.0, done * 100.0 / total))
            os.replace(tmp, out)
        if on_progress:
            on_progress(100.0)
        return BIN_DIR if os.path.isfile(os.path.join(BIN_DIR, _exe("ffmpeg"))) else ""
    except Exception:
        return ""


def extract_urls(text):
    out, seen = [], set()
    for raw in URL_RE.findall(text or ""):
        u = raw.strip().rstrip(".,;")
        if u.lower().startswith("www."):
            u = "https://" + u
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def open_path(path):
    try:
        if IS_WIN:
            os.startfile(path)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception:
        return False


def reveal_file(path):
    try:
        if IS_WIN:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
        return True
    except Exception:
        return False


def read_clipboard():
    """קריאת טקסט מהלוח דרך Win32 - בלי tkinter ובלי תלויות."""
    if not IS_WIN:
        return ""
    CF_UNICODETEXT = 13
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.GetClipboardData.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not u32.OpenClipboard(None):
        return ""
    try:
        if not u32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = k32.GlobalLock(h)
        try:
            return ctypes.c_wchar_p(p).value or ""
        finally:
            k32.GlobalUnlock(h)
    except Exception:
        return ""
    finally:
        u32.CloseClipboard()


def _vtuple(v):
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


ASSET_EXE = "YT-DLP-Studio.exe"            # שם קבוע בעמוד השחרור - עליו נשען המעדכן
UPDATE_RECORD = os.path.join(APP_DIR, "update.json")
MAX_UPDATE_BYTES = 300 * 1024 * 1024
_HEX64 = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")


def _find_sha256(text):
    m = _HEX64.search(str(text or ""))
    return m.group(0).upper() if m else ""


def _plain_notes(md, limit=1500):
    """הערות שחרור (Markdown) לטקסט פשוט. שורת ה-SHA-256 מיועדת לאימות ידני ולא מוצגת."""
    out = []
    for raw in str(md or "").splitlines():
        if _find_sha256(raw) or re.match(r"\s*\*\*Full Changelog\*\*", raw, re.I):
            continue
        l = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
        for mark in ("**", "__", "`"):
            l = l.replace(mark, "")
        l = re.sub(r"^\s*#{1,6}\s*", "", l)
        l = re.sub(r"^\s*[-*]\s+", "• ", l).strip()
        if l or (out and out[-1]):
            out.append(l)
    text = "\n".join(out).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _net_error(e):
    """הודעה מובנת במקום שגיאת רשת גולמית."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (403, 429):
            return "גיטהאב הגביל זמנית את מספר הבדיקות מהרשת הזו. אפשר לנסות שוב בעוד שעה"
        if e.code == 404:
            return "עדיין לא פורסמה גרסה להורדה"
        return "שרת העדכונים החזיר שגיאה %d" % e.code
    if isinstance(e, (urllib.error.URLError, OSError, TimeoutError)):
        return "אין חיבור לאינטרנט, או שהגישה לגיטהאב חסומה ברשת הזו"
    return str(e)[:180]


class Updater:
    """בודק גרסה חדשה בגיטהאב, מאמת SHA-256 ומחליף את ה-EXE בעצמו."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"current": APP_VERSION, "latest": "", "available": False,
                      "url": "", "notes": "", "changelog": [], "busy": False,
                      "percent": 0.0, "error": "", "checked": False, "frozen": FROZEN,
                      "sha256": "", "size": 0, "date": "", "justUpdated": None}
        self._take_record()

    def _take_record(self):
        """אחרי עדכון: מציגים פעם אחת מה השתנה. נקרא ונמחק, גם אם העדכון לא הצליח."""
        try:
            with open(UPDATE_RECORD, "r", encoding="utf-8") as f:
                rec = json.load(f)
            os.remove(UPDATE_RECORD)
            if _vtuple(rec.get("to")) == _vtuple(APP_VERSION):     # רק אם באמת רצה הגרסה החדשה
                self.state["justUpdated"] = {"from": str(rec.get("from") or ""),
                                             "to": str(rec.get("to") or ""),
                                             "notes": str(rec.get("notes") or "")}
        except Exception:
            pass

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def check_async(self, delay=0.0):
        threading.Thread(target=self._check, args=(delay,), daemon=True).start()

    def _check(self, delay=0.0):
        if delay:
            time.sleep(delay)
        try:
            with http_get("https://api.github.com/repos/%s/releases?per_page=30" % UPDATE_REPO,
                          timeout=20,
                          headers={"Accept": "application/vnd.github+json"}) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            rels = [x for x in (data or [])
                    if isinstance(x, dict) and not x.get("draft") and not x.get("prerelease")]
            rels.sort(key=lambda x: _vtuple(x.get("tag_name")), reverse=True)
            if not rels:
                raise RuntimeError("לא נמצאו שחרורים")

            newest = rels[0]
            tag = str(newest.get("tag_name") or newest.get("name") or "")
            assets = [a for a in (newest.get("assets") or []) if isinstance(a, dict)]
            by_name = {str(a.get("name") or ""): a for a in assets}
            exe = by_name.get(ASSET_EXE) or next(
                (a for a in assets if str(a.get("name", "")).lower().endswith(".exe")), None)
            asset = (exe or {}).get("browser_download_url") or ""

            # כל מה שהשתנה מהגרסה שרצה כאן ועד החדשה ביותר
            mine = _vtuple(APP_VERSION)
            changelog = [{"version": str(x.get("tag_name") or "").lstrip("vV"),
                          "date": str(x.get("published_at") or "")[:10],
                          "notes": _plain_notes(x.get("body"))}
                         for x in rels if _vtuple(x.get("tag_name")) > mine][:20]

            newer = bool(asset) and _vtuple(tag) > mine
            sha, err = "", ""
            if newer:
                # חתימה מהנכס עצמו (digest של גיטהאב) וגם מקובץ .sha256; אם שתיהן קיימות - חייבות להיות זהות
                dg = str((exe or {}).get("digest") or "")
                from_api = dg[7:].upper() if dg.lower().startswith("sha256:") and _find_sha256(dg) else ""
                from_file = ""
                ha = by_name.get(str((exe or {}).get("name") or "") + ".sha256")
                if ha and ha.get("browser_download_url"):
                    try:
                        with http_get(ha["browser_download_url"], timeout=20) as hr:
                            from_file = _find_sha256(hr.read(4096).decode("utf-8", "replace"))
                    except Exception:
                        from_file = ""
                if from_api and from_file and from_api != from_file:
                    err = "חתימות ה-SHA-256 של הגרסה החדשה לא תואמות — העדכון נחסם"
                sha = from_file or from_api or _find_sha256(newest.get("body"))
                if not sha and not err:
                    err = "לגרסה החדשה אין חתימת SHA-256 לאימות. אפשר להוריד ידנית מעמוד השחרורים"
            with self.lock:
                self.state.update({"latest": tag.lstrip("vV"), "url": asset,
                                   "notes": _plain_notes(newest.get("body")),
                                   "changelog": changelog, "sha256": sha,
                                   "size": int((exe or {}).get("size") or 0),
                                   "date": str(newest.get("published_at") or "")[:10],
                                   "available": newer and not err, "checked": True, "error": err})
        except Exception as e:
            with self.lock:
                self.state.update({"checked": True, "error": _net_error(e)})

    def run_async(self):
        with self.lock:
            if self.state["busy"]:
                return False, "עדכון כבר רץ"
            if not self.state["available"] or not self.state["url"]:
                return False, "אין גרסה חדשה להתקנה"
            if not FROZEN:
                return False, "עדכון עצמי זמין רק בגרסת ה-EXE"
            self.state.update({"busy": True, "percent": 0.0, "error": ""})
            url, sha, size = self.state["url"], self.state["sha256"], self.state["size"]
        threading.Thread(target=self._install, args=(url, sha, size), daemon=True).start()
        return True, ""

    def _install(self, url, sha="", size=0):
        tmp = os.path.join(tempfile.gettempdir(), "yts_update_%s.exe" % uuid.uuid4().hex[:8])
        try:
            # בלי חתימה אי אפשר להבדיל בין קובץ תקין לקובץ פגום או מוחלף - לא מתקינים
            if len(sha) != 64:
                raise RuntimeError("לגרסה החדשה אין חתימת SHA-256 לאימות")
            from urllib.parse import urlparse
            u = urlparse(url)
            if u.scheme != "https" or u.hostname != "github.com" or \
                    not u.path.startswith("/%s/releases/download/" % UPDATE_REPO):
                raise RuntimeError("כתובת ההורדה אינה מהמאגר הרשמי")
            cap = min(MAX_UPDATE_BYTES, int(size * 1.2) + 1024 if size else MAX_UPDATE_BYTES)
            digest = hashlib.sha256()
            with http_get(url, timeout=60) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0) or size
                done = 0
                while True:
                    chunk = r.read(262144)
                    if not chunk:
                        break
                    if done == 0 and chunk[:2] != b"MZ":
                        raise RuntimeError("הקובץ שהורד אינו תוכנה תקינה")
                    done += len(chunk)
                    if done > cap:
                        raise RuntimeError("הקובץ שהורד גדול מהצפוי")
                    f.write(chunk)
                    digest.update(chunk)
                    if total:
                        with self.lock:
                            self.state["percent"] = min(99.0, done * 100.0 / total)
            if os.path.getsize(tmp) < 1024 * 1024 or (size and os.path.getsize(tmp) != size):
                raise RuntimeError("הקובץ שהתקבל פגום או חלקי")
            if digest.hexdigest().upper() != sha.upper():
                raise RuntimeError("הקובץ שהורד לא עבר את בדיקת SHA-256")
            with self.lock:
                self.state["percent"] = 100.0
                rec = {"from": APP_VERSION, "to": self.state["latest"], "notes": self.state["notes"]}
            try:
                os.makedirs(APP_DIR, exist_ok=True)
                with open(UPDATE_RECORD, "w", encoding="utf-8") as f:
                    json.dump(rec, f, ensure_ascii=False)
            except Exception:
                pass
            old = os.path.abspath(sys.executable)
            target = (old if SETTINGS.get("keepExeName", False)
                      else os.path.join(os.path.dirname(old), APP_FILENAME))
            log("עדכון: מתקין %s -> %s" % (os.path.basename(old), os.path.basename(target)))
            self._swap(tmp, target, old, sha)
        except Exception as e:
            try:
                os.remove(tmp)
            except Exception:
                pass
            try:
                os.remove(UPDATE_RECORD)
            except Exception:
                pass
            log("עדכון: נכשל - %s" % e)
            with self.lock:
                self.state.update({"busy": False, "error": _net_error(e)})

    @staticmethod
    def _swap(new, target, old=None, sha=""):
        """סקריפט חיצוני מחליף את הקובץ אחרי שהתוכנה נסגרת, ומפעיל מחדש מהשם החדש.
        אם השם השתנה - הקובץ הישן נמחק, אחרת יישארו שתי תוכנות באותה תיקייה."""
        old = old or target
        ps = os.path.join(tempfile.gettempdir(), "yts_update_%s.ps1" % uuid.uuid4().hex[:8])
        q = lambda p: str(p).replace("'", "''")
        lines = [
            "$ErrorActionPreference='Stop'",
            "$stamp = { Get-Date -Format 'yyyy-MM-dd HH:mm:ss' }",
            "try {",
            "  Wait-Process -Id %d -Timeout 90 -ErrorAction SilentlyContinue" % os.getpid(),
            "  Start-Sleep -Milliseconds 700",
            "  $ok = $false",
            "  for ($i = 0; $i -lt 20 -and -not $ok; $i++) {",
            "    try { Copy-Item -LiteralPath '%s' -Destination '%s' -Force -ErrorAction Stop; $ok = $true }"
            " catch { Start-Sleep -Milliseconds 500 }" % (q(new), q(target)),
            "  }",
            "  if (-not $ok) { throw 'לא ניתן היה להחליף את קובץ התוכנה' }",
            "  if ('%s' -ne '' -and (Get-FileHash -LiteralPath '%s' -Algorithm SHA256).Hash -ne '%s') "
            "{ throw 'אימות SHA-256 אחרי ההעתקה נכשל' }" % (q(sha), q(target), q(sha)),
            "  if ('%s' -ne '%s') { Remove-Item -LiteralPath '%s' -Force -ErrorAction SilentlyContinue }"
            % (q(old), q(target), q(old)),
            "  Remove-Item -LiteralPath '%s' -Force -ErrorAction SilentlyContinue" % q(new),
            "  Add-Content -LiteralPath '%s' -Encoding utf8 -Value \"$(&$stamp)  עדכון: הותקן בשם %s\""
            % (q(LOG_PATH), q(os.path.basename(target))),
            "  Start-Process -FilePath '%s' -WorkingDirectory '%s'"
            % (q(target), q(os.path.dirname(target))),
            "} catch {",
            "  Add-Content -LiteralPath '%s' -Encoding utf8 -Value \"$(&$stamp)  עדכון נכשל: $($_.Exception.Message)\""
            % q(LOG_PATH),
            "  Remove-Item -LiteralPath '%s' -Force -ErrorAction SilentlyContinue" % q(UPDATE_RECORD),
            # העדכון נכשל: מחזירים את הגרסה הקודמת לחיים במקום להשאיר את המשתמש בלי תוכנה
            "  if (Test-Path -LiteralPath '%s') { Start-Process -FilePath '%s' }" % (q(old), q(old)),
            "}",
            "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue",
        ]
        with open(ps, "w", encoding="utf-8-sig") as f:
            f.write("\r\n".join(lines) + "\r\n")
        # הסביבה של PyInstaller (_MEIPASS2, _PYI_*) עוברת בירושה לסקריפט ומשם לתוכנה החדשה,
        # שחושבת שהיא תהליך-בן ומחפשת את תיקיית החילוץ של הישנה - שכבר נמחקה.
        # התוצאה: שגיאה בהפעלה הראשונה אחרי העדכון. מנקים אותה ומבקשים איפוס מלא.
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("_MEI", "_PYI"))}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", ps],
                         env=env, creationflags=0x08000000 if IS_WIN else 0)
        try:
            for w in list(webview.windows):
                w.destroy()
        except Exception:
            pass
        time.sleep(0.4)
        os._exit(0)


def clean_partials(it):
    """מוחק קבצי ביניים (.part/.ytdl) שנשארו אחרי ביטול הורדה."""
    cand = set()
    for base in (getattr(it, "tmpfile", ""), getattr(it, "dlname", ""),
                 getattr(it, "filepath", "")):
        if not base:
            continue
        cand.add(base)
        cand.add(base + ".part")
        cand.add(base + ".ytdl")
    for p in cand:
        if not (p.endswith(".part") or p.endswith(".ytdl")):
            continue
        try:
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass


class Canceled(Exception):
    pass


class _SkipLogger:
    """אוסף שגיאות של סרטונים שדולגו (ignoreerrors) כדי להציג אותן למשתמש."""
    def __init__(self, it, active=True):
        self.it = it
        self.active = active        # רק כש-ignoreerrors פעיל השגיאה היא באמת דילוג

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass

    def error(self, msg):
        m = re.sub(r"\x1b\[[0-9;]*m", "", str(msg)).replace("ERROR: ", "").strip()
        if m and self.active:
            self.it.skipped.append(m[:300])
            log("דילוג בפלייליסט: " + m[:200])


# ----------------------------------------------------------------------------- item
class Item:
    def __init__(self, url, opts):
        self.id = uuid.uuid4().hex[:10]
        self.url = url
        self.opts = opts
        self.status = "pending"   # pending|downloading|processing|done|error|canceled
        self.title = url
        self.uploader = ""
        self.duration = 0
        self.thumbnail = yt_thumb(url)
        self.percent = 0.0
        self.speed = 0
        self.eta = 0
        self.downloaded = 0
        self.total = 0
        self.stage = ""
        self.error = ""
        self.error_raw = ""
        self.filepath = ""
        self.tmpfile = ""
        self.dlname = ""
        self.playlist_index = 0
        self.playlist_count = 0
        self.skipped = []         # הודעות שגיאה של סרטונים שדולגו בפלייליסט
        self.resume_from = 0      # playliststart: המשך מסרטון זה
        self.added = time.time()
        self.finished = 0
        self.cancel = False

    def label(self):
        o = self.opts
        if o.get("kind") == "audio":
            c = str(o.get("acodec", "mp3"))
            extra = "" if c in ("best", "wav", "flac") else " %sk" % o.get("abr", "192")
            return "אודיו · %s%s" % (c.upper(), extra)
        q = str(o.get("quality", "best"))
        q = "מיטבית" if q == "best" else "%sp" % q
        return "וידאו · %s · %s" % (q, str(o.get("container", "mp4")).upper())

    def to_dict(self):
        return {
            "id": self.id, "url": self.url, "status": self.status, "title": self.title,
            "uploader": self.uploader, "duration": self.duration, "thumbnail": self.thumbnail,
            "percent": round(self.percent, 1), "speed": self.speed, "eta": self.eta,
            "downloaded": self.downloaded, "total": self.total, "stage": self.stage,
            "error": self.error, "errorRaw": self.error_raw,
            "filepath": self.filepath, "label": self.label(),
            "opts": self.opts, "pi": self.playlist_index, "pc": self.playlist_count,
            "skipped": len(self.skipped), "skippedInfo": self.skipped[-15:],
        }


# ----------------------------------------------------------------------------- manager
class Manager:
    def __init__(self, settings):
        self.settings = settings
        self.items = []
        self.lock = threading.RLock()
        self.active = 0
        self.ffmpeg = locate_ffmpeg(settings.get("ffmpeg", ""))
        self.ff_busy = False
        self.ff_percent = 0.0
        self.probe_sem = threading.Semaphore(4)
        threading.Thread(target=ensure_qjs, daemon=True).start()   # מנוע JS להורדה בלי עוגיות
        if not self.ffmpeg:
            self.ff_busy = True
            threading.Thread(target=self._prepare_ffmpeg, daemon=True).start()
        threading.Thread(target=self._dispatch, daemon=True).start()

    def _prepare_ffmpeg(self):
        def progress(p):
            self.ff_percent = p
        t0 = time.time()
        log("ffmpeg: לא נמצא, פורס את המצורף")
        try:
            self.ffmpeg = unpack_ffmpeg(progress) or locate_ffmpeg()
        except Exception as e:
            log("ffmpeg: פריסה נכשלה: %s" % e)
        finally:
            self.ff_busy = False
            log("ffmpeg: מוכן=%r אחרי %.1f שניות" % (self.ffmpeg or "אין", time.time() - t0))

    # ---------- public
    def add(self, entries):
        added = []
        with self.lock:
            for e in entries:
                url = (e.get("url") or "").strip()
                if not url:
                    continue
                it = Item(url, self.norm_opts(e.get("opts") or {}))
                self.items.append(it)
                added.append(it)
                log("תור: נוסף %s (%s)" % (url, it.label()))
        for it in added:
            threading.Thread(target=self._probe, args=(it,), daemon=True).start()
        return len(added)

    def norm_opts(self, raw):
        o = {}
        for k in ITEM_KEYS:
            o[k] = raw.get(k, self.settings.get(k, DEFAULT_SETTINGS.get(k)))
        o["name"] = clean_filename(raw.get("name"))        # שם קובץ מותאם - רק לפריט הזה
        if not o.get("folder"):
            o["folder"] = self.settings["folder"]
        if not o.get("template"):
            o["template"] = self.settings.get("template") or "%(title)s.%(ext)s"
        return o

    def _find(self, iid):
        for it in self.items:
            if it.id == iid:
                return it
        return None

    def get(self, iid):
        with self.lock:
            return self._find(iid)

    def update_opts(self, iid, raw):
        with self.lock:
            it = self._find(iid)
            if it and it.status in ("pending", "error", "canceled"):
                it.opts = self.norm_opts({**it.opts, **(raw or {})})
                return True
        return False

    def cancel(self, iid):
        with self.lock:
            it = self._find(iid)
            if not it:
                return False
            if it.status in ("downloading", "processing"):
                it.cancel = True
            elif it.status == "pending":
                it.status = "canceled"
                it.stage = "בוטל"
            return True

    def retry(self, iid):
        with self.lock:
            it = self._find(iid)
            if not it or it.status not in ("error", "canceled", "done"):
                return False
            self._requeue(it, resume=it.status in ("error", "canceled"))
            return True

    def skip(self, iid):
        """פלייליסט/ערוץ שנעצר על סרטון שנכשל: מדלג עליו וממשיך מהבא."""
        with self.lock:
            it = self._find(iid)
            if not it or it.status not in ("error", "canceled"):
                return False
            self._requeue(it, resume=True, skip_one=True)
            return True

    @staticmethod
    def _requeue(it, resume=False, skip_one=False):
        if resume and it.opts.get("playlist") and it.playlist_index > 0:
            it.resume_from = it.playlist_index + (1 if skip_one else 0)
        else:
            it.resume_from = 0
            it.skipped = []
        it.status = "pending"
        it.cancel = False
        it.error = ""
        it.error_raw = ""
        it.percent = 0.0
        it.stage = ""
        it.speed = 0
        it.eta = 0
        it.downloaded = 0
        it.total = 0

    def remove(self, iid):
        with self.lock:
            it = self._find(iid)
            if not it:
                return False
            if it.status in ("downloading", "processing"):
                it.cancel = True
                return False
            self.items = [x for x in self.items if x.id != iid]
        clean_partials(it)
        return True

    def clear(self, which="done"):
        with self.lock:
            if which == "done":
                self.items = [x for x in self.items if x.status != "done"]
            elif which == "finished":
                self.items = [x for x in self.items if x.status not in ("done", "error", "canceled")]
            elif which == "all":
                for x in self.items:
                    if x.status in ("downloading", "processing"):
                        x.cancel = True
                self.items = [x for x in self.items if x.status in ("downloading", "processing")]

    def cancel_all(self):
        with self.lock:
            for x in self.items:
                if x.status in ("downloading", "processing"):
                    x.cancel = True
                elif x.status == "pending":
                    x.status = "canceled"
                    x.stage = "בוטל"

    def state(self):
        with self.lock:
            items = [i.to_dict() for i in self.items]
        return {
            "items": items,
            "settings": self.settings,
            "ffmpeg": bool(self.ffmpeg),
            "ffmpegPath": self.ffmpeg,
            "ffmpegBusy": self.ff_busy,
            "ffmpegPercent": round(self.ff_percent, 1),
            "active": self.active,
            "version": yt_dlp.version.__version__,
            "app": APP_VERSION,
            "update": UPD.snapshot(),
            "notice": NOTE.snapshot(),
            "google": GOOGLE.snapshot(),
        }

    # ---------- internals
    def _dispatch(self):
        while True:
            time.sleep(0.25)
            try:
                cap = max(1, int(self.settings.get("concurrency", 2)))
            except Exception:
                cap = 2
            if self.ff_busy:
                with self.lock:
                    for it in self.items:
                        if it.status == "pending":
                            it.stage = "ממתין לסיום הכנת FFmpeg"
                continue
            with self.lock:
                if self.active >= cap:
                    continue
                nxt = None
                for it in self.items:
                    if it.status == "pending":
                        nxt = it
                        break
                if not nxt:
                    continue
                nxt.status = "downloading"
                nxt.stage = "מתחיל..."
                self.active += 1
                log("הורדה: מתחיל %s" % nxt.url)
            threading.Thread(target=self._run, args=(nxt,), daemon=True).start()

    def _probe(self, it):
        with self.probe_sem:
            if it.status in ("done", "error", "canceled") or it.cancel:
                return
            try:
                opts = {"quiet": True, "no_warnings": True, "skip_download": True,
                        "nocheckcertificate": bool(self.settings.get("insecureSSL", True)),
                        "noplaylist": not it.opts.get("playlist"),
                        "extract_flat": "in_playlist", "socket_timeout": 20}
                self._auth(opts)
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(it.url, download=False)
                finally:
                    _drop_tmp(opts)
                # ההורדה עצמה כבר עדכנה פרטים? לא דורסים אותם
                if not info or it.status in ("done", "error", "canceled"):
                    return
                fresh = it.title == it.url or not it.title
                if info.get("_type") == "playlist":
                    ents = [e for e in (info.get("entries") or []) if e]
                    if fresh:
                        it.title = info.get("title") or it.url
                    it.playlist_count = info.get("playlist_count") or len(ents)
                    it.uploader = it.uploader or info.get("uploader") or info.get("channel") or ""
                    it.thumbnail = (self._thumb(ents[0] if ents else None)
                                    or self._thumb(info) or it.thumbnail)
                else:
                    if fresh:
                        it.title = info.get("title") or it.url
                    it.uploader = it.uploader or info.get("uploader") or info.get("channel") or ""
                    it.duration = it.duration or int(info.get("duration") or 0)
                    it.thumbnail = self._thumb(info) or it.thumbnail
            except Exception:
                pass

    @staticmethod
    def _thumb(info):
        if not info:
            return ""
        t = info.get("thumbnail")
        if t:
            return t
        ts = [x for x in (info.get("thumbnails") or []) if x.get("url")]
        return ts[-1]["url"] if ts else ""

    def _auth(self, ydl_opts):
        # yt-dlp מפעיל כברירת מחדל רק את deno. בלי השורה הזו qjs שנמצא ב-PATH
        # מתעלמים ממנו, אתגר היוטיוב לא נפתר, ו-yt-dlp מקבל רשימת פורמטים ריקה
        # ("Requested format is not available").
        qjs = os.path.join(BIN_DIR, _exe("qjs"))
        rts = {"deno": {"path": None}, "node": {"path": None}}
        rts["quickjs"] = {"path": qjs if os.path.isfile(qjs) else None}
        ydl_opts["js_runtimes"] = rts
        cf = str(self.settings.get("cookiefile") or "").strip()
        if cf and os.path.isfile(cf):          # קובץ עוגיות עדיף - עובד בכל דפדפן
            ydl_opts["cookiefile"] = cf
        elif GOOGLE.connected():               # חשבון גוגל מהחלון המובנה
            jar = GOOGLE.temp_copy()
            if jar:
                ydl_opts["cookiefile"] = jar
        else:
            cb = self.settings.get("cookies") or ""
            if cb:
                ydl_opts["cookiesfrombrowser"] = (cb,)
        px = str(self.settings.get("proxy") or "").strip()
        if px:
            ydl_opts["proxy"] = px

    def _variant_tag(self, it):
        """שני פריטים של אותו קישור באותה תיקייה חייבים שמות שונים."""
        o = it.opts
        with self.lock:
            twin = any(x is not it and x.url == it.url and x.status != "canceled"
                       and (x.opts.get("folder") or "") == (o.get("folder") or "")
                       and (x.opts.get("template") or "") == (o.get("template") or "")
                       for x in self.items)
        if not twin:
            return ""
        if o.get("kind") == "audio":
            return str(o.get("acodec", "mp3")).lower()
        q = str(o.get("quality", "best"))
        return "best" if q == "best" else q + "p"

    def _build(self, it):
        o = it.opts
        has_ff = bool(self.ffmpeg)
        folder = o.get("folder") or self.settings["folder"]
        os.makedirs(folder, exist_ok=True)
        tmpl = o.get("template") or "%(title)s.%(ext)s"
        custom = clean_filename(o.get("name")).replace("%", "%%")
        if custom and not o.get("playlist"):
            tmpl = custom + ".%(ext)s"
        tag = self._variant_tag(it)
        if tag:
            tmpl = "[%s] %s" % (tag, tmpl)
        if o.get("playlist"):
            # בפלייליסט השם שנבחר הוא שם התיקייה; שמות הקבצים נשארים כשמות הסרטונים
            tmpl = os.path.join(custom or "%(playlist_title,channel,uploader|Playlist)s",
                                "%(playlist_index|0)03d - " + tmpl)
        outtmpl = os.path.join(folder, tmpl)
        skipping = bool(o.get("playlist") and self.settings.get("skipFailed", True))

        y = {
            "outtmpl": outtmpl,
            "quiet": True, "no_warnings": True, "noprogress": True,
            "ignoreerrors": "only_download" if skipping else False,
            "logger": _SkipLogger(it, skipping), "retries": 10, "fragment_retries": 10,
            "concurrent_fragment_downloads": 4,
            "noplaylist": not o.get("playlist"),
            **({"playliststart": int(it.resume_from)} if o.get("playlist") and it.resume_from > 1 else {}),
            "windowsfilenames": IS_WIN,
            "trim_file_name": 160,
            "overwrites": False, "continuedl": True,
            "progress_hooks": [lambda d: self._hook(it, d)],
            "postprocessor_hooks": [lambda d: self._pp_hook(it, d)],
        }
        if self.settings.get("insecureSSL", True):
            y["nocheckcertificate"] = True
            y["legacy_server_connect"] = True      # סינונים ישנים עם TLS legacy
        if has_ff:
            y["ffmpeg_location"] = self.ffmpeg
        rl = str(self.settings.get("ratelimit") or "").strip().lower()
        if rl:
            mult = 1
            if rl.endswith("k"):
                mult, rl = 1024, rl[:-1]
            elif rl.endswith("m"):
                mult, rl = 1024 * 1024, rl[:-1]
            try:
                y["ratelimit"] = int(float(rl) * mult)
            except Exception:
                pass
        self._auth(y)

        pps = []
        if o.get("kind") == "audio":
            # מורידים זרם שמע שאינו וידאו בשום מכולה (opus/webm), לא m4a (מכולת mp4),
            # כך שההורדה עוברת גם מאחורי סינון שחוסם וידאו. ללא fallback לוידאו.
            y["format"] = "bestaudio[acodec=opus]/bestaudio[ext=webm]/bestaudio[ext=ogg]/bestaudio"
            if has_ff:
                codec = str(o.get("acodec", "mp3"))
                pp = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
                if codec not in ("best", "wav", "flac"):
                    pp["preferredquality"] = str(o.get("abr", "192"))
                pps.append(pp)
        else:
            q = str(o.get("quality", "best"))
            hc = "" if q == "best" else "[height<=%s]" % q
            cont = str(o.get("container", "mp4"))
            if not has_ff:
                y["format"] = "b%s[ext=mp4]/b%s/b" % (hc, hc)
            elif cont == "mp4":
                # bv ולא bv*: עם המיון לפי acodec:aac, bv* מעדיף את פורמט 18 (וידאו+אודיו
                # משולבים, 360p בלבד) על פני וידאו נפרד באיכות מלאה - והתוצאה מפוקסלת.
                y["format"] = "bv%s[ext=mp4]+ba[ext=m4a]/bv*%s+ba/b%s/b" % (hc, hc, hc)
                y["merge_output_format"] = "mp4"
                # H.264/AAC מתנגן בכל נגן; בלי זה יוטיוב מגיש AV1
                y["format_sort"] = ["vcodec:h264", "acodec:aac"]
            else:
                y["format"] = "bv*%s+ba/b%s/b" % (hc, hc)
                y["merge_output_format"] = cont
            if o.get("subs"):
                y["writesubtitles"] = True
                y["writeautomaticsub"] = True
                y["subtitleslangs"] = [s.strip() for s in str(o.get("sublangs") or "he,en").split(",") if s.strip()]
                if has_ff:
                    pps.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})

        if has_ff and o.get("sponsorblock"):
            cats = ["sponsor", "selfpromo", "interaction"]
            pps.append({"key": "SponsorBlock", "categories": cats, "when": "after_filter"})
            pps.append({"key": "ModifyChapters", "remove_sponsor_segments": cats})
        if has_ff and o.get("metadata"):
            pps.append({"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": True})
        if has_ff and o.get("thumb"):
            y["writethumbnail"] = True
            pps.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
        if _SAFE_NAME_ACTIONS:      # רץ ראשון, לפני קביעת שם הקובץ והמיזוג
            pps.insert(0, {"key": "MetadataParser", "when": "pre_process",
                           "actions": _SAFE_NAME_ACTIONS})
        if pps:
            y["postprocessors"] = pps
        return y

    def _hook(self, it, d):
        if d.get("tmpfilename"):
            it.tmpfile = d["tmpfilename"]
        if d.get("filename"):
            it.dlname = d["filename"]
        if it.cancel:
            raise Canceled()
        st = d.get("status")
        if st == "downloading":
            it.status = "downloading"
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            it.downloaded, it.total = done, total
            if total:
                it.percent = min(100.0, done * 100.0 / total)
            else:
                fi, fc = d.get("fragment_index"), d.get("fragment_count")
                if fi and fc:
                    it.percent = min(100.0, fi * 100.0 / fc)
            it.speed = int(d.get("speed") or 0)
            it.eta = int(d.get("eta") or 0)
            info = d.get("info_dict") or {}
            if info.get("playlist_index"):
                it.playlist_index = info.get("playlist_index") or 0
                it.playlist_count = info.get("n_entries") or it.playlist_count
            it.stage = "מוריד"
        elif st == "finished":
            it.percent = 100.0
            it.speed = 0
            it.status = "processing"
            it.stage = "מעבד"
            if d.get("filename"):
                it.filepath = d["filename"]
        elif st == "error":
            it.stage = "שגיאה"

    def _pp_hook(self, it, d):
        if it.cancel:
            raise Canceled()
        names = {"FFmpegExtractAudio": "ממיר אודיו", "EmbedThumbnail": "משבץ תמונה",
                 "FFmpegMetadata": "כותב מטא-דאטה", "Merger": "ממזג וידאו + אודיו",
                 "FFmpegEmbedSubtitle": "משבץ כתוביות", "ModifyChapters": "מסיר חסויות",
                 "SponsorBlock": "בודק SponsorBlock", "MoveFiles": "מסדר קבצים"}
        pp = d.get("postprocessor") or ""
        if d.get("status") == "started":
            it.status = "processing"
            it.stage = names.get(pp, "מעבד")
        elif d.get("status") == "finished":
            info = d.get("info_dict") or {}
            fp = info.get("filepath") or info.get("_filename")
            if fp:
                it.filepath = fp

    def _run(self, it):
        try:
            GOOGLE.ensure_fresh()
            for attempt in (0, 1):
                y = self._build(it)
                try:
                    with yt_dlp.YoutubeDL(y) as ydl:
                        info = ydl.extract_info(it.url, download=True)
                    break
                except Exception as e:
                    # אימות נכשל והחשבון מחובר: רענון עוגיות ברקע ונסיון נוסף אחד
                    if (attempt == 0 and not isinstance(e, Canceled) and not it.cancel
                            and GOOGLE.wants_retry(str(e))):
                        log("הורדה: עוגיות גוגל כנראה פגו - מרענן ומנסה שוב")
                        it.stage = "מרענן חיבור לגוגל"
                        if GOOGLE.recover():
                            continue
                        raise RuntimeError("החיבור לחשבון גוגל פג — התחבר שוב בהגדרות")
                    raise
                finally:
                    _drop_tmp(y)
            if it.cancel:
                raise Canceled()
            if info is None and it.opts.get("playlist"):
                raise RuntimeError(it.skipped[-1] if it.skipped else "ההורדה נכשלה")
            if info:
                it.title = info.get("title") or it.title
                if info.get("_type") != "playlist":
                    rd = info.get("requested_downloads") or []
                    if rd and rd[0].get("filepath"):
                        it.filepath = rd[0]["filepath"]
            it.status = "done"
            it.percent = 100.0
            it.stage = "הושלם" + (" · דולגו %d" % len(it.skipped) if it.skipped else "")
            it.speed = 0
            it.eta = 0
            it.finished = time.time()
            if it.filepath and os.path.isfile(it.filepath):
                it.total = os.path.getsize(it.filepath)
            log("הורדה: הושלם %s -> %s" % (it.url, it.filepath or "?"))
        except Canceled:
            it.status = "canceled"
            it.stage = "בוטל"
            it.speed = 0
            clean_partials(it)
        except Exception as e:
            if it.cancel:
                it.status = "canceled"
                it.stage = "בוטל"
                clean_partials(it)
            else:
                msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
                it.status = "error"
                it.error_raw = msg[:400]
                it.error = friendly_error(msg)[:400] or "שגיאה לא ידועה"
                log("הורדה: כשל %s :: %s" % (it.url, msg[:300]))
                it.stage = "שגיאה"
            it.speed = 0
        finally:
            with self.lock:
                self.active = max(0, self.active - 1)


# ----------------------------------------------------------------------------- google login
GOOGLE_JAR = os.path.join(APP_DIR, "google-cookies.txt")
WV_STORE = os.path.join(APP_DIR, "webview")      # פרופיל WebView2 קבוע - ההתחברות נשמרת בין הפעלות
TMP_DIR = os.path.join(APP_DIR, "tmp")
WV_WIPE_MARK = os.path.join(APP_DIR, "wipe-webview.flag")
LOGIN_URL = ("https://accounts.google.com/ServiceLogin?service=youtube"
             "&continue=https%3A%2F%2Fwww.youtube.com%2F")
YT_HOME = "https://www.youtube.com/"
AUTH_COOKIES = ("SID", "__Secure-3PSID", "SAPISID", "__Secure-1PSID", "LOGIN_INFO")


def _drop_tmp(ydl_opts):
    """מוחק עותק זמני של קובץ העוגיות שנוצר להורדה/בדיקה."""
    cf = ydl_opts.get("cookiefile") if isinstance(ydl_opts, dict) else None
    if cf and os.path.dirname(os.path.abspath(cf)) == os.path.abspath(TMP_DIR):
        try:
            os.remove(cf)
        except OSError:
            pass


def _cookie_expiry(v):
    if v in (None, "", 0, "0"):
        return 0
    try:
        return int(float(v))
    except (TypeError, ValueError):
        pass
    try:
        from email.utils import parsedate_to_datetime
        return int(parsedate_to_datetime(str(v)).timestamp())
    except Exception:
        return 0


class GoogleAuth:
    """חיבור לחשבון גוגל דרך חלון WebView2 מובנה. העוגיות נשאבות ממנו לקובץ
    Netscape פרטי, והרענון שלהן רץ בחלון נסתר ברקע - בלי קובץ ידני."""

    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.Lock()
        self.state = "idle"        # idle | login | refreshing
        self.msg = ""
        self.last_ok = True        # תוצאת הרענון האחרון
        self.attempted = 0         # מתי נוסה רענון לאחרונה
        try:
            self.updated = os.path.getmtime(GOOGLE_JAR)
        except OSError:
            self.updated = 0

    def connected(self):
        return bool(self.settings.get("googleLogin")) and os.path.isfile(GOOGLE_JAR)

    def snapshot(self):
        return {"connected": self.connected(), "state": self.state,
                "overridden": bool(str(self.settings.get("cookiefile") or "").strip()),
                "msg": self.msg, "updated": int(self.updated)}

    def temp_copy(self):
        try:
            os.makedirs(TMP_DIR, exist_ok=True)
            fd, path = tempfile.mkstemp(dir=TMP_DIR, suffix=".txt")
            os.close(fd)
            shutil.copyfile(GOOGLE_JAR, path)
            return path
        except Exception:
            return ""

    AUTH_HINTS = ("not a bot", "sign in", "confirm you", "cookies", "log in", "login required",
                  "private video", "age-restricted", "age restricted", "members-only")

    def wants_retry(self, msg):
        """שגיאה שנראית כמו עוגיות שפגו - שווה לרענן ולנסות שוב."""
        m = msg.lower()
        return self.connected() and any(h in m for h in self.AUTH_HINTS)

    def ensure_fresh(self, max_age=6 * 3600):
        """לפני הורדה: אם העוגיות ישנות, מרעננים מראש במקום לחכות לכשל."""
        if (self.connected() and time.time() - self.updated > max_age
                and time.time() - self.attempted > 600):
            self.refresh(wait=True)

    def recover(self):
        """רענון עוגיות אחרי כשל אימות. True = יש עוגיות תקינות לנסות איתן שוב."""
        if time.time() - self.updated < 30 and self.last_ok:
            return True            # רועננו הרגע ובכל זאת נכשל - אין טעם לרענן שוב
        self.refresh(wait=True)
        return self.last_ok

    # ---- שאיבת עוגיות מחלון
    def _export(self, win):
        try:
            jar = win.get_cookies() or []
        except Exception as e:
            log("גוגל: קריאת עוגיות נכשלה: %s" % e)
            return False
        rows, names = [], set()
        for c in jar:
            try:
                items = c.values() if hasattr(c, "values") else [c]
                for m in items:
                    dom = m["domain"] or ".youtube.com"
                    names.add(m.key)
                    http_only = bool(m["httponly"])
                    rows.append("\t".join([
                        ("#HttpOnly_" if http_only else "") + dom,
                        "TRUE" if dom.startswith(".") else "FALSE",
                        m["path"] or "/",
                        "TRUE" if m["secure"] else "FALSE",
                        str(_cookie_expiry(m["expires"])),
                        m.key, m.value]))
            except Exception:
                continue
        if not any(n in names for n in AUTH_COOKIES):
            return False
        if self.state == "refreshing" and not self.settings.get("googleLogin"):
            return False            # המשתמש התנתק בזמן שהרענון רץ
        os.makedirs(APP_DIR, exist_ok=True)
        tmp = GOOGLE_JAR + ".new"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n")
        os.replace(tmp, GOOGLE_JAR)
        self.updated = time.time()
        return True

    # ---- התחברות: חלון גלוי
    def login(self):
        with self.lock:
            if self.state != "idle":
                return False
            self.state, self.msg = "login", "ממתין להתחברות בחלון…"
        threading.Thread(target=self._login, daemon=True).start()
        return True

    def _login(self):
        ok = False
        try:
            from urllib.parse import urlparse
            w = webview.create_window("התחברות לחשבון גוגל", LOGIN_URL, width=520, height=760)
            closed = threading.Event()
            w.events.closed += lambda *a: closed.set()
            end = time.time() + 900
            while not closed.is_set() and time.time() < end:
                time.sleep(1.5)
                try:
                    host = urlparse(w.get_current_url() or "").hostname or ""
                except Exception:
                    continue
                try:      # אין סרגל כתובת בחלון - הכתובת האמיתית מוצגת בכותרת
                    w.set_title("התחברות לגוגל · " + (host or "…"))
                except Exception:
                    pass
                if host.endswith("youtube.com"):      # ההתחברות הסתיימה והוחזרנו ליוטיוב
                    time.sleep(3.0)
                    if self._export(w):
                        ok = True
                        break
            try:
                w.destroy()
            except Exception:
                pass
        except Exception as e:
            log("גוגל: חלון התחברות נכשל: %s" % e)
            self.msg = "פתיחת חלון ההתחברות נכשלה"
        finally:
            if ok:
                self.settings["googleLogin"] = True
                save_settings(self.settings)
                self.msg = "מחובר"
                log("גוגל: התחברות הצליחה")
            elif not self.msg.startswith("פתיחת"):
                self.msg = "ההתחברות לא הושלמה"
            self.state = "idle"

    # ---- רענון: חלון נסתר
    def refresh(self, wait=False):
        with self.lock:
            if not self.connected():
                return False
            if self.state == "idle":
                self.state, self.msg = "refreshing", "מרענן עוגיות…"
                threading.Thread(target=self._refresh, daemon=True).start()
            elif self.state != "refreshing":
                return False                # חלון התחברות פתוח - לא נוגעים
        if wait:                            # רענון כבר רץ? מחכים לו במקום להתחיל עוד אחד
            end = time.time() + 70
            while self.state == "refreshing" and time.time() < end:
                time.sleep(0.5)
        return True

    def _refresh(self):
        ok = False
        self.attempted = time.time()
        try:
            w = webview.create_window("", YT_HOME, hidden=True)
            end = time.time() + 30
            while time.time() < end:
                time.sleep(1.0)
                try:
                    if w.get_current_url() and w.evaluate_js("document.readyState") == "complete":
                        break
                except Exception:
                    continue
            time.sleep(2.0)
            ok = self._export(w)
            try:
                w.destroy()
            except Exception:
                pass
        except Exception as e:
            log("גוגל: רענון נכשל: %s" % e)
        finally:
            self.last_ok = ok
            self.msg = "מחובר" if ok else "ההתחברות פגה — התחבר שוב"
            log("גוגל: רענון עוגיות %s" % ("הצליח" if ok else "נכשל"))
            self.state = "idle"

    def logout(self):
        try:
            os.remove(GOOGLE_JAR)
        except OSError:
            pass
        for w in list(webview.windows):
            try:
                w.clear_cookies()
            except Exception:
                pass
        self.settings["googleLogin"] = False
        save_settings(self.settings)
        self.updated, self.msg = 0, ""
        try:      # הפרופיל נעול בזמן ריצה - נמחק כולו בהפעלה הבאה
            os.makedirs(APP_DIR, exist_ok=True)
            open(WV_WIPE_MARK, "w").close()
        except OSError:
            pass

    def background_loop(self):
        time.sleep(6.0)
        while True:
            if self.connected():
                self.refresh()
            time.sleep(4 * 3600)


# ----------------------------------------------------------------------------- api bridge
SETTINGS = load_settings()
apply_ssl_policy(SETTINGS.get("insecureSSL", True))
MGR = Manager(SETTINGS)
UPD = Updater()
NOTE = Notice()
GOOGLE = GoogleAuth(SETTINGS)
try:
    shutil.rmtree(TMP_DIR, ignore_errors=True)      # שאריות עותקי עוגיות מהפעלה קודמת
except Exception:
    pass


WIN = None          # חלון pywebview. חייב להישאר מחוץ ל-Api: אובייקט שאינו מתודה
                    # על מחלקת ה-js_api גורם ל-pywebview לחשוף אפס פונקציות ל-JS.


class Api:
    """כל התקשורת בין ה-HTML לפייתון עוברת דרך rpc() - בלי HTTP ובלי פורטים.
    אסור להוסיף כאן תכונות שאינן מתודות."""

    def rpc(self, path, body=None):
        try:
            return self._route(path, body or {})
        except Exception as e:
            import traceback
            log("rpc %s נכשל: %s" % (path, traceback.format_exc()[-600:]))
            return {"__error": str(e)}

    def _route(self, path, d):
        if path == "/api/state":
            return MGR.state()

        if path == "/api/clipboard":
            return {"text": read_clipboard()}

        if path == "/api/add":
            entries = d.get("items") or []
            if not entries and d.get("text"):
                base = d.get("opts") or {}
                entries = [{"url": u, "opts": base} for u in extract_urls(d["text"])]
            return {"added": MGR.add(entries)}

        if path == "/api/settings":
            changed = False
            for k, v in (d or {}).items():
                if k not in DEFAULT_SETTINGS:
                    continue
                dv = DEFAULT_SETTINGS[k]
                if k == "concurrency":
                    try:
                        v = max(1, min(8, int(v)))
                    except Exception:
                        v = dv
                elif isinstance(dv, bool):
                    v = bool(v)
                elif isinstance(dv, str):
                    v = str(v if v is not None else "")
                SETTINGS[k] = v
                changed = True
            if "insecureSSL" in (d or {}):
                apply_ssl_policy(SETTINGS.get("insecureSSL", True))
            if "ffmpeg" in (d or {}):
                MGR.ffmpeg = locate_ffmpeg(SETTINGS.get("ffmpeg", ""))
            if "folder" in (d or {}):
                SETTINGS["folderAuto"] = False
            if "folder" in (d or {}) and SETTINGS.get("folder"):
                try:
                    os.makedirs(SETTINGS["folder"], exist_ok=True)
                except Exception:
                    SETTINGS["folder"] = DEFAULT_SETTINGS["folder"]
            if changed:
                save_settings(SETTINGS)
            return {"settings": SETTINGS}

        if path == "/api/folder":
            folder = ""
            try:
                picked = WIN.create_file_dialog(
                    webview.FOLDER_DIALOG, directory=SETTINGS.get("folder") or HOME)
                if picked:
                    folder = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
            except Exception:
                folder = ""
            if folder:
                SETTINGS["folder"] = folder
                SETTINGS["folderAuto"] = False
                save_settings(SETTINGS)
            return {"folder": folder, "settings": SETTINGS}

        if path == "/api/cookiefile":
            picked = ""
            try:
                sel = WIN.create_file_dialog(
                    webview.OPEN_DIALOG, directory=HOME, allow_multiple=False,
                    file_types=("קובץ עוגיות (*.txt)", "כל הקבצים (*.*)"))
                if sel:
                    picked = sel[0] if isinstance(sel, (list, tuple)) else str(sel)
            except Exception:
                picked = ""
            if picked:
                SETTINGS["cookiefile"] = picked
                SETTINGS["cookies"] = ""
                save_settings(SETTINGS)
            return {"cookiefile": picked, "settings": SETTINGS}

        if path == "/api/openfolder":
            folder = SETTINGS.get("folder") or DEFAULT_SETTINGS["folder"]
            try:
                os.makedirs(folder, exist_ok=True)
            except Exception:
                pass
            return {"ok": open_path(folder)}

        if path == "/api/update":
            return {"ok": MGR.update_opts(d.get("id"), d.get("opts"))}
        if path == "/api/cancel":
            return {"ok": MGR.cancel(d.get("id"))}
        if path == "/api/skip":
            return {"ok": MGR.skip(d.get("id"))}
        if path == "/api/google/login":
            return {"ok": GOOGLE.login()}
        if path == "/api/google/refresh":
            return {"ok": GOOGLE.refresh()}
        if path == "/api/google/logout":
            GOOGLE.logout()
            return {"ok": True, "settings": SETTINGS}
        if path == "/api/retry":
            return {"ok": MGR.retry(d.get("id"))}
        if path == "/api/remove":
            return {"ok": MGR.remove(d.get("id"))}
        if path == "/api/clear":
            MGR.clear(d.get("which") or "done")
            return {"ok": True}
        if path == "/api/cancelall":
            MGR.cancel_all()
            return {"ok": True}

        if path in ("/api/open", "/api/reveal"):
            it = MGR.get(d.get("id"))
            if not it or not it.filepath:
                return {"ok": False}
            if not os.path.isfile(it.filepath):
                return {"ok": open_path(it.opts.get("folder") or SETTINGS["folder"])}
            return {"ok": open_path(it.filepath) if path == "/api/open" else reveal_file(it.filepath)}

        if path == "/api/log":
            log("ממשק: %s" % str(d.get("text") or "")[:400])
            return {"ok": True}

        if path == "/api/log/open":
            if not os.path.isfile(LOG_PATH):
                log("נפתח קובץ לוג ריק")
            return {"ok": open_path(LOG_PATH)}

        if path == "/api/notice/check":
            NOTE.check_async()
            return {"ok": True}

        if path == "/api/notice/dismiss":
            SETTINGS["noticeSeen"] = str(d.get("id") or "")
            save_settings(SETTINGS)
            return {"ok": True}

        if path == "/api/update/check":
            UPD.check_async()
            return {"ok": True}

        if path == "/api/update/run":
            ok, why = UPD.run_async()
            return {"ok": ok, "error": why}

        if path == "/api/openurl":
            url = str(d.get("url") or "")
            if url.startswith("http://") or url.startswith("https://"):
                webbrowser.open(url)
                return {"ok": True}
            return {"ok": False}

        return {"__error": "unknown route " + str(path)}


def close_splash(*_args, **_kw):
    """סוגר את מסך הטעינה של ה-EXE ברגע שהחלון האמיתי מוכן.
    מקבל ארגומנטים חופשיים כי pywebview מעביר את החלון למאזין."""
    try:
        import pyi_splash            # קיים רק בתוך ה-EXE
        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass


def ui_file():
    """כותב עותק של הממשק לתיקיית המשתמש ומחזיר נתיב.
    טעינה מ-file:// אמינה הרבה יותר מהזרקת HTML ישירות - שם הגשר של pywebview
    לא נוצר בחלק מגרסאות WebView2."""
    src = res_path("ui.html")
    dst = os.path.join(APP_DIR, "ui.html")
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(src, "r", encoding="utf-8") as f:
            html = f.read()
        try:
            with open(dst, "r", encoding="utf-8") as f:
                same = f.read() == html
        except Exception:
            same = False
        if not same:
            with open(dst, "w", encoding="utf-8") as f:
                f.write(html)
        return dst
    except Exception as e:
        log("ui: כתיבה לתיקיית המשתמש נכשלה (%s), נופל חזרה למקור" % e)
        return src if os.path.isfile(src) else ""


def bridge_selftest(win, url):
    """ממתין שהגשר ייווצר, מתעד כמה זמן זה לקח, ומרענן רק אם הוא לא הגיע בכלל."""
    probe = "!!(window.pywebview && window.pywebview.api && window.pywebview.api.rpc)"

    def wait(limit):
        t0 = time.time()
        last = None
        while time.time() - t0 < limit:
            time.sleep(1.0)
            try:
                if win.evaluate_js(probe):
                    return time.time() - t0
                last = win.evaluate_js(
                    "[typeof window.pywebview, window.pywebview && window.pywebview.api ? "
                    "Object.keys(window.pywebview.api).join('|') : 'no-api', "
                    "location.href.slice(0,80), document.readyState].join(' ; ')")
            except Exception as e:
                last = "evaluate_js EXC: %s" % e
        if last:
            log("גשר: מצב אחרון -> %s" % last)
        return None

    took = wait(35.0)
    if took is not None:
        log("גשר: מוכן אחרי %.1f שניות" % took)
        return
    log("גשר: לא נוצר תוך 35 שניות, טוען את הממשק מחדש")
    try:
        win.load_url("file:///" + url.replace("\\", "/"))
    except Exception as e:
        log("גשר: טעינה מחדש נכשלה (%s)" % e)
        return
    took = wait(35.0)
    log("גשר: אחרי טעינה מחדש -> %s" %
        ("מוכן אחרי %.1f שניות" % took if took is not None else "עדיין לא זמין"))


def main():
    path = ui_file()
    if not path:
        log("שגיאה: ui.html לא נמצא")
        return

    log("=" * 60)
    log("הפעלה: גרסה %s | frozen=%s | yt-dlp %s" % (APP_VERSION, FROZEN, yt_dlp.version.__version__))
    log("נתיבים: exe=%s | הורדות=%s | ffmpeg=%r | ממשק=%s" % (
        (sys.executable if FROZEN else __file__), SETTINGS.get("folder"),
        MGR.ffmpeg or "בהכנה", path))

    global WIN
    api = Api()
    win = webview.create_window(
        APP_NAME, "file:///" + path.replace("\\", "/"), js_api=api,
        width=1220, height=900, min_size=(900, 620),
        background_color="#06080f", text_select=False,
    )
    WIN = win
    for event in ("shown", "loaded"):               # מה שיקרה קודם סוגר את מסך הטעינה
        try:
            getattr(win.events, event).__iadd__(close_splash)
        except Exception:
            pass
    threading.Timer(20.0, close_splash).start()    # רשת ביטחון אם האירוע לא נורה
    UPD.check_async(delay=4.0)
    NOTE.check_async(delay=2.0)
    threading.Thread(target=bridge_selftest, args=(win, path), daemon=True).start()
    try:
        threading.Thread(target=GOOGLE.background_loop, daemon=True).start()
        if os.path.isfile(WV_WIPE_MARK):
            shutil.rmtree(WV_STORE, ignore_errors=True)
            try:
                os.remove(WV_WIPE_MARK)
            except OSError:
                pass
        os.makedirs(WV_STORE, exist_ok=True)
        webview.start(debug=os.environ.get("YTS_DEBUG") == "1",
                      private_mode=False, storage_path=WV_STORE)
        log("סגירה: החלון נסגר כרגיל")
    except Exception:
        import traceback
        log("קריסה בחלון הראשי:\n" + traceback.format_exc())
        raise


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        log("קריסה בהפעלה:\n" + traceback.format_exc())
        raise
