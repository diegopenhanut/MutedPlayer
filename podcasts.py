"""
Podcasts por RSS para o Drive Player.

- Lê os N episódios mais recentes de cada feed (padrão: 5).
- Baixa sozinho só o episódio mais recente; os outros são baixados quando você pede.
- Guarda a posição de cada episódio para continuar de onde parou.
- Busca novos podcasts no catálogo público do Apple Podcasts.
"""
import hashlib
import json
import re
import threading
import time
import tkinter as tk
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from tkinter import messagebox, simpledialog

import pygame
import requests

ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
HEADERS = {"User-Agent": "DrivePlayer/1.0 (+podcast)"}

DEFAULT_PODCASTS = [
    # O feed do WAN Show é descoberto pelo ID do Apple Podcasts na primeira execução.
    {"title": "The WAN Show", "feed": "", "apple_id": "1062997995"},
    {"title": "The Vergecast", "feed": "https://feeds.megaphone.fm/vergecast", "apple_id": ""},
]


# ---------------------------------------------------------------- utilitários
def parse_duration(text):
    """'1:02:03', '62:03' ou '3723' -> segundos."""
    if not text:
        return 0
    try:
        total = 0.0
        for part in text.strip().split(":"):
            total = total * 60 + float(part)
        return int(total)
    except ValueError:
        return 0


def fmt_time(seconds):
    seconds = int(max(0, seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def itunes_feed(apple_id):
    r = requests.get("https://itunes.apple.com/lookup",
                     params={"id": apple_id, "entity": "podcast"}, timeout=20, headers=HEADERS)
    r.raise_for_status()
    for item in r.json().get("results", []):
        if item.get("feedUrl"):
            return item["feedUrl"], item.get("collectionName", "")
    raise RuntimeError("o Apple Podcasts não informou o feed desse podcast")


def itunes_search(term, limit=15):
    r = requests.get("https://itunes.apple.com/search",
                     params={"term": term, "media": "podcast", "entity": "podcast",
                             "limit": limit}, timeout=20, headers=HEADERS)
    r.raise_for_status()
    return [{"title": i.get("collectionName", ""), "author": i.get("artistName", ""),
             "feed": i["feedUrl"]}
            for i in r.json().get("results", []) if i.get("feedUrl")]


def fetch_feed(url, count):
    """Retorna (título do podcast, [episódios mais recentes])."""
    r = requests.get(url, timeout=30, headers=HEADERS)
    r.raise_for_status()
    channel = ET.fromstring(r.content).find("channel")
    if channel is None:
        raise RuntimeError("esse link não parece um feed RSS de podcast")
    title = (channel.findtext("title") or url).strip()
    episodes = []
    for item in channel.findall("item"):
        enc = item.find("enclosure")
        if enc is None or not enc.get("url"):
            continue
        try:
            date = parsedate_to_datetime(item.findtext("pubDate") or "").timestamp()
        except Exception:  # noqa: BLE001
            date = 0
        episodes.append({
            "guid": (item.findtext("guid") or enc.get("url")).strip(),
            "title": (item.findtext("title") or "Sem título").strip(),
            "url": enc.get("url"),
            "date": date,
            "duration": parse_duration(item.findtext(ITUNES_NS + "duration")),
        })
    episodes.sort(key=lambda e: e["date"], reverse=True)
    return title, episodes[:count]


def download_file(url, dest, progress=None):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    with requests.get(url, stream=True, timeout=60, headers=HEADERS) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done, last = 0, -1
        with open(tmp, "wb") as fh:
            for chunk in r.iter_content(256 * 1024):
                fh.write(chunk)
                done += len(chunk)
                if progress and total:
                    pct = min(99, int(done * 100 / total))
                    if pct != last:
                        last = pct
                        progress(pct)
    tmp.replace(dest)


# ---------------------------------------------------------------- mixin do app
class PodcastMixin:
    """Funções de podcast do DrivePlayer. Usa self.root, self.cmds, self.cfg,
    self.set_text, self.flash, self.play_btn, self.prev_btn, self.next_btn,
    self.token, self.stop e self.save_cfg, definidos na classe principal."""

    # ------------------------------------------------------------ estado
    def init_podcasts(self, pod_dir, state_file):
        self.pod_dir = pod_dir
        self.pod_state_file = state_file
        try:
            self.pod_state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.pod_state = {}
        self.pod_state.setdefault("feeds", {})      # feed -> {title, episodes}
        self.pod_state.setdefault("episodes", {})   # guid -> {pos, done, manual, removed}
        self.mode = "music"
        self.episode = None
        self.ep_start = 0.0
        self.pod_downloads = {}  # guid -> % baixado
        self.pending_play = None
        self.last_pos_save = time.time()
        self.root.after(2000, self.refresh_podcasts)

    def save_pod_state(self):
        try:
            self.pod_state_file.parent.mkdir(parents=True, exist_ok=True)
            self.pod_state_file.write_text(json.dumps(self.pod_state, ensure_ascii=False),
                                           encoding="utf-8")
        except OSError:
            pass

    def ep_info(self, guid):
        return self.pod_state["episodes"].setdefault(
            guid, {"pos": 0, "done": False, "manual": False, "removed": False})

    def ep_path(self, ep):
        return self.pod_dir / (hashlib.sha1(ep["guid"].encode()).hexdigest()[:20] + ".mp3")

    def ep_cached(self, ep):
        p = self.ep_path(ep)
        return p.exists() and p.stat().st_size > 0

    def pod_feeds(self):
        for p in self.cfg["podcasts"]:
            yield p, self.pod_state["feeds"].get(p.get("feed") or "")

    # ------------------------------------------------------------ feeds
    def refresh_podcasts(self, schedule=True, notify=False):
        pods = [dict(p) for p in self.cfg["podcasts"]]
        count = self.cfg["podcast_episodes"]

        def work():
            for p in pods:
                name = p.get("title") or p.get("feed") or "podcast"
                try:
                    feed = p.get("feed")
                    if not feed and p.get("apple_id"):
                        feed, _ = itunes_feed(p["apple_id"])
                        self.cmds.put(("pod_resolved", p["apple_id"], feed))
                    if not feed:
                        continue
                    title, eps = fetch_feed(feed, count)
                    self.cmds.put(("pod_feed", feed, title, eps))
                except Exception as exc:  # noqa: BLE001
                    if notify:
                        self.cmds.put(("pod_error", name, str(exc)))
            self.cmds.put(("pod_refreshed",))
        threading.Thread(target=work, daemon=True).start()
        if schedule:
            self.root.after(60 * 60 * 1000, self.refresh_podcasts)  # de hora em hora

    def on_pod_resolved(self, apple_id, feed):
        for p in self.cfg["podcasts"]:
            if p.get("apple_id") == apple_id and not p.get("feed"):
                p["feed"] = feed
        self.save_cfg()

    def on_pod_feed(self, feed, title, eps):
        for e in eps:
            e["feed"] = feed
        self.pod_state["feeds"][feed] = {"title": title, "episodes": eps}
        for p in self.cfg["podcasts"]:
            if p.get("feed") == feed and not p.get("title"):
                p["title"] = title
                self.save_cfg()
        self.save_pod_state()

    def on_pod_error(self, name, error):
        self.flash(f"{name}: {error}", 4000)

    def on_pod_refreshed(self):
        self.pod_cleanup()
        # baixa sozinho apenas o episódio mais recente de cada podcast
        for _p, fs in self.pod_feeds():
            if fs and fs["episodes"]:
                ep = fs["episodes"][0]
                info = self.pod_state["episodes"].get(ep["guid"], {})
                if not info.get("done") and not info.get("removed") and not self.ep_cached(ep):
                    self.pod_download(ep)

    def pod_cleanup(self):
        """Mantém no disco: o episódio mais recente, os baixados por você, os que você
        começou a ouvir e o que está tocando. Apaga o resto, inclusive episódios que
        saíram da lista dos mais recentes."""
        keep, valid = set(), set()
        for _p, fs in self.pod_feeds():
            for i, ep in enumerate((fs or {}).get("episodes", [])):
                g = ep["guid"]
                valid.add(g)
                info = self.pod_state["episodes"].get(g, {})
                in_progress = info.get("pos", 0) > 0 and not info.get("done")
                playing = self.episode is not None and self.episode["guid"] == g
                if (i == 0 or info.get("manual") or in_progress or playing
                        or g in self.pod_downloads):
                    keep.add(self.ep_path(ep).name)
        if self.pod_dir.exists():
            for f in self.pod_dir.iterdir():
                if f.suffix == ".part":
                    try:
                        if time.time() - f.stat().st_mtime > 86400:
                            f.unlink()
                    except OSError:
                        pass
                elif f.name not in keep:
                    try:
                        f.unlink()
                    except OSError:
                        pass
        self.pod_state["episodes"] = {g: v for g, v in self.pod_state["episodes"].items()
                                      if g in valid}
        self.save_pod_state()

    # ------------------------------------------------------------ downloads
    def pod_download(self, ep, manual=False):
        g = ep["guid"]
        if manual:
            info = self.ep_info(g)
            info["manual"], info["removed"] = True, False
            self.save_pod_state()
        if g in self.pod_downloads or self.ep_cached(ep):
            return
        self.pod_downloads[g] = 0
        dest = self.ep_path(ep)

        def work():
            try:
                download_file(ep["url"], dest, lambda pct: self.cmds.put(("pod_progress", g, pct)))
                self.cmds.put(("pod_done", g, None))
            except Exception as exc:  # noqa: BLE001
                self.cmds.put(("pod_done", g, str(exc)))
        threading.Thread(target=work, daemon=True).start()
        if manual:
            self.flash("Baixando episódio em segundo plano…", 2000)

    def on_pod_progress(self, g, pct):
        if g in self.pod_downloads:
            self.pod_downloads[g] = pct
        if self.pending_play and self.pending_play["guid"] == g:
            self.set_text(f"Baixando episódio… {pct}%")

    def on_pod_done(self, g, error):
        self.pod_downloads.pop(g, None)
        pending = self.pending_play
        if pending and pending["guid"] == g:
            self.pending_play = None
            if error:
                self.loading = self.playing = False
                self.play_btn.configure(text="▶")
                self.set_text(f"Erro ao baixar o episódio: {error}")
            else:
                self._start_episode(pending)
        elif error:
            self.flash(f"Falha ao baixar episódio: {error}", 4000)

    def pod_remove_download(self, ep):
        try:
            self.ep_path(ep).unlink()
        except OSError:
            pass
        info = self.ep_info(ep["guid"])
        info["manual"], info["removed"] = False, True  # não baixar de novo sozinho
        self.save_pod_state()
        self.flash("Download removido")

    def pod_mark(self, ep, done):
        info = self.ep_info(ep["guid"])
        info["done"], info["pos"] = done, 0
        self.save_pod_state()

    # ------------------------------------------------------------ reprodução
    def play_episode(self, ep, show):
        self.pod_save_position()
        self.token += 1  # cancela qualquer música que estivesse carregando
        pygame.mixer.music.stop()
        self.mode = "podcast"
        self.episode = dict(ep, show=show)
        self.update_skip_buttons()
        self.playing, self.paused, self.loading = True, False, True
        self.play_btn.configure(text="‖")
        if self.ep_cached(ep):
            self._start_episode(self.episode)
        else:
            self.pending_play = self.episode
            self.set_text(f"Baixando episódio… {self.pod_downloads.get(ep['guid'], 0)}%")
            self.pod_download(ep)

    def _start_episode(self, ep):
        if self.mode != "podcast" or self.episode is None or self.episode["guid"] != ep["guid"]:
            return
        info = self.ep_info(ep["guid"])
        if info.get("done"):
            info["done"], info["pos"] = False, 0
        pos = float(info.get("pos", 0))
        try:
            pygame.mixer.music.load(str(self.ep_path(ep)))
            pygame.mixer.music.set_volume(self.cfg["volume"])
            pygame.mixer.music.play(start=pos)
        except pygame.error as exc:
            self.loading = self.playing = False
            self.play_btn.configure(text="▶")
            self.set_text(f"Não consegui tocar o episódio: {exc}")
            return
        self.ep_start = pos
        self.loading, self.playing, self.paused = False, True, False
        self.play_btn.configure(text="‖")
        self.set_text(self.episode_text())
        if pos > 5:
            self.flash(f"Continuando de {fmt_time(pos)}", 2000)
        self.save_pod_state()

    def episode_text(self):
        return f"{self.episode['show']} — {self.episode['title']}"

    def ep_position(self):
        if not self.episode:
            return 0.0
        if self.loading or not self.playing:
            return float(self.ep_info(self.episode["guid"]).get("pos", 0))
        return self.ep_start + max(0, pygame.mixer.music.get_pos()) / 1000

    def pod_save_position(self):
        if self.mode == "podcast" and self.episode and self.playing and not self.loading:
            self.ep_info(self.episode["guid"])["pos"] = round(self.ep_position(), 1)
            self.save_pod_state()
        self.last_pos_save = time.time()

    def pod_toggle(self):
        if not self.episode or self.loading:
            return
        if not self.playing:
            self.play_episode(self.episode, self.episode["show"])
        elif self.paused:
            pygame.mixer.music.unpause()
            self.paused = False
            self.play_btn.configure(text="‖")
            self.set_text(self.episode_text())
        else:
            pygame.mixer.music.pause()
            self.paused = True
            self.play_btn.configure(text="▶")
            self.pod_save_position()
            self.set_text(f"Pausado  ·  {self.episode_text()}")

    def pod_skip(self, delta):
        if not self.episode or self.loading or not self.playing:
            return
        duration = self.episode.get("duration") or 0
        pos = max(0.0, self.ep_position() + delta)
        if duration:
            pos = min(pos, duration - 1)
        was_paused = self.paused
        pygame.mixer.music.play(start=pos)
        if was_paused:
            pygame.mixer.music.pause()
        self.ep_start = pos
        self.pod_save_position()
        sign = "+" if delta > 0 else "−"
        total = f" / {fmt_time(duration)}" if duration else ""
        self.flash(f"{sign}{abs(delta)} s   ·   {fmt_time(pos)}{total}")

    def on_episode_end(self):
        info = self.ep_info(self.episode["guid"])
        info["done"], info["pos"] = True, 0
        self.save_pod_state()
        self.playing = self.paused = False
        self.play_btn.configure(text="▶")
        self.set_text(f"Fim  ·  {self.episode_text()}")

    def leave_podcast(self):
        if self.mode != "podcast":
            return
        self.pod_save_position()
        self.pending_play = None
        self.mode = "music"
        self.loading = False
        self.update_skip_buttons()

    def back_to_music(self):
        self.leave_podcast()
        self.stop()
        self.set_text(self.pretty(self.current()["name"]) if self.tracks else "Músicas")

    def update_skip_buttons(self):
        if self.mode == "podcast":
            s = self.cfg["podcast_skip_s"]
            self.prev_btn.configure(text=f"-{s}", width=3)
            self.next_btn.configure(text=f"+{s}", width=3)
        else:
            self.prev_btn.configure(text="|◀", width=2)
            self.next_btn.configure(text="▶|", width=2)

    # ------------------------------------------------------------ menu
    def rebuild_podcast_menu(self):
        m = self.podcast_menu
        m.delete(0, "end")
        if self.mode == "podcast":
            m.add_command(label="Voltar para as músicas", command=self.back_to_music)
            m.add_separator()
        m.add_command(label="Buscar podcast…", command=self.open_podcast_search)
        m.add_command(label="Adicionar por link ou RSS…", command=self.ask_podcast_link)
        m.add_command(label="Atualizar episódios", command=self.manual_refresh)
        pods = list(self.pod_feeds())
        if pods:
            m.add_separator()
        for p, fs in pods:
            name = p.get("title") or (fs or {}).get("title") or "Podcast"
            sub = tk.Menu(m, tearoff=0)
            if not fs:
                sub.add_command(label="(sem episódios ainda: verifique a conexão)",
                                state="disabled")
            else:
                for i, ep in enumerate(fs["episodes"]):
                    ep_menu = tk.Menu(sub, tearoff=0)
                    self._fill_episode_menu(ep_menu, ep, name)
                    sub.add_cascade(label=self.episode_menu_label(ep), menu=ep_menu)
            sub.add_separator()
            sub.add_command(label="Remover este podcast",
                            command=lambda p=p, n=name: self.remove_podcast(p, n))
            m.add_cascade(label=name, menu=sub)

    def episode_menu_label(self, ep):
        g = ep["guid"]
        info = self.pod_state["episodes"].get(g, {})
        title = ep["title"] if len(ep["title"]) <= 60 else ep["title"][:57] + "…"
        tags = []
        if self.mode == "podcast" and self.episode and self.episode["guid"] == g:
            tags.append("tocando")
        if info.get("done"):
            tags.append("ouvido")
        elif info.get("pos", 0) > 0:
            tags.append(f"parou em {fmt_time(info['pos'])}")
        if g in self.pod_downloads:
            tags.append(f"baixando {self.pod_downloads[g]}%")
        elif self.ep_cached(ep):
            tags.append("offline")
        return title + (f"   ({', '.join(tags)})" if tags else "")

    def _fill_episode_menu(self, menu, ep, show):
        g = ep["guid"]
        info = self.pod_state["episodes"].get(g, {})
        cached, downloading = self.ep_cached(ep), g in self.pod_downloads
        is_current = self.mode == "podcast" and self.episode and self.episode["guid"] == g
        label = "Continuar" if info.get("pos", 0) > 0 and not info.get("done") else "Tocar"
        if not cached and not downloading:
            label += " (baixa antes de tocar)"
        menu.add_command(label=label, command=lambda: self.play_episode(ep, show))
        if downloading:
            menu.add_command(label=f"Baixando… {self.pod_downloads[g]}%", state="disabled")
        elif not cached:
            menu.add_command(label="Baixar", command=lambda: self.pod_download(ep, manual=True))
        elif not is_current:
            menu.add_command(label="Remover download", command=lambda: self.pod_remove_download(ep))
        if info.get("done"):
            menu.add_command(label="Marcar como não ouvido", command=lambda: self.pod_mark(ep, False))
        elif not is_current:
            menu.add_command(label="Marcar como ouvido", command=lambda: self.pod_mark(ep, True))
        if ep.get("duration"):
            menu.add_separator()
            menu.add_command(label=f"Duração: {fmt_time(ep['duration'])}", state="disabled")

    def manual_refresh(self):
        self.flash("Atualizando podcasts…", 2000)
        self.refresh_podcasts(schedule=False, notify=True)

    def remove_podcast(self, p, name):
        if not messagebox.askyesno("Remover podcast",
                                   f"Remover “{name}” e os episódios baixados?",
                                   parent=self.root):
            return
        if self.mode == "podcast" and self.episode and self.episode.get("feed") == p.get("feed"):
            self.back_to_music()
            self.episode = None
        self.cfg["podcasts"] = [x for x in self.cfg["podcasts"] if x is not p]
        self.save_cfg()
        self.pod_state["feeds"].pop(p.get("feed") or "", None)
        self.pod_cleanup()

    def add_podcast(self, feed="", apple_id="", title=""):
        for p in self.cfg["podcasts"]:
            if (feed and p.get("feed") == feed) or (apple_id and p.get("apple_id") == apple_id):
                self.flash("Esse podcast já está na lista", 2500)
                return False
        self.cfg["podcasts"].append({"title": title, "feed": feed, "apple_id": apple_id})
        self.save_cfg()
        self.flash(f"Adicionado: {title or 'podcast'}. Buscando episódios…", 3000)
        self.refresh_podcasts(schedule=False, notify=True)
        return True

    def ask_podcast_link(self):
        text = simpledialog.askstring(
            "Adicionar podcast",
            "Cole o link do feed RSS ou da página do podcast no Apple Podcasts:",
            parent=self.root)
        if not text:
            return
        text = text.strip()
        m = re.search(r"podcasts\.apple\.com/.*?id(\d+)", text)
        if m:
            self.add_podcast(apple_id=m.group(1))
        elif text.startswith(("http://", "https://")):
            self.add_podcast(feed=text)
        else:
            messagebox.showerror("Link inválido",
                                 "Use um link https:// de feed RSS ou do Apple Podcasts.",
                                 parent=self.root)

    # ------------------------------------------------------------ busca
    def open_podcast_search(self):
        s = getattr(self, "_search", None)
        if s and s["win"].winfo_exists():
            s["win"].lift()
            return
        win = tk.Toplevel(self.root)
        win.title("Buscar podcast")
        win.attributes("-topmost", True)
        win.configure(padx=12, pady=12)
        entry = tk.Entry(win, width=42)
        entry.grid(row=0, column=0, sticky="ew")
        search_btn = tk.Button(win, text="Buscar")
        search_btn.grid(row=0, column=1, padx=(6, 0))
        lb = tk.Listbox(win, height=12, width=64, activestyle="none")
        lb.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=8)
        status = tk.Label(win, text="Busca no catálogo do Apple Podcasts", anchor="w", fg="gray")
        status.grid(row=2, column=0, sticky="ew")
        add_btn = tk.Button(win, text="Adicionar", state="disabled")
        add_btn.grid(row=2, column=1, padx=(6, 0))
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        self._search = {"win": win, "lb": lb, "status": status, "add": add_btn,
                        "results": [], "token": 0}

        def do_search(_e=None):
            term = entry.get().strip()
            if not term:
                return
            self._search["token"] += 1
            token = self._search["token"]
            status.configure(text="Buscando…")
            lb.delete(0, "end")
            add_btn.configure(state="disabled")

            def work():
                try:
                    self.cmds.put(("pod_search", token, itunes_search(term), None))
                except Exception as exc:  # noqa: BLE001
                    self.cmds.put(("pod_search", token, [], str(exc)))
            threading.Thread(target=work, daemon=True).start()

        def do_add(_e=None):
            sel = lb.curselection()
            if not sel:
                return
            r = self._search["results"][sel[0]]
            if self.add_podcast(feed=r["feed"], title=r["title"]):
                status.configure(text=f"Adicionado: {r['title']}")
                lb.delete(sel[0])
                lb.insert(sel[0], f"{r['title']}  —  {r['author']}   (adicionado)")

        search_btn.configure(command=do_search)
        entry.bind("<Return>", do_search)
        add_btn.configure(command=do_add)
        lb.bind("<Double-Button-1>", do_add)
        lb.bind("<<ListboxSelect>>",
                lambda e: add_btn.configure(state="normal" if lb.curselection() else "disabled"))

        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_width()) // 2
        y = (win.winfo_screenheight() - win.winfo_height()) // 3
        win.geometry(f"+{x}+{y}")
        entry.focus_set()

    def on_pod_search(self, token, results, error):
        s = getattr(self, "_search", None)
        if not s or token != s["token"] or not s["win"].winfo_exists():
            return
        s["results"] = results
        if error:
            s["status"].configure(text=f"Erro na busca: {error}")
            return
        added = {p.get("feed") for p in self.cfg["podcasts"]}
        for r in results:
            mark = "   (já adicionado)" if r["feed"] in added else ""
            s["lb"].insert("end", f"{r['title']}  —  {r['author']}{mark}")
        s["status"].configure(text=f"{len(results)} resultado(s). Clique duas vezes para adicionar."
                              if results else "Nada encontrado.")
