import os
import json
import time
import threading
import re
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, List, Tuple as Tup

import tkinter as tk
from tkinter import ttk

from dotenv import load_dotenv
import lyricsgenius
import atexit

# Windows-only imports
import win32gui
import win32con
import win32api
import ctypes
import win32process

try:
    import psutil  # opcional, para nombre del proceso
except Exception:
    psutil = None


@dataclass
class Config:
    polling_ms: int = 2000
    max_chars_per_line: int = 80
    max_lines: int = 40
    cache_file: str = ".lyrics_cache.json"
    overlay_bg: str = "#111111"
    overlay_fg: str = "#f2f2f2"
    overlay_font: str = "Segoe UI"
    overlay_font_size: int = 12
    overlay_alpha: float = 0.45
    overlay_width: int = 200
    overlay_height: int = 400
    margin_px: int = 10


class WindowUtils:
    @staticmethod
    def get_active_window() -> int:
        return win32gui.GetForegroundWindow()

    @staticmethod
    def get_window_title(hwnd: int) -> str:
        if not hwnd:
            return ""
        length = win32gui.GetWindowTextLength(hwnd)
        if length == 0:
            return ""
        return win32gui.GetWindowText(hwnd)

    @staticmethod
    def get_process_name_from_hwnd(hwnd: int) -> str:
        try:
            if not hwnd:
                return ""
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return ""
            if psutil is not None:
                try:
                    p = psutil.Process(pid)
                    return (p.name() or "").strip()
                except Exception:
                    return ""
            return ""
        except Exception:
            return ""

    @staticmethod
    def enum_top_windows() -> List[Tup[int, str, str]]:
        windows: List[Tup[int, str, str]] = []
        def _cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = WindowUtils.get_window_title(hwnd)
            if not title:
                return True
            proc = WindowUtils.get_process_name_from_hwnd(hwnd)
            windows.append((hwnd, title, proc))
            return True
        win32gui.EnumWindows(_cb, None)
        return windows

    @staticmethod
    def make_window_click_through(hwnd: int) -> None:
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        ex_style |= win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex_style)

    @staticmethod
    def remove_click_through(hwnd: int) -> None:
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        ex_style &= ~(win32con.WS_EX_TRANSPARENT)
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex_style)


class GeniusClient:
    def __init__(self, token: str, cache_file: str):
        self.genius = lyricsgenius.Genius(
            token,
            verbose=False,
            skip_non_songs=True,
            remove_section_headers=True,
            timeout=10,
        )
        self.cache_file = cache_file
        self.cache: Dict[str, str] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        try:
            if os.path.exists(self.cache_file):
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self.cache = json.load(f)
        except Exception:
            self.cache = {}

    def _save_cache(self) -> None:
        try:
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _normalize_term(self, s: Optional[str]) -> str:
        if not s:
            return ""
        s2 = s
        s2 = re.sub(r"\s*[\[(].*?[\])]", "", s2)  # quita paréntesis/brackets
        s2 = re.sub(r"feat\.|ft\.|con\s+", " ", s2, flags=re.IGNORECASE)
        s2 = re.sub(r"[^\w\s'áéíóúñÁÉÍÓÚÑ-]", " ", s2)
        s2 = re.sub(r"\s+", " ", s2).strip()
        return s2

    def get_lyrics(self, title: str, artist: Optional[str], raw_query: Optional[str] = None) -> Optional[str]:
        def cache_and_return(k: str, text: str) -> str:
            self.cache[k] = text
            self._save_cache()
            return text

        nt = self._normalize_term(title)
        na = self._normalize_term(artist) if artist else ""
        nq = self._normalize_term(raw_query) if raw_query else ""

        candidates = []
        norm_key = lambda t, a: f"{(t or '').strip().lower()}__{(a or '').strip().lower()}".strip("_")
        key_main = norm_key(nt or title, na or artist)
        if key_main:
            candidates.append((nt or title, na or artist, key_main))
        if (na and nt):
            candidates.append((na, nt, norm_key(na, nt)))  # swap
        if nt:
            candidates.append((nt, None, norm_key(nt, None)))
        if nq:
            candidates.append((nq, None, norm_key(nq, None)))

        # Cache hit primero
        for _, _, k in candidates:
            if k in self.cache:
                print(f"[genius] cache hit: {k}")
                return self.cache[k]

        # Intentos directos
        for t, a, k in candidates:
            try:
                print(f"[genius] intento directo: title='{t}' artist='{a}'")
                if a:
                    song = self.genius.search_song(title=t, artist=a)
                else:
                    song = self.genius.search_song(t)
                if song and song.lyrics:
                    print("[genius] encontrado por intento directo")
                    return cache_and_return(k, song.lyrics)
            except Exception as e:
                print(f"[genius] error intento directo: {e}")
                continue

        # Búsqueda por lista de candidatos
        try:
            query = (f"{nt} {na}" if na else nt) or nq
            query = (query or title or raw_query or "").strip()
            if query:
                print(f"[genius] search_songs: '{query}'")
                res = self.genius.search_songs(query, per_page=5)
                hits = (res or {}).get('hits') or []
                def score(hit: dict) -> int:
                    full = (hit.get('result', {}).get('full_title') or '').lower()
                    count = 0
                    for term in filter(None, [nt.lower(), na.lower() if na else None]):
                        if term and term in full:
                            count += 1
                    return count
                hits_sorted = sorted(hits, key=score, reverse=True)
                for hit in hits_sorted[:3]:
                    result = hit.get('result') or {}
                    ht = result.get('title') or ''
                    ha = (result.get('primary_artist') or {}).get('name') or ''
                    ht_n = self._normalize_term(ht)
                    ha_n = self._normalize_term(ha)
                    if not ht_n:
                        continue
                    k = norm_key(ht_n, ha_n)
                    if k in self.cache:
                        print(f"[genius] cache hit candidato: {k}")
                        return self.cache[k]
                    print(f"[genius] intento candidato: title='{ht_n}' artist='{ha_n}'")
                    try:
                        song = self.genius.search_song(title=ht_n, artist=ha_n or None)
                        if song and song.lyrics:
                            print("[genius] encontrado por candidato")
                            return cache_and_return(k, song.lyrics)
                    except Exception as e:
                        print(f"[genius] error candidato: {e}")
                        continue
        except Exception as e:
            print(f"[genius] error search_songs: {e}")

        print("[genius] no se encontraron letras")
        return None


_BRACKET_CLEAN_RE = re.compile(r"\s*[\[(](?:official|video|lyrics?|audio|mv|hd|live|remastered|color|color-coded|visualizer)[^\])]*[\])]", re.IGNORECASE)
_SUFFIX_SITE_RE = re.compile(r"\s*-\s*(YouTube( Music)?|Spotify)$", re.IGNORECASE)
_SEP_PATTERN = r"\s*[\-–—|:•]\s+"


def _cleanup_extra(text: str) -> str:
    text = _BRACKET_CLEAN_RE.sub("", text)
    text = re.sub(r"\s+\|\s+.*$", "", text)
    text = _SUFFIX_SITE_RE.sub("", text)
    text = re.sub(r"\s+\s", " ", text)
    return text.strip()


def normalize_from_window_title(raw_title: str) -> Tuple[Optional[str], Optional[str]]:
    if not raw_title:
        return None, None

    t = raw_title.strip()
    t = _cleanup_extra(t)

    parts = re.split(_SEP_PATTERN, t)

    if len(parts) >= 2:
        left, right = parts[0].strip(), parts[1].strip()
        left_c = _cleanup_extra(left)
        right_c = _cleanup_extra(right)

        if len(left_c) <= len(right_c):
            artist = left_c
            title = right_c
        else:
            title = left_c
            artist = right_c
        if re.search(r"official|video|lyrics?", artist, re.IGNORECASE):
            title, artist = artist, title
        return (title or None), (artist or None)

    return t or None, None


class OverlayApp:
    def __init__(self, root: tk.Tk, cfg: Config, genius: GeniusClient):
        self.root = root
        self.cfg = cfg
        self.genius = genius

        self.current_song_key: str = ""
        self.stop_event = threading.Event()
        self.last_music_title: Optional[str] = None
        self.last_music_artist: Optional[str] = None
        self.last_raw_clean: Optional[str] = None

        # Main overlay window (siempre click-through por defecto)
        self.root.title("Lyrics Overlay")
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", self.cfg.overlay_alpha)
        self.root.configure(bg=self.cfg.overlay_bg)
        self.root.overrideredirect(True)

        self._set_window_icon(self.root)

        self.text_frame = ttk.Frame(self.root)
        self.text_frame.pack(fill=tk.BOTH, expand=True, padx=self.cfg.margin_px, pady=self.cfg.margin_px)

        self.text = tk.Text(
            self.text_frame,
            wrap=tk.WORD,
            bg=self.cfg.overlay_bg,
            fg=self.cfg.overlay_fg,
            bd=0,
            highlightthickness=0,
            font=(self.cfg.overlay_font, self.cfg.overlay_font_size),
        )
        self.text_scroll = ttk.Scrollbar(self.text_frame, orient=tk.VERTICAL, command=self.text.yview)
        self.text.configure(yscrollcommand=self.text_scroll.set, state=tk.DISABLED)

        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.text_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.text.bind("<Control-MouseWheel>", self._on_font_zoom)

        # Panel de control (no click-through) arriba-izquierda, overlay debajo
        self.ctrl = tk.Toplevel(self.root)
        self.ctrl.overrideredirect(True)
        self.ctrl.attributes("-topmost", True)
        self.ctrl.attributes("-alpha", self.cfg.overlay_alpha)
        self.ctrl.configure(bg=self.cfg.overlay_bg)
        self._set_window_icon(self.ctrl)

        btn_frame = tk.Frame(self.ctrl, bg=self.cfg.overlay_bg)
        btn_frame.pack(fill=tk.BOTH, expand=True)

        self.close_btn = tk.Button(
            btn_frame,
            text="✕",
            command=self.on_close,
            bg=self.cfg.overlay_bg,
            fg=self.cfg.overlay_fg,
            bd=0,
            relief=tk.FLAT,
            activebackground=self.cfg.overlay_bg,
            activeforeground=self.cfg.overlay_fg,
            font=(self.cfg.overlay_font, 10, "bold"),
            cursor="hand2",
            width=3,
        )
        self.close_btn.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.refresh_btn = tk.Button(
            btn_frame,
            text="⟳",
            command=self.refresh_now,
            bg=self.cfg.overlay_bg,
            fg=self.cfg.overlay_fg,
            bd=0,
            relief=tk.FLAT,
            activebackground=self.cfg.overlay_bg,
            activeforeground=self.cfg.overlay_fg,
            font=(self.cfg.overlay_font, 10),
            cursor="hand2",
            width=3,
        )
        self.refresh_btn.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.resize_btn = tk.Button(
            btn_frame,
            text="↕︎",
            command=self._nudge_resize,
            bg=self.cfg.overlay_bg,
            fg=self.cfg.overlay_fg,
            bd=0,
            relief=tk.FLAT,
            activebackground=self.cfg.overlay_bg,
            activeforeground=self.cfg.overlay_fg,
            font=(self.cfg.overlay_font, 10),
            cursor="hand2",
            width=3,
        )
        self.resize_btn.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        # Posicionar en esquina superior izquierda
        self.root.update_idletasks()
        overlay_x = 8
        overlay_y = 8 + 32 + 6
        self.root.geometry(f"{self.cfg.overlay_width}x{self.cfg.overlay_height}+{overlay_x}+{overlay_y}")
        self.ctrl.geometry(f"120x32+8+8")

        # Arrastre/resize del panel (mueve overlay junto)
        self.ctrl.bind("<ButtonPress-1>", self._start_move)
        self.ctrl.bind("<B1-Motion>", self._on_move)
        self.ctrl.bind("<ButtonPress-3>", self._start_resize)
        self.ctrl.bind("<B3-Motion>", self._on_resize)

        # Activar click-through en overlay (con delay para asegurar que el texto se muestre)
        # self.root.after(1000, self._enable_click_through)

        # Comenzar polling y auto-refresh inicial
        self.root.after(self.cfg.polling_ms, self._poll_active_window)
        self.root.after(800, self.refresh_now)

    def _enable_click_through(self):
        try:
            self.root.update_idletasks()
            hwnd = self.root.winfo_id()
            if hwnd:
                WindowUtils.make_window_click_through(hwnd)
                self.click_through_enabled = True
        except Exception:
            pass

    def _disable_click_through_temp(self):
        try:
            self.root.update_idletasks()
            hwnd = self.root.winfo_id()
            if hwnd:
                WindowUtils.remove_click_through(hwnd)
        except Exception:
            pass

    def _set_window_icon(self, window: tk.Tk) -> None:
        try:
            ico_path = os.path.join(os.getcwd(), "icon.ico")
            png_path = os.path.join(os.getcwd(), "icon.png")
            if os.path.exists(ico_path):
                window.iconbitmap(ico_path)
            elif os.path.exists(png_path):
                img = tk.PhotoImage(file=png_path)
                window.iconphoto(True, img)
        except Exception:
            pass

    def _on_font_zoom(self, event):
        step = 1 if event.delta > 0 else -1
        new_size = max(8, min(36, self.cfg.overlay_font_size + step))
        if new_size != self.cfg.overlay_font_size:
            self.cfg.overlay_font_size = new_size
            self.text.configure(font=(self.cfg.overlay_font, self.cfg.overlay_font_size))

    def _start_move(self, event):
        self._drag_start_x = event.x
        self._drag_start_y = event.y
        self._offset_overlay_x = self.root.winfo_x() - self.ctrl.winfo_x()
        self._offset_overlay_y = self.root.winfo_y() - self.ctrl.winfo_y()

    def _on_move(self, event):
        dx = event.x - getattr(self, "_drag_start_x", 0)
        dy = event.y - getattr(self, "_drag_start_y", 0)
        x = self.ctrl.winfo_x() + dx
        y = self.ctrl.winfo_y() + dy
        self.ctrl.geometry(f"+{x}+{y}")
        overlay_x = x + getattr(self, "_offset_overlay_x", 0)
        overlay_y = y + getattr(self, "_offset_overlay_y", 38)
        self.root.geometry(f"+{overlay_x}+{overlay_y}")

    def _start_resize(self, event):
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._start_width = self.root.winfo_width()
        self._start_height = self.root.winfo_height()

    def _on_resize(self, event):
        dx = event.x_root - getattr(self, "_resize_start_x", event.x_root)
        dy = event.y_root - getattr(self, "_resize_start_y", event.y_root)
        new_w = max(220, self._start_width + dx)
        new_h = max(300, self._start_height + dy)
        self.root.geometry(f"{int(new_w)}x{int(new_h)}+{self.root.winfo_x()}+{self.root.winfo_y()}")

    def _nudge_resize(self):
        cur_w = self.root.winfo_width()
        cur_h = self.root.winfo_height()
        new_w = max(220, cur_w - 20)
        new_h = max(300, cur_h - 40)
        self.root.geometry(f"{new_w}x{new_h}+{self.root.winfo_x()}+{self.root.winfo_y()}")

    def on_close(self):
        self.stop_event.set()
        try:
            if os.path.exists(self.cfg.cache_file):
                os.remove(self.cfg.cache_file)
        except Exception:
            pass
        self.root.destroy()

    def _is_music_window(self, hwnd: int, title: str, process_name: str) -> bool:
        # Ignorar nuestras ventanas
        if hwnd in (self.root.winfo_id(), self.ctrl.winfo_id()):
            return False
        t = (title or "").lower()
        p = (process_name or "").lower()
        # Solo Spotify Desktop o YouTube/YouTube Music en título
        if p == "spotify.exe":
            return True
        if "youtube" in t:
            return True
        return False

    def _find_music_window_any(self) -> Optional[int]:
        try:
            for hwnd, title, proc in WindowUtils.enum_top_windows():
                if hwnd in (self.root.winfo_id(), self.ctrl.winfo_id()):
                    continue
                if self._is_music_window(hwnd, title, proc):
                    return hwnd
        except Exception:
            return None
        return None

    def refresh_now(self):
        try:
            hwnd = WindowUtils.get_active_window()
            raw_title = WindowUtils.get_window_title(hwnd)
            process_name = WindowUtils.get_process_name_from_hwnd(hwnd)
            if not self._is_music_window(hwnd, raw_title, process_name):
                fallback = self._find_music_window_any()
                if fallback:
                    hwnd = fallback
                    raw_title = WindowUtils.get_window_title(hwnd)
                    process_name = WindowUtils.get_process_name_from_hwnd(hwnd)
            print(f"[refresh] hwnd={hwnd} proc={process_name} title={raw_title}")
            song_title, artist = normalize_from_window_title(raw_title)
            raw_clean = _cleanup_extra(raw_title)
            print(f"[refresh] parsed title={song_title} artist={artist}")
            if not song_title:
                if self.last_music_title:
                    self._set_text(f"Buscando letra: {self.last_music_title}{' - ' + self.last_music_artist if self.last_music_artist else ''}...")
                    threading.Thread(target=self._update_lyrics_async, args=(self.last_music_title, self.last_music_artist, self.last_raw_clean), daemon=True).start()
                else:
                    self._set_text("No se pudo inferir la canción.")
                return
            self.last_music_title, self.last_music_artist, self.last_raw_clean = song_title, artist, raw_clean
            key = f"{song_title}__{artist}".lower()
            if key != self.current_song_key:
                self.current_song_key = key
            self._set_text(f"Detectado: {raw_title}\n\nBuscando letra: {song_title}{' - ' + artist if artist else ''}...")
            threading.Thread(target=self._update_lyrics_async, args=(song_title, artist, raw_clean), daemon=True).start()
        except Exception as e:
            print(f"[refresh] error: {e}")
            self._set_text("Error al refrescar.")

    def _poll_active_window(self) -> None:
        if self.stop_event.is_set():
            return
        try:
            # Preferir siempre una ventana de música detectada por enumeración
            hwnd = self._find_music_window_any()
            if hwnd:
                raw_title = WindowUtils.get_window_title(hwnd)
                process_name = WindowUtils.get_process_name_from_hwnd(hwnd)
                if self._is_music_window(hwnd, raw_title, process_name):
                    song_title, artist = normalize_from_window_title(raw_title)
                    raw_clean = _cleanup_extra(raw_title)
                    if song_title:
                        self.last_music_title, self.last_music_artist, self.last_raw_clean = song_title, artist, raw_clean
                        key = f"{song_title}__{artist}".lower()
                        if key != self.current_song_key:
                            self.current_song_key = key
                            self._set_text(f"Detectado: {raw_title}\n\nBuscando letra: {song_title}{' - ' + artist if artist else ''}...")
                            threading.Thread(target=self._update_lyrics_async, args=(song_title, artist, raw_clean), daemon=True).start()
            # Si no se encontró ninguna ventana de música, no sobreescribimos el texto actual
        except Exception as e:
            print(f"[poll] error: {e}")
        finally:
            self.root.after(self.cfg.polling_ms, self._poll_active_window)

    def _update_lyrics_async(self, title: str, artist: Optional[str], raw_query: Optional[str]) -> None:
        try:
            lyrics = self.genius.get_lyrics(title, artist, raw_query)
            if lyrics:
                print(f"[lyrics] recibidas: {len(lyrics)} chars")
                self._set_text(lyrics)
            else:
                print("[lyrics] no encontradas")
                self._set_text("No se encontró letra.")
        except Exception as e:
            print(f"[lyrics] error: {e}")
            self._set_text("Error obteniendo letra.")

    def _set_text(self, content: str) -> None:
        def apply():
            print("[ui] updating text")
            # Normalizar algunos espacios raros
            safe = (content or "").replace("\u2005", " ").replace("\u2009", " ").replace("\u00A0", " ")
            self.text.configure(state=tk.NORMAL, fg=self.cfg.overlay_fg, bg=self.cfg.overlay_bg)
            self.text.delete("1.0", tk.END)
            self.text.insert(tk.END, safe)
            self.text.yview_moveto(0.0)
            self.text.configure(state=tk.DISABLED)
            self.root.update_idletasks()
            try:
                shown_len = len(self.text.get("1.0", tk.END))
                print(f"[ui] text length now: {shown_len}")
            except Exception:
                pass
        self.root.after(0, apply)


def main():
    load_dotenv()
    token = os.getenv("GENIUS_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("Falta GENIUS_ACCESS_TOKEN en .env")

    cfg = Config()

    def _cleanup_cache():
        try:
            if os.path.exists(cfg.cache_file):
                os.remove(cfg.cache_file)
        except Exception:
            pass
    atexit.register(_cleanup_cache)

    genius = GeniusClient(token=token, cache_file=cfg.cache_file)

    root = tk.Tk()
    app = OverlayApp(root, cfg, genius)
    root.mainloop()


if __name__ == "__main__":
    main()
