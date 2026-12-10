"""Time-left estimates for songs in the queue, from how long recent songs took.

A song runs through these stages (keys of STAGES): load the model onto the GPU, plan the score,
write the song tokens (25 per second of music), synthesize the audio (flow-matching steps), decode
it, listen for stray vocals (instrumentals) and save. Each stage's expected length is modelled from
the timings saved with recent songs (result.json, and meta.json's stage_seconds). While a stage
runs, its own progress (tokens written, steps done) gives a live rate that replaces the model.
"""
from __future__ import annotations

import json
import statistics
import time

import numpy as np

FRAME_RATE = 25  # song tokens per second of music
ORDER = ("load", "plan", "tokens", "synth", "decode", "check", "save")
STAGES = {"Loading model": "load", "Planning score": "plan", "Using provided score": "plan",
          "Generating song": "tokens", "Synthesizing audio": "synth", "Loading audio decoder": "decode",
          "Decoding audio": "decode", "Loading vocal check": "check", "Downloading vocal check (~410 MB)": "check",
          "Checking for vocals": "check", "Saving": "save"}
STAGE_LABELS = {"synth": "Synthesizing audio", "decode": "Decoding audio"}  # the stages that report steps
SECTION_PREFILL = 0.7  # seconds each separately written timeline section adds


def stage_key(label: str | None) -> str | None:
    return STAGES.get(label or "")


class Estimator:
    def __init__(self):
        # Defaults measured on an RTX 3060 (12 GB); replaced by fits to this machine's history.
        self.tps = 54.0  # song tokens per second with one guidance branch
        self.synth = (7.0, 0.187, 0.00194)  # seconds at 32 flow steps: a + b*D + c*D^2 for D seconds of music
        self.decode = (1.0, 0.038)  # a + b*D
        self.plan = (1.5, 0.2)  # a + b*D, YuE2 writing the score
        self.fixed = {"load": 3.0, "check": 3.0, "save": 2.0}

    @classmethod
    def from_history(cls, directories, limit: int = 80) -> Estimator:
        """Fitted to the last `limit` of these song folders (oldest first)."""
        estimator = cls()
        try:
            estimator.fit(list(directories)[-limit:])
        except Exception as exc:  # estimates are a nicety; never fail startup over them
            print(f"ETA: kept the default timings ({type(exc).__name__}: {exc})", flush=True)
        return estimator

    def fit(self, directories):
        tps, synth_x, synth_y, decode, plan = [], [], [], [], []
        fixed = {key: [] for key in self.fixed}
        for directory in directories:
            try:
                meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                timing = json.loads((directory / "result.json").read_text(encoding="utf-8")).get("timing", {})
            except (OSError, ValueError):
                continue
            params = meta.get("params") or {}
            seconds = meta.get("duration") or 0
            retried = len((meta.get("vocal_check") or {}).get("attempts") or []) > 1
            if seconds <= 0 or retried or meta.get("finalize"):
                continue
            semantic = timing.get("semantic") or {}
            if semantic.get("output_tps") and semantic.get("cfg_branches", 1) == 1:
                tps.append(semantic["output_tps"])
            if timing.get("nar_seconds"):
                scale = (params.get("ode_steps") or 32) / 32
                synth_x.append([1.0, scale * seconds, scale * seconds ** 2])
                synth_y.append(timing["nar_seconds"])
            if timing.get("vae_seconds"):
                decode.append((seconds, timing["vae_seconds"]))
            stages = meta.get("stage_seconds") or {}
            if stages.get("plan") and not params.get("abc"):
                plan.append((seconds, stages["plan"]))
            for key in fixed:
                if stages.get(key):
                    fixed[key].append(stages[key])
        if len(tps) >= 3:
            self.tps = statistics.median(tps)
        if len(synth_y) >= 6:
            coef, *_ = np.linalg.lstsq(np.array(synth_x), np.array(synth_y), rcond=None)
            if coef[1] > 0 and coef[2] >= 0:
                self.synth = tuple(float(c) for c in coef)
        if len(decode) >= 4:
            slope, intercept = np.polyfit(*zip(*decode), 1)
            if slope > 0:
                self.decode = (max(float(intercept), 0.0), float(slope))
        if len(plan) >= 4:
            self.plan = (1.5, statistics.median(s / d for d, s in plan))
        for key, values in fixed.items():
            if len(values) >= 3:
                self.fixed[key] = statistics.median(values)

    def learn(self, directories, limit: int = 80):
        """Refits to the latest songs (oldest first), a just-saved one included."""
        try:
            self.fit(list(directories)[-limit:])
        except Exception:
            pass

    # Estimates ----------------------------------------------------------------------------------
    def stages(self, params: dict, kind: str = "song", seconds: float | None = None) -> dict[str, float]:
        """Expected seconds per stage for a whole job."""
        if kind == "transcribe":
            return {}
        length = float(seconds or params.get("duration") or params.get("max_seconds") or 60)
        scale = (params.get("ode_steps") or 32) / 32
        a, b, c = self.synth
        out = {"load": self.fixed["load"]}
        if kind == "song":
            if params.get("cot", "full") != "off" and not params.get("abc"):
                out["plan"] = self.plan[0] + self.plan[1] * length
            cfg = params.get("cfg_scale")
            rate = self.tps if cfg in (None, 1, 1.0) else self.tps * 0.6
            sections = len((params.get("timeline") or {}).get("sections") or [])
            strict = sections and (params.get("timeline") or {}).get("strict", True)
            out["tokens"] = length * FRAME_RATE / rate + (SECTION_PREFILL * sections if strict else 0)
        out["synth"] = a + scale * (b * length + c * length ** 2)
        out["decode"] = self.decode[0] + self.decode[1] * length
        if kind == "song" and params.get("instrumental") and params.get("vocal_check"):
            out["check"] = self.fixed["check"]
        out["save"] = self.fixed["save"]
        return out

    def total(self, params: dict, kind: str = "song") -> float | None:
        stages = self.stages(params, kind)
        return round(sum(stages.values()), 1) if stages else None

    def remaining(self, job, now: float | None = None) -> tuple[float, bool] | None:
        """(seconds left, upper bound?) for a running job. Songs with lyrics stop when the lyrics
        run out, so until their tokens are written the cap gives only an upper bound."""
        if job.state != "running" or job.kind == "transcribe":
            return None
        now = now or time.time()
        params = job.params
        vocal = job.kind == "song" and not params.get("instrumental")
        key = stage_key(job.stage)
        if key == "load" and job.previous == "tokens":
            key = "synth"  # not the job's start: the weights swap to the synthesis half (counted in its estimate)
        written = key in ("synth", "decode", "check", "save") and job.audio_seconds > 0
        expected = self.stages(params, job.kind, seconds=job.audio_seconds if vocal and written else None)
        if key is None:
            return max(sum(expected.values()) - (now - job.started), 1.0), vocal
        in_stage = now - job.stage_started
        model = max(expected.get(key, 0.0) - in_stage, 0.5)
        if key == "tokens":
            target = float(params.get("max_seconds") or 60) * FRAME_RATE
            done = job.token_base + job.stage_completed
            rate = job.stage_completed / in_stage if in_stage > 3 and job.stage_completed > 50 else None
            left = max(target - done, 0.0)
            current = left / rate if rate else expected.get("tokens", 0.0) * left / max(target, 1.0)
        elif key in ("synth", "decode") and job.stage_total and job.stage_completed and job.stage == STAGE_LABELS[key]:
            # The first steps carry the stage's setup (the synthesis prefill), so the live rate overshoots
            # early on: lean on the model at first and on the measured rate as the stage progresses.
            done = job.stage_completed / job.stage_total
            live = in_stage * (1 - done) / done
            current = model + (live - model) * min(1.0, done / 0.5)
        else:
            current = model
        later = sum(expected.get(k, 0.0) for k in ORDER[ORDER.index(key) + 1:])
        return round(current + later, 1), vocal and key in ("load", "plan", "tokens")
