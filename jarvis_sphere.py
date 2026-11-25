"""Jarvis — sphère visuelle du mode vocal (fenêtre native Windows, fond transparent).

Une petite fenêtre SANS cadre, au premier plan, dont le fond est réellement transparent (transparence par pixel de Windows : on voit ce
qu'il y a derrière). Elle affiche une sphère de points qui respire au repos, ondule quand TU parles, et se déforme (pointes, couleur qui
vire du bleu au violet puis au chaud) quand JARVIS parle. Elle est lancée par Jarvis quand le mode vocal démarre et se ferme toute seule
quand il s'arrête (ou quand Jarvis n'est plus là) ; la case « Sphère » de l'interface permet de ne pas l'afficher.

Utilisation de la fenêtre : glisser avec le bouton gauche = déplacer ; molette = agrandir / réduire ; clic droit = fermer.

Dépendances : numpy seulement (déjà installé avec la dictée). Aucun accès Internet : la sphère ne parle qu'à Jarvis, sur 127.0.0.1.

  python jarvis_sphere.py                 lancée par Jarvis (variables d'environnement JARVIS_SPHERE_TOKEN / JARVIS_SPHERE_URL)
  python jarvis_sphere.py --demo          essai SANS Jarvis : la sphère enchaîne repos / écoute / réflexion / parole (Essai_Sphere.bat)
  python jarvis_sphere.py --apercu f.png  écrit une image de la sphère (essais automatiques, aucune fenêtre)
"""
import json
import math
import os
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("JARVIS_DATA_ROOT") or HERE)
POSITION_FILE = DATA / "sphere_position.json"
LOG_FILE = DATA / "jarvis_sphere.log"

SIZE_MIN, SIZE_MAX, SIZE_DEFAULT = 200, 640, 340
FPS = 30
POINTS = 5200
SLOW_FRAME_SECONDS = 0.045        # au-delà (moyenne), la sphère réduit d'elle-même le nombre de points ; la case « Sphère » permet de la couper tout à fait

BLUE = np.array([0.08, 0.20, 0.90], np.float32)      # bleu profond au repos : sombre…
CYAN = np.array([0.40, 0.66, 1.00], np.float32)      # … qui devient plus lumineux quand on parle
VIOLET = np.array([0.60, 0.36, 1.00], np.float32)
WARM = np.array([1.00, 0.62, 0.46], np.float32)


# ======================================================================= rendu (numpy, sans fenêtre)
def _box(a, axis, r):
    """Flou « boîte » séparable par sommes cumulées."""
    pad = [(0, 0)] * a.ndim
    pad[axis] = (r, r)
    p = np.pad(a, pad, mode="edge")
    c = np.cumsum(p, axis=axis, dtype=np.float32)
    zero_shape = list(c.shape)
    zero_shape[axis] = 1
    c = np.concatenate([np.zeros(zero_shape, np.float32), c], axis=axis)
    n = a.shape[axis]
    hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
    lo = np.take(c, np.arange(0, n), axis=axis)
    return (hi - lo) / float(2 * r + 1)


class SphereRenderer:
    """Calcule l'image (BGRA, alpha pré-multiplié) de la sphère. Aucun état global : un objet par fenêtre."""

    def __init__(self, size=SIZE_DEFAULT, points=POINTS, seed=7):
        rng = np.random.default_rng(seed)
        i = np.arange(points, dtype=np.float64) + 0.5
        phi = np.arccos(1 - 2 * i / points)
        theta = math.pi * (1 + 5 ** 0.5) * i                   # répartition régulière (spirale de Fibonacci)
        self._base = np.stack([np.cos(theta) * np.sin(phi), np.sin(theta) * np.sin(phi), np.cos(phi)], axis=1).astype(np.float32)
        self._rand = rng.uniform(0, 1, points).astype(np.float32)
        self._twinkle = rng.uniform(0, 2 * math.pi, points).astype(np.float32)
        self.quality = 0
        self.set_quality(0)
        self.k = [rng.normal(size=3).astype(np.float32) for _ in range(3)]
        self.t = 0.0
        self.energy = 0.0
        self.color = BLUE.copy()
        self.state_mix = {"listening": 0.0, "thinking": 0.0, "speaking": 0.0}
        self.resize(size)

    def set_quality(self, level):
        """0 = tous les points ; 1 = un sur deux ; 2 = un sur quatre. Sert quand l'ordinateur est trop lent : la sphère reste fluide, un peu moins fournie."""
        self.quality = int(max(0, min(2, level)))
        step = 2 ** self.quality
        self.base, self.rand, self.twinkle = self._base[::step], self._rand[::step], self._twinkle[::step]

    def resize(self, size):
        self.size = int(max(SIZE_MIN, min(SIZE_MAX, size)))

    def render(self, dt, state="listening", level=0.0):
        """state : « off » / « listening » / « thinking » / « speaking » ; level : 0..1. Renvoie un tableau (H, W, 4) uint8 BGRA."""
        S = self.size
        dt = float(max(0.001, min(0.25, dt)))
        self.t += dt
        t = self.t
        target = float(max(0.0, min(1.0, level)))
        self.energy += (target - self.energy) * (1 - math.exp(-dt * (16 if target > self.energy else 5)))
        e = self.energy
        for key in self.state_mix:                               # fondu entre les états (pas de saut brutal)
            goal = 1.0 if state == key else 0.0
            self.state_mix[key] += (goal - self.state_mix[key]) * (1 - math.exp(-dt * 5))
        m = self.state_mix

        # --- relief : trois ondes lentes qui bosselent la surface (comme les images de référence)
        b = self.base
        d = (np.sin(b @ self.k[0] * 2.3 + t * 0.9) + np.sin(b @ self.k[1] * 3.1 - t * 1.3) + np.sin(b @ self.k[2] * 4.2 + t * 1.9)) / 3.0
        amp = 0.035 + 0.30 * e * (0.5 * m["listening"] + 0.9 * m["speaking"] + 0.4 * m["thinking"]) / max(0.25, sum(m.values()) or 1.0)
        amp += 0.05 * m["thinking"] * (0.5 + 0.5 * math.sin(t * 2.6))
        # quand Jarvis parle, les formes deviennent plus incisives : crêtes vives (relief « en arêtes ») et pointes plus longues et plus fines
        sharp = min(1.0, m["speaking"] * (0.35 + 1.3 * e))
        ridge = 1.0 - 2.0 * np.abs(np.sin(b @ self.k[0] * 3.6 + t * 2.4) * np.sin(b @ self.k[1] * 2.9 - t * 1.7))
        d = d * (1.0 - sharp) + ridge * sharp
        radius = 1.0 + 0.018 * math.sin(t * 1.25) + amp * d
        spike = (e ** 1.2) * m["speaking"] * (self.rand ** 6) * 0.40           # pointes vers l'extérieur quand Jarvis parle
        radius = radius + spike

        # --- rotation lente + légère inclinaison
        a_y = t * (0.22 + 0.25 * m["thinking"] + 0.2 * e)
        ca, sa = math.cos(a_y), math.sin(a_y)
        tilt = 0.35
        ct, st = math.cos(tilt), math.sin(tilt)
        p = b * radius[:, None]
        x = p[:, 0] * ca + p[:, 2] * sa
        z = -p[:, 0] * sa + p[:, 2] * ca
        y = p[:, 1] * ct - z * st
        z = p[:, 1] * st + z * ct
        nz = (b[:, 0] * -sa + b[:, 2] * ca) * ct + b[:, 1] * st       # profondeur de la normale (bord = lumineux, comme sur les images)
        edge = (1.0 - np.abs(nz)) ** 1.6

        # --- couleurs : bleu au repos, cyan à l'écoute, violet en réflexion, violet puis chaud quand il parle
        tgt = BLUE + (CYAN - BLUE) * min(1.0, e * 1.7)                     # le bleu profond s'éclaircit avec l'énergie
        tgt = tgt + (VIOLET - tgt) * (m["thinking"] * 0.85 + m["speaking"] * 0.28 * min(1.0, e * 1.5))
        self.color += (tgt - self.color) * (1 - math.exp(-dt * 4))
        col = np.tile(self.color, (len(b), 1))
        warm = (m["speaking"] * (e ** 1.2) * (self.rand ** 1.5))[:, None]
        col = col * (1 - warm) + WARM * warm

        bright = (0.30 + 0.70 * edge) * (0.80 + 0.20 * np.sin(self.twinkle + t * 3.0 + self.rand * 6.0))
        bright = bright * (0.58 + 0.55 * e)

        scale = S * 0.295
        cx = cy = S / 2.0
        xs, ys = x * scale + cx, y * scale + cy

        # --- éclats : traînées courtes vers l'extérieur sur les points les plus actifs
        xs_all, ys_all, w_all, col_all = [xs], [ys], [bright * 0.9], [col]
        if e > 0.12 and m["speaking"] > 0.2:
            for j, (grow, fade) in enumerate(((0.05, 0.60), (0.10, 0.40), (0.16, 0.24))):
                f = 1.0 + grow * e * (0.2 + 1.2 * self.rand ** 2)
                xs_all.append(x * f * scale + cx)
                ys_all.append(y * f * scale + cy)
                w_all.append(bright * fade * m["speaking"])
                col_all.append(col)
        X, Y = np.concatenate(xs_all), np.concatenate(ys_all)
        W, C = np.concatenate(w_all), np.concatenate(col_all)

        img = np.zeros((S * S, 3), np.float32)
        x0 = np.floor(X).astype(np.int32)
        y0 = np.floor(Y).astype(np.int32)
        fx, fy = X - x0, Y - y0
        idx, wts, cols = [], [], []
        for dx, dy, w in ((0, 0, (1 - fx) * (1 - fy)), (1, 0, fx * (1 - fy)), (0, 1, (1 - fx) * fy), (1, 1, fx * fy)):
            xi, yi = x0 + dx, y0 + dy
            ok = (xi >= 0) & (xi < S) & (yi >= 0) & (yi < S)
            idx.append((yi * S + xi)[ok])
            wts.append((W * w)[ok])
            cols.append(C[ok])
        idx, wts, cols = np.concatenate(idx), np.concatenate(wts), np.concatenate(cols)
        for ch in range(3):
            img[:, ch] = np.bincount(idx, weights=wts * cols[:, ch], minlength=S * S).astype(np.float32)
        img = img.reshape(S, S, 3)

        # --- halo : version floue à demi-résolution ajoutée à l'image
        h2 = S // 2
        small = img[: h2 * 2, : h2 * 2].reshape(h2, 2, h2, 2, 3).mean(axis=(1, 3))
        for _ in range(2):
            small = _box(_box(small, 0, 5), 1, 5)
        glow = np.repeat(np.repeat(small, 2, axis=0), 2, axis=1)
        out = img.copy()
        out[: glow.shape[0], : glow.shape[1]] += glow * (1.5 + 0.7 * e)

        # --- tonalité, puis alpha pré-multiplié (la couleur ne dépasse jamais l'alpha)
        out = 1.0 - np.exp(-out * 1.9)
        alpha = np.clip(out.max(axis=2), 0.0, 1.0)
        rgb = np.minimum(out, alpha[:, :, None])
        frame = np.empty((S, S, 4), np.uint8)
        frame[:, :, 0] = (rgb[:, :, 2] * 255 + 0.5).astype(np.uint8)    # B
        frame[:, :, 1] = (rgb[:, :, 1] * 255 + 0.5).astype(np.uint8)    # G
        frame[:, :, 2] = (rgb[:, :, 0] * 255 + 0.5).astype(np.uint8)    # R
        frame[:, :, 3] = (alpha * 255 + 0.5).astype(np.uint8)
        return frame


def write_png(path, frame_bgra, background=None):
    """PNG RGBA sans bibliothèque. background=(r,g,b) : pose la sphère sur un fond uni (pour la regarder) ; sinon alpha conservé."""
    h, w = frame_bgra.shape[:2]
    b, g, r, a = [frame_bgra[:, :, i].astype(np.float32) for i in range(4)]
    if background is not None:
        bg = np.array(background, np.float32)
        inv = 1.0 - a / 255.0
        rgb = np.stack([r + bg[0] * inv, g + bg[1] * inv, b + bg[2] * inv], axis=2).clip(0, 255).astype(np.uint8)
        rgba = np.concatenate([rgb, np.full((h, w, 1), 255, np.uint8)], axis=2)
    else:
        safe = np.maximum(a, 1.0)
        rgb = np.stack([r * 255.0 / safe, g * 255.0 / safe, b * 255.0 / safe], axis=2).clip(0, 255).astype(np.uint8)
        rgba = np.concatenate([rgb, a.astype(np.uint8)[:, :, None]], axis=2)
    raw = b"".join(b"\x00" + rgba[row].tobytes() for row in range(h))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    Path(path).write_bytes(png)


# ======================================================================= état envoyé par Jarvis
class Feed:
    """Lit l'état (mode, niveau) que la page de Jarvis publie. Aucune donnée de conversation n'y passe."""

    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token
        self.state, self.level = "listening", 0.0
        self.last_ok = time.time()
        self.stop = False
        self.reason = ""

    def poll_forever(self):
        import urllib.request
        while not self.stop:
            try:
                req = urllib.request.Request(self.url + "/api/sphere/state", headers={"X-Jarvis-Token": self.token})
                with urllib.request.urlopen(req, timeout=2) as response:
                    data = json.loads(response.read().decode("utf-8"))
                self.last_ok = time.time()
                state = str(data.get("state", "off"))
                if state == "off" or float(data.get("age", 0)) > 8:
                    self.reason, self.stop = "le mode vocal est arrêté", True
                    return
                self.state, self.level = state, float(data.get("level", 0.0))
            except Exception:
                if time.time() - self.last_ok > 6:
                    self.reason, self.stop = "Jarvis ne répond plus", True
                    return
            time.sleep(0.1)          # V8.61 : 10 lectures par seconde (avant 25) : suffisant pour une animation, et ne charge plus le serveur


class DemoFeed:
    """Mode essai : enchaîne les états sans Jarvis."""

    def __init__(self):
        self.t0 = time.time()
        self.stop = False
        self.reason = ""

    @property
    def state(self):
        phase = ((time.time() - self.t0) % 16.0)
        return "listening" if phase < 4 else ("thinking" if phase < 8 else ("speaking" if phase < 14 else "listening"))

    @property
    def level(self):
        t = time.time() - self.t0
        if self.state == "speaking":
            return min(1.0, 0.35 + 0.45 * abs(math.sin(t * 7.3)) * abs(math.sin(t * 2.1)) + 0.15 * abs(math.sin(t * 17.0)))
        if self.state == "listening":
            return 0.05 + (0.45 * abs(math.sin(t * 3.0)) if (time.time() - self.t0) % 16.0 < 3 else 0.0)
        return 0.1


def log(message):
    try:
        with LOG_FILE.open("a", encoding="utf-8") as out:
            out.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(message) + "\n")
    except OSError:
        pass


# ======================================================================= fenêtre Windows (ctypes, transparence par pixel)
def run_window(feed):
    """Fenêtre en couches (WS_EX_LAYERED) : UpdateLayeredWindow avec alpha pré-multiplié = vraie transparence, sans cadre ni icône dans la barre."""
    import ctypes
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE),
                    ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte), ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class MSG(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT), ("wParam", wt.WPARAM), ("lParam", wt.LPARAM), ("time", wt.DWORD), ("pt", wt.POINT)]

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wt.ATOM
    user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE), wt.HDC, ctypes.POINTER(wt.POINT),
                                           wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
    user32.UpdateLayeredWindow.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    user32.LoadCursorW.restype = wt.HANDLE
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFOHEADER), wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
    gdi32.CreateDIBSection.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    gdi32.SelectObject.restype = wt.HANDLE
    gdi32.DeleteObject.argtypes = [wt.HANDLE]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    WM_DESTROY, WM_TIMER, WM_NCHITTEST, WM_NCRBUTTONUP, WM_MOUSEWHEEL, WM_CLOSE = 0x0002, 0x0113, 0x0084, 0x00A5, 0x020A, 0x0010
    HTCAPTION = 2
    WS_POPUP = 0x80000000
    EX = 0x00080000 | 0x00000008 | 0x00000080 | 0x08000000      # LAYERED | TOPMOST | TOOLWINDOW (pas dans la barre des tâches) | NOACTIVATE (ne vole pas le focus)
    ULW_ALPHA, AC_SRC_OVER, AC_SRC_ALPHA = 2, 0, 1
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    HWND_TOPMOST = wt.HWND(-1)

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    renderer = SphereRenderer()
    saved = {}
    try:
        saved = json.loads(POSITION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    size = int(max(SIZE_MIN, min(SIZE_MAX, saved.get("size", SIZE_DEFAULT) if isinstance(saved.get("size"), (int, float)) else SIZE_DEFAULT)))
    renderer.resize(size)

    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)          # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    work = wt.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)             # SPI_GETWORKAREA
    px = saved.get("x") if isinstance(saved.get("x"), (int, float)) else work.right - size - 24
    py = saved.get("y") if isinstance(saved.get("y"), (int, float)) else work.bottom - size - 24
    if not (vx - size // 2 <= px <= vx + vw - size // 2 and vy - size // 2 <= py <= vy + vh - size // 2):
        px, py = work.right - size - 24, work.bottom - size - 24                # position enregistrée hors des écrans actuels
    state = {"hwnd": None, "hdc": None, "bitmap": None, "bits": None, "old": None, "size": 0, "last": time.perf_counter(), "errors": 0,
             "ema": 0.0, "quality_t": time.perf_counter()}

    def make_surface(n):
        hdc_screen = user32.GetDC(None)
        hdc = gdi32.CreateCompatibleDC(hdc_screen)
        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), n, -n, 1, 32, 0, n * n * 4, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(hdc_screen, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        user32.ReleaseDC(None, hdc_screen)
        if not bitmap or not bits.value:
            raise OSError("CreateDIBSection a échoué")
        if state["hdc"]:
            gdi32.SelectObject(state["hdc"], state["old"])
            gdi32.DeleteObject(state["bitmap"])
            gdi32.DeleteDC(state["hdc"])
        state.update(hdc=hdc, bitmap=bitmap, bits=bits.value, old=gdi32.SelectObject(hdc, bitmap), size=n)

    def push(frame, new_pos=None, new_size=None):
        n = frame.shape[0]
        ctypes.memmove(state["bits"], frame.ctypes.data, n * n * 4)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        src = wt.POINT(0, 0)
        dst = wt.POINT(*new_pos) if new_pos else None
        sz = wt.SIZE(n, n)
        hdc_screen = user32.GetDC(None)
        ok = user32.UpdateLayeredWindow(state["hwnd"], hdc_screen, ctypes.byref(dst) if dst else None, ctypes.byref(sz), state["hdc"],
                                        ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)
        user32.ReleaseDC(None, hdc_screen)
        if not ok:
            raise OSError("UpdateLayeredWindow a échoué (code %d)" % ctypes.get_last_error())

    def save_position():
        try:
            rect = wt.RECT()
            user32.GetWindowRect(state["hwnd"], ctypes.byref(rect))
            POSITION_FILE.write_text(json.dumps({"x": rect.left, "y": rect.top, "size": renderer.size}), encoding="utf-8")
        except Exception:
            pass

    def frame_tick():
        now = time.perf_counter()
        dt, state["last"] = now - state["last"], now
        if feed.stop:
            user32.DestroyWindow(state["hwnd"])
            return
        if renderer.size != state["size"]:
            rect = wt.RECT()
            user32.GetWindowRect(state["hwnd"], ctypes.byref(rect))
            old = rect.right - rect.left
            make_surface(renderer.size)
            push(renderer.render(dt, feed.state, feed.level), (rect.left + (old - renderer.size) // 2, rect.top + (old - renderer.size) // 2))
            return
        started = time.perf_counter()
        frame = renderer.render(dt, feed.state, feed.level)
        state["ema"] = state["ema"] * 0.9 + (time.perf_counter() - started) * 0.1
        push(frame)
        if state["ema"] > SLOW_FRAME_SECONDS and renderer.quality < 2 and now - state["quality_t"] > 3.0:
            slow_ms = int(state["ema"] * 1000)
            renderer.set_quality(renderer.quality + 1)       # trop lent : moins de points, pour rester fluide
            state["quality_t"], state["ema"] = now, 0.0
            log("ordinateur lent : qualité réduite au niveau %d (%d ms par image)" % (renderer.quality, slow_ms))

    @WNDPROC
    def wndproc(hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TIMER:
                try:
                    frame_tick()
                    state["errors"] = 0
                except Exception as exc:
                    state["errors"] += 1
                    log("image : " + repr(exc))
                    if state["errors"] >= 20:
                        user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_NCHITTEST:
                return HTCAPTION                       # glisser n'importe où = déplacer la fenêtre
            if msg == WM_NCRBUTTONUP:
                user32.DestroyWindow(hwnd)             # clic droit = fermer (la case « Sphère » de Jarvis la rouvrira au prochain mode vocal)
                return 0
            if msg == WM_MOUSEWHEEL:
                delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
                renderer.resize(renderer.size + (24 if delta > 0 else -24))
                return 0
            if msg == WM_DESTROY:
                save_position()
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            log("fenêtre : " + repr(exc))
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls = WNDCLASSW()
    cls.lpfnWndProc = wndproc
    cls.hInstance = hinst
    cls.hCursor = user32.LoadCursorW(None, 32512)       # IDC_ARROW
    cls.lpszClassName = "JarvisSphere"
    if not user32.RegisterClassW(ctypes.byref(cls)):
        raise OSError("RegisterClassW a échoué (code %d)" % ctypes.get_last_error())
    hwnd = user32.CreateWindowExW(EX, "JarvisSphere", "Jarvis — sphère", WS_POPUP, int(px), int(py), size, size, None, None, hinst, None)
    if not hwnd:
        raise OSError("CreateWindowExW a échoué (code %d)" % ctypes.get_last_error())
    state["hwnd"] = hwnd
    make_surface(size)
    push(renderer.render(0.033, "listening", 0.0), (int(px), int(py)))
    user32.ShowWindow(hwnd, 4)                          # SW_SHOWNOACTIVATE
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, 0x0001 | 0x0002 | SWP_NOACTIVATE)   # SWP_NOSIZE | SWP_NOMOVE
    user32.SetTimer(hwnd, 1, int(1000 / FPS), None)
    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def main(argv):
    if "--apercu" in argv:
        i = argv.index("--apercu")
        target = argv[i + 1]
        state = argv[i + 2] if len(argv) > i + 2 and not argv[i + 2].startswith("--") else "listening"
        level = float(argv[i + 3]) if len(argv) > i + 3 else 0.0
        r = SphereRenderer()
        frame = None
        for _ in range(60):                                      # laisse le niveau et les couleurs se stabiliser
            frame = r.render(1 / 30, state, level)
        write_png(target, frame, background=(10, 12, 22) if "--fond" in argv else None)
        print("image écrite :", target)
        return 0
    if os.name != "nt":
        print("La fenêtre de la sphère n'existe que sous Windows (utilise --apercu pour obtenir une image).")
        return 2
    if "--demo" in argv:
        feed = DemoFeed()
        print("Essai de la sphère : repos/écoute, réflexion, parole, en boucle. Clic droit sur la sphère = fermer.")
    else:
        token = os.environ.get("JARVIS_SPHERE_TOKEN", "")
        if not token:
            print("Cette fenêtre est lancée par Jarvis (mode vocal). Pour l'essayer seule : jarvis_sphere.py --demo")
            return 2
        feed = Feed(os.environ.get("JARVIS_SPHERE_URL", "http://127.0.0.1:8765"), token)
        threading.Thread(target=feed.poll_forever, daemon=True, name="sphere-feed").start()
    try:
        run_window(feed)
    except Exception as exc:
        log("arrêt : " + repr(exc))
        print("La sphère n'a pas pu s'afficher :", exc)
        return 1
    feed.stop = True
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
