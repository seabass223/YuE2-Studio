"""Song library: folders, names, stars, tags and waveforms for the songs in outputs/.

outputs/ is the library, as StableSFX Studio's library folder is: your folders are real folders in
it, and a song in no folder sits in outputs/ itself. A song is a folder <timestamp>-<id>/ with
audio.flac, YuE2's artifacts and meta.json (the generation record plus the library fields name,
starred and tags); moving a song moves that folder. Its id is the folder's name, found by scanning
the tree, so the studio's URLs and MCP resource links stay the same wherever the song goes.

A new song is written under a hidden name (.saving-<id>) and renamed into place once it's complete,
so a half-saved song never shows up as a folder. Each song also has peaks.json (the envelope song
cards draw, plus peak level and loudness) and waveform.f32 (the player's columns), written when it
is saved, or by a background pass for older songs. Deleted songs and folders go to the Recycle Bin.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

PEAK_COUNT = 240
WAVE_COLUMNS = 4096
WAVE_RATE = 12000  # the player's columns are measured at 12 kHz, as the browser used to decode them
HAIR_SAMPLES, FINE_SAMPLES = 5, 24  # short windows per column (see columnsFromAudio in wave.ts)
ANALYSIS_VERSION = 1
MAX_NAME, MAX_FOLDER_PART, MAX_TAGS, MAX_TAG = 80, 60, 20, 40


class LibraryError(ValueError):
    """A request the library refuses (bad name, unknown folder, ...); the message is for the user."""


# --- Small helpers -----------------------------------------------------------------------------

def retry(fn, attempts=10, delay=0.1):
    """Windows: a file briefly held open by a reader (a browser streaming it, a scanner) raises
    PermissionError on replace or delete; try again with a growing pause (about 4.5 s in all)."""
    for attempt in range(attempts):
        try:
            return fn()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * (attempt + 1))


def atomic_write(path: Path, data: str | bytes):
    tmp = path.with_name(path.name + ".tmp")
    if isinstance(data, str):
        tmp.write_text(data, encoding="utf-8")
    else:
        tmp.write_bytes(data)
    retry(lambda: os.replace(tmp, path))


def write_json(path: Path, value):
    atomic_write(path, json.dumps(value, indent=2, ensure_ascii=False))


def default_name(style: str) -> str:
    """A short name from the style: its first phrase, read on until it has two words, at most five."""
    phrases = [p.strip(" .-") for p in re.split(r"[,;:\n]", str(style or "")) if p.strip(" .-")]
    words: list[str] = []
    for phrase in phrases:
        words += phrase.split()
        if len(words) >= 2:
            break
    name = " ".join(words[:5])[:MAX_NAME].strip()
    return name[:1].upper() + name[1:] if name else "Untitled"


def numbered(base: str, taken) -> str:
    """`base`, or `base N` one past the highest number already used, so takes read Lofi piano, Lofi piano 2, ..."""
    pattern = re.compile(re.escape(base) + r"(?: (\d+))?", re.IGNORECASE)
    used = [int(m.group(1) or 1) for name in taken if (m := pattern.fullmatch(name))]
    return f"{base} {max(used) + 1}" if used else base


def clean_name(value) -> str:
    name = " ".join(str(value or "").split())[:MAX_NAME].strip()
    if not name:
        raise LibraryError("A name can't be empty")
    return name


RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def clean_part(part: str) -> str:
    """One folder name that Windows accepts: reserved characters become _, no leading or trailing dots
    or spaces (a leading dot would also hide it from the library), no device names like CON."""
    part = re.sub(r'[<>:"|?*\x00-\x1f]', "_", " ".join(part.split()))[:MAX_FOLDER_PART].strip(" .")
    return part + "_" if part.lower() in RESERVED else part


def clean_folder(value) -> str:
    """'a/ b //c' -> 'a/b/c', each part a name Windows accepts."""
    parts = (clean_part(p) for p in re.split(r"[\\/]+", str(value or "")))
    return "/".join(p for p in parts if p)


def clean_tags(value) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    tags, seen = [], set()
    for tag in value or []:
        tag = " ".join(str(tag).split())[:MAX_TAG].strip()
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tags[:MAX_TAGS]


# --- Finding a folder by name ------------------------------------------------------------------

MATCH = 0.85  # how close a name must be to an existing folder's to mean it


def name_words(name: str) -> list[str]:
    """A name as lowercase words, whatever its style: 'christmas-defender-bot', 'ChristmasDefender' and
    'Christmas Defender' read christmas, defender (and bot)."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", str(name or ""))
    return [w for w in re.split(r"[^0-9a-z]+", spaced.lower()) if w]


def name_similarity(asked: str, folder: str) -> float:
    """0..1: how well a name someone gave (a project's, or a folder's as an AI agent remembers it) fits
    a library folder's name. Case, spaces, dashes and underscores don't count, small typos cost a
    little, and extra words around the folder's own are fine (a repo named christmas-defender-bot for
    the folder Christmas Defender). Different numbers never match: Game 2 isn't Game 3."""
    words, have = name_words(asked), name_words(folder)
    if not words or not have:
        return 0.0
    a, h = "".join(words), "".join(have)
    if a == h:
        return 1.0
    if re.findall(r"\d+", a) != re.findall(r"\d+", h) or min(len(a), len(h)) < 4:
        return 0.0
    whole = SequenceMatcher(None, a, h).ratio()  # typos and run-together words
    closest = [max(SequenceMatcher(None, w, x).ratio() for x in words) for w in have]
    if min(closest) < MATCH:  # not every word of the folder's name is in the request
        return whole
    return max(whole, 0.86 + 0.1 * sum(closest) / len(closest) * len(have) / max(len(words), len(have)))


def project_folder_name(name: str) -> str:
    """A folder name for a project folder's name: 'christmas-defender-bot' -> 'Christmas Defender Bot'.
    Names that already have spaces keep their own style."""
    name = str(name or "").strip()
    if " " in name or not name:
        return name
    return " ".join(w[:1].upper() + w[1:] for w in name_words(name))


def in_folder(folder: str, parent: str) -> bool:
    return folder == parent or folder.startswith(parent + "/")


# --- Recycle Bin -------------------------------------------------------------------------------

def recycle(path: Path):
    """Moves a file or folder to the Recycle Bin, through the Windows shell (no confirmation UI)."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    fo_delete = 3
    flags = 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x0200  # ALLOWUNDO, NOCONFIRMATION, SILENT, NOERRORUI, NOCONFIRMMKDIR
    path = Path(path).resolve()
    op = SHFILEOPSTRUCTW(wFunc=fo_delete, pFrom=str(path) + "\0", fFlags=flags)  # double-null terminated
    initialized = ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # the shell wants COM on this thread
    try:
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    finally:
        if initialized in (0, 1):  # S_OK, S_FALSE; not RPC_E_CHANGED_MODE
            ctypes.windll.ole32.CoUninitialize()
    if code or op.fAnyOperationsAborted or path.exists():
        # The shell's error codes are its own (DE_*); a file in use is the common case.
        raise PermissionError(f"Couldn't move {path.name} to the Recycle Bin (shell code {code:#x}). "
                              "Is a file in it open, or the song playing somewhere?")


# --- Waveforms ---------------------------------------------------------------------------------

def load_audio(directory: Path):
    import soundfile as sf
    audio, sample_rate = sf.read(directory / "audio.flac", dtype="float32", always_2d=True)
    return audio, sample_rate


def card_peaks(audio: np.ndarray) -> list[float]:
    """PEAK_COUNT peak levels (both channels) for the song cards."""
    env = np.abs(audio).max(axis=1)
    edges = np.linspace(0, len(env), PEAK_COUNT + 1).astype(int)
    return [round(float(env[a:b].max()), 2) if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])]


def wave_columns(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    """[6, WAVE_COLUMNS] float32: peak up, peak down, hair up, hair down, level and fine level per
    column, measured like columnsFromAudio() in wave.ts (top half from the first channel, bottom half
    from the second). The player merges them into as many columns as it has pixels for."""
    factor = max(1, round(sample_rate / WAVE_RATE))
    if factor > 1:  # a 4-sample mean is the low-pass; then every 4th sample
        frames = len(audio) // factor * factor
        audio = audio[:frames].reshape(-1, factor, audio.shape[1]).mean(axis=1)
    top = np.ascontiguousarray(audio[:, 0], dtype=np.float32)
    bottom = np.ascontiguousarray(audio[:, 1 if audio.shape[1] > 1 else 0], dtype=np.float32)
    length = len(top)
    out = np.zeros((6, WAVE_COLUMNS), dtype=np.float32)
    if length == 0:
        return out
    index = np.arange(WAVE_COLUMNS)
    start = index * length // WAVE_COLUMNS
    end = np.minimum(length, np.maximum(start + 1, (index + 1) * length // WAVE_COLUMNS))
    count = end - start
    if length >= WAVE_COLUMNS:  # contiguous, non-empty columns: reduceat does them all at once
        out[0] = np.maximum(np.maximum.reduceat(top, start), 0)
        out[1] = np.maximum(np.maximum.reduceat(-bottom, start), 0)
        energy = np.add.reduceat(top.astype(np.float64) ** 2 + bottom.astype(np.float64) ** 2, start)
    else:
        out[0] = [max(0.0, float(top[a:b].max())) for a, b in zip(start, end)]
        out[1] = [max(0.0, float(-bottom[a:b].min())) for a, b in zip(start, end)]
        energy = np.array([float((top[a:b] ** 2).sum() + (bottom[a:b] ** 2).sum()) for a, b in zip(start, end)])
    out[4] = np.sqrt(energy / (2 * count))

    def window(signal, first, size, span):  # rows of `size` samples from `first`, masked past `span`
        offsets = np.arange(size)
        rows = signal[np.minimum(first[:, None] + offsets, length - 1)]
        return rows, offsets[None, :] < span[:, None]

    hair = np.minimum(count, HAIR_SAMPLES)
    rows, mask = window(top, start, HAIR_SAMPLES, hair)
    out[2] = np.where(mask, np.abs(rows), 0).max(axis=1)
    rows, mask = window(bottom, start + ((count - hair) >> 1), HAIR_SAMPLES, hair)
    out[3] = np.where(mask, np.abs(rows), 0).max(axis=1)
    fine = np.minimum(count, FINE_SAMPLES)
    rows, mask = window(top, start, FINE_SAMPLES, fine)
    out[5] = np.sqrt(np.where(mask, rows.astype(np.float64) ** 2, 0).sum(axis=1) / fine)
    return out


def loudness(audio: np.ndarray, sample_rate: int) -> dict:
    """Sample peak (dBFS) and integrated loudness (LUFS, ITU-R BS.1770)."""
    peak = float(np.abs(audio).max()) if audio.size else 0.0
    out = {"peak_db": round(20 * math.log10(peak), 1) if peak > 0 else None, "lufs": None}
    if len(audio) >= 0.4 * sample_rate:
        import torch
        import torchaudio.functional as F
        with torch.inference_mode():
            value = float(F.loudness(torch.from_numpy(np.ascontiguousarray(audio.T)), sample_rate))
        if math.isfinite(value):
            out["lufs"] = round(value, 1)
    return out


def analyze(directory: Path, audio: np.ndarray | None = None, sample_rate: int | None = None) -> dict:
    """Writes peaks.json and waveform.f32 for a song; returns the peaks.json content."""
    if audio is None:
        audio, sample_rate = load_audio(directory)
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim == 1:
        audio = audio[:, None]
    info = {"version": ANALYSIS_VERSION, "peaks": card_peaks(audio), **loudness(audio, sample_rate)}
    atomic_write(directory / "waveform.f32", wave_columns(audio, sample_rate).astype("<f4").tobytes())
    write_json(directory / "peaks.json", info)
    return info


# --- Export ------------------------------------------------------------------------------------

EXPORT_TYPES = {"mp3": "audio/mpeg", "flac": "audio/flac", "wav": "audio/wav"}
EXPORT_BITS = {"flac": {16: "PCM_16", 24: "PCM_24"}, "wav": {16: "PCM_16", 24: "PCM_24", 32: "FLOAT"}}
MP3_LEVELS = {320: 0.0, 256: 0.2, 192: 0.42, 128: 0.65}  # libsndfile's compression level per CBR bitrate
EXPORT_RATES = (44100, 48000)
NORMALIZE = re.compile(r"(peak|lufs):(-\d+(?:\.\d+)?)")
CEILING_DB = -1.0  # loudness normalization never pushes peaks above this


def check_export(fmt, bits, rate, bitrate, normalize):
    """Raises LibraryError for export settings the converter doesn't offer."""
    if fmt not in EXPORT_TYPES:
        raise LibraryError("Format must be mp3, flac or wav")
    if fmt == "mp3" and bitrate not in MP3_LEVELS:
        raise LibraryError("MP3 bitrate must be 128, 192, 256 or 320 kbps")
    if fmt != "mp3" and bits not in EXPORT_BITS[fmt]:
        raise LibraryError(f"{fmt.upper()} bit depth must be {' or '.join(map(str, EXPORT_BITS[fmt]))}")
    if rate is not None and rate not in EXPORT_RATES:
        raise LibraryError("Sample rate must be 44100 or 48000")
    match = NORMALIZE.fullmatch(normalize or "") if normalize else None
    if normalize and not (match and -40 <= float(match.group(2)) <= 0):
        raise LibraryError("Normalize must be like peak:-1 or lufs:-14")


def normalized(audio: np.ndarray, sample_rate: int, spec: str) -> tuple[np.ndarray, str | None]:
    """Audio scaled to a peak level (peak:-1) or a loudness (lufs:-14) without clipping; a note when
    the loudness target was out of reach."""
    kind, _, value = spec.partition(":")
    target = float(value)
    peak = float(np.abs(audio).max())
    if peak <= 0:
        return audio, "The song is silent; it wasn't normalized"
    if kind == "peak":
        return audio * (10 ** (target / 20) / peak), None
    current = loudness(audio, sample_rate)["lufs"]
    if current is None:
        return audio, "Too quiet to measure loudness; it wasn't normalized"
    gain, ceiling = 10 ** ((target - current) / 20), 10 ** (CEILING_DB / 20) / peak
    if gain <= ceiling:
        return audio * gain, None
    reached = current + 20 * math.log10(ceiling)
    return audio * ceiling, f"Reached {reached:.1f} LUFS, not {target:g}: louder would push peaks past {CEILING_DB:g} dB"


def export_audio(directory: Path, out: Path, *, fmt="mp3", bits=24, rate=None, bitrate=320, normalize=None) -> list[str]:
    """Writes a converted copy of a song's audio to `out`; returns notes for the user."""
    import soundfile as sf
    check_export(fmt, bits, rate, bitrate, normalize)
    audio, sample_rate = load_audio(directory)
    notes = []
    if normalize:
        audio, note = normalized(audio, sample_rate, normalize)
        if note:
            notes.append(note)
    if rate and rate != sample_rate:
        import julius
        import torch
        with torch.inference_mode():
            audio = julius.resample_frac(torch.from_numpy(np.ascontiguousarray(audio.T)), sample_rate, rate).T.numpy()
        sample_rate = rate
    if not (fmt == "wav" and bits == 32):  # integer and MP3 files hold -1..1
        audio = np.clip(audio, -1.0, 1.0)
    if fmt == "mp3":
        sf.write(out, audio, sample_rate, format="MP3", subtype="MPEG_LAYER_III", bitrate_mode="CONSTANT",
                 compression_level=MP3_LEVELS[bitrate])
    else:
        sf.write(out, audio, sample_rate, format=fmt.upper(), subtype=EXPORT_BITS[fmt][bits])
    return notes


def safe_filename(name: str, fallback="song") -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "")).strip(" .")
    return name[:150] or fallback


# --- The library -------------------------------------------------------------------------------

SAVING = ".saving-"  # a song being written; renamed into place once complete
SONG_NAME = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}", re.IGNORECASE)  # how song folders are named
LEGACY_INDEX = "library.json"  # the first library's in-app folders, made real on the next start
MOVE_ATTEMPTS = 8  # about 3 s for a browser to let go of a song it was streaming


class Library:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.version = 0  # bumped on every change; the page refetches when it moves
        self._cache: dict[str, tuple[tuple, dict]] = {}  # song folder -> (file stamps, item)
        self._paths: dict[str, Path] = {}  # song id -> its folder

    def bump(self):
        with self.lock:
            self.version += 1

    # The tree -----------------------------------------------------------------------------------
    def _walk(self, start: Path | None = None) -> tuple[list[Path], list[str], list[Path]]:
        """(song folders, library folders, songs left half-saved) under `start` (the root). A folder with
        meta.json is a song and isn't looked into; one with neither meta.json nor audio.flac is a
        library folder. Hidden folders (a leading dot) and junctions are skipped."""
        songs, folders, saving, stack = [], [], [], [start or self.root]
        while stack:
            directory = stack.pop()
            try:
                with os.scandir(directory) as entries:
                    entries = sorted(entries, key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in entries:
                if entry.is_junction() or not entry.is_dir(follow_symlinks=False):
                    continue
                path = Path(entry.path)
                if entry.name.startswith(SAVING):
                    saving.append(path)
                elif entry.name.startswith("."):
                    continue
                elif (path / "meta.json").is_file():
                    songs.append(path)
                elif not (path / "audio.flac").exists():
                    folders.append(path.relative_to(self.root).as_posix())
                    stack.append(path)
        return songs, folders, saving

    def _index(self) -> tuple[list[dict], list[str]]:
        """Every song (newest first) and every folder; refreshes the id -> folder index. Lock held."""
        songs, folders, _ = self._walk()
        items, paths = [], {}
        for directory in songs:
            item = self._item(directory)
            # A copy of a song made in Explorer has the same id: the first one found is the song.
            if item is not None and item["id"] not in paths:
                paths[item["id"]] = directory
                items.append(item)
        self._paths = paths
        live = {str(p) for p in paths.values()}
        for key in [k for k in self._cache if k not in live]:
            self._cache.pop(key, None)
        items.sort(key=lambda m: m.get("created", ""), reverse=True)
        return items, sorted(folders, key=str.lower)

    def items(self) -> list[dict]:
        with self.lock:
            return self._index()[0]

    def folders(self) -> list[str]:
        with self.lock:
            return sorted(self._walk()[1], key=str.lower)

    def snapshot(self) -> dict:
        with self.lock:
            items, folders = self._index()
            return {"version": self.version, "folders": folders, "tracks": items}

    def song_dirs(self) -> list[Path]:
        """Every song's folder, oldest first (their names start with the time they were made)."""
        with self.lock:
            self._index()
            return sorted(self._paths.values(), key=lambda p: p.name)

    def track_dir(self, track_id) -> Path:
        name = str(track_id)
        if not name or name.startswith(".") or any(c in name for c in '/\\:*?"<>|'):
            raise FileNotFoundError(track_id)
        path = self._paths.get(name)
        if path is None or not (path / "meta.json").is_file():  # not seen yet, or moved in Explorer
            with self.lock:
                self._index()
            path = self._paths.get(name)
        if path is None:
            raise FileNotFoundError(track_id)
        return path

    def read_meta(self, track_id) -> dict:
        return json.loads((self.track_dir(track_id) / "meta.json").read_text(encoding="utf-8"))

    def folder_of(self, directory: Path) -> str:
        """The library folder a song's folder is in ("" for the library itself)."""
        rel = Path(directory).parent.relative_to(self.root).as_posix()
        return "" if rel == "." else rel

    def folder_dir(self, folder, create=False) -> Path:
        """A library folder's directory. Refuses a path through a song's folder, and folder names
        that look like a song's (they'd collide with the song wherever it moves)."""
        path = self.root
        for part in clean_folder(folder).split("/") if clean_folder(folder) else []:
            path = path / part
            if (path / "meta.json").exists() or (path / "audio.flac").exists():
                raise LibraryError(f"{part} is a song, not a folder")
            if SONG_NAME.fullmatch(part) and create:
                raise LibraryError(f"{part} looks like a song's id; give the folder another name")
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _item(self, directory: Path) -> dict | None:
        meta_path, peaks_path, audio_path = directory / "meta.json", directory / "peaks.json", directory / "audio.flac"
        try:
            stamp = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in (meta_path, peaks_path, audio_path))
        except OSError:
            return None
        cached = self._cache.get(str(directory))
        if cached and cached[0] == stamp and stamp[0]:
            return cached[1]
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if meta.get("superseded_by"):  # a draft whose full-quality render replaced it
            return None
        try:
            analysis = json.loads(peaks_path.read_text(encoding="utf-8")) if stamp[1] else {}
        except (OSError, ValueError):
            analysis = {}
        if analysis.get("version") != ANALYSIS_VERSION:
            analysis = {}
        # The generation diagnostics stay in meta.json; the listing (fetched on every change) leaves them out.
        item = {**{k: v for k, v in meta.items() if k not in ("plan", "fit", "sections", "folder")}, "id": directory.name,
                "name": meta.get("name") or default_name((meta.get("params") or {}).get("style", "")),
                "folder": self.folder_of(directory), "starred": bool(meta.get("starred")),
                "tags": clean_tags(meta.get("tags")), "peaks": analysis.get("peaks"),
                "peak_db": analysis.get("peak_db"), "lufs": analysis.get("lufs"),
                # Changes when the audio does, so the page never plays a cached old file.
                "rev": stamp[2] // 1_000_000}
        self._cache[str(directory)] = (stamp, item)
        return item

    def item(self, track_id) -> dict:
        item = self._item(self.track_dir(track_id))
        if item is None:
            raise FileNotFoundError(track_id)
        return item

    def names(self) -> set[str]:
        return {item["name"] for item in self.items()}

    # New songs ----------------------------------------------------------------------------------
    def new_song(self, name: str, folder: str = "") -> tuple[Path, Path]:
        """(where to write a new song, where it goes once complete) in `folder`, made if needed; the
        library itself if that folder can't be used, so a finished song is never lost over it."""
        try:
            parent = self.folder_dir(folder, create=True)
        except (LibraryError, OSError):
            parent = self.root
        return parent / (SAVING + name), parent / name

    def finish_song(self, written: Path, final: Path) -> Path:
        retry(lambda: os.replace(written, final))
        with self.lock:
            self._paths[final.name] = final
        self.bump()
        return final

    def song_fields(self, style: str) -> dict:
        """Library fields for a song being saved: a numbered default name."""
        return {"name": numbered(default_name(style), self.names()), "starred": False, "tags": []}

    # Changes ------------------------------------------------------------------------------------
    def _patch(self, patch: dict) -> dict:
        changes = {}
        if "name" in patch:
            changes["name"] = clean_name(patch["name"])
        if "folder" in patch:
            changes["folder"] = clean_folder(patch["folder"])
        if "starred" in patch:
            changes["starred"] = bool(patch["starred"])
        if "tags" in patch:
            changes["tags"] = clean_tags(patch["tags"])
        return changes

    def _move(self, directory: Path, folder: str) -> Path:
        """Moves a song's folder into `folder` (lock held); returns where it went."""
        parent = self.folder_dir(folder, create=True)
        if parent == directory.parent:
            return directory
        target = parent / directory.name
        if target.exists():
            raise LibraryError(f"{folder or 'The library'} already has the song {directory.name}")
        try:
            retry(lambda: os.replace(directory, target), attempts=MOVE_ATTEMPTS)
        except PermissionError:
            name = (self._item(directory) or {}).get("name", directory.name)
            raise PermissionError(f"Couldn't move {name}: a file in it is in use. Is it playing somewhere?") from None
        self._cache.pop(str(directory), None)
        self._paths[directory.name] = target
        return target

    def update(self, track_ids, patch: dict) -> list[dict]:
        """Sets name/starred/tags on each song and moves it into `folder`; returns the updated items."""
        changes = self._patch(patch)
        folder = changes.pop("folder", None)
        if "name" in changes and len(track_ids) > 1:
            raise LibraryError("Rename one song at a time")
        out, stuck = [], []
        with self.lock:
            for track_id in track_ids:
                directory = self.track_dir(track_id)
                if changes:
                    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                    if any(meta.get(k) != v for k, v in changes.items()):
                        meta.update(changes)
                        write_json(directory / "meta.json", meta)
                if folder is not None:
                    try:
                        directory = self._move(directory, folder)
                    except PermissionError as exc:
                        stuck.append(str(exc))
                out.append(self._item(directory))
            self.bump()
        if stuck:
            raise PermissionError(stuck[0] if len(stuck) == 1 else f"{len(stuck)} songs couldn't move: a file in each is in use.")
        return out

    def delete(self, track_ids) -> list[str]:
        """Sends songs to the Recycle Bin; returns the ids that went."""
        gone = []
        try:
            for track_id in track_ids:
                directory = self.track_dir(track_id)
                retry(lambda: recycle(directory), attempts=MOVE_ATTEMPTS)
                self._cache.pop(str(directory), None)
                self._paths.pop(directory.name, None)
                gone.append(track_id)
        finally:
            if gone:
                self.bump()
        return gone

    def create_folder(self, folder) -> str:
        folder = clean_folder(folder)
        if not folder:
            raise LibraryError("Give the folder a name")
        with self.lock:
            self.folder_dir(folder, create=True)
        self.bump()
        return folder

    def find_folder(self, name: str) -> tuple[str, bool]:
        """The library folder a name means: (its path, True) when an existing folder's name fits it
        (name_similarity), else (the path a new folder would get, False). With a / the first part is
        looked for anywhere in the library and each next part inside the folder found before it, so
        'christmas defender/boss music' finds Games/Christmas Defender/Boss Music."""
        parts = [p for p in clean_folder(name).split("/") if p]
        if not parts:
            return "", True
        folders = self.folders()

        def best(part, candidates):  # the closest fit; ties go to the shallower folder
            scored = [(name_similarity(part, c.rpartition("/")[2]), -c.count("/"), c) for c in candidates]
            scored = [s for s in scored if s[0] >= MATCH]
            return max(scored)[2] if scored else None

        path = best(parts[0], folders)
        if path is None:
            return "/".join(parts), False
        for i, part in enumerate(parts[1:], 1):
            child = best(part, [f for f in folders if f.rpartition("/")[0] == path])
            if child is None:
                return "/".join([path, *parts[i:]]), False
            path = child
        return path, True

    def _existing_folder(self, folder: str) -> Path:
        path = self.folder_dir(folder) if folder else None
        if path is None or not path.is_dir():
            raise LibraryError(f"There is no folder {folder}")
        return path

    def rename_folder(self, old, new) -> str:
        """Renames or moves a folder (a / in the new name puts it inside another), songs and all."""
        old, new = clean_folder(old), clean_folder(new)
        if not old or not new:
            raise LibraryError("Give the folder a name")
        if old == new:
            return new
        if in_folder(new.lower(), old.lower()) and new.lower() != old.lower():
            raise LibraryError("A folder can't move into itself")
        with self.lock:
            source = self._existing_folder(old)
            target = self.folder_dir(new)
            if target.exists() and new.lower() != old.lower():  # a change of case only is a rename in place
                raise LibraryError(f"There is already a folder {new}")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                retry(lambda: os.replace(source, target), attempts=MOVE_ATTEMPTS)
            except PermissionError:
                raise PermissionError(f"Couldn't rename {old}: a file in it is in use. Is one of its songs playing somewhere?") from None
            self._index()
        self.bump()
        return new

    def delete_folder(self, folder, songs: str = "keep") -> dict:
        """Deletes a folder and its subfolders. Their songs move up to the folder's parent
        (songs='keep'), or go to the Recycle Bin with the folder (songs='recycle')."""
        folder = clean_folder(folder)
        with self.lock:
            path = self._existing_folder(folder)
            inside = self._walk(path)[0]
            moved = []
            if songs == "keep":
                parent = folder.rpartition("/")[0]
                for directory in inside:
                    self._move(directory, parent)
                    moved.append(directory.name)
            try:
                retry(lambda: recycle(path), attempts=MOVE_ATTEMPTS)
            except PermissionError:
                raise PermissionError(f"Couldn't delete {folder}: a file in it is in use. Is one of its songs playing somewhere?") from None
            self._index()
        self.bump()
        return {"recycled": [] if songs == "keep" else [d.name for d in inside], "moved": moved}

    # Waveforms ----------------------------------------------------------------------------------
    def waveform(self, track_id) -> Path:
        directory = self.track_dir(track_id)
        path = directory / "waveform.f32"
        audio = directory / "audio.flac"
        if not path.is_file() or path.stat().st_mtime_ns < audio.stat().st_mtime_ns:
            analyze(directory)
            self.bump()
        return path

    # On start -----------------------------------------------------------------------------------
    def backfill(self):
        """Makes the first library's in-app folders real, tidies up after an interrupted run, then
        gives songs saved before the library had them a name, peaks and a waveform. Oldest first, so
        default names are numbered in the order the songs were made."""
        self._migrate()
        self._tidy()
        changed = 0
        with self.lock:
            directories = self._walk()[0]
        names, pending = set(), []
        for directory in directories:
            try:
                meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("superseded_by"):
                continue
            if meta.get("name"):
                names.add(meta["name"])
            pending.append((directory, meta))
        for directory, meta in sorted(pending, key=lambda pair: pair[1].get("created", "")):
            try:
                if not meta.get("name"):
                    with self.lock:
                        fresh = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                        if not fresh.get("name"):
                            fresh["name"] = numbered(default_name((fresh.get("params") or {}).get("style", "")), names)
                            write_json(directory / "meta.json", fresh)
                            changed += 1
                        names.add(fresh["name"])
                try:
                    current = json.loads((directory / "peaks.json").read_text(encoding="utf-8")).get("version")
                except (OSError, ValueError):
                    current = None
                if current != ANALYSIS_VERSION or not (directory / "waveform.f32").is_file():
                    analyze(directory)
                    changed += 1
            except Exception as exc:  # one unreadable song shouldn't stop the rest
                print(f"Library: couldn't prepare {directory.name}: {exc}", flush=True)
            if changed and changed % 10 == 0:
                self.bump()
        if changed:
            self.bump()

    def _migrate(self):
        """The first library kept folders inside the studio: a `folder` field in each song's meta.json
        and the folder list in library.json. They become real folders, with their songs moved in."""
        legacy = self.root / LEGACY_INDEX
        try:
            folders = json.loads(legacy.read_text(encoding="utf-8")).get("folders", []) if legacy.is_file() else []
        except (OSError, ValueError, AttributeError):
            folders = []
        changed = False
        with self.lock:
            for folder in folders:
                try:
                    self.folder_dir(folder, create=True)
                    changed = True
                except (LibraryError, OSError) as exc:
                    print(f"Library: couldn't make the folder {folder}: {exc}", flush=True)
            for directory in self._walk()[0]:
                try:
                    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if "folder" not in meta:
                    continue
                folder = clean_folder(meta.pop("folder"))
                write_json(directory / "meta.json", meta)
                changed = True
                if folder and directory.parent == self.root:
                    try:
                        self._move(directory, folder)
                    except (LibraryError, OSError) as exc:
                        print(f"Library: couldn't move {directory.name} into {folder}: {exc}", flush=True)
            legacy.unlink(missing_ok=True)
        if changed:
            self.bump()

    def _tidy(self):
        """Songs left half-saved when the backend stopped mid-save, and drafts that a full-quality
        render replaced while a file in them was open, go to the Recycle Bin."""
        with self.lock:
            songs, _, saving = self._walk()
        stale = [d for d in saving if time.time() - d.stat().st_mtime > 600]
        for directory in songs:
            try:
                if json.loads((directory / "meta.json").read_text(encoding="utf-8")).get("superseded_by"):
                    stale.append(directory)
            except (OSError, ValueError):
                continue
        for directory in stale:
            try:
                recycle(directory)
            except OSError:
                pass
