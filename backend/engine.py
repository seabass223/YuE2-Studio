"""YuE2 wrapper sized for a 12 GB card (RTX 3060).

Memory strategy on top of the stock pipeline:
  * memory_budget_gib=12 -> torch is capped at 10 GiB and the VAE decodes in 512-frame tiles.
  * The MoT model has an AR half (~4.4 GB) and a NAR half (~2.8 GB); only one is on the GPU
    at a time. Token generation and the synthesis prefill use AR; the flow-matching solve
    swaps AR out for NAR (see _swap_ar_for_nar).
  * Between songs the whole model sits in system RAM; idle VRAM is just the CUDA context.
"""
from __future__ import annotations

import collections
import dataclasses
import json
import os
import random
import shutil
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch

import yue2.pipeline as yue2_pipeline
from yue2.pipeline import SemanticResult, SongResult, SymbolicPlan, YuE2Pipeline
from yue2.protocol import GenerationConfig, SongRequest
from yue2.storage import MODEL_FILES, MODEL_LICENSES, identity

import eta
import fitted
import keys
import library
import timeline
import transcribe
import vocal_check

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
OUTPUTS = Path(os.environ.get("YUE2_OUTPUTS") or ROOT / "outputs")  # the song library (another one for tests)
FRAME_RATE = 25  # 48 kHz audio / 1920-sample VAE hop
MAX_SECONDS = 360  # 9000 song tokens, the checkpoint's default ceiling
VOCAL_RETRIES = 2  # extra renders of an instrumental when the vocal check hears singing
DRAFT_STEPS = 12  # flow steps for a draft; synthesis is about half of a full-quality render
MAX_TAKES = 8  # songs one Generate may queue
REPOS = {"YuE2-3B": "m-a-p/YuE2-3B", "YuE2-Vae": "m-a-p/YuE2-Vae"}


# --- Hashing 7.3 GB of weights takes ~20 s; do it once per file change, not every launch. ---

_identity_cache_path = MODELS / ".identity-cache.json"
_original_identity = yue2_pipeline.model_identity


def _cached_identity(path, verify=True):
    path = Path(path)
    files = sorted(path.glob("*.safetensors")) + [path / "config.json"]
    stamp = [[f.name, f.stat().st_size, f.stat().st_mtime_ns] for f in files]
    key = str(path.resolve())
    try:
        cache = json.loads(_identity_cache_path.read_text())
    except (OSError, ValueError):
        cache = {}
    if cache.get(key, {}).get("stamp") == stamp:
        return cache[key]["identity"]
    result = _original_identity(path, verify=True)
    cache[key] = {"stamp": stamp, "identity": result}
    _identity_cache_path.write_text(json.dumps(cache, indent=2))
    return result


yue2_pipeline.model_identity = _cached_identity


# --- Windows PyTorch wheels are built without FlashAttention, but YuE2's CUDA-graph decoder
# picks it whenever the op schema exists. Choose the fastest backend that actually runs. ---

def _decode_attention_backend():
    if torch.backends.cuda.is_flash_attention_available():
        return "auto"
    try:
        import torch.nn.functional as F
        from torch.nn.attention import SDPBackend, sdpa_kernel
        q = torch.randn(2, 16, 1, 128, device="cuda", dtype=torch.bfloat16)
        kv = torch.randn(2, 8, 64, 128, device="cuda", dtype=torch.bfloat16)
        mask = torch.ones(2, 1, 1, 64, device="cuda", dtype=torch.bool)
        with sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
            F.scaled_dot_product_attention(q, kv, kv, attn_mask=mask, enable_gqa=True)
        torch.cuda.synchronize()
        return "cudnn"
    except Exception:
        return "sdpa"


def _patch_graph_attention(backend):
    import yue2.cuda_graph as cuda_graph
    original = cuda_graph.GraphAR

    class GraphAR(original):
        def __init__(self, *args, attention_backend="auto", **kwargs):
            if attention_backend == "auto":
                attention_backend = backend
            super().__init__(*args, attention_backend=attention_backend, **kwargs)

    cuda_graph.GraphAR = GraphAR


def _patch_gqa_attention():
    """Without FlashAttention, SDPA with enable_gqa=True falls back to the math kernel, which
    materializes the full attention matrix (GBs for long songs). Expanding K/V heads first lets
    the exact memory-efficient kernel run instead."""
    import torch.nn.functional as F
    import yue2.modeling_yue2 as modeling
    import yue2.nar as nar

    def sdpa(query, key, value, *, attn_mask=None, is_causal=False):  # [B, heads, T, D]
        if query.shape[1] != key.shape[1]:
            groups = query.shape[1] // key.shape[1]
            key, value = key.repeat_interleave(groups, 1), value.repeat_interleave(groups, 1)
        return F.scaled_dot_product_attention(query, key, value, attn_mask=attn_mask, is_causal=is_causal)

    original = nar.attention

    def attention(q, k, v, **kwargs):  # [T, heads, D]
        if q.shape[1] != k.shape[1]:
            groups = q.shape[1] // k.shape[1]
            k, v = k.repeat_interleave(groups, 1), v.repeat_interleave(groups, 1)
        return original(q, k, v, **kwargs)

    modeling.sdpa = sdpa
    nar.attention = attention


# --- Progress hook: the pipeline reports stages through _status(); we capture them. ---

class _Stage:
    def __init__(self, owner, label, total=None, unit=None):
        self.owner, self.label, self.total, self.unit, self.completed = owner, label, total, unit, 0
        owner._on_stage(self)

    def advance(self, count=1):
        self.completed += count

    def update(self, completed, total=None):
        self.completed = completed
        if total is not None:
            self.total = total

    def set_total(self, total):
        self.total = total

    def token(self, phase, token):
        self.advance()

    def finish(self, status="completed"):
        pass


def _ar_modules(model):
    parts = [model.model.embed_tokens, model.model.norm, model.model.rotary_emb, model.lm_head]
    for layer in model.model.layers:
        parts += [layer.input_layernorm, layer.self_attn, layer.post_attention_layernorm, layer.mlp]
    return parts


def _nar_aux_modules(model):
    return [model.llm2vae, model.vae2llm, model.time_embedder, model.latent_pos_embed]


def _nar_layer_modules(model):
    parts = []
    for layer in model.model.layers:
        parts += [layer.nar_input_layernorm, layer.nar_self_attn, layer.nar_pre_mlp_layernorm, layer.nar_mlp]
    return parts


def _move(modules, device):
    for module in modules:
        module.to(device)
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


@contextmanager
def _swap_ar_for_nar(model, enabled):
    """Replaces yue2.nar._offload_ar. The stock version only evicts AR weights during the
    flow-matching solve; here the NAR layers also stay in RAM during the AR prefill, so the
    two 2.8-4.4 GB halves are never on the GPU together."""
    device = next(model.vae2llm.parameters()).device
    ar = [m for m in _ar_modules(model) if m not in (model.model.norm, model.model.rotary_emb)]
    _move(ar, "cpu")
    _move(_nar_layer_modules(model), device)
    try:
        yield
    finally:
        _move(_nar_layer_modules(model), "cpu")
        _move(ar, device)


import yue2.nar as yue2_nar  # noqa: E402

yue2_nar._offload_ar = _swap_ar_for_nar


class LowVramPipeline(YuE2Pipeline):
    stage_listener = None

    @contextmanager
    def _status(self, label, *, total=None, unit=None):
        yield _Stage(self, label, total, unit)

    def _on_stage(self, stage):
        if self.stage_listener is not None:
            self.stage_listener(stage)

    def load_weights_to_ram(self):
        if self._model is None:
            from yue2.modeling_yue2 import YuE2ForCausalLM
            self._model = YuE2ForCausalLM.from_pretrained(
                self.model_dir, local_files_only=True, dtype=torch.bfloat16,
                low_cpu_mem_usage=True).eval()
        return self._model

    def _load_model(self, for_nar=False):
        model = self.load_weights_to_ram()
        with self._status("Loading model"):
            # AR prefill for synthesis also needs the small NAR helpers (embeddings, projections).
            _move(_nar_layer_modules(model) + ([] if for_nar else _nar_aux_modules(model)), "cpu")
            _move(_ar_modules(model) + (_nar_aux_modules(model) if for_nar else []), self.device)
        return model


# --- Model download ---

def model_dir(name):
    return MODELS / name


def models_present():
    return all(any(model_dir(n).glob("*.safetensors")) and (model_dir(n) / "config.json").exists()
               for n in REPOS)


def download_models():
    from huggingface_hub import snapshot_download
    patterns = sorted(MODEL_FILES) + ["model-?????-of-?????.safetensors"] + \
        ["licenses/" + n for n in sorted(MODEL_LICENSES)]
    for name, repo in REPOS.items():
        snapshot_download(repo, local_dir=model_dir(name), allow_patterns=patterns)


# --- Jobs ---

@dataclasses.dataclass
class Job:
    id: str
    params: dict
    state: str = "queued"  # queued | running | done | error | cancelled
    stage: str = "Queued"
    completed: int = 0
    total: int | None = None
    unit: str | None = None
    audio_seconds: float = 0.0  # song tokens so far / 25
    error: str | None = None
    track: dict | None = None
    created: float = dataclasses.field(default_factory=time.time)
    started: float | None = None  # when it left the queue
    finished_at: float | None = None
    cancel: bool = False
    part: str | None = None  # "Section 2 of 3: chorus" while rendering sections separately
    source: str = "studio"  # "studio" (this app's page) or "mcp" (another app, which decides playback)
    # "song"; "transcribe" for Import from audio (result holds the score); "finalize" renders a draft's
    # saved song tokens at full quality (target is the draft's id).
    kind: str = "song"
    result: dict | None = None
    folder: str = ""  # library folder the song is saved in
    folder_name: str | None = None  # or a name to find it by when the song is saved (library.find_folder)
    target: str | None = None
    label: str = ""  # what the queue shows: the song's (future) name
    audio_path: Path | None = None  # Import from audio: the uploaded recording
    token_base: int = 0  # song tokens written before the current "Generating song" stage (timeline sections)
    previous: str | None = None  # eta key of the stage before this one ("Loading model" runs twice per song)
    stage_started: float = dataclasses.field(default_factory=time.time)
    stage_seconds: dict = dataclasses.field(default_factory=dict)  # eta.ORDER key -> seconds, for estimates
    estimate: float | None = None  # expected seconds for the whole job, when queued
    _stage: _Stage | None = None

    # The pipeline reports each stage through LowVramPipeline._status(); stages it doesn't run
    # (Saving, Import from audio's) are entered by hand.
    def attach(self, stage):
        self.enter(stage.label)
        self._stage = stage

    def enter(self, label):
        self.close_stage()
        self._stage = None
        self.previous = eta.stage_key(self.stage) or self.previous
        self.stage, self.stage_started = label, time.time()
        self.completed, self.total, self.unit = 0, None, None

    def close_stage(self):
        key = eta.stage_key(self.stage)
        if key == "load" and self.previous == "tokens":
            key = "synth"  # the weights swapping to the synthesis half; result.json counts it there too
        if key and self.started:
            self.stage_seconds[key] = round(self.stage_seconds.get(key, 0.0) + time.time() - self.stage_started, 2)
        self.stage_started = time.time()

    @property
    def stage_completed(self):
        return self._stage.completed if self._stage is not None else self.completed

    @property
    def stage_total(self):
        return self._stage.total if self._stage is not None else self.total

    def view(self, estimator: eta.Estimator | None = None):
        stage = self._stage
        if stage is not None:
            self.stage, self.completed, self.total, self.unit = stage.label, stage.completed, stage.total, stage.unit
            if stage.label == "Generating song":
                self.audio_seconds = (self.token_base + stage.completed) / FRAME_RATE
        left = estimator.remaining(self) if estimator is not None else None
        end = self.finished_at or time.time()
        return {"id": self.id, "state": self.state, "stage": self.stage, "completed": self.completed,
                "total": self.total, "unit": self.unit, "audio_seconds": round(self.audio_seconds, 1),
                "max_seconds": self.params["max_seconds"],
                "elapsed": round(end - self.started, 1) if self.started else 0.0,
                "error": self.error, "track": self.track, "part": self.part, "source": self.source,
                "kind": self.kind, "result": self.result, "eta": left[0] if left else None,
                "eta_upper": bool(left and left[1]), "estimate": self.estimate,
                "draft": bool(self.params.get("draft")), "target": self.target, "label": self.label,
                "folder": self.folder_name or self.folder or None}

    def brief(self):
        """What the queue and the list of finished jobs show."""
        p = self.params
        track = self.track or {}
        return {"id": self.id, "state": self.state, "kind": self.kind, "source": self.source, "label": self.label,
                "instrumental": bool(p.get("instrumental")), "max_seconds": p.get("max_seconds"),
                "draft": bool(p.get("draft")), "seed": p.get("seed"), "estimate": self.estimate,
                "error": self.error, "target": self.target, "ran": self.started is not None,
                "folder": self.folder_name or self.folder or None,
                "track": {"id": track["id"], "name": track.get("name"), "duration": track.get("duration")}
                if track else None,
                "result": self.result if self.kind == "transcribe" else None}


def _float(params, key, default, lo, hi):
    value = params.get(key)
    value = default if value is None else float(value)
    if not lo <= value <= hi:
        raise ValueError(f"{key} must be between {lo} and {hi}")
    return value


def normalize_params(raw):
    style = str(raw.get("style", "")).strip()
    if not style:
        raise ValueError("Style description is required")
    instrumental = bool(raw.get("instrumental"))
    lyrics = "" if instrumental else str(raw.get("lyrics", ""))
    if not instrumental and not lyrics.strip():
        raise ValueError("Add lyrics, or switch on Instrumental")
    cot = raw.get("cot", "full")
    if cot not in {"full", "melody", "off"}:
        raise ValueError("cot must be full, melody or off")
    if instrumental and cot == "off":
        raise ValueError("Instrumental length fitting needs planning mode Full or Melody")
    seed = raw.get("seed")
    seed = random.randrange(0, 2**31) if seed in (None, "", -1) else int(seed)
    abc = (raw.get("abc") or "").strip() or None
    if abc:
        abc = fitted.clean_abc(abc)
    if abc and cot == "off":
        raise ValueError("A custom score needs planning mode Full or Melody")
    cfg = raw.get("cfg_scale")
    # A draft renders with DRAFT_STEPS; the steps asked for are kept for its full-quality render.
    draft = bool(raw.get("draft"))
    steps = int(_float(raw, "final_steps" if draft and raw.get("final_steps") else "ode_steps", 32, 4, 64))
    key = keys.parse_key(raw.get("key"))
    if key and abc:
        raise ValueError("A custom score sets its own key on its K: line; set Key to Auto or edit the score")
    if key and cot == "off":
        raise ValueError("Key needs planning mode Full or Melody (it is set on the planned score)")
    layout = None
    if instrumental and not abc and raw.get("timeline"):
        layout = timeline.Timeline.parse(raw["timeline"])
        # Chord symbols in every bar are what keep YuE2's audio on the timeline's beat grid; with
        # melody-only planning it drifts ~1 bar early and the last section ends up as padding.
        cot = "full"
        if key and layout.key and key != layout.key:
            raise ValueError(f"key {key} and timeline.key {layout.key} disagree; give one of them")
        layout.key = layout.key or key
        key = layout.key
    return {
        "style": style, "lyrics": lyrics, "instrumental": instrumental, "cot": cot, "seed": seed, "abc": abc,
        "key": key, "timeline": layout.to_dict() if layout else None,
        "vocal_check": instrumental and bool(raw.get("vocal_check", True)),
        "cfg_scale": None if cfg in (None, "") else _float(raw, "cfg_scale", 1.0, 0.0, 5.0),
        "max_seconds": round(layout.seconds, 2) if layout else int(_float(raw, "max_seconds", 240, 10, MAX_SECONDS)),
        "temperature": _float(raw, "temperature", 1.0, 0.05, 2.0),
        "top_p": _float(raw, "top_p", 0.95, 0.05, 1.0),
        "top_k": int(_float(raw, "top_k", 100, 1, 1000)),
        "repetition_penalty": _float(raw, "repetition_penalty", 1.2, 0.8, 2.0),
        "ode_steps": min(DRAFT_STEPS, steps) if draft else steps,
        "draft": draft,
        **({"final_steps": steps} if draft else {}),
    }


class Engine:
    def __init__(self):
        self.pipe: LowVramPipeline | None = None
        self.status = "starting"  # starting | downloading | loading | ready | error
        self.status_detail = ""
        self.attention = "auto"
        self.job: Job | None = None  # the job running now, else the last one that ran
        self.queue: list[Job] = []  # waiting, in the order they will run
        self.finished: collections.deque[Job] = collections.deque(maxlen=20)  # newest last; the page reacts to each once
        self.lock = threading.Condition()  # guards job/queue/finished; the queue worker waits on it
        self.last_peak_gib: float | None = None
        OUTPUTS.mkdir(parents=True, exist_ok=True)
        self.library = library.Library(OUTPUTS)
        self.estimator = eta.Estimator()

    # Startup ---------------------------------------------------------------
    def start(self):
        threading.Thread(target=self._boot, name="yue2-boot", daemon=True).start()
        threading.Thread(target=self._work, name="yue2-queue", daemon=True).start()
        threading.Thread(target=self._prepare_library, name="library", daemon=True).start()

    def _set_status(self, status, detail=""):
        with self.lock:
            self.status, self.status_detail = status, detail
            self.lock.notify_all()

    def _boot(self):
        try:
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA is not available to PyTorch")
            self.attention = _decode_attention_backend()
            if self.attention != "auto":
                _patch_graph_attention(self.attention)
                _patch_gqa_attention()
            print(f"Decode attention backend: {self.attention}", flush=True)
            if not models_present():
                self._set_status("downloading", "Downloading YuE2 weights (~7.8 GB)")
                download_models()
            self._set_status("loading", "Verifying and loading weights")
            started = time.perf_counter()
            pipe = LowVramPipeline(model_dir("YuE2-3B"), model_dir("YuE2-Vae"), device="cuda",
                                   memory_budget_gib=12, offload_ar=True, progress=True)
            pipe.load_weights_to_ram()
            self.pipe = pipe
            print(f"Weights loaded in {time.perf_counter() - started:.1f} s", flush=True)
            self._set_status("ready")
        except Exception as exc:  # surfaced in the UI
            traceback.print_exc()
            self._set_status("error", f"{type(exc).__name__}: {exc}")

    def _prepare_library(self):
        self.estimator = eta.Estimator.from_history(self.library.song_dirs())
        self.library.backfill()

    # Status ----------------------------------------------------------------
    def gpu(self):
        try:
            free, total = torch.cuda.mem_get_info()
        except Exception:  # no CUDA, or a crashed CUDA context (reported via the job error)
            return None
        return {"name": torch.cuda.get_device_name(0), "total_gib": round(total / 2**30, 1),
                "used_gib": round((total - free) / 2**30, 1), "last_peak_gib": self.last_peak_gib}

    def snapshot(self):
        with self.lock:
            job, queue, recent = self.job, list(self.queue), list(self.finished)
        current = job.view(self.estimator) if job else None
        left = current["eta"] if job is not None and job.state == "running" else 0.0
        waiting = [j.estimate for j in queue]
        return {"status": self.status, "detail": self.status_detail, "gpu": self.gpu(), "job": current,
                "queue": [j.brief() for j in queue], "recent": [j.brief() for j in recent],
                # Time until the queue is empty: the running job's time left plus every waiting one's estimate.
                "queue_eta": None if left is None or None in waiting else round(left + sum(waiting), 1),
                "library_version": self.library.version, "audio_import": transcribe.installed()}

    # The queue -------------------------------------------------------------
    # One job runs at a time (a song, a draft's full-quality render, or an Import from audio), so they
    # never share the GPU. Songs from the studio page and from MCP clients wait in one queue, in order.
    def busy(self):
        return bool(self.job and self.job.state == "running")

    def active(self):
        """A job is running or waiting: the backend stays up for it."""
        with self.lock:
            return self.busy() or bool(self.queue)

    def position(self, job) -> int:
        """How many jobs run before `job`, the running one included."""
        with self.lock:
            return (self.queue.index(job) if job in self.queue else 0) + (1 if self.busy() else 0)

    def _add(self, jobs, front=False):
        with self.lock:
            for job in jobs:
                job.estimate = 30.0 if job.kind == "transcribe" else self.estimator.total(job.params, job.kind)
            if front:
                self.queue[0:0] = jobs
            else:
                self.queue.extend(jobs)
            self.lock.notify_all()
        return jobs

    def enqueue(self, raw, *, source="studio", takes=1, folder="", folder_name=None) -> list[Job]:
        """Queues `takes` songs with these settings. A locked seed counts up (seed, seed+1, ...); a
        random seed is new for every take. They're saved in `folder`, or in the folder `folder_name`
        means once they're done (matched loosely; see library.find_folder)."""
        if self.status == "error":
            raise RuntimeError(f"YuE2 isn't available: {self.status_detail}")
        takes = int(takes or 1)
        if not 1 <= takes <= MAX_TAKES:
            raise ValueError(f"takes must be between 1 and {MAX_TAKES}")
        first = normalize_params(raw)
        locked = raw.get("seed") not in (None, "", -1)
        params = [first] + [{**first, "seed": (first["seed"] + i) % 2**31 if locked else random.randrange(0, 2**31)}
                            for i in range(1, takes)]
        label, folder = library.default_name(first["style"]), library.clean_folder(folder)
        return self._add([Job(id=uuid.uuid4().hex[:12], params=p, source=source, folder=folder, label=label,
                              folder_name=(folder_name or "").strip() or None) for p in params])

    def submit(self, raw, takes=1, folder=""):
        return [job.view(self.estimator) for job in self.enqueue(raw, takes=takes, folder=folder)]

    def another_take(self, track_id) -> Job:
        """A saved song's settings with a new seed, saved to the same folder."""
        meta = self.library.read_meta(track_id)
        folder = self.library.folder_of(self.library.track_dir(track_id))
        return self.enqueue({**meta["params"], "seed": None}, folder=folder)[0]

    def finalize(self, track_id) -> Job:
        """Queues a draft's full-quality render: its saved song tokens through the full flow steps."""
        meta = self.library.read_meta(track_id)
        p = meta["params"]
        if not p.get("draft"):
            raise ValueError("This song is already at full quality")
        with self.lock:
            pending = ([self.job] if self.busy() else []) + self.queue
            if any(j.kind == "finalize" and j.target == track_id for j in pending):
                raise RuntimeError("This draft is already queued for its full-quality render")
        params = {**p, "ode_steps": p.get("final_steps") or 32, "duration": meta.get("duration")}
        job = Job(id=uuid.uuid4().hex[:12], params=params, kind="finalize", target=track_id,
                  label=meta.get("name") or library.default_name(p.get("style", "")))
        return self._add([job])[0]

    def start_transcription(self, audio: Path, name: str) -> Job:
        """Import from audio: transcribe `audio` (saved in its imports/ folder) to a melody score. It goes
        to the front of the queue; it doesn't need YuE2, whose weights sit in system RAM meanwhile."""
        with self.lock:
            if any(j.kind == "transcribe" for j in self.queue) or (self.busy() and self.job.kind == "transcribe"):
                raise RuntimeError("Wait for the audio import that's already running")
        job = Job(id=uuid.uuid4().hex[:12], params={"max_seconds": MAX_SECONDS, "name": name}, kind="transcribe",
                  audio_path=audio, label=name)
        return self._add([job], front=True)[0]

    def cancel(self, job_id=None) -> bool:
        """Stops the running job (or the job with this id), or takes a waiting one off the queue."""
        with self.lock:
            if job_id is None or (self.job is not None and self.job.id == job_id):
                if self.busy():
                    self.job.cancel = True
                    return True
                return False
            for job in self.queue:
                if job.id == job_id:
                    self._drop(job)
                    return True
        return False

    def clear_queue(self) -> int:
        with self.lock:
            waiting = list(self.queue)
            for job in waiting:
                self._drop(job)
        return len(waiting)

    def _drop(self, job, error=None):  # lock held
        self.queue.remove(job)
        job.cancel = True
        job.state, job.stage, job.error = ("error", "Failed", error) if error else ("cancelled", "Cancelled", None)
        job.finished_at = time.time()
        if job.kind == "transcribe" and job.audio_path is not None:  # never keep an import's recording
            shutil.rmtree(job.audio_path.parent, ignore_errors=True)
        self.finished.append(job)
        self.lock.notify_all()

    def _next(self):
        """The first waiting job that can run now (lock held). Songs wait for the model; an import doesn't."""
        for job in list(self.queue):
            if job.kind == "transcribe" or self.status == "ready":
                return job
            if self.status == "error":
                self._drop(job, error=f"YuE2 isn't available: {self.status_detail}")
        return None

    def _work(self):
        while True:
            with self.lock:
                job = self._next()
                while job is None:
                    self.lock.wait(1.0)
                    job = self._next()
                self.queue.remove(job)
                self.job = job
                job.state, job.started = "running", time.time()
                job.enter("Starting SheetSage2" if job.kind == "transcribe" else "Starting")
            try:
                {"transcribe": self._transcribe, "finalize": self._finalize}.get(job.kind, self._run)(job)
            except Exception as exc:  # the runners report their own errors; this is the backstop
                self._fail(job, exc)
            with self.lock:
                job.close_stage()
                job.finished_at = time.time()
                self.finished.append(job)
                self.lock.notify_all()

    # Generation ------------------------------------------------------------
    def _fail(self, job, exc):
        traceback.print_exc()
        job.enter("Failed")
        job.state = "error"
        if isinstance(exc, torch.OutOfMemoryError):
            job.error = "Ran out of GPU memory. Try a shorter length or close other GPU apps."
        elif isinstance(exc, torch.AcceleratorError):  # CUDA context is unusable from here on
            job.error = f"GPU error: {exc}".splitlines()[0]
            self._set_status("error", "GPU error. Close and relaunch YuE2 Studio.")
        else:
            job.error = f"{type(exc).__name__}: {exc}"

    def _release(self, pipe, base_config):
        pipe.generation_config = base_config
        pipe.stage_listener = None
        self.last_peak_gib = round(torch.cuda.max_memory_reserved() / 2**30, 2)
        # Weights go back to system RAM so idle VRAM is near zero.
        try:
            if pipe._model is not None:
                pipe._model.to("cpu")
            torch.cuda.empty_cache()
        except Exception:
            traceback.print_exc()

    def _run(self, job: Job):
        pipe = self.pipe
        p = job.params
        pipe.stage_listener = job.attach
        base_config = pipe.generation_config
        pipe.generation_config = dataclasses.replace(base_config, ode_steps=p["ode_steps"])
        max_tokens = p["max_seconds"] * FRAME_RATE
        semantic = {"temperature": p["temperature"], "top_p": p["top_p"], "top_k": p["top_k"],
                    "repetition_penalty": p["repetition_penalty"], "max_tokens": max_tokens,
                    "min_tokens": min(200, max_tokens)}
        torch.cuda.reset_peak_memory_stats()
        try:
            if p["instrumental"]:
                song, extra = self._instrumental(job, pipe, p, semantic)
            else:
                abc, extra = p["abc"], {}
                if p.get("key"):  # YuE2's own plan with the key set, then given to it as the score
                    request = SongRequest(style=p["style"], lyrics=p["lyrics"], cot=p["cot"], seed=p["seed"],
                                          cfg_scale=p["cfg_scale"])
                    abc, plan_info = keys.plan_score(pipe, request, p["key"], cancelled=lambda: job.cancel)
                    extra = {"plan": plan_info}
                song = pipe(style=p["style"], lyrics=p["lyrics"], cot=p["cot"], seed=p["seed"],
                            abc=abc, cfg_scale=p["cfg_scale"], semantic_sampling=semantic,
                            cancelled=lambda: job.cancel)
            job.enter("Saving")
            job.track = self._save(job, song, extra)
            job.enter("Done")
            job.state = "done"
        except InterruptedError:
            job.enter("Cancelled")
            job.state = "cancelled"
        except Exception as exc:
            self._fail(job, exc)
        finally:
            self._release(pipe, base_config)

    def _instrumental(self, job, pipe, p, semantic):
        """Strict-length instrumental: fitted score plan, vocal line moved to the instrument voice."""
        target = p["max_seconds"]
        cancelled = lambda: job.cancel  # noqa: E731
        style = fitted.instrumental_style(p["style"])
        plan_info, planned_quarters, layout = {}, None, None
        raw = p["abc"]
        if p.get("timeline"):
            layout = timeline.Timeline.parse(p["timeline"])
            for attempt in range(3):  # YuE2 occasionally writes notation the parser rejects; re-plan
                seed = p["seed"] + attempt
                request = SongRequest(style=style, lyrics=layout.planning_lyrics(), cot=p["cot"], seed=seed)
                raw, plan_info = timeline.plan_score(pipe, request, layout, cancelled=cancelled)
                try:
                    abc, fit_info, has_chords = timeline.finish_score(raw, layout, keep_chords=p["cot"] == "full")
                    break
                except ValueError as exc:
                    print(f"Planned score rejected (seed {seed}): {exc}\n{raw}", flush=True)
                    if attempt == 2:
                        raise
            plan_info["plan_seed"] = seed
        else:
            if raw is None:
                request = SongRequest(style=style, lyrics=fitted.planning_sections(target), cot=p["cot"],
                                      seed=p["seed"])
                raw, plan_info = fitted.plan_score(pipe, request, target, key=p.get("key"), cancelled=cancelled)
                planned_quarters = plan_info["planned_quarters"]
            abc, fit_info, has_chords = fitted.fit_score(raw, target, keep_chords=p["cot"] == "full",
                                                         planned_quarters=planned_quarters)
        # YuE2 tends to finish a few % ahead of the score's nominal length; hold the song open until
        # the last second so the music fills the target instead of trailing into padding.
        tokens = int(round(target * FRAME_RATE))
        semantic = {**semantic, "max_tokens": tokens, "min_tokens": tokens - FRAME_RATE}
        if layout and layout.strict:
            song, sections, check = self._render_sections(job, pipe, p, layout, abc, has_chords, semantic, cancelled)
        else:
            render = fitted.render_labels(abc)

            def whole(attempt, first):  # a single-pass render always starts over, with a new seed
                job.part = f"Vocal retry {attempt} of {VOCAL_RETRIES}" if attempt else None
                job.token_base = 0
                return pipe(style=style, lyrics=fitted.lyric_tags(render), cot="full" if has_chords else "melody",
                            seed=p["seed"] + 1000 * attempt, abc=render, cfg_scale=p["cfg_scale"],
                            semantic_sampling=semantic, cancelled=cancelled), None

            song, sections, check = self._render_checked(job, pipe, p, layout, whole)
        if layout:
            song.audio = timeline.silence_audio(song.audio, song.sample_rate, layout)
        song.audio = fitted.exact_length(song.audio, song.sample_rate, target, song.truncated["semantic"])
        return song, {"plan": plan_info, "fit": fit_info, "raw_score": raw, "sections": sections, "vocal_check": check}

    def _render_sections(self, job, pipe, p, layout, abc, has_chords, semantic, cancelled):
        """Exact section timing without seams: song tokens are written section by section, each
        continuing from the previous section's tokens and held to exactly its length (a one-pass
        render drifts up to ~1 bar); then the whole token stream becomes audio in one pass."""
        start = time.perf_counter()
        cot = "full" if has_chords else "melody"
        sampling = {key: semantic[key] for key in ("temperature", "top_p", "top_k", "repetition_penalty")}
        render = fitted.render_labels(abc)
        request = SongRequest(style=fitted.instrumental_style(p["style"]), lyrics=fitted.lyric_tags(render), cot=cot,
                              seed=p["seed"], abc=render, cfg_scale=p["cfg_scale"])
        plan = pipe.plan(request=request)
        previous = {"tokens": None, "report": []}
        starts = _section_token_starts(layout)

        def sections(attempt, first):  # (re)write the tokens from section `first` on, then render all
            retry = f"Vocal retry {attempt} of {VOCAL_RETRIES}" if attempt else ""

            def on_section(index, label):
                job.token_base = starts[index]  # so progress and time left count the whole song
                job.part = (f"{retry} · " if retry else "") + f"Section {index + 1} of {len(layout.sections)}: {label}"

            tokens, report = timeline.chain_song_tokens(
                pipe, layout, abc, style=p["style"], cot=cot, seed=p["seed"], cfg_scale=p["cfg_scale"],
                sampling=sampling, cancelled=cancelled, on_section=on_section,
                tokens=previous["tokens"], first=first, attempt=attempt)
            report = previous["report"][:first] + report
            previous.update(tokens=tokens, report=report)
            job.part = retry or None
            result = SemanticResult(plan, tokens, {"sections": report}, report[-1]["hit_cap"])
            latents = pipe.synthesize(result, cancelled=cancelled)
            if cancelled():
                raise InterruptedError("Cancelled before VAE")
            audio = pipe.decode(latents)
            song = SongResult(audio, 48000, result, latents, pipe.effective_config(request), pipe.weights,
                              {"e2e_seconds": time.perf_counter() - start}, "timeline-sections")
            return song, report

        return self._render_checked(job, pipe, p, layout, sections)

    def _render_checked(self, job, pipe, p, layout, render):
        """Render; with the vocal check on, listen for singing and render again from the first
        section that has it (up to VOCAL_RETRIES more times), keeping the render with the least.
        render(attempt, first) -> (song, report) writes the song from section index `first` on.
        Returns (song, report, check report for meta.json, or None with the check off)."""
        start = time.perf_counter()
        song, report = render(0, 0)
        if not p.get("vocal_check"):
            return song, report, None
        if not vocal_check.available():
            return song, report, {"skipped": "The vocal check isn't installed. Run Install.cmd again."}
        spans = timeline.section_spans(layout) if layout else [("song", 0.0, len(song.audio) / song.sample_rate)]
        check, best = {"threshold": vocal_check.THRESHOLD, "attempts": []}, None
        for attempt in range(VOCAL_RETRIES + 1):
            if attempt:
                song, report = render(attempt, first)
            try:
                heard = self._listen(pipe, song, layout, spans)
            except Exception as exc:  # e.g. no network for the first weights download
                traceback.print_exc()
                check["skipped"] = f"{type(exc).__name__}: {exc}"
                break
            check["attempts"].append({"from": spans[first][0] if attempt else None,
                                      "sections": [{"label": label, "singing": score}
                                                   for (label, _, _), score in zip(spans, heard)]})
            if best is None or max(heard) < best[0]:
                best = (max(heard), song, report, attempt)
            singing = [i for i, score in enumerate(heard) if score >= vocal_check.THRESHOLD]
            if not singing:
                break
            first = singing[0]
        job.part = None
        if best is None:
            return song, report, check
        _, song, report, check["kept"] = best
        check["clean"] = best[0] < vocal_check.THRESHOLD
        song.timing["e2e_seconds"] = max(song.timing["e2e_seconds"], time.perf_counter() - start)  # all attempts
        return song, report, check

    def _listen(self, pipe, song, layout, spans):
        """Singing probability per (label, start, end) span of the song, as it will be saved."""
        audio = timeline.silence_audio(song.audio, song.sample_rate, layout) if layout else song.audio
        if not vocal_check.loaded():
            label = "Loading vocal check" if vocal_check.downloaded() else "Downloading vocal check (~410 MB)"
            with pipe._status(label):
                vocal_check.load()
        with pipe._status("Checking for vocals"):
            rows = vocal_check.windows(audio, song.sample_rate, device=pipe.device)
        return vocal_check.span_scores(rows, [(start, end) for _, start, end in spans])


    def _song_folder(self, job) -> str:
        """Where a finished song goes. A folder asked for by name is looked up now rather than when the
        song was queued, in case folders were renamed or moved meanwhile."""
        if job.folder_name:
            try:
                return self.library.find_folder(job.folder_name)[0]
            except Exception:  # never lose a song over its folder: the library itself
                traceback.print_exc()
                return ""
        return job.folder

    def _save(self, job, song, extra):
        # Written under a hidden name and renamed into place once complete (see library.new_song).
        directory, final = self.library.new_song(f"{datetime.now():%Y%m%d-%H%M%S}-{job.id[:6]}", self._song_folder(job))
        song.save_artifacts(directory)
        if extra.get("raw_score"):
            (directory / "score-planned.abc").write_text(extra["raw_score"], encoding="utf-8")
        self._analyze(directory, song)
        p = job.params
        meta = {"id": final.name, "created": datetime.now(timezone.utc).isoformat(),
                **self.library.song_fields(p["style"]),
                "duration": round(len(song.audio) / song.sample_rate, 2),
                "truncated": bool(song.truncated["semantic"]),
                "seconds_taken": round(time.time() - job.started, 1),  # wall clock, every vocal retry included
                "has_score": song.abc is not None, "params": p, "source": job.source,
                "plan": extra.get("plan"), "fit": extra.get("fit"), "sections": extra.get("sections"),
                "vocal_check": extra.get("vocal_check"),
                "stage_seconds": {**job.stage_seconds, "save": round(time.time() - job.stage_started, 2)}}
        library.write_json(directory / "meta.json", meta)
        self.library.finish_song(directory, final)
        self.estimator.learn(self.library.song_dirs())
        return {**meta, "folder": self.library.folder_of(final)}  # where it went, for the MCP result

    @staticmethod
    def _analyze(directory, song):
        try:
            library.analyze(directory, song.audio, song.sample_rate)
        except Exception:  # the waveform is drawn again on demand; never lose a song over it
            traceback.print_exc()

    # Drafts ----------------------------------------------------------------
    def _finalize(self, job: Job):
        """A draft at full quality. Flow steps only shape the audio, not the song tokens, so its saved
        tokens are synthesized again with the full steps and decoded, then finished like the draft
        was. The result is saved as a new song that takes the draft's place (name, folder, star,
        tags, date) and the draft goes to the Recycle Bin."""
        pipe = self.pipe
        steps = job.params["ode_steps"]
        pipe.stage_listener = job.attach
        base_config = pipe.generation_config
        pipe.generation_config = dataclasses.replace(base_config, ode_steps=steps)
        torch.cuda.reset_peak_memory_stats()
        try:
            source = self.library.track_dir(job.target)
            meta = json.loads((source / "meta.json").read_text(encoding="utf-8"))
            truncated = bool(json.loads((source / "result.json").read_text(encoding="utf-8"))["truncated"]["semantic"])
            plan = SymbolicPlan.load(source)
            semantic = SemanticResult(plan, [int(t) for t in np.load(source / "semantic.npy")], {}, truncated)
            start = time.perf_counter()
            latents = pipe.synthesize(semantic, cancelled=lambda: job.cancel)
            if job.cancel:
                raise InterruptedError("Cancelled before VAE")
            nar_seconds = time.perf_counter() - start
            audio = pipe.decode(latents)
            p = meta["params"]
            if p.get("instrumental"):  # as _instrumental() finished the draft
                layout = timeline.Timeline.parse(p["timeline"]) if p.get("timeline") else None
                if layout:
                    audio = timeline.silence_audio(audio, 48000, layout)
                audio = fitted.exact_length(audio, 48000, p["max_seconds"], truncated)
            config = json.loads((source / "config.json").read_text(encoding="utf-8"))
            config.setdefault("generation", {})["ode_steps"] = steps
            overrides = config.setdefault("overrides", {})
            overrides.pop("ode_steps", None)
            if steps != GenerationConfig().ode_steps:
                overrides["ode_steps"] = steps
            timing = {"nar_seconds": nar_seconds, "vae_seconds": time.perf_counter() - start - nar_seconds,
                      "e2e_seconds": time.perf_counter() - start}
            song = SongResult(audio, 48000, semantic, latents, config, pipe.weights, timing,
                              identity({"request": plan.request.to_dict(), "config": config, "weights": pipe.weights}))
            job.enter("Saving")
            job.track = self._save_final(job, source, meta, song, steps)
            job.enter("Done")
            job.state = "done"
        except InterruptedError:
            job.enter("Cancelled")
            job.state = "cancelled"
        except Exception as exc:
            self._fail(job, exc)
        finally:
            self._release(pipe, base_config)

    def _save_final(self, job, source: Path, meta: dict, song, steps: int) -> dict:
        # Next to the draft, wherever it is now.
        name = f"{datetime.now():%Y%m%d-%H%M%S}-{job.id[:6]}"
        directory, final = self.library.new_song(name, self.library.folder_of(source))
        song.save_artifacts(directory)
        if (source / "score-planned.abc").is_file():
            shutil.copy2(source / "score-planned.abc", directory / "score-planned.abc")
        self._analyze(directory, song)
        params = {key: value for key, value in meta["params"].items() if key != "final_steps"}
        done = {**meta, "id": final.name, "params": {**params, "ode_steps": steps, "draft": False},
                "duration": round(len(song.audio) / song.sample_rate, 2),
                "finalize": {"from": source.name, "draft_steps": meta["params"].get("ode_steps"), "steps": steps,
                             "seconds": round(time.time() - job.started, 1)}}
        done.pop("folder", None)  # the first library's in-app folder field; the song's place on disk says it now
        library.write_json(directory / "meta.json", done)
        self.library.finish_song(directory, final)
        try:
            library.retry(lambda: library.recycle(source), attempts=4)
        except OSError:  # a file in it is open (playing?): hide the draft now, recycle it on the next start
            library.write_json(source / "meta.json", {**meta, "superseded_by": final.name})
        self.library.bump()
        return done

    # Import from audio -------------------------------------------------------
    def _transcribe(self, job: Job):
        audio = job.audio_path

        def progress(event):
            stage = event["stage"]
            if stage == "loading":
                job.stage = "Loading SheetSage2"
            elif stage in ("encoding", "decoding"):
                job.stage, job.completed, job.unit = "Transcribing melody", event["tokens"], "tokens"
                job.part = f"Window {event['window']} of {event['windows']}" if event["windows"] > 1 else None
            elif stage == "notation":
                job.stage, job.completed, job.unit, job.part = "Writing score", 0, None, None

        try:
            result = transcribe.run(audio, audio.parent, max_seconds=MAX_SECONDS, on_progress=progress,
                                    cancelled=lambda: job.cancel)
            print(f"Transcribed {job.params['name']}: {result['duration']} s of audio in {result['seconds']} s "
                  f"on {result['device']}, peak {result['peak_gpu_mib']} MiB", flush=True)
            job.result = {"abc": result["abc"], "name": job.params["name"], "duration": result["duration"],
                          "truncated": result["duration"] >= MAX_SECONDS - 0.5, "warnings": result["warnings"],
                          "folder": audio.parent.name}
            job.state, job.stage, job.part = "done", "Done", None
        except InterruptedError:
            job.state, job.stage, job.part = "cancelled", "Cancelled", None
        except Exception as exc:
            traceback.print_exc()
            job.state, job.stage, job.part = "error", "Failed", None
            job.error = f"Couldn't transcribe {job.params['name']}: {exc}"
        finally:  # keep a finished import's score files, never the copy of the recording
            if job.result is None:
                shutil.rmtree(audio.parent, ignore_errors=True)
            else:
                audio.unlink(missing_ok=True)

    # Library ---------------------------------------------------------------
    def tracks(self):
        return self.library.items()

    def track_dir(self, track_id):
        return self.library.track_dir(track_id)

    def delete(self, track_ids) -> list[str]:
        """Sends songs to the Recycle Bin; returns the ids that went."""
        with self.lock:
            pending = ([self.job] if self.busy() else []) + self.queue
            rendering = {j.target for j in pending if j.kind == "finalize"}
        if rendering & set(track_ids):
            raise RuntimeError("A draft you're deleting is queued for its full-quality render. "
                               "Take it off the queue first.")
        return self.library.delete(track_ids)


def _section_token_starts(layout) -> list[int]:
    """Song tokens before each timeline section, on the grid chain_song_tokens writes them on."""
    seconds_per_bar = layout.bar_quarters * 60 / layout.bpm
    starts, bar = [], 0
    for _, count in layout.sections:
        starts.append(int(round(bar * seconds_per_bar * FRAME_RATE)))
        bar += count
    return starts


_mp3_lock = threading.Lock()


def ensure_mp3(directory: Path) -> Path:
    """320 kbps MP3 next to audio.flac, encoded on first use and re-encoded if the FLAC is newer."""
    flac = directory / "audio.flac"
    mp3 = flac.with_suffix(".mp3")
    with _mp3_lock:  # the REST route and MCP may ask for the same file at once
        if mp3.is_file() and mp3.stat().st_mtime >= flac.stat().st_mtime:
            return mp3
        import soundfile as sf
        audio, sample_rate = sf.read(flac, dtype="float32")
        partial = mp3.with_suffix(".mp3.part")
        sf.write(partial, audio, sample_rate, format="MP3", subtype="MPEG_LAYER_III",
                 bitrate_mode="CONSTANT", compression_level=0.0)
        os.replace(partial, mp3)
    return mp3
