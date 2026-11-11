#!/usr/bin/env python3
"""
Drive Player: mini player de MP3 que toca uma pasta pública do Google Drive.

Janela do tamanho da barra de tarefas, sempre no topo, com atalhos globais.
Funciona no Windows e no Linux (X11).

Uso: python drive_player.py
Clique com o botão direito na janela para abrir o menu.
"""
import json
import os
import queue
import random
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, simpledialog

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402
import requests  # noqa: E402
from pynput import keyboard  # noqa: E402

from podcasts import DEFAULT_PODCASTS, PodcastMixin  # noqa: E402

# ---------------------------------------------------------------- caminhos
APP = "drive-player"
if sys.platform.startswith("win"):
    CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP
    CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP / "cache"
else:
    CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP
    CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP
CONFIG_FILE = CONFIG_DIR / "config.json"
LIBRARY_FILE = CONFIG_DIR / "library.json"  # última lista lida (para uso offline)
PODCAST_STATE_FILE = CONFIG_DIR / "podcasts.json"  # episódios e posições
PODCAST_DIR = CACHE_DIR / "podcasts" if not sys.platform.startswith("win") \
    else CACHE_DIR.parent / "podcasts"

DEFAULTS = {
    "folder_url": "",
    "api_key": "",
    "volume": 0.6,
    "volume_step": 0.05,
    "shuffle": False,
    "subfolder": "",
    "cache_limit_mb": 1024,  # 0 = sem limite
    "position": None,
    "podcasts": DEFAULT_PODCASTS,
    "podcast_episodes": 5,
    "podcast_skip_s": 30,
    "hotkeys": {
        "play_pause": "<ctrl>+<alt>+<space>",
        "volume_up": "<ctrl>+<alt>+<up>",
        "volume_down": "<ctrl>+<alt>+<down>",
        "next": "<ctrl>+<alt>+<right>",
        "previous": "<ctrl>+<alt>+<left>",
    },
}

DRIVE_API = "https://www.googleapis.com/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"

# Cores próximas da barra de tarefas do Windows 11 (modo escuro)
BG = "#202020"
BG_HOVER = "#2d2d2d"
FG = "#ededed"
FG_DIM = "#9a9a9a"
ACCENT = "#5fb8ae"
TRACK = "#3a3a3a"

# Paletas: em uso (mouse em cima ou com foco) e em repouso (discreta, quase some no fundo)
ACTIVE_COLORS = {"fg": FG, "accent": ACCENT, "track": TRACK}
IDLE_COLORS = {"fg": "#4a4a4a", "accent": "#3a5552", "track": "#2a2a2a"}


def mix_hex(a, b, t):
    """Interpola duas cores #rrggbb (t de 0 a 1)."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


# ---------------------------------------------------------------- config
def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        hotkeys = {**cfg["hotkeys"], **saved.get("hotkeys", {})}
        cfg.update(saved)
        cfg["hotkeys"] = hotkeys
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- Google Drive
def folder_id_from(text):
    text = (text or "").strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", text) or re.search(r"[?&]id=([A-Za-z0-9_-]+)", text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", text):
        return text
    return None


def list_tracks(folder_id, api_key):
    """Lista os MP3 da pasta (e subpastas). Retorna [{'id', 'name'}]."""
    tracks = _list_with_api(folder_id, api_key) if api_key else _list_with_gdown(folder_id)
    tracks.sort(key=lambda t: t["name"].lower())
    return tracks


def _list_with_api(folder_id, api_key):
    out, stack = [], [(folder_id, "")]
    while stack:
        fid, prefix = stack.pop()
        token = None
        while True:
            params = {
                "q": f"'{fid}' in parents and trashed=false",
                "fields": "nextPageToken,files(id,name,mimeType)",
                "pageSize": 1000,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "key": api_key,
            }
            if token:
                params["pageToken"] = token
            r = requests.get(DRIVE_API, params=params, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"API do Drive respondeu {r.status_code}: {r.text[:120]}")
            data = r.json()
            for f in data.get("files", []):
                if f["mimeType"] == FOLDER_MIME:
                    stack.append((f["id"], f"{prefix}{f['name']}/"))
                elif f["name"].lower().endswith(".mp3"):
                    out.append({"id": f["id"], "name": prefix + f["name"]})
            token = data.get("nextPageToken")
            if not token:
                break
    return out


def _list_with_gdown(folder_id):
    import gdown

    files = gdown.download_folder(
        url=f"https://drive.google.com/drive/folders/{folder_id}",
        skip_download=True, quiet=True, use_cookies=False,
    )
    tracks = [
        {"id": f.id, "name": f.path.replace("\\", "/").strip("/")}
        for f in (files or []) if f.path.lower().endswith(".mp3")
    ]
    # O gdown pode incluir o nome da pasta raiz no início de cada caminho.
    # Removemos esse prefixo para que os caminhos fiquem iguais aos do modo com API.
    firsts = {t["name"].split("/")[0] for t in tracks if "/" in t["name"]}
    if len(firsts) == 1 and all("/" in t["name"] for t in tracks):
        root = firsts.pop() + "/"
        for t in tracks:
            t["name"] = t["name"][len(root):]
    return tracks


_download_locks = {}
_locks_guard = threading.Lock()


def ensure_local(track, api_key):
    """Baixa a faixa para o cache (se ainda não estiver lá) e devolve o caminho."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{track['id']}.mp3"
    with _locks_guard:
        lock = _download_locks.setdefault(track["id"], threading.Lock())
    with lock:
        if path.exists() and path.stat().st_size > 0:
            try:
                os.utime(path, None)  # marca como usada agora (para o limite do cache)
            except OSError:
                pass
            return path
        tmp = path.with_suffix(".part")
        if api_key:
            with requests.get(f"{DRIVE_API}/{track['id']}",
                              params={"alt": "media", "key": api_key},
                              stream=True, timeout=60) as r:
                if r.status_code != 200:
                    raise RuntimeError(f"download falhou ({r.status_code})")
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(256 * 1024):
                        fh.write(chunk)
        else:
            import gdown

            if not gdown.download(id=track["id"], output=str(tmp), quiet=True, use_cookies=False):
                raise RuntimeError("download falhou")
        tmp.replace(path)
        return path


_prune_lock = threading.Lock()


def prune_cache(limit_mb, keep_ids=()):
    """Mantém o cache abaixo de limit_mb apagando as músicas usadas há mais tempo.
    Nunca apaga as faixas em keep_ids (a atual e a próxima da fila)."""
    if not limit_mb or limit_mb <= 0:
        return
    limit = limit_mb * 1024 * 1024
    with _prune_lock:
        try:
            entries = list(CACHE_DIR.iterdir())
        except OSError:
            return
        now = time.time()
        files = []
        for f in entries:
            try:
                st = f.stat()
            except OSError:
                continue
            if f.suffix == ".part":
                if now - st.st_mtime > 86400:  # download abandonado há mais de 1 dia
                    try:
                        f.unlink()
                    except OSError:
                        pass
            elif f.suffix == ".mp3":
                files.append((st.st_mtime, st.st_size, f))
        total = sum(size for _, size, _ in files)
        for _, size, f in sorted(files):  # mais antigas primeiro
            if total <= limit:
                break
            if f.stem in keep_ids:
                continue
            try:
                f.unlink()
                total -= size
            except OSError:  # ex.: arquivo em uso
                pass


def cached_ids():
    try:
        return {f.stem for f in CACHE_DIR.glob("*.mp3")}
    except OSError:
        return set()


def save_library(folder_id, tracks):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        LIBRARY_FILE.write_text(json.dumps({"folder_id": folder_id, "tracks": tracks},
                                           ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_saved_library(folder_id):
    try:
        data = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
        return data["tracks"] if data.get("folder_id") == folder_id else None
    except (OSError, ValueError, KeyError):
        return None


def cache_size_mb():
    try:
        return sum(f.stat().st_size for f in CACHE_DIR.glob("*.mp3")) / (1024 * 1024)
    except OSError:
        return 0.0


# ---------------------------------------------------------------- app
class DrivePlayer(PodcastMixin):
    def __init__(self):
        self.cfg = load_config()
        self.cmds = queue.Queue()
        self.tracks, self.order = [], []
        self.idx = 0
        self.playing = self.paused = self.loading = False
        self.token = 0
        self.flash_job = None
        self.hotkey_listener = None
        self.colors = dict(ACTIVE_COLORS)
        self.active = True
        self.focused = False
        self.menu_open = False
        self.dragging = False
        self.fade_job = None
        self.buttons = []
        self.base_text = ""

        pygame.mixer.init()
        pygame.mixer.music.set_volume(self.cfg["volume"])

        self.root = tk.Tk()
        self.build_ui()
        self.init_podcasts(PODCAST_DIR, PODCAST_STATE_FILE)
        self.start_hotkeys()
        self.load_library()
        self.root.after(150, self.tick)
        self.root.after(40, self.marquee)
        self.root.after(300, self.keep_on_top)
        self.root.after(800, self.watch_hover)

    # ------------------------------------------------------------ modo discreto
    def pointer_inside(self):
        px, py = self.root.winfo_pointerxy()
        x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
        return x <= px < x + self.root.winfo_width() and y <= py < y + self.root.winfo_height()

    def watch_hover(self):
        """Acende quando o mouse está em cima, a janela tem foco, o menu está aberto
        ou um aviso está na tela (ex.: volume mudado por atalho). Senão, fica discreto."""
        want = (self.pointer_inside() or self.focused or self.menu_open
                or self.dragging or self.flash_job is not None)
        self.set_active(want)
        self.root.after(120, self.watch_hover)

    def set_active(self, active):
        if active == self.active:
            return
        self.active = active
        if self.fade_job:
            self.root.after_cancel(self.fade_job)
        start = dict(self.colors)
        end = ACTIVE_COLORS if active else IDLE_COLORS
        steps = 6 if active else 12  # acende rápido, apaga devagar

        def step(i=1):
            t = i / steps
            self.colors = {k: mix_hex(start[k], end[k], t) for k in end}
            self.apply_colors()
            self.fade_job = self.root.after(25, step, i + 1) if i < steps else None
        step()

    def apply_colors(self):
        for b in self.buttons:
            b.configure(fg=self.colors["fg"])
        self.canvas.itemconfigure(self.text_id, fill=self.colors["fg"])
        self.draw_volume()

    # ------------------------------------------------------------ sempre no topo
    def keep_on_top(self):
        """A barra de tarefas do Windows também é 'topmost' e passa por cima de nós
        quando recebe um clique. Reafirmamos a posição no topo sem roubar o foco,
        mas nunca enquanto um menu ou diálogo estiver aberto (senão o player o cobriria)."""
        try:
            if not self.popup_active():
                if sys.platform.startswith("win"):
                    from ctypes import wintypes

                    user32 = self._user32()
                    HWND_TOPMOST = wintypes.HWND(-1)
                    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
                    user32.SetWindowPos(self._hwnd(), HWND_TOPMOST, 0, 0, 0, 0,
                                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
                else:
                    self.root.attributes("-topmost", True)
                    self.root.lift()
        except Exception:  # noqa: BLE001
            pass
        self.root.after(300, self.keep_on_top)

    def _user32(self):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if not getattr(self, "_user32_ready", False):
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_uint]
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                        ctypes.POINTER(wintypes.DWORD)]
            self._user32_ready = True
        return user32

    def _hwnd(self):
        user32 = self._user32()
        return user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

    def popup_active(self):
        """True se houver um menu, um diálogo ou a janela de busca abertos."""
        if self.menu_open:
            return True
        try:
            if self.root.grab_current() is not None:  # diálogos de texto do Tk
                return True
        except (KeyError, tk.TclError):
            pass
        for w in self.root.winfo_children():  # janela de busca e outros Toplevel
            if isinstance(w, tk.Toplevel) and w.winfo_ismapped():
                return True
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            user32 = self._user32()
            # "#32768" é a classe das janelas de menu do Windows (inclui submenus)
            menu_hwnd = user32.FindWindowW("#32768", None)
            if menu_hwnd and user32.IsWindowVisible(menu_hwnd):
                return True
            # caixas de mensagem nativas: janela em primeiro plano é nossa, mas não é o player
            fg = user32.GetForegroundWindow()
            if fg:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
                if pid.value == os.getpid() and fg != self._hwnd():
                    return True
        else:
            return self._menu_mapped(self.menu)
        return False

    def _menu_mapped(self, menu):
        try:
            if menu.winfo_ismapped():
                return True
            return any(self._menu_mapped(c) for c in menu.winfo_children()
                       if isinstance(c, tk.Menu))
        except tk.TclError:
            return False

    # ------------------------------------------------------------ interface
    def build_ui(self):
        root = self.root
        root.title("Drive Player")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BG)

        scale = root.winfo_fpixels("1i") / 96.0
        self.H = int(40 * scale)
        width = int(360 * scale)

        families = set(tkfont.families())
        family = next((f for f in ("Segoe UI Variable Text", "Segoe UI", "Cantarell",
                                   "Noto Sans", "DejaVu Sans") if f in families), "TkDefaultFont")
        self.font = tkfont.Font(family=family, size=9)
        btn_font = tkfont.Font(family=family, size=11)

        frame = tk.Frame(root, bg=BG)
        frame.pack(fill="both", expand=True)

        def button(text, cmd):
            b = tk.Label(frame, text=text, bg=BG, fg=FG, font=btn_font,
                         width=2, cursor="hand2")
            b.bind("<Button-1>", lambda e: cmd())
            b.bind("<Enter>", lambda e: b.configure(bg=BG_HOVER))
            b.bind("<Leave>", lambda e: b.configure(bg=BG))
            b.pack(side="left", fill="y")
            self.buttons.append(b)
            return b

        self.prev_btn = button("|◀", self.previous)
        self.play_btn = button("▶", self.toggle)
        self.next_btn = button("▶|", self.next_track)

        self.canvas = tk.Canvas(frame, height=self.H, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(6, 6))
        self.text_id = self.canvas.create_text(0, self.H / 2, anchor="w",
                                               fill=self.colors["fg"], font=self.font, text="")
        self.marq_x = 0

        self.vol_canvas = tk.Canvas(frame, width=int(46 * scale), height=self.H,
                                    bg=BG, highlightthickness=0, bd=0)
        self.vol_canvas.pack(side="left", padx=(0, 8))
        self.draw_volume()

        # arrastar a janela pela área do título
        self.canvas.bind("<ButtonPress-1>", self.drag_start)
        self.canvas.bind("<B1-Motion>", self.drag_move)
        self.canvas.bind("<ButtonRelease-1>", self.drag_end)
        self.canvas.configure(cursor="fleur")

        # roda do mouse ajusta o volume; botão direito abre o menu
        for widget in (root, frame, self.canvas, self.vol_canvas, self.play_btn):
            widget.bind("<MouseWheel>", lambda e: self.change_volume(1 if e.delta > 0 else -1))
            widget.bind("<Button-4>", lambda e: self.change_volume(1))
            widget.bind("<Button-5>", lambda e: self.change_volume(-1))
            widget.bind("<Button-3>", self.show_menu)
        self.vol_canvas.bind("<Button-1>", self.volume_click)
        root.bind("<FocusIn>", lambda e: setattr(self, "focused", True))
        root.bind("<FocusOut>", lambda e: setattr(self, "focused", False))

        self.shuffle_var = tk.BooleanVar(value=self.cfg["shuffle"])
        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="Escolher pasta do Drive…", command=self.ask_folder)
        self.menu.add_command(label="Chave de API (opcional)…", command=self.ask_api_key)
        self.folder_var = tk.StringVar(value=self.cfg["subfolder"])
        self.folder_menu = tk.Menu(self.menu, tearoff=0)
        self.menu.add_cascade(label="Tocar pasta", menu=self.folder_menu)
        self.menu.add_command(label="Recarregar lista", command=self.load_library)
        self.menu.add_checkbutton(label="Ordem aleatória", variable=self.shuffle_var,
                                  command=self.toggle_shuffle)
        self.menu.add_separator()
        self.podcast_menu = tk.Menu(self.menu, tearoff=0)
        self.menu.add_cascade(label="Podcasts", menu=self.podcast_menu)
        self.menu.add_separator()
        self.menu.add_command(label="Ver atalhos", command=self.show_hotkeys)
        self.menu.add_command(label="Limpar músicas baixadas", command=self.clear_cache)
        self.menu.add_separator()
        self.menu.add_command(label="Sair", command=self.quit)

        pos = self.cfg.get("position")
        if pos:
            x, y = pos
        else:
            x = root.winfo_screenwidth() - width - int(12 * scale)
            y = root.winfo_screenheight() - self.H - int(60 * scale)
        root.geometry(f"{width}x{self.H}+{x}+{y}")

    def set_text(self, text):
        self.base_text = text
        if not self.flash_job:
            self._show(text)

    def _show(self, text):
        self.canvas.itemconfigure(self.text_id, text=text)
        self.marq_x = 0
        self.canvas.coords(self.text_id, 0, self.H / 2)

    def flash(self, text, ms=1400):
        if self.flash_job:
            self.root.after_cancel(self.flash_job)
        self._show(text)

        def restore():
            self.flash_job = None
            self._show(self.base_text)
        self.flash_job = self.root.after(ms, restore)

    def marquee(self):
        width = self.canvas.winfo_width()
        bbox = self.canvas.bbox(self.text_id)
        if bbox and (bbox[2] - bbox[0]) > width:
            text_w = bbox[2] - bbox[0]
            self.marq_x -= 1
            if self.marq_x < -text_w - 40:
                self.marq_x = width
            self.canvas.coords(self.text_id, self.marq_x, self.H / 2)
        self.root.after(35, self.marquee)

    def draw_volume(self):
        c = self.vol_canvas
        c.delete("all")
        w = int(c.cget("width"))
        y = self.H / 2
        c.create_line(2, y, w - 2, y, fill=self.colors["track"], width=4, capstyle="round")
        filled = 2 + (w - 4) * self.cfg["volume"]
        if self.cfg["volume"] > 0:
            c.create_line(2, y, filled, y, fill=self.colors["accent"], width=4, capstyle="round")

    def show_menu(self, event):
        self.menu_open = True
        self.set_active(True)
        if self.tracks:
            self.rebuild_folder_menu()
        self.rebuild_podcast_menu()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            # no Windows tk_popup só retorna quando o menu fecha; no Linux retorna na hora,
            # e a verificação de menu aberto em popup_active() cobre o resto
            self.root.after(300, lambda: setattr(self, "menu_open", False))
        self.menu.grab_release()

    def drag_start(self, e):
        self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())
        self._moved = False
        self.dragging = True

    def drag_move(self, e):
        self._moved = True
        self.root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    def drag_end(self, _e):
        self.dragging = False
        if self._moved:
            self.cfg["position"] = [self.root.winfo_x(), self.root.winfo_y()]
            save_config(self.cfg)
        elif not self.tracks and not folder_id_from(self.cfg["folder_url"]):
            self.ask_folder()

    # ------------------------------------------------------------ biblioteca
    def load_library(self):
        fid = folder_id_from(self.cfg["folder_url"])
        if not fid:
            self.set_text("Clique aqui para escolher a pasta do Drive")
            return
        self.set_text("Lendo a pasta do Drive…")
        api_key = self.cfg["api_key"]

        def work():
            try:
                tracks = list_tracks(fid, api_key)
                save_library(fid, tracks)
                self.cmds.put(("library", tracks, None, False))
            except Exception as exc:  # noqa: BLE001
                saved = load_saved_library(fid)
                if saved:  # sem internet: usa a última lista lida dessa pasta
                    self.cmds.put(("library", saved, None, True))
                else:
                    self.cmds.put(("library", [], str(exc), False))
        threading.Thread(target=work, daemon=True).start()

    def on_library(self, tracks, error, offline=False):
        if error:
            self.set_text(f"Não foi possível ler a pasta: {error}")
            return
        if not tracks:
            self.set_text("Nenhum MP3 nessa pasta. Ela está compartilhada como pública?")
            return
        if self.mode == "music":
            self.stop()
        self.tracks = tracks
        self.build_order()
        self.rebuild_folder_menu()
        self.idx = 0
        if self.mode == "music":
            self.set_text(f"{self.folder_label()}: {len(self.order)} músicas  ·  "
                          f"{self.pretty(self.current()['name'])}")
        if offline:
            self.flash("Sem conexão: usando a última lista salva", 3500)

    def build_order(self):
        prefix = self.cfg["subfolder"]
        idxs = [i for i, t in enumerate(self.tracks)
                if not prefix or t["name"].startswith(prefix + "/")]
        if not idxs:  # a subpasta escolhida não existe mais
            self.cfg["subfolder"] = ""
            self.folder_var.set("")
            idxs = list(range(len(self.tracks)))
        self.order = idxs
        if self.cfg["shuffle"]:
            random.shuffle(self.order)

    def folder_label(self):
        return self.cfg["subfolder"].replace("/", " › ") or "Todas"

    def rebuild_folder_menu(self):
        """Monta o submenu 'Tocar pasta' espelhando as subpastas do Drive
        (ex.: Artista › Álbum)."""
        menu = self.folder_menu
        menu.delete(0, "end")
        # conta, para cada pasta (em qualquer nível), quantas faixas existem e quantas
        # já estão no cache; pasta com tudo baixado ganha a marca "offline"
        cached = cached_ids()
        self._counts = {"": [0, 0]}
        tree = {}
        for t in self.tracks:
            node = tree
            parts = t["name"].split("/")[:-1]
            prefixes = [""] + ["/".join(parts[:i + 1]) for i in range(len(parts))]
            for pre in prefixes:
                c = self._counts.setdefault(pre, [0, 0])
                c[0] += 1
                c[1] += t["id"] in cached
            for part in parts:
                node = node.setdefault(part, {})
        menu.add_radiobutton(label=self.folder_menu_label("Todas as músicas", ""),
                             value="", variable=self.folder_var,
                             command=lambda: self.choose_folder(""))
        if tree:
            menu.add_separator()
            self._fill_folder_menu(menu, tree, "")

    def _fill_folder_menu(self, menu, tree, prefix):
        for name in sorted(tree, key=str.lower):
            path = prefix + name
            children = tree[name]
            if children:
                sub = tk.Menu(menu, tearoff=0)
                sub.add_radiobutton(label=self.folder_menu_label(f"Tudo em {name}", path),
                                    value=path,
                                    variable=self.folder_var,
                                    command=lambda p=path: self.choose_folder(p))
                sub.add_separator()
                self._fill_folder_menu(sub, children, path + "/")
                menu.add_cascade(label=self.folder_menu_label(name, path), menu=sub)
            else:
                menu.add_radiobutton(label=self.folder_menu_label(name, path), value=path,
                                     variable=self.folder_var,
                                     command=lambda p=path: self.choose_folder(p))

    def folder_menu_label(self, name, path):
        total, have = self._counts.get(path, (0, 0))
        return f"{name}   (offline)" if total and have == total else name

    def choose_folder(self, path):
        was_playing = self.playing and not self.paused
        self.leave_podcast()
        self.cfg["subfolder"] = path
        self.folder_var.set(path)
        save_config(self.cfg)
        self.stop()
        self.build_order()
        self.idx = 0
        if was_playing:
            self.play_index(0)
        else:
            self.set_text(f"{self.folder_label()}: {len(self.order)} músicas  ·  "
                          f"{self.pretty(self.current()['name'])}")

    def current(self):
        return self.tracks[self.order[self.idx]]

    @staticmethod
    def pretty(name):
        """'Artista/Álbum/01 Faixa.mp3' vira 'Álbum — 01 Faixa'."""
        parts = name.split("/")
        song = re.sub(r"\.mp3$", "", parts[-1], flags=re.I)
        return f"{parts[-2]} — {song}" if len(parts) > 1 else song

    # ------------------------------------------------------------ reprodução
    def play_index(self, i):
        if not self.tracks:
            return
        self.leave_podcast()
        self.idx = i % len(self.order)
        track = self.current()
        self.token += 1
        token = self.token
        pygame.mixer.music.stop()
        self.loading = self.playing = True
        self.paused = False
        self.play_btn.configure(text="‖")
        self.set_text(f"Baixando: {self.pretty(track['name'])}")
        api_key = self.cfg["api_key"]
        keep = self.protected_ids()
        limit = self.cfg["cache_limit_mb"]

        def work():
            try:
                path = ensure_local(track, api_key)
                prune_cache(limit, keep)
                self.cmds.put(("loaded", token, path, None))
            except Exception as exc:  # noqa: BLE001
                self.cmds.put(("loaded", token, None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def on_loaded(self, token, path, error):
        if token != self.token:
            return
        self.loading = False
        track = self.current()
        if error:
            self.playing = False
            self.play_btn.configure(text="▶")
            self.set_text(f"Erro ao baixar {self.pretty(track['name'])}: {error}")
            return
        try:
            pygame.mixer.music.load(str(path))
            pygame.mixer.music.set_volume(self.cfg["volume"])
            pygame.mixer.music.play()
        except pygame.error as exc:
            self.playing = False
            self.play_btn.configure(text="▶")
            self.set_text(f"Não consegui tocar o arquivo: {exc}")
            return
        self.set_text(self.pretty(track["name"]))
        self.prefetch_next()

    def prefetch_next(self):
        if len(self.order) < 2:
            return
        nxt = self.tracks[self.order[(self.idx + 1) % len(self.order)]]
        api_key = self.cfg["api_key"]
        keep = self.protected_ids()
        limit = self.cfg["cache_limit_mb"]

        def work():
            try:
                ensure_local(nxt, api_key)
                prune_cache(limit, keep)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=work, daemon=True).start()

    def protected_ids(self):
        """IDs que o limpador do cache não pode apagar: a faixa atual e a próxima."""
        if not self.order:
            return set()
        n = len(self.order)
        return {self.tracks[self.order[self.idx % n]]["id"],
                self.tracks[self.order[(self.idx + 1) % n]]["id"]}

    def toggle(self):
        if self.mode == "podcast":
            return self.pod_toggle()
        if not self.tracks or self.loading:
            return
        if not self.playing:
            self.play_index(self.idx)
        elif self.paused:
            pygame.mixer.music.unpause()
            self.paused = False
            self.play_btn.configure(text="‖")
            self.set_text(self.pretty(self.current()["name"]))
        else:
            pygame.mixer.music.pause()
            self.paused = True
            self.play_btn.configure(text="▶")
            self.set_text(f"Pausado  ·  {self.pretty(self.current()['name'])}")

    def next_track(self):
        if self.mode == "podcast":
            return self.pod_skip(self.cfg["podcast_skip_s"])
        if self.tracks:
            self.play_index(self.idx + 1)

    def previous(self):
        if self.mode == "podcast":
            return self.pod_skip(-self.cfg["podcast_skip_s"])
        if not self.tracks:
            return
        if self.playing and not self.loading and pygame.mixer.music.get_pos() > 3000:
            pygame.mixer.music.play()  # volta ao início da faixa atual
            self.paused = False
            self.play_btn.configure(text="‖")
        else:
            self.play_index(self.idx - 1)

    def stop(self):
        self.token += 1
        pygame.mixer.music.stop()
        self.playing = self.paused = self.loading = False
        self.play_btn.configure(text="▶")

    def change_volume(self, direction):
        step = self.cfg["volume_step"]
        vol = round(min(1.0, max(0.0, self.cfg["volume"] + direction * step)), 3)
        self.cfg["volume"] = vol
        pygame.mixer.music.set_volume(vol)
        self.draw_volume()
        self.flash(f"Volume {round(vol * 100)}%")
        save_config(self.cfg)

    def volume_click(self, e):
        w = int(self.vol_canvas.cget("width"))
        self.cfg["volume"] = min(1.0, max(0.0, (e.x - 2) / (w - 4)))
        self.change_volume(0)

    def toggle_shuffle(self):
        self.cfg["shuffle"] = self.shuffle_var.get()
        save_config(self.cfg)
        if self.tracks:
            current = self.order[self.idx]
            self.build_order()
            self.idx = self.order.index(current)

    # ------------------------------------------------------------ atalhos
    def start_hotkeys(self):
        actions = {
            "play_pause": self.toggle,
            "volume_up": lambda: self.change_volume(1),
            "volume_down": lambda: self.change_volume(-1),
            "next": self.next_track,
            "previous": self.previous,
        }
        mapping = {}
        for name, combo in self.cfg["hotkeys"].items():
            if name in actions and combo:
                mapping[combo] = lambda n=name: self.cmds.put(("action", n))
        self._actions = actions
        try:
            self.hotkey_listener = keyboard.GlobalHotKeys(mapping)
            self.hotkey_listener.daemon = True
            self.hotkey_listener.start()
        except Exception as exc:  # noqa: BLE001
            self.root.after(500, lambda: self.flash(f"Atalhos indisponíveis: {exc}", 5000))

    def on_action(self, name):
        self._actions[name]()

    def show_hotkeys(self):
        labels = {
            "play_pause": "Pausar / continuar",
            "volume_up": "Aumentar volume",
            "volume_down": "Diminuir volume",
            "next": "Próxima (podcast: avança 30 s)",
            "previous": "Anterior (podcast: volta 30 s)",
        }
        lines = [f"{labels[k]}:  {v}" for k, v in self.cfg["hotkeys"].items() if k in labels]
        lines += ["", "Para mudar, edite o arquivo abaixo e reabra o app:", str(CONFIG_FILE)]
        save_config(self.cfg)
        messagebox.showinfo("Atalhos", "\n".join(lines), parent=self.root)

    # ------------------------------------------------------------ menu
    def ask_folder(self):
        url = simpledialog.askstring(
            "Pasta do Google Drive",
            "Cole o link da pasta pública (compartilhada com\n"
            "“Qualquer pessoa com o link”):",
            initialvalue=self.cfg["folder_url"], parent=self.root)
        if url is None:
            return
        if not folder_id_from(url):
            messagebox.showerror("Link inválido",
                                 "Não encontrei o ID da pasta nesse link.", parent=self.root)
            return
        self.cfg["folder_url"] = url.strip()
        save_config(self.cfg)
        self.load_library()

    def ask_api_key(self):
        key = simpledialog.askstring(
            "Chave de API do Google",
            "Opcional. Sem chave, o app lê até 50 arquivos por pasta.\n"
            "Com uma chave da Google Drive API não há limite.\n"
            "Deixe vazio para não usar.",
            initialvalue=self.cfg["api_key"], parent=self.root)
        if key is None:
            return
        self.cfg["api_key"] = key.strip()
        save_config(self.cfg)
        self.load_library()

    def clear_cache(self):
        if self.mode == "music":
            self.stop()
        for pattern in ("*.mp3", "*.part"):  # só músicas; os podcasts ficam em outra pasta
            for f in CACHE_DIR.glob(pattern):
                try:
                    f.unlink()
                except OSError:
                    pass
        self.flash("Músicas baixadas removidas")
        if self.tracks and self.mode == "music":
            self.set_text(self.pretty(self.current()["name"]))

    def save_cfg(self):
        save_config(self.cfg)

    def quit(self):
        self.pod_save_position()
        save_config(self.cfg)
        if self.hotkey_listener:
            self.hotkey_listener.stop()
        pygame.mixer.quit()
        self.root.destroy()

    # ------------------------------------------------------------ laço
    def tick(self):
        try:
            while True:
                cmd, *args = self.cmds.get_nowait()
                getattr(self, f"on_{cmd}")(*args)
        except queue.Empty:
            pass
        if (self.playing and not self.paused and not self.loading
                and not pygame.mixer.music.get_busy()):
            if self.mode == "podcast":
                self.on_episode_end()
            else:
                self.next_track()
        if self.mode == "podcast" and time.time() - self.last_pos_save > 5:
            self.pod_save_position()
        self.root.after(200, self.tick)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    DrivePlayer().run()
