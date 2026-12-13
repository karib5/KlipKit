"""Video Editor: cut, merge and layer video, images, text and audio.
Run:   python videotool.py           (opens as an app window)
Test:  python videotool.py --selftest [result-file]
"""
import base64, hashlib, json, math, mimetypes, os, queue, re, shutil, subprocess, sys, tempfile, threading, time, webbrowser
import tkinter  # noqa: F401  imported here so the packaged app includes it (used by the file dialogs)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOWED = set()  # only files the user imported (or a project they opened lists) may be served or exported
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
PROGRESS = {"p": 0.0, "active": False}  # export progress, read by the page while it waits
PEAKS = {}  # path -> waveform peaks

# Per-clip settings: default value and allowed range. Same names as in the page.
DEFAULTS = {"speed": 1, "vol": 1, "fin": 0, "fout": 0, "x": 0, "y": 0, "scale": 1,
            "cl": 0, "cr": 0, "ct": 0, "cb": 0, "rot": 0, "bri": 1, "con": 1, "sat": 1, "temp": 0, "blur": 0,
            "ang": 0, "op": 1, "sh": 0, "sdist": 12, "sblur": 14, "sop": .6, "pan": 0, "pitch": 0, "dn": 0, "duck": 0, "sy": 1}
LIMITS = {"speed": (0.25, 4), "vol": (0, 2), "fin": (0, 60), "fout": (0, 60), "x": (-2, 2), "y": (-2, 2),
          # one side can take most of the picture: a split screen box shows a narrow part of a wide video
          "scale": (0.05, 5), "cl": (0, .95), "cr": (0, .95), "ct": (0, .95), "cb": (0, .95), "rot": (0, 270),
          "bri": (0, 3), "con": (0, 3), "sat": (0, 3), "temp": (-1, 1), "blur": (0, 40),
          # any-angle turn, opacity, drop shadow (on, distance, blur, opacity in 1080p pixels), and the sound settings
          "ang": (-180, 180), "op": (0, 1), "sh": (0, 1), "sdist": (0, 100), "sblur": (0, 60), "sop": (0, 1),
          "pan": (-1, 1), "pitch": (-12, 12), "dn": (0, 1), "duck": (0, 1), "sy": (0.2, 5)}
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
# Built-in ffmpeg xfade IDs (keep fadefast/fadeslow valid for saved projects; primary UI lists the deduplicated catalog)
XFADE_BUILTIN = {"", "fade", "dissolve", "fadeblack", "fadewhite", "wipeleft", "wiperight", "wipeup", "wipedown",
                 "slideleft", "slideright", "slideup", "slidedown", "circlecrop", "rectcrop", "distance", "radial",
                 "smoothleft", "smoothright", "smoothup", "smoothdown", "circleopen", "circleclose",
                 "vertopen", "vertclose", "horzopen", "horzclose", "pixelize", "diagtl", "diagtr", "diagbl", "diagbr",
                 "hlslice", "hrslice", "vuslice", "vdslice", "hblur", "fadegrays", "wipetl", "wipetr", "wipebl", "wipebr",
                 "squeezeh", "squeezev", "zoomin", "fadefast", "fadeslow", "hlwind", "hrwind", "vuwind", "vdwind",
                 "coverleft", "coverright", "coverup", "coverdown", "revealleft", "revealright", "revealup", "revealdown"}
TR_DIR = next((d for d in (os.path.join(APP_DIR, "transitions"), os.path.join(BASE, "transitions"))
               if os.path.isfile(os.path.join(d, "_catalog.json"))), None)
try:
    TR_CATALOG = json.load(open(os.path.join(TR_DIR, "_catalog.json"), encoding="utf-8")) if TR_DIR else []
except Exception:
    TR_CATALOG = []
TR_BY_ID = {it["id"]: it for it in TR_CATALOG if isinstance(it, dict) and it.get("id")}
TRANSITIONS = XFADE_BUILTIN | set(TR_BY_ID)
# Equalizer presets: name -> ffmpeg filters. The page plays the same bands through Web Audio for the preview.
EQ = {"": [], "Bass boost": [("lowshelf", 110, 8)], "Treble boost": [("highshelf", 6000, 7)],
      "Clear voice": [("highpass", 90, 0), ("peaking", 3000, 5), ("lowshelf", 200, -3)],
      "Warm": [("lowshelf", 250, 4), ("highshelf", 7000, -3)], "Bright": [("highshelf", 4000, 5), ("lowshelf", 150, -2)],
      "Radio / phone": [("highpass", 400, 0), ("lowpass", 3200, 0), ("peaking", 1500, 4)],
      "Remove rumble": [("highpass", 120, 0)], "Less hiss": [("lowpass", 7000, 0)],
      "Loud and punchy": [("lowshelf", 120, 5), ("peaking", 2500, 3), ("highshelf", 8000, 3)]}
LUT_EXT = {".cube"}
# Export formats: extension, video codec args (by quality 0 best .. 2 smallest), audio codec args
X264 = lambda q: ["-c:v", "libx264", "-crf", str((16, 20, 24)[q]), "-preset", "medium", "-pix_fmt", "yuv420p"]
FORMATS = {
    "mp4": (".mp4", X264, ["-c:a", "aac", "-b:a", "192k"]),
    "hevc": (".mp4", lambda q: ["-c:v", "libx265", "-crf", str((20, 24, 28)[q]), "-tag:v", "hvc1", "-pix_fmt", "yuv420p"], ["-c:a", "aac", "-b:a", "192k"]),
    "mov": (".mov", X264, ["-c:a", "aac", "-b:a", "192k"]),
    "mkv": (".mkv", X264, ["-c:a", "aac", "-b:a", "192k"]),
    "wmv": (".wmv", lambda q: ["-c:v", "wmv2", "-b:v", ("12M", "8M", "4M")[q]], ["-c:a", "wmav2", "-b:a", "192k"]),
    "avi": (".avi", lambda q: ["-c:v", "mpeg4", "-q:v", str((2, 4, 6)[q]), "-pix_fmt", "yuv420p"], ["-c:a", "libmp3lame", "-q:a", "2"]),
    "f4v": (".f4v", X264, ["-c:a", "aac", "-b:a", "192k"]),
    "ts": (".ts", X264, ["-c:a", "aac", "-b:a", "192k"]),
    "3gp": (".3gp", lambda q: X264(q) + ["-profile:v", "baseline"], ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]),
    "mpeg2": (".mpg", lambda q: ["-c:v", "mpeg2video", "-b:v", ("15M", "8M", "4M")[q], "-pix_fmt", "yuv420p"], ["-c:a", "mp2", "-b:a", "256k"]),
    "webm": (".webm", lambda q: ["-c:v", "libvpx-vp9", "-crf", str((24, 31, 38)[q]), "-b:v", "0", "-deadline", "realtime",
                                 "-cpu-used", "8", "-row-mt", "1", "-pix_fmt", "yuv420p"], ["-c:a", "libopus", "-b:a", "160k"]),
    "gif": (".gif", None, None),
    "mp3": (".mp3", None, ["-c:a", "libmp3lame", "-q:a", "2"]),
}
GPU = {}  # "h264"/"hevc" -> a hardware encoder that works on this PC
GPU_NAMES = []  # detected physical GPU adapter names on this PC
GPU_BY_CODEC_NAME = {}  # "h264"/"hevc" -> physical GPU name matched to that encoder
GPU_LOCK = threading.Lock()
GPU_STATE = {"done": False, "devs_done": False}


def gpu_args(enc, q=1):
    return {
        "h264_nvenc": ["-rc", "vbr", "-cq", str((17, 20, 24)[q])],
        "hevc_nvenc": ["-rc", "vbr", "-cq", str((19, 23, 27)[q])],
        "h264_amf": ["-rc", "cqp", "-qp_i", str((16, 19, 23)[q]), "-qp_p", str((18, 21, 25)[q])],
        "hevc_amf": ["-rc", "cqp", "-qp_i", str((18, 21, 25)[q]), "-qp_p", str((20, 23, 27)[q])],
        "h264_qsv": ["-global_quality", str((18, 21, 25)[q])],
        "hevc_qsv": ["-global_quality", str((20, 23, 27)[q])],
        "h264_videotoolbox": ["-q:v", str((78, 65, 52)[q])],
        "hevc_videotoolbox": ["-q:v", str((78, 65, 52)[q])],
        "h264_mf": ["-rate_control", "quality", "-quality", str((90, 75, 60)[q])],
        "hevc_mf": ["-rate_control", "quality", "-quality", str((90, 75, 60)[q])],
    }[enc]
SFX_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "VideoEditor", "sounds")
FFMPEG_DIR = os.path.join(os.path.dirname(SFX_DIR), "bin")
FFMPEG_CACHE = {"path": None}
AUTOSAVE = os.path.join(os.path.dirname(SFX_DIR), "autosave.vep")
PROXY_DIR = os.path.join(os.path.dirname(SFX_DIR), "proxies")
EXPORT_LOCK = threading.Lock()
EXPORT_PROC = {"p": None, "cancel": False}


class ExportCancelled(Exception):
    pass
# Sound effects we synthesise ourselves (so they are free to use, no licence): name -> ffmpeg lavfi source
SFX = {
    "Beep": "sine=f=1000:d=0.3,afade=t=out:st=0.25:d=0.05",
    "Ding": "aevalsrc='0.6*sin(2*PI*1320*t)*exp(-3*t)+0.3*sin(2*PI*2640*t)*exp(-5*t)':d=1.5",
    "Pop": "aevalsrc='0.8*sin(2*PI*(900-4000*t)*t)*exp(-35*t)':d=0.2",
    "Click": "aevalsrc='0.7*(random(0)*2-1)*exp(-250*t)':d=0.05",
    "Tick": "aevalsrc='0.6*sin(2*PI*2500*t)*exp(-120*t)':d=0.06",
    "Whoosh": "anoisesrc=color=pink:d=0.9:a=0.6,bandpass=f=900:w=600,afade=t=in:d=0.45,afade=t=out:st=0.45:d=0.45",
    "Riser": "aevalsrc='0.4*sin(2*PI*(200+900*t*t/2)*t)*t/2':d=2,afade=t=out:st=1.9:d=0.1",
    "Laser": "aevalsrc='0.5*sin(2*PI*(2200-3600*t)*t)*exp(-5*t)':d=0.45",
    "Boom": "aevalsrc='0.9*sin(2*PI*(50+150*exp(-18*t))*t)*exp(-5*t)':d=1.2",
    "Countdown": "aevalsrc='0.5*(lt(mod(t,1),0.15)*lt(t,3)*sin(2*PI*880*t)+between(t,3,3.6)*sin(2*PI*1760*t))':d=3.7",
    "Alarm": "aevalsrc='0.4*sin(2*PI*(800+400*lt(mod(t,0.5),0.25))*t)':d=2",
    "Swoosh down": "aevalsrc='0.4*sin(2*PI*(1400-1000*t)*t)*exp(-2*t)':d=0.7",
    "Swoosh up": "aevalsrc='0.4*sin(2*PI*(400+1000*t)*t)*exp(-2*t)':d=0.7",
    "Whoosh fast": "anoisesrc=color=pink:d=0.45:a=0.6,bandpass=f=1400:w=900,afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.25",
    "Double beep": "aevalsrc='0.5*sin(2*PI*1000*t)*(lt(t,0.12)+between(t,0.2,0.32))':d=0.4",
    "Blip": "aevalsrc='0.5*sin(2*PI*1800*t)*exp(-40*t)':d=0.12",
    "Error buzz": "aevalsrc='0.35*sgn(sin(2*PI*150*t))*lt(mod(t,0.25),0.18)':d=0.5",
    "Success chime": "aevalsrc='0.4*(sin(2*PI*1047*t)*lt(t,0.15)+sin(2*PI*1319*t)*between(t,0.15,0.3)+sin(2*PI*1568*t)*gte(t,0.3)*exp(-4*(t-0.3)))':d=1.2",
    "Notification": "aevalsrc='0.4*(sin(2*PI*880*t)*exp(-8*t)+sin(2*PI*1320*t)*gte(t,0.12)*exp(-8*(t-0.12)))':d=0.8",
    "Doorbell": "aevalsrc='0.5*(sin(2*PI*659*t)*lt(t,0.5)*exp(-2*t)+sin(2*PI*523*t)*gte(t,0.5)*exp(-2*(t-0.5)))':d=1.8",
    "Phone ring": "aevalsrc='0.3*(sin(2*PI*440*t)+sin(2*PI*480*t))*lt(mod(t,0.1),0.05)':d=2",
    "Bell": "aevalsrc='0.5*(sin(2*PI*880*t)+0.5*sin(2*PI*2210*t))*exp(-2*t)':d=2",
    "Gong": "aevalsrc='0.25*(sin(2*PI*110*t)+0.6*sin(2*PI*164*t)+0.4*sin(2*PI*231*t))*exp(-1.2*t)':d=3",
    "Cash register": "aevalsrc='0.4*sin(2*PI*2093*t)*exp(-5*t)+0.3*sin(2*PI*2637*t)*exp(-6*t)':d=1.2",
    "Tada": "aevalsrc='0.25*(sin(2*PI*523*t)+sin(2*PI*659*t)+sin(2*PI*784*t))*gte(t,0.15)*exp(-1.5*(t-0.15))+0.3*sin(2*PI*392*t)*lt(t,0.15)':d=2",
    "Fail": "aevalsrc='0.3*sin(2*PI*392*pow(0.94,floor(t/0.35))*t)*(1-t/1.5)':d=1.4",
    "Magic": "aevalsrc='0.25*sin(2*PI*(1200+600*sin(2*PI*6*t))*t)*exp(-1.5*t)':d=1.5",
    "Pluck": "aevalsrc='0.6*sin(2*PI*330*t)*exp(-6*t)':d=0.8",
    "Boing": "aevalsrc='0.4*sin(2*PI*(250+120*sin(2*PI*12*t)*exp(-3*t))*t)*exp(-3*t)':d=1",
    "Slide up": "aevalsrc='0.3*sin(2*PI*(400+700*t)*t)':d=1",
    "Slide down": "aevalsrc='0.3*sin(2*PI*(1800-700*t)*t)':d=1",
    "Coin": "aevalsrc='0.3*sgn(sin(2*PI*(988+331*gte(t,0.08))*t))*exp(-6*t)':d=0.5",
    "Jump": "aevalsrc='0.3*sgn(sin(2*PI*(300+1500*t)*t))*exp(-6*t)':d=0.35",
    "Power up": "aevalsrc='0.25*sgn(sin(2*PI*(200+800*t)*t))*(1-t)':d=1",
    "Power down": "aevalsrc='0.25*sgn(sin(2*PI*(900-350*t)*t))*(1-t/1.2)':d=1.2",
    "Glitch": "aevalsrc='0.3*sgn(sin(2*PI*(200+1800*random(1))*t))*lt(mod(t,0.07),0.04)':d=0.6",
    "Robot": "aevalsrc='0.25*sgn(sin(2*PI*(220+110*sgn(sin(2*PI*8*t)))*t))':d=1",
    "Siren": "aevalsrc='0.35*sin(2*PI*(700+150*sin(2*PI*0.8*t))*t)':d=2.5",
    "Bubble": "aevalsrc='0.5*sin(2*PI*(400+2500*t)*t)*exp(-25*t)':d=0.2",
    "Water drop": "aevalsrc='0.6*sin(2*PI*(1200+3000*t)*t)*exp(-30*t)':d=0.25",
    "Knock knock": "aevalsrc='0.8*(sin(2*PI*180*t)*exp(-40*t)+sin(2*PI*180*t)*gte(t,0.18)*exp(-40*(t-0.18)))':d=0.4",
    "Heartbeat": "aevalsrc='0.9*(sin(2*PI*55*t)*exp(-18*mod(t,0.9))+sin(2*PI*50*t)*gte(mod(t,0.9),0.22)*exp(-18*(mod(t,0.9)-0.22)))':d=1.8",
    "Tick tock": "aevalsrc='0.6*sin(2*PI*(2500-900*gte(mod(t,1),0.5))*t)*exp(-120*mod(t,0.5))':d=2",
    "Typewriter": "aevalsrc='0.6*(random(0)*2-1)*exp(-300*mod(t,0.13))':d=1.3",
    "Drum kick": "aevalsrc='0.9*sin(2*PI*(45+120*exp(-30*t))*t)*exp(-8*t)':d=0.5",
    "Drum roll": "aevalsrc='0.5*(random(0)*2-1)*(0.5+0.5*sin(2*PI*24*t))*min(1,t)':d=2",
    "Snare": "anoisesrc=color=white:d=0.25:a=0.6,highpass=f=1500,afade=t=out:st=0:d=0.25",
    "Hi-hat": "anoisesrc=color=white:d=0.08:a=0.4,highpass=f=7000,afade=t=out:st=0:d=0.08",
    "Clap": "anoisesrc=color=pink:d=0.2:a=0.7,bandpass=f=1500:w=1200,afade=t=out:st=0.02:d=0.18",
    "Camera shutter": "anoisesrc=color=white:d=0.25:a=0.6,highpass=f=2000,afade=t=out:st=0:d=0.06",
    "Static": "anoisesrc=color=white:d=1:a=0.3",
    "Wind": "anoisesrc=color=brown:d=3:a=0.5,lowpass=f=600,afade=t=in:d=1,afade=t=out:st=2:d=1",
    "Rain": "anoisesrc=color=white:d=3:a=0.25,lowpass=f=5000,highpass=f=800,afade=t=in:d=0.5,afade=t=out:st=2.5:d=0.5",
    "Thunder": "anoisesrc=color=brown:d=3:a=0.9,lowpass=f=300,afade=t=in:d=0.1,afade=t=out:st=0.3:d=2.7",
    "Explosion": "anoisesrc=color=brown:d=2:a=1,lowpass=f=800,afade=t=out:st=0:d=2",
    "Low hum": "aevalsrc='0.3*sin(2*PI*60*t)+0.1*sin(2*PI*120*t)':d=3",
}


def desktop():
    for p in (os.path.join(os.path.expanduser("~"), "Desktop"), os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop")):
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~")


OUT = {"dir": None}  # folder exports and snapshots go to; only changed through the folder picker


def out_path(name, ext):
    """A new file in the export folder. The page only sends a name, never a path, and nothing is ever overwritten."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(name or "")).strip(" .")[:120] or "My Video"
    if name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *("COM%d" % i for i in range(10)), *("LPT%d" % i for i in range(10))}:
        name = "_" + name
    folder = OUT["dir"] or desktop()
    p, n = os.path.join(folder, name + ext), 2
    while os.path.exists(p) or p in ALLOWED:
        p, n = os.path.join(folder, "%s (%d)%s" % (name, n, ext)), n + 1
    return p


def sfx(name):
    p = os.path.join(SFX_DIR, name + ".wav")
    if not os.path.isfile(p):
        os.makedirs(SFX_DIR, exist_ok=True)
        run(["-f", "lavfi", "-i", SFX[name], "-ar", "48000", "-ac", "2", p])
    ALLOWED.add(p)
    return p


PACKS_DIR = os.path.join(os.path.expanduser("~"), "Documents", "Video Editor", "Packs")
PACK_TABS = {"Media": VIDEO_EXT | IMAGE_EXT, "Audio": AUDIO_EXT, "Elements": IMAGE_EXT | VIDEO_EXT, "Effects": IMAGE_EXT | VIDEO_EXT | LUT_EXT}
SETTINGS = os.path.join(os.path.dirname(SFX_DIR), "settings.json")  # favourites, items per page, edit windows
TITLE_KEYS = {"name": str, "text": str, "font": str, "fs": (int, float), "color": str, "bold": bool, "italic": bool,
              "outline": (int, float), "ocolor": str, "shadow": bool, "glow": str, "box": bool, "bcolor": str, "bop": (int, float),
              "radius": (int, float), "bar": str, "align": str, "lh": (int, float), "sub": (int, float), "bg": str,
              "x": (int, float), "y": (int, float), "dur": (int, float)}
LOOK_KEYS = {"bri", "con", "sat", "temp", "blur"}
PACK_README = """Video Editor add-on packs
=========================

Put each pack in its own folder here, then choose File > Reload add-on packs (or restart the app).
Delete a pack's folder to remove it. Only download packs whose licence lets you use them (CC0 is safest).

  Packs\\<pack name>\\Audio\\<category>\\     music and sound effects (.mp3 .wav .ogg .m4a .flac)
  Packs\\<pack name>\\Media\\<category>\\     stock videos and backgrounds (.mp4 .mov .webm .png .jpg)
  Packs\\<pack name>\\Elements\\<category>\\  stickers: transparent .png / .gif / .webp, or short videos
  Packs\\<pack name>\\Effects\\<category>\\   overlays: transparent .png or .webm (shown on top of the video),
                                          or colour grades as 3D LUT files (.cube)
  Packs\\<pack name>\\Titles\\<category>.json  title styles, a list like:
      [{"name": "Gold", "text": "MY TITLE", "font": "Impact", "fs": 140, "color": "#ffd700", "outline": 6}]
  Packs\\<pack name>\\Effects\\<category>.json colour looks, a list like:
      [{"name": "Warm fade", "sat": 0.8, "con": 0.9, "temp": 0.4, "bri": 1.05, "blur": 0}]

The category folder name is the name shown in the list on the left. Packs can hold any mix of these.
"""


def inside(path, root):
    path, root = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return path.startswith(root + os.sep)


def clean_preset(p, keys):
    if not isinstance(p, dict) or not isinstance(p.get("name"), str):
        return None
    out = {"name": p["name"][:80]}
    for k, v in p.items():
        t = keys.get(k) if isinstance(keys, dict) else ((int, float) if k in keys else None)
        if k != "name" and t and isinstance(v, t) and not (isinstance(v, bool) and t != bool):
            if isinstance(v, (int, float)) and not math.isfinite(v):
                continue
            out[k] = v[:2000] if isinstance(v, str) else v
    return out


def scan_packs():
    """Everything in the add-on packs folder, grouped by library tab and category. Files found here may be played."""
    try:
        os.makedirs(PACKS_DIR, exist_ok=True)
        readme = os.path.join(PACKS_DIR, "How to add packs.txt")
        if not os.path.isfile(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(PACK_README)
    except OSError:
        pass
    res = {"dir": PACKS_DIR, "files": {}, "titles": {}, "looks": {}}
    for pack in sorted(os.listdir(PACKS_DIR)) if os.path.isdir(PACKS_DIR) else []:
        for tab, exts in PACK_TABS.items():
            root = os.path.join(PACKS_DIR, pack, tab)
            if not os.path.isdir(root):
                continue
            for cat in sorted(os.listdir(root)):
                folder = os.path.join(root, cat)
                if os.path.isdir(folder):
                    for dp, _, names in os.walk(folder):
                        for n in sorted(names):
                            p = os.path.join(dp, n)
                            if os.path.splitext(n)[1].lower() in exts and inside(p, PACKS_DIR):
                                ALLOWED.add(p)
                                res["files"].setdefault(tab, {}).setdefault(cat, []).append(
                                    {"path": p, "name": os.path.splitext(n)[0], "kind": kind_of(p)})
                elif tab in ("Effects",) and cat.lower().endswith(".json"):
                    load_list(folder, res["looks"], LOOK_KEYS)
        titles = os.path.join(PACKS_DIR, pack, "Titles")
        if os.path.isdir(titles):
            for n in sorted(os.listdir(titles)):
                if n.lower().endswith(".json"):
                    load_list(os.path.join(titles, n), res["titles"], TITLE_KEYS)
    return res


def load_list(path, into, keys):
    try:
        if os.path.getsize(path) > 5 << 20 or not inside(path, PACKS_DIR):
            return
        with open(path, encoding="utf-8") as f:
            items = [x for x in map(lambda p: clean_preset(p, keys), json.load(f)) if x]
        if items:
            into.setdefault(os.path.splitext(os.path.basename(path))[0], []).extend(items)
    except (OSError, ValueError, TypeError):
        pass  # a broken pack file is skipped, not fatal


_VIRTUAL_GPU_WORDS = ("basic display", "basic render", "remote desktop", "hyper-v", "parsec", "virtual", "indirect display", "llvmpipe")


def detect_gpus():
    if GPU_STATE["devs_done"]:
        return GPU_NAMES
    found = []
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\VIDEO") as vm:
                i = 0
                while True:
                    try:
                        _, val, _ = winreg.EnumValue(vm, i)
                        i += 1
                    except OSError:
                        break
                    m = re.search(r"\\Registry\\Machine\\(.+)", str(val), re.I)
                    if not m:
                        continue
                    try:
                        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, m.group(1)) as sk:
                            desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                            d = str(desc).strip()
                            if d and not any(w in d.lower() for w in _VIRTUAL_GPU_WORDS) and d not in found:
                                found.append(d)
                    except OSError:
                        pass
        except Exception:
            pass
        if not found:
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                                   capture_output=True, text=True, timeout=3, creationflags=NOWIN)
                for line in r.stdout.splitlines():
                    d = line.strip()
                    if d and not any(w in d.lower() for w in _VIRTUAL_GPU_WORDS) and d not in found:
                        found.append(d)
            except Exception:
                pass
    elif sys.platform == "darwin":
        try:
            r = subprocess.run(["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True, timeout=3)
            for m in re.finditer(r"Chipset Model:\s*(.+)", r.stdout):
                d = m.group(1).strip()
                if d and d not in found:
                    found.append(d)
        except Exception:
            pass
    else:
        try:
            r = subprocess.run(["lspci"], capture_output=True, text=True, timeout=3)
            for m in re.finditer(r"(?:VGA compatible controller|3D controller|Display controller):\s*(.+)", r.stdout):
                d = re.sub(r"\s*\(rev [^)]+\)\s*$", "", m.group(1)).strip()
                if d and not any(w in d.lower() for w in _VIRTUAL_GPU_WORDS) and d not in found:
                    found.append(d)
        except Exception:
            pass

    def rank(n):
        nl = n.lower()
        if any(k in nl for k in ("nvidia", "geforce", "rtx", "gtx", "quadro", "radeon rx", "arc ")):
            return 0
        if any(k in nl for k in ("amd", "radeon", "apple")):
            return 1
        return 2

    found.sort(key=rank)
    GPU_NAMES[:] = found
    GPU_STATE["devs_done"] = True
    return GPU_NAMES


def gpu_name_for(enc, gpus):
    if not enc or not gpus:
        return ""
    rules = {
        "nvenc": ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla"),
        "amf": ("amd", "radeon", "ati "),
        "qsv": ("intel", "arc", "iris", "uhd", "hd graphics"),
        "videotoolbox": ("apple", "m1", "m2", "m3", "m4", "radeon"),
    }
    for tag, words in rules.items():
        if tag in enc:
            for g in gpus:
                if any(w in g.lower() for w in words):
                    return g
            return ""
    return gpus[0]


def find_gpu():
    if GPU_STATE["done"]:
        return GPU
    with GPU_LOCK:
        if GPU_STATE["done"]:
            return GPU
        if not ffmpeg():
            GPU_STATE["done"] = True
            return GPU
        gpus = detect_gpus()
        chain = ("_nvenc", "_amf", "_qsv", "_videotoolbox", "_mf")
        def probe_codec(codec):
            for sfx_e in chain:
                enc = codec + sfx_e
                r = ff(["-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=0.2", "-c:v", enc, *gpu_args(enc, 1), "-pix_fmt", "yuv420p", "-f", "null", "-"])
                if not r.returncode:
                    return codec, enc
            return codec, None

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            for codec, enc in pool.map(probe_codec, ("h264", "hevc")):
                if enc:
                    GPU[codec] = enc
                    matched = gpu_name_for(enc, gpus)
                    if matched:
                        GPU_BY_CODEC_NAME[codec] = matched
        GPU_STATE["done"] = True
        return GPU


def ffmpeg():
    c = FFMPEG_CACHE.get("path")
    if c and os.path.isfile(c):
        return c
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    cands = [
        os.environ.get("KLIPKIT_FFMPEG"),
        settings().get("ffmpeg"),
        os.path.join(FFMPEG_DIR, exe),
        os.path.join(APP_DIR, exe),
        shutil.which("ffmpeg"),
    ]
    if os.name == "nt":
        la = os.environ.get("LOCALAPPDATA") or ""
        cands += [
            r"C:\ffmpeg\bin\ffmpeg.exe",
            os.path.join(la, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
            r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
        ]
    for p in cands:
        if isinstance(p, str) and p and os.path.isfile(p):
            FFMPEG_CACHE["path"] = p
            return p
    return None


def download_ffmpeg():
    import urllib.request
    import zipfile
    url_zip = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    os.makedirs(FFMPEG_DIR, exist_ok=True)
    dst = os.path.join(FFMPEG_DIR, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    tmp_zip = dst + ".download.zip"
    tmp_exe = dst + ".tmp.exe"
    try:
        req = urllib.request.Request(url_zip, headers={"User-Agent": "KlipKit/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp_zip, "wb") as out:
            shutil.copyfileobj(resp, out)
        with zipfile.ZipFile(tmp_zip) as zf:
            member = next((n for n in zf.namelist() if n.lower().endswith("/bin/ffmpeg.exe") or n.lower() == "ffmpeg.exe"), None)
            if not member:
                return {"error": "Downloaded archive did not contain ffmpeg.exe."}
            with zf.open(member) as src, open(tmp_exe, "wb") as out:
                shutil.copyfileobj(src, out)
        os.replace(tmp_exe, dst)
        FFMPEG_CACHE["path"] = dst
        GPU.clear()
        GPU_BY_CODEC_NAME.clear()
        GPU_STATE["done"] = False
        find_gpu()
        return {"ok": True, "path": dst, "gpu": bool(GPU), "gpu_codecs": dict(GPU),
                "gpu_devices": list(GPU_NAMES), "gpu_names": dict(GPU_BY_CODEC_NAME)}
    except Exception as e:
        return {"error": str(e)}
    finally:
        for t in (tmp_zip, tmp_exe):
            if os.path.exists(t):
                try:
                    os.unlink(t)
                except OSError:
                    pass


def ff(args):
    exe = ffmpeg()
    if not exe:
        raise RuntimeError("FFmpeg is not installed yet. Use File -> Get FFmpeg & Extra Packs to download or locate ffmpeg.exe.")
    return subprocess.run([exe, "-hide_banner", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=NOWIN)


def run(args, total=None):
    """Run ffmpeg. With total (seconds of output), report progress in PROGRESS while it runs."""
    exe = ffmpeg()
    if not exe:
        raise RuntimeError("FFmpeg is not installed yet. Use File -> Get FFmpeg & Extra Packs to download or locate ffmpeg.exe.")
    if not total:
        r = ff(["-y", *args])
        if r.returncode:
            raise RuntimeError(r.stderr[-1500:])
        return
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen([exe, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1", *args],
                             stdout=subprocess.PIPE, stderr=err, creationflags=NOWIN)
        EXPORT_PROC["p"] = p
        try:
            for line in p.stdout:
                if line.startswith(b"out_time_us="):
                    try:
                        PROGRESS["p"] = min(1.0, int(line[12:]) / 1e6 / total)
                    except ValueError:
                        pass  # "N/A" before the first frame
            rc = p.wait()
        finally:
            if EXPORT_PROC["p"] is p:
                EXPORT_PROC["p"] = None
        if EXPORT_PROC["cancel"]:
            raise ExportCancelled("Export cancelled.")
        if rc:
            err.seek(0)
            raise RuntimeError(err.read().decode("utf-8", "replace")[-1500:])


def find(pat, s):
    m = re.search(pat, s)
    return m.group(1) if m else None


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    return "image" if ext in IMAGE_EXT else "audio" if ext in AUDIO_EXT else "lut" if ext in LUT_EXT else "video"


def probe(path):
    err = ff(["-i", path]).stderr
    return {"v": find(r"Video: (\w+)", err), "size": find(r"Video: .*? (\d{2,5}x\d{2,5})[ ,]", err),
            "fps": find(r"Video: .*?([\d.]+) fps", err), "tbr": find(r"Video: .*?([\d.]+) tbr", err),
            "tbn": find(r"Video: .*?([\d.]+k?) tbn", err), "a": find(r"Audio: (\w+)", err),
            "ch": find(r"Audio: .*? Hz, ([^,]+)", err)}


def is_vfr(info):
    try:
        return abs(float(info["fps"]) - float(info["tbr"])) > 1.0
    except (KeyError, TypeError, ValueError):
        return False


def duration(path):
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", ff(["-i", path]).stderr)
    if not m:
        return 0.0
    h, m_, s = m.groups()
    return int(h) * 3600 + int(m_) * 60 + float(s)


def peaks(path):
    """Loudness peaks, 40 per second, 0-128. Used to draw waveforms on audio clips."""
    if path not in PEAKS:
        r = subprocess.run([ffmpeg(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "4000", "-f", "u8", "-"],
                           capture_output=True, creationflags=NOWIN)
        d, n = r.stdout, 100  # 4000 samples/s / 40 = 100 per peak
        PEAKS[path] = [max(max(s) - 128, 128 - min(s)) for s in (d[i:i + n] for i in range(0, len(d), n))]
    return PEAKS[path]


# ---------------------------------------------------------------- export

def clip_len(c):
    return (c["out"] - c["in"]) / c.get("speed", 1)


def clip_end(c):
    return c["start"] + clip_len(c)


def plan(tracks, exact, w=0, h=0):
    """Returns (lossless_copy, infos, note). Copy only works for one plain video track with no gaps or effects."""
    infos = {c["path"]: probe(c["path"]) for t in tracks for c in t["clips"] if c["type"] not in ("image", "fx", "tr")}
    used = [t for t in tracks if t["clips"]]
    if exact:
        return False, infos, ""
    clips = sorted(used[0]["clips"], key=lambda c: c["start"]) if len(used) == 1 else []
    simple = len(used) == 1 and used[0]["kind"] == "video" and all(
        c["type"] == "video" and c["audio"] and all(c[k] == v for k, v in DEFAULTS.items()) and not c.get("eq")
        and not c.get("lut") and not c.get("tr") for c in clips)
    pos = 0.0
    for c in clips:
        simple = simple and abs(c["start"] - pos) < 0.02
        pos = clip_end(c)
    if simple and clips:
        sizes = {tuple(infos[c["path"]].values()) for c in clips}
        first = infos[clips[0]["path"]]
        codecs = first["v"] in ("h264", "hevc") and first["a"] in ("aac", "mp3")
        vfr_cut = is_vfr(first) and (len(clips) > 1 or clips[0]["in"] > 0.05)
        if not vfr_cut and codecs and len(sizes) == 1 and (not w or first["size"] == f"{w}x{h}"):
            return True, infos, ""
    return False, infos, ("Your project uses layers, images, text, effects, separate audio, gaps, variable frame rates "
                          "or different video formats, so it was saved at high quality (re-encoded) instead of a direct copy.")


def export(tracks, copy, infos, w, h, out, short=0, audio_only=False, **kw):
    if copy:
        # copy is only chosen when a single layer has clips
        export_copy(sorted((c for t in tracks for c in t["clips"]), key=lambda c: c["start"]), out)
    else:
        export_layers(tracks, infos, w, h, out, short, "mp3" if audio_only else kw.pop("fmt", "mp4"), **kw)


def export_copy(clips, out):
    # shortcut: stream copy starts each cut on a keyframe, so it can be a fraction of a second early; "Exact cuts" fixes it.
    lines = []
    for c in clips:
        lines += ["file '%s'" % c["path"].replace("\\", "/").replace("'", "'\\''"),
                  "inpoint %.3f" % c["in"], "outpoint %.3f" % c["out"]]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    try:
        run(["-f", "concat", "-safe", "0", "-i", f.name, "-map", "0:v:0", "-map", "0:a:0?",
             "-c", "copy", "-avoid_negative_ts", "make_zero", out], total=clip_end(clips[-1]))
    finally:
        os.unlink(f.name)


def colour_mix(c):
    """Brightness and warm/cool as per-channel multipliers. The page builds the same matrix for its SVG filter."""
    b, t = c["bri"], c["temp"]
    return b * (1 + .3 * t), b * (1 + .05 * t), b * (1 - .3 * t)


def colour_mix_filters(c, tail=""):
    """FFmpeg colorchannelmixer caps each gain at [-2, 2], so values in (2, 4] split cleanly across two passes."""
    rgb = [min(4.0, max(0.0, v)) for v in colour_mix(c)]
    p1 = [min(2.0, v) for v in rgb]
    out = [f"colorchannelmixer=rr={p1[0]:.3f}:gg={p1[1]:.3f}:bb={p1[2]:.3f}{tail}"]
    if any(v > 2.0 for v in rgb):
        p2 = [v / 2.0 if v > 2.0 else 1.0 for v in rgb]
        out.append(f"colorchannelmixer=rr={p2[0]:.3f}:gg={p2[1]:.3f}:bb={p2[2]:.3f}{tail}")
    return out


def visual_filter(c, W, H, fps="30"):
    """crop -> rotate -> fit into the frame (times size) -> colour -> blur -> fades -> move to its time.
    The page previews the same. A transition comes in over a transparent full frame, so it needs the clip placed first."""
    D, f = clip_len(c), []
    if c["cl"] or c["cr"] or c["ct"] or c["cb"]:
        f.append(f"crop=iw*{1 - c['cl'] - c['cr']:.4f}:ih*{1 - c['ct'] - c['cb']:.4f}:iw*{c['cl']:.4f}:ih*{c['ct']:.4f}")
    if c["sy"] != 1:  # stretched taller or wider ("keep shape" off), along the picture's own up-down like the preview
        f.append(f"scale=iw:trunc(ih*{c['sy']:.4f}/2)*2,setsar=1")
    if c["rot"]:
        f.append({90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[c["rot"]])
    f.append(f"scale={max(2, round(W * c['scale']))}:{max(2, round(H * c['scale']))}:force_original_aspect_ratio=decrease,setsar=1")
    if c.get("lut"):  # a 3D LUT colour file, copied to a safe name in the export's temp folder
        f.append("lut3d=file='%s'" % c["lut"].replace("\\", "/").replace(":", "\\:"))
    if c["con"] != 1 or c["sat"] != 1:
        f.append(f"eq=contrast={c['con']:.3f}:saturation={c['sat']:.3f}")
    if c["blur"]:  # blur is in 1080p pixels so it looks the same at any export size
        f.append(f"gblur=sigma={c['blur'] * H / 1080:.2f}")
    f.append("format=rgba")
    if c["bri"] != 1 or c["temp"]:  # multiply like the preview's colour matrix, not eq's add
        f.extend(colour_mix_filters(c))
    if c["sh"]:  # drop shadow down-right, before the turn like the preview's CSS drop-shadow (blur = 2 sigma)
        d, s = c["sdist"] * H / 1080 / math.sqrt(2), c["sblur"] * H / 1080 / 2
        m, o = math.ceil(d + 3 * s) + 2, round(d)
        f.append(f"split[s{{k}}a][s{{k}}b];[s{{k}}a]colorchannelmixer=rr=0:gg=0:bb=0:aa={c['sop']:.3f},"
                 f"pad=iw+{2 * m}:ih+{2 * m}:{m + o}:{m + o}:color=black@0,gblur=sigma={max(s, .01):.2f}[s{{k}}s];"
                 f"[s{{k}}b]pad=iw+{2 * m}:ih+{2 * m}:{m}:{m}:color=black@0[s{{k}}c];[s{{k}}s][s{{k}}c]overlay=0:0:format=auto,format=rgba")
    if c["ang"]:  # any angle, clockwise like CSS; the frame grows so nothing is cut off and the centre stays put
        a = f"{c['ang']:.3f}*PI/180"
        f.append(f"rotate=a={a}:ow=rotw({a}):oh=roth({a}):c=none")
    if c["op"] < 1:
        f.append(f"colorchannelmixer=aa={c['op']:.3f}")
    f.append(f"setpts=(PTS-STARTPTS)/{c['speed']:g}")
    tr = c["fin"] and c.get("tr") not in ("", "fade", None)
    if c["fin"] and not tr:
        f.append(f"fade=t=in:st=0:d={c['fin']:.3f}:alpha=1")
    if c["fout"]:
        f.append(f"fade=t=out:st={D - c['fout']:.3f}:d={c['fout']:.3f}:alpha=1")
    if not tr:
        return ",".join(f + [f"setpts=PTS+{c['start']:.3f}/TB"]), False
    xf_name = c["tr"] if c["tr"] in XFADE_BUILTIN else "fade"
    # place on a transparent canvas, then xfade from transparent: B is revealed over whatever is below it
    pos = f"x=(W-w)/2{c['x'] * W:+.1f}:y=(H-h)/2{c['y'] * H:+.1f}"
    canvas = f"color=black@0:s={W}x{H}:r={fps}:d={D:.3f},format=rgba"
    fade_src = f"color=black@0:s={W}x{H}:r={fps}:d={c['fin']:.3f},format=yuva444p,settb=AVTB"
    return (f"{canvas}[cv{{k}}];[{{k}}:v:0]{','.join(f)}[c{{k}}];[cv{{k}}][c{{k}}]overlay={pos}:format=auto:eof_action=endall,"
            f"fps={fps},format=yuva444p,settb=AVTB[p{{k}}];{fade_src}[t{{k}}];"
            f"[t{{k}}][p{{k}}]xfade=transition={xf_name}:duration={c['fin']:.3f}:offset=0,format=rgba,"
            f"setpts=PTS+{c['start']:.3f}/TB"), True


def tempo(speed):
    """atempo only accepts 0.5-2, so chain it for 0.25x or 4x."""
    out = []
    while speed > 2:
        out.append("atempo=2")
        speed /= 2
    while speed < 0.5:
        out.append("atempo=0.5")
        speed /= 0.5
    return out + ([f"atempo={speed:g}"] if speed != 1 else [])


def _optical_tr_filter(kind, arg, l, w, h, fps, dur):
    if kind == "flash":
        d2 = max(0.02, dur / 2.0)
        return (
            f"[{l}from]trim=duration={d2:.3f},setpts=PTS-STARTPTS,fade=t=out:st=0:d={d2:.3f}:c={arg}[{l}f0];"
            f"[{l}to]trim=start={d2:.3f},setpts=PTS-STARTPTS,fade=t=in:st=0:d={d2:.3f}:c={arg}[{l}f1];"
            f"[{l}f0][{l}f1]concat=n=2:v=1:a=0,fps={fps},setsar=1[{l}seg]"
        )
    if kind == "whip":
        dirc, amt = arg.split(":")
        ax = int(amt) if dirc in ("left", "right") else 1
        ay = int(amt) if dirc in ("up", "down") else 1
        return (
            f"[{l}from]avgblur=sizeX={ax}:sizeY={ay}[{l}wa];"
            f"[{l}to]avgblur=sizeX={ax}:sizeY={ay}[{l}wb];"
            f"[{l}wa][{l}wb]xfade=transition=slide{dirc}:duration={dur:.3f}:offset=0,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]"
        )
    if kind == "spin":
        ang = float(arg)
        return (
            f"[{l}from]rotate='{ang:.3f}*t/{dur:.3f}':ow={w}:oh={h}:c=black,setsar=1,settb=AVTB[{l}sa];"
            f"[{l}to]rotate='{-ang:.3f}*(1-t/{dur:.3f})':ow={w}:oh={h}:c=black,setsar=1,settb=AVTB[{l}sb];"
            f"[{l}sa][{l}sb]xfade=transition=fade:duration={dur:.3f}:offset=0,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]"
        )
    if kind == "zoom":
        mode, sc, bl = arg.split(":")
        sc, bl = float(sc), int(bl)
        bf = f",gblur=sigma={bl}" if bl > 0 else ""
        if mode == "in":
            f0 = f"scale=w='trunc({w}*(1+{(sc-1):.3f}*t/{dur:.3f})/2)*2':h='trunc({h}*(1+{(sc-1):.3f}*t/{dur:.3f})/2)*2':eval=frame,crop={w}:{h}:(iw-{w})/2:(ih-{h})/2"
            f1 = f"scale=w='trunc({w}*({sc:.3f}-{(sc-1):.3f}*t/{dur:.3f})/2)*2':h='trunc({h}*({sc:.3f}-{(sc-1):.3f}*t/{dur:.3f})/2)*2':eval=frame,crop={w}:{h}:(iw-{w})/2:(ih-{h})/2"
        elif mode == "out":
            f0 = f"scale=w='max(16,trunc({w}*(1-0.45*t/{dur:.3f})/2)*2)':h='max(16,trunc({h}*(1-0.45*t/{dur:.3f})/2)*2)':eval=frame,pad={w}:{h}:({w}-iw)/2:({h}-ih)/2:black"
            f1 = f"scale=w='max(16,trunc({w}*(0.55+0.45*t/{dur:.3f})/2)*2)':h='max(16,trunc({h}*(0.55+0.45*t/{dur:.3f})/2)*2)':eval=frame,pad={w}:{h}:({w}-iw)/2:({h}-ih)/2:black"
        elif mode == "pulse":
            f0 = f"scale=w='trunc({w}*(1+{(sc-1):.3f}*sin(PI*t/{dur:.3f}))/2)*2':h='trunc({h}*(1+{(sc-1):.3f}*sin(PI*t/{dur:.3f}))/2)*2':eval=frame,crop={w}:{h}:(iw-{w})/2:(ih-{h})/2"
            f1 = f0
        else:
            cx = "0" if mode[1] == "l" else f"(iw-{w})"
            cy = "0" if mode[0] == "t" else f"(ih-{h})"
            f0 = f"scale=w='trunc({w}*(1+{(sc-1):.3f}*t/{dur:.3f})/2)*2':h='trunc({h}*(1+{(sc-1):.3f}*t/{dur:.3f})/2)*2':eval=frame,crop={w}:{h}:{cx}:{cy}"
            f1 = f"scale=w='trunc({w}*({sc:.3f}-{(sc-1):.3f}*t/{dur:.3f})/2)*2':h='trunc({h}*({sc:.3f}-{(sc-1):.3f}*t/{dur:.3f})/2)*2':eval=frame,crop={w}:{h}:{cx}:{cy}"
        return (
            f"[{l}from]{f0}{bf},setsar=1,settb=AVTB[{l}za];"
            f"[{l}to]{f1}{bf},setsar=1,settb=AVTB[{l}zb];"
            f"[{l}za][{l}zb]xfade=transition=fade:duration={dur:.3f}:offset=0,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]"
        )
    sub, amt, xf = arg.split(":")
    amt = int(amt)
    if sub == "h":
        gf, gf2 = f"rgbashift=rh={amt}:bh=-{amt}", f"rgbashift=rh=-{amt}:bh={amt}"
    elif sub == "v":
        gf, gf2 = f"rgbashift=rv={amt}:bv=-{amt}", f"rgbashift=rv=-{amt}:bv={amt}"
    elif sub == "noise":
        gf = gf2 = f"noise=alls={amt}:allf=t"
    else:
        gf = gf2 = f"rgbashift=rh=12:bh=-12,gblur=sigma={amt/4:.1f}"
    return (
        f"[{l}from]{gf},setsar=1,settb=AVTB[{l}ga];"
        f"[{l}to]{gf2},setsar=1,settb=AVTB[{l}gb];"
        f"[{l}ga][{l}gb]xfade=transition={xf}:duration={dur:.3f}:offset=0,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]"
    )


def export_layers(tracks, infos, w, h, out, short=0, fmt="mp4", fps=0, quality=0, gpu=False, frame=None, max_mb=0):
    """Draw every layer and mix every sound. fmt picks the file type; frame=t saves one picture at t instead."""
    audio_only, gif = fmt == "mp3", fmt == "gif"
    vids = [c for t in tracks if t["kind"] == "video" for c in t["clips"] if c["type"] == "video"]
    first = infos[vids[0]["path"]] if vids else {}
    if not (w and h):
        img_size = None
        if not first.get("size"):
            imgs = [c for t in tracks if t["kind"] == "video" for c in t["clips"]
                    if c["type"] == "image" and not c.get("text") and c.get("path")]
            if imgs:
                img_size = probe(imgs[0]["path"]).get("size")
        w, h = map(int, (first.get("size") or img_size or "1920x1080").split("x"))
    if short:  # export size preset: shorter side becomes `short`
        w, h = w * short / min(w, h), h * short / min(w, h)
    w, h = int(round(w / 2)) * 2, int(round(h / 2)) * 2  # libx264 needs even sizes
    fps = str(fps or first.get("fps") or "30")
    if fmt == "mpeg2":  # MPEG-2 only allows standard frame rates
        fps = str(min((24, 25, 30, 50, 60), key=lambda r: abs(r - float(fps))))
    if gif:
        fps = str(min(15.0, float(fps)))
    end = max(clip_end(c) for t in tracks for c in t["clips"])
    mute = frame is not None or gif  # a picture or a GIF has no sound
    if frame is not None:
        audio_only, frame = False, min(max(0.0, frame), max(0.0, end - 0.5 / float(fps)))
        # Slice to a tight window around `frame` so late snapshots in long videos don't decode from 00:00:00.
        active_trs = [c for t in tracks if t["kind"] == "video" for c in t["clips"]
                      if c["type"] == "tr" and c["start"] <= frame <= clip_end(c)]
        if active_trs:
            win_start = max(0.0, min(b["start"] for b in active_trs) - 0.05)
            win_end = min(end, max(clip_end(b) for b in active_trs) + 0.15)
        else:
            win_start, win_end = max(0.0, frame - 0.1), min(end, frame + 0.2)
        for t in tracks:
            if t["kind"] != "video":
                continue
            for c in t["clips"]:
                if c["type"] == "tr" or clip_end(c) <= win_start or c["start"] >= win_end:
                    continue
                if c.get("fin") and c["start"] <= frame < c["start"] + c["fin"]:
                    win_start = min(win_start, c["start"])
                    if c.get("tr"):
                        win_end = max(win_end, min(end, c["start"] + c["fin"] + 0.05))
                if c.get("fout") and clip_end(c) - c["fout"] < frame <= clip_end(c):
                    win_end = max(win_end, clip_end(c))
                    if win_start > c["start"]:
                        win_start = min(win_start, max(0.0, clip_end(c) - c["fout"] - 0.05))
        tr_set, snap_tracks = {id(b) for b in active_trs}, []
        for t in tracks:
            if t["kind"] != "video":
                continue
            sclips = []
            for c in t["clips"]:
                if c["type"] == "tr":
                    if id(c) in tr_set:
                        sclips.append({**c, "start": max(0.0, c["start"] - win_start)})
                    continue
                ce = clip_end(c)
                if ce <= win_start + 1e-4 or c["start"] >= win_end - 1e-4:
                    continue
                s0, s1 = max(win_start, c["start"]), min(win_end, ce)
                skip = s0 - c["start"]
                nc = {**c, "start": s0 - win_start, "audio": False}
                if nc["type"] == "fx":
                    nc["in"], nc["out"], nc["speed"] = 0.0, max(0.05, s1 - s0), 1
                else:
                    if skip > 1e-4:
                        nc["fin"], nc["tr"] = 0, ""
                    if s1 < ce - 1e-4:
                        nc["fout"] = 0
                    if nc["type"] == "image":
                        nc["in"], nc["out"] = 0.0, max(0.05, (s1 - s0) * nc["speed"])
                    else:
                        nc["in"] = c["in"] + skip * nc["speed"]
                        nc["out"] = min(c["out"], c["in"] + (s1 - c["start"]) * nc["speed"])
                        if s1 < ce - 1e-4:
                            nc["out"] = max(nc["out"], min(c["out"], nc["in"] + 0.05))
                if nc["out"] > nc["in"] + 1e-4:
                    sclips.append(nc)
            if sclips:
                snap_tracks.append({**t, "clips": sclips})
        tracks = snap_tracks
        end = max([0.1, win_end - win_start, *(clip_end(c) for t in tracks for c in t["clips"])]) if tracks else 0.2
        frame = min(max(0.0, frame - win_start), max(0.0, end - 0.5 / float(fps))) if tracks else 0.0
    args, filt, vlast, k = [], [], None, 0
    if not audio_only:
        args += ["-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}:d={end:.3f}"]
        vlast, k = "0:v", 1
    args += ["-f", "lavfi", "-t", f"{end:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    auds, k = [f"[{k}:a]"], k + 1
    # clips marked "lower the others" (a voice-over): every other sound dips while they play
    ducks = [c for t in tracks for c in t["clips"] if c["duck"] and (c["type"] == "audio" or c["type"] == "video" and c["audio"])]

    def add_audio(c):
        a = []
        # mono goes to both speakers at full volume (ffmpeg's automatic upmix is 3 dB quieter)
        if infos[c["path"]]["ch"] == "mono":
            a.append("pan=stereo|c0=c0|c1=c0")
        a += ["aresample=48000", "aformat=channel_layouts=stereo", *tempo(c["speed"])]
        if c["pitch"]:  # higher or lower voice, same speed
            a.append(f"rubberband=pitch={2 ** (c['pitch'] / 12):.5f}")
        if c["dn"]:
            a.append(f"afftdn=nr={6 + 30 * c['dn']:.1f}")
        for kind, fr, g in EQ[c.get("eq") or ""]:
            a.append({"lowshelf": f"bass=f={fr}:g={g}", "highshelf": f"treble=f={fr}:g={g}", "highpass": f"highpass=f={fr}",
                      "lowpass": f"lowpass=f={fr}", "peaking": f"equalizer=f={fr}:t=q:w=1:g={g}"}[kind])
        if c["pan"]:  # balance: the far side gets quieter, the near side stays as it is
            a.append(f"pan=stereo|c0={min(1, 1 - c['pan']):.3f}*c0|c1={min(1, 1 + c['pan']):.3f}*c1")
        if c["vol"] != 1:
            a.append(f"volume={c['vol']:.3f}")
        if c["fin"]:
            a.append(f"afade=t=in:st=0:d={c['fin']:.3f}")
        if c["fout"]:
            a.append(f"afade=t=out:st={clip_len(c) - c['fout']:.3f}:d={c['fout']:.3f}")
        a.append(f"adelay={round(c['start'] * 1000)}:all=1")
        dips = [f"{o['duck']:.3f}*clip(min((t{.3 - o['start']:+.3f})/0.3,({clip_end(o) + .3:.3f}-t)/0.3),0,1)"
                for o in ducks if o is not c and o["start"] < clip_end(c) + .3 and clip_end(o) > c["start"] - .3]
        if dips:  # timeline times, so it goes after adelay; 0.3 s ramps like the preview
            e = "0"
            for x in dips:  # ffmpeg's max() takes two values
                e = f"max({e},{x})"
            a.append(f"volume='1-min(1,{e})':eval=frame")
        filt.append(f"[{k}:a:0]" + ",".join(a) + f"[a{k}]")
        auds.append(f"[a{k}]")

    def src(c):
        return ["-ss", f"{c['in']:.3f}", "-t", f"{c['out'] - c['in']:.3f}", "-i", c["path"]]

    # Top track in the list is the top layer, so draw from the bottom track up.
    trs = sorted((c for t in tracks if t["kind"] == "video" for c in t["clips"] if c["type"] == "tr"), key=lambda c: c["start"])
    edges = sorted({p for t in tracks if t["kind"] == "video" for c in t["clips"]
                    if c["type"] not in ("fx", "tr", "grid") for p in (c["start"], clip_end(c))})
    starts = [c["start"] for t in tracks if t["kind"] == "video" for c in t["clips"] if c["type"] not in ("fx", "tr", "grid")]
    ends = [clip_end(c) for t in tracks if t["kind"] == "video" for c in t["clips"] if c["type"] not in ("fx", "tr", "grid")]
    for t in reversed([t for t in tracks if t["kind"] == "video"]):
        for c in t["clips"]:
            if c["type"] == "tr":
                continue
            if c["type"] == "fx":  # an effect block: change the picture made so far (the rows below) while it plays
                on, f = f"enable='between(t,{c['start']:.3f},{clip_end(c):.3f})'", []
                if c["con"] != 1 or c["sat"] != 1:
                    f.append(f"eq=contrast={c['con']:.3f}:saturation={c['sat']:.3f}:{on}")
                if c["bri"] != 1 or c["temp"]:
                    f.append("format=rgba," + ",".join(colour_mix_filters(c, ":" + on)))
                if c["blur"]:
                    f.append(f"gblur=sigma={c['blur'] * h / 1080:.2f}:{on}")
                if f and not audio_only:
                    filt.append(f"[{vlast}]{','.join(f)}[fx{len(filt)}]")
                    vlast = f"fx{len(filt) - 1}"
                continue
            sound = c["type"] == "video" and c["audio"] and infos[c["path"]]["a"]
            if audio_only:
                if sound:
                    args += src(c)
                    add_audio(c)
                    k += 1
                continue
            if c["type"] == "image":
                args += ["-loop", "1", "-framerate", fps, "-t", f"{clip_len(c):.3f}", "-i", c["path"]]
            else:
                args += src(c)
            chain, full = visual_filter(c, w, h, fps)
            filt.append((chain if full else f"[{k}:v:0]{chain}").replace("{k}", str(k)) + f"[l{k}]")
            pos = "x=0:y=0" if full else f"x=(W-w)/2{c['x'] * w:+.1f}:y=(H-h)/2{c['y'] * h:+.1f}"
            filt.append(f"[{vlast}][l{k}]overlay={pos}:eof_action=pass:"
                        f"enable='between(t,{c['start']:.3f},{clip_end(c):.3f})'[o{k}]")
            vlast = f"o{k}"
            if sound and not mute:
                add_audio(c)
            k += 1
    for t in tracks:
        for c in (t["clips"] if t["kind"] == "audio" and not mute else []):
            if infos[c["path"]]["a"]:
                args += src(c)
                add_audio(c)
                k += 1
    tr_tmp = tempfile.TemporaryDirectory(prefix="vtr_")
    try:
        if not audio_only and trs:
            import zipfile
            lz_path = os.path.join(TR_DIR, "_lumas.zip") if TR_DIR else None
            lz = zipfile.ZipFile(lz_path) if lz_path and os.path.isfile(lz_path) else None
            f_r, prev_t1 = float(fps), 0.0
            try:
                for idx, b in enumerate(trs):
                    t0 = max(prev_t1, min(end, b["start"]))
                    t1 = min(end, clip_end(b))
                    dur = t1 - t0
                    if dur < 0.05:
                        continue
                    prev_t1 = t1
                    mid = (t0 + t1) / 2
                    inside_e = [e for e in edges if t0 + 0.04 < e < t1 - 0.04]
                    if inside_e:
                        cut = min(inside_e, key=lambda e: abs(e - mid))
                    elif any(abs(s - t0) <= 0.06 for s in starts) and not any(abs(e - t0) <= 0.06 for e in ends):
                        cut = t0
                    elif any(abs(e - t1) <= 0.06 for e in ends) and not any(abs(s - t1) <= 0.06 for s in starts):
                        cut = t1
                    else:
                        cut = mid
                    l = f"tr{idx}_"
                    need_pre, need_post = t0 > 0.04, end - t1 > 0.04
                    splits = [f"[{l}vf]", f"[{l}vt]"] if cut > t0 + 0.04 and cut < t1 - 0.04 else [f"[{l}vc]"]
                    if need_pre:
                        splits.insert(0, f"[{l}vp]")
                    if need_post:
                        splits.append(f"[{l}vq]")
                    filt.append(f"[{vlast}]fps={fps},setsar=1,format=yuv420p,split={len(splits)}{''.join(splits)}")
                    parts = []
                    if need_pre:
                        filt.append(f"[{l}vp]trim=start=0:end={t0:.3f},setpts=PTS-STARTPTS,setsar=1[{l}pre]")
                        parts.append(f"[{l}pre]")
                    if cut <= t0 + 0.04:
                        filt.append(f"color=c=black:s={w}x{h}:r={fps}:d={dur:.3f},setsar=1,settb=AVTB,format=yuv420p[{l}from]")
                        filt.append(f"[{l}vc]trim=start={t0:.3f}:end={t1:.3f},setpts=PTS-STARTPTS,fps={fps},trim=duration={dur:.3f},setsar=1,settb=AVTB[{l}to]")
                    elif cut >= t1 - 0.04:
                        filt.append(f"[{l}vc]trim=start={t0:.3f}:end={t1:.3f},setpts=PTS-STARTPTS,fps={fps},trim=duration={dur:.3f},setsar=1,settb=AVTB[{l}from]")
                        filt.append(f"color=c=black:s={w}x{h}:r={fps}:d={dur:.3f},setsar=1,settb=AVTB,format=yuv420p[{l}to]")
                    else:
                        pad_s = max(1, round((cut - t0) * f_r) + 2)
                        pad_e = max(1, round((t1 - cut) * f_r) + 2)
                        filt.append(f"[{l}vf]trim=start={t0:.3f}:end={cut:.3f},setpts=PTS-STARTPTS,fps={fps},tpad=stop={pad_e}:stop_mode=clone,trim=duration={dur:.3f},setsar=1,settb=AVTB[{l}from]")
                        filt.append(f"[{l}vt]trim=start={cut:.3f}:end={t1:.3f},setpts=PTS-STARTPTS,split[{l}a][{l}b];[{l}a]trim=end_frame=1,loop={pad_s}:1:0,setpts=N/{fps}/TB[{l}p];[{l}p][{l}b]concat=n=2:v=1:a=0,fps={fps},trim=duration={dur:.3f},setsar=1,settb=AVTB[{l}to]")
                    tid = b["tr"] or "fade"
                    meta = TR_BY_ID.get(tid)
                    if meta and meta["kind"] == "luma" and lz and meta["arg"] in lz.namelist():
                        mp = os.path.join(tr_tmp.name, f"{l}.png")
                        with open(mp, "wb") as mf:
                            mf.write(lz.read(meta["arg"]))
                        mk, rk = k, k + 1
                        k += 2
                        args += ["-loop", "1", "-framerate", fps, "-t", f"{dur:.3f}", "-i", mp,
                                 "-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"color=c=black:s=2x2:r={fps}"]
                        filt.append(
                            f"[{rk}:v:0]format=gray,geq=lum='clip(round(255*T/{dur:.3f}),0,255)',scale={w}:{h}:flags=neighbor[{l}rp];"
                            f"[{mk}:v:0]scale={w}:{h},format=gray[{l}ms];"
                            f"[{l}rp][{l}ms]lut2=c0='clip(255*((x/255)*1.10-(y/255))/0.10,0,255)'[{l}al];"
                            f"[{l}from]format=yuv420p[{l}fa];[{l}to]format=rgba[{l}fb];"
                            f"[{l}fb][{l}al]alphamerge[{l}ov];"
                            f"[{l}fa][{l}ov]overlay=0:0:shortest=1:format=auto,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]"
                        )
                    elif meta and meta["kind"] in ("flash", "whip", "spin", "zoom", "glitch"):
                        filt.append(_optical_tr_filter(meta["kind"], meta["arg"], l, w, h, fps, dur))
                    else:
                        xf = tid if tid in XFADE_BUILTIN else "fade"
                        filt.append(f"[{l}from][{l}to]xfade=transition={xf}:duration={dur:.3f}:offset=0,fps={fps},setpts=PTS-STARTPTS,setsar=1[{l}seg]")
                    parts.append(f"[{l}seg]")
                    if need_post:
                        filt.append(f"[{l}vq]trim=start={t1:.3f},setpts=PTS-STARTPTS,setsar=1[{l}post]")
                        parts.append(f"[{l}post]")
                    if len(parts) == 1:
                        filt.append(f"[{l}seg]format=yuv420p[{l}out]")
                    else:
                        filt.append(f"{''.join(parts)}concat=n={len(parts)}:v=1:a=0,fps={fps},format=yuv420p[{l}out]")
                    vlast = f"{l}out"
            finally:
                if lz:
                    lz.close()
        if frame is not None:
            return run(args + ["-filter_complex", ";".join(filt + [f"[{vlast}]null[vout]"]), "-map", "[vout]",
                               "-ss", f"{frame:.3f}", "-frames:v", "1", "-update", "1", out])
        if gif:  # GIF: 256 colours picked for this video, no sound
            filt.append(f"[{vlast}]split[g1][g2];[g1]palettegen=stats_mode=diff[pal];[g2][pal]paletteuse=dither=sierra2_4a[vout]")
            return run(args + ["-filter_complex", ";".join(filt), "-map", "[vout]", "-t", f"{end:.3f}", "-loop", "0", out], total=end)
        if audio_only and len(auds) == 1:
            raise RuntimeError("This project has no sound to export.")
        # normalize=0 keeps every track at its own volume (amix halves them by default)
        filt.append("".join(auds) + f"amix=inputs={len(auds)}:duration=first:normalize=0[aout]")
        if audio_only:
            return run(args + ["-filter_complex", ";".join(filt), "-map", "[aout]", "-t", f"{end:.3f}",
                               *FORMATS["mp3"][2], out], total=end)
        ext, vcodec, acodec = FORMATS[fmt]
        if max_mb and max_mb > 0:
            vid_kbps = max(200, min(12000, int((max_mb * 7400) / max(1.0, end) - 128)))
            t_rate = ["-b:v", f"{vid_kbps}k", "-maxrate", f"{vid_kbps}k", "-bufsize", f"{vid_kbps * 2}k"]
            vargs = ["-c:v", "libx264", *t_rate, "-preset", "medium", "-pix_fmt", "yuv420p"]
            if fmt in ("mp4", "mov", "mkv", "f4v", "ts"):
                acodec = ["-c:a", "aac", "-b:a", "128k"]
        else:
            t_rate = None
            vargs = vcodec(quality)
        if gpu and not GPU_STATE["done"]:
            find_gpu()
        hw = gpu and GPU.get("hevc" if fmt == "hevc" else "h264")
        if hw and vargs[1] in ("libx264", "libx265"):
            hw_q = t_rate if t_rate else gpu_args(hw, quality)
            vargs = ["-c:v", hw, *hw_q, "-pix_fmt", "yuv420p"] + (
                ["-tag:v", "hvc1"] if fmt == "hevc" else ["-profile:v", "baseline"] if fmt == "3gp" else [])
        filt.append(f"[{vlast}]format=yuv420p[vout]")
        base = args + ["-filter_complex", ";".join(filt), "-map", "[vout]", "-map", "[aout]", "-t", f"{end:.3f}"]
        tail = acodec + (["-movflags", "+faststart"] if ext in (".mp4", ".mov") else []) + [out]
        sw_args = ["-c:v", "libx264", *t_rate, "-preset", "medium", "-pix_fmt", "yuv420p"] if t_rate else vcodec(quality)
        try:
            run(base + vargs + tail, total=end)
        except RuntimeError:
            if not hw:
                raise
            run(base + sw_args + tail, total=end)  # the graphics card refused: use the normal encoder
    finally:
        tr_tmp.cleanup()


# ---------------------------------------------------------------- native file dialogs

DIALOGS = queue.Queue()  # Tk must run on the main thread, so server threads hand dialog requests to it
PROJECT_TYPES = [("Video Editor project", "*.vep"), ("All files", "*.*")]


def show_dialog(kind, ext):
    from tkinter import filedialog as fd
    r = tkinter.Tk()
    r.withdraw()
    r.attributes("-topmost", True)
    try:
        if kind == "open":
            return list(fd.askopenfilenames(parent=r, title="Import media", filetypes=[
                ("Video, images and audio", " ".join("*" + e for e in sorted(VIDEO_EXT | IMAGE_EXT | AUDIO_EXT))),
                ("All files", "*.*")]))
        if kind == "folder":
            return fd.askdirectory(parent=r, title=ext or "Choose a folder", initialdir=OUT["dir"] or desktop())
        if kind == "lut":
            return fd.askopenfilename(parent=r, title="Choose a colour grade (3D LUT)", filetypes=[("3D LUT", "*.cube")])
        if kind == "ffmpeg":
            return fd.askopenfilename(parent=r, title="Locate ffmpeg.exe", filetypes=[("FFmpeg executable", "ffmpeg.exe;ffmpeg"), ("All files", "*.*")])
        if kind == "open_project":
            return fd.askopenfilename(parent=r, title="Open project", filetypes=PROJECT_TYPES)
        if kind == "save_project":
            return fd.asksaveasfilename(parent=r, title="Save project", defaultextension=".vep",
                                        initialfile="my_project.vep", filetypes=PROJECT_TYPES)
        label = "Audio" if ext == ".mp3" else "Video"
        return fd.asksaveasfilename(parent=r, title="Save your " + label.lower(), defaultextension=ext,
                                    initialfile="my_edit" + ext, filetypes=[(label, "*" + ext)])
    finally:
        r.destroy()


WIN = {"w": None, "quit": False}  # the app's own window, if it opened; quit = the page said it may close
DROPPED = []  # full paths of files dragged in from Windows, handed to the page by /pick


def show_dialog_win(w, kind, ext):
    """The same file windows as show_dialog, but Windows' own, attached to the app window."""
    import webview
    FD = webview.FileDialog
    proj = ("Video Editor project (*.vep)", "All files (*.*)")
    if kind == "open":
        media = "Video images and audio (%s)" % ";".join("*" + e for e in sorted(VIDEO_EXT | IMAGE_EXT | AUDIO_EXT))
        return list(w.create_file_dialog(FD.OPEN, allow_multiple=True, file_types=(media, "All files (*.*)")) or [])
    if kind == "folder":
        r = w.create_file_dialog(FD.FOLDER, directory=OUT["dir"] or desktop())
    elif kind == "lut":
        r = w.create_file_dialog(FD.OPEN, file_types=("3D LUT (*.cube)",))
    elif kind == "ffmpeg":
        r = w.create_file_dialog(FD.OPEN, file_types=("FFmpeg (ffmpeg.exe;ffmpeg)", "All files (*.*)"))
    elif kind == "open_project":
        r = w.create_file_dialog(FD.OPEN, file_types=proj)
    elif kind == "save_project":
        r = w.create_file_dialog(FD.SAVE, directory=desktop(), save_filename="my_project.vep", file_types=proj)
    else:
        label = "Audio" if ext == ".mp3" else "Video"
        r = w.create_file_dialog(FD.SAVE, directory=OUT["dir"] or desktop(), save_filename="my_edit" + ext, file_types=("%s (*%s)" % (label, ext),))
    if isinstance(r, (list, tuple)):
        r = r[0] if r else ""
    return r or ""  # "" = closed without choosing, like the Tk windows


def dialog(kind, ext=""):
    if WIN["w"]:
        return show_dialog_win(WIN["w"], kind, ext)
    done = queue.Queue(1)
    DIALOGS.put((kind, ext, done))
    return done.get()


def serve_dialogs(seconds):
    """Main thread: show any requested dialogs while waiting."""
    try:
        kind, ext, done = DIALOGS.get(timeout=seconds)
    except queue.Empty:
        return
    try:
        done.put(show_dialog(kind, ext))
    except Exception:
        done.put(None)


# ---------------------------------------------------------------- web server

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_body(self, body, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj):
        self.send_body(json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        path = qs.get("path", [""])[0]
        if u.path == "/":
            self.send_body(PAGE.encode(), "text/html; charset=utf-8")
        elif u.path in ("/icon.png", "/sample.jpg") and os.path.isfile(os.path.join(BASE, u.path[1:])):
            with open(os.path.join(BASE, u.path[1:]), "rb") as f:
                self.send_body(f.read(), "image/png" if u.path.endswith("png") else "image/jpeg")
        elif u.path == "/progress":
            self.send_json(PROGRESS)
        elif u.path == "/info":
            detect_gpus()
            ffp = ffmpeg()
            self.send_json({"outdir": OUT["dir"] or desktop(), "ffmpeg_ok": bool(ffp), "ffmpeg_path": ffp or "",
                            "gpu": bool(GPU), "gpu_codecs": dict(GPU), "gpu_devices": list(GPU_NAMES),
                            "gpu_names": dict(GPU_BY_CODEC_NAME), "gpu_ready": GPU_STATE["done"],
                            "sfx": list(SFX), "eq": EQ, "transitions": TR_CATALOG})
        elif u.path == "/gpu":
            find_gpu()
            self.send_json({"gpu": bool(GPU), "gpu_codecs": dict(GPU), "gpu_devices": list(GPU_NAMES),
                            "gpu_names": dict(GPU_BY_CODEC_NAME), "gpu_ready": True})
        elif u.path in ("/tr_poster", "/tr_mask") and TR_DIR:
            tid = qs.get("id", [""])[0]
            meta = TR_BY_ID.get(tid)
            if not meta or (u.path == "/tr_mask" and meta["kind"] != "luma"):
                return self.send_error(404)
            import zipfile
            zname, ename = ("_posters.zip", f"{tid}.jpg") if u.path == "/tr_poster" else ("_lumas.zip", meta["arg"])
            zp = os.path.join(TR_DIR, zname)
            if not os.path.isfile(zp):
                return self.send_error(404)
            with zipfile.ZipFile(zp) as zf:
                if ename not in zf.namelist():
                    return self.send_error(404)
                data = zf.read(ename)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg" if u.path == "/tr_poster" else "image/png")
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif u.path == "/tr_video" and TR_DIR:
            tid = qs.get("id", [""])[0]
            meta = TR_BY_ID.get(tid)
            vp = meta and os.path.join(TR_DIR, meta["file"])
            if vp and inside(vp, TR_DIR) and os.path.isfile(vp):
                self.send_media(vp)
            else:
                self.send_error(404)
        elif u.path in ("/media", "/peaks") and path in ALLOWED and os.path.isfile(path):
            self.send_media(path) if u.path == "/media" else self.send_json(peaks(path))
        else:
            self.send_error(404)

    def send_media(self, path):
        # Range support is what lets the player seek inside the file.
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if size == 0:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end = 0, size - 1
        rhdr = self.headers.get("Range")
        m = None
        if rhdr:
            m = re.match(r"^\s*bytes=(\d*)-(\d*)\s*$", rhdr)
            if not m or (not m.group(1) and not m.group(2)):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            s, e = m.groups()
            if not s:
                n = int(e)
                if n <= 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = max(0, size - n), size - 1
            else:
                start = int(s)
                end = min(int(e), size - 1) if e else size - 1
            if start < 0 or start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if m:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            pass  # the player stopped reading (normal when seeking)

    def do_POST(self):
        # A custom header forces a CORS preflight we never answer, so other websites can't call these.
        if self.headers.get("X-App") != "1":
            return self.send_error(403)
        try:
            nbytes = max(0, int(self.headers.get("Content-Length") or 0))
            raw = self.rfile.read(nbytes) if nbytes else b"{}"
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self.send_error(400, "Invalid JSON")
        path = urlparse(self.path).path
        if path == "/quit":
            if not WIN["w"]:
                return self.send_json({"ok": False})
            WIN["quit"] = True
            threading.Thread(target=WIN["w"].destroy, daemon=True).start()
            return self.send_json({"ok": True})
        if path == "/pick":
            if body.get("dropped"):  # files dragged in from Windows: paths come from the window, never from the page
                files = [p for p in DROPPED if os.path.splitext(p)[1].lower() in VIDEO_EXT | IMAGE_EXT | AUDIO_EXT and os.path.isfile(p)]
                DROPPED.clear()
            elif body.get("folder"):
                d = dialog("folder", "Import every video, picture and sound in a folder")
                files = sorted(os.path.join(d, n) for n in os.listdir(d) if os.path.splitext(n)[1].lower() in
                               VIDEO_EXT | IMAGE_EXT | AUDIO_EXT and os.path.isfile(os.path.join(d, n))) if d else []
            else:
                files = dialog("open") or []
            def probe_pick(p):
                k = kind_of(p)
                info = probe(p) if k != "image" else {}
                try:
                    fps = float(info["fps"]) if info.get("fps") else 0.0
                except ValueError:
                    fps = 0.0
                return {"path": p, "kind": k, "audio": bool(info.get("a")), "fps": fps}

            ALLOWED.update(files)
            if len(files) > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=min(4, len(files))) as pool:
                    return self.send_json(list(pool.map(probe_pick, files)))
            return self.send_json([probe_pick(p) for p in files])
        if path == "/out_folder":
            d = dialog("folder", "Save exports to")
            if d:
                OUT["dir"] = os.path.normpath(d)
            return self.send_json({"outdir": OUT["dir"] or desktop()})
        if path == "/sfx":
            name = body.get("name")
            if name not in SFX:
                return self.send_json({"error": "Unknown sound."})
            try:
                return self.send_json({"path": sfx(name), "kind": "audio", "audio": True})
            except Exception as e:
                return self.send_json({"error": str(e)})
        if path == "/settings":
            return self.send_json(settings(body.get("save")))
        if path == "/pick_lut":
            p = dialog("lut")
            if p and os.path.splitext(p)[1].lower() in LUT_EXT and os.path.isfile(p):
                ALLOWED.add(p)
                return self.send_json({"path": p})
            return self.send_json({})
        if path == "/export":
            return self.send_json(do_export(body))
        if path == "/cancel_export":
            EXPORT_PROC["cancel"] = True
            proc = EXPORT_PROC.get("p")
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            return self.send_json({"ok": True})
        if path == "/autosave":
            return self.send_json(autosave_op(body))
        if path == "/proxy":
            return self.send_json(make_proxy(body.get("path")))
        if path == "/packs":
            return self.send_json(scan_packs())
        if path == "/open_packs":
            scan_packs()
            os.startfile(PACKS_DIR)
            return self.send_json({})
        if path == "/download_ffmpeg":
            return self.send_json(download_ffmpeg())
        if path == "/pick_ffmpeg":
            p = dialog("ffmpeg")
            if p and os.path.isfile(p):
                s = settings()
                s["ffmpeg"] = p
                settings(s)
                FFMPEG_CACHE["path"] = p
                GPU.clear()
                GPU_BY_CODEC_NAME.clear()
                GPU_STATE["done"] = False
                find_gpu()
                return self.send_json({"ok": True, "path": p, "gpu": bool(GPU), "gpu_codecs": dict(GPU),
                                       "gpu_devices": list(GPU_NAMES), "gpu_names": dict(GPU_BY_CODEC_NAME)})
            return self.send_json({})
        if path == "/open_url":
            u = str(body.get("url") or "")
            allowed = ("https://ffmpeg.org/", "https://www.gyan.dev/", "https://github.com/OpenShot/",
                       "https://github.com/KDE/", "https://github.com/Jonray1/")
            if any(u.startswith(pre) for pre in allowed):
                webbrowser.open(u)
            return self.send_json({"ok": True})
        if path == "/reveal":  # only the last export, never a path the page chose
            if OUT.get("last") and os.path.isfile(OUT["last"]):
                subprocess.Popen(["explorer", "/select,", OUT["last"]])
            return self.send_json({})
        if path == "/snapshot":
            return self.send_json(do_export(body, snapshot=True))
        if path == "/save_project":
            out = dialog("save_project")
            if not out:
                return self.send_json({})
            if out in ALLOWED:
                return self.send_json({"error": "Choose a new file name. That is one of your media files."})
            with open(out, "w", encoding="utf-8") as f:
                json.dump(body.get("project"), f)
            return self.send_json({"out": out})
        if path == "/open_project":
            return self.send_json(open_project(dialog("open_project")))
        self.send_error(404)


def do_export(body, snapshot=False):
    tmp = tempfile.mkdtemp(prefix="videoeditor-text-")
    out = None
    locked = False
    try:
        if not snapshot:
            locked = EXPORT_LOCK.acquire(blocking=False)
            if not locked:
                return {"error": "An export is already running. Cancel it or wait for it to finish."}
            EXPORT_PROC["cancel"] = False
        tracks = clean_tracks(body.get("tracks"), tmp)
        if not tracks:
            return {"error": "Nothing valid to export."}
        fmt = body.get("fmt") if body.get("fmt") in FORMATS else "mp4"
        short = int(body.get("short") or 0)
        short = short if short in (240, 360, 480, 720, 1080, 1440, 2160, 4320) else 0
        fps = float(body.get("fps") or 0)
        fps = fps if fps in (24, 25, 30, 50, 60) else 0
        quality = int(body.get("quality") or 0) if body.get("quality") in (0, 1, 2) else 0
        w, h = int(body.get("w") or 0), int(body.get("h") or 0)
        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            w = h = 0
        out_w, out_h = int(body.get("out_w") or 0), int(body.get("out_h") or 0)
        max_mb = max(0.0, min(2000.0, float(body.get("max_mb") or 0)))
        if 16 <= out_w <= 8192 and 16 <= out_h <= 8192:
            w, h, short = out_w, out_h, 0
        else:
            out_w = out_h = 0
        if snapshot:
            out = out_path("Snapshot", ".png")
            export_layers(tracks, plan(tracks, True)[1], w, h, out, frame=float(body.get("t") or 0))
            ALLOWED.add(out)
            return {"out": out}
        # Auto canvas follows the first video, so only a chosen canvas preset can rule out a direct copy
        # (the browser reports phone videos rotated, ffmpeg doesn't, so their sizes can't be compared).
        pw, ph = (0, 0) if body.get("auto") and not (out_w and out_h) else (w, h)
        exact = bool(body.get("exact") or short or fps or quality or max_mb or (out_w and out_h) or fmt not in ("mp4", "mov", "mkv"))
        copy, infos, note = plan(tracks, exact, pw, ph)
        out = out_path(body.get("name"), FORMATS[fmt][0])
        PROGRESS.update(p=0.0, active=True)
        export(tracks, copy, infos, w, h, out, short, fmt=fmt, fps=fps, quality=quality, gpu=bool(body.get("gpu")), max_mb=max_mb)
        OUT["last"] = out
        return {"out": out, "note": "" if copy or exact else note, "copy": copy}
    except ExportCancelled:
        if out and os.path.exists(out):
            try:
                os.unlink(out)
            except OSError:
                pass
        return {"cancelled": True}
    except Exception as e:
        return {"error": str(e)}
    finally:
        if locked:
            EXPORT_PROC["cancel"] = False
            EXPORT_LOCK.release()
        PROGRESS["active"] = False
        shutil.rmtree(tmp, ignore_errors=True)


def autosave_op(body):
    if body.get("clear"):
        try:
            if os.path.exists(AUTOSAVE):
                os.unlink(AUTOSAVE)
        except OSError:
            pass
        return {"ok": True}
    if body.get("check"):
        if not os.path.isfile(AUTOSAVE):
            return {"has": False}
        res = open_project(AUTOSAVE)
        p = res.get("project")
        if not p or (not any(t.get("clips") for t in p.get("tracks") or []) and not (p.get("media") or [])):
            return {"has": False}
        return {"has": True, "saved_at": os.path.getmtime(AUTOSAVE), **res}
    proj = body.get("project")
    if not isinstance(proj, dict):
        return {"error": "Invalid project"}
    data = json.dumps(proj)
    if len(data) > 5 << 20:
        return {"error": "Project too large"}
    try:
        os.makedirs(os.path.dirname(AUTOSAVE), exist_ok=True)
        with open(AUTOSAVE + ".tmp", "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(AUTOSAVE + ".tmp", AUTOSAVE)
    except OSError as e:
        return {"error": str(e)}
    return {"ok": True}


def make_proxy(path):
    if not isinstance(path, str) or path not in ALLOWED or not os.path.isfile(path) or kind_of(path) != "video":
        return {"error": "Not a valid video file."}
    try:
        st = os.stat(path)
        key = hashlib.md5(f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:16]
        out = os.path.join(PROXY_DIR, key + ".mp4")
        if not os.path.isfile(out):
            os.makedirs(PROXY_DIR, exist_ok=True)
            tmp_out = out + ".tmp.mp4"
            run(["-i", path, "-vf", "scale=-2:'min(540,ih)'", "-c:v", "libx264", "-preset", "ultrafast",
                 "-crf", "28", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp_out])
            os.replace(tmp_out, out)
        ALLOWED.add(out)
        return {"path": out}
    except Exception as e:
        return {"error": str(e)}


def settings(save=None):
    """The page's own settings, kept in one file of ours. Saving replaces it; a broken file reads as empty."""
    if save is not None:
        data = json.dumps(save)
        if not isinstance(save, dict) or len(data) > 1 << 20:
            return {"error": "Settings too large."}
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS + ".tmp", "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(SETTINGS + ".tmp", SETTINGS)  # never leaves a half-written file
        return save
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def open_project(path):
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            p = json.load(f)
        assert p.get("app") == "video-editor"
    except Exception:
        return {"error": "That file is not a Video Editor project."}
    files = {m.get("path") for m in p.get("media") or []} | {
        c.get("path") for t in p.get("tracks") or [] for c in t.get("clips") or [] if c.get("type") not in ("text", "fx", "grid", "tr")}
    for f in files:  # our own sound effects are re-made if this PC doesn't have them yet
        n = isinstance(f, str) and os.path.splitext(os.path.basename(f))[0]
        if n in SFX and os.path.dirname(os.path.normcase(f)) == os.path.normcase(SFX_DIR):
            try:
                sfx(n)
            except Exception:
                pass
    ok = {f for f in files if isinstance(f, str) and os.path.splitext(f)[1].lower() in VIDEO_EXT | IMAGE_EXT | AUDIO_EXT
          and os.path.isfile(f)}
    ALLOWED.update(ok)
    for m in p.get("media") or []:
        if isinstance(m, dict) and m.get("type") == "video" and not m.get("fps") and m.get("path") in ok:
            try:
                m["fps"] = float(probe(m["path"]).get("fps") or 0)
            except (TypeError, ValueError):
                pass
    luts = {c.get("lut") for t in p.get("tracks") or [] for c in t.get("clips") or []}  # colour grade files the project uses
    ALLOWED.update(f for f in luts if isinstance(f, str) and os.path.splitext(f)[1].lower() in LUT_EXT and os.path.isfile(f))
    name = os.path.splitext(os.path.basename(path))[0] or "Project"
    return {"project": p, "name": name, "missing": sorted(str(f) for f in files - ok)}


def num(c, k):
    v = float(c.get(k, DEFAULTS[k]))
    if not math.isfinite(v):
        raise ValueError
    lo, hi = LIMITS[k]
    return min(hi, max(lo, v))


def clean_clip(c, tmp):
    """Validate one clip from the page: known files only, sane numbers. Text arrives as a PNG the page drew."""
    if c.get("type") == "tr":
        try:
            n = {**DEFAULTS, "type": "tr", "audio": False, "path": "", "eq": "",
                 "tr": c.get("tr") or "fade", "start": float(c["start"]), "in": 0.0,
                 "out": float(c["out"]) - float(c["in"])}
            assert n["tr"] in TRANSITIONS and math.isfinite(n["start"]) and math.isfinite(n["out"]) and n["start"] >= 0 and n["out"] > 0
        except Exception:
            raise ValueError("A transition on the timeline is invalid. Try removing and adding it again.")
        return n
    if c.get("type") == "fx":  # an effect block: only its time and colour numbers, no file
        try:
            n = {**DEFAULTS, "type": "fx", "audio": False, "path": "", "tr": "", "eq": "", "start": float(c["start"]), "in": 0.0,
                 "out": float(c["out"]) - float(c["in"]), **{k: num(c, k) for k in ("bri", "con", "sat", "temp", "blur")}}
            assert math.isfinite(n["start"]) and math.isfinite(n["out"]) and n["start"] >= 0 and n["out"] > 0
        except Exception:
            raise ValueError("An effect on the timeline is invalid. Try removing and adding it again.")
        return n
    try:
        n = {"type": c["type"], "audio": bool(c.get("audio")),
             "start": float(c["start"]), "in": float(c["in"]), "out": float(c["out"]),
             **{k: num(c, k) for k in DEFAULTS}}
        n["rot"] = int(round(n["rot"] / 90)) % 4 * 90
        for a, b in (("cl", "cr"), ("ct", "cb")):  # always keep a little of the picture
            if n[a] + n[b] > .98:
                n[a], n[b] = n[a] * .98 / (n[a] + n[b]), n[b] * .98 / (n[a] + n[b])
        n["tr"] = c.get("tr") or ""
        assert n["tr"] in TRANSITIONS  # it goes into the filter graph, so only known names
        n["eq"] = c.get("eq") or ""
        assert n["eq"] in EQ
        n["sh"] = 1 if n["sh"] else 0
        lut = c.get("lut")
        if lut and c["type"] != "text":  # only a .cube the user picked (or a pack holds), copied under a name we choose
            assert lut in ALLOWED and os.path.splitext(lut)[1].lower() in LUT_EXT and os.path.getsize(lut) < 20 << 20
            n["lut"] = os.path.join(tmp, "lut%d.cube" % len(os.listdir(tmp)))
            shutil.copy(lut, n["lut"])
        if n["type"] == "text":
            data = c.get("png") or ""
            raw = base64.b64decode(data[len("data:image/png;base64,"):], validate=True)
            assert data.startswith("data:image/png;base64,") and raw.startswith(b"\x89PNG") and len(raw) < 50 << 20
            n["path"] = os.path.join(tmp, "text%d.png" % len(os.listdir(tmp)))  # a name we choose, never the page's
            with open(n["path"], "wb") as f:
                f.write(raw)
            # position is drawn into the picture, so it is placed as a plain full-frame image
            # (stickers, colour clips and overlays are drawn the same way)
            n.update({k: DEFAULTS[k] for k in DEFAULTS if k not in ("fin", "fout")}, type="image", text=True)
        else:
            n["path"] = c["path"]
            assert n["path"] in ALLOWED and n["type"] in ("video", "image", "audio")
        if n["type"] == "image":
            n["speed"] = 1
        assert all(math.isfinite(n[x]) for x in ("start", "in", "out")) and n["start"] >= 0 and n["out"] > n["in"] >= 0
    except Exception:
        raise ValueError("A clip on the timeline is invalid. Try removing and adding it again.")
    n["fin"] = min(n["fin"], clip_len(n))
    n["fout"] = min(n["fout"], clip_len(n) - n["fin"])
    return n


def clean_tracks(raw, tmp):
    """Validate what the page sent. Muted layers lose their sound; hidden video layers keep only their sound."""
    tracks, keep_sound = [], []
    for t in raw or []:
        kind = "audio" if t.get("kind") == "audio" else "video"
        clips = []
        for c in t.get("clips", []):
            n = clean_clip(c, tmp)
            if (kind == "audio") != (n["type"] == "audio"):
                raise ValueError("A clip is on the wrong kind of layer.")
            if t.get("muted"):
                if kind == "audio":
                    continue
                n["audio"] = False
            if kind == "video" and t.get("hidden"):
                if n["type"] == "video" and n["audio"]:
                    keep_sound.append({**n, "type": "audio", "audio": False})
                continue
            clips.append(n)
        tracks.append({"kind": kind, "clips": clips})
    if keep_sound:
        tracks.append({"kind": "audio", "clips": keep_sound})
    return tracks if any(t["clips"] for t in tracks) else []


PAGE = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>KlipKit</title><link rel="icon" href="/icon.png">
<style>
*{box-sizing:border-box}
:root{--bg:#15181d;--panel:#1b1f26;--panel2:#20252e;--line:#2a2f39;--text:#d9dde3;--dim:#8a93a0;--acc:#1fb98a;--acc2:#22d3ee}
body{margin:0;height:100vh;display:grid;grid-template-rows:36px 1fr var(--tlh,330px);grid-template-columns:var(--libw,52%) 1fr;
 background:var(--bg);color:var(--text);font:13px "Segoe UI",sans-serif;user-select:none;overflow:hidden}
button,select,input[type=text]{background:#2a303a;color:#eef;border:1px solid #363d49;border-radius:5px;padding:6px 12px;font:inherit;cursor:pointer}
input[type=text]{cursor:text;user-select:text}
select{padding:4px 6px}
button:hover{background:#333a46}
button:disabled{opacity:.45;cursor:default}
button.primary{background:var(--acc);border-color:var(--acc);color:#04130d;font-weight:700;letter-spacing:.02em}
button.primary:hover{background:#29d19f}
svg.i{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;vertical-align:middle;flex:none}
.hint{color:var(--dim);font-size:12px}
/* title bar */
header{grid-column:1/3;display:flex;align-items:center;gap:4px;padding:0 10px;background:#101318;border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:7px;font-weight:600;margin-right:10px}.brand img{width:20px;height:20px}
.menu{position:relative}
.menu>button{background:none;border:none;color:#c5cbd4;padding:5px 9px}
.menu>button:hover,.menu.open>button{background:#262c36}
.drop{display:none;position:absolute;top:100%;left:0;min-width:230px;background:#232832;border:1px solid #39404c;border-radius:6px;padding:4px;z-index:30;box-shadow:0 8px 24px #0008}
.menu.open .drop{display:block}
.drop button{display:flex;justify-content:space-between;width:100%;background:none;border:none;text-align:left;padding:6px 10px;border-radius:4px}
.drop button:hover{background:var(--acc);color:#04130d}
.drop button kbd{font:inherit;opacity:.6}
.drop hr{border:none;border-top:1px solid #39404c;margin:4px 0}
#title{position:absolute;left:50%;transform:translateX(-50%);color:#aab2bd;font-variant-numeric:tabular-nums}
.hright{margin-left:auto;display:flex;align-items:center;gap:6px}
.hright label{color:var(--dim)}
.ib{background:none;border:none;padding:5px 7px;color:#c5cbd4;border-radius:5px;display:inline-flex;align-items:center;gap:5px}
.ib:hover{background:#2a303a;color:#fff}
.ib.on{color:var(--acc)}
.ib.off{color:#e06666}
/* library */
#lib{position:relative;display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--line);background:var(--panel)}
#libtabs{display:flex;align-items:stretch;gap:2px;padding:0 8px;overflow-x:auto;white-space:nowrap;scrollbar-width:none;border-bottom:1px solid var(--line);background:#171b21;flex:none}
#libtabs .tab{background:none;border:none;border-radius:0;color:#aeb6c1;display:flex;flex-direction:column;align-items:center;gap:3px;padding:7px 10px 6px;font-size:12px;border-bottom:2px solid transparent}
#libtabs .tab:hover{color:#fff;background:none}
#libtabs .tab.on{color:var(--acc);border-bottom-color:var(--acc)}
#libtabs .exp{margin:auto 0 auto auto;border-radius:16px;padding:6px 18px}
#libbody{flex:1;display:flex;min-height:0}
#cats{width:168px;flex:none;border-right:1px solid var(--line);overflow:auto;padding:6px 0;background:#181c22}
#cats button{display:flex;justify-content:space-between;width:100%;background:none;border:none;border-radius:0;text-align:left;padding:7px 12px;color:#b8c0ca}
#cats button:hover{background:#222832}
#cats button.on{background:#2a3140;color:#fff;font-weight:600}
#cats button span{color:var(--dim)}
#libmain{flex:1;display:flex;flex-direction:column;min-width:0}
#libbar{display:flex;align-items:center;gap:6px;padding:8px 10px;flex:none}
#libbar .search{margin-left:auto;display:flex;align-items:center;gap:4px;background:#14181d;border:1px solid #2c323c;border-radius:5px;padding:0 6px}
#libbar .search input{background:none;border:none;width:130px;padding:5px 2px}
#libbar .search input:focus{outline:none}
#grid{flex:1;overflow:auto;padding:4px 10px 14px}
#grid .g{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:12px 10px;align-content:start}
#grid .sh{display:flex;align-items:center;gap:6px;margin:6px 0 8px;color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.06em}
#grid .sh button{padding:1px 6px;background:none;border:none;color:inherit;font:inherit;letter-spacing:inherit}
#grid .sh i{flex:1;height:1px;background:#2c323c}
.pager{display:flex;gap:4px;justify-content:center;align-items:center;margin:12px 0 10px;flex-wrap:wrap}
.pager button{min-width:28px;padding:3px 6px}.pager button.on{background:var(--acc);border-color:var(--acc);color:#04130d}
.pager span{color:var(--dim);padding:0 2px}
#libbar select{padding:4px}
.it{cursor:pointer;position:relative;min-width:0}
.it .th{aspect-ratio:16/9;background:#0c0e12;border-radius:5px;overflow:hidden;position:relative;border:2px solid transparent;display:flex;align-items:center;justify-content:center;color:#cfd6df}
.it:hover .th{border-color:var(--acc)}
.it .th img{width:100%;height:100%;object-fit:cover;display:block}
.it .th .big{font-size:44px;line-height:1}
.it .th svg.big{width:34px;height:34px;opacity:.7}
.it .nm{padding:4px 1px 0;font-size:12px;color:#b8c0ca;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.it .badge{position:absolute;right:4px;bottom:4px;background:#000b;padding:0 5px;border-radius:3px;font-size:11px;color:#fff}
.it .used{position:absolute;left:4px;bottom:4px;background:var(--acc);color:#04130d;border-radius:3px;width:16px;height:16px;display:flex;align-items:center;justify-content:center}
.it .used svg{width:12px;height:12px;stroke-width:3}
.it .rm{position:absolute;top:4px;left:4px;padding:0 5px;font-size:11px;background:#000b;border:none;display:none;z-index:2}
.it:hover .rm{display:block}
.it .fav{position:absolute;right:4px;top:4px;padding:0 4px;font-size:14px;line-height:18px;background:#000a;border:none;color:#cfd6df;display:none;z-index:2}
.it:hover .fav,.it .fav.on{display:block}.it .fav.on{color:#ffd23f}
.trth{position:absolute;inset:0;background:linear-gradient(135deg,#1f6f8b,#2b9b74)}
.trth img,.trth video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;pointer-events:none}
.trth .b{position:absolute;inset:0;z-index:1}
.trth .b i{position:absolute;inset:0;font-style:normal;background:linear-gradient(135deg,#d9822b,#c2416b);display:flex;align-items:center;justify-content:center;font-weight:700;font-size:20px;color:#fff}
.trth .ov{position:absolute;inset:0;pointer-events:none}
.trth.fallback::before{content:"A";position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:20px;color:#fff}
.split{position:absolute;inset:6px 10px;background:#2a303a}
.split i{position:absolute;border:1px solid #6b7686;display:flex;align-items:center;justify-content:center;font-style:normal;color:#dfe5ec;background:#323946}
.empty-lib{grid-column:1/-1;color:var(--dim);padding:30px 10px;text-align:center;line-height:1.6}
#editPane{flex:1;overflow:auto;padding:10px 14px 20px;display:none}
#editPane h4{margin:16px 0 6px;color:var(--acc2);font-size:11px;text-transform:uppercase;letter-spacing:.08em}
#editPane h4:first-child{margin-top:2px;color:#fff;font-size:13px;text-transform:none;letter-spacing:0}
.row{display:grid;grid-template-columns:96px 1fr 48px;align-items:center;gap:8px;margin:5px 0}
.row input[type=range]{width:100%;accent-color:var(--acc)}
.row output{text-align:right;color:var(--dim);font-variant-numeric:tabular-nums;font-size:12px}
.row select,.row input[type=color],.row .seg{grid-column:2/4}
.row input[type=color]{width:60px;height:24px;padding:0;border:1px solid #444;background:none}
.seg{display:flex;gap:4px}.seg button{flex:1;padding:4px}.seg button.on{background:var(--acc);border-color:var(--acc);color:#04130d}
#editPane textarea,.float textarea{width:100%;height:64px;background:#14181d;color:#fff;border:1px solid #363d49;border-radius:5px;font:inherit;padding:6px;resize:vertical;user-select:text}
/* preview */
#view{display:flex;flex-direction:column;min-width:0;min-height:0;background:#0d0f12}
#screen{flex:1;min-height:0;background:#000;position:relative;display:flex;align-items:center;justify-content:center;overflow:hidden}
#stage{position:relative;background:#000;overflow:hidden;isolation:isolate}
#stage .layer{position:absolute;overflow:hidden;transform-origin:center}
#stage .layer>*{position:absolute;max-width:none;object-fit:fill}
#stage .layer>.ov{inset:0;pointer-events:none}
#fxtr{position:absolute;inset:0;pointer-events:none;z-index:9999;display:none}
#gizmo{position:absolute;inset:0;pointer-events:none;z-index:5}
#swaphint{position:absolute;display:none;align-items:center;justify-content:center;border:2px dashed var(--acc);background:#1fbf9a2e;color:#fff;font-weight:600;text-shadow:0 1px 3px #000;pointer-events:none;z-index:6}
#fxbase{position:absolute;inset:0;background:#000;z-index:0}
.lane.role-titles{background:#231f1a}.lane.role-elements{background:#1f1b26}.lane.role-effects{background:#162227}.lane.role-splits{background:#1c1d2a}.lane.role-transitions{background:#241c24}
.head.role b{color:var(--acc2)}
.clip.grid{background-color:#5a4fa8;background-image:linear-gradient(90deg,#ffffff14 1px,transparent 1px),linear-gradient(#ffffff14 1px,transparent 1px);background-size:14px 14px}
.clip.fx{background-color:#1d7f8f;background-image:repeating-linear-gradient(135deg,#ffffff10 0 8px,transparent 8px 16px)}
.clip.tr{background-color:#8b3d79;background-image:repeating-linear-gradient(135deg,#ffffff14 0 8px,transparent 8px 16px)}
#gizmo .gb{position:absolute;border:1.5px solid var(--acc);box-shadow:0 0 0 1px #0009;pointer-events:auto;cursor:move;transform-origin:center}
#gizmo .gb.crop{border:1.5px dashed #ffd23f}
#gizmo .h{position:absolute;width:12px;height:12px;margin:-7px 0 0 -7px;background:#fff;border:1.5px solid var(--acc);border-radius:2px}
#gizmo .nw{left:0;top:0;cursor:nwse-resize}#gizmo .ne{left:100%;top:0;cursor:nesw-resize}#gizmo .sw{left:0;top:100%;cursor:nesw-resize}#gizmo .se{left:100%;top:100%;cursor:nwse-resize}
#gizmo .rot{left:50%;top:-26px;border-radius:50%;cursor:grab}
#gizmo .rot::after{content:"";position:absolute;left:4px;top:10px;width:1.5px;height:14px;background:var(--acc)}
#gizmo .l,#gizmo .r{top:50%;width:7px;height:24px;margin:-12px 0 0 -4px;background:#ffd23f;border-color:#000;cursor:ew-resize}#gizmo .l{left:0}#gizmo .r{left:100%}
#gizmo .sl,#gizmo .sr{top:50%;width:8px;height:18px;margin:-9px 0 0 -5px;cursor:ew-resize}#gizmo .sl{left:0}#gizmo .sr{left:100%}
#gizmo .st,#gizmo .sb{left:50%;width:18px;height:8px;margin:-5px 0 0 -9px;cursor:ns-resize}#gizmo .st{top:0}#gizmo .sb{top:100%}
#ctx{position:fixed;z-index:90;background:#20262f;border:1px solid #39414d;border-radius:6px;padding:4px;box-shadow:0 8px 24px #000a;min-width:190px}
#ctx button{display:flex;gap:28px;justify-content:space-between;width:100%;text-align:left;background:none;border:none;border-radius:4px;padding:5px 12px;color:#e6ebf1}#ctx button:hover:not(:disabled){background:#2c3440}
#ctx button:disabled{color:#6b7480}#ctx button kbd{font:inherit;color:#8b95a3}#ctx hr{border:none;border-top:1px solid #39414d;margin:4px 2px}
#gizmo .t,#gizmo .b{left:50%;width:24px;height:7px;margin:-4px 0 0 -12px;background:#ffd23f;border-color:#000;cursor:ns-resize}#gizmo .t{top:0}#gizmo .b{top:100%}
.etabs{display:flex;gap:2px;border-bottom:1px solid #2c323c;margin:4px 0 10px}
.etabs button{background:none;border:none;border-bottom:2px solid transparent;border-radius:0;padding:6px 10px;color:var(--dim)}
.etabs button.on{color:#fff;border-bottom-color:var(--acc)}
.ebox{background:#1a1f27;border:1px solid #2a313c;border-radius:6px;margin:0 0 8px}
.ebox.away{display:flex;align-items:center;padding:6px 10px;color:var(--dim);font-size:12px}.ebox.away span{flex:1}
.eh{display:flex;align-items:center;gap:2px;padding:6px 8px}
.eh .t{flex:1;text-align:left;background:none;border:none;padding:0;color:#e6ebf1;font-weight:600;font-size:12px}
.ib2{background:none;border:none;padding:0 5px;color:var(--dim);font-size:13px}.ib2:hover{color:#fff}
.ebody{padding:0 10px 8px}.ebody .hint{margin:4px 0;font-size:12px}
button.wide{width:100%;margin:4px 0}
.float{position:fixed;z-index:50;background:#161a20;border:1px solid #39414d;border-radius:8px;box-shadow:0 10px 30px #000a;display:flex;flex-direction:column;resize:both;overflow:hidden;min-width:220px;min-height:120px}
.float>.fh{display:flex;align-items:center;gap:2px;padding:6px 8px;background:#20262f;cursor:move;user-select:none;font-weight:600;font-size:12px}
.float>.fh span{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.float>.fb{flex:1;overflow:auto;padding:6px 4px;display:flex;flex-direction:column}
.dockcols{flex:1;display:flex;overflow:auto}
.dockcols>.col{flex:none;width:300px;min-width:200px;resize:horizontal;overflow:auto;border-right:1px solid #2c323c}
#srcv,#srci{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000;display:none}
#screenMsg{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#555;pointer-events:none}
#srcbar{position:absolute;left:10px;top:10px;display:none;align-items:center;gap:8px;background:#000a;padding:4px 6px 4px 10px;border-radius:6px;z-index:5}
#seekbar{display:flex;align-items:center;gap:10px;padding:6px 12px 0;background:#14171c}
#seek{flex:1;accent-color:var(--acc)}
.ctrl{display:flex;align-items:center;gap:2px;padding:4px 8px 6px;background:#14171c;border-bottom:1px solid var(--line)}
#time{margin-left:10px;display:inline-flex;align-items:center;gap:2px;font-variant-numeric:tabular-nums;color:#aab2bd;font-size:12px}
#tcIn{width:92px;background:transparent;border:1px solid transparent;border-radius:4px;color:#e6e9ef;font:inherit;font-variant-numeric:tabular-nums;text-align:center;padding:2px 4px;cursor:text}
#tcIn:hover{border-color:#39414d;background:#1c2129}
#tcIn:focus{outline:none;border-color:var(--acc);background:#0f1217;color:#fff}
.ctrl .r{margin-left:auto;display:flex;gap:2px}
/* timeline */
#tl{grid-column:1/3;display:flex;flex-direction:column;min-height:0;background:#181b21}
#grip{height:5px;flex:none;cursor:ns-resize;background:var(--line)}
#grip:hover{background:var(--acc)}
#tools{display:flex;align-items:center;gap:1px;padding:4px 8px;background:#171a20;border-bottom:1px solid var(--line);flex-wrap:wrap}
#tools .sep{width:1px;height:20px;background:#323844;margin:0 6px}
#tools .r{margin-left:auto;display:flex;align-items:center;gap:4px}
#zoom{width:110px;accent-color:var(--acc)}
#tlbody{flex:1;overflow:hidden;display:flex;min-height:0}
#heads{width:150px;flex:none;border-right:1px solid var(--line);background:#1a1e24;overflow:hidden;padding-bottom:60px;position:relative}
#heads .sp{height:26px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#1a1e24;z-index:3}
.head{height:80px;margin-bottom:4px;display:flex;align-items:center;gap:0;padding:0 4px 0 8px;border-bottom:1px solid #232830;color:#aeb6c1;cursor:grab;touch-action:none}
.head.locked{cursor:not-allowed}
.head button{cursor:pointer}
.head.dragging,.lane.dragging{opacity:.45}
.head.dragging{background:#262d38}
#heads.dragging,#heads.dragging .head{cursor:grabbing}
#headDrop{position:absolute;left:2px;right:2px;height:3px;background:var(--acc);border-radius:2px;pointer-events:none;z-index:2;box-shadow:0 0 6px var(--acc)}
.head b{margin-right:auto;display:flex;align-items:center;gap:4px;font-weight:600}
.head .ib{padding:4px}
.head svg.i{width:15px;height:15px}
#scroller{flex:1;overflow:auto;position:relative}
#ruler{height:26px;position:sticky;top:0;z-index:6;background:#181b21;border-bottom:1px solid var(--line);cursor:ew-resize}
#ruler i{position:absolute;top:0;height:100%;border-left:1px solid #4a5260;font-style:normal;font-size:11px;color:#8a93a0;padding-left:4px}
#ruler i.m{height:30%;top:70%;border-color:#3a414c}
#ruler .mk{position:absolute;top:2px;margin-left:-6px;width:12px;height:14px;background:#ffd23f;clip-path:polygon(0 0,100% 0,100% 62%,50% 100%,0 62%);cursor:pointer;z-index:2;border:none;padding:0;opacity:.92}
#ruler .mk:hover{background:#fff;transform:scale(1.15)}
#lanes{position:relative;padding-bottom:20px}
.lane{height:80px;margin-bottom:4px;position:relative;background:#1e232b;border-bottom:1px solid #232830}
.lane.audio{background:#1b2422}
.lane.off .clip{opacity:.4}
.lane.locked{background-image:repeating-linear-gradient(45deg,#0000 0 8px,#ffffff08 8px 16px)}
.lane.locked .clip{cursor:not-allowed;filter:saturate(.5)}
.clip{position:absolute;top:3px;bottom:3px;border:2px solid #0006;border-radius:5px;padding:3px 7px;overflow:hidden;
 font-size:12px;color:#fff;white-space:nowrap;cursor:grab;touch-action:none;background-size:auto 100%;background-repeat:repeat-x}
.clip span,.clip small{position:relative;z-index:1;text-shadow:0 1px 2px #000}
.clip.video{background-color:#3557a8}.clip.image{background-color:#6d4bb8}.clip.audio{background-color:#1f7a57}.clip.text{background-color:#a8642a}
.clip.sel{border-color:#ffd54a;box-shadow:0 0 0 1px #ffd54a;z-index:2}
.clip small{display:block;opacity:.9}
.clip .strip{position:absolute;left:0;right:0;bottom:0;height:100%}
.clip.video.snd{background-size:auto 56%;background-position:left top}.clip.video.snd .strip{height:44%;background:#2a3366;border-top:2px solid #1b2140}
.clip.audio .wave,.clip.video .wave{opacity:1}
.clip .wave{position:absolute;left:0;top:0;width:100%;height:100%;opacity:.6;pointer-events:none}
.clip .vol{position:absolute;left:0;right:0;height:9px;margin-top:-4px;cursor:ns-resize;z-index:2}
.clip .vol::after{content:'';position:absolute;left:0;right:0;top:4px;border-top:1px solid #aab4ff}
.clip .vol:hover::after{border-top:2px solid #fff;top:3px}
#voltip{position:fixed;z-index:95;background:#3a4452;color:#fff;border-radius:5px;padding:6px 14px;text-align:center;font-size:13px;line-height:1.6;pointer-events:none;box-shadow:0 4px 12px #0008}
#mq{position:absolute;z-index:8;border:1px solid #3fd1b0;background:#3fd1b033;pointer-events:none}
.clip .h{position:absolute;top:0;bottom:0;width:8px;cursor:ew-resize;z-index:2}
.clip .h.l{left:0}.clip .h.r{right:0}
.clip .h:hover{background:#fff5}
.clip .x{position:absolute;top:2px;right:8px;padding:0 6px;font-size:12px;line-height:18px;background:#0007;border:none;border-radius:4px;z-index:3;display:none}
.clip:hover .x,.clip.sel .x{display:block}
.clip .x:hover{background:#e04646}
.clip .tri{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#ffffff55,#ffffff10);border-right:1px dashed #fff8;z-index:1}
.empty{position:absolute;inset:4px 12px;display:flex;align-items:center;justify-content:center;color:#5c6572;border:2px dashed #2e3440;border-radius:8px;pointer-events:none}
#playhead{position:absolute;top:0;width:2px;background:#ff5a5a;cursor:ew-resize;z-index:7}
#playhead::before{content:"";position:absolute;top:0;left:-6px;border:7px solid transparent;border-top-color:#ff5a5a}
#knob{position:absolute;top:30px;left:-11px;width:24px;height:24px;border-radius:50%;background:#ff5a5a;display:flex;align-items:center;justify-content:center;cursor:pointer;color:#fff;box-shadow:0 1px 4px #0008}
#knob svg{width:14px;height:14px}
#knob:hover{background:#ff7373}
/* dialogs */
.modal{position:fixed;inset:0;background:#000a;display:none;align-items:center;justify-content:center;z-index:40}
.box{background:#1f242c;border:1px solid #363d49;border-radius:8px;padding:18px 22px;min-width:380px;box-shadow:0 20px 60px #000a}
.box h3{margin:0 0 14px;font-weight:600}
.box.ask{width:440px;min-width:0;padding:0;overflow:hidden;border-top:3px solid var(--acc)}
.box.ask.warn{width:520px;max-width:92vw;border-top-color:#f59e0b}
.ask .body{display:flex;gap:14px;padding:20px 20px 16px}
.ask .badge{flex:none;width:40px;height:40px;border-radius:10px;background:#1fb98a22;color:var(--acc);display:flex;align-items:center;justify-content:center}
.ask.warn .badge{background:#f59e0b22;color:#fbbf24}
.ask .badge svg{width:22px;height:22px}
.ask h3{margin:2px 0 6px;font-size:15px;color:#fff}.ask p{margin:0;color:var(--dim);line-height:1.45}.ask p b{color:var(--text);font-weight:600}
.resinfo{margin:0 20px 14px;padding:10px 14px;background:#14181d;border:1px solid #2e3542;border-radius:6px;color:#c9d1dc;font-size:12px;line-height:1.5;max-height:210px;overflow:auto}
.resinfo ul{margin:4px 0 0;padding-left:18px}.resinfo li{margin:4px 0}.resinfo b{color:#fff}
.abtns{display:flex;gap:8px;padding:12px 20px;background:#181c22;border-top:1px solid var(--line)}.abtns span{flex:1}
.abtns button{display:inline-flex;align-items:center;gap:5px;padding:6px 16px}
.box .btns{display:flex;justify-content:flex-end;gap:8px;margin-top:18px}
#dlg .box{width:820px;padding:0;overflow:hidden}
#dlg .top{display:flex;align-items:center;padding:12px 16px;border-bottom:1px solid #363d49}
#dlg .top b{font-weight:600}
#dlg .top .ib{margin-left:auto}
#dlg .cols{display:flex;min-height:440px}
#fmts{width:170px;background:#191d24;padding:10px 8px;border-right:1px solid #2c323c}
#fmts button{display:block;width:100%;text-align:left;background:none;border:none;padding:7px 12px;color:#c5cbd4;border-radius:4px}
#fmts button:hover{background:#262c36}
#fmts button.on{background:#323a48;color:#fff;font-weight:600}
#dlg .form{flex:1;padding:16px 26px;display:flex;flex-direction:column}
#dlg .form .sub{color:var(--dim);margin-bottom:14px}
.f{display:grid;grid-template-columns:130px 1fr auto;align-items:center;gap:10px;margin:7px 0}
.f>span:first-child{text-align:right;color:#aab2bd}
.f input[type=text]{width:100%}
.f .path{background:#14181d;border:1px solid #2c323c;border-radius:5px;padding:6px 8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#cfd6df}
.f .val{color:#e3e7ec}
#dlg .foot{margin-top:auto;display:flex;align-items:center;gap:10px;padding-top:16px}
.ewarn{margin:10px 0 0;padding:8px 12px;border-radius:6px;background:#f59e0b1a;border:1px solid #f59e0b55;color:#ffd57a;font-size:12px;line-height:1.45}
.ewarn.info{background:#22d3ee14;border-color:#22d3ee44;color:#a5e8f5}
.ewarn .ewrow{display:flex;align-items:flex-start;gap:10px}
.ewarn .ewrow span{flex:1}
.ewarn .ib2{flex:none;padding:2px 8px;border:1px solid currentColor;border-radius:4px;font-size:11px;color:inherit;display:inline-flex;align-items:center;gap:4px}
.ewarn .resinfo{margin:8px 0 0;max-height:140px}
#dlg .foot label{display:flex;align-items:center;gap:6px;color:#aab2bd;flex:1;min-width:0;line-height:1.35}
#dlg .foot label input{flex:none}
#dlg .foot .primary{margin-left:auto;flex:none;border-radius:16px;padding:8px 26px}
.pbar{height:8px;background:#333;border-radius:4px;overflow:hidden;margin:14px 0 8px;width:360px}
.pbar i{display:block;height:100%;width:0;background:var(--acc);transition:width .4s}
@keyframes spin{to{transform:rotate(360deg)}}
.spin{width:14px;height:14px;border:2px solid #ffffff30;border-top-color:var(--acc);border-radius:50%;animation:spin .7s linear infinite;flex:none}
#impLoad{position:absolute;left:50%;top:56px;transform:translateX(-50%);background:#1f2733;border:1px solid var(--acc);color:#fff;padding:7px 14px;border-radius:6px;display:none;align-items:center;gap:9px;z-index:35;box-shadow:0 6px 20px #0009;font-weight:500;white-space:nowrap}
#dropHint{position:fixed;inset:0;background:#0b1118cc;border:3px dashed var(--acc);z-index:85;display:none;align-items:center;justify-content:center;flex-direction:column;gap:8px;color:#fff;font-size:18px;font-weight:600;pointer-events:none}
#dropHint small{font-size:13px;font-weight:400;color:#b8c0ca}
#toast{position:fixed;left:50%;top:48px;transform:translateX(-50%);background:#2c333f;border:1px solid #3d4553;padding:8px 16px;border-radius:6px;display:none;z-index:50;box-shadow:0 6px 20px #0008;max-width:min(620px,92vw);text-align:center}
</style></head><body>
<svg width="0" height="0" style="position:absolute"><defs id="fxdefs"><filter id="lumaF" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB"><feImage id="lumaImg" result="m" preserveAspectRatio="none" width="100%" height="100%"/><feColorMatrix id="lumaMat" in="m" type="matrix" values="0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -10 0 0 0 5.5" result="al"/><feComposite in="SourceGraphic" in2="al" operator="in"/></filter></defs></svg>

<header>
 <div class="brand"><img src="/icon.png" alt="">KlipKit</div>
 <div class="menu"><button>File</button><div class="drop">
  <button onclick="newProject()">New project</button>
  <button onclick="openProject()">Open project… <kbd>Ctrl+O</kbd></button>
  <button onclick="saveProject()">Save project <kbd>Ctrl+S</kbd></button>
  <button onclick="closeApp()">Exit <kbd>Ctrl+W</kbd></button><hr>
  <button onclick="importFiles()">Import media files…</button>
  <button onclick="importFiles(true)">Import a folder…</button><hr>
  <button onclick="post('/open_packs')">Open add-on packs folder</button>
  <button onclick="loadPacks(true)">Reload add-on packs</button>
  <button onclick="openExtDlg()">Get FFmpeg &amp; Extra Packs…</button><hr>
  <button onclick="openExport()">Export… <kbd>Ctrl+E</kbd></button></div></div>
 <div class="menu"><button>Edit</button><div class="drop">
  <button onclick="undo()">Undo <kbd>Ctrl+Z</kbd></button><button onclick="redo()">Redo <kbd>Ctrl+Y</kbd></button><hr>
  <button onclick="split()">Cut at the red line <kbd>S</kbd></button>
  <button onclick="copySel()">Copy <kbd>Ctrl+C</kbd></button><button onclick="pasteClip()">Paste <kbd>Ctrl+V</kbd></button>
  <button onclick="duplicateSel()">Duplicate <kbd>Ctrl+D</kbd></button><button onclick="removeSel()">Delete <kbd>Del</kbd></button><hr>
  <button onclick="detachSel()">Detach audio</button></div></div>
 <div class="menu"><button>Help</button><div class="drop">
  <button onclick="showKeys()">Keyboard shortcuts</button><button onclick="about()">About</button></div></div>
 <div id="title">Untitled : 00:00:00</div>
 <div class="hright">
  <label for="canvas">Aspect ratio</label><select id="canvas">
   <option value="auto">Auto (from first video)</option><option value="16:9">16:9 Widescreen</option>
   <option value="9:16">9:16 Vertical (TikTok, Shorts)</option><option value="1:1">1:1 Square</option>
   <option value="4:5">4:5 Portrait</option><option value="4:3">4:3 Standard</option><option value="21:9">21:9 Cinema</option></select>
  <button class="ib" onclick="saveProject()" title="Save project (Ctrl+S)" data-i="save"></button>
 </div>
</header>

<section id="lib">
 <div id="impLoad"><div class="spin"></div><span id="impLoadTxt">Importing…</span></div>
 <div id="libtabs"></div>
 <div id="libbody">
  <div id="cats"></div>
  <div id="libmain">
   <div id="libbar"></div>
   <div id="grid"></div>
   <div id="editPane"></div>
  </div>
 </div>
</section>

<section id="view">
 <div id="screen"><div id="stage"></div><div id="gizmo"></div><video id="srcv"></video><img id="srci" alt="">
  <div id="screenMsg">Your video will play here</div>
  <div id="srcbar"><span id="srcname"></span><button class="primary" onclick="addClip(srcMedia)">＋ Add to timeline</button>
   <button onclick="enterTimeline()">Back to timeline</button></div></div>
 <div id="seekbar"><input type="range" id="seek" min="0" max="1" step="0.01" value="0"></div>
 <div class="ctrl">
  <button class="ib" onclick="stepFrame(-1)" title="Previous frame (,)" data-i="prev"></button>
  <button class="ib" id="play" onclick="togglePlay()" title="Play / pause (Space)" data-i="play"></button>
  <button class="ib" onclick="stopPlay()" title="Stop" data-i="stop"></button>
  <button class="ib" onclick="stepFrame(1)" title="Next frame (.)" data-i="next"></button>
  <span id="time"><input id="tcIn" type="text" value="00:00:00:00" aria-label="Playhead timecode" title="Click to type a time (HH:MM:SS:FF, MM:SS, or seconds) and press Enter"><span id="tcDur"> / 00:00:00:00</span></span>
  <div class="r">
   <button class="ib" id="proxyBtn" onclick="toggleProxy()" title="Proxy preview: use faster 540p copies for scrubbing 2K/4K clips (exports always use originals)">Proxy</button>
   <button class="ib" onclick="takeSnapshot()" title="Snapshot: save this frame as a picture" data-i="camera"></button>
   <button class="ib" id="pvol" onclick="togglePreviewSound()" title="Preview sound on / off" data-i="volume"></button>
   <button class="ib" onclick="fullScreen()" title="Full screen" data-i="full"></button>
  </div>
 </div>
</section>

<section id="tl">
 <div id="grip" title="Drag up or down to resize the timeline"></div>
 <div id="tools">
  <button class="ib" onclick="undo()" title="Undo (Ctrl+Z)" data-i="undo"></button>
  <button class="ib" onclick="redo()" title="Redo (Ctrl+Y)" data-i="redo"></button>
  <span class="sep"></span>
  <button class="ib" onclick="removeSel()" title="Delete (Del)" data-i="trash"></button>
  <button class="ib" onclick="split()" title="Cut at the red line (S)" data-i="cut"></button>
  <button class="ib" onclick="duplicateSel()" title="Duplicate (Ctrl+D)" data-i="copy"></button>
  <button class="ib" onclick="closeGapSel()" title="Close gap: slide the selected clip left to touch the one before it. Ctrl+click several clips to join them end to end (Alt+Del)" data-i="gap"></button>
  <button class="ib" id="rippleBtn" onclick="toggleRipple()" title="Auto-ripple: deleting clips closes gaps automatically on that layer" data-i="magnet"> Ripple</button>
  <button class="ib" onclick="addMarker()" title="Add/remove marker at the red line (M)" data-i="flag"> Marker</button>
  <button class="ib" onclick="jumpMarker(-1)" title="Previous marker ([)" data-i="prev"></button>
  <button class="ib" onclick="jumpMarker(1)" title="Next marker (])" data-i="next"></button>
  <span class="sep"></span>
  <button class="ib" onclick="startCrop()" title="Crop and rotate" data-i="crop"></button>
  <button class="ib" onclick="editSel('speed')" title="Speed" data-i="speed"></button>
  <button class="ib" onclick="editSel('colour')" title="Colour" data-i="colour"></button>
  <button class="ib" onclick="editSel('sound')" title="Volume and fades" data-i="volume"></button>
  <button class="ib" onclick="editSel()" title="All clip settings (double-click a clip)" data-i="edit"></button>
  <span class="sep"></span>
  <button class="ib" onclick="detachSel()" title="Detach audio from the video" data-i="detach"> Detach</button>
  <button class="ib" onclick="applyTransition('fade')" title="Crossfade: select the second of two clips that touch" data-i="transition"> Crossfade</button>
  <button class="ib" onclick="addDrawn(TITLES.Titles[0], null, null, 'titles')" title="Add a title" data-i="text"> Text</button>
  <span class="sep"></span>
  <button class="ib" onclick="addTrack('video')" title="Add a video layer" data-i="film"> + Video layer</button>
  <button class="ib" onclick="addTrack('audio')" title="Add an audio layer" data-i="audio"> + Audio layer</button>
  <div class="r">
   <button class="ib" onclick="zoomBy(1/1.4)" title="Zoom out" data-i="minus"></button>
   <input type="range" id="zoom" min="5" max="300" value="40" title="Zoom">
   <button class="ib" onclick="zoomBy(1.4)" title="Zoom in" data-i="plus"></button>
   <button class="ib" onclick="fitTimeline()" title="Fit entire timeline in view (Shift+Z)" data-i="fit"></button>
  </div>
 </div>
 <div id="tlbody">
  <div id="heads"></div>
  <div id="scroller"><div id="ruler"></div><div id="lanes"></div><div id="playhead"><div id="knob" title="Cut here" onclick="split()"></div></div></div>
 </div>
</section>

<div id="dlg" class="modal"><div class="box">
 <div class="top"><b>Export</b><button class="ib" onclick="$('#dlg').style.display='none'" data-i="close"></button></div>
 <div class="cols">
  <div id="fmts"></div>
  <div class="form">
   <div class="sub">Export to a file on this computer</div>
   <div class="f"><span>Name:</span><input type="text" id="ename" spellcheck="false"></div>
   <div class="f"><span>Save to:</span><div class="path" id="edir"></div><button class="ib" onclick="pickOutDir()" title="Choose folder" data-i="folder"></button></div>
   <div class="f" id="fpre"><span>Preset:</span><select id="epreset"><option value="">Custom</option><option value="yt1080">YouTube 1080p (16:9)</option><option value="yt1440">YouTube 1440p (16:9)</option><option value="shorts">Shorts / TikTok (1080×1920)</option><option value="discord25">Discord (&lt; 25 MB)</option></select></div>
   <div class="f" id="fres"><span>Resolution:</span><select id="size"></select></div>
   <div class="f" id="ffps"><span>Frame rate:</span><select id="efps"></select></div>
   <div class="f" id="fq"><span>Quality:</span><select id="equal"><option value="0">Best</option><option value="1">Better (smaller file)</option><option value="2">Good (smallest file)</option></select></div>
   <div class="f"><span>Size:</span><span class="val" id="esize"></span></div>
   <div class="f"><span>Duration:</span><span class="val" id="edur"></span></div>
   <div class="f" id="fkeep"><span></span><label class="hint"><input type="checkbox" id="keep" checked> Keep 100% of the original quality when I only cut and join videos</label></div>
   <div id="ewarn" class="ewarn" style="display:none"><div class="ewrow"><span id="ewarnTxt"></span><button type="button" class="ib2" onclick="toggleResInfo('ewarnInfo')" data-i="info"> Info</button></div><div id="ewarnInfo" class="resinfo" style="display:none"></div></div>
   <div class="foot">
    <label id="gpuLabel"><input type="checkbox" id="gpu"> <span id="gpuText">Use the graphics card (faster)</span></label>
    <button class="primary" onclick="runExport()">EXPORT</button>
   </div>
  </div>
 </div>
</div></div>
<div id="busy" class="modal"><div class="box">
 <h3 id="busyMsg">Exporting…</h3>
 <div class="pbar"><i id="pfill"></i></div>
 <div id="eta" class="hint"></div>
 <div class="btns"><button id="cancelExpBtn" onclick="cancelExport()">Cancel export</button></div>
</div></div>
<div id="done" class="modal"><div class="box">
 <h3>Export finished</h3>
 <div id="doneMsg" style="max-width:520px;word-break:break-all;line-height:1.5"></div>
 <div class="btns"><button onclick="revealOut()">Show in folder</button><button class="primary" onclick="$('#done').style.display='none'">OK</button></div>
</div></div>
<div id="ask" class="modal"><div class="box ask" role="alertdialog" aria-labelledby="askh">
 <div class="body"><div class="badge" data-i="save"></div><div><h3 id="askh">Save your changes?</h3><p>Your edits to <b id="askname"></b> haven't been saved yet. If you don't save, they'll be lost.</p></div></div>
 <div class="abtns"><button onclick="answerAsk('no')" title="Close without saving">Don't save</button><span></span><button onclick="answerAsk('cancel')" title="Go back to editing (Esc)">Cancel</button><button class="primary" onclick="answerAsk('yes')">Save</button></div>
</div></div>
<div id="resAsk" class="modal"><div class="box ask warn" role="alertdialog" aria-labelledby="resAskh">
 <div class="body"><div class="badge" data-i="warn"></div><div><h3 id="resAskh">Different video resolution</h3><p id="resAskMsg"></p></div></div>
 <div id="resAskInfo" class="resinfo" style="display:none"></div>
 <div class="abtns"><button type="button" id="resInfoBtn" onclick="toggleResInfo()" data-i="info"> Info</button><span></span><button onclick="answerResAsk(false)">No, don't add</button><button class="primary" onclick="answerResAsk(true)">Yes, add to timeline</button></div>
</div></div>
<div id="recov" class="modal"><div class="box ask" role="alertdialog" aria-labelledby="recovh">
 <div class="body"><div class="badge" data-i="save"></div><div><h3 id="recovh">Recover unsaved project?</h3><p id="recovMsg">An auto-saved project from your previous session was found. Would you like to restore it?</p></div></div>
 <div class="abtns"><span></span><button onclick="answerRecover(false)">Discard</button><button class="primary" onclick="answerRecover(true)">Recover</button></div>
</div></div>
<div id="extDlg" class="modal"><div class="box" style="max-width:560px;width:92vw">
 <div class="top" style="display:flex;align-items:center;margin:-6px 0 12px"><b>FFmpeg Engine &amp; Optional Community Packs</b><button class="ib" style="margin-left:auto" onclick="$('#extDlg').style.display='none'" data-i="close"></button></div>
 <div style="font-size:12px;line-height:1.55;color:#cfd6df">
  <p style="margin:0 0 8px"><b>FFmpeg</b> (separate external tool required for export, waveforms, and proxies): <b id="ffStatus">Checking…</b></p>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
   <button class="primary" id="ffDlBtn" onclick="dlFfmpeg()">Download FFmpeg automatically</button>
   <button onclick="locateFfmpeg()">Locate existing ffmpeg.exe…</button>
   <button onclick="openExtUrl('https://www.gyan.dev/ffmpeg/builds/')">gyan.dev builds</button>
   <button onclick="openExtUrl('https://ffmpeg.org/download.html')">ffmpeg.org</button>
  </div>
  <hr style="border:none;border-top:1px solid #323844;margin:12px 0">
  <p style="margin:0 0 6px"><b>Optional Community Packs (GPLv3 Luma Transitions &amp; Overlays)</b></p>
  <p class="hint" style="margin:0 0 8px">KlipKit ships with 500+ 100% MIT procedural transitions. Want extra community packs? Download them from their official repos and drop folders into your Packs directory:</p>
  <ul style="margin:0 0 10px;padding-left:18px">
   <li><a href="https://github.com/OpenShot/openshot-qt/tree/develop/src/transitions/extra" onclick="openExtUrl(this.href);return false" style="color:var(--acc2)">OpenShot Transitions Pack</a> — drop image masks into <code>Packs\&lt;Name&gt;\Effects\...</code></li>
   <li><a href="https://github.com/KDE/kdenlive/tree/master/data/lumas/HD" onclick="openExtUrl(this.href);return false" style="color:var(--acc2)">KDE Kdenlive HD Lumas</a></li>
   <li><a href="https://github.com/Jonray1/Luma-files-for-video-transitions-in-Shotcut-and-other-video-editors" onclick="openExtUrl(this.href);return false" style="color:var(--acc2)">Community Shotcut Luma Packs</a></li>
  </ul>
  <div class="btns" style="margin-top:8px"><button onclick="post('/open_packs')">Open Packs folder</button><button onclick="$('#extDlg').style.display='none'">Close</button></div>
 </div>
</div></div>
<div id="dropHint"><div>Drop files to import</div><small>Videos, pictures and music will be added to your library</small></div>
<div id="toast"></div>

<script>
const $ = s => document.querySelector(s);
const stage = $('#stage'), headsEl = $('#heads'), lanesEl = $('#lanes'), ruler = $('#ruler'), scroller = $('#scroller'), srcv = $('#srcv'), srci = $('#srci');

// ---------- icons (drawn for this app) ----------
const ICONS = {
  media: '<path d="M3 6.5h6l2 2h10V19H3z"/>', audio: '<path d="M9 17V5l11-2v12"/><circle cx="6" cy="17" r="3"/><circle cx="17" cy="15" r="3"/>',
  text: '<path d="M5 5h14M12 5v14M9 19h6"/>', transition: '<rect x="2.5" y="6" width="9" height="12" rx="1.5"/><rect x="12.5" y="6" width="9" height="12" rx="1.5"/><path d="M8 12h8m-2.5-2.5L16 12l-2.5 2.5"/>',
  effects: '<path d="M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
  elements: '<circle cx="7.5" cy="7.5" r="4"/><rect x="13" y="13" width="8" height="8" rx="1.5"/><path d="M17 3l4 6.5h-8z"/><path d="M4 14l6 6M10 14l-6 6"/>',
  split: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16M3 12h9"/>',
  edit: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
  undo: '<path d="M9 14L4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>', redo: '<path d="M15 14l5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/>',
  gap: '<path d="M3 5v14M21 5v14M7 12h10M10 9l-3 3 3 3M14 9l3 3-3 3"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>', cut: '<circle cx="6" cy="7" r="3"/><circle cx="6" cy="17" r="3"/><path d="M8.6 8.6L20 18M8.6 15.4L20 6"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
  crop: '<path d="M6 2v14a2 2 0 0 0 2 2h14M2 6h14a2 2 0 0 1 2 2v14"/>', speed: '<path d="M4 18a8 8 0 1 1 16 0"/><path d="M12 18l4-6"/><path d="M12 6v2M6.3 8.3l1.4 1.4M17.7 8.3l-1.4 1.4"/>',
  colour: '<path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z"/><path d="M9 14a3 3 0 0 0 3 3"/>',
  detach: '<path d="M9 17V5l9-2v10"/><circle cx="6.5" cy="17" r="2.5"/><circle cx="15.5" cy="13" r="2.5"/><path d="M3 21l18-18" stroke-dasharray="2 2.5"/>',
  film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 8h4M3 16h4M17 8h4M17 16h4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', unlock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 7.6-1.7"/>',
  camera: '<path d="M3 8h4l2-3h6l2 3h4v11H3z"/><circle cx="12" cy="13" r="3.5"/>',
  volume: '<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M16.5 9a4 4 0 0 1 0 6M19 6.5a8 8 0 0 1 0 11"/>', mute: '<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M16 9.5l5 5m0-5l-5 5"/>',
  full: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  play: '<path d="M7 4.5l12 7.5-12 7.5z" fill="currentColor"/>', pause: '<path d="M7 4.5h3.5v15H7zM13.5 4.5H17v15h-3.5z" fill="currentColor"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1" fill="currentColor"/>', prev: '<path d="M18 5l-9 7 9 7z" fill="currentColor"/><path d="M6 5v14"/>',
  next: '<path d="M6 5l9 7-9 7z" fill="currentColor"/><path d="M18 5v14"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>', eyeoff: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><path d="M3 3l18 18"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', unlock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 7.7-1.5"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>', search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>',
  folder: '<path d="M3 6.5h6l2 2h10V19H3z"/>', save: '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v5h7V3M8 21v-7h8v7"/>',
  check: '<path d="M5 12l5 5 9-10"/>', note: '<path d="M9 17V5l11-2v12"/><circle cx="6" cy="17" r="3"/><circle cx="17" cy="15" r="3"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/>', warn: '<path d="M12 3L2 20h20z"/><path d="M12 9v5M12 17h.01"/>',
  magnet: '<path d="M6 4v7a6 6 0 0 0 12 0V4M6 4h3v7a3 3 0 0 0 6 0V4h3M6 8h3M15 8h3"/>',
  fit: '<path d="M4 9V5h4M20 9V5h-4M4 15v4h4M20 15v4h-4M9 12h6"/>',
  flag: '<path d="M5 21V4h11l-2 4 2 4H5"/>',
};
const icon = (n, cls = '') => `<svg class="i ${cls}" viewBox="0 0 24 24">${ICONS[n] || ''}</svg>`;
function setIcon(el, n) { const t = el.dataset.label ?? (el.dataset.label = el.textContent); el.innerHTML = icon(n) + t; }
document.querySelectorAll('[data-i]').forEach(el => setIcon(el, el.dataset.i));

// ---------- state ----------
// per-clip settings and their defaults (the server uses the same names)
const D = {sy: 1, speed: 1, vol: 1, fin: 0, fout: 0, x: 0, y: 0, scale: 1, cl: 0, cr: 0, ct: 0, cb: 0, rot: 0, bri: 1, con: 1, sat: 1, temp: 0, blur: 0, tr: '',
           ang: 0, op: 1, sh: 0, sdist: 12, sblur: 14, sop: .6, pan: 0, pitch: 0, dn: 0, duck: 0, eq: '', lut: ''};
const PRESETS = {'16:9': [1920, 1080], '9:16': [1080, 1920], '1:1': [1080, 1080], '4:5': [1080, 1350], '4:3': [1440, 1080], '21:9': [2560, 1080]};
const newTrack = kind => ({kind, clips: [], hidden: false, muted: false, locked: false});
let media = [], tracks = [newTrack('video'), newTrack('audio')], markers = [],
    sel = null, T = 0, playing = false, clock = {T: 0, at: 0}, pps = 40, hist = [], future = [], nid = 1,
    srcMedia = null, mode = 'timeline', proj = null, canvasPreset = 'auto', drag = null, clipboard = null,
    dirty = false, editing = false, propsFor = undefined, projName = 'Untitled', previewMuted = false,
    rippleMode = false, proxyMode = false, pendingRecov = null,
    tab = 'media', cat = null, query = '', info = {outdir: '', gpu: false, sfx: []}, lastOut = '';
const els = new Map();  // clip id -> <video>/<img>/<audio> in the preview
const peaks = {}, peakWait = new Set(), waveCache = new Map(), textCache = new Map(), sfxPaths = {}, proxies = {}, proxyWait = new Set();

const url = p => '/media?path=' + encodeURIComponent(p);
const len = c => (c.out - c.in) / (c.speed || 1);
const end = c => c.start + len(c);
const total = () => Math.max(0, ...tracks.flatMap(t => t.clips.map(end)));
// a video row can be kept for titles, elements or effects (t.role): media goes on the plain video rows
const accepts = (t, type) => t.kind === 'audio' ? type === 'audio' : type !== 'audio' &&
  (t.role === 'splits' ? type === 'grid' : t.role === 'transitions' ? type === 'tr' : type !== 'grid' && type !== 'tr' && (!t.role || type === 'text' || type === 'fx'));
const ROLES = {titles: ['text', 'Titles'], elements: ['elements', 'Elements'], effects: ['effects', 'Effects'], splits: ['split', 'Split screen'], transitions: ['transition', 'Transitions']};
function roleLane(role, ti, at, d) {  // a free row of this kind at that time, or a new one (bottom for transitions, top for others)
  const free = x => x.kind === 'video' && x.role === role && !x.locked && !overlaps(x, at, d);
  let t = tracks[ti];
  if (!t || !free(t)) t = tracks.find(free);
  if (!t) { t = {...newTrack('video'), role}; role === 'transitions' ? tracks.push(t) : tracks.unshift(t); }
  return t;
}
const pushAudio = t => { const i = tracks.findIndex(x => x.role === 'transitions'); i >= 0 ? tracks.splice(i, 0, t) : tracks.push(t); };
const canvasSize = () => proj || {w: 1920, h: 1080};
const visual = c => c.type !== 'audio' && c.type !== 'fx' && c.type !== 'grid' && c.type !== 'tr';
const clamp01 = v => Math.max(0, Math.min(1, v));
const fmt = t => { t = Math.max(0, t || 0); const m = Math.floor(t / 60); return String(m).padStart(2, '0') + ':' + (t - m * 60).toFixed(1).padStart(4, '0'); };
function projFps() {
  let raw = 0;
  if (mode === 'source') raw = srcMedia?.fps || 0;
  else {
    for (const t of tracks) for (const c of t.clips) {
      if (c.type === 'video') {
        raw = c.fps || media.find(m => m.path === c.path)?.fps || 0;
        if (raw) break;
      }
      if (raw) break;
    }
  }
  if (!raw || !Number.isFinite(raw)) return 30;
  for (const r of [24, 25, 30, 50, 60, 120]) if (Math.abs(raw - r) <= Math.max(1.5, r * 0.04)) return r;
  return Math.max(1, Math.round(raw));
}
const tc = (t, fps = projFps()) => { t = Math.max(0, t || 0); const fr = Math.floor(t * fps + 1e-4), f = fr % fps, s = Math.floor(fr / fps); return [s / 3600 | 0, (s / 60 | 0) % 60, s % 60, f].map(v => String(v).padStart(2, '0')).join(':'); };
function parseTC(str, fps = projFps()) {
  const s = (str || '').trim().replace(/s$/i, '');
  if (!s) return null;
  if (s.includes(':')) {
    const p = s.split(':');
    if (p.length < 2 || p.length > 4 || p.some(x => x.trim() === '')) return null;
    const n = p.map(Number);
    if (n.some(x => !Number.isFinite(x) || x < 0)) return null;
    if (p.length === 4) return n[0] * 3600 + n[1] * 60 + n[2] + n[3] / fps;
    if (p.length === 3) return n[0] * 3600 + n[1] * 60 + n[2];
    return n[0] * 60 + n[1];
  }
  if (/^0\d{5,7}$/.test(s)) {
    const p = s.padStart(8, '0');
    return +p.slice(0, 2) * 3600 + +p.slice(2, 4) * 60 + +p.slice(4, 6) + +p.slice(6, 8) / fps;
  }
  const v = Number(s);
  return Number.isFinite(v) && v >= 0 ? v : null;
}
function say(msg) { const t = $('#toast'); t.textContent = msg; t.style.display = 'block'; clearTimeout(say.h); say.h = setTimeout(() => t.style.display = 'none', 3400); }
async function post(path, body) {
  const r = await fetch(path, {method: 'POST', headers: {'X-App': '1', 'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
  return r.json();
}
function findClip(id) {
  for (const t of tracks) { const i = t.clips.findIndex(c => c.id === id); if (i >= 0) return {t, i, c: t.clips[i]}; }
  return null;
}
const overlaps = (t, s, d, id) => t.clips.find(c => c.id !== id && c.start < s + d - 1e-6 && end(c) > s + 1e-6);
function placeAt(t, s, d, id) {  // first free spot at or after s on this layer
  s = Math.max(0, s);
  for (let hit; (hit = overlaps(t, s, d, id));) s = end(hit);
  return s;
}
function clampFades(c) { c.fin = Math.min(c.fin, len(c)); c.fout = Math.min(c.fout, len(c) - c.fin); }

// ---------- menus ----------
document.querySelectorAll('.menu>button').forEach(b => b.onclick = e => {
  const m = b.parentElement, open = m.classList.contains('open');
  document.querySelectorAll('.menu').forEach(x => x.classList.remove('open'));
  if (!open) m.classList.add('open'); e.stopPropagation();
});
document.addEventListener('click', () => { document.querySelectorAll('.menu').forEach(x => x.classList.remove('open')); hideCtx(); });
function showKeys() {
  alert('Space  play / pause\nS  cut at the red line\nDelete  delete the selected clip\n← →  move the red line 1 s (Shift: 5 s)\n, .  previous / next frame\n' +
        'M  add/remove marker · [ / ]  previous / next marker\nShift+Z  fit entire timeline in view\n' +
        'Alt + arrows  nudge the selected picture (Shift: 10 px)\nEsc  deselect / cancel / close window\nCtrl/Shift+click  pick several clips · Ctrl+A  all\nAlt+Del  close gap / join picked clips · Shift+Del  ripple delete\nAlt+[ / Alt+]  trim start / end to the red line\nCtrl+X cut · Alt+E settings · Alt+C crop · Ctrl+R speed\nCtrl+Alt+← / →  rotate 90° · Ctrl+Alt+D  detach audio · Ctrl+Shift+M  mute\nRight-click a clip for all of these\nCtrl+Z / Ctrl+Y  undo / redo\nCtrl+C / Ctrl+V  copy / paste at the red line\nCtrl+D  duplicate\nCtrl+S / Ctrl+O  save / open project\nCtrl+E  export\n\n' +
        'Click a picture on the screen to select it; double-click it (or its clip) to open its settings; right-click it for more.\nDrag titles, effects, transitions and stickers onto the timeline.');
}
function about() {
  alert('KlipKit\n\nA free, lightweight open-source video editor that works offline.\nBuilt-in titles, stickers, sound effects, transitions and looks included.\n\n' +
        'Uses FFmpeg (ffmpeg.org) for reading and saving video.');
}

// ---------- drawn clips: titles, stickers, colours, overlays ----------
// Baked into one full-frame picture, so the preview and the export look exactly the same. The content is drawn once,
// then moved, sized, turned, cropped, faded and shadowed as a picture (cheap enough to redo while dragging).
function drawClip(c, W, H) {
  const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
  drawInto(cv.getContext('2d', {willReadFrequently: true}), c, W, H); return cv;
}
// draws the content in frame coordinates on g, whatever its scale; z = device pixels per frame pixel (canvas shadows ignore the scale)
function drawInto(g, c, W, H, z = 1) {
  const u = H / 1080;
  if (c.bg) {
    if (c.gb) { const a = (c.ga || 0) * Math.PI / 180, dx = Math.cos(a) * W / 2, dy = Math.sin(a) * H / 2, gr = g.createLinearGradient(W / 2 - dx, H / 2 - dy, W / 2 + dx, H / 2 + dy);
                gr.addColorStop(0, c.bg); gr.addColorStop(1, c.gb); g.fillStyle = gr; } else g.fillStyle = c.bg;
    g.fillRect(0, 0, W, H);
  }
  if (c.ov) drawOverlay(g, c, W, H);
  if (c.text) {
    const px = c.fs * u, lines = String(c.text).split('\n'), lh = px * (c.lh || 1.2), al = c.align || 'center';
    g.font = (c.italic ? 'italic ' : '') + (c.bold ? 'bold ' : '') + px + 'px "' + (c.font || 'Segoe UI') + '", "Segoe UI Emoji", sans-serif';
    g.textAlign = al; g.textBaseline = 'middle';
    const ax = W / 2 + c.x * W, top = H / 2 + c.y * H - lh * (lines.length - 1) / 2;
    const ws = lines.map(l => g.measureText(l).width), bw = Math.max(...ws);
    if (c.box) {
      const pad = px * .45, bx = al === 'left' ? ax - pad : al === 'right' ? ax - bw - pad : ax - bw / 2 - pad;
      g.globalAlpha = c.bop ?? 1; g.fillStyle = c.bcolor || '#000000';
      g.beginPath(); g.roundRect(bx, top - lh / 2 - px * .12, bw + pad * 2, lh * lines.length + px * .24, px * (c.radius ?? .2)); g.fill();
      g.globalAlpha = 1;
    }
    if (c.bar) { g.fillStyle = c.bar; const bx = al === 'left' ? ax - px * .45 - px * .18 : ax - bw / 2 - px * .7; g.fillRect(bx, top - lh / 2, px * .14, lh * lines.length); }
    lines.forEach((l, i) => {
      const y = top + i * lh, sz = i && c.sub ? c.sub : 1;
      if (sz !== 1) g.font = (c.italic ? 'italic ' : '') + px * sz + 'px "' + (c.font || 'Segoe UI') + '", "Segoe UI Emoji", sans-serif';
      if (c.glow) { g.shadowColor = c.glow; g.shadowBlur = px * .5 * z; }
      else if (c.shadow) { g.shadowColor = 'rgba(0,0,0,.75)'; g.shadowBlur = px / 7 * z; g.shadowOffsetY = px / 18 * z; }
      if (c.outline) { g.lineJoin = 'round'; g.lineWidth = c.outline * u * 2; g.strokeStyle = c.ocolor || '#000'; g.strokeText(l, ax, y); g.shadowColor = 'transparent'; }
      g.fillStyle = c.color || '#fff'; g.fillText(l, ax, y);
      if (c.glow) g.fillText(l, ax, y);
      g.shadowColor = 'transparent'; g.shadowBlur = g.shadowOffsetY = 0;
    });
  }
}
let grainTile = null;
function drawOverlay(g, c, W, H) {
  const a = c.amt ?? .7, lc = c.lc || '255,170,60';
  if (c.ov === 'vignette') {
    const r = g.createRadialGradient(W / 2, H / 2, Math.min(W, H) * .35, W / 2, H / 2, Math.hypot(W, H) / 2), col = c.lc || '0,0,0';
    r.addColorStop(0, `rgba(${col},0)`); r.addColorStop(1, `rgba(${col},${a})`); g.fillStyle = r; g.fillRect(0, 0, W, H);
  } else if (c.ov === 'bars') {
    const h = Math.max(0, (H - W / 2.39) / 2) || H * .12; g.fillStyle = '#000'; g.fillRect(0, 0, W, h); g.fillRect(0, H - h, W, h);
  } else if (c.ov === 'pillar') {
    const w = Math.max(0, (W - H * 4 / 3) / 2) || W * .1; g.fillStyle = '#000'; g.fillRect(0, 0, w, H); g.fillRect(W - w, 0, w, H);
  } else if (c.ov === 'frame') {
    const b = Math.min(W, H) * (c.fw || .04), r = Math.min(W, H) * (c.fr || 0);
    g.fillStyle = c.bg2 || '#ffffff'; g.fillRect(0, 0, W, H);
    g.globalCompositeOperation = 'destination-out'; g.beginPath(); g.roundRect(b, b, W - 2 * b, H - 2 * b, r); g.fill(); g.globalCompositeOperation = 'source-over';
  } else if (c.ov === 'leak') {
    const x = W * (c.lx ?? .9), y = H * (c.ly ?? .1), r = g.createRadialGradient(x, y, 0, x, y, Math.hypot(W, H) * .6);
    r.addColorStop(0, `rgba(${lc},${a})`); r.addColorStop(.5, `rgba(${lc},${a * .35})`); r.addColorStop(1, `rgba(${lc},0)`); g.fillStyle = r; g.fillRect(0, 0, W, H);
  } else if (c.ov === 'shade') {
    g.fillStyle = `rgba(0,0,0,${a * .6})`; g.fillRect(0, 0, W, H);
  } else if (c.ov === 'tint') {
    g.fillStyle = `rgba(${lc},${a})`; g.fillRect(0, 0, W, H);
  } else if (c.ov === 'gradient' || c.ov === 'gradtop' || c.ov === 'fade2') {
    const grad = (y0, y1) => { const r = g.createLinearGradient(0, y0, 0, y1); r.addColorStop(0, 'rgba(0,0,0,0)'); r.addColorStop(1, `rgba(0,0,0,${a})`); g.fillStyle = r; g.fillRect(0, Math.min(y0, y1), W, Math.abs(y1 - y0)); };
    if (c.ov !== 'gradtop') grad(H * .45, H);
    if (c.ov !== 'gradient') grad(H * .55, 0);
  } else if (c.ov === 'scan') {
    g.fillStyle = `rgba(0,0,0,${a * .5})`; const s = Math.max(2, Math.round(H / 270));
    for (let y = 0; y < H; y += s * 2) g.fillRect(0, y, W, s);
  } else if (c.ov === 'grain') {
    if (!grainTile) {  // the same seeded noise every time, so the preview and the export match
      grainTile = document.createElement('canvas'); grainTile.width = grainTile.height = 256;
      const t = grainTile.getContext('2d'), im = t.createImageData(256, 256); let s = 12345;
      for (let i = 0; i < im.data.length; i += 4) { s = (s * 1103515245 + 12345) & 0x7fffffff; const v = s >> 23; im.data[i] = im.data[i + 1] = im.data[i + 2] = v; im.data[i + 3] = 255; }
      t.putImageData(im, 0, 0);
    }
    g.globalAlpha = a * .35; g.fillStyle = g.createPattern(grainTile, 'repeat'); g.fillRect(0, 0, W, H); g.globalAlpha = 1;
  }
}
function drawKey(c, W, H) { return JSON.stringify([c.text, c.font, c.fs, c.color, c.bold, c.italic, c.outline, c.ocolor, c.shadow, c.glow, c.box, c.bcolor, c.bop, c.radius,
                                                    c.bar, c.align, c.lh, c.sub, c.bg, c.gb, c.ga, c.ov, c.amt, c.bg2, c.lc, c.lx, c.ly, c.fw, c.fr, W, H]); }
const contentCache = new Map();
// The drawn content and its bounding box. Text is drawn where it was placed (so it stays inside the frame);
// moving it later only shifts the picture by the difference.
function contentInfo(c, W, H) {
  const key = drawKey(c, W, H);
  let ci = contentCache.get(key); if (ci) return ci;
  const x0 = c.text ? (c.align === 'left' ? -0.45 : c.align === 'right' ? 0.45 : 0) : 0, y0 = 0;
  const cv = drawClip({...c, x: x0, y: y0}, W, H), px = new Uint32Array(cv.getContext('2d').getImageData(0, 0, W, H).data.buffer);
  let l = W, r = -1, t = H, b = -1;
  for (let y = 0; y < H; y++) {
    const row = y * W; let a = -1, z = -1;
    for (let x = 0; x < W; x++) if (px[row + x] >>> 24) { a = x; break; }
    if (a < 0) continue;
    for (let x = W - 1; x >= a; x--) if (px[row + x] >>> 24) { z = x; break; }
    l = Math.min(l, a); r = Math.max(r, z); if (t > y) t = y; b = y;
  }
  if (r < 0) { l = t = 0; r = b = 1; }
  else { l = Math.max(0, l - 2); t = Math.max(0, t - 2); r = Math.min(W - 1, r + 2); b = Math.min(H - 1, b + 2); }  // room for edges drawn sharper
  ci = {cv, x0, y0, bx: l, by: t, bw: r - l + 1, bh: b - t + 1};
  if (contentCache.size > 30) contentCache.clear();
  contentCache.set(key, ci); return ci;
}
const tf = c => [c.x || 0, c.y || 0, c.scale ?? 1, c.ang || 0, c.rot || 0, c.cl || 0, c.cr || 0, c.ct || 0, c.cb || 0, c.op ?? 1, c.sh || 0, c.sdist, c.sblur, c.sop, c.sy ?? 1];
// draws clip c onto g (a W×H frame); k = device pixels per frame pixel (canvas shadows don't scale with the transform)
const sharpCache = new Map();
function contentAt(c, W, H, zx, zy) {  // the content redrawn at zx × zy device pixels per frame pixel, so it stays sharp at any size
  const ci = contentInfo(c, W, H), m = Math.sqrt(16e6 / Math.max(1, ci.bw * zx * ci.bh * zy));
  if (m < 1) { zx *= m; zy *= m; }
  const key = drawKey(c, W, H) + zx.toFixed(3) + ',' + zy.toFixed(3);
  let cv = sharpCache.get(key);
  if (!cv) {
    cv = document.createElement('canvas'); cv.width = Math.max(1, Math.ceil(ci.bw * zx)); cv.height = Math.max(1, Math.ceil(ci.bh * zy));
    const g = cv.getContext('2d'); g.scale(zx, zy); g.translate(-ci.bx, -ci.by); drawInto(g, {...c, x: ci.x0, y: ci.y0}, W, H, Math.sqrt(zx * zy));
    if (sharpCache.size > 40) sharpCache.clear();
    sharpCache.set(key, cv);
  }
  return {ci, cv, zx, zy};
}
function composeDrawn(g, c, W, H, k = 1) {
  const [x, y, s, ang, rot, cl, cr, ct, cb, op, sh] = tf(c), sy = c.sy ?? 1, {ci, cv, zx, zy} = contentAt(c, W, H, s * k, s * sy * k), {bx, by, bw, bh} = ci;
  g.save();
  g.globalAlpha = op;
  if (sh) { const d = (c.sdist ?? 12) / Math.SQRT2 * H / 1080 * k; g.shadowColor = `rgba(0,0,0,${c.sop ?? .6})`; g.shadowBlur = (c.sblur ?? 14) * H / 1080 * k; g.shadowOffsetX = g.shadowOffsetY = d; }
  g.translate(bx + bw / 2 + (x - ci.x0) * W, by + bh / 2 + (y - ci.y0) * H); g.rotate((rot + ang) * Math.PI / 180); g.scale(s, s * sy);
  const sw = bw * (1 - cl - cr), shh = bh * (1 - ct - cb);
  if (sw > 0 && shh > 0) g.drawImage(cv, cl * bw * zx, ct * bh * zy, sw * zx, shh * zy, -bw / 2 + cl * bw, -bh / 2 + ct * bh, sw, shh);
  g.restore();
}
function textURL(c, W, H) {
  if (!W) ({w: W, h: H} = canvasSize());
  const key = drawKey(c, W, H) + tf(c);
  let u = textCache.get(key); if (u) return u;
  const cv = document.createElement('canvas'); cv.width = W; cv.height = H; composeDrawn(cv.getContext('2d'), c, W, H);
  u = cv.toDataURL('image/png');
  if (textCache.size > 120) textCache.clear();
  textCache.set(key, u); return u;
}
const thumbURL = c => textURL(c, 192, 108);
function drawPreview(el, c, W, H, k) {  // the drawn clip on the preview screen, at the screen's own resolution
  const cw = Math.round(W * k), ch = Math.round(H * k), key = drawKey(c, W, H) + tf(c) + cw;
  if (el._k === key) return;
  el._k = key; el.width = cw; el.height = ch;
  const g = el.getContext('2d'); g.setTransform(cw / W, 0, 0, ch / H, 0, 0); composeDrawn(g, c, W, H, cw / W);
}
const DRAWN = {fs: 100, color: '#ffffff', bold: false, italic: false, outline: 0, ocolor: '#000000', shadow: false, glow: '', box: false, bcolor: '#000000', bop: 1, align: 'center', font: 'Segoe UI', x: 0, y: 0};
function addDrawn(p, ti, at, role) {
  let t = tracks[ti];
  const d = p.dur || 5;
  at = at ?? T;
  snapshot();
  if (role) t = roleLane(role, ti, at, d);
  else if (!t || t.kind !== 'video' || t.role || t.locked || overlaps(t, at, d)) {  // drawn things go on their own layer on top
    t = tracks.find(x => x.kind === 'video' && !x.role && !x.locked && !x.clips.length && tracks.indexOf(x) === 0);
    if (!t) { t = newTrack('video'); tracks.unshift(t); }
  }
  const c = {...D, ...DRAWN, ...p, id: nid++, type: 'text', start: at, in: 0, out: d, max: null};
  delete c.dur; delete c.key; c.name = p.label || (c.text || p.name || 'Text').split('\n')[0];
  t.clips.push(c); sel = c.id; renderTL(); showTrack(t); seekTo(at);
  say(c.text != null && !p.sticker ? 'Added. Drag it on the screen to move it; double-click it to change the words.' : 'Added "' + c.name + '". Drag it on the screen to move it; corners resize, the round handle turns it.');
}

// ---------- libraries (everything here is made by the app: free to use, no licence) ----------
const TITLES = {
  'Titles': [
    {name: 'Default title', text: 'YOUR TITLE HERE', fs: 110, bold: true, shadow: true},
    {name: 'Bold impact', text: 'BIG NEWS', font: 'Impact', fs: 170, outline: 7, ocolor: '#000000'},
    {name: 'Yellow outline', text: 'AWESOME!', font: 'Arial Black', fs: 130, color: '#ffd23f', outline: 9, ocolor: '#1b1b1b'},
    {name: 'Elegant', text: 'A Summer Story', font: 'Georgia', fs: 110, italic: true, shadow: true},
    {name: 'Neon glow', text: 'NEON NIGHTS', fs: 120, bold: true, glow: '#22d3ee'},
    {name: 'Pink neon', text: 'Let’s party', font: 'Segoe Script', fs: 120, bold: true, color: '#ffe6f4', glow: '#ff3fa4'},
    {name: 'Boxed', text: 'TODAY', font: 'Bahnschrift', fs: 110, bold: true, box: true, bcolor: '#1fb98a', color: '#04130d'},
    {name: 'Typewriter', text: 'Day 1.', font: 'Consolas', fs: 96, box: true, bcolor: '#000000', bop: .7},
    {name: 'Handwritten', text: 'Hello there', font: 'Segoe Script', fs: 120, shadow: true},
    {name: 'Comic', text: 'WOW!', font: 'Comic Sans MS', fs: 150, bold: true, color: '#ff4fa3', outline: 8, ocolor: '#ffffff'},
    {name: 'Minimal', text: 'minimal', font: 'Segoe UI Light', fs: 130, color: '#ffffff'},
    {name: 'Retro', text: 'RETRO', font: 'Arial Black', fs: 150, color: '#ff7a2f', outline: 6, ocolor: '#2b0f4a', shadow: true},
  ],
  'Lower thirds': [
    {name: 'Name bar', text: 'Alex Morgan\nVideo creator', fs: 64, sub: .7, bold: true, box: true, bcolor: '#1fb98a', color: '#ffffff', align: 'left', x: -0.43, y: 0.32},
    {name: 'Dark bar', text: 'Jamie Lee\nTravel guide', fs: 60, sub: .7, box: true, bcolor: '#000000', bop: .7, align: 'left', x: -0.43, y: 0.33},
    {name: 'Accent line', text: 'Location\nKyoto, Japan', fs: 60, sub: .75, bold: true, bar: '#22d3ee', shadow: true, align: 'left', x: -0.42, y: 0.32},
    {name: 'Clean white', text: 'Sam Rivera\nChef', fs: 60, sub: .7, bold: true, color: '#111111', box: true, bcolor: '#ffffff', bop: .92, align: 'left', x: -0.43, y: 0.33},
    {name: 'Red label', text: 'BREAKING', font: 'Arial Black', fs: 56, box: true, bcolor: '#d62828', radius: .05, align: 'left', x: -0.43, y: 0.3},
  ],
  'Subtitles': [
    {name: 'Classic subtitle', text: 'This is what someone says.', fs: 58, outline: 4, ocolor: '#000000', y: 0.4},
    {name: 'Boxed subtitle', text: 'This is what someone says.', fs: 56, box: true, bcolor: '#000000', bop: .6, y: 0.4},
    {name: 'Yellow subtitle', text: 'This is what someone says.', fs: 58, color: '#ffe14d', outline: 4, ocolor: '#000000', y: 0.4},
    {name: 'Big captions', text: 'THIS IS HUGE', font: 'Arial Black', fs: 84, outline: 7, ocolor: '#000000', y: 0.3},
    {name: 'Top caption', text: 'Wait for it…', fs: 64, bold: true, box: true, bcolor: '#ffffff', color: '#111111', y: -0.38},
  ],
  'Openers': [
    {name: 'Chapter', text: 'CHAPTER ONE\nThe beginning', font: 'Georgia', fs: 120, sub: .4, shadow: true},
    {name: 'Big opener', text: 'THE TRIP', font: 'Impact', fs: 260, color: '#ffffff', shadow: true},
    {name: 'Glow opener', text: 'NOW PLAYING', font: 'Bahnschrift', fs: 140, bold: true, glow: '#1fb98a'},
    {name: 'On black', text: 'Once upon a time…', font: 'Georgia', fs: 100, italic: true, bg: '#000000'},
    {name: 'On colour', text: 'EPISODE 2', font: 'Arial Black', fs: 150, color: '#ffffff', bg: '#1f6f8b'},
  ],
  'End credits': [
    {name: 'Thanks for watching', text: 'Thanks for watching!', fs: 110, bold: true, shadow: true},
    {name: 'Subscribe', text: '🔔 SUBSCRIBE', font: 'Arial Black', fs: 90, box: true, bcolor: '#e02424', radius: .3, y: 0.25},
    {name: 'Credits', text: 'Made by\nYOUR NAME\n\nMusic\nYOUR NAME', fs: 64, lh: 1.35, shadow: true, bg: '#000000'},
    {name: 'See you', text: 'See you next time 👋', font: 'Segoe Script', fs: 100, bold: true, shadow: true},
  ],
  'Callouts': [
    {name: 'Yellow sticker', text: 'NEW!', font: 'Arial Black', fs: 90, color: '#111111', box: true, bcolor: '#ffd23f', radius: .5, x: 0.3, y: -0.3},
    {name: 'Arrow note', text: '⟵ look here', font: 'Segoe Script', fs: 90, bold: true, color: '#ffffff', shadow: true, x: 0.2},
    {name: 'Price tag', text: '$9.99', font: 'Arial Black', fs: 100, color: '#ffffff', box: true, bcolor: '#1fb98a', radius: .2, x: 0.3, y: 0.25},
    {name: 'Warning', text: '⚠ WARNING', font: 'Arial Black', fs: 80, color: '#111111', box: true, bcolor: '#ffb703', radius: .1, y: -0.35},
  ],
};
// generated titles: every style in every font
const TCOL = ['#ffd23f', '#22d3ee', '#ff4fa3', '#1fb98a', '#ff7a2f', '#a78bfa', '#e02424', '#3b82f6'];
const TSTYLES = [['Clean', {}], ['Shadow', {shadow: true}], ['Outline', {outline: 6, ocolor: '#000000'}], ['Thick outline', {outline: 12, ocolor: '#000000', bold: true}],
  ['Glow', C => ({glow: C})], ['Neon', C => ({glow: C, bold: true, color: '#ffffff'})], ['Coloured', C => ({color: C, shadow: true})],
  ['Coloured outline', C => ({color: C, outline: 7, ocolor: '#111111'})], ['Box', C => ({box: true, bcolor: C, color: '#ffffff'})],
  ['Dark box', {box: true, bcolor: '#000000', bop: .65}], ['Light box', {box: true, bcolor: '#ffffff', color: '#111111'}], ['Pill', C => ({box: true, bcolor: C, radius: .6})],
  ['Accent bar', C => ({bar: C, shadow: true, align: 'left', x: -.4})], ['On colour', C => ({bg: C})], ['Italic', {italic: true, shadow: true}],
  ['Lower third', C => ({box: true, bcolor: C, align: 'left', x: -.43, y: .32, fs: 64, text: 'Your Name\nSubtitle', sub: .7})]];
const TFONTS = ['Segoe UI', 'Segoe UI Light', 'Arial', 'Arial Black', 'Bahnschrift', 'Calibri', 'Cambria', 'Comic Sans MS', 'Consolas', 'Courier New',
                'Georgia', 'Impact', 'Segoe Print', 'Segoe Script', 'Tahoma', 'Times New Roman', 'Trebuchet MS', 'Verdana'];
TSTYLES.forEach(([st, p], si) => TITLES['Style: ' + st] = TFONTS.map((font, fi) => ({name: st + ' · ' + font, text: 'Your Title', font, fs: 120,
  ...(typeof p === 'function' ? p(TCOL[(si + fi) % TCOL.length]) : p)})));
const STICK = (chars, extra = {}) => [...chars].filter(ch => ch.trim()).map(ch => ({name: ch, label: 'Sticker ' + ch, text: ch, font: 'Segoe UI Emoji', fs: 260, sticker: true, ...extra}));
const EMOJI = s => s.match(/\p{Extended_Pictographic}️?(‍\p{Extended_Pictographic}️?)*/gu) || [];
const ELEMENTS = {
  'Emoji': EMOJI('😀😂🤣😍🤩😎🥳😮😱😢😭😡🤔🙄😴🤯🥺😇🤗🤫').map(ch => STICK(ch)[0]),
  'Hands': EMOJI('👍👎👏🙌👋✌️🤞👌🤘🙏💪👉👈👆👇').map(ch => STICK(ch)[0]),
  'Love': EMOJI('❤️🧡💛💚💙💜🖤💕💖💘💝💋🌹😘🥰💌').map(ch => STICK(ch)[0]),
  'Fun': EMOJI('🔥💯✨🎉🎊💥💫💨💦👀🎈🎁🚀💎🏆⭐🌟💡').map(ch => STICK(ch)[0]),
  'Nature': EMOJI('☀️🌙🌈❄️⚡🌊🍀🌸🌻🌴🍕🍔☕🍰🐶🐱').map(ch => STICK(ch)[0]),
  'Social': EMOJI('🔔💬📢📷🎮🎵🎬📌✅❌❗❓📍🛒').map(ch => STICK(ch)[0]),
  'Arrows & shapes': STICK('➜⬅⬆⬇↗↘★●■▲◆♥✔✖', {font: 'Segoe UI Symbol', fs: 240, color: '#ffd23f', outline: 6, ocolor: '#000000'}),
};
// every emoji and symbol this PC's fonts can draw (missing ones would show as empty boxes)
function hasGlyph(ch, font) {
  const g = hasGlyph.g || (hasGlyph.g = Object.assign(document.createElement('canvas'), {width: 24, height: 24}).getContext('2d', {willReadFrequently: true}));
  const pic = c => { g.clearRect(0, 0, 24, 24); g.font = `20px "${font}"`; g.textBaseline = 'top'; g.fillStyle = '#fff'; g.fillText(c, 0, 0); return g.getImageData(0, 0, 24, 24).data.join(); };
  const miss = (hasGlyph.m ||= {})[font] ||= pic(String.fromCodePoint(0x10FFFD)), p = pic(ch);
  return p !== miss && /[^0,]/.test(p);
}
const range = (a, b, ok) => { const out = []; for (let i = a; i <= b; i++) { const ch = String.fromCodePoint(i); if (ok(ch)) out.push(ch); } return out; };
const EMO = /\p{Emoji_Presentation}/u;
const EMOJI_BLOCKS = [['Smileys & people', 0x1F600, 0x1F64F], ['More faces & people', 0x1F900, 0x1F9FF], ['Nature, food & things', 0x1F300, 0x1F5FF],
                      ['Travel & places', 0x1F680, 0x1F6FF], ['Newer emoji', 0x1FA70, 0x1FAFF], ['Emoji symbols', 0x2600, 0x2BFF]];
const SYMBOL_BLOCKS = [['Arrows', [[0x2190, 0x21FF], [0x27F0, 0x27FF], [0x2900, 0x297F], [0x2B00, 0x2B2F]]], ['Shapes', [[0x25A0, 0x25FF], [0x2580, 0x259F]]],
                       ['Dingbats', [[0x2700, 0x27BF]]], ['Symbols', [[0x2600, 0x26FF]]], ['Maths & marks', [[0x2200, 0x22FF], [0x2100, 0x214F]]]];
let allGlyphs = null;
function glyphCats() {  // made once, the first time the Elements tab opens
  if (allGlyphs) return allGlyphs;
  allGlyphs = {};
  for (const [n, a, b] of EMOJI_BLOCKS) allGlyphs['All emoji: ' + n] = STICK(range(a, b, ch => EMO.test(ch) && hasGlyph(ch, 'Segoe UI Emoji')).join(''));
  for (const [n, rs] of SYMBOL_BLOCKS) allGlyphs['Symbols: ' + n] = STICK(rs.flatMap(([a, b]) => range(a, b, ch => !EMO.test(ch) && hasGlyph(ch, 'Segoe UI Symbol'))).join(''),
                                                                       {font: 'Segoe UI Symbol', fs: 240, color: '#ffd23f', outline: 6, ocolor: '#000000'});
  return allGlyphs;
}
const COLOURS = [['Black', '#000000'], ['White', '#ffffff'], ['Grey', '#6b7280'], ['Red', '#d62828'], ['Orange', '#f77f00'], ['Yellow', '#fcbf49'],
                 ['Green', '#2a9d55'], ['Teal', '#1fb98a'], ['Cyan', '#22d3ee'], ['Blue', '#2563eb'], ['Navy', '#14213d'], ['Purple', '#7c3aed'],
                 ['Pink', '#ec4899'], ['Brown', '#7f5539'], ['Cream', '#f1e3c8'], ['Charcoal', '#1f2937'], ['Silver', '#cbd5e1'], ['Maroon', '#7f1d1d'],
                 ['Crimson', '#be123c'], ['Coral', '#fb7185'], ['Peach', '#fdba74'], ['Amber', '#f59e0b'], ['Gold', '#d4a017'], ['Lime', '#84cc16'], ['Mint', '#6ee7b7'],
                 ['Forest', '#166534'], ['Olive', '#556b2f'], ['Sky', '#38bdf8'], ['Ocean', '#0e7490'], ['Royal blue', '#1d4ed8'], ['Indigo', '#4338ca'],
                 ['Lavender', '#c4b5fd'], ['Violet', '#8b5cf6'], ['Magenta', '#d946ef'], ['Rose', '#f43f5e'], ['Beige', '#e7d8b5'], ['Sand', '#d6b98c'],
                 ['Chocolate', '#4a2c1a'], ['Ivory', '#fffbeb'], ['Slate', '#475569'], ['Midnight', '#0b1026'], ['Wine', '#5b0e2d'], ['Turquoise', '#14b8a6'],
                 ['Salmon', '#fa8072'], ['Khaki', '#c3b091'], ['Steel', '#4682b4'], ['Plum', '#7e3a7e'], ['Emerald', '#10b981'], ['Tangerine', '#ff8c1a'],
                 ['Lemon', '#fde047'], ['Blush', '#fbcfe8'], ['Denim', '#3b5b92']].map(([n, v]) => ({name: n, label: 'Colour: ' + n, bg: v, text: ''}));
const GRADIENTS = [['Sunset', '#ff7e5f', '#feb47b', 0], ['Ocean', '#2193b0', '#6dd5ed', 90], ['Purple dream', '#7f00ff', '#e100ff', 45], ['Peach', '#ffecd2', '#fcb69f', 90],
  ['Night sky', '#0f2027', '#2c5364', 90], ['Mint', '#d4fc79', '#96e6a1', 45], ['Fire', '#f12711', '#f5af19', 90], ['Royal', '#141e30', '#243b55', 0],
  ['Candy', '#ff9a9e', '#fecfef', 45], ['Lagoon', '#43cea2', '#185a9d', 135], ['Dusk', '#2c3e50', '#fd746c', 90], ['Lemonade', '#fdfc47', '#24fe41', 45],
  ['Berry', '#8e2de2', '#4a00e0', 90], ['Steel', '#bdc3c7', '#2c3e50', 90], ['Coral reef', '#ff512f', '#dd2476', 0], ['Forest', '#134e5e', '#71b280', 90],
  ['Cotton candy', '#a1c4fd', '#c2e9fb', 45], ['Gold', '#f7971e', '#ffd200', 90], ['Deep sea', '#000428', '#004e92', 90], ['Rose', '#ee9ca7', '#ffdde1', 0],
  ['Aurora', '#00c9ff', '#92fe9d', 45], ['Wine', '#4b134f', '#c94b4b', 90], ['Black fade', '#000000', '#434343', 90], ['White fade', '#ffffff', '#d7dde8', 90]]
  .map(([n, a, b, ga]) => ({name: n, label: 'Gradient: ' + n, bg: a, gb: b, ga, text: ''}));
const LOOKS = {
  'Colour looks': [['Original', {}], ['Black & white', {sat: 0}], ['Sepia', {sat: 0, temp: 1, con: 1.05}], ['Vintage', {sat: .6, con: .9, temp: .5, bri: 1.05}],
    ['Warm', {temp: .45}], ['Cool', {temp: -.45}], ['Vivid', {sat: 1.6, con: 1.15}], ['Faded', {con: .75, sat: .7, bri: 1.1}],
    ['Cinematic', {con: 1.18, sat: .85, temp: -.15}], ['Dramatic', {con: 1.45, sat: .8, bri: .95}], ['Noir', {sat: 0, con: 1.55, bri: .9}],
    ['Sunset', {temp: .8, sat: 1.3}], ['Arctic', {temp: -.8, sat: .8, bri: 1.1}], ['Bright', {bri: 1.25, con: 1.05}], ['Moody', {bri: .85, sat: .75, temp: -.2}]],
  'Film looks': [['Film warm', {temp: .3, con: 1.1, sat: .9}], ['Film cool', {temp: -.3, con: 1.1, sat: .9}], ['Bleach bypass', {sat: .45, con: 1.35}],
    ['Teal & orange', {temp: .25, sat: 1.25, con: 1.15}], ['Old film', {sat: .4, temp: .6, con: .85, bri: 1.05, blur: .8}], ['Matte', {con: .8, bri: 1.08, sat: .85}],
    ['Washed', {con: .7, bri: 1.15, sat: .6}], ['Silver', {sat: .15, con: 1.25, temp: -.2}], ['Golden hour', {temp: .7, bri: 1.08, sat: 1.15}],
    ['Blue hour', {temp: -.6, bri: .92, sat: 1.1}], ['Night', {temp: -.7, bri: .75, sat: .7, con: 1.15}], ['Day for night', {temp: -.9, bri: .6, sat: .5, con: 1.2}]],
  'Mood': [['Happy', {bri: 1.12, sat: 1.35, temp: .15}], ['Calm', {sat: .8, temp: -.2, con: .9}], ['Romantic', {temp: .4, sat: 1.1, blur: 1, bri: 1.08}],
    ['Mystery', {bri: .8, con: 1.3, sat: .6, temp: -.3}], ['Horror', {sat: .3, con: 1.5, bri: .8, temp: -.4}], ['Dream', {blur: 2, bri: 1.15, con: .85, sat: 1.2}],
    ['Retro', {sat: .75, temp: .55, con: .95}], ['Pop', {sat: 1.9, con: 1.2}], ['Pastel', {sat: .6, bri: 1.18, con: .8}], ['Gritty', {sat: .55, con: 1.6}],
    ['Soft', {con: .85, blur: .8, bri: 1.06}], ['Punchy', {con: 1.3, sat: 1.3}]],
  'Seasons & places': [['Spring', {sat: 1.25, temp: .1, bri: 1.06}], ['Summer', {temp: .5, sat: 1.3, bri: 1.08}], ['Autumn', {temp: .75, sat: 1.1, con: 1.05}],
    ['Winter', {temp: -.7, sat: .7, bri: 1.1}], ['Desert', {temp: .9, sat: .9, con: 1.1}], ['Ocean', {temp: -.5, sat: 1.3}], ['Forest', {temp: -.1, sat: 1.2, con: 1.1, bri: .95}],
    ['City night', {temp: -.4, con: 1.3, sat: 1.1, bri: .9}], ['Tropical', {sat: 1.6, temp: .2, bri: 1.05}], ['Snow', {bri: 1.25, temp: -.4, sat: .6}]],
  'Black & white': [['Soft B&W', {sat: 0, con: .85}], ['Hard B&W', {sat: 0, con: 1.6}], ['Bright B&W', {sat: 0, bri: 1.2}], ['Dark B&W', {sat: 0, bri: .8, con: 1.2}],
    ['Warm B&W', {sat: 0, temp: .5}], ['Cool B&W', {sat: 0, temp: -.5}]],
  'Blur': [['Slight blur', {blur: .8}], ['Soft focus', {blur: 1.5}], ['Dreamy', {blur: 3, bri: 1.1, sat: 1.2}], ['Glow', {blur: 4, bri: 1.2}], ['Blur', {blur: 8}], ['Heavy blur', {blur: 20}]],
};
const OVERLAYS = [{name: 'Vignette', ov: 'vignette', amt: .75}, {name: 'Strong vignette', ov: 'vignette', amt: 1}, {name: 'Cinema bars', ov: 'bars'},
                  {name: 'White frame', ov: 'frame', bg2: '#ffffff'}, {name: 'Black frame', ov: 'frame', bg2: '#000000'}, {name: 'Light leak', ov: 'leak', amt: .8},
                  {name: 'Darken', ov: 'shade', amt: .8}, {name: 'Bottom shade', ov: 'gradient', amt: .85},
                  {name: 'Soft vignette', ov: 'vignette', amt: .5}, {name: 'White vignette', ov: 'vignette', amt: .8, lc: '255,255,255'}, {name: 'Blue vignette', ov: 'vignette', amt: .8, lc: '20,40,120'},
                  {name: 'Warm leak left', ov: 'leak', amt: .8, lc: '255,150,60', lx: .05, ly: .1}, {name: 'Pink leak', ov: 'leak', amt: .8, lc: '255,80,160'},
                  {name: 'Blue leak', ov: 'leak', amt: .8, lc: '80,160,255', lx: .1, ly: .9}, {name: 'Gold leak', ov: 'leak', amt: .8, lc: '255,210,90', lx: .5, ly: 0},
                  {name: 'Red leak', ov: 'leak', amt: .8, lc: '255,60,40', lx: 1, ly: 1}, {name: 'Green leak', ov: 'leak', amt: .7, lc: '90,255,150', lx: 0, ly: .5},
                  {name: 'Warm tint', ov: 'tint', amt: .18, lc: '255,140,40'}, {name: 'Cool tint', ov: 'tint', amt: .18, lc: '40,120,255'}, {name: 'Pink tint', ov: 'tint', amt: .18, lc: '255,90,170'},
                  {name: 'Green tint', ov: 'tint', amt: .15, lc: '60,220,120'}, {name: 'Purple tint', ov: 'tint', amt: .2, lc: '140,80,255'}, {name: 'Sepia tint', ov: 'tint', amt: .3, lc: '160,110,60'},
                  {name: 'Thin white frame', ov: 'frame', bg2: '#ffffff', fw: .015}, {name: 'Rounded white frame', ov: 'frame', bg2: '#ffffff', fw: .03, fr: .06},
                  {name: 'Rounded black frame', ov: 'frame', bg2: '#000000', fw: .03, fr: .06}, {name: 'Thick black frame', ov: 'frame', bg2: '#000000', fw: .08},
                  {name: 'Pillarbox 4:3', ov: 'pillar'}, {name: 'Top shade', ov: 'gradtop', amt: .85}, {name: 'Top & bottom shade', ov: 'fade2', amt: .8},
                  {name: 'Scan lines', ov: 'scan', amt: .6}, {name: 'Film grain', ov: 'grain', amt: .7}, {name: 'Heavy grain', ov: 'grain', amt: 1}]
                  .map(o => ({...o, label: o.name, text: ''}));
const XFADE_TRS = {
  'Basic & Fades': [['fade', 'Crossfade'], ['dissolve', 'Pixel Dissolve'], ['fadeblack', 'Dip to Black'], ['fadewhite', 'Dip to White'], ['fadegrays', 'Fade Grays'], ['distance', 'Color Distance']],
  'Wipes': [['wipeleft', 'Wipe Left'], ['wiperight', 'Wipe Right'], ['wipeup', 'Wipe Up'], ['wipedown', 'Wipe Down'],
            ['wipetl', 'Corner Wipe Top-Left'], ['wipetr', 'Corner Wipe Top-Right'], ['wipebl', 'Corner Wipe Bottom-Left'], ['wipebr', 'Corner Wipe Bottom-Right'],
            ['diagtl', 'Diagonal Top-Left'], ['diagtr', 'Diagonal Top-Right'], ['diagbl', 'Diagonal Bottom-Left'], ['diagbr', 'Diagonal Bottom-Right']],
  'Slides & Push': [['slideleft', 'Slide Left'], ['slideright', 'Slide Right'], ['slideup', 'Slide Up'], ['slidedown', 'Slide Down'],
                    ['smoothleft', 'Smooth Push Left'], ['smoothright', 'Smooth Push Right'], ['smoothup', 'Smooth Push Up'], ['smoothdown', 'Smooth Push Down'],
                    ['coverleft', 'Cover Left'], ['coverright', 'Cover Right'], ['coverup', 'Cover Up'], ['coverdown', 'Cover Down'],
                    ['revealleft', 'Reveal Left'], ['revealright', 'Reveal Right'], ['revealup', 'Reveal Up'], ['revealdown', 'Reveal Down']],
  'Circles & Radial': [['circleopen', 'Circle Open'], ['circleclose', 'Circle Close'], ['circlecrop', 'Circle Crop'], ['radial', 'Clock Radial']],
  'Blinds & Curtains': [['vertopen', 'Vertical Doors Open'], ['vertclose', 'Vertical Doors Close'], ['horzopen', 'Horizontal Blinds Open'], ['horzclose', 'Horizontal Blinds Close'],
                        ['hlslice', 'Horizontal Slice Left'], ['hrslice', 'Horizontal Slice Right'], ['vuslice', 'Vertical Slice Up'], ['vdslice', 'Vertical Slice Down']],
  'Zoom & Squeeze': [['rectcrop', 'Rectangle Crop'], ['squeezeh', 'Squeeze Horizontal'], ['squeezev', 'Squeeze Vertical'], ['zoomin', 'Zoom In Cut']],
  'Waves & Ripples': [['hlwind', 'Wind Sweep Left'], ['hrwind', 'Wind Sweep Right'], ['vuwind', 'Wind Sweep Up'], ['vdwind', 'Wind Sweep Down']],
  'Glitch & Digital': [['pixelize', 'Pixelize Morph'], ['hblur', 'Horizontal Blur Fade']],
};
let TRS = XFADE_TRS, TR_NAMES = {}, TR_META = {};
function setTransitions(list) {
  TR_META = {};
  if (Array.isArray(list) && list.length) {
    const grouped = {};
    for (const it of list) {
      TR_META[it.id] = it;
      (grouped[it.cat] = grouped[it.cat] || []).push([it.id, it.name]);
    }
    TRS = grouped;
  } else {
    TRS = XFADE_TRS;
  }
  TR_NAMES = Object.fromEntries(Object.values(TRS).flat());
}
setTransitions([]);
const LAYOUTS = [
  ['2 side by side', [[0, 0, .5, 1], [.5, 0, .5, 1]]], ['2 stacked', [[0, 0, 1, .5], [0, .5, 1, .5]]],
  ['3 columns', [[0, 0, 1 / 3, 1], [1 / 3, 0, 1 / 3, 1], [2 / 3, 0, 1 / 3, 1]]], ['3 rows', [[0, 0, 1, 1 / 3], [0, 1 / 3, 1, 1 / 3], [0, 2 / 3, 1, 1 / 3]]],
  ['1 big + 2', [[0, 0, .5, 1], [.5, 0, .5, .5], [.5, .5, .5, .5]]], ['2 + 1 big', [[0, 0, .5, .5], [0, .5, .5, .5], [.5, 0, .5, 1]]],
  ['1 top + 2', [[0, 0, 1, .5], [0, .5, .5, .5], [.5, .5, .5, .5]]], ['2 + 1 bottom', [[0, 0, .5, .5], [.5, 0, .5, .5], [0, .5, 1, .5]]],
  ['4 grid', [[0, 0, .5, .5], [.5, 0, .5, .5], [0, .5, .5, .5], [.5, .5, .5, .5]]],
  ['1 big + 3', [[0, 0, 2 / 3, 1], [2 / 3, 0, 1 / 3, 1 / 3], [2 / 3, 1 / 3, 1 / 3, 1 / 3], [2 / 3, 2 / 3, 1 / 3, 1 / 3]]],
  ['1 top + 3', [[0, 0, 1, .5], [0, .5, 1 / 3, .5], [1 / 3, .5, 1 / 3, .5], [2 / 3, .5, 1 / 3, .5]]],
  ['4 columns', [0, 1, 2, 3].map(i => [i / 4, 0, 1 / 4, 1])],
  ['6 grid', [0, 1, 2, 3, 4, 5].map(i => [(i % 3) / 3, (i / 3 | 0) / 2, 1 / 3, 1 / 2])],
  ['9 grid', [...Array(9).keys()].map(i => [(i % 3) / 3, (i / 3 | 0) / 3, 1 / 3, 1 / 3])],
  ['Picture in picture', [[0, 0, 1, 1], [.64, .62, .32, .32]]], ['Two corners', [[0, 0, 1, 1], [.04, .06, .3, .3], [.66, .64, .3, .3]]],
  ['Big left + small right', [[0, 0, .7, 1], [.7, 0, .3, 1]]], ['Small left + big right', [[0, 0, .3, 1], [.3, 0, .7, 1]]],
  ['Big top + strip', [[0, 0, 1, .7], [0, .7, 1, .3]]], ['Strip + big bottom', [[0, 0, 1, .3], [0, .3, 1, .7]]],
  ['2 top + 3 bottom', [[0, 0, .5, .5], [.5, 0, .5, .5], [0, .5, 1 / 3, .5], [1 / 3, .5, 1 / 3, .5], [2 / 3, .5, 1 / 3, .5]]],
  ['3 top + 2 bottom', [[0, 0, 1 / 3, .5], [1 / 3, 0, 1 / 3, .5], [2 / 3, 0, 1 / 3, .5], [0, .5, .5, .5], [.5, .5, .5, .5]]],
  ['4 rows', [0, 1, 2, 3].map(i => [0, i / 4, 1, 1 / 4])], ['8 grid', [...Array(8).keys()].map(i => [(i % 4) / 4, (i / 4 | 0) / 2, 1 / 4, 1 / 2])],
  ['12 grid', [...Array(12).keys()].map(i => [(i % 4) / 4, (i / 4 | 0) / 3, 1 / 4, 1 / 3])], ['16 grid', [...Array(16).keys()].map(i => [(i % 4) / 4, (i / 4 | 0) / 4, 1 / 4, 1 / 4])],
  ['Side panel', [[0, 0, .75, 1], [.75, 0, .25, .5], [.75, .5, .25, .5]]], ['Film strip', [[0, .25, 1, .75], [0, 0, .25, .25], [.25, 0, .25, .25], [.5, 0, .25, .25], [.75, 0, .25, .25]]],
  ['Centre + 4 corners', [[.25, .25, .5, .5], [0, 0, .25, .25], [.75, 0, .25, .25], [0, .75, .25, .25], [.75, .75, .25, .25]]],
  ['PiP top right', [[0, 0, 1, 1], [.64, .06, .32, .32]]], ['PiP top left', [[0, 0, 1, 1], [.04, .06, .32, .32]]], ['PiP bottom left', [[0, 0, 1, 1], [.04, .62, .32, .32]]],
  ['Big PiP', [[0, 0, 1, 1], [.5, .5, .46, .44]]], ['Three corners', [[0, 0, 1, 1], [.04, .06, .28, .28], [.68, .06, .28, .28], [.68, .66, .28, .28]]],
];
// colour matrix (brightness + warm/cool) as an SVG filter, so the preview multiplies exactly like the export
function colourFilter(bri, temp) {
  if (bri === 1 && !temp) return '';
  const r = bri * (1 + .3 * temp), g = bri * (1 + .05 * temp), b = bri * (1 - .3 * temp), id = 'cm' + [r, g, b].map(v => Math.round(v * 1000)).join('_');
  if (!document.getElementById(id)) {
    $('#fxdefs').insertAdjacentHTML('beforeend', `<filter id="${id}" color-interpolation-filters="sRGB"><feColorMatrix type="matrix" values="${r} 0 0 0 0  0 ${g} 0 0 0  0 0 ${b} 0 0  0 0 0 1 0"/></filter>`);
  }
  return `url(#${id})`;
}
const cssFilter = (c, k, H) => `contrast(${c.con}) saturate(${c.sat}) ${colourFilter(c.bri, c.temp)} ${c.blur ? `blur(${(c.blur * H / 1080 * k).toFixed(2)}px)` : ''}`;
// effect thumbnails use this photo: "Woman Flower" by Candace McDaniel, StockSnap, CC0 (no licence needed)
const SAMPLE = '/sample.jpg';
const samplePic = () => SAMPLE;

// what each tab shows: categories -> items {name, thumb(el), add(ti, at, clipId), click?}
const isUsed = m => tracks.some(t => t.clips.some(c => c.path === m.path));
// add-on packs: folders the user downloads into Documents\Video Editor\Packs (see "How to add packs.txt" there)
let packs = {files: {}, titles: {}, looks: {}};
async function loadPacks(tell) {
  packs = await post('/packs');
  renderLib();
  if (tell) { const n = Object.values(packs.files).flatMap(Object.values).flat().length + Object.values(packs.titles).flat().length + Object.values(packs.looks).flat().length;
              say(n ? n + ' add-on items loaded.' : 'No add-on packs found. File → Open add-on packs folder shows where they go.'); }
}
const withPacks = (cats, extra) => { for (const [k, v] of Object.entries(extra)) cats[k] = [...(cats[k] || []), ...v]; return cats; };
const packFiles = (tab, overlay) => Object.fromEntries(Object.entries(packs.files[tab] || {}).map(([k, v]) => [k, v.map(f => packItem(f, overlay))]));
function packItem(f, overlay) {
  if (f.kind === 'lut') return {name: f.name, key: f.path, thumb: th => { th.innerHTML = icon('effects', 'big'); th.style.background = 'linear-gradient(135deg,#7c3aed,#1fb98a)'; },
    add: (ti, at, cid) => applyLut(f.path, f.name, cid), hint: 'A colour grade (3D LUT). Double-click to use it on the selected clip. You see it in the export.'};
  return {name: f.name, key: f.path, thumb: th => {
    if (f.kind === 'image') { const im = new Image(); im.loading = 'lazy'; im.src = url(f.path); im.style.objectFit = overlay ? 'contain' : 'cover'; th.append(im); }
    else if (f.kind === 'video') { const v = document.createElement('video'); v.muted = true; v.preload = 'metadata'; v.src = url(f.path) + '#t=0.5';
                                   v.style.cssText = 'width:100%;height:100%;object-fit:cover'; th.append(v); }
    else th.innerHTML = icon('note', 'big');
    if (overlay) th.style.background = `url(${samplePic()}) center/cover`;
  }, click: () => f.kind === 'audio' ? previewSound(f.path) : packMedia(f).then(showSource),
     add: async (ti, at) => { const m = await packMedia(f); overlay ? addOnTop(m, ti, at) : addClip(m, ti, at ?? T); },
     hint: (f.kind === 'audio' ? 'Click to listen. ' : '') + 'Double-click or drag onto the timeline to add.'};
}
async function packMedia(f) {
  let m = media.find(x => x.path === f.path);
  if (!m) { m = {path: f.path, type: f.kind, audio: f.kind !== 'image', name: f.name, dur: 0, thumb: '', ok: null}; media.push(m); }
  if (!m.ok) await new Promise(res => loadInfo(m, res));
  return m;
}
function addOnTop(m, ti, at) {  // stickers and overlays go above everything, at the red line
  at = at ?? T;
  if (tracks[ti] && accepts(tracks[ti], m.type) && !tracks[ti].locked && !overlaps(tracks[ti], at, m.dur)) return addClip(m, ti, at);
  let i = tracks.findIndex(t => t.kind === 'video' && !t.locked && !overlaps(t, at, m.dur));
  if (i < 0 || tracks.slice(0, i).some(t => t.kind === 'video' && overlaps(t, at, m.dur))) i = -1;
  addClip(m, i, at);
}
const LIB = {
  media: {label: 'Media', icon: 'media', cats: () => withPacks({
    'Project media': media.filter(m => m.type !== 'audio').map(mediaItem),
    'Sample colours': COLOURS.map(drawnItem), 'Gradients': GRADIENTS.map(drawnItem)}, packFiles('Media'))},
  audio: {label: 'Audio', icon: 'audio', cats: () => withPacks({
    'My music': media.filter(m => m.type === 'audio' && !m.sfx).map(mediaItem),
    'Sound effects': info.sfx.map(n => ({name: n, thumb: th => th.innerHTML = icon('note', 'big'), click: () => playSfx(n),
                                         add: (ti, at) => addSfx(n, ti, at), hint: 'Click to listen. Double-click or drag to add.'}))}, packFiles('Audio'))},
  titles: {label: 'Titles', icon: 'text', cats: () => withPacks(Object.fromEntries(Object.entries(TITLES).map(([k, v]) => [k, v.map(p => drawnItem(p, 'titles'))])),
    Object.fromEntries(Object.entries(packs.titles).map(([k, v]) => [k, v.map(p => drawnItem(p, 'titles'))])))},
  transition: {label: 'Transition', icon: 'transition', cats: () => Object.fromEntries(Object.entries(TRS).map(([k, v]) => [k, v.map(([id, name]) => ({
    name, thumb: th => trThumb(th, id), add: (ti, at, cid, onClip) => applyTransition(id, onClip ? cid : ti == null ? sel : null, at, ti), hint: 'Double-click or drag onto the Transitions row at the bottom (or onto a clip).' }))]))},
  effects: {label: 'Effects', icon: 'effects', cats: () => withPacks({
    ...Object.fromEntries(Object.entries(LOOKS).map(([k, v]) => [k, v.map(([name, look]) => lookItem(name, look))])),
    'Overlays': OVERLAYS.map(o => ({...drawnItem(o, 'effects'), thumb: th => { th.style.background = `url(${samplePic()}) center/cover`; const im = new Image(); im.src = thumbURL({...DRAWN, ...o}); th.append(im); }}))},
    {...Object.fromEntries(Object.entries(packs.looks).map(([k, v]) => [k, v.map(({name, ...look}) => lookItem(name, look))])), ...packFiles('Effects', true)})},
  elements: {label: 'Elements', icon: 'elements', cats: () => withPacks(Object.fromEntries(Object.entries({...ELEMENTS, ...glyphCats()}).map(([k, v]) => [k, v.map(p => drawnItem(p, 'elements'))])), packFiles('Elements', true))},
  split: {label: 'Split Screen', icon: 'split', cats: () => ({'Layouts': LAYOUTS.map(([name, cells]) => ({
    name, thumb: th => { const s = document.createElement('div'); s.className = 'split'; cells.forEach(([x, y, w, h], i) => s.insertAdjacentHTML('beforeend',
      `<i style="left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%">${i + 1}</i>`)); th.append(s); },
    add: (ti, at, cid, onClip) => { const g = onClip && findClip(cid)?.c; if (g?.type === 'grid') setGrid(g, name); else addGrid(name, ti, at); },
    hint: 'Double-click to add it at the red line, or drag it onto the timeline. Drop it on a split block to change that block\'s layout.'}))})},
  edit: {label: 'Edit', icon: 'edit'},
};
function lookItem(name, look) {
  return {name, thumb: th => { const im = new Image(); im.src = samplePic(); im.style.filter = cssFilter({...D, ...look}, 192 / 1920, 1080); th.append(im); },
    add: (ti, at, cid, onClip) => onClip && isMedia(findClip(cid)?.c || {}) ? applyLook(name, look, cid) : addFx(name, look, ti, at),
    hint: 'Double-click to add it at the red line on the Effects row (it changes everything under it). Drag it onto one clip to change only that clip.'};
}
function addFx(name, look, ti, at) {  // an effect block on its own row: it colours every row below it while it plays
  const locked = tracks.some(x => x.kind === 'video' && x.role === 'effects') && !tracks.some(x => x.kind === 'video' && x.role === 'effects' && !x.locked);
  if (locked) return say('The Effects layer is locked. Click its lock to unlock it.');
  at = at ?? T; snapshot();
  const t = roleLane('effects', ti, at, 5);
  const c = {...D, bri: 1, con: 1, sat: 1, temp: 0, blur: 0, ...look, id: nid++, type: 'fx', name, start: at, in: 0, out: 5, max: null};
  t.clips.push(c); sel = c.id; renderTL(); showTrack(t); seekTo(at);
  say('"' + name + '" added on the Effects row. Drag its ends to make it longer or shorter; it changes every row under it.');
}
function addGrid(name, ti, at) {  // a split screen block: while it plays, the videos on the plain video rows fill its boxes
  const locked = tracks.some(x => x.kind === 'video' && x.role === 'splits') && !tracks.some(x => x.kind === 'video' && x.role === 'splits' && !x.locked);
  if (locked) return say('The Split screen layer is locked. Click its lock to unlock it.');
  at = at ?? T; snapshot();
  const t = roleLane('splits', ti, at, 5);
  const c = {...D, id: nid++, type: 'grid', name, layout: name, cells: [], start: at, in: 0, out: 5, max: null};
  t.clips.push(c); sel = c.id; renderTL(); showTrack(t); seekTo(at);
  say(`"${name}" added on the Split screen row. Drag its ends to set how long it stays; drag inside a box on the screen to pick the part you keep.`);
}
function setGrid(g, name) { if (lockedClip(findClip(g.id))) return; snapshot(); Object.assign(g, {layout: name, name, cells: [], map: []}); renderTL(); propsFor = undefined; renderProps(); say(`Split changed to "${name}".`); }
function swapBoxes(g, a, b) {  // the videos in boxes a and b trade places, each keeping its framing
  const m = g.map = layoutCells(g.layout).map((_, k) => g.map?.[k] ?? k), cs = g.cells = [...g.cells];
  const ka = m.indexOf(a), kb = m.indexOf(b); m[ka] = b; m[kb] = a; [cs[a], cs[b]] = [cs[b], cs[a]];
  say(`Boxes ${a + 1} and ${b + 1} swapped.`);
}
function boxAt(g, q) {  // the box under a point of the frame; the last one wins where boxes overlap (picture in picture)
  const {w: W, h: H} = canvasSize();
  return layoutCells(g.layout).findLastIndex(([x, y, w, h]) => q.x >= x * W && q.x < (x + w) * W && q.y >= y * H && q.y < (y + h) * H);
}
function showSwap(g, i) {
  let el = $('#swaphint');
  if (!el) { el = document.createElement('div'); el.id = 'swaphint'; $('#screen').append(el); }
  if (!g) return el.style.display = 'none';
  const [x, y, w, h] = layoutCells(g.layout)[i], sr = stage.getBoundingClientRect(), pr = $('#screen').getBoundingClientRect();
  Object.assign(el.style, {display: 'flex', left: sr.left - pr.left + x * sr.width + 'px', top: sr.top - pr.top + y * sr.height + 'px',
                           width: w * sr.width + 'px', height: h * sr.height + 'px'});
  el.textContent = 'Swap with box ' + (i + 1);
}
const layoutCells = name => (LAYOUTS.find(l => l[0] === name) || LAYOUTS[0])[1];
function gridFor(c, t = findClip(c.id)?.t, at = T) {  // how a video looks inside the split screen playing at that time, or null
  if (!isMedia(c) || !t || t.role || t.kind !== 'video') return null;
  const g = tracks.filter(x => x.role === 'splits' && !x.hidden).flatMap(x => x.clips).find(b => at >= b.start && at < end(b));  // the top one wins
  if (!g) return null;
  // box 1 gets the lowest video row, box 2 the next one up, and so on
  const on = tracks.filter(x => x.kind === 'video' && !x.role && !x.hidden).reverse().map(x => x.clips.find(o => isMedia(o) && at >= o.start && at < end(o))).filter(Boolean);
  const k = on.findIndex(o => o.id === c.id), cells = layoutCells(g.layout);
  if (k < 0 || k >= cells.length) return null;
  const i = g.map?.[k] ?? k;  // boxes the user swapped
  const [x, y, w, h] = cells[i], p = g.cells[i] || {}, {w: W, h: H} = canvasSize(), cw = w * W, ch = h * H, turned = c.rot % 180;
  const as = (turned ? (c.h || H) / (c.w || W) : (c.w || W) / (c.h || H)), a = cw / ch, z = p.z || 1;
  const fw = (as > a ? a / as : 1) / z, fh = (as > a ? 1 : as / a) / z;  // the part of the picture the box shows
  const px = p.px ?? .5, py = p.py ?? .5, L = (1 - fw) * px, R = (1 - fw) * (1 - px), U = (1 - fh) * py, B = (1 - fh) * (1 - py);
  const [cl, cr, ct, cb] = {0: [L, R, U, B], 90: [U, B, R, L], 180: [R, L, B, U], 270: [B, U, L, R]}[c.rot || 0];  // crop comes before the turn
  return {...c, cl, cr, ct, cb, sy: 1, ang: 0, scale: Math.max(cw / W, ch / H), x: (x * W + cw / 2 - W / 2) / W, y: (y * H + ch / 2 - H / 2) / H,
          _g: {g, i, cw, ch, fw, fh}};
}
function gridPieces(c, t) {  // export: cut a video where a split screen starts or ends, so each piece gets its own box
  if (!isMedia(c) || t.role || t.kind !== 'video') return [c];
  const e = end(c), sp = c.speed || 1, out = [];
  const edges = tracks.flatMap(x => x.role === 'splits' ? x.clips : x.kind === 'video' && !x.role ? x.clips.filter(isMedia) : []).flatMap(o => [o.start, end(o)]);
  const pts = [c.start, ...[...new Set(edges)].filter(v => v > c.start + 1e-3 && v < e - 1e-3).sort((a, b) => a - b), e];
  for (let j = 0; j + 1 < pts.length; j++) {
    const a = pts[j], b = pts[j + 1], {_g, ...v} = gridFor(c, t, (a + b) / 2) || c, key = _g ? [v.cl, v.cr, v.ct, v.cb, v.scale, v.x, v.y].join() : '', last = out[out.length - 1];
    if (last && last._key === key) { last.out = c.in + (b - c.start) * sp; continue; }
    out.push({...v, _key: key, start: a, in: c.in + (a - c.start) * sp, out: c.in + (b - c.start) * sp, fin: j ? 0 : c.fin, fout: 0, tr: j ? '' : c.tr});
  }
  out[out.length - 1].fout = c.fout;
  return out.map(({_key, ...p}) => p);
}
function mediaItem(m) {
  return {name: m.name, media: m, key: m.path, thumb: th => {
    if (m.thumb) { const im = new Image(); im.src = m.thumb; th.append(im); }
    else th.innerHTML = m.type === 'audio' && m.ok ? icon('note', 'big') : m.ok === false ? '<span class="hint" style="padding:6px;text-align:center">Can’t play this format.<br>Convert to MP4.</span>' : '<div style="display:flex;align-items:center;gap:6px"><div class="spin"></div><span class="hint">Loading…</span></div>';
    if (m.ok && m.type !== 'image') th.insertAdjacentHTML('beforeend', '<span class="badge">' + fmt(m.dur) + '</span>');
    if (isUsed(m)) th.insertAdjacentHTML('beforeend', '<span class="used">' + icon('check') + '</span>');
  }, click: () => showSource(m), add: (ti, at) => addClip(m, ti, at), remove: () => { media.splice(media.indexOf(m), 1); renderLib(); }};
}
function drawnItem(p, role) {
  return {name: p.name, thumb: th => {
    if (p.sticker) { const sp = document.createElement('span'); sp.className = 'big'; sp.textContent = p.text; sp.style.fontFamily = `"${p.font}"`; sp.style.color = p.color || '#fff'; th.append(sp); return; }
    if (p.bg && !p.text) { th.style.background = p.gb ? `linear-gradient(${(p.ga || 0) + 90}deg, ${p.bg}, ${p.gb})` : p.bg; return; }
    th.style.background = 'linear-gradient(135deg,#2b3446,#151a22)';
    const im = new Image(); im.src = thumbURL({...DRAWN, ...p}); th.append(im);
  }, add: (ti, at) => addDrawn(p, ti, at, role)};
}
function renderTabs() {
  const box = $('#libtabs'); box.innerHTML = '';
  for (const [k, t] of Object.entries(LIB)) {
    const b = document.createElement('button'); b.className = 'tab' + (k === tab ? ' on' : ''); b.innerHTML = icon(t.icon) + t.label;
    b.onclick = () => showTab(k); box.append(b);
  }
  box.insertAdjacentHTML('beforeend', '<button class="primary exp" onclick="openExport()" title="Ctrl+E">EXPORT</button>');
}
function showTab(k) {
  if (k === 'props') k = 'edit';
  if (tab !== k) { tab = k; cat = null; query = ''; }
  renderTabs(); renderLib();
}
function renderLib() {
  const editing_ = tab === 'edit';
  $('#grid').style.display = editing_ ? 'none' : ''; $('#editPane').style.display = editing_ ? 'block' : 'none';
  $('#libbar').style.display = editing_ ? 'none' : '';
  const catsBox = $('#cats'); catsBox.innerHTML = '';
  if (editing_) { catsBox.innerHTML = '<div class="hint" style="padding:8px 12px">Clip settings</div>'; renderProps(); return; }
  const all = LIB[tab].cats(), names = Object.keys(all);
  if (!names.includes(cat)) cat = names[0];
  for (const n of names) {
    const b = document.createElement('button'); b.className = n === cat ? 'on' : '';
    b.innerHTML = '<b style="font-weight:inherit"></b><span>' + all[n].length + '</span>'; b.firstChild.textContent = n;
    b.onclick = () => { cat = n; pages.main = 0; renderLib(); }; catsBox.append(b);
  }
  const bar = $('#libbar'); bar.innerHTML = '';
  if (tab === 'media' || tab === 'audio') {
    bar.insertAdjacentHTML('beforeend', '<button class="primary" onclick="importFiles()">＋ Import</button><button onclick="importFiles(true)">Import a folder</button>');
  }
  bar.insertAdjacentHTML('beforeend', `<div class="search">${icon('search')}<input type="text" id="q" placeholder="Search" spellcheck="false"></div>`);
  if (tab !== 'split') bar.insertAdjacentHTML('beforeend', '<button onclick="post(\'/open_packs\')" title="Download add-on packs and put them in this folder, then File → Reload add-on packs">Get more (packs)</button>');
  if (tab !== 'split') {
    const per = document.createElement('select'); per.title = 'How many to show on one page';
    for (const n of [25, 50, 75, 100, 150, 200]) per.add(new Option(n + ' per page', n, false, n === cfg.per));
    per.onchange = () => { cfg.per = +per.value; pages.main = pages.fav = 0; saveCfg(); renderLib(); }; bar.append(per);
  }
  for (const [cn, items] of Object.entries(all)) for (const it of items) it.key ??= tab + '|' + cn + '|' + it.name;
  const favs = Object.values(all).flat().filter(it => cfg.favs.includes(it.key));
  const q = $('#q'); q.value = query; q.oninput = () => { query = q.value; pages.main = pages.fav = 0; renderGrid(query ? Object.values(all).flat() : all[cat], favs); };
  renderGrid(query ? Object.values(all).flat() : all[cat], favs);
}
function renderGrid(items, favs = []) {
  const grid = $('#grid'); grid.innerHTML = '';
  const ql = query.toLowerCase(), match = it => it.name.toLowerCase().includes(ql);
  const list = [...new Set(items)].filter(match), fl = [...new Set(favs.filter(match))];
  if (fl.length) {  // favourites on top, the same page style, and can be folded away
    section(grid, `${cfg.favOpen ? '▾' : '▸'} ★ Favourites (${fl.length})`, () => { cfg.favOpen = !cfg.favOpen; saveCfg(); renderGrid(items, favs); });
    if (cfg.favOpen) pageOf(grid, fl, 'fav', () => renderGrid(items, favs));
    section(grid, 'Browse');
  }
  if (!list.length) {
    const msg = query ? 'Nothing matches “' + query + '”.' : tab === 'media' ? 'Import videos and pictures with ＋ Import above,<br>or drag files here from Windows.' :
      tab === 'audio' ? 'Import music with ＋ Import above.<br>Sound effects are in the list on the left.' : 'Nothing here.';
    grid.insertAdjacentHTML('beforeend', '<div class="empty-lib">' + msg + '</div>'); return;
  }
  pageOf(grid, list, 'main', () => renderGrid(items, favs));
}
function section(grid, title, toggle) {
  const h = document.createElement('div'); h.className = 'sh';
  const b = document.createElement('button'); b.textContent = title; if (toggle) b.onclick = toggle; else b.disabled = true;
  h.append(b, document.createElement('i')); grid.append(h);
}
const pages = {main: 0, fav: 0};
function pageOf(grid, list, which, redraw) {  // one page of items, then page numbers
  const per = cfg.per, n = Math.ceil(list.length / per);
  pages[which] = Math.min(pages[which], n - 1);
  const g = document.createElement('div'); g.className = 'g'; grid.append(g);
  list.slice(pages[which] * per, pages[which] * per + per).forEach(it => g.append(libItem(it, redraw)));
  if (n < 2) return;
  const pg = document.createElement('div'); pg.className = 'pager'; grid.append(pg);
  const go = i => { pages[which] = i; redraw(); if (which === 'fav') grid.scrollTop = 0; else [...grid.querySelectorAll('.g')].pop().scrollIntoView({block: 'start'}); };
  const btn = (t, i, on) => { const b = document.createElement('button'); b.textContent = t; if (on) b.className = 'on'; b.disabled = i < 0 || i >= n; b.onclick = () => go(i); pg.append(b); };
  btn('‹', pages[which] - 1);
  let last = -1;
  for (let i = 0; i < n; i++) {
    if (i && i < n - 1 && Math.abs(i - pages[which]) > 2) continue;
    if (i - last > 1) pg.insertAdjacentHTML('beforeend', '<span>…</span>');
    btn(String(i + 1), i, i === pages[which]); last = i;
  }
  btn('›', pages[which] + 1);
}
function libItem(it, redraw) {
  const d = document.createElement('div'); d.className = 'it'; d.draggable = !(it.media && !it.media.ok);
  const fav = cfg.favs.includes(it.key);
  d.innerHTML = '<div class="th"></div><div class="nm"></div>' + (it.remove ? '<button class="rm" title="Remove from this list">✕</button>' : '') +
    `<button class="fav${fav ? ' on' : ''}" title="${fav ? 'Remove from favourites' : 'Add to favourites'}">${fav ? '★' : '☆'}</button>`;
  it.thumb(d.querySelector('.th')); d.querySelector('.nm').textContent = it.name;
  d.title = it.media ? it.media.path : it.hint || 'Double-click or drag onto the timeline to add';
  d.onclick = () => it.click && it.click();
  d.ondblclick = () => it.add();
  d.querySelector('.fav').onclick = e => {
    e.stopPropagation();
    cfg.favs = fav ? cfg.favs.filter(k => k !== it.key) : [...cfg.favs, it.key]; saveCfg(); renderLib();
  };
  d.querySelector('.fav').ondblclick = e => e.stopPropagation();
  if (it.remove) d.querySelector('.rm').onclick = e => { e.stopPropagation(); it.remove(); };
  if (tab === 'transition') { d.onmouseenter = () => d.querySelector('.th')._play?.(true); d.onmouseleave = () => d.querySelector('.th')._play?.(false); }
  d.ondragstart = e => { dragItem = it; e.dataTransfer.setData('text/plain', 'lib'); };
  return d;
}
// the app's own settings (favourites, page size, edit windows), kept on this PC
let cfg = {favs: [], per: 50, favOpen: true, collapsed: {}, floats: {}, dock: [], etab: 'video'};
function saveCfg() { clearTimeout(saveCfg.h); saveCfg.h = setTimeout(() => post('/settings', {save: cfg}), 300); }
let dragItem = null;
function trThumb(th, id) {
  const box = document.createElement('div'); box.className = 'trth'; th.append(box);
  const meta = TR_META[id];
  if (meta && meta.file) {
    const im = document.createElement('img'); im.loading = 'lazy'; im.alt = '';
    im.src = '/tr_poster?id=' + encodeURIComponent(id);
    box.append(im);
    th._play = on => {
      const cur = box.querySelector('video');
      if (on) {
        if (cur) return;
        const v = document.createElement('video');
        v.muted = true; v.loop = true; v.playsInline = true; v.autoplay = true; v.preload = 'auto';
        v.src = '/tr_video?id=' + encodeURIComponent(id);
        box.append(v); v.play().catch(() => {});
      } else if (cur) {
        cur.pause(); cur.removeAttribute('src'); cur.load(); cur.remove();
      }
    };
    return;
  }
  box.classList.add('fallback'); box.innerHTML = '<div class="b"><i>B</i></div>';
  const b = box.firstChild, draw = p => { b.style.opacity = applyTrCSS(b, b.firstChild, id, p, th.clientWidth || 128, th.clientHeight || 72); };
  let raf = 0, t0 = 0;
  const loop = now => { t0 = t0 || now; draw(((now - t0) / 1400) % 1.25 > 1 ? 1 : ((now - t0) / 1400) % 1.25); raf = requestAnimationFrame(loop); };
  th._play = on => { cancelAnimationFrame(raf); t0 = 0; if (on) raf = requestAnimationFrame(loop); else draw(.5); };
  requestAnimationFrame(() => draw(.5));
}

// ---------- transitions (preview of ffmpeg xfade, OpenShot/Kdenlive lumas, and optical effects) ----------
const lumaCache = new Map();
function loadLumaMask(id) {
  const c = lumaCache.get(id);
  if (c !== undefined) return c;
  lumaCache.set(id, '');
  fetch('/tr_mask?id=' + encodeURIComponent(id)).then(r => r.ok ? r.blob() : null).then(b => {
    if (!b) return;
    const fr = new FileReader();
    fr.onload = () => lumaCache.set(id, fr.result);
    fr.readAsDataURL(b);
  }).catch(() => {});
  return '';
}
const hexRgb = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)].join(',');
function trCSS(tr, p, w, h) {
  const P = v => (v * 100).toFixed(2) + '%';
  const soft = dir => ({mask: `linear-gradient(${dir}, #000 ${P(p * 1.25 - .25)}, transparent ${P(p * 1.25)})`});
  const meta = TR_META[tr];
  if (meta) {
    if (meta.kind === 'luma') {
      const url = loadLumaMask(tr);
      return url ? {luma: url, p} : {op: p};
    }
    if (meta.kind === 'flash') {
      const col = hexRgb(meta.arg);
      return p < .5 ? {hide: true, stageCol: col} : {stageCol: col};
    }
    if (meta.kind === 'whip') {
      const [dirc, amt] = meta.arg.split(':');
      const bl = Math.round(+amt * (1 - Math.abs(p - .5) * 1.8) * 0.45);
      const axis = dirc === 'left' || dirc === 'right';
      const dist = axis ? w : h, sgn = dirc === 'left' || dirc === 'up' ? 1 : -1;
      return {tx: axis ? sgn * (1 - p) * dist : 0, ty: axis ? 0 : sgn * (1 - p) * dist, blur: bl};
    }
    if (meta.kind === 'spin') {
      const deg = +meta.arg * 180 / Math.PI;
      return {deg: -deg * (1 - p), op: p};
    }
    if (meta.kind === 'zoom') {
      const [mode, sc, bl] = meta.arg.split(':');
      const f = +sc, b = +bl * (1 - Math.abs(p - .5) * 2);
      if (mode === 'out') return {sc: 0.55 + 0.45 * p, blur: b, op: p};
      if (mode === 'pulse') return {sc: 1 + (f - 1) * Math.sin(Math.PI * p), blur: b, op: p};
      const ox = mode === 'tl' || mode === 'bl' ? '0%' : mode === 'tr' || mode === 'br' ? '100%' : '50%';
      const oy = mode === 'tl' || mode === 'tr' ? '0%' : mode === 'bl' || mode === 'br' ? '100%' : '50%';
      return {sc: f - (f - 1) * p, ox, oy, blur: b, op: p};
    }
    if (meta.kind === 'glitch') {
      const [sub, amt, xf] = meta.arg.split(':');
      const base = trCSS(xf, p, w, h);
      const j = (Math.sin(p * 47) * (+amt) * 0.4) * (1 - Math.abs(p - .5) * 1.8);
      return {...base, tx: (base.tx || 0) + (sub === 'v' ? 0 : j), ty: (base.ty || 0) + (sub === 'v' ? j : 0),
              glitch: Math.round(+amt * 0.15), op: base.op ?? 1};
    }
  }
  switch (tr) {
    case 'wipeleft': return {clip: `inset(0 0 0 ${P(1 - p)})`};
    case 'wiperight': return {clip: `inset(0 ${P(1 - p)} 0 0)`};
    case 'wipeup': return {clip: `inset(${P(1 - p)} 0 0 0)`};
    case 'wipedown': return {clip: `inset(0 0 ${P(1 - p)} 0)`};
    case 'slideleft': case 'coverleft': return {tx: (1 - p) * w};
    case 'slideright': case 'coverright': return {tx: -(1 - p) * w};
    case 'slideup': case 'coverup': return {ty: (1 - p) * h};
    case 'slidedown': case 'coverdown': return {ty: -(1 - p) * h};
    case 'revealleft': return {mask: `linear-gradient(to left, #000 ${P(p)}, transparent ${P(p)})`, tx: (1 - p) * w * 0.25};
    case 'revealright': return {mask: `linear-gradient(to right, #000 ${P(p)}, transparent ${P(p)})`, tx: -(1 - p) * w * 0.25};
    case 'revealup': return {mask: `linear-gradient(to top, #000 ${P(p)}, transparent ${P(p)})`, ty: (1 - p) * h * 0.25};
    case 'revealdown': return {mask: `linear-gradient(to bottom, #000 ${P(p)}, transparent ${P(p)})`, ty: -(1 - p) * h * 0.25};
    case 'circleopen': return {mask: `radial-gradient(circle farthest-corner, #000 ${P(p * 1.06 - .04)}, transparent ${P(p * 1.06 + .02)})`};
    case 'circleclose': return {mask: `radial-gradient(circle farthest-corner, transparent ${P((1 - p) * 1.06 - .04)}, #000 ${P((1 - p) * 1.06 + .02)})`};
    case 'circlecrop': return {mask: `radial-gradient(circle closest-side, #000 ${P(p * 1.45)}, transparent ${P(p * 1.45 + .04)})`};
    case 'rectcrop': return {clip: `inset(${P((1 - p) * .5)} ${P((1 - p) * .5)})`};
    case 'vertopen': case 'horzopen': return {mask: `linear-gradient(${tr === 'vertopen' ? 'to right' : 'to bottom'}, transparent ${P(.5 - p / 2 - .03)}, #000 ${P(.5 - p / 2 + .03)}, #000 ${P(.5 + p / 2 - .03)}, transparent ${P(.5 + p / 2 + .03)})`};
    case 'vertclose': case 'horzclose': return {mask: `linear-gradient(${tr === 'vertclose' ? 'to right' : 'to bottom'}, #000 ${P(p / 2 - .03)}, transparent ${P(p / 2 + .03)}, transparent ${P(1 - p / 2 - .03)}, #000 ${P(1 - p / 2 + .03)})`};
    case 'smoothleft': return soft('to left');
    case 'smoothright': return soft('to right');
    case 'smoothup': return soft('to top');
    case 'smoothdown': return soft('to bottom');
    case 'hlslice': return {mask: `repeating-linear-gradient(to bottom, #000 0, #000 ${P(p / 8)}, transparent ${P(p / 8)}, transparent 12.5%)`};
    case 'hrslice': return {mask: `repeating-linear-gradient(to top, #000 0, #000 ${P(p / 8)}, transparent ${P(p / 8)}, transparent 12.5%)`};
    case 'vuslice': return {mask: `repeating-linear-gradient(to right, #000 0, #000 ${P(p / 10)}, transparent ${P(p / 10)}, transparent 10%)`};
    case 'vdslice': return {mask: `repeating-linear-gradient(to left, #000 0, #000 ${P(p / 10)}, transparent ${P(p / 10)}, transparent 10%)`};
    case 'hlwind': return {mask: `repeating-linear-gradient(170deg, #000 0, #000 ${P(p * .18)}, transparent ${P(p * .18 + .02)}, transparent 18%)`, tx: (1 - p) * w * .08};
    case 'hrwind': return {mask: `repeating-linear-gradient(190deg, #000 0, #000 ${P(p * .18)}, transparent ${P(p * .18 + .02)}, transparent 18%)`, tx: -(1 - p) * w * .08};
    case 'vuwind': return {mask: `repeating-linear-gradient(80deg, #000 0, #000 ${P(p * .16)}, transparent ${P(p * .16 + .02)}, transparent 16%)`, ty: (1 - p) * h * .08};
    case 'vdwind': return {mask: `repeating-linear-gradient(260deg, #000 0, #000 ${P(p * .16)}, transparent ${P(p * .16 + .02)}, transparent 16%)`, ty: -(1 - p) * h * .08};
    case 'diagtl': return soft('to top left'); case 'diagtr': return soft('to top right');
    case 'diagbl': return soft('to bottom left'); case 'diagbr': return soft('to bottom right');
    case 'wipetl': return {clip: `polygon(${P(1 - p)} 0, 100% 0, 100% 100%, 0 100%, 0 ${P(1 - p)}, ${P(1 - p)} ${P(1 - p)})`};
    case 'wipetr': return {clip: `polygon(0 0, ${P(p)} 0, ${P(p)} ${P(1 - p)}, 100% ${P(1 - p)}, 100% 100%, 0 100%)`};
    case 'wipebl': return {clip: `polygon(0 0, 100% 0, 100% 100%, ${P(1 - p)} 100%, ${P(1 - p)} ${P(p)}, 0 ${P(p)})`};
    case 'wipebr': return {clip: `polygon(0 0, 100% 0, 100% ${P(p)}, ${P(p)} ${P(p)}, ${P(p)} 100%, 0 100%)`};
    case 'radial': { const a = p * 360; return {mask: `conic-gradient(transparent ${Math.max(0, 360 - a - 8)}deg, #000 ${Math.max(0, 360 - a)}deg)`}; }
    case 'squeezeh': return {sx: Math.max(.02, p), op: p};
    case 'squeezev': return {sy: Math.max(.02, p), op: p};
    case 'zoomin': return {sc: 0.4 + 0.6 * p, op: p};
    case 'hblur': return {blur: Math.round((1 - p) * 14), op: p};
    case 'pixelize': return {blur: Math.round(Math.sin(p * Math.PI) * 8), op: p, glitch: Math.round(Math.sin(p * Math.PI) * 4)};
    case 'fadegrays': return {gray: 1 - p, op: p};
    case 'distance': return {op: p, contrast: 1 + Math.sin(p * Math.PI) * 0.8};
    case 'dissolve': {
      const st = Math.floor(p * 12) / 12;
      return {op: p, mask: `repeating-conic-gradient(#000 0% ${P(st * .25 + .01)}, transparent ${P(st * .25 + .01)} 25%)`};
    }
    case 'fadeblack': case 'fadewhite': {
      const col = tr === 'fadeblack' ? '0,0,0' : '255,255,255';
      return p < .5 ? {hide: true, ov: `rgba(${col},${Math.min(1, p * 2)})`} : {ov: `rgba(${col},${clamp01((1 - p) * 2)})`};
    }
  }
  return {op: p};  // fade
}
function applyTrCSS(wr, el, tr, p, w, h) {
  const o = p >= 1 ? {} : trCSS(tr, p, w, h);
  wr.style.clipPath = o.clip || '';
  wr.style.maskImage = wr.style.webkitMaskImage = o.mask || '';
  wr.style.transformOrigin = o.ox ? `${o.ox} ${o.oy}` : '';
  const ts = [];
  if (o.tx || o.ty) ts.push(`translate(${o.tx || 0}px,${o.ty || 0}px)`);
  if (o.deg) ts.push(`rotate(${o.deg.toFixed(2)}deg)`);
  if (o.sc && o.sc !== 1) ts.push(`scale(${o.sc.toFixed(3)})`);
  if (o.sx != null || o.sy != null) ts.push(`scale(${(o.sx ?? 1).toFixed(3)},${(o.sy ?? 1).toFixed(3)})`);
  if (wr._rot) ts.push(wr._rot);
  wr.style.transform = ts.join(' ');
  const fs = [];
  if (o.luma) {
    const li = $('#lumaImg'), lm = $('#lumaMat');
    if (li && lm) {
      if (li.getAttribute('href') !== o.luma) li.setAttribute('href', o.luma);
      lm.setAttribute('values', `0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -10 0 0 0 ${(o.p * 11).toFixed(4)}`);
      fs.push('url(#lumaF)');
    }
  }
  if (o.blur) fs.push(`blur(${o.blur}px)`);
  if (o.gray) fs.push(`grayscale(${o.gray.toFixed(2)})`);
  if (o.contrast) fs.push(`contrast(${o.contrast.toFixed(2)})`);
  if (o.glitch) fs.push(`saturate(1.5) drop-shadow(${o.glitch}px 0 0 rgba(255,0,80,.7))`);
  const curF = !wr.style.filter || wr.style.filter === 'none' ? '' : wr.style.filter;
  if (fs.length) wr.style.filter = (curF ? curF + ' ' : '') + fs.join(' ');
  el.style.opacity = o.hide ? 0 : 1;
  let ov = wr.querySelector(':scope>.ov');
  if (o.ov && !ov) { ov = document.createElement('div'); ov.className = 'ov'; ov.style.position = 'absolute'; ov.style.inset = 0; wr.append(ov); }
  if (ov) ov.style.background = o.ov || 'none';
  return o.op ?? 1;
}
function findTrCut(b) {  // find a clip seam or edge inside transition block b
  const t0 = b.start, t1 = end(b), mid = (t0 + t1) / 2, vis = tracks.filter(t => t.kind === 'video' && (!t.role || t.role === 'titles' || t.role === 'elements') && !t.hidden);
  const cuts = [];
  for (const t of vis) for (const c of t.clips) {
    if (!visual(c)) continue;
    const nxt = t.clips.find(o => o !== c && visual(o) && Math.abs(o.start - end(c)) < 0.12);
    if (nxt) { const cut = (end(c) + nxt.start) / 2; if (cut > t0 + 0.04 && cut < t1 - 0.04) cuts.push(cut); }
  }
  if (cuts.length) return cuts.sort((a, b) => Math.abs(a - mid) - Math.abs(b - mid))[0];
  return null;
}
function applyTransition(tr, id = sel, at, ti) {
  const f = id != null ? findClip(id) : null;
  if (f && f.t.locked) return say('That layer is locked. Unlock it first.');
  if (f && f.c.type === 'tr') {
    snapshot(); f.c.tr = tr; f.c.name = TR_NAMES[tr] || tr;
    sel = f.c.id; renderTL(); propsFor = undefined; renderProps();
    return say('Transition changed to "' + f.c.name + '".');
  }
  if (f && f.c.type === 'audio') {
    snapshot(); f.c.fin = Math.max(f.c.fin, Math.min(1, len(f.c) / 2)); clampFades(f.c);
    sel = f.c.id; renderTL(); seekTo(f.c.start); propsFor = undefined; renderLib();
    return say('Fade in added to audio clip.');
  }
  const d = 1; let s;
  if (f && visual(f.c)) {
    const b = f.c, prev = f.t.clips.find(o => o !== b && visual(o) && Math.abs(end(o) - b.start) < 0.08);
    const nxt = f.t.clips.find(o => o !== b && visual(o) && Math.abs(o.start - end(b)) < 0.08);
    if (prev && (at == null || at - b.start <= end(b) - at)) s = Math.max(0, b.start - d / 2);
    else if (nxt) s = Math.max(0, end(b) - d / 2);
    else if (at != null && end(b) - at < at - b.start && len(b) > d) s = Math.max(0, end(b) - d);
    else s = b.start;
  } else {
    const ref = Math.max(0, at ?? (f ? f.c.start : T));
    let best = null, bd = 0.65;
    for (const t of tracks) {
      if (t.kind !== 'video' || t.hidden || t.role === 'splits' || t.role === 'effects' || t.role === 'transitions') continue;
      for (const c of t.clips) {
        if (!visual(c)) continue;
        for (const p of [c.start, end(c)]) { const dist = Math.abs(p - ref); if (dist < bd) { bd = dist; best = p; } }
      }
    }
    if (best != null) {
      const isCut = tracks.some(t => t.kind === 'video' && !t.hidden && t.clips.some(a => Math.abs(end(a) - best) < 0.12) && t.clips.some(b => Math.abs(b.start - best) < 0.12));
      const isEnd = !isCut && tracks.some(t => t.kind === 'video' && !t.hidden && t.clips.some(a => Math.abs(end(a) - best) < 0.06));
      s = Math.max(0, isCut ? best - d / 2 : isEnd ? best - d : best);
    } else {
      s = ref;
    }
  }
  const existingTrTracks = tracks.filter(x => x.kind === 'video' && x.role === 'transitions');
  if (existingTrTracks.length && existingTrTracks.every(x => x.locked)) {
    return say('The Transitions layer is locked. Click its lock to unlock it.');
  }
  snapshot();
  const freeTr = tracks[ti] && tracks[ti].role === 'transitions' && !tracks[ti].locked
    ? tracks[ti] : existingTrTracks.find(x => !x.locked);
  const trk = freeTr || roleLane('transitions', ti, s, d);
  const pos = placeAt(trk, s, d);
  const c = {...D, id: nid++, type: 'tr', tr, name: TR_NAMES[tr] || tr, start: pos, in: 0, out: d, max: null};
  trk.clips.push(c); sel = c.id; renderTL(); showTrack(trk); seekTo(pos);
  say(`"${c.name}" added on the Transitions row at the bottom. Drag it or its ends to move or resize it.`);
}
function applyLook(name, look, id = sel) {
  const f = findClip(id);
  if (!f || !isMedia(f.c)) return say('Click a video or picture on the timeline first, then double-click a look (or drag it onto the clip).');
  if (f.t.locked) return say('That layer is locked. Unlock it first.');
  snapshot();
  Object.assign(f.c, {bri: 1, con: 1, sat: 1, temp: 0, blur: 0}, look);
  sel = f.c.id; renderTL(); propsFor = undefined; if (tab === 'edit') renderProps(); say('"' + name + '" applied. Fine-tune it in Edit → Colour.');
}
function applyLut(path, name, id = sel) {
  const f = findClip(id);
  if (!f || !isMedia(f.c)) return say('Click a video or picture on the timeline first, then double-click a colour grade.');
  if (f.t.locked) return say('That layer is locked. Unlock it first.');
  snapshot(); f.c.lut = path; f.c.lutName = name; sel = f.c.id; renderTL(); propsFor = undefined; renderProps();
  say('Colour grade "' + name + '" set. It shows in the exported video (not in this preview).');
}
// ---------- media and sounds ----------
let impPending = 0, impSeq = 0, impDropTimer = 0, dragHide = 0;
const hasDropFiles = e => !dragItem && [...(e.dataTransfer?.types || [])].includes('Files');
function updateImportLoad() {
  const loading = media.filter(m => m.ok === null).length;
  const el = $('#impLoad');
  if (!impPending && !loading) { el.style.display = 'none'; return; }
  el.style.display = 'flex';
  $('#impLoadTxt').textContent = impPending
    ? (typeof impPending === 'number' && impPending > 0 ? `Importing ${impPending} dropped file(s)…` : 'Importing dropped files…')
    : `Loading ${loading} media file(s)…`;
}
document.addEventListener('dragover', e => {
  if (!hasDropFiles(e)) return;
  e.preventDefault();
  clearTimeout(dragHide);
  $('#dropHint').style.display = 'flex';
});
document.addEventListener('dragleave', e => {
  if (!e.relatedTarget) dragHide = setTimeout(() => $('#dropHint').style.display = 'none', 80);
});
document.addEventListener('drop', e => {
  clearTimeout(dragHide);
  $('#dropHint').style.display = 'none';
  if (!hasDropFiles(e)) return;
  e.preventDefault();
  impPending = e.dataTransfer?.files?.length || true;
  clearTimeout(impDropTimer);
  impDropTimer = setTimeout(() => { impPending = 0; updateImportLoad(); }, 15000);
  updateImportLoad();
});
async function importFiles(folder) {
  const isDrop = folder === 'drop', seq = isDrop ? ++impSeq : impSeq;
  if (isDrop) {
    clearTimeout(impDropTimer);
    if (!impPending) { impPending = true; updateImportLoad(); }
  }
  let got = [];
  try {
    got = await post('/pick', isDrop ? {dropped: true} : {folder: !!folder});
    for (const f of got) {
      if (media.some(m => m.path === f.path)) continue;
      const m = {path: f.path, type: f.kind, audio: f.audio, fps: f.fps || 0, name: f.path.split(/[\\/]/).pop(), dur: 0, thumb: '', ok: null};
      media.push(m); loadInfo(m);
    }
    if (got.length) {
      if (tab !== 'media' && tab !== 'audio') showTab(got.every(f => f.kind === 'audio') ? 'audio' : 'media');
      say(got.length + ' file(s) imported.');
    } else if (isDrop) {
      say('No supported video, image or audio files dropped.');
    }
  } finally {
    if (isDrop && seq === impSeq) impPending = 0;
    updateImportLoad();
    renderLib();
  }
}
async function sfxPath(n) {
  if (!sfxPaths[n]) { const r = await post('/sfx', {name: n}); if (r.error) { say(r.error); return null; } sfxPaths[n] = r.path; }
  return sfxPaths[n];
}
let sfxAudio = null;
function previewSound(p) { if (sfxAudio) sfxAudio.pause(); sfxAudio = new Audio(url(p)); sfxAudio.play(); }
async function playSfx(n) { const p = await sfxPath(n); if (p) previewSound(p); }
async function addSfx(n, ti, at) {
  const p = await sfxPath(n); if (!p) return;
  let m = media.find(x => x.path === p);
  if (!m) { m = {path: p, type: 'audio', audio: true, name: n + '.wav', dur: 0, thumb: '', ok: null, sfx: true}; media.push(m); }
  if (!m.ok) await new Promise(res => { loadInfo(m, res); });
  addClip(m, ti, at ?? T);
}
function thumbFrom(src, w, h) {
  const c = document.createElement('canvas'); c.width = 192; c.height = 108;
  const s = Math.min(192 / w, 108 / h); c.getContext('2d').drawImage(src, (192 - w * s) / 2, (108 - h * s) / 2, w * s, h * s);
  return c.toDataURL('image/jpeg');
}
function loadInfo(m, done) {
  const fin = () => { updateImportLoad(); renderLib(); renderTL(); done && done(); };
  if (m.type === 'image') {
    const im = new Image();
    im.onload = () => { m.ok = true; m.dur = 5; m.w = im.naturalWidth; m.h = im.naturalHeight; m.thumb = thumbFrom(im, m.w, m.h); fin(); };
    im.onerror = () => { m.ok = false; fin(); };
    im.src = url(m.path); return;
  }
  const v = document.createElement(m.type === 'audio' ? 'audio' : 'video');
  v.muted = true; v.preload = 'metadata'; v.src = url(m.path);
  v.onloadedmetadata = () => {
    m.dur = v.duration; m.ok = true; m.w = v.videoWidth; m.h = v.videoHeight;
    if (m.type === 'video') v.currentTime = Math.min(1, v.duration / 2); else { v.removeAttribute('src'); fin(); }
  };
  v.onseeked = () => {
    if (v.videoWidth) m.thumb = thumbFrom(v, v.videoWidth, v.videoHeight);
    v.onerror = null; v.removeAttribute('src'); v.load(); fin();
  };
  v.onerror = () => { m.ok = false; fin(); };
}

// ---------- preview ----------
function fitStage() {
  const {w: W, h: H} = canvasSize(), r = $('#screen').getBoundingClientRect(), s = Math.min(r.width / W, r.height / H);
  stage.style.width = W * s + 'px'; stage.style.height = H * s + 'px';
}
const playUrl = p => url(proxyMode && proxies[p] ? proxies[p] : p);
async function ensureProxy(m) {
  if (!m || m.type !== 'video' || proxies[m.path] || proxyWait.has(m.path)) return;
  proxyWait.add(m.path);
  try {
    const r = await post('/proxy', {path: m.path});
    if (r.path) {
      proxies[m.path] = r.path;
      for (const [id, el] of els) if (findClip(id)?.c.path === m.path) dropEl(id, el);
    }
  } finally {
    proxyWait.delete(m.path);
  }
}
function toggleProxy() {
  proxyMode = !proxyMode;
  $('#proxyBtn').classList.toggle('on', proxyMode);
  for (const [id, el] of els) if (findClip(id)?.c.type === 'video') dropEl(id, el);
  if (mode === 'source' && srcMedia?.type === 'video') showSource(srcMedia);
  if (proxyMode) {
    media.filter(m => m.type === 'video' && m.ok).forEach(ensureProxy);
    say('Proxy preview ON: building/using faster 540p copies for scrubbing (exports still use originals).');
  } else {
    say('Proxy preview OFF: playing full-resolution originals.');
  }
}
function showSource(m) {
  if (!m.ok) return;
  pause(); mode = 'source'; srcMedia = m;
  stage.style.display = 'none'; $('#screenMsg').style.display = 'none';
  if (m.type === 'image') { srcv.pause(); srcv.style.display = 'none'; srci.src = url(m.path); srci.style.display = 'block'; }
  else { srci.style.display = 'none'; if (proxyMode) ensureProxy(m); srcv.src = playUrl(m.path); srcv.style.display = 'block'; }
  $('#srcbar').style.display = 'flex'; $('#srcname').textContent = m.name;
}
function enterTimeline() {
  if (mode === 'timeline') return;
  mode = 'timeline'; srcv.pause(); srcv.style.display = srci.style.display = 'none'; stage.style.display = '';
  $('#srcbar').style.display = 'none';
}
function seekTo(t) { enterTimeline(); T = Math.max(0, Math.min(t, total())); clock = {T, at: performance.now()}; }
function pause() { playing = false; }
function togglePlay() {
  if (mode === 'source') { if (srcMedia.type !== 'image') srcv.paused ? srcv.play() : srcv.pause(); return; }
  if (!total()) return say('Add something to the timeline first.');
  if (playing) return pause();
  if (T >= total() - 0.05) T = 0;
  playing = true; clock = {T, at: performance.now()};
  if (actx && actx.state === 'suspended') actx.resume();
}
function stopPlay() { if (mode === 'source') { srcv.pause(); srcv.currentTime = 0; return; } pause(); seekTo(0); }
function stepFrame(n) {
  const fps = projFps();
  if (mode === 'source') { srcv.pause(); srcv.currentTime = Math.max(0, srcv.currentTime + n / fps); return; }
  pause(); seekTo(Math.round(T * fps + n) / fps);
}
function togglePreviewSound() { previewMuted = !previewMuted; setIcon($('#pvol'), previewMuted ? 'mute' : 'volume'); $('#pvol').classList.toggle('off', previewMuted); srcv.muted = previewMuted; }
function fullScreen() { document.fullscreenElement ? document.exitFullscreen() : $('#screen').requestFullscreen(); }
document.addEventListener('fullscreenchange', () => setTimeout(fitStage, 50));
function layout(c, wr, el, W, H, k) {
  // Same order as the export: crop -> rotate -> fit into the frame times size -> move by x/y.
  const sy = c.sy ?? 1, w = c.w || W, h = c.h || H, cw = w * (1 - c.cl - c.cr), ch = h * (1 - c.ct - c.cb) * sy;
  const [rw, rh] = c.rot % 180 ? [ch, cw] : [cw, ch], fit = Math.min(W / rw, H / rh) * c.scale * k;
  const cx = (W / 2 + c.x * W) * k, cy = (H / 2 + c.y * H) * k;
  wr._rot = c.rot + (c.ang || 0) ? `rotate(${c.rot + (c.ang || 0)}deg)` : '';
  const d = (c.sdist ?? 12) / Math.SQRT2 * H / 1080 * k;  // shadow before the turn, like the export
  Object.assign(wr.style, {left: cx - cw * fit / 2 + 'px', top: cy - ch * fit / 2 + 'px', width: cw * fit + 'px', height: ch * fit + 'px',
                           transform: wr._rot, filter: cssFilter(c, k, H) + (c.sh ? ` drop-shadow(${d}px ${d}px ${(c.sblur ?? 14) * H / 1080 * k / 2}px rgba(0,0,0,${c.sop ?? .6}))` : '')});
  Object.assign(el.style, {left: -c.cl * w * fit + 'px', top: -c.ct * h * sy * fit + 'px', width: w * fit + 'px', height: h * sy * fit + 'px'});
}
// sound preview: balance and equalizer through Web Audio (pitch and noise removal are heard in the export only)
let actx = null;
function soundGraph(el, c) {
  if (!el._g && !c.pan && !c.eq) return null;
  if (!el._g) {
    actx = actx || new AudioContext();
    const src = actx.createMediaElementSource(el), up = actx.createGain(), split = actx.createChannelSplitter(2), merge = actx.createChannelMerger(2);
    Object.assign(up, {channelCount: 2, channelCountMode: 'explicit', channelInterpretation: 'speakers'});  // mono plays on both sides, like the export
    const l = actx.createGain(), r = actx.createGain(), vol = actx.createGain();
    src.connect(up); split.connect(l, 0); split.connect(r, 1); l.connect(merge, 0, 0); r.connect(merge, 0, 1); merge.connect(vol); vol.connect(actx.destination);
    el._g = {up, split, l, r, vol, eq: null, bands: []};
  }
  const g = el._g;
  if (g.eq !== (c.eq || '')) {
    g.up.disconnect(); g.bands.forEach(b => b.disconnect()); g.eq = c.eq || '';
    g.bands = (info.eq?.[g.eq] || []).map(([type, f, gain]) => {
      const b = actx.createBiquadFilter(); b.type = type; b.frequency.value = f; b.gain.value = gain; if (type === 'peaking') b.Q.value = 1; return b; });
    [g.up, ...g.bands].reduce((a, b) => (a.connect(b), b)).connect(g.split);
  }
  g.l.gain.value = Math.min(1, 1 - (c.pan || 0)); g.r.gain.value = Math.min(1, 1 + (c.pan || 0));
  return g;
}
// clips marked "lower other sounds" dip everything else, with the export's 0.3 s ramps
const duckLevel = (c, ducks) => 1 - Math.min(1, Math.max(0, ...ducks.filter(o => o !== c).map(o => o.duck * clamp01(Math.min((T - o.start + .3) / .3, (end(o) + .3 - T) / .3)))));
function syncLayers() {
  const live = new Set(), {w: W, h: H} = canvasSize(), k = stage.clientWidth / W;
  const ducks = tracks.flatMap(t => t.muted ? [] : t.clips.filter(c => c.duck && (c.type === 'audio' || c.type === 'video' && c.audio)));
  const fxOn = tracks.flatMap((t, ti) => t.hidden ? [] : t.clips.filter(c => c.type === 'fx' && T >= c.start && T < end(c)).map(c => ({c, ti})));
  const fxBelow = ti => fxOn.filter(f => f.ti < ti).map(f => cssFilter(f.c, k, H)).join(' ');
  const trOut = new Map(), trIn = new Map();
  let stageFade = null;
  for (const t of tracks) {
    if (t.role !== 'transitions' || t.hidden) continue;
    for (const tb of t.clips) {
      if (tb.type !== 'tr' || T < tb.start || T >= end(tb)) continue;
      const t0 = tb.start, t1 = end(tb), p = clamp01((T - t0) / (t1 - t0)), cut = findTrCut(tb);
      const vis = tracks.filter(x => x.kind === 'video' && (!x.role || x.role === 'titles' || x.role === 'elements') && !x.hidden);
      let matched = false;
      for (const vt of vis) {
        if (cut != null) {
          const a = vt.clips.find(c => visual(c) && Math.abs(end(c) - cut) < 0.12);
          const b = vt.clips.find(c => visual(c) && Math.abs(c.start - cut) < 0.12);
          if (a && b) {
            trOut.set(a.id, {tr: tb.tr, p, t0, t1, hasNext: true});
            trIn.set(b.id, {tr: tb.tr, p, t0, t1, hasPrev: true});
            matched = true;
          }
        } else {
          for (const c of vt.clips) {
            if (!visual(c)) continue;
            if (c.start >= t0 - 0.06 && c.start < t1 - 0.04) { trIn.set(c.id, {tr: tb.tr, p, t0, t1, hasPrev: false}); matched = true; }
            else if (end(c) > t0 + 0.04 && end(c) <= t1 + 0.06) { trOut.set(c.id, {tr: tb.tr, p, t0, t1, hasNext: false}); matched = true; }
          }
        }
      }
      const metaB = TR_META[tb.tr], isStageFlash = tb.tr === 'fadeblack' || tb.tr === 'fadewhite' || (metaB && metaB.kind === 'flash');
      if (isStageFlash && (matched || !matched)) {
        stageFade = {tr: tb.tr, col: metaB?.kind === 'flash' ? hexRgb(metaB.arg) : tb.tr === 'fadewhite' ? '255,255,255' : '0,0,0', p};
      }
      if (metaB && metaB.kind === 'luma') loadLumaMask(tb.tr);
    }
  }
  let base = $('#fxbase');
  if (!base) { base = document.createElement('div'); base.id = 'fxbase'; stage.prepend(base); }
  base.style.filter = fxBelow(Infinity);
  tracks.forEach((t, ti) => t.clips.forEach(c => {
    if (c.type === 'fx' || c.type === 'grid' || c.type === 'tr') return;
    const tin = trIn.get(c.id), tout = trOut.get(c.id);
    const inWin = T >= c.start && T < end(c);
    const on = inWin || !!tin || !!tout, soon = playing && c.start > T && c.start - T < 1.5;  // preload the next clip
    if (!on && !soon) return;
    live.add(c.id);
    let el = els.get(c.id);
    if (!el) {
      el = document.createElement(c.type === 'text' ? 'canvas' : c.type === 'image' ? 'img' : c.type === 'audio' ? 'audio' : 'video');
      el.preload = 'auto'; if (c.type !== 'text') el.src = c.type === 'video' ? playUrl(c.path) : url(c.path);
      if (visual(c)) { el.wrap = document.createElement('div'); el.wrap.className = 'layer'; el.wrap.appendChild(el); stage.appendChild(el.wrap); }
      els.set(c.id, el);
    }
    const pin = c.fin ? clamp01((T - c.start) / c.fin) : 1, pout = c.fout ? clamp01((end(c) - T) / c.fout) : 1;
    if (visual(c)) {
      const wr = el.wrap;
      let tr = c.tr && c.tr !== 'fade' ? c.tr : '', tp = pin, visOk = on && !t.hidden, fadeOp = pin;
      const isFlash = x => x === 'fadeblack' || x === 'fadewhite' || TR_META[x]?.kind === 'flash';
      if (tout && tout.hasNext) {
        tr = ''; tp = 1; fadeOp = 1;
        if (isFlash(tout.tr) && tout.p >= 0.5) visOk = false;
      } else if (tout) {
        tr = tout.tr && tout.tr !== 'fade' ? tout.tr : ''; tp = 1 - tout.p; fadeOp = tp;
      } else if (tin) {
        if (tin.hasPrev && isFlash(tin.tr)) {
          tr = ''; tp = 1; fadeOp = 1;
          if (tin.p < 0.5) visOk = false;
        } else {
          tr = tin.tr && tin.tr !== 'fade' ? tin.tr : ''; tp = tin.p; fadeOp = tp;
        }
      }
      wr.style.zIndex = (tracks.length - ti) * 10 + (tin ? 1 : 0);  // upper layer (and incoming transition clip) draws on top
      wr.style.visibility = visOk ? 'visible' : 'hidden';
      if (c.type === 'text') { if (on) drawPreview(el, c, W, H, k); layout({...D, w: W, h: H, tr: c.tr}, wr, el, W, H, k); }
      else layout(gridFor(c, t) || c, wr, el, W, H, k);
      if (fxOn.length) wr.style.filter += ' ' + fxBelow(ti);
      const op = tr ? applyTrCSS(wr, el, tr, tp, W * k, H * k) : (applyTrCSS(wr, el, '', 1), fadeOp);
      wr.style.opacity = op * pout * (c.type === 'text' ? 1 : c.op ?? 1);
      if (c.type === 'text') return;
    }
    if (c.type === 'image') return;
    el.muted = (c.type === 'video' && !c.audio) || t.muted || previewMuted || !inWin;
    const g = soundGraph(el, c), v = c.vol * pin * pout * duckLevel(c, ducks);
    if (g) { el.volume = 1; g.vol.gain.value = v; } else el.volume = Math.min(1, v);  // without Web Audio the preview tops out at 100%
    if (el.playbackRate !== c.speed) el.playbackRate = c.speed;
    const ct = Math.max(0, Math.min(len(c) - 0.02, T - c.start));
    const want = c.in + (on ? ct : 0) * c.speed;
    if (inWin && playing) {
      if (el.paused) el.play().catch(() => {});
      if (!el.seeking && Math.abs(el.currentTime - want) > 0.25) el.currentTime = want;
    } else {
      if (!el.paused) el.pause();
      if (!el.seeking && el.readyState >= 1 && Math.abs(el.currentTime - want) > 0.03) el.currentTime = want;
    }
  }));
  let fxtr = $('#fxtr');
  if (stageFade) {
    if (!fxtr) { fxtr = document.createElement('div'); fxtr.id = 'fxtr'; stage.append(fxtr); }
    const a = stageFade.p < 0.5 ? stageFade.p * 2 : (1 - stageFade.p) * 2;
    fxtr.style.display = 'block'; fxtr.style.background = `rgba(${stageFade.col},${clamp01(a)})`;
  } else if (fxtr) fxtr.style.display = 'none';
  for (const [id, el] of els) if (!live.has(id)) dropEl(id, el);
}
function dropEl(id, el) { if (el.pause) el.pause(); el.removeAttribute('src'); (el.wrap || el).remove(); els.delete(id); }
function tick() {
  if (mode === 'timeline') {
    if (playing) {
      T = clock.T + (performance.now() - clock.at) / 1000;
      if (T >= total()) { T = total(); playing = false; }
      const x = T * pps;  // keep the red line in view while playing
      if (x > scroller.scrollLeft + scroller.clientWidth - 40 || x < scroller.scrollLeft) scroller.scrollLeft = x - 40;
    }
    syncLayers(); drawGizmo();
    $('#screenMsg').style.display = total() ? 'none' : 'flex';
  }
  if (headDrag && headDrag.moved) {
    const hr = headsEl.getBoundingClientRect(), dy = headDrag.y < hr.top + 40 ? -6 : headDrag.y > hr.bottom - 20 ? 6 : 0;
    if (dy) { scroller.scrollTop += dy; headsEl.scrollTop = scroller.scrollTop; updateHeadDrag(headDrag.y); }
  }
  const src = mode === 'source', now = src ? srcv.currentTime : T, dur = src ? srcv.duration || 0 : total();
  const tcEl = $('#tcIn'), durText = ' / ' + tc(dur);
  if (document.activeElement !== tcEl && !tcEl._editing) tcEl.value = tc(now);
  if ($('#tcDur').textContent !== durText) $('#tcDur').textContent = durText;
  const isPlaying = src ? !srcv.paused : playing;
  if ($('#play')._s !== isPlaying) { $('#play')._s = isPlaying; setIcon($('#play'), isPlaying ? 'pause' : 'play'); }
  const sk = $('#seek'); if (!sk._drag) { sk.max = dur || 1; sk.value = now; }
  $('#playhead').style.left = T * pps + 'px';
  $('#playhead').style.opacity = src ? .3 : 1;
  $('#title').textContent = projName + ' : ' + tc(total()).slice(0, 8);
  requestAnimationFrame(tick);
}
$('#seek').oninput = e => { const v = +e.target.value; e.target._drag = true; if (mode === 'source') srcv.currentTime = v; else { pause(); seekTo(v); } };
$('#seek').onchange = e => { e.target._drag = false; };
{
  const tcEl = $('#tcIn');
  function commitTC() {
    const sec = parseTC(tcEl.value);
    tcEl._editing = false;
    if (sec == null) { tcEl.value = tc(mode === 'source' ? srcv.currentTime : T); return; }
    if (mode === 'source') {
      const t = Math.max(0, Math.min(sec, srcv.duration || 0));
      srcv.pause(); srcv.currentTime = t; tcEl.value = tc(t);
      return;
    }
    pause(); seekTo(sec); tcEl.value = tc(T);
    const x = T * pps;
    if (x < scroller.scrollLeft || x > scroller.scrollLeft + scroller.clientWidth - 40) scroller.scrollLeft = Math.max(0, x - 40);
  }
  tcEl.onfocus = () => {
    tcEl._editing = true;
    if (mode === 'source') srcv.pause(); else pause();
    setTimeout(() => tcEl.select(), 0);
  };
  tcEl.onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); tcEl._commit = true; commitTC(); tcEl.blur(); }
    else if (e.key === 'Escape') { e.preventDefault(); tcEl._cancel = true; tcEl._editing = false; tcEl.value = tc(mode === 'source' ? srcv.currentTime : T); tcEl.blur(); }
  };
  tcEl.onblur = () => {
    if (tcEl._cancel) { tcEl._cancel = false; tcEl._editing = false; return; }
    if (tcEl._commit) { tcEl._commit = false; tcEl._editing = false; return; }
    commitTC();
  };
}

// ---------- editing ----------
function snapshot() { hist.push(JSON.stringify(tracks)); if (hist.length > 200) hist.shift(); future = []; dirty = true; scheduleAutoSave(); }
function toggleRipple() {
  rippleMode = !rippleMode;
  $('#rippleBtn').classList.toggle('on', rippleMode);
  say(rippleMode ? 'Auto-ripple ON: deleting clips shifts later clips left.' : 'Auto-ripple OFF.');
}
function fitTimeline() {
  const d = total();
  if (!d) return;
  pps = Math.max(5, Math.min(300, (scroller.clientWidth - 40) / d));
  $('#zoom').value = pps; scroller.scrollLeft = 0; renderTL();
}
function addMarker(at = T, label) {
  at = Math.max(0, at || 0);
  const near = markers.findIndex(m => Math.abs(m.t - at) < 0.15);
  if (near >= 0) { markers.splice(near, 1); dirty = true; scheduleAutoSave(); renderTL(); return say('Marker removed.'); }
  const m = {id: nid++, t: at, label: label || 'Marker ' + (markers.length + 1)};
  markers.push(m); dirty = true; scheduleAutoSave(); renderTL(); say(m.label + ' added at ' + tc(at).slice(0, 8) + '.');
}
function jumpMarker(dir) {
  if (!markers.length) return say('Press M to add a marker first.');
  const sorted = [...markers].sort((a, b) => a.t - b.t);
  const hit = dir > 0 ? sorted.find(m => m.t > T + 0.05) : [...sorted].reverse().find(m => m.t < T - 0.05);
  if (!hit) return say(dir > 0 ? 'No later marker.' : 'No earlier marker.');
  pause(); seekTo(hit.t); say(hit.label);
}
function restore(from, to, msg) {
  if (!from.length) return say(msg);
  to.push(JSON.stringify(tracks)); tracks = JSON.parse(from.pop());
  if (!findClip(sel)) sel = null;
  dirty = true; propsFor = undefined; syncAutoCanvas(); renderTL(); seekTo(T);
}
const undo = () => restore(hist, future, 'Nothing to undo.');
const redo = () => restore(future, hist, 'Nothing to redo.');
function addTrack(kind) {
  snapshot();
  const t = newTrack(kind);
  kind === 'video' ? tracks.unshift(t) : pushAudio(t);  // video goes on top; audio stays above bottom transitions row
  renderTL(); showTrack(t);
}
function removeTrack(ti) {
  if (tracks[ti].clips.length && !confirm('This layer has clips on it. Remove the layer and its clips?')) return;
  snapshot(); tracks.splice(ti, 1); syncAutoCanvas(); renderTL(); seekTo(T);
}
function toggleTrack(ti, key) { snapshot(); tracks[ti][key] = !tracks[ti][key]; renderTL(); }
function autoCanvas() {
  let img = null;
  for (const t of tracks) for (const c of t.clips) {
    if (c.type === 'video' && c.w && c.h) return {w: c.w, h: c.h};
    if (!img && c.type === 'image' && c.w && c.h) img = {w: c.w, h: c.h};
  }
  return img;
}
function syncAutoCanvas() {
  if (canvasPreset !== 'auto') return;
  const hasCur = proj && tracks.some(t => t.clips.some(c => (c.type === 'video' || c.type === 'image') && c.w === proj.w && c.h === proj.h));
  if (hasCur) return;
  const next = autoCanvas();
  if ((next?.w || 0) !== (proj?.w || 0) || (next?.h || 0) !== (proj?.h || 0)) { proj = next; fitStage(); }
}
const MIXED_RES_HTML = `<b>What happens when you mix video resolutions:</b><ul>
<li><b>Smaller video in a larger project (e.g. 1080p in 2K):</b> The smaller clip is stretched (upscaled) to fill the larger frame. Upscaling cannot invent missing pixels or sharpness, so that part looks softer than true 2K.</li>
<li><b>Larger video in a smaller project (e.g. 2K in 1080p):</b> The larger clip is scaled down to fit. It stays sharp, though extra detail above the project resolution is discarded on export.</li>
<li><b>Does it increase file size?</b> Yes—mixing resolutions disables lossless direct copy so the entire video re-encodes, and keeping a 2K canvas encodes full 2K-sized frames even across the 1080p parts, increasing both file size and export time for no extra 1080p detail.</li>
<li><b>Different aspect ratios (e.g. vertical 9:16 + horizontal 16:9):</b> Clips keep their proportions and fit inside the frame, leaving black bars on the sides or top/bottom unless you resize or crop them.</li>
<li><b>How to avoid upscaling:</b> With <b>Aspect ratio</b> set to <b>Auto</b>, the <b>first video</b> sets the project size. Add the lower-resolution video first, switch <b>Aspect ratio</b> to a 1080p preset, or choose a lower <b>Resolution</b> (such as <b>1080p</b>) in <b>Export</b>.</li>
</ul>`;
let pendingResAdd = null;
function toggleResInfo(id = 'resAskInfo') {
  const el = $('#' + id);
  if (!el.innerHTML) el.innerHTML = MIXED_RES_HTML;
  el.style.display = el.style.display === 'none' ? 'block' : 'none';
}
function askRes(m, ti, at, W, H) {
  pendingResAdd = {m, ti, at};
  const p = $('#resAskMsg'), b = t => Object.assign(document.createElement('b'), {textContent: t});
  const up = Math.min(W / m.w, H / m.h) > 1.01;
  p.innerHTML = '';
  p.append(b(m.name), ' is ', b(`${m.w}×${m.h}`), ', while your project is ', b(`${W}×${H}`), '. ',
    up ? `If added, this clip will be stretched (upscaled) to ${W}×${H} on export—looking softer and increasing file size. Add it to the timeline anyway?`
       : `If added, it will be scaled down to fit ${W}×${H} and mixed resolutions will re-encode on export. Add it to the timeline anyway?`);
  $('#resAskInfo').style.display = 'none';
  $('#resAsk').style.display = 'flex';
  $('#resAsk .primary').focus();
}
function answerResAsk(yes) {
  $('#resAsk').style.display = 'none';
  const p = pendingResAdd; pendingResAdd = null;
  if (yes && p) commitAddClip(p.m, p.ti, p.at);
}
function addClip(m, ti, at) {
  if (!m || !m.ok) return;
  if ((m.type === 'video' || m.type === 'image') && m.w && m.h && !(canvasPreset === 'auto' && !proj)) {
    const {w: W, h: H} = canvasSize();
    if (m.w !== W || m.h !== H) return askRes(m, ti, at, W, H);
  }
  commitAddClip(m, ti, at);
}
function commitAddClip(m, ti, at) {
  let t = tracks[ti];
  if (!t || !accepts(t, m.type) || t.locked) t = tracks.find(x => accepts(x, m.type) && !x.locked);
  snapshot();
  if (!t) { t = newTrack(m.type === 'audio' ? 'audio' : 'video'); t.kind === 'video' ? tracks.unshift(t) : pushAudio(t); }
  if (canvasPreset === 'auto' && !proj && (m.type === 'video' || m.type === 'image') && m.w && m.h) { proj = {w: m.w, h: m.h}; fitStage(); }
  const s = placeAt(t, at ?? Math.max(0, ...t.clips.map(end)), m.dur);
  t.clips.push({...D, id: nid++, path: m.path, name: m.name, type: m.type, start: s, in: 0, out: m.dur,
                audio: m.type === 'video' && m.audio, fps: m.fps || 0, w: m.w, h: m.h, max: m.type === 'image' ? null : m.dur});
  renderTL(); showTrack(t); seekTo(T); renderLib(); say('Added ' + m.name + '.');
}
const lockedClip = f => f && f.t.locked && (say('That layer is locked. Click its lock to unlock it.'), true);
let picked = new Set();  // extra clips picked with Ctrl/Shift+click, together with sel
const isPicked = id => id === sel || picked.has(id);
const selIds = () => [...new Set([...picked, sel])].filter(id => id != null && findClip(id));
function pickClip(id, add) {
  if (!add) { sel = id; picked.clear(); return; }
  if (sel != null) picked.add(sel);
  if (picked.has(id) && picked.size > 1) { picked.delete(id); sel = [...picked].pop(); } else { picked.add(id); sel = id; }
}
function selectAll(t) {  // every clip on unlocked layers, or on one layer
  const ids = (t ? [t] : tracks).filter(x => !x.locked).flatMap(x => x.clips.map(c => c.id));
  if (!ids.length) return;
  picked = new Set(ids); sel = ids[ids.length - 1]; renderTL(); say(ids.length + ' clips selected.');
}
function closeGaps(ids) {  // each chosen clip slides left to touch the clip before it (or the start)
  const want = new Set(ids); let n = 0;
  snapshot();
  for (const t of tracks) {
    if (t.locked) continue;
    let prev = 0;
    for (const c of [...t.clips].sort((a, b) => a.start - b.start)) {
      if (want.has(c.id) && c.start > prev + 1e-6) { c.start = prev; n++; }
      prev = end(c);
    }
  }
  renderTL(); seekTo(T); say(n ? 'Gap closed.' : 'Nothing to close: already touching.');
}
function closeGapSel() { const ids = selIds(); if (!ids.length) return say('Click a clip first (Ctrl+click to pick several).'); closeGaps(ids); }
function rippleDelete() {  // delete, and everything after it on that layer slides left
  const ids = selIds().filter(id => !findClip(id).t.locked); if (!ids.length) return say('Click a clip first to select it.');
  snapshot();
  for (const id of ids) {
    const {t, c} = findClip(id), d = len(c);
    t.clips.splice(t.clips.indexOf(c), 1);
    for (const o of t.clips) if (o.start >= end(c) - 1e-6) o.start -= d;
  }
  sel = null; syncAutoCanvas(); renderTL(); seekTo(T); renderLib();
}
function trimToLine(side) {
  const f = findClip(sel); if (!f || lockedClip(f)) return say('Click a clip first to select it.');
  if (!(T > f.c.start && T < end(f.c))) return say('Move the red line inside the clip first.');
  snapshot(); trim(f.c, f.t.clips.filter(o => o !== f.c), T, side); renderTL(); seekTo(T);
}
function rotateSel(by) {
  const f = findClip(sel); if (!f || !visual(f.c) || lockedClip(f)) return say('Click a picture, video or title first.');
  snapshot(); f.c.rot = ((f.c.rot || 0) + by + 360) % 360; editing = false; renderTL(); renderProps();
}
function muteSel() {
  const f = findClip(sel); if (!f || !hasSound(f.c) || lockedClip(f)) return say('Click a clip with sound first.');
  snapshot(); if (f.c.vol > 0) { f.c.volWas = f.c.vol; f.c.vol = 0; } else f.c.vol = f.c.volWas || 1;
  editing = false; renderTL(); renderProps(); say(f.c.vol ? 'Sound on.' : 'Clip muted.');
}
function cutSel() { if (sel == null) return say('Click a clip first to select it.'); copySel(); removeSel(); }
function showMenu(e, items) {  // our own right-click menu: [label, shortcut, action, enabled] or '-' for a line
  e.preventDefault(); hideCtx();
  const m = document.createElement('div'); m.id = 'ctx';
  for (const it of items) {
    if (it === '-') { if (m.lastChild && m.lastChild.tagName !== 'HR') m.append(document.createElement('hr')); continue; }
    const [label, key, fn, ok = true] = it, b = document.createElement('button');
    b.innerHTML = '<span></span><kbd></kbd>'; b.firstChild.textContent = label; b.lastChild.textContent = key || ''; b.disabled = !ok;
    b.onpointerdown = ev => ev.stopPropagation(); b.onclick = ev => { ev.stopPropagation(); hideCtx(); fn(); }; m.append(b);
  }
  if (m.lastChild && m.lastChild.tagName === 'HR') m.lastChild.remove();
  document.body.append(m);
  m.style.left = Math.max(4, Math.min(e.clientX, innerWidth - m.offsetWidth - 4)) + 'px'; m.style.top = Math.max(4, Math.min(e.clientY, innerHeight - m.offsetHeight - 4)) + 'px';
}
function clipMenu(e) {  // the same list on the timeline and on the screen
  const f = findClip(sel), c = f && f.c, vis = c && visual(c), many = selIds().length > 1, inside = c && T > c.start && T < end(c);
  showMenu(e, [
    ['Edit settings', 'Alt+E', () => editSel()], '-',
    ['Cut', 'Ctrl+X', cutSel], ['Copy', 'Ctrl+C', copySel], ['Paste', 'Ctrl+V', pasteClip, !!clipboard], ['Duplicate', 'Ctrl+D', duplicateSel],
    ['Delete', 'Del', removeSel], ['Ripple delete', 'Shift+Del', rippleDelete], [many ? 'Join selected clips (close gaps)' : 'Close gap (move left)', 'Alt+Del', closeGapSel], '-',
    ['Split at the red line', 'S', split, !!inside && c.type !== 'tr'], ['Trim start to the red line', 'Alt+[', () => trimToLine('l'), !!inside], ['Trim end to the red line', 'Alt+]', () => trimToLine('r'), !!inside], '-',
    ['Crop', 'Alt+C', startCrop, !!vis], ['Rotate 90° right', 'Ctrl+Alt+→', () => rotateSel(90), !!vis], ['Rotate 90° left', 'Ctrl+Alt+←', () => rotateSel(-90), !!vis],
    ['Bring forward (layer up)', '', () => moveLayer(-1), !!vis], ['Send backward (layer down)', '', () => moveLayer(1), !!vis], '-',
    ['Speed', 'Ctrl+R', () => editSel('speed'), c && (c.type === 'video' || c.type === 'audio')], ['Colour', '', () => editSel('colour'), !!vis], ['Animation (comes in with)', '', () => popOut('animation'), !!vis], '-',
    ['Detach audio', 'Ctrl+Alt+D', detachSel, c && c.type === 'video'], [c && c.vol === 0 ? 'Unmute' : 'Mute', 'Ctrl+Shift+M', muteSel, c && hasSound(c)], '-',
    ['Select all on this layer', '', () => selectAll(f.t)], ['Select all', 'Ctrl+A', () => selectAll()],
  ]);
}
function removeClip(id) {
  const f = findClip(id); if (!f || lockedClip(f)) return;
  snapshot(); const d = len(f.c), e0 = end(f.c);
  f.t.clips.splice(f.i, 1);
  if (rippleMode) for (const o of f.t.clips) if (o.start >= e0 - 1e-6) o.start = Math.max(0, o.start - d);
  if (sel === id) sel = null; syncAutoCanvas(); renderTL(); seekTo(T); renderLib();
}
function removeSel() {
  const ids = selIds(); if (!ids.length) return say('Click a clip first to select it, or use its ✕.');
  if (rippleMode) return rippleDelete();
  if (ids.length === 1) return removeClip(ids[0]);
  snapshot(); for (const id of ids) { const f = findClip(id); if (f && !f.t.locked) f.t.clips.splice(f.i, 1); }
  sel = null; syncAutoCanvas(); renderTL(); seekTo(T); renderLib();
}
function detach(id) {
  const f = findClip(id), m = f && media.find(x => x.path === f.c.path);
  if (!f || f.c.type !== 'video') return say('Select a video clip first.');
  if (lockedClip(f)) return;
  if (!f.c.audio) return say(m && !m.audio ? 'This video has no sound.' : 'Its audio is already detached.');
  snapshot();
  let t = tracks.find(x => x.kind === 'audio' && !x.locked && !overlaps(x, f.c.start, len(f.c)));
  if (!t) { t = newTrack('audio'); pushAudio(t); }
  f.c.audio = false;
  t.clips.push({...f.c, id: nid++, name: '♪ ' + f.c.name, type: 'audio', audio: false, tr: ''});  // keeps speed, volume and fades
  renderTL(); showTrack(t); seekTo(T); say('Audio split onto its own layer. You can now cut, move or delete it separately.');
}
function detachSel() { if (sel == null) return say('Click a video clip first to select it.'); detach(sel); }
function split() {
  if (sel != null && findClip(sel)?.c.type === 'tr') return say('Transitions cannot be split — drag their edges to resize.');
  let targets = [];
  tracks.forEach(t => t.locked || t.clips.forEach(c => { if (c.type !== 'tr' && T > c.start + 0.05 && T < end(c) - 0.05) targets.push({t, c}); }));
  if (sel != null && targets.some(x => x.c.id === sel)) targets = targets.filter(x => x.c.id === sel);  // only the selected clip
  if (!targets.length) return say('Move the red line over a clip (not on its edge) to cut it.');
  snapshot();
  for (const {t, c} of targets) {
    const cut = c.in + (T - c.start) * c.speed, a = {...c, id: nid++, out: cut, fout: 0}, b = {...c, id: nid++, start: T, in: cut, fin: 0, tr: ''};
    clampFades(a); clampFades(b);
    t.clips.splice(t.clips.indexOf(c), 1, a, b);
  }
  sel = null; renderTL(); seekTo(T);
}
function copySel() { const f = findClip(sel); if (!f) return say('Click a clip first to select it.'); clipboard = JSON.stringify(f.c); say('Copied. Move the red line and press Ctrl+V to paste.'); }
function pasteClip() { if (!clipboard) return say('Copy a clip first (Ctrl+C).'); insertCopy(JSON.parse(clipboard), T); }
function duplicateSel() { const f = findClip(sel); if (!f) return say('Click a clip first to select it.'); insertCopy(JSON.parse(JSON.stringify(f.c)), end(f.c), f.t); }
function insertCopy(c, at, t) {
  if (c.type === 'tr' && tracks.some(x => x.role === 'transitions') && !tracks.some(x => x.role === 'transitions' && !x.locked)) {
    return say('The Transitions layer is locked. Click its lock to unlock it.');
  }
  const cur = findClip(sel);
  t = t && !t.locked ? t : (cur && accepts(cur.t, c.type) && !cur.t.locked ? cur.t : tracks.find(x => accepts(x, c.type) && !x.locked));
  snapshot();
  if (!t) { t = newTrack(c.type === 'audio' ? 'audio' : 'video'); if (c.type === 'tr') t.role = 'transitions'; c.type === 'audio' ? pushAudio(t) : c.type === 'tr' ? tracks.push(t) : tracks.unshift(t); }
  c.id = nid++; c.start = placeAt(t, at, len(c)); t.clips.push(c); sel = c.id;
  renderTL(); showTrack(t); seekTo(T);
}

// ---------- clip settings: boxes in tabs; any box can open in its own window, and windows can sit side by side ----------
const pct = v => Math.round(v * 100) + '%', secs = v => v.toFixed(1) + 's', num1 = v => v.toFixed(1), deg = v => Math.round(v) + '°';
const isMedia = c => c.type === 'video' || c.type === 'image';
const hasSound = c => c.type === 'audio' || c.type === 'video' && c.audio;
const isText = c => c.type === 'text' && !c.ov && (c.text || !c.bg);
const FONTS = ['Segoe UI', 'Segoe UI Light', 'Arial', 'Arial Black', 'Bahnschrift', 'Calibri', 'Cambria', 'Comic Sans MS', 'Consolas', 'Courier New',
               'Georgia', 'Impact', 'Segoe Print', 'Segoe Script', 'Tahoma', 'Times New Roman', 'Trebuchet MS', 'Verdana', 'Segoe UI Emoji', 'Segoe UI Symbol'];
const ETABS = [['video', 'Video'], ['text', 'Text'], ['audio', 'Audio'], ['colour', 'Colour'], ['speed', 'Speed']];
const TEXT_KEYS = ['font', 'fs', 'color', 'bold', 'italic', 'align', 'outline', 'ocolor', 'shadow', 'glow', 'box', 'bcolor', 'bop'];
const BOXES = [
  {id: 'transform', tab: 'video', title: 'Transform', show: visual, keys: ['x', 'y', 'scale', 'sy', 'ang', 'rot'], build(u, c) {
    u.slider('x', 'Left / right', -1, 1, .01, pct); u.slider('y', 'Up / down', -1, 1, .01, pct); u.slider('scale', 'Size', .05, 5, .01, pct);
    u.slider('ang', 'Rotate', -180, 180, 1, deg); u.seg('Turn', [[0, '0°'], [90, '90°'], [180, '180°'], [270, '270°']], 'rot');
    u.button(keepShape() ? '🔗 Keep shape: on (corners keep its shape)' : '⛓ Keep shape: off (side handles stretch it)', () => { cfg.keep = !keepShape(); saveCfg(); renderProps(); });
    if (!keepShape() || (c.sy ?? 1) !== 1) u.slider('sy', 'Stretch (taller / wider)', .2, 5, .01, pct);
    u.hint('On the screen: drag it to move, corners resize, the round handle turns it. Alt + arrow keys nudge it.'); }},
  {id: 'crop', tab: 'video', title: 'Crop', show: visual, keys: ['cl', 'cr', 'ct', 'cb'], build(u) {
    for (const [k, l] of [['cl', 'Left'], ['cr', 'Right'], ['ct', 'Top'], ['cb', 'Bottom']]) u.slider(k, l, 0, .45, .01, pct);
    u.button(cropMode ? '✓ Done cropping on the screen' : '✂ Crop on the screen', () => { cropMode = !cropMode; renderProps(); }); }},
  {id: 'compositing', tab: 'video', title: 'Compositing', show: visual, keys: ['op'], build(u) { u.slider('op', 'Opacity', 0, 1, .01, pct); }},
  {id: 'shadow', tab: 'video', title: 'Drop shadow', show: visual, keys: ['sh', 'sdist', 'sblur', 'sop'], build(u, c) {
    u.check('sh', 'Shadow', true, v => v ? 1 : 0);
    if (c.sh) { u.slider('sdist', 'Distance', 0, 100, 1, v => v); u.slider('sblur', 'Blur', 0, 60, 1, v => v); u.slider('sop', 'Opacity', 0, 1, .01, pct); } }},
  {id: 'animation', tab: 'video', title: 'Transition & fades', show: visual, keys: ['tr', 'fin', 'fout'], build(u, c) {
    const s = u.mk('select'); s.add(new Option('Fade', 'fade'));
    for (const [g, list] of Object.entries(XFADE_TRS)) for (const [id, n] of list) if (id !== 'fade') s.add(new Option(g + ': ' + n, id));
    s.value = c.tr || 'fade';
    s.oninput = () => { setProp(c, 'tr', s.value === 'fade' ? '' : s.value); if (!c.fin) setProp(c, 'fin', Math.min(1, len(c) / 2)); editing = false; renderProps(); };
    u.row('Comes in with', s); u.slider('fin', 'In (seconds)', 0, 5, .1, secs); u.slider('fout', 'Fade out', 0, 5, .1, secs);
    u.button('Use this on every clip on this layer', () => {
      const f = findClip(c.id); if (!f || lockedClip(f)) return;
      snapshot(); for (const x of f.t.clips) if (x !== c && visual(x)) Object.assign(x, {tr: c.tr, fin: Math.min(c.fin, len(x) / 2)});
      renderTL(); say('Every clip on this layer now comes in the same way.'); }); }},
  {id: 'fill', tab: 'video', title: 'Fill', show: c => c.type === 'text' && c.bg && !c.text && !c.ov, keys: ['bg', 'gb', 'ga'], build(u, c) {
    u.colour('bg', 'Colour');
    u.check('gb', 'Gradient', true, v => v ? '#ffffff' : '');
    if (c.gb) { u.colour('gb', 'Second colour'); u.slider('ga', 'Direction', 0, 360, 5, deg); } }},
  {id: 'overlay', tab: 'video', title: 'Overlay', show: c => c.type === 'text' && c.ov, keys: ['amt'], build(u, c) {
    if (!['bars', 'pillar', 'frame'].includes(c.ov)) u.slider('amt', 'Strength', 0, 1, .01, pct);
    if (c.ov === 'frame') u.colour('bg2', 'Colour'); }},
  {id: 'text', tab: 'text', title: 'Text', show: isText, keys: TEXT_KEYS, build(u, c) {
    const ta = u.add(u.mk('textarea', {value: c.text})); ta.oninput = () => setProp(c, 'text', ta.value); ta.onchange = () => { editing = false; };
    const fs = u.mk('select'); for (const n of FONTS) fs.add(new Option(n, n, false, n === (c.font || 'Segoe UI'))); fs.style.fontFamily = c.font;
    fs.oninput = () => { setProp(c, 'font', fs.value); editing = false; fs.style.fontFamily = fs.value; }; u.row('Font', fs);
    u.slider('fs', 'Size', 20, 400, 1, v => v); u.colour('color', 'Colour');
    u.check('bold', 'Bold'); u.check('italic', 'Italic');
    u.seg('Align', [['left', 'Left'], ['center', 'Centre'], ['right', 'Right']], 'align');
    u.slider('outline', 'Outline', 0, 20, .5, num1); if (c.outline) u.colour('ocolor', 'Outline colour');
    u.check('shadow', 'Shadow'); u.check('glow', 'Glow', true, v => v ? '#22d3ee' : ''); if (c.glow) u.colour('glow', 'Glow colour');
    u.check('box', 'Background box', true); if (c.box) { u.colour('bcolor', 'Box colour'); u.slider('bop', 'Box opacity', 0, 1, .01, pct); }
    if (c.bg) u.colour('bg', 'Full background'); }},
  {id: 'volume', tab: 'audio', title: 'Volume', show: hasSound, keys: ['vol'], build(u) { u.slider('vol', 'Volume', 0, 2, .05, pct); }},
  {id: 'fades', tab: 'audio', title: 'Fade in / out', show: c => c.type === 'audio', keys: ['fin', 'fout'], build(u) {
    u.slider('fin', 'Fade in', 0, 5, .1, secs); u.slider('fout', 'Fade out', 0, 5, .1, secs); }},
  {id: 'balance', tab: 'audio', title: 'Balance', show: hasSound, keys: ['pan'], build(u) {
    u.slider('pan', 'Left / right', -1, 1, .05, v => v < 0 ? 'L ' + pct(-v) : v > 0 ? 'R ' + pct(v) : 'centre'); }},
  {id: 'pitch', tab: 'audio', title: 'Pitch', show: hasSound, keys: ['pitch'], build(u) {
    u.slider('pitch', 'Pitch', -12, 12, 1, v => (v > 0 ? '+' : '') + v); u.hint('Higher or lower voice, same speed. You hear it in the exported video.'); }},
  {id: 'eq', tab: 'audio', title: 'Equalizer', show: hasSound, keys: ['eq'], build(u, c) {
    const s = u.mk('select'); for (const n of Object.keys(info.eq || {'': []})) s.add(new Option(n || 'Off', n, false, n === (c.eq || '')));
    s.oninput = () => { setProp(c, 'eq', s.value); editing = false; }; u.row('Preset', s); }},
  {id: 'denoise', tab: 'audio', title: 'Remove noise', show: hasSound, keys: ['dn'], build(u, c) {
    u.check('dn', 'On', true, v => v ? .5 : 0); if (c.dn) u.slider('dn', 'Strength', .05, 1, .05, pct);
    u.hint('Takes out hiss and hum. You hear it in the exported video.'); }},
  {id: 'ducking', tab: 'audio', title: 'Ducking', show: hasSound, keys: ['duck'], build(u, c) {
    u.check('duck', 'Lower other sounds', true, v => v ? .7 : 0); if (c.duck) u.slider('duck', 'Lower by', .1, 1, .05, pct);
    u.hint('Turn this on for a voice-over: music and other sounds get quieter while it plays.'); }},
  {id: 'enhance', tab: 'colour', title: 'Auto enhance', show: isMedia, keys: [], build(u, c) {
    u.button('✨ Auto enhance', () => autoEnhance(c)); u.hint('Looks at the picture under the red line and sets brightness, contrast and saturation.'); }},
  {id: 'trblock', tab: 'video', title: 'Transition', show: c => c.type === 'tr', keys: ['tr', 'out'], build(u, c) {
    const s = u.mk('select');
    for (const [g, list] of Object.entries(TRS)) {
      const og = document.createElement('optgroup'); og.label = g;
      for (const [id, n] of list) og.append(new Option(n, id));
      s.append(og);
    }
    s.value = c.tr || 'fade';
    s.oninput = () => { if (lockedClip(findClip(c.id))) return renderProps(); snapshot(); c.tr = s.value; c.name = TR_NAMES[s.value] || s.value; editing = false; renderTL(); renderProps(); };
    u.row('Effect', s);
    const row = document.createElement('div'); row.className = 'row';
    const r = document.createElement('input'); r.type = 'range'; r.min = 0.2; r.max = 5; r.step = 0.1; r.value = len(c);
    const o = document.createElement('output'); o.textContent = secs(len(c));
    r.oninput = () => {
      const f = findClip(c.id); if (lockedClip(f)) return renderProps();
      if (!editing) { snapshot(); editing = true; }
      const next = f ? Math.min(Infinity, ...f.t.clips.filter(x => x !== c && x.start >= end(c) - 1e-6).map(x => x.start)) : Infinity;
      c.out = c.in + Math.min(next - c.start, +r.value);
      o.textContent = secs(len(c)); renderTL();
    };
    r.onchange = () => { editing = false; };
    row.append(Object.assign(document.createElement('span'), {textContent: 'Duration'}), r, o);
    u.add(row);
    u.hint('Drag this block along the Transitions row to move it, or drag its left/right ends to resize it.'); }},
  {id: 'grid', tab: 'video', title: 'Split screen', show: c => c.type === 'grid', keys: [], build(u, c) {
    const s = u.mk('select'); for (const [n] of LAYOUTS) s.add(new Option(n, n, false, n === c.layout));
    s.onchange = () => setGrid(c, s.value); u.row('Layout', s);
    u.button('Centre every box again', () => { if (lockedClip(findClip(c.id))) return; snapshot(); c.cells = []; say('Every box shows the middle of its video again.'); });
    u.hint('Box 1 shows the lowest video row, box 2 the next row up, and so on. On the screen, drag inside a box to choose the part you keep, and turn the mouse wheel to zoom. Drag a box onto another box to swap their videos. Drag this block\'s ends on the timeline to set how long the split stays. Delete the block to go back to one screen.'); }},
  {id: 'colour', tab: 'colour', title: 'Colour', show: c => isMedia(c) || c.type === 'fx', keys: ['bri', 'con', 'sat', 'temp', 'blur'], build(u) {
    u.slider('bri', 'Brightness', .3, 2, .01, pct); u.slider('con', 'Contrast', .3, 2, .01, pct); u.slider('sat', 'Saturation', 0, 3, .01, pct);
    u.slider('temp', 'Warm / cool', -1, 1, .01, v => (v > 0 ? 'warm ' : v < 0 ? 'cool ' : '') + Math.abs(Math.round(v * 100))); u.slider('blur', 'Blur', 0, 40, .5, num1); }},
  {id: 'lut', tab: 'colour', title: 'Colour grade (3D LUT)', show: isMedia, keys: ['lut', 'lutName'], build(u, c) {
    u.hint(c.lut ? 'Using: ' + (c.lutName || c.lut.split(/[\\/]/).pop()) : 'None. A .cube file from a colour grading pack.');
    u.button('Choose a .cube file…', async () => { if (lockedClip(findClip(c.id))) return; const r = await post('/pick_lut'); if (r.path) applyLut(r.path, r.path.split(/[\\/]/).pop(), c.id); });
    if (c.lut) u.button('Remove', () => { if (lockedClip(findClip(c.id))) return; snapshot(); c.lut = ''; delete c.lutName; renderProps(); });
    u.hint('Shows in the exported video (not in this preview). Packs can hold .cube files in Effects folders too.'); }},
  {id: 'speed', tab: 'speed', title: 'Speed', show: c => c.type === 'video' || c.type === 'audio', keys: ['speed'], build(u, c) {
    const s = u.mk('select');
    for (const v of [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]) s.add(new Option(v + '×' + (v === 1 ? ' (normal)' : ''), v, false, v === c.speed));
    s.oninput = () => { setProp(c, 'speed', +s.value); editing = false; renderProps(); }; u.row('Preset', s);
    u.slider('speed', 'Speed', .25, 4, .05, v => v.toFixed(2) + '×'); }},
];
const boxById = id => BOXES.find(b => b.id === id);
function setProp(c, k, v) {
  const f = findClip(c.id);
  if (lockedClip(f)) return renderProps();
  if (!editing) { snapshot(); editing = true; }  // one undo step per slider drag / typing session
  c[k] = v;
  if (k === 'speed') {  // a slower clip gets longer: stop it at the next clip on its layer
    const next = Math.min(Infinity, ...f.t.clips.filter(o => o.id !== c.id && o.start >= c.start).map(o => o.start));
    if (end(c) > next) { c.out = c.in + (next - c.start) * c.speed; say('Shortened so it doesn’t run into the next clip.'); }
  }
  if (k === 'text') c.name = v.split('\n')[0] || 'Text';
  clampFades(c); renderTL();
}
// form controls for one box, writing to clip c
function ui(box, c) {
  const mk = (tag, props) => Object.assign(document.createElement(tag), props), add = el => box.appendChild(el);
  const row = (label, input, out) => { const r = add(mk('div', {className: 'row'})); r.append(mk('span', {textContent: label}), input); if (out) r.append(out);
                                       input.addEventListener('change', () => { editing = false; }); return r; };
  return {mk, add, row,
    slider(k, label, min, max, step, fmtv) {
      const v = c[k] ?? D[k] ?? 0, inp = mk('input', {type: 'range', min, max, step, value: v}), out = mk('output', {textContent: fmtv(v)});
      inp.oninput = () => { setProp(c, k, +inp.value); out.textContent = fmtv(c[k]); };
      inp.ondblclick = () => { setProp(c, k, D[k] ?? DRAWN[k] ?? 0); editing = false; renderProps(); };
      row(label, inp, out);
    },
    colour(k, label) { const col = mk('input', {type: 'color', value: (c[k] || '#000000').slice(0, 7)}); col.oninput = () => setProp(c, k, col.value); row(label, col); },
    check(k, label, redraw, val = v => v) { const cb = mk('input', {type: 'checkbox', checked: !!c[k]}); cb.onchange = () => { setProp(c, k, val(cb.checked)); editing = false; if (redraw) renderProps(); }; row(label, cb); },
    seg(label, opts, k) {
      const s = mk('div', {className: 'seg'});
      for (const [v, t] of opts) { const b = mk('button', {textContent: t, className: c[k] === v ? 'on' : ''}); b.onclick = () => { setProp(c, k, v); editing = false; renderProps(); }; s.append(b); }
      row(label, s);
    },
    button(text, fn) { const b = add(mk('button', {textContent: text, className: 'wide'})); b.onclick = fn; },
    hint(text) { add(mk('div', {className: 'hint', textContent: text})); },
  };
}
function resetBox(b, c) {
  const f = findClip(c.id); if (lockedClip(f)) return;
  if (c.type === 'tr') {
    snapshot(); c.tr = 'fade'; c.name = TR_NAMES.fade || 'Fade';
    const next = Math.min(Infinity, ...f.t.clips.filter(x => x !== c && x.start >= c.start).map(x => x.start));
    c.out = c.in + Math.min(1, Math.max(0.2, next - c.start));
    editing = false; renderTL(); renderProps(); return;
  }
  snapshot();
  for (const k of b.keys) { if (k in D) c[k] = D[k]; else if (k in DRAWN) c[k] = DRAWN[k]; else delete c[k]; }
  if (b.id === 'speed') { editing = true; setProp(c, 'speed', 1); }
  editing = false; renderTL(); renderProps();
}
const floating = id => !!cfg.floats[id] || cfg.dock.includes(id);
function boxHead(b, c, extra) {  // title row: fold, name, reset, pop out / dock / close
  const h = document.createElement('div'); h.className = 'eh';
  const fold = cfg.collapsed[b.id];
  h.innerHTML = `<button class="t">${extra ? '' : fold ? '▸ ' : '▾ '}${b.title}</button><button class="ib2" title="Reset this box">↺</button>`;
  h.firstChild.onclick = () => { if (extra) return; cfg.collapsed[b.id] = !fold; saveCfg(); renderProps(); };
  h.children[1].onclick = () => c && resetBox(b, c);
  for (const [t, title, fn] of extra || [['⧉', 'Open in its own window', () => popOut(b.id)]]) {
    const x = document.createElement('button'); x.className = 'ib2'; x.textContent = t; x.title = title; x.onclick = fn; h.append(x);
  }
  return h;
}
function boxBody(b, c) {
  const body = document.createElement('div'); body.className = 'ebody';
  if (c && b.show(c)) b.build(ui(body, c), c);
  else body.innerHTML = '<div class="hint">Select a clip that has this setting.</div>';
  return body;
}
function renderProps() {
  propsFor = sel;
  renderFloats();
  const box = $('#editPane'), f = findClip(sel); box.innerHTML = '';
  if (tab !== 'edit') return;
  if (!f) { box.innerHTML = '<div class="hint">Click a clip on the timeline or on the screen to change its settings.<br>Double-click a clip to come straight here.</div>'; return; }
  const c = f.c, shown = BOXES.filter(b => b.show(c)), tabs = ETABS.filter(([id]) => shown.some(b => b.tab === id));
  const et = tabs.some(([id]) => id === cfg.etab) ? cfg.etab : tabs[0][0];
  box.insertAdjacentHTML('beforeend', '<h4></h4><div class="etabs"></div>');
  box.firstChild.textContent = c.name + (f.t.locked ? ' (layer locked)' : '');
  for (const [id, name] of tabs) {
    const b = document.createElement('button'); b.textContent = name; b.className = id === et ? 'on' : '';
    b.onclick = () => { cfg.etab = id; saveCfg(); renderProps(); }; box.lastChild.append(b);
  }
  for (const b of shown.filter(b => b.tab === et)) {
    if (floating(b.id)) {  // it's open in its own window
      const p = document.createElement('div'); p.className = 'ebox away';
      p.innerHTML = `<span>⧉ ${b.title} is open in its own window</span><button class="ib2">Bring back</button>`;
      p.lastChild.onclick = () => closeFloat(b.id); box.append(p); continue;
    }
    const el = document.createElement('div'); el.className = 'ebox'; el.append(boxHead(b, c));
    if (!cfg.collapsed[b.id]) el.append(boxBody(b, c));
    box.append(el);
  }
  const reset = document.createElement('button'); reset.textContent = '↺ Reset all settings'; reset.style.marginTop = '10px'; box.append(reset);
  reset.onclick = () => {
    const f0 = findClip(c.id); if (lockedClip(f0)) return;
    if (c.type === 'tr') return resetBox(boxById('trblock'), c);
    snapshot(); const keep = c.type === 'text' ? {x: c.x, y: c.y} : {}; Object.assign(c, D, keep); delete c.lutName; editing = true; setProp(c, 'speed', 1); editing = false; renderProps();
  };
  box.insertAdjacentHTML('beforeend', '<div class="hint" style="margin-top:8px">Tip: double-click a slider to reset it. ⧉ opens a box in its own window; windows can be docked side by side.</div>');
}
// ---- edit windows (inside the app, not separate browser windows)
function popOut(id) {
  const n = Object.keys(cfg.floats).length;
  cfg.floats[id] = {x: Math.round(innerWidth / 2 - 170 + n * 24), y: 110 + n * 24, w: 320, h: 380}; saveCfg(); renderProps();
}
function closeFloat(id) { delete cfg.floats[id]; cfg.dock = cfg.dock.filter(x => x !== id); saveCfg(); renderProps(); }
function toDock(id) { delete cfg.floats[id]; if (!cfg.dock.includes(id)) cfg.dock.push(id); cfg.dockPos ||= {x: 80, y: 90, w: 700, h: 420}; saveCfg(); renderProps(); }
function fromDock(id) { cfg.dock = cfg.dock.filter(x => x !== id); popOut(id); }
function floatWin(key, pos, title, buttons) {  // a movable, resizable window; remembers where it was
  let w = document.getElementById(key);
  if (!w) {
    w = document.createElement('div'); w.id = key; w.className = 'float'; document.body.append(w);
    w.style.zIndex = floatWin.z = (floatWin.z || 50) + 1; w.addEventListener('pointerdown', () => { w.style.zIndex = floatWin.z = floatWin.z + 1; });  // clicked window comes to the front
    Object.assign(w.style, {left: pos.x + 'px', top: pos.y + 'px', width: pos.w + 'px', height: pos.h + 'px'});
    new ResizeObserver(() => { if (w.isConnected && w.offsetWidth) { pos.w = w.offsetWidth; pos.h = w.offsetHeight; saveCfg(); } }).observe(w);
  }
  w.innerHTML = '<div class="fh"><span></span></div><div class="fb"></div>';
  const h = w.firstChild; h.firstChild.textContent = title;
  for (const [t, tip, fn] of buttons) { const b = document.createElement('button'); b.className = 'ib2'; b.textContent = t; b.title = tip; b.onclick = fn; h.append(b); }
  h.onpointerdown = e => {
    if (e.target.tagName === 'BUTTON') return;
    const sx = e.clientX - w.offsetLeft, sy = e.clientY - w.offsetTop; h.setPointerCapture(e.pointerId);
    h.onpointermove = ev => { pos.x = Math.max(0, Math.min(innerWidth - 80, ev.clientX - sx)); pos.y = Math.max(0, Math.min(innerHeight - 30, ev.clientY - sy)); w.style.left = pos.x + 'px'; w.style.top = pos.y + 'px'; };
    h.onpointerup = () => { h.onpointermove = null; saveCfg(); };
  };
  return w.lastChild;
}
function renderFloats() {
  const f = findClip(sel), c = f && f.c, want = new Set();
  for (const [id, pos] of Object.entries(cfg.floats)) {
    const b = boxById(id); if (!b) { delete cfg.floats[id]; continue; }
    want.add('fl-' + id);
    floatWin('fl-' + id, pos, b.title + (c ? ' — ' + c.name : ''), [['↺', 'Reset', () => c && resetBox(b, c)], ['⊞', 'Dock it side by side with other edit windows', () => toDock(id)],
                                                                   ['✕', 'Close (back to the Edit tab)', () => closeFloat(id)]]).append(boxBody(b, c));
  }
  cfg.dock = cfg.dock.filter(id => boxById(id));
  if (cfg.dock.length) {
    want.add('dockwin');
    const body = floatWin('dockwin', cfg.dockPos, 'Edit windows' + (c ? ' — ' + c.name : ''), [['✕', 'Close all docked windows', () => { cfg.dock = []; saveCfg(); renderProps(); }]]);
    const cols = document.createElement('div'); cols.className = 'dockcols'; body.append(cols); body.style.padding = 0;
    for (const id of cfg.dock) {
      const b = boxById(id), col = document.createElement('div'); col.className = 'col';
      col.append(boxHead(b, c, [['⇱', 'Undock into its own window', () => fromDock(id)], ['✕', 'Close', () => closeFloat(id)]]), boxBody(b, c)); cols.append(col);
    }
  }
  document.querySelectorAll('.float').forEach(w => { if (!want.has(w.id)) w.remove(); });
}
function editSel(section) {
  const f = findClip(sel);
  if (!f) return say('Click a clip on the timeline first.');
  const b = boxById(section === 'rotate' || section === 'position' ? 'transform' : section === 'sound' ? 'volume' : section);
  if (b && b.show(f.c)) { cfg.etab = b.tab; cfg.collapsed[b.id] = false; }
  else if (section) say('That setting isn’t available for this kind of clip.');
  showTab('edit');
}
function autoEnhance(c) {
  if (lockedClip(findClip(c.id))) return;
  const el = els.get(c.id), w = el && (el.videoWidth || el.naturalWidth);
  if (!w || !(T >= c.start && T < end(c))) return say('Move the red line onto this clip first, so its picture is on the screen.');
  const g = Object.assign(document.createElement('canvas'), {width: 64, height: 36}).getContext('2d', {willReadFrequently: true});
  g.drawImage(el, 0, 0, 64, 36);
  const d = g.getImageData(0, 0, 64, 36).data;
  let n = 0, sum = 0, sq = 0, sat = 0;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i] / 255, gg = d[i + 1] / 255, b = d[i + 2] / 255, y = .299 * r + .587 * gg + .114 * b, mx = Math.max(r, gg, b);
    sum += y; sq += y * y; sat += mx ? (mx - Math.min(r, gg, b)) / mx : 0; n++;
  }
  const mean = sum / n, sd = Math.sqrt(Math.max(0, sq / n - mean * mean)), lim = (v, a, b) => Math.round(Math.max(a, Math.min(b, v)) * 100) / 100;
  snapshot();
  Object.assign(c, {bri: lim(.48 / Math.max(mean, .05), .7, 1.6), con: lim(.21 / Math.max(sd, .03), .85, 1.5), sat: lim(.4 / Math.max(sat / n, .05), .9, 1.6)});
  renderTL(); renderProps(); say('Auto enhance set brightness, contrast and saturation. Fine-tune them in the Colour box.');
}

// ---------- on-screen editing: click selects, drag moves, corners resize, the round handle turns (like the timeline) ----------
// Clips on a locked layer can't be picked or moved here. Double-click opens the settings; Crop (button or right-click) shows edge handles.
let cropMode = false;
const keepShape = () => cfg.keep !== false;
function mediaFit(c, W, H) {  // cropped size (stretch included) and the fit-into-frame factor, the same as the export
  const w = c.w || W, h = c.h || H, cw = w * (1 - c.cl - c.cr), ch = h * (1 - c.ct - c.cb) * (c.sy ?? 1);
  const [rw, rh] = c.rot % 180 ? [ch, cw] : [cw, ch];
  return {w, h, cw, ch, base: Math.min(W / rw, H / rh)};
}
function clipBox(c) {  // the clip's visible rectangle on the frame: centre, size and turn, in frame pixels
  c = (!c._g && gridFor(c)) || c;  // inside a split screen: its box
  const {w: W, h: H} = canvasSize(), a = (c.rot || 0) + (c.ang || 0), sy = c.sy ?? 1;
  if (c.type === 'text') {
    const ci = contentInfo(c, W, H), s = c.scale ?? 1, R = a * Math.PI / 180, lx = (c.cl - c.cr) / 2 * ci.bw * s, ly = (c.ct - c.cb) / 2 * ci.bh * s * sy;
    const bx = ci.bx + ci.bw / 2 + (c.x - ci.x0) * W, by = ci.by + ci.bh / 2 + (c.y - ci.y0) * H;
    return {cx: bx + lx * Math.cos(R) - ly * Math.sin(R), cy: by + lx * Math.sin(R) + ly * Math.cos(R),
            w: ci.bw * (1 - c.cl - c.cr) * s, h: ci.bh * (1 - c.ct - c.cb) * s * sy, a, fit: s, fy: s * sy};
  }
  const m = mediaFit(c, W, H), fit = m.base * c.scale;
  return {cx: W / 2 + c.x * W, cy: H / 2 + c.y * H, w: m.cw * fit, h: m.ch * fit, a, fit, fy: fit * sy};
}
function toLocal(b, p) { const R = b.a * Math.PI / 180, dx = p.x - b.cx, dy = p.y - b.cy; return {x: dx * Math.cos(R) + dy * Math.sin(R), y: -dx * Math.sin(R) + dy * Math.cos(R)}; }
function clipAt(p) {  // topmost picture under the pointer; full-frame overlays only if nothing else is there
  let under = null;
  for (const t of tracks) {
    if (t.kind !== 'video' || t.hidden || t.locked) continue;
    for (const c of t.clips) {
      if (!visual(c) || !(T >= c.start && T < end(c))) continue;  // effect and split blocks are not on the screen
      const b = clipBox(c), q = toLocal(b, p);
      if (Math.abs(q.x) <= b.w / 2 && Math.abs(q.y) <= b.h / 2) { if (!c.ov) return c; under ||= c; }
    }
  }
  return under;
}
function setBoxSize(c, w, h) {  // stretch: give the clip this on-screen width and height (frame pixels)
  const {w: W, h: H} = canvasSize(), lim = (v, a, b) => Math.max(a, Math.min(b, v));
  if (c.type === 'text') {
    const ci = contentInfo(c, W, H), cw = ci.bw * (1 - c.cl - c.cr), ch = ci.bh * (1 - c.ct - c.cb);
    c.scale = lim(w / cw, .05, 5); c.sy = lim(h / ch / c.scale, .2, 5); return;
  }
  const cw = (c.w || W) * (1 - c.cl - c.cr), ch = (c.h || H) * (1 - c.ct - c.cb);
  c.sy = lim((h / ch) / (w / cw), .2, 5); c.scale = lim(w / cw / mediaFit(c, W, H).base, .05, 5);
}
function cropEdge(c, s0, b0, h, q) {
  const {w: W, h: H} = canvasSize(), l = toLocal(b0, q), horiz = h === 'l' || h === 'r', f0 = horiz ? b0.fit : b0.fy;
  const key = {l: 'cl', r: 'cr', t: 'ct', b: 'cb'}[h], other = {l: 'cr', r: 'cl', t: 'cb', b: 'ct'}[h];
  const half = horiz ? b0.w / 2 : b0.h / 2, pos = horiz ? l.x : l.y, inward = h === 'l' || h === 't' ? pos + half : half - pos;
  const ci = c.type === 'text' && contentInfo(c, W, H), src = ci ? (horiz ? ci.bw : ci.bh) : horiz ? c.w || W : c.h || H;
  c[key] = Math.max(0, Math.min(.45, .9 - s0[other], s0[key] + inward / (f0 * src)));
  if (ci) return;  // titles and stickers: cropping leaves everything else where it is
  // video and pictures refit after a crop, so keep their size on screen and keep the other edges still
  c.scale = Math.max(.05, Math.min(5, b0.fit / mediaFit(c, W, H).base));
  const moved = (c[key] - s0[key]) * src * f0 / 2, sx = horiz ? (h === 'l' ? moved : -moved) : 0, sy = horiz ? 0 : (h === 't' ? moved : -moved), R = b0.a * Math.PI / 180;
  c.x = s0.x + (sx * Math.cos(R) - sy * Math.sin(R)) / W; c.y = s0.y + (sx * Math.sin(R) + sy * Math.cos(R)) / H;
}
function startCrop() {
  const f = findClip(sel);
  if (!f || !visual(f.c)) return say('Click a picture, video, title or sticker first.');
  cropMode = true; editSel('crop'); say('Crop: drag the yellow edge handles on the screen. Double-click or press Esc when done.');
}
function drawGizmo() {
  const gz = $('#gizmo'), f = mode === 'timeline' && findClip(sel), c = f && f.c;
  if (!(c && visual(c) && !f.t.hidden && !f.t.locked && T >= c.start && T < end(c))) { if (gz._on) { gz.innerHTML = ''; gz._on = false; } return; }
  const kind = gridFor(c) ? 'grid' : cropMode ? 'crop' : keepShape() ? 'keep' : 'free';
  if (!gz._on || gz._kind !== kind) {
    const hs = kind === 'grid' ? [] : cropMode ? ['l', 'r', 't', 'b'] : ['nw', 'ne', 'sw', 'se', 'rot', ...(keepShape() ? [] : ['sl', 'sr', 'st', 'sb'])];
    gz.innerHTML = `<div class="gb${cropMode ? ' crop' : ''}">` + hs.map(h => `<i class="h ${h}" data-h="${h}"></i>`).join('') + '</div>';
    gz._on = true; gz._kind = kind;
  }
  const {w: W} = canvasSize(), sr = stage.getBoundingClientRect(), pr = $('#screen').getBoundingClientRect(), k = sr.width / W, b = clipBox(c);
  Object.assign(gz.firstChild.style, {left: sr.left - pr.left + (b.cx - b.w / 2) * k + 'px', top: sr.top - pr.top + (b.cy - b.h / 2) * k + 'px',
                                      width: b.w * k + 'px', height: b.h * k + 'px', transform: `rotate(${b.a}deg)`});
}
const screenPoint = e => { const {w: W} = canvasSize(), sr = stage.getBoundingClientRect(), k = sr.width / W; return {x: (e.clientX - sr.left) / k, y: (e.clientY - sr.top) / k}; };
$('#screen').addEventListener('pointerdown', e => {
  hideCtx();
  if (mode !== 'timeline' || e.button || e.target.closest('#srcbar')) return;
  const {w: W, h: H} = canvasSize(), k = stage.getBoundingClientRect().width / W, P = screenPoint, p = P(e), hnd = e.target.dataset.h;
  if (!hnd) {
    const cur = findClip(sel), inCur = cur && !cur.t.locked && visual(cur.c) && T >= cur.c.start && T < end(cur.c) && (b => { const q = toLocal(b, p); return Math.abs(q.x) <= b.w / 2 && Math.abs(q.y) <= b.h / 2; })(clipBox(cur.c));
    const hit = inCur ? cur.c : clipAt(p);
    if (!hit) { if (sel != null) { sel = null; cropMode = false; renderTL(); } return; }  // a click on nothing deselects
    if (hit.id !== sel) { sel = hit.id; cropMode = false; renderTL(); }
  }
  const f = findClip(sel);
  if (!f || f.t.locked) return;
  e.preventDefault(); pause();
  const c = f.c, b0 = clipBox(c), s0 = {...c}, a0 = Math.atan2(p.y - b0.cy, p.x - b0.cx), d0 = Math.max(4, Math.hypot(p.x - b0.cx, p.y - b0.cy));
  const gv = !hnd && gridFor(c), g0 = gv && {...gv._g.g.cells[gv._g.i]};
  let moved = false, over = -1;
  const move = ev => {
    const q = P(ev);
    if (!moved) { if (Math.hypot(q.x - p.x, q.y - p.y) * k < 2) return; snapshot(); moved = true; }
    if (gv) {  // inside a split screen box: slide the picture to choose the part that shows
      const {g, i, cw, ch, fw, fh} = gv._g, cell = (g.cells = [...g.cells])[i] = {...g0};  // a new list: a cut block's halves share the old one
      over = boxAt(g, q);
      if (over >= 0 && over !== i) return showSwap(g, over);  // over another box: letting go swaps the two
      showSwap();
      if (fw < 1) cell.px = clamp01((g0.px ?? .5) - (q.x - p.x) / cw * fw / (1 - fw));
      if (fh < 1) cell.py = clamp01((g0.py ?? .5) - (q.y - p.y) / ch * fh / (1 - fh));
      return;
    }
    if (!hnd) {  // move; the centre snaps to the middle of the frame
      let cx = b0.cx + q.x - p.x, cy = b0.cy + q.y - p.y;
      if (Math.abs(cx - W / 2) < W * .012) cx = W / 2;
      if (Math.abs(cy - H / 2) < H * .012) cy = H / 2;
      c.x = Math.max(-2, Math.min(2, s0.x + (cx - b0.cx) / W)); c.y = Math.max(-2, Math.min(2, s0.y + (cy - b0.cy) / H));
    } else if (hnd === 'rot') {  // turn; snaps to every 45°
      let a = (s0.ang || 0) + (Math.atan2(q.y - b0.cy, q.x - b0.cx) - a0) * 180 / Math.PI;
      a = ((a + 180) % 360 + 360) % 360 - 180;
      const t = Math.round((a + (s0.rot || 0)) / 45) * 45 - (s0.rot || 0); if (Math.abs(a - t) < 3) a = t;
      c.ang = Math.max(-180, Math.min(180, Math.round(a * 10) / 10));
    } else if (cropMode) cropEdge(c, s0, b0, hnd, q);
    else if (hnd[0] === 's') {  // side handle: stretch one way, the opposite side stays still
      const l = toLocal(b0, q), horiz = hnd === 'sl' || hnd === 'sr', sign = hnd === 'sl' || hnd === 'st' ? -1 : 1;
      const size = Math.max(6, (horiz ? l.x : l.y) * sign + (horiz ? b0.w : b0.h) / 2), shift = (size - (horiz ? b0.w : b0.h)) / 2 * sign;
      Object.assign(c, {scale: s0.scale, sy: s0.sy ?? 1}); setBoxSize(c, horiz ? size : b0.w, horiz ? b0.h : size);
      const R = b0.a * Math.PI / 180, dx = horiz ? shift : 0, dy = horiz ? 0 : shift;
      c.x = s0.x + (dx * Math.cos(R) - dy * Math.sin(R)) / W; c.y = s0.y + (dx * Math.sin(R) + dy * Math.cos(R)) / H;
    } else c.scale = Math.max(.05, Math.min(5, s0.scale * Math.hypot(q.x - b0.cx, q.y - b0.cy) / d0));
  };
  const up = () => {
    removeEventListener('pointermove', move); removeEventListener('pointerup', up);
    if (gv && moved && over >= 0 && over !== gv._g.i) swapBoxes(gv._g.g, gv._g.i, over);
    showSwap();
    if (moved) { editing = false; renderTL(); renderProps(); } };
  addEventListener('pointermove', move); addEventListener('pointerup', up);
});
let wheelAt = 0;
$('#screen').addEventListener('wheel', e => {  // the mouse wheel zooms the picture inside a split screen box
  const c = mode === 'timeline' && clipAt(screenPoint(e)), gv = c && gridFor(c);
  if (!gv) return;
  e.preventDefault();
  if (e.timeStamp - wheelAt > 600) snapshot();  // one undo step per burst of wheel turns
  wheelAt = e.timeStamp;
  const {g, i} = gv._g, cell = (g.cells = [...g.cells])[i] = {...g.cells[i]};
  cell.z = Math.max(1, Math.min(4, (cell.z || 1) * (e.deltaY < 0 ? 1.1 : 1 / 1.1)));
}, {passive: false});
$('#screen').addEventListener('dblclick', e => {  // the first click already selected what is under the pointer
  if (mode !== 'timeline' || e.target.closest('#srcbar')) return;
  if (cropMode) { cropMode = false; renderProps(); return say('Cropping done.'); }
  if (findClip(sel)) editSel();
});
function hideCtx() { const m = document.getElementById('ctx'); if (m) m.remove(); }
$('#screen').addEventListener('contextmenu', e => {
  e.preventDefault(); hideCtx();
  if (mode !== 'timeline') return;
  const hit = clipAt(screenPoint(e));
  if (!hit) return;
  if (!isPicked(hit.id)) { pickClip(hit.id, false); cropMode = false; renderTL(); }
  clipMenu(e);
});
function moveLayer(dir) {  // -1 = the layer above (drawn on top), 1 = the layer below; makes a new layer if that one is busy
  const f = findClip(sel); if (!f || !visual(f.c) || lockedClip(f)) return;
  const i = tracks.indexOf(f.t);
  let t = tracks[i + dir];
  snapshot();
  if (!t || !accepts(t, f.c.type) || t.locked || overlaps(t, f.c.start, len(f.c), f.c.id)) {  // busy: a new layer just past it
    const past = t && t.kind === 'video' && t.role !== 'transitions';
    let idx = dir < 0 ? (past ? i - 1 : i) : (past ? i + 2 : i + 1);
    const trIdx = tracks.findIndex(x => x.role === 'transitions');
    if (trIdx >= 0 && idx > trIdx) idx = trIdx;
    t = newTrack('video'); tracks.splice(idx, 0, t);
  }
  f.t.clips.splice(f.t.clips.indexOf(f.c), 1); t.clips.push(f.c);
  renderTL(); seekTo(T); say(dir < 0 ? 'Moved up a layer: it is now drawn over more things.' : 'Moved down a layer.');
}
function nudge(dx, dy) {
  const f = findClip(sel), {w: W, h: H} = canvasSize();
  if (!f || !visual(f.c) || lockedClip(f)) return;
  snapshot(); f.c.x = Math.max(-2, Math.min(2, f.c.x + dx / W)); f.c.y = Math.max(-2, Math.min(2, f.c.y + dy / H)); editing = false; renderTL(); renderProps();
}

// ---------- timeline drawing ----------
function renderTL() {
  if (sel == null) picked.clear();
  const w = Math.max(total() * pps + 400, scroller.clientWidth);
  lanesEl.style.width = ruler.style.width = w + 'px';
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find(s => s * pps >= 80) || 1200;
  ruler.innerHTML = '';
  for (let t = 0; t * pps < w; t += step) {
    const i = document.createElement('i'); i.style.left = t * pps + 'px'; i.textContent = tc(t).slice(0, 8); ruler.appendChild(i);
    for (let j = 1; j < 5; j++) { const m = document.createElement('i'); m.className = 'm'; m.style.left = (t + step * j / 5) * pps + 'px'; ruler.appendChild(m); }
  }
  for (const m of markers) {
    const b = document.createElement('button'); b.className = 'mk'; b.type = 'button';
    b.style.left = m.t * pps + 'px'; b.title = m.label + ' (' + tc(m.t).slice(0, 8) + ') — click to jump, double-click to rename, right-click to delete';
    b.onpointerdown = e => e.stopPropagation();
    b.onclick = e => { e.stopPropagation(); pause(); seekTo(m.t); };
    b.ondblclick = e => { e.stopPropagation(); const nl = prompt('Marker label:', m.label); if (nl != null && nl.trim()) { m.label = nl.trim(); dirty = true; scheduleAutoSave(); renderTL(); } };
    b.oncontextmenu = e => { e.preventDefault(); e.stopPropagation(); markers = markers.filter(x => x !== m); dirty = true; scheduleAutoSave(); renderTL(); say('Marker removed.'); };
    ruler.appendChild(b);
  }
  headsEl.innerHTML = '<div class="sp"></div>'; lanesEl.innerHTML = '';
  const vids = tracks.filter(t => t.kind === 'video');
  let an = 0;
  tracks.forEach((t, ti) => {
    const h = document.createElement('div');
    h.className = 'head' + (t.role ? ' role' : '') + (t.locked ? ' locked' : '');
    h.dataset.ti = ti;
    h.title = (t.role ? ROLES[t.role][1] + ' row · ' : '') + (t.role === 'transitions'
      ? (t.locked ? 'Locked · stays at the bottom' : 'Stays at the bottom')
      : (t.locked ? 'Locked: click its lock to unlock' : 'Drag up or down to reorder'));
    const b = (ic, title, fn, cls) => { const x = document.createElement('button'); x.className = 'ib ' + (cls || ''); x.title = title; x.innerHTML = icon(ic); x.onclick = fn; h.append(x); };
    h.insertAdjacentHTML('beforeend', `<b>${icon(t.role ? ROLES[t.role][0] : t.kind === 'video' ? 'film' : 'audio')}${t.kind === 'video' ? vids.length - vids.indexOf(t) : ++an}</b>`);
    b(t.locked ? 'lock' : 'unlock', t.locked ? 'Locked: click to unlock' : 'Lock this layer', () => toggleTrack(ti, 'locked'), t.locked ? 'on' : '');
    if (t.kind === 'video') b(t.hidden ? 'eyeoff' : 'eye', t.hidden ? 'Hidden: click to show this layer' : 'Hide this layer', () => toggleTrack(ti, 'hidden'), t.hidden ? 'off' : '');
    if (!t.role) b(t.muted ? 'mute' : 'volume', t.muted ? 'Muted: click to unmute' : 'Mute this layer', () => toggleTrack(ti, 'muted'), t.muted ? 'off' : '');
    b('close', 'Remove this layer', () => removeTrack(ti));
    headsEl.appendChild(h);
    const lane = document.createElement('div'); lane.className = 'lane ' + t.kind + (t.role ? ' role-' + t.role : '') + (t.hidden || t.muted && t.kind === 'audio' ? ' off' : '') + (t.locked ? ' locked' : ''); lane.dataset.ti = ti;
    lane.ondragover = e => e.preventDefault();
    lane.ondrop = e => dropOnLane(e, ti);
    t.clips.forEach(c => lane.appendChild(clipEl(c)));
    lanesEl.appendChild(lane);
  });
  if (!total()) { const e = document.createElement('div'); e.className = 'empty'; e.textContent = 'Drag videos, pictures, music, titles, elements or effects here — or double-click them in the library. Titles, elements and effects get their own rows.'; lanesEl.appendChild(e); }
  $('#playhead').style.height = ruler.offsetHeight + lanesEl.offsetHeight + 'px';  // red line spans every layer
  headsEl.scrollTop = scroller.scrollTop;
  if (headDrag && headDrag.moved) {
    headsEl.querySelectorAll('.head')[headDrag.from]?.classList.add('dragging');
    lanesEl.children[headDrag.from]?.classList.add('dragging');
    if (headDrag.slot != null) showHeadDrop(headDrag.slot);
  }
  if (propsFor !== sel) renderProps();
}
let headDrag = null;
function moveTrack(from, slot) {  // move tracks[from] to insertion slot 0..tracks.length (Transitions stays at bottom)
  if (from < 0 || from >= tracks.length || tracks[from].locked || tracks[from].role === 'transitions') return false;
  const trIdx = tracks.findIndex(x => x.role === 'transitions');
  if (trIdx >= 0 && slot != null && slot > trIdx) slot = trIdx;
  if (slot == null || slot < 0 || slot > tracks.length || slot === from || slot === from + 1) return false;
  snapshot();
  const [t] = tracks.splice(from, 1);
  tracks.splice(slot > from ? slot - 1 : slot, 0, t);
  renderTL(); showTrack(t);
  return true;
}
function showHeadDrop(slot) {
  const rows = headsEl.querySelectorAll('.head');
  let drop = document.getElementById('headDrop');
  if (!headDrag || !rows.length || slot === headDrag.from || slot === headDrag.from + 1) {
    if (drop) drop.style.display = 'none';
    return;
  }
  if (!drop) { drop = document.createElement('div'); drop.id = 'headDrop'; headsEl.appendChild(drop); }
  const last = rows[rows.length - 1];
  drop.style.display = 'block';
  drop.style.top = (slot === 0 ? rows[0].offsetTop : slot < rows.length ? rows[slot].offsetTop - 3 : last.offsetTop + last.offsetHeight) + 'px';
}
function updateHeadDrag(y) {
  if (!headDrag || !headDrag.moved) return;
  headDrag.y = y;
  const rows = [...headsEl.querySelectorAll('.head')];
  let slot = rows.length;
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i].getBoundingClientRect();
    if (y < (r.top + r.bottom) / 2) { slot = i; break; }
  }
  const trIdx = tracks.findIndex(x => x.role === 'transitions');
  if (trIdx >= 0 && slot > trIdx) slot = trIdx;
  headDrag.slot = slot;
  showHeadDrop(slot);
}
function endHeadDrag(commit) {
  if (!headDrag) return;
  const d = headDrag; headDrag = null;
  if (d.pid != null && headsEl.hasPointerCapture?.(d.pid)) headsEl.releasePointerCapture(d.pid);
  headsEl.classList.remove('dragging');
  headsEl.querySelectorAll('.head.dragging').forEach(x => x.classList.remove('dragging'));
  lanesEl.querySelectorAll('.lane.dragging').forEach(x => x.classList.remove('dragging'));
  const drop = document.getElementById('headDrop'); if (drop) drop.remove();
  if (commit && d.moved) moveTrack(d.from, d.slot);
}
headsEl.addEventListener('pointerdown', e => {
  if (e.button !== 0 || e.target.closest('button')) return;
  const h = e.target.closest('.head'); if (!h) return;
  const ti = +h.dataset.ti;
  if (!tracks[ti]) return;
  e.preventDefault();
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  if (tracks[ti].locked || tracks[ti].role === 'transitions') {
    headsEl.setPointerCapture(e.pointerId);
    const msg = tracks[ti].role === 'transitions' ? 'The Transitions row stays at the bottom.' : 'That layer is locked. Click its lock to unlock it.';
    headDrag = {locked: true, msg, pid: e.pointerId, x0: e.clientX, y0: e.clientY, warned: false};
    return;
  }
  if (tracks.length < 2) return;
  headsEl.setPointerCapture(e.pointerId);
  headDrag = {from: ti, pid: e.pointerId, x0: e.clientX, y0: e.clientY, moved: false, slot: null, y: e.clientY};
});
headsEl.addEventListener('pointermove', e => {
  if (!headDrag) return;
  if (headDrag.locked) {
    if (!headDrag.warned && Math.abs(e.clientX - headDrag.x0) + Math.abs(e.clientY - headDrag.y0) >= 4) {
      headDrag.warned = true; say(headDrag.msg || 'That layer is locked. Click its lock to unlock it.');
    }
    return;
  }
  if (!headDrag.moved) {
    if (Math.abs(e.clientX - headDrag.x0) + Math.abs(e.clientY - headDrag.y0) < 4) return;
    headDrag.moved = true;
    headsEl.classList.add('dragging');
    headsEl.querySelectorAll('.head')[headDrag.from]?.classList.add('dragging');
    lanesEl.children[headDrag.from]?.classList.add('dragging');
  }
  updateHeadDrag(e.clientY);
});
headsEl.addEventListener('pointerup', () => endHeadDrag(true));
headsEl.addEventListener('pointercancel', () => endHeadDrag(false));
function dropOnLane(e, ti) {
  e.preventDefault();
  const it = dragItem; dragItem = null;
  if (!it) return;
  if (tracks[ti].locked) return say('That layer is locked.');
  const at = Math.max(0, xToTime(e)), hit = tracks[ti].clips.find(c => at >= c.start && at < end(c));
  it.add(ti, at, hit ? hit.id : sel, !!hit);
}
function showTrack(t) {  // scroll a layer into view, e.g. after adding a clip to it
  const lane = lanesEl.children[tracks.indexOf(t)];
  if (lane) lane.scrollIntoView({block: 'nearest'});
}
scroller.addEventListener('scroll', () => { headsEl.scrollTop = scroller.scrollTop; });
$('#grip').onpointerdown = e => {
  const g = e.target; g.setPointerCapture(e.pointerId);
  g.onpointermove = m => {
    document.body.style.setProperty('--tlh', Math.max(150, Math.min(innerHeight - 200, innerHeight - m.clientY)) + 'px');
    fitStage();
  };
  g.onpointerup = () => { g.onpointermove = null; renderTL(); };
};
async function loadPeaks(path) {
  if (peakWait.has(path)) return; peakWait.add(path);
  try { peaks[path] = await (await fetch('/peaks?path=' + encodeURIComponent(path))).json(); renderTL(); } catch (e) {}
}
function wave(c, px) {  // waveform picture for an audio clip, cached so dragging stays smooth
  const p = peaks[c.path]; if (!p) { loadPeaks(c.path); return null; }
  const w = Math.max(1, Math.min(Math.round(px), 4000)), key = [c.id, c.path, c.in, c.out, w, c.vol].join('|'), k = Math.min(2, c.vol ?? 1);
  let cv = waveCache.get(key);
  if (!cv) {
    cv = document.createElement('canvas'); cv.className = 'wave'; cv.width = w; cv.height = 40;  // bars from the bottom; full volume reaches the line
    const g = cv.getContext('2d'); g.fillStyle = c.type === 'audio' ? '#9fe9c6' : '#7f8cf0';
    for (let x = 0; x < w; x++) { const v = Math.min(40, (p[Math.floor((c.in + (x + .5) / w * (c.out - c.in)) * 40)] || 0) / 128 * 35 * k); g.fillRect(x, 40 - v, 1, Math.max(1, v)); }
    if (waveCache.size > 300) waveCache.clear();
    waveCache.set(key, cv);
  }
  return cv;
}
const volTop = v => v >= 1 ? 12 * (2 - Math.min(2, v)) : 12 + (1 - v) * 88;  // 0 dB near the top, silent at the bottom, louder above
const volAt = f => f <= .12 ? 2 - Math.max(0, f) / .12 : Math.max(0, 1 - (f - .12) / .88);
const dB = v => v <= 0.001 ? '-∞ dB' : (20 * Math.log10(v)).toFixed(2) + ' dB';
function volTip(e, v) {
  let t = document.getElementById('voltip'); if (!t) { t = document.createElement('div'); t.id = 'voltip'; document.body.append(t); }
  t.innerHTML = dB(v) + '<br>Volume'; t.style.left = e.clientX - t.offsetWidth / 2 + 'px'; t.style.top = e.clientY + 18 + 'px';
}
function clipEl(c) {
  const d = document.createElement('div');
  d.className = 'clip ' + c.type + (isPicked(c.id) ? ' sel' : ''); d.dataset.id = c.id;
  const px = Math.max(len(c) * pps, 6);
  d.style.left = c.start * pps + 'px'; d.style.width = px + 'px';
  const m = isMedia(c) && media.find(x => x.path === c.path);
  if (m && m.thumb) d.style.backgroundImage = `url(${m.thumb})`;
  if (c.type === 'text') d.style.backgroundImage = `url(${thumbURL(c)})`;
  if (hasSound(c)) {  // sound strip: waveform plus a line to drag for the volume
    if (c.type === 'video') d.classList.add('snd');
    const st = document.createElement('div'); st.className = 'strip';
    const cv = wave(c, px); if (cv) st.appendChild(cv);
    st.insertAdjacentHTML('beforeend', `<div class="vol" style="top:${volTop(c.vol ?? 1)}%" title="Drag up or down to change the volume"></div>`);
    d.appendChild(st);
  }
  if (c.fin && visual(c)) {
    d.insertAdjacentHTML('beforeend', `<div class="tri" style="width:${Math.min(px, c.fin * pps)}px" title="${TR_NAMES[c.tr || 'fade'] || 'Fade'}: double-click to change"></div>`);
    d.lastChild.ondblclick = e => { e.stopPropagation(); sel = c.id; renderTL(); if (!cfg.floats.animation) popOut('animation'); };
  }
  const nm = document.createElement('span'); nm.textContent = c.name; d.appendChild(nm);
  const s = document.createElement('small');
  s.textContent = fmt(len(c)) + (c.speed !== 1 ? ' · ' + c.speed + '×' : '') + (c.type === 'video' && !c.audio ? ' · no sound' : '');
  d.appendChild(s);
  for (const side of ['l', 'r']) d.appendChild(Object.assign(document.createElement('i'), {className: 'h ' + side, title: 'Drag to trim'}));
  const b = document.createElement('button'); b.className = 'x'; b.textContent = '✕'; b.title = 'Delete this clip';
  b.onpointerdown = e => e.stopPropagation(); b.onclick = e => { e.stopPropagation(); removeClip(c.id); }; d.appendChild(b);
  d.ondblclick = () => { sel = c.id; editSel(); renderTL(); };
  return d;
}

// ---------- mouse on the timeline ----------
const xToTime = e => (e.clientX - lanesEl.getBoundingClientRect().left) / pps;
function laneAt(y) {
  for (const l of lanesEl.querySelectorAll('.lane')) { const r = l.getBoundingClientRect(); if (y >= r.top && y < r.bottom) return +l.dataset.ti; }
  return null;
}
const edges = id => [0, T, ...markers.map(m => m.t), ...tracks.flatMap(t => t.clips.filter(c => c.id !== id).flatMap(c => [c.start, end(c)]))];
function snap(s, d, id) {  // stick to the red line, markers, and other clips' edges
  const th = 8 / pps;
  for (const p of edges(id)) {
    if (Math.abs(s - p) < th) return Math.max(0, p);
    if (p >= d - 1e-6 && Math.abs(s + d - p) < th) return Math.max(0, p - d);
  }
  return Math.max(0, s);
}
const snapPoint = (p, id) => edges(id).find(q => Math.abs(p - q) < 8 / pps) ?? p;
function trim(c, others, t, side) {
  if (side === 'l') {
    const prev = Math.max(0, ...others.filter(o => end(o) <= c.start + 1e-6).map(end));
    t = Math.min(Math.max(t, c.max == null ? prev : Math.max(prev, c.start - c.in / c.speed)), end(c) - 0.1);
    if (c.max == null) c.out = c.in + (end(c) - t);  // pictures and text have no source start: just change length
    else c.in += (t - c.start) * c.speed;
    c.start = t;
  } else {
    const next = Math.min(Infinity, ...others.filter(o => o.start >= end(c) - 1e-6).map(o => o.start));
    t = Math.max(Math.min(t, c.max == null ? next : Math.min(next, c.start + (c.max - c.in) / c.speed)), c.start + 0.1);
    c.out = c.in + (t - c.start) * c.speed;
  }
  clampFades(c);
}
scroller.addEventListener('pointerdown', e => {
  if (e.button !== 0 || e.target.closest('#knob')) return;
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();  // keyboard shortcuts work again
  scroller.setPointerCapture(e.pointerId);
  const el = e.target.closest('.clip'), f = el && findClip(+el.dataset.id);
  if (f && !f.t.locked) {
    const vl = e.target.closest('.vol');
    if (vl) { e.preventDefault(); sel = f.c.id; picked.clear(); drag = {kind: 'vol', id: f.c.id, box: vl.parentElement.getBoundingClientRect(), moved: false}; volTip(e, f.c.vol ?? 1); return; }
    const h = e.target.closest('.h');
    drag = {kind: h ? 'trim' : 'clip', side: h && (h.classList.contains('l') ? 'l' : 'r'), id: f.c.id, x0: e.clientX, y0: e.clientY, off: xToTime(e) - f.c.start, moved: false};
    return;
  }
  e.preventDefault(); pause();
  if (!e.target.closest('#ruler,#playhead')) { drag = {kind: 'box', x0: e.clientX, y0: e.clientY, add: e.ctrlKey || e.metaKey || e.shiftKey, moved: false}; return; }
  drag = {kind: 'scrub'}; if (sel != null) { sel = null; renderTL(); } seekTo(xToTime(e));
});
scroller.addEventListener('pointermove', e => {
  if (!drag) return;
  if (drag.kind === 'scrub') return seekTo(xToTime(e));
  if (drag.kind === 'vol') {
    const f = findClip(drag.id), b = drag.box;
    if (!drag.moved) { drag.moved = true; snapshot(); }
    let v = Math.round(volAt((e.clientY - b.top) / b.height) * 100) / 100; if (Math.abs(v - 1) < .04) v = 1;
    f.c.vol = v; volTip(e, v); const ln = scroller.querySelector(`.clip[data-id="${f.c.id}"] .vol`); if (ln) ln.style.top = volTop(v) + '%';
    return;
  }
  if (drag.kind === 'box') {  // draw the box; clips it touches get picked
    if (!drag.moved && Math.abs(e.clientX - drag.x0) + Math.abs(e.clientY - drag.y0) < 4) return;
    drag.moved = true;
    const l = Math.min(e.clientX, drag.x0), r = Math.max(e.clientX, drag.x0), t = Math.min(e.clientY, drag.y0), b = Math.max(e.clientY, drag.y0), lr = lanesEl.getBoundingClientRect();
    let mq = document.getElementById('mq'); if (!mq) { mq = document.createElement('div'); mq.id = 'mq'; lanesEl.append(mq); }
    Object.assign(mq.style, {left: l - lr.left + 'px', top: t - lr.top + 'px', width: r - l + 'px', height: b - t + 'px'});
    const ids = [...lanesEl.querySelectorAll('.clip')].filter(el => { const q = el.getBoundingClientRect(); return q.left < r && q.right > l && q.top < b && q.bottom > t; })
      .map(el => +el.dataset.id).filter(id => !findClip(id).t.locked);
    drag.ids = ids;
    lanesEl.querySelectorAll('.clip').forEach(el => el.classList.toggle('sel', ids.includes(+el.dataset.id) || drag.add && isPicked(+el.dataset.id)));
    return;
  }
  if (!drag.moved) { if (Math.abs(e.clientX - drag.x0) + Math.abs(e.clientY - drag.y0) < 4) return; drag.moved = true; snapshot(); }
  const f = findClip(drag.id);
  if (drag.kind === 'trim') { trim(f.c, f.t.clips.filter(o => o !== f.c), snapPoint(xToTime(e), f.c.id), drag.side); return renderTL(); }
  f.c.start = snap(xToTime(e) - drag.off, len(f.c), f.c.id);
  const ti = laneAt(e.clientY);
  if (ti != null && tracks[ti] !== f.t && !tracks[ti].locked && accepts(tracks[ti], f.c.type)) { f.t.clips.splice(f.i, 1); tracks[ti].clips.push(f.c); }
  renderTL();
});
scroller.addEventListener('pointerup', e => {
  if (drag && drag.kind === 'vol') { const t = document.getElementById('voltip'); if (t) t.remove(); if (drag.moved) { editing = false; dirty = true; renderTL(); renderProps(); } drag = null; return; }
  if (drag && drag.kind === 'box') {
    const mq = document.getElementById('mq'); if (mq) mq.remove();
    if (!drag.moved && sel != null) { sel = null; renderTL(); }  // a plain click on empty space only deselects
    else { const ids = [...new Set([...(drag.add ? selIds() : []), ...(drag.ids || [])])]; picked = new Set(ids); sel = ids.length ? ids[ids.length - 1] : null; renderTL(); if (ids.length > 1) say(ids.length + ' clips selected.'); }
    drag = null; return;
  }
  if (drag && drag.kind !== 'scrub') {
    const f = findClip(drag.id);
    if (drag.moved && drag.kind === 'clip') f.c.start = placeAt(f.t, f.c.start, len(f.c), f.c.id);  // no overlaps on a layer
    if (!drag.moved) { pickClip(drag.id, e.ctrlKey || e.metaKey || e.shiftKey); pause(); }
    renderTL(); seekTo(T);
  }
  drag = null;
});
function zoomBy(f) { pps = Math.max(5, Math.min(300, pps * f)); $('#zoom').value = pps; renderTL(); }
scroller.addEventListener('contextmenu', e => {
  const el = e.target.closest('.clip'), f = el && findClip(+el.dataset.id);
  if (f) { if (!isPicked(f.c.id)) { pickClip(f.c.id, false); renderTL(); } return clipMenu(e); }
  const ti = laneAt(e.clientY), t = tracks[ti], at = Math.max(0, xToTime(e));
  if (!t) return e.preventDefault();
  showMenu(e, [['Paste here', 'Ctrl+V', () => { seekTo(at); insertCopy(JSON.parse(clipboard), at, t); }, !!clipboard && accepts(t, JSON.parse(clipboard).type)],
               ['Close all gaps on this layer', '', () => closeGaps(t.clips.map(c => c.id)), t.clips.length > 0],
               ['Select all on this layer', '', () => selectAll(t), t.clips.length > 0], ['Select all', 'Ctrl+A', () => selectAll()]]);
});
$('#zoom').oninput = e => { pps = +e.target.value; renderTL(); };
$('#canvas').onchange = e => {
  canvasPreset = e.target.value; const p = PRESETS[canvasPreset];
  proj = p ? {w: p[0], h: p[1]} : autoCanvas(); dirty = true; fitStage();
};
window.onresize = () => { renderTL(); fitStage(); };
document.addEventListener('pointerdown', e => { if (!e.target.closest('#ctx')) hideCtx(); }, true);
document.addEventListener('contextmenu', e => { if (!e.defaultPrevented && !e.target.closest('input,textarea,[contenteditable]')) e.preventDefault(); });
window.onbeforeunload = e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } };
document.onkeydown = e => {
  const tg = e.target, k = e.key.toLowerCase();
  if (/^F([1-9]|1[0-2])$/.test(e.key) || (e.ctrlKey || e.metaKey) && (/^[prfghjunt=+\-0]$/.test(k) || e.shiftKey && /^[ijc]$/.test(k))) e.preventDefault();  // an app, not a browser: no reload, print, find, zoom or dev tools
  if ($('#ask').style.display === 'flex') { if (e.key === 'Escape') answerAsk('cancel'); return; }
  if ($('#resAsk').style.display === 'flex') { if (e.key === 'Escape') answerResAsk(false); return; }
  if ($('#recov').style.display === 'flex') { if (e.key === 'Escape') answerRecover(false); return; }
  if ($('#extDlg').style.display === 'flex') { if (e.key === 'Escape') $('#extDlg').style.display = 'none'; return; }
  if ($('#busy').style.display === 'flex') { if (e.key === 'Escape') cancelExport(); return; }
  if ($('#dlg').style.display === 'flex') { if (e.key === 'Escape') $('#dlg').style.display = 'none'; return; }
  if ($('#done').style.display === 'flex') { if (e.key === 'Escape' || e.key === 'Enter') $('#done').style.display = 'none'; return; }
  if ((e.ctrlKey || e.metaKey) && k === 'w') { e.preventDefault(); return closeApp(); }
  if ((e.ctrlKey || e.metaKey) && (k === 's' || k === 'o' || k === 'e')) { e.preventDefault(); return k === 's' ? saveProject() : k === 'o' ? openProject() : openExport(); }  // even while typing
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(tg.tagName) && tg.type !== 'range' && tg.type !== 'checkbox' || tg.isContentEditable) return;
  if ((e.ctrlKey || e.metaKey) && e.altKey) {
    const fn = {arrowright: () => rotateSel(90), arrowleft: () => rotateSel(-90), d: detachSel}[k];
    if (fn) { e.preventDefault(); fn(); }
    return;
  }
  if (e.altKey && !e.key.startsWith('Arrow')) {
    const fn = {e: () => editSel(), c: startCrop, '[': () => trimToLine('l'), ']': () => trimToLine('r'), delete: closeGapSel, backspace: closeGapSel}[k];
    if (fn) { e.preventDefault(); fn(); }
    return;
  }
  if (e.shiftKey && e.key === 'Delete') return rippleDelete();
  if (e.ctrlKey || e.metaKey) {
    const fn = e.shiftKey ? {m: muteSel}[k] : {z: undo, y: redo, c: copySel, v: pasteClip, d: duplicateSel, x: cutSel, a: () => selectAll(), r: () => editSel('speed')}[k];
    if (e.shiftKey && k === 'z') { e.preventDefault(); return redo(); }
    if (fn) { e.preventDefault(); fn(); }
    return;
  }
  if (e.key === 'Escape') { hideCtx(); if (headDrag) return endHeadDrag(false); if (cropMode) { cropMode = false; renderProps(); } else if (sel != null) { sel = null; renderTL(); } return; }
  if (e.altKey && e.key.startsWith('Arrow')) { e.preventDefault(); const n = e.shiftKey ? 10 : 1; return nudge({ArrowLeft: -n, ArrowRight: n}[e.key] || 0, {ArrowUp: -n, ArrowDown: n}[e.key] || 0); }
  if (e.shiftKey && k === 'z') return fitTimeline();
  if (e.code === 'Space') { e.preventDefault(); togglePlay(); }
  else if (k === 's') split();
  else if (k === 'm') addMarker();
  else if (e.key === '[') jumpMarker(-1);
  else if (e.key === ']') jumpMarker(1);
  else if (e.key === 'Delete' || e.key === 'Backspace') removeSel();
  else if (e.key === 'ArrowLeft') seekTo(T - (e.shiftKey ? 5 : 1));
  else if (e.key === 'ArrowRight') seekTo(T + (e.shiftKey ? 5 : 1));
  else if (e.key === ',') stepFrame(-1);
  else if (e.key === '.') stepFrame(1);
};

// ---------- project files ----------
// "save changes?" box (Cancel / Yes / No): then() runs after saving or after No; Cancel does nothing
function askSave(then) {
  if (!dirty) return then();
  askSave.then = then; $('#askname').textContent = projName; $('#ask').style.display = 'flex'; $('#ask .primary').focus();
}
async function answerAsk(a) {
  $('#ask').style.display = 'none';
  if (a === 'cancel') return;
  if (a === 'yes' && !await saveProject()) return;  // save window closed without saving: stay
  askSave.then();
}
function closeApp() { askSave(async () => { dirty = false; clearTimeout(scheduleAutoSave.h); await post('/autosave', {clear: true}); if (!(await post('/quit')).ok) { window.close(); setTimeout(() => say('Close the window with its ✕ at the top right.'), 400); } }); }
const projectPayload = () => ({app: 'video-editor', version: 2, canvas: canvasPreset, proj, nid, tracks, markers,
  media: media.map(m => ({path: m.path, type: m.type, audio: m.audio, fps: m.fps || 0}))});
function scheduleAutoSave() {
  clearTimeout(scheduleAutoSave.h);
  if (!dirty) return;
  scheduleAutoSave.h = setTimeout(() => { if (dirty) post('/autosave', {project: projectPayload()}).catch(() => {}); }, 2500);
}
function newProject() {
  if (dirty) return askSave(() => { dirty = false; newProject(); });
  for (const [id, el] of els) dropEl(id, el);
  media = []; tracks = [newTrack('video'), newTrack('audio')]; markers = []; proj = null; canvasPreset = 'auto'; $('#canvas').value = 'auto';
  $('#ename').value = ''; hist = []; future = []; sel = null; dirty = false; propsFor = undefined; projName = 'Untitled'; nid = 1;
  clearTimeout(scheduleAutoSave.h); post('/autosave', {clear: true});
  renderLib(); renderTL(); fitStage(); seekTo(0);
}
async function saveProject() {
  const r = await post('/save_project', {project: projectPayload()});
  if (r.error) alert(r.error);
  else if (r.out) { dirty = false; clearTimeout(scheduleAutoSave.h); post('/autosave', {clear: true}); projName = r.out.split(/[\\/]/).pop().replace(/\.vep$/i, ''); $('#ename').value = ''; say('Project saved: ' + r.out.split(/[\\/]/).pop()); return true; }
  return false;
}
function applyLoadedProject(p, missing, name, keepDirty = false) {
  const gone = new Set(missing || []);
  for (const [id, el] of els) dropEl(id, el);
  media = (p.media || []).filter(x => !gone.has(x.path)).map(x => ({path: x.path, type: x.type, audio: !!x.audio, fps: +x.fps || 0, name: x.path.split(/[\\/]/).pop(), dur: 0, thumb: '', ok: null}));
  media.forEach(m => loadInfo(m));
  tracks = (p.tracks || []).map(t => ({...newTrack(t.kind === 'audio' ? 'audio' : 'video'), hidden: !!t.hidden, muted: !!t.muted, locked: !!t.locked,
    ...(t.kind !== 'audio' && ROLES[t.role] ? {role: t.role} : {}),
    clips: (t.clips || []).filter(c => c.type === 'text' || c.type === 'fx' || c.type === 'grid' || c.type === 'tr' || !gone.has(c.path)).map(c => ({...D, ...c}))}));
  if (!tracks.length) tracks = [newTrack('video'), newTrack('audio')];
  markers = Array.isArray(p.markers) ? p.markers.filter(x => Number.isFinite(+x.t)).map(x => ({id: +x.id || nid++, t: Math.max(0, +x.t), label: String(x.label || 'Marker')})) : [];
  canvasPreset = PRESETS[p.canvas] ? p.canvas : 'auto'; $('#canvas').value = canvasPreset; proj = p.proj || null;
  nid = Math.max(+p.nid || 1, 1 + Math.max(0, ...tracks.flatMap(t => t.clips.map(c => c.id)), ...markers.map(m => m.id)));
  $('#ename').value = ''; hist = []; future = []; sel = null; dirty = keepDirty; propsFor = undefined; projName = name || 'Project';
  renderLib(); renderTL(); fitStage(); seekTo(0);
}
async function openProject() {
  if (dirty) return askSave(() => { dirty = false; openProject(); });
  const r = await post('/open_project');
  if (r.error) return alert(r.error);
  if (!r.project) return;
  clearTimeout(scheduleAutoSave.h); post('/autosave', {clear: true});
  applyLoadedProject(r.project, r.missing, r.name || 'Project');
  if (r.missing.length) alert('Project opened, but these files are missing (moved or deleted), so their clips were left out:\n\n' + r.missing.join('\n'));
  else say('Project opened.');
}
function answerRecover(yes) {
  $('#recov').style.display = 'none';
  const r = pendingRecov; pendingRecov = null;
  if (!yes || !r?.project) { post('/autosave', {clear: true}); return; }
  applyLoadedProject(r.project, r.missing, 'Recovered', true);
  say('Auto-saved project recovered.');
}

// ---------- export ----------
const even = v => Math.round(v / 2) * 2;
const FMTS = [['mp4', 'MP4'], ['wmv', 'WMV'], ['hevc', 'HEVC'], ['avi', 'AVI'], ['mov', 'MOV'], ['f4v', 'F4V'], ['mkv', 'MKV'], ['ts', 'TS'],
              ['3gp', '3GP'], ['mpeg2', 'MPEG-2'], ['webm', 'WEBM'], ['gif', 'GIF'], ['mp3', 'MP3']];
let efmt = 'mp4', gpuPref = null;
$('#gpu').onchange = () => { gpuPref = $('#gpu').checked; };
function gpuLabelFor(enc) {
  if (!enc) return '';
  if (enc.includes('nvenc')) return 'NVIDIA NVENC';
  if (enc.includes('amf')) return 'AMD AMF';
  if (enc.includes('qsv')) return 'Intel Quick Sync';
  if (enc.includes('videotoolbox')) return 'Apple VideoToolbox';
  return 'Hardware encoder';
}
function updateGpuUI() {
  const codecs = info.gpu_codecs || (info.gpu ? {h264: 'hw', hevc: 'hw'} : {});
  const devs = info.gpu_devices || [], names = info.gpu_names || {};
  const hasAny = Object.keys(codecs).length > 0;
  const primary = names.h264 || names.hevc || devs[0] || '';
  const h26xFmt = ['mp4', 'hevc', 'mov', 'mkv', 'f4v', 'ts', '3gp'].includes(efmt);
  const need = efmt === 'hevc' ? 'hevc' : 'h264';
  const enc = h26xFmt ? codecs[need] : '';
  const canGpu = !!enc;
  $('#gpu').disabled = !canGpu;
  $('#gpu').checked = canGpu ? (gpuPref ?? true) : false;
  if (!info.gpu_ready && !hasAny) {
    $('#gpuText').textContent = primary ? `Checking ${primary}…` : 'Detecting graphics card…';
  } else if (!hasAny) {
    $('#gpuText').textContent = primary
      ? `${primary} detected — hardware encoding isn’t supported on this GPU (using CPU)`
      : 'No compatible graphics card detected — using CPU';
  } else if (!h26xFmt) {
    const g = primary || gpuLabelFor(codecs.h264 || codecs.hevc);
    $('#gpuText').textContent = `${g} detected — GPU speed-up is available for MP4, HEVC, MOV & MKV`;
  } else if (!enc) {
    const g = primary || gpuLabelFor(codecs.h264 || codecs.hevc);
    $('#gpuText').textContent = `${g} detected — ${efmt.toUpperCase()} hardware encoding isn’t supported (use MP4)`;
  } else {
    const g = names[need] || primary || gpuLabelFor(enc);
    $('#gpuText').textContent = `Use ${g} (faster)`;
  }
  const tipParts = [];
  if (devs.length) tipParts.push('Detected GPU: ' + devs.join(', '));
  if (enc) tipParts.push('Encoder: ' + enc);
  else if (info.gpu_ready) tipParts.push('Encoder: CPU (software)');
  $('#gpuLabel').title = tipParts.join(' · ');
}
function refreshGpu() {
  if (info.gpu_ready || refreshGpu._p) return;
  refreshGpu._p = fetch('/gpu').then(r => r.json()).then(g => {
    Object.assign(info, {gpu: g.gpu, gpu_codecs: g.gpu_codecs, gpu_devices: g.gpu_devices, gpu_names: g.gpu_names, gpu_ready: true});
    updateGpuUI();
  }).finally(() => { refreshGpu._p = null; });
}
const tracksForServer = () => tracks.filter(t => t.role !== 'splits').map(t => ({kind: t.kind, hidden: t.hidden, muted: t.muted,
  clips: t.clips.flatMap(c => c.type === 'text' ? [{...c, png: textURL(c)}] : gridPieces(c, t))}));
function applyPreset(pre) {
  if (!pre) return updateEstimate();
  if (efmt !== 'mp4') { efmt = 'mp4'; return openExport(pre); }
  if (pre === 'yt1080') { $('#size').value = 0; $('#efps').value = 0; $('#equal').value = 0; }
  else if (pre === 'yt1440') { $('#size').value = 0; $('#efps').value = 60; $('#equal').value = 0; }
  else if (pre === 'shorts') { $('#size').value = 0; $('#efps').value = 60; $('#equal').value = 1; $('#keep').checked = false; }
  else if (pre === 'discord25') {
    const sOpt = [...$('#size').options].find(o => +o.value === 720) || [...$('#size').options].find(o => +o.value && +o.value <= 720) || $('#size').options[0];
    $('#size').value = sOpt.value; $('#efps').value = 30; $('#equal').value = 2; $('#keep').checked = false;
  }
  updateEstimate();
}
function openExport(pre) {
  if (!total()) return say('Add something to the timeline first.');
  pause();
  const box = $('#fmts'); box.innerHTML = '';
  for (const [k, n] of FMTS) { const b = document.createElement('button'); b.textContent = n; b.className = k === efmt ? 'on' : ''; b.onclick = () => { efmt = k; $('#epreset').value = ''; openExport(); }; box.append(b); }
  const {w, h} = canvasSize(), s = Math.min(w, h), size = $('#size'), old = size.value;
  size.innerHTML = ''; size.add(new Option(`Same as project (${w}×${h})`, 0));
  for (const v of [4320, 2160, 1440, 1080, 720, 480, 360, 240]) if (v !== s) {
    const tag = v === 4320 ? '4320p (8K)' : v === 2160 ? '2160p (4K)' : v === 1440 ? '1440p (2K)' : v + 'p';
    size.add(new Option(`${tag} (${even(w * v / s)}×${even(h * v / s)})`, v));
  }
  size.value = efmt === 'gif' && !old ? ([...size.options].find(o => +o.value && +o.value <= 480) || size.options[0]).value : old || 0;
  if (![...size.options].some(o => o.value === size.value)) size.value = 0;
  const f = $('#efps'); if (!f.options.length) { f.add(new Option('Same as the video', 0)); for (const v of [24, 25, 30, 50, 60]) f.add(new Option(v + ' fps', v)); }
  if (!$('#ename').value) $('#ename').value = projName === 'Untitled' ? 'My Video' : projName;
  $('#edir').textContent = info.outdir; $('#edir').title = info.outdir;
  const audioOnly = efmt === 'mp3';
  $('#fpre').style.display = audioOnly || efmt === 'gif' ? 'none' : '';
  for (const id of ['#fres', '#ffps', '#fq']) $(id).style.display = audioOnly ? 'none' : '';
  $('#fq').style.display = audioOnly || efmt === 'gif' ? 'none' : '';
  $('#fkeep').style.display = ['mp4', 'mov', 'mkv'].includes(efmt) ? '' : 'none';
  if (!info.gpu_ready) refreshGpu();
  updateGpuUI();
  $('#gpuLabel').style.visibility = audioOnly || efmt === 'gif' ? 'hidden' : '';
  $('#ewarnInfo').style.display = 'none';
  if (typeof pre === 'string') { $('#epreset').value = pre; applyPreset(pre); }
  else { $('#epreset').value = ''; updateEstimate(); }
  $('#dlg').style.display = 'flex';
}
function presetDims() {
  const pre = $('#epreset')?.value;
  if (pre === 'yt1080') return [1920, 1080];
  if (pre === 'yt1440') return [2560, 1440];
  if (pre === 'shorts') return [1080, 1920];
  return null;
}
function exportSize() {
  const pd = presetDims();
  if (pd) return pd;
  const {w, h} = canvasSize(), v = +$('#size').value, s = Math.min(w, h);
  return v ? [even(w * v / s), even(h * v / s)] : [w, h];
}
function resInfo(ew, eh) {  // check timeline videos and images against export dimensions ew x eh
  const vs = tracks.flatMap(t => t.hidden ? [] : t.clips).filter(c => (c.type === 'video' || c.type === 'image') && c.w && c.h);
  if (!vs.length) return null;
  const uniq = [...new Set(vs.map(c => c.w + '×' + c.h))];
  const up = vs.filter(c => {
    const sw = (c.rot || 0) % 180 ? c.h : c.w, sh = (c.rot || 0) % 180 ? c.w : c.h;
    return Math.min((ew * (c.scale ?? 1)) / sw, (eh * (c.scale ?? 1)) / sh) > 1.01;
  });
  return up.length || uniq.length > 1 || vs.some(c => c.w !== ew || c.h !== eh) ? {uniq, up, hasImg: vs.some(c => c.type === 'image')} : null;
}
function updateResWarn() {
  const el = $('#ewarn');
  if (efmt === 'mp3') { el.style.display = 'none'; return; }
  const [ew, eh] = exportSize(), r = resInfo(ew, eh);
  if (!r) { el.style.display = 'none'; return; }
  el.style.display = 'block';
  const txt = $('#ewarnTxt'), noun = r.hasImg ? 'media' : 'video';
  if (r.up.length) {
    el.className = 'ewarn';
    const tip = $('#size').options.length > 1 ? ' Pick a lower Resolution above to avoid upscaling.' : '';
    txt.textContent = (r.uniq.length > 1
      ? `⚠ Mixed ${noun} resolutions (${r.uniq.join(', ')}). Clips smaller than ${ew}×${eh} will be upscaled (looks softer, adds no real detail).`
      : `⚠ Media (${r.uniq[0]}) is smaller than ${ew}×${eh} and will be upscaled (looks softer, adds no real detail).`) + tip;
  } else {
    el.className = 'ewarn info';
    txt.textContent = r.uniq.length > 1
      ? `ℹ Mixed ${noun} resolutions (${r.uniq.join(', ')}). Larger clips will be scaled down to ${ew}×${eh} (no upscaling).`
      : `ℹ Media (${r.uniq[0]}) is larger than ${ew}×${eh} and will be scaled down to fit.`;
  }
}
function updateEstimate() {
  const [w, h] = exportSize(), d = total(), q = +$('#equal').value, fps = +$('#efps').value || projFps();
  const bpp = [.12, .07, .045][q] * ({hevc: .6, webm: .7, avi: 1.6, mpeg2: 1.8, '3gp': 1}[efmt] || 1);
  let mb = (w * h * fps * bpp + 192000) * d / 8 / 1e6;
  if (efmt === 'mp3') mb = 190000 * d / 8 / 1e6;
  if (efmt === 'wmv') mb = ([12, 8, 4][q] * 1e6 + 192000) * d / 8 / 1e6;
  if (efmt === 'gif') mb = w * h * Math.min(fps, 15) * d * .12 / 1e6;
  if ($('#epreset').value === 'discord25') mb = Math.min(mb, 24.0);
  $('#esize').textContent = 'about ' + (mb < 1 ? mb.toFixed(1) : Math.round(mb)) + ' MB';
  $('#edur').textContent = tc(d).slice(0, 8);
  updateResWarn();
}
$('#epreset').onchange = e => applyPreset(e.target.value);
for (const id of ['#size', '#efps', '#equal']) $(id).onchange = () => { $('#epreset').value = ''; updateEstimate(); };
async function pickOutDir() { const r = await post('/out_folder'); if (r.outdir) { info.outdir = r.outdir; $('#edir').textContent = r.outdir; } }
async function cancelExport() {
  $('#cancelExpBtn').disabled = true;
  $('#busyMsg').textContent = 'Cancelling…';
  await post('/cancel_export');
}
async function runExport() {
  $('#dlg').style.display = 'none';
  const {w, h} = canvasSize(), pd = presetDims(), pre = $('#epreset').value;
  $('#cancelExpBtn').disabled = false;
  $('#busyMsg').textContent = 'Exporting…'; $('#pfill').style.width = '0'; $('#eta').textContent = '';
  $('#busy').style.display = 'flex';
  let t0 = 0;
  const poll = setInterval(async () => {
    const p = await (await fetch('/progress')).json();
    if (!p.active) return;
    if (!t0) t0 = performance.now();
    $('#busyMsg').textContent = 'Exporting… ' + Math.floor(p.p * 100) + '%';
    $('#pfill').style.width = p.p * 100 + '%';
    const left = p.p > 0.02 ? (performance.now() - t0) / 1000 * (1 - p.p) / p.p : null;
    $('#eta').textContent = left == null ? 'Working out how long this takes…' : 'About ' + (left < 60 ? Math.ceil(left) + (Math.ceil(left) === 1 ? ' second' : ' seconds') : Math.ceil(left / 60) + ' min') + ' left';
  }, 500);
  try {
    const r = await post('/export', {tracks: tracksForServer(), w, h, auto: canvasPreset === 'auto', fmt: efmt, name: $('#ename').value,
      exact: !$('#keep').checked, short: +$('#size').value, fps: +$('#efps').value, quality: +$('#equal').value, gpu: $('#gpu').checked,
      out_w: pd ? pd[0] : 0, out_h: pd ? pd[1] : 0, max_mb: pre === 'discord25' ? 23.5 : 0});
    if (r.cancelled) say('Export cancelled.');
    else if (r.error) alert('Export failed:\n\n' + r.error);
    else if (r.out) {
      lastOut = r.out;
      $('#doneMsg').textContent = r.out + (r.copy ? '\n\nCopied with no quality loss.' : r.note ? '\n\n' + r.note : '');
      $('#doneMsg').style.whiteSpace = 'pre-wrap'; $('#done').style.display = 'flex';
    }
  } finally { clearInterval(poll); $('#busy').style.display = 'none'; }
}
function revealOut() { post('/reveal', {path: lastOut}); $('#done').style.display = 'none'; }
async function takeSnapshot() {
  if (!total()) return say('Add something to the timeline first.');
  pause(); say('Saving a picture of this frame…');
  const {w, h} = canvasSize(), r = await post('/snapshot', {tracks: tracksForServer(), w, h, t: T});
  if (r.error) return alert('Snapshot failed:\n\n' + r.error);
  const m = {path: r.out, type: 'image', audio: false, name: r.out.split(/[\\/]/).pop(), dur: 0, thumb: '', ok: null};
  media.push(m); loadInfo(m);
  say('Snapshot saved to ' + r.out + ' and added to Project media.');
}

function openExtDlg() {
  const st = $('#ffStatus');
  st.textContent = info.ffmpeg_ok ? 'Ready (' + (info.ffmpeg_path || 'found') + ')' : 'Not installed (click Download below)';
  st.style.color = info.ffmpeg_ok ? 'var(--acc)' : '#fbbf24';
  $('#extDlg').style.display = 'flex';
}
function openExtUrl(u) { post('/open_url', {url: u}); }
async function dlFfmpeg() {
  const b = $('#ffDlBtn'); b.disabled = true; b.textContent = 'Downloading FFmpeg…';
  try {
    const r = await post('/download_ffmpeg');
    if (r.error) return alert('Download failed:\n\n' + r.error);
    Object.assign(info, {ffmpeg_ok: true, ffmpeg_path: r.path, gpu: r.gpu, gpu_codecs: r.gpu_codecs, gpu_devices: r.gpu_devices, gpu_names: r.gpu_names, gpu_ready: true});
    updateGpuUI(); openExtDlg(); say('FFmpeg installed and ready!');
  } finally { b.disabled = false; b.textContent = 'Download FFmpeg automatically'; }
}
async function locateFfmpeg() {
  const r = await post('/pick_ffmpeg');
  if (r.ok) {
    Object.assign(info, {ffmpeg_ok: true, ffmpeg_path: r.path, gpu: r.gpu, gpu_codecs: r.gpu_codecs, gpu_devices: r.gpu_devices, gpu_names: r.gpu_names, gpu_ready: true});
    updateGpuUI(); openExtDlg(); say('FFmpeg linked: ' + r.path);
  }
}

fetch('/info').then(r => r.json()).then(i => { info = i; if (!i.gpu_ready) refreshGpu(); updateGpuUI(); setTransitions(i.transitions); renderLib(); renderProps(); if (!i.ffmpeg_ok) openExtDlg(); });
post('/settings', {}).then(r => { cfg = {...cfg, ...r}; if (!Array.isArray(cfg.favs)) cfg.favs = []; if (![25, 50, 75, 100, 150, 200].includes(cfg.per)) cfg.per = 50;
                                  renderLib(); renderFloats(); });
post('/autosave', {check: true}).then(r => { if (r.has && !tracks.some(t => t.clips.length) && !media.length) { pendingRecov = r; $('#recov').style.display = 'flex'; } });
loadPacks();
renderTabs(); renderLib(); renderTL(); fitStage(); tick();
</script></body></html>"""


# ---------------------------------------------------------------- self test

def selftest(result_file=None):
    d = tempfile.mkdtemp()
    p = {n: os.path.join(d, n) for n in ("a.mp4", "b.mp4", "pic.png", "music.wav", "copy.mp4", "layers.mp4",
                                         "fx.mp4", "small.mp4", "sound.mp3", "look.mp4")}
    run(["-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=25", "-f", "lavfi", "-i", "sine=duration=6",
         "-c:v", "libx264", "-g", "25", "-c:a", "aac", "-shortest", p["a.mp4"]])
    run(["-f", "lavfi", "-i", "testsrc=duration=4:size=640x360:rate=30", "-c:v", "libx264", p["b.mp4"]])  # no sound
    run(["-f", "lavfi", "-i", "testsrc=size=100x80", "-frames:v", "1", p["pic.png"]])
    run(["-f", "lavfi", "-i", "sine=frequency=880:duration=3", p["music.wav"]])
    ALLOWED.update(p.values())
    V = lambda path, s, i, o, audio=True, **kw: {**DEFAULTS, "path": path, "type": "video", "start": s, "in": i, "out": o, "audio": audio, **kw}
    A = lambda path, s, i, o, **kw: {**DEFAULTS, "path": path, "type": "audio", "start": s, "in": i, "out": o, **kw}
    clean = lambda tracks: clean_tracks(tracks, d)
    vol = lambda path: float(find(r"mean_volume: (-?[\d.]+)", ff(["-ss", "0.3", "-t", "1.4", "-i", path, "-af", "volumedetect", "-f", "null", "-"]).stderr))

    # 1. plain cut + join of one video keeps the lossless copy path; any effect turns it off
    simple = clean([{"kind": "video", "clips": [V(p["a.mp4"], 0, 1, 3), V(p["a.mp4"], 2, 4, 6)]}])
    copy, infos, _ = plan(simple, False, 320, 240)
    assert copy
    export(simple, copy, infos, 320, 240, p["copy.mp4"])
    assert abs(duration(p["copy.mp4"]) - 4) < 0.6, duration(p["copy.mp4"])
    assert not plan(clean([{"kind": "video", "clips": [V(p["a.mp4"], 0, 1, 3, vol=.5)]}]), False, 320, 240)[0]
    assert not plan(simple, False, 1080, 1920)[0]  # different canvas needs a re-encode

    # 2. picture on an upper layer, a gap, detached audio and music on audio layers
    layered = clean([{"kind": "video", "clips": [{"path": p["pic.png"], "type": "image", "start": 1, "in": 0, "out": 2}]},
                     {"kind": "video", "clips": [V(p["a.mp4"], 0, 0, 2, audio=False), V(p["b.mp4"], 3, 1, 3)]},
                     {"kind": "audio", "clips": [A(p["a.mp4"], 0, 0, 2), A(p["music.wav"], 2, 0, 3)]}])
    copy, infos, note = plan(layered, False)
    assert not copy and note
    export(layered, copy, infos, 320, 240, p["layers.mp4"])
    assert abs(duration(p["layers.mp4"]) - 5) < 0.2, duration(p["layers.mp4"])
    assert probe(p["layers.mp4"])["a"] and probe(p["layers.mp4"])["size"] == "320x240"
    assert PROGRESS["p"] > 0.9, PROGRESS
    # mixing must not turn the sound down (amix halves volume unless normalize=0)
    assert abs(vol(p["layers.mp4"]) - vol(p["a.mp4"])) < 1.5, (vol(p["layers.mp4"]), vol(p["a.mp4"]))

    # 3. 2x speed halves the length; 50% volume is about -6 dB
    fast = clean([{"kind": "video", "clips": [V(p["a.mp4"], 0, 0, 4, speed=2, vol=.5)]}])
    export(fast, False, plan(fast, False)[1], 320, 240, p["fx.mp4"])
    assert abs(duration(p["fx.mp4"]) - 2) < 0.2, duration(p["fx.mp4"])
    assert abs(vol(p["fx.mp4"]) - vol(p["a.mp4"]) + 6) < 1.5, (vol(p["fx.mp4"]), vol(p["a.mp4"]))

    # 4. crop, rotate, size, position, colour, fades and a text picture, then a smaller export size
    with open(p["pic.png"], "rb") as f:
        png = "data:image/png;base64," + base64.b64encode(f.read()).decode()
    look = clean([{"kind": "video", "clips": [{"type": "text", "png": png, "start": 0, "in": 0, "out": 2, "fin": .5}]},
                  {"kind": "video", "clips": [V(p["b.mp4"], 0, 0, 2, x=.25, y=-.1, scale=.5, cl=.1, cr=.1, rot=90,
                                                bri=1.5, con=1.2, sat=0, fin=.5, fout=.5, temp=.5, blur=3)]}])
    assert look[0]["clips"][0]["type"] == "image" and look[0]["clips"][0]["path"].startswith(d)
    export(look, False, plan(look, False)[1], 640, 360, p["look.mp4"])
    assert abs(duration(p["look.mp4"]) - 2) < 0.2 and probe(p["look.mp4"])["size"] == "640x360"
    export(look, False, plan(look, False)[1], 640, 360, p["small.mp4"], short=240)
    assert probe(p["small.mp4"])["size"] == "426x240", probe(p["small.mp4"])

    # 5. audio-only export has sound and no picture
    export(layered, False, plan(layered, True)[1], 320, 240, p["sound.mp3"], audio_only=True)
    assert probe(p["sound.mp3"])["a"] == "mp3" and not probe(p["sound.mp3"])["v"]

    # 6. muted layers lose their sound; hidden video layers keep only their sound
    assert not clean([{"kind": "video", "muted": True, "clips": [V(p["a.mp4"], 0, 0, 2)]}])[0]["clips"][0]["audio"]
    assert clean([{"kind": "audio", "muted": True, "clips": [A(p["a.mp4"], 0, 0, 2)]}]) == []
    hid = clean([{"kind": "video", "hidden": True, "clips": [V(p["a.mp4"], 0, 0, 2)]}])
    assert not hid[0]["clips"] and hid[1]["kind"] == "audio" and hid[1]["clips"][0]["type"] == "audio"

    # 7. bad input is refused: unknown files, a fake picture
    for bad in ({"type": "video", "path": "C:/Windows/win.ini", "start": 0, "in": 0, "out": 1},
                {"type": "text", "png": "data:image/png;base64,aGVsbG8=", "start": 0, "in": 0, "out": 1}):
        try:
            clean([{"kind": "video", "clips": [bad]}])
            raise AssertionError("accepted a bad clip")
        except ValueError:
            pass

    # 8. waveform peaks: 40 per second; ffmpeg's test tone is at 1/8 volume, so about 16 of 128
    pk = peaks(p["a.mp4"])
    assert 230 < len(pk) < 250 and 12 < max(pk) < 20, (len(pk), max(pk))

    # 9. the Export button path: an empty layer on top, and a phone video (rotation flag) on the Auto canvas
    #    must still be copied with no quality loss
    rot = os.path.join(d, "rot.mp4")
    run(["-display_rotation", "90", "-i", p["a.mp4"], "-c", "copy", rot])
    ALLOWED.add(rot)
    OUT["dir"] = d
    r = do_export({"tracks": [{"kind": "video", "clips": []}, {"kind": "video", "clips": [V(rot, 0, 1, 3), V(rot, 2, 4, 6)]}],
                   "w": 240, "h": 320, "auto": True, "name": "button"})
    assert r.get("copy") and r["out"] == os.path.join(d, "button.mp4"), r

    # 10. file names: the page's name can't leave the folder or overwrite anything
    assert out_path("button", ".mp4") == os.path.join(d, "button (2).mp4")
    assert out_path("..\\..\\evil:name", ".mp4") == os.path.join(d, "evilname.mp4")
    assert os.path.basename(out_path("CON", ".mp4")) == "_CON.mp4"

    # 11. a wipe reveals the upper clip over the lower one; at its middle, half of each shows
    red = os.path.join(d, "red.png")
    run(["-f", "lavfi", "-i", "color=red:s=320x240", "-frames:v", "1", red])
    ALLOWED.add(red)
    wipe = [{"kind": "video", "clips": [V(p["b.mp4"], 0, 0, 2, audio=False, tr="wipeleft", fin=1)]},
            {"kind": "video", "clips": [{**DEFAULTS, "path": red, "type": "image", "start": 0, "in": 0, "out": 2}]}]
    r = do_export({"tracks": wipe, "w": 320, "h": 240, "t": 0.5}, snapshot=True)
    px = lambda x, y: tuple(subprocess.run([ffmpeg(), "-v", "error", "-i", r["out"], "-vf", f"crop=1:1:{x}:{y}", "-f", "rawvideo",
                                            "-pix_fmt", "rgb24", "-"], capture_output=True, creationflags=NOWIN).stdout)
    assert px(20, 120)[0] > 200 and px(20, 120)[1] < 40, px(20, 120)  # left: still red
    assert px(300, 120) != px(20, 120), px(300, 120)  # right: the new clip
    # an effect block (black & white, 1-2 s) greys the rows below it only while it plays; before and after it the picture stays red
    grey = [{"kind": "video", "role": "effects", "clips": [{**DEFAULTS, "type": "fx", "start": 1, "in": 0, "out": 1, "sat": 0}]},
            {"kind": "video", "clips": [{**DEFAULTS, "path": red, "type": "image", "start": 0, "in": 0, "out": 3}]}]
    for t, is_grey in ((0.5, False), (1.5, True), (2.5, False)):
        r = do_export({"tracks": grey, "w": 320, "h": 240, "t": t}, snapshot=True)
        c = px(160, 120)
        assert (max(c) - min(c) < 12) == is_grey, (t, c)
    # a split screen box (first of 4 columns) keeps the far left or the far right quarter of a red | blue picture
    halves = os.path.join(d, "halves.png")
    run(["-f", "lavfi", "-i", "color=red:s=160x240,pad=320:240:0:0:blue", "-frames:v", "1", halves])
    ALLOWED.add(halves)
    for side, want in (({"cr": .75}, 0), ({"cl": .75}, 2)):
        box = {**DEFAULTS, "path": halves, "type": "image", "start": 0, "in": 0, "out": 1, "x": -.375, **side}
        r = do_export({"tracks": [{"kind": "video", "clips": [box]}], "w": 320, "h": 240, "t": .5}, snapshot=True)
        c = px(40, 120)
        assert c[want] > 200 and c[2 - want] < 40, (side, c)
        assert px(200, 120) == (0, 0, 0), px(200, 120)  # outside the box: nothing

    # 12. every export format comes out with the right kind of video and sound
    one = [{"kind": "video", "clips": [V(p["a.mp4"], 0, 0, 1)]}]
    want = {"mp4": "h264", "hevc": "hevc", "mov": "h264", "mkv": "h264", "wmv": "wmv2", "avi": "mpeg4", "f4v": "h264",
            "ts": "h264", "3gp": "h264", "mpeg2": "mpeg2video", "webm": "vp9", "gif": "gif", "mp3": None}
    for fmt, v in want.items():
        r = do_export({"tracks": one, "w": 320, "h": 240, "name": "fmt", "fmt": fmt, "fps": 25})
        assert "error" not in r, (fmt, r)
        i = probe(r["out"])
        assert i["v"] == v and (fmt == "gif" or i["a"]), (fmt, i)
    if GPU:  # the graphics card encoder (or its fallback) also works
        r = do_export({"tracks": one, "w": 320, "h": 240, "name": "gpu", "fmt": "mp4", "gpu": True, "quality": 1})
        assert probe(r["out"])["v"] == "h264", r

    # 13. sound effects are made on demand
    global SFX_DIR
    SFX_DIR, real_sfx = os.path.join(d, "sfx"), SFX_DIR
    try:
        assert all(abs(duration(sfx(n)) - float(find(r"d=([\d.]+)", SFX[n]))) < 0.1 for n in SFX)
    finally:
        SFX_DIR = real_sfx

    # 14. add-on packs: files by tab and category; JSON presets cleaned; broken files skipped
    global PACKS_DIR
    PACKS_DIR, real_packs = os.path.join(d, "packs"), PACKS_DIR
    try:
        for sub in ("P1/Audio/Hits", "P1/Elements/Arrows", "P1/Titles", "P1/Effects"):
            os.makedirs(os.path.join(PACKS_DIR, sub))
        shutil.copy(os.path.join(d, "red.png"), os.path.join(PACKS_DIR, "P1/Elements/Arrows/a.png"))
        shutil.copy(os.path.join(d, "sfx", "Beep.wav"), os.path.join(PACKS_DIR, "P1/Audio/Hits/beep.wav"))
        open(os.path.join(PACKS_DIR, "P1/Audio/Hits/notes.txt"), "w").close()
        with open(os.path.join(PACKS_DIR, "P1/Titles/Fancy.json"), "w") as f:
            json.dump([{"name": "Gold", "text": "HI", "fs": 120, "sticker": True, "evil": "<img>", "bold": 1}, {"text": "no name"}, "junk"], f)
        with open(os.path.join(PACKS_DIR, "P1/Titles/Broken.json"), "w") as f:
            f.write("{not json")
        with open(os.path.join(PACKS_DIR, "P1/Effects/Looks.json"), "w") as f:
            json.dump([{"name": "Warm", "temp": 0.5, "sat": True, "x": 3}], f)
        r = scan_packs()
        assert [x["name"] for x in r["files"]["Audio"]["Hits"]] == ["beep"] and r["files"]["Elements"]["Arrows"][0]["kind"] == "image"
        assert r["titles"] == {"Fancy": [{"name": "Gold", "text": "HI", "fs": 120}]}, r["titles"]
        assert r["looks"] == {"Looks": [{"name": "Warm", "temp": 0.5}]}, r["looks"]
        assert os.path.isfile(os.path.join(PACKS_DIR, "How to add packs.txt")) and r["files"]["Audio"]["Hits"][0]["path"] in ALLOWED
    finally:
        PACKS_DIR = real_packs

    # 15. any-angle turn, drop shadow, opacity and a 3D LUT on a picture over red; corners stay red
    lut = os.path.join(d, "blue.cube")
    with open(lut, "w") as f:  # every colour becomes blue
        f.write("LUT_3D_SIZE 2\n" + "0 0 1\n" * 8)
    ALLOWED.add(lut)
    white = os.path.join(d, "white.png")
    run(["-f", "lavfi", "-i", "color=white:s=160x120", "-frames:v", "1", white])
    ALLOWED.add(white)
    fx = [{"kind": "video", "clips": [{**DEFAULTS, "path": white, "type": "image", "start": 0, "in": 0, "out": 2, "scale": .5,
                                       "ang": 30, "op": .9, "sh": 1, "lut": lut}]},
          {"kind": "video", "clips": [{**DEFAULTS, "path": red, "type": "image", "start": 0, "in": 0, "out": 2}]}]
    r = do_export({"tracks": fx, "w": 320, "h": 240, "t": 1}, snapshot=True)
    assert "error" not in r, r
    assert px(5, 5)[0] > 200 and px(5, 5)[2] < 40, px(5, 5)  # corner: red
    assert px(160, 120)[2] > 180 and px(160, 120)[0] < 80, px(160, 120)  # middle: the picture, turned blue by the LUT
    for bad in ({"lut": os.path.join(d, "nope.cube")}, {"eq": "evil"}):
        try:
            clean([{"kind": "video", "clips": [{**fx[1]["clips"][0], **bad}]}])
            raise AssertionError("accepted a bad clip")
        except ValueError:
            pass

    # 16. sound settings: balance, pitch, equalizer, noise removal, and a voice clip that lowers the music
    lr = lambda path, ch, ss, t: float(find(r"mean_volume: (-?[\d.]+)", ff(["-ss", str(ss), "-t", str(t), "-i", path, "-af",
                                            f"pan=mono|c0=c{ch},volumedetect", "-f", "null", "-"]).stderr))
    snd = os.path.join(d, "snd.mp3")
    tone = clean([{"kind": "audio", "clips": [A(p["music.wav"], 0, 0, 3, pan=-1, pitch=4, eq="Bass boost", dn=.5)]}])
    export(tone, False, plan(tone, True)[1], 0, 0, snd, audio_only=True)
    assert lr(snd, 1, .3, 2) < lr(snd, 0, .3, 2) - 30, (lr(snd, 0, .3, 2), lr(snd, 1, .3, 2))  # all the way left
    # the voice is turned silent, so only the music's dip shows in the level
    duck = clean([{"kind": "audio", "clips": [A(p["music.wav"], 0, 0, 3)]}, {"kind": "audio", "clips": [A(p["a.mp4"], 1, 0, 1, duck=1, vol=0)]}])
    export(duck, False, plan(duck, True)[1], 0, 0, snd.replace(".mp3", "2.mp3"), audio_only=True)
    assert lr(snd.replace(".mp3", "2.mp3"), 0, 1.4, .3) < lr(snd.replace(".mp3", "2.mp3"), 0, .1, .3) - 20

    # 17. settings file: saved whole, read back, too-big refused
    global SETTINGS
    SETTINGS, real_settings = os.path.join(d, "cfg", "settings.json"), SETTINGS
    try:
        assert settings() == {} and settings({"favs": ["titles|Titles|Neon glow"], "per": 50}) and settings()["per"] == 50
        assert "error" in settings({"x": "y" * (1 << 20)}) and settings()["per"] == 50
    finally:
        SETTINGS = real_settings

    # 18. regressions: image-only / mixed single-track plan, high bri+temp colour filter, project name on open, png duration
    assert duration(p["pic.png"]) == 0.0
    img_only = [{"kind": "video", "clips": [{"path": p["pic.png"], "type": "image", "start": 0, "in": 0, "out": 2},
                                            {"path": p["pic.png"], "type": "image", "start": 2, "in": 0, "out": 4}]}]
    assert not plan(clean(img_only), False)[0]
    vid_img = [{"kind": "video", "clips": [V(p["a.mp4"], 0, 0, 1), {"path": p["pic.png"], "type": "image", "start": 1, "in": 0, "out": 2}]}]
    assert not plan(clean(vid_img), False)[0]
    hot = [{"kind": "video", "role": "effects", "clips": [{**DEFAULTS, "type": "fx", "start": 0, "in": 0, "out": 1, "bri": 2.0, "temp": 1.0}]},
           {"kind": "video", "clips": [V(p["a.mp4"], 0, 0, 1, bri=2.0, temp=1.0)]}]
    r = do_export({"tracks": hot, "w": 320, "h": 240, "t": 0.5}, snapshot=True)
    assert "error" not in r, r
    vep = os.path.join(d, "My Montage.vep")
    with open(vep, "w", encoding="utf-8") as f:
        json.dump({"app": "video-editor", "tracks": [], "media": [{"path": p["a.mp4"], "type": "video"}]}, f)
    op = open_project(vep)
    assert op.get("name") == "My Montage" and op["project"]["media"][0].get("fps", 0) > 0, op
    gap = [{"kind": "video", "clips": [{"path": p["pic.png"], "type": "image", "start": 0, "in": 0, "out": 1},
                                       {"path": p["pic.png"], "type": "image", "start": 5, "in": 0, "out": 6}]}]
    r = do_export({"tracks": gap, "w": 320, "h": 240, "t": 3.0}, snapshot=True)
    assert "error" not in r and px(160, 120) == (0, 0, 0), r

    # 19. Round-2/feature checks: autosave write/check/clear, proxy gen, max_mb preset, export lock, HTTP Range 416 + POST 400
    global AUTOSAVE, PROXY_DIR
    AUTOSAVE, real_as = os.path.join(d, "autosave.vep"), AUTOSAVE
    PROXY_DIR, real_px = os.path.join(d, "proxies"), PROXY_DIR
    try:
        assert autosave_op({"check": True}) == {"has": False}
        assert autosave_op({"project": {"app": "video-editor", "tracks": one, "media": [{"path": p["a.mp4"], "type": "video"}], "markers": [{"t": 0.5, "label": "M1"}]}})["ok"]
        chk = autosave_op({"check": True})
        assert chk.get("has") and chk["project"]["markers"][0]["label"] == "M1", chk
        assert autosave_op({"clear": True})["ok"] and not autosave_op({"check": True})["has"]
        pr = make_proxy(p["b.mp4"])
        assert "error" not in pr and probe(pr["path"])["v"] == "h264" and probe(pr["path"])["size"] == "640x360", pr
    finally:
        AUTOSAVE, PROXY_DIR = real_as, real_px
    r_lim = do_export({"tracks": one, "w": 1920, "h": 1080, "out_w": 640, "out_h": 360, "max_mb": 1, "name": "lim"})
    assert "error" not in r_lim and probe(r_lim["out"])["size"] == "640x360" and os.path.getsize(r_lim["out"]) < 1024 * 1024, r_lim
    EXPORT_LOCK.acquire()
    try:
        assert "already running" in do_export({"tracks": one}).get("error", "")
    finally:
        EXPORT_LOCK.release()
    import urllib.request, urllib.error, urllib.parse
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base_u = f"http://127.0.0.1:{srv.server_address[1]}"
        for hdr in ("bytes=999999-", "bytes=50-10"):
            try:
                urllib.request.urlopen(urllib.request.Request(f"{base_u}/media?path=" + urllib.parse.quote(p["pic.png"]), headers={"Range": hdr}))
                raise AssertionError(f"Expected 416 for {hdr}")
            except urllib.error.HTTPError as he:
                assert he.code == 416, (hdr, he.code)
        try:
            urllib.request.urlopen(urllib.request.Request(f"{base_u}/export", data=b"{bad", headers={"X-App": "1"}))
            raise AssertionError("Expected 400 for bad JSON")
        except urllib.error.HTTPError as he:
            assert he.code == 400, he.code
    finally:
        srv.shutdown()

    OUT["dir"] = None
    shutil.rmtree(d)
    if result_file:
        with open(result_file, "w") as f:
            f.write("selftest ok")
    print("selftest ok")


# ---------------------------------------------------------------- start

def edge_path():
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        p = root and os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")
        if p and os.path.isfile(p):
            return p


def run_window(link):
    """Open the app in its own window (Windows' WebView2). False if that isn't possible, so Edge is used instead."""
    try:
        import webview
        from webview.dom import DOMEventHandler
    except Exception:
        return False
    w = webview.create_window("KlipKit", link, width=1400, height=900, min_size=(1000, 640), background_color="#14171c")

    def ask():  # off the window's thread: the page shows "save changes?" if needed, then posts /quit
        try:
            w.evaluate_js("closeApp()")
        except Exception:
            WIN["quit"] = True
            w.destroy()

    def closing():  # the X: let the page decide, so unsaved work is never lost
        if not WIN["quit"]:
            threading.Thread(target=ask, daemon=True).start()
            return False

    def dropped(e):
        files = e.get("dataTransfer", {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if paths:
            DROPPED.extend(paths)
        if files:
            w.evaluate_js("importFiles('drop')")

    def loaded():
        if not getattr(w, "_hooked", False):
            w._hooked = True
            w.dom.document.events.drop += DOMEventHandler(dropped, True)

    w.events.closing += closing
    w.events.loaded += loaded
    WIN["w"] = w
    try:
        webview.start(gui="edgechromium", private_mode=True)
    except Exception:
        if WIN["quit"] or w.events.shown.is_set():
            return True  # the window did open and has closed
        WIN["w"] = None
        return False
    return True


def main():
    a = sys.argv[1:]
    if a[:1] == ["--selftest"]:
        find_gpu()
        return selftest(a[1] if len(a) > 1 else None)
    threading.Thread(target=find_gpu, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    link = "http://127.0.0.1:%d/" % server.server_address[1]
    if run_window(link):
        return
    edge = edge_path()
    if edge:
        # Edge in app mode = a plain app window with no browser bars, using a private profile per run.
        profile = tempfile.mkdtemp(prefix="videoeditor-")
        # InPrivate + no sync: Edge can't sign the Windows account in, so no "syncing your data" pop-up that opens the browser
        subprocess.Popen([edge, "--app=" + link, "--user-data-dir=" + profile, "--inprivate", "--no-first-run",
                          "--no-default-browser-check", "--disable-sync", "--disable-features=msImplicitSignin,msEdgeSyncConsent",
                          "--window-size=1400,900"])
        # Edge's launcher exits at once, so watch the lock file Edge holds while the window is open.
        lock = os.path.join(profile, "lockfile")
        for _ in range(60):  # wait up to 30 s for the window to start
            if os.path.exists(lock):
                break
            time.sleep(0.5)
        while os.path.exists(lock):
            try:
                os.remove(lock)  # only succeeds once Edge has let go, i.e. the window is closed
            except PermissionError:
                serve_dialogs(1)
        shutil.rmtree(profile, ignore_errors=True)
    else:
        webbrowser.open(link)
        print("KlipKit running at", link, "- press Ctrl+C to quit.")
        try:
            while True:
                serve_dialogs(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
