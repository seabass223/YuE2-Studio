"""The job queue (takes, cancel, priority, failures) and time-left estimates, without a GPU: the
runners are replaced by fakes. Run from the repo root: .venv/Scripts/python -m unittest discover tests"""
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import engine  # noqa: E402
import eta  # noqa: E402

STYLE = {"style": "Lofi piano, warm", "instrumental": True, "max_seconds": 30, "timeline": None}


def wait_for(condition, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


class Queue(unittest.TestCase):
    def setUp(self):
        self.outputs = Path(tempfile.mkdtemp(prefix="yue2-queue-"))
        self.addCleanup(shutil.rmtree, self.outputs, ignore_errors=True)
        patcher = mock.patch.object(engine, "OUTPUTS", self.outputs)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.engine = engine.Engine()
        self.ran = []
        self.release = threading.Event()  # fake jobs run until this is set (or they're cancelled)
        for kind in ("_run", "_finalize", "_transcribe"):
            setattr(self.engine, kind, self._fake(kind))
        threading.Thread(target=self.engine._work, daemon=True).start()

    def _fake(self, kind):
        def run(job):
            self.ran.append((kind, job.id))
            while not self.release.is_set() and not job.cancel:
                time.sleep(0.005)
            job.state = "cancelled" if job.cancel else "done"
        return run

    def ready(self):
        self.engine._set_status("ready")

    def test_takes_count_a_locked_seed_up_and_draw_new_random_ones(self):
        locked = self.engine.enqueue({**STYLE, "seed": 5}, takes=3)
        self.assertEqual([j.params["seed"] for j in locked], [5, 6, 7])
        random_seeds = {j.params["seed"] for j in self.engine.enqueue(STYLE, takes=4)}
        self.assertEqual(len(random_seeds), 4)
        with self.assertRaises(ValueError):
            self.engine.enqueue(STYLE, takes=9)
        with self.assertRaises(ValueError):
            self.engine.enqueue({**STYLE, "style": ""})

    def test_runs_in_order_one_at_a_time(self):
        a, b = self.engine.enqueue(STYLE, takes=2)
        time.sleep(0.05)
        self.assertEqual(self.ran, [])  # songs wait for the model
        self.ready()
        self.assertTrue(wait_for(lambda: self.ran == [("_run", a.id)]))
        self.assertEqual(self.engine.position(b), 1)
        self.assertTrue(self.engine.active())
        self.release.set()
        self.assertTrue(wait_for(lambda: len(self.engine.finished) == 2))
        self.assertEqual([j.id for j in self.engine.finished], [a.id, b.id])
        self.assertFalse(self.engine.active())

    def test_cancel_running_and_queued(self):
        self.ready()
        a, b, c = self.engine.enqueue(STYLE, takes=3)
        self.assertTrue(wait_for(lambda: self.engine.busy()))
        self.assertTrue(self.engine.cancel(b.id))  # off the queue, never runs
        self.assertEqual(b.state, "cancelled")
        self.assertTrue(self.engine.cancel())  # the running one
        self.assertTrue(wait_for(lambda: self.ran[-1:] == [("_run", c.id)]))
        self.assertEqual(a.state, "cancelled")
        self.assertEqual(self.engine.clear_queue(), 0)
        self.assertFalse(self.engine.cancel("nope"))
        self.release.set()
        self.assertTrue(wait_for(lambda: c.state == "done"))
        self.assertNotIn(("_run", b.id), self.ran)

    def test_an_import_runs_next_and_doesnt_wait_for_the_model(self):
        upload = self.outputs / "imports" / "x"
        upload.mkdir(parents=True)
        (upload / "a.wav").write_bytes(b"x")
        songs = self.engine.enqueue(STYLE, takes=2)
        imported = self.engine.start_transcription(upload / "a.wav", "a.wav")
        self.assertIs(self.engine.queue[0], imported)
        self.assertTrue(wait_for(lambda: self.ran == [("_transcribe", imported.id)]))  # model still loading
        with self.assertRaises(RuntimeError):
            self.engine.start_transcription(upload / "a.wav", "a.wav")
        self.release.set()
        self.ready()
        self.assertTrue(wait_for(lambda: len(self.ran) == 3))
        self.assertEqual([r[1] for r in self.ran[1:]], [j.id for j in songs])

    def test_a_cancelled_queued_import_deletes_its_upload(self):
        self.ready()
        self.engine.enqueue(STYLE)
        self.assertTrue(wait_for(lambda: self.engine.busy()))
        upload = self.outputs / "imports" / "y"
        upload.mkdir(parents=True)
        (upload / "b.wav").write_bytes(b"x")
        imported = self.engine.start_transcription(upload / "b.wav", "b.wav")
        self.engine.cancel(imported.id)
        self.assertFalse(upload.exists())

    def test_songs_fail_when_the_model_cant_load(self):
        job = self.engine.enqueue(STYLE)[0]
        self.engine._set_status("error", "CUDA is not available to PyTorch")
        self.assertTrue(wait_for(lambda: job.state == "error"))
        self.assertIn("CUDA", job.error)
        with self.assertRaises(RuntimeError):
            self.engine.enqueue(STYLE)

    def test_snapshot(self):
        self.ready()
        self.engine.enqueue(STYLE, takes=2)
        self.assertTrue(wait_for(lambda: self.engine.busy()))
        snap = self.engine.snapshot()
        self.assertEqual(snap["job"]["state"], "running")
        self.assertEqual(len(snap["queue"]), 1)
        self.assertEqual(snap["queue"][0]["label"], "Lofi piano")
        self.assertGreater(snap["queue"][0]["estimate"], 0)
        self.release.set()
        self.assertTrue(wait_for(lambda: len(self.engine.snapshot()["recent"]) == 2))

    def test_another_take_goes_to_the_songs_folder(self):
        directory = self.outputs / "Beats" / "song"
        directory.mkdir(parents=True)
        engine.library.write_json(directory / "meta.json", {"id": "song", "created": "2026-12-01", "duration": 30.0,
                                                           "params": engine.normalize_params({**STYLE, "seed": 5})})
        job = self.engine.another_take("song")
        self.assertEqual(job.folder, "Beats")
        self.assertNotEqual(job.params["seed"], 5)

    def test_a_folder_asked_for_by_name_is_found_when_the_song_is_saved(self):
        self.engine.library.create_folder("Christmas Defender")
        job = self.engine.enqueue(STYLE, folder_name="christmas-defender-bot")[0]
        self.assertEqual(self.engine._song_folder(job), "Christmas Defender")
        self.engine.library.rename_folder("Christmas Defender", "Games/Christmas Defender")  # while it waited
        self.assertEqual(self.engine._song_folder(job), "Games/Christmas Defender")
        new = self.engine.enqueue(STYLE, folder_name="Space Shooter")[0]
        self.assertEqual(self.engine._song_folder(new), "Space Shooter")  # made when the song is saved
        self.assertEqual(self.engine._song_folder(self.engine.enqueue(STYLE, folder="Exact")[0]), "Exact")

    def test_finalize_needs_a_draft(self):
        directory = self.outputs / "song"
        directory.mkdir()
        meta = {"id": "song", "created": "2026-12-01", "duration": 30.0, "name": "X",
                "params": {**engine.normalize_params({**STYLE, "draft": True, "ode_steps": 40}), "max_seconds": 30}}
        engine.library.write_json(directory / "meta.json", meta)
        job = self.engine.finalize("song")
        self.assertEqual((job.kind, job.target, job.params["ode_steps"]), ("finalize", "song", 40))
        with self.assertRaises(RuntimeError):
            self.engine.finalize("song")
        with self.assertRaises(RuntimeError):
            self.engine.delete(["song"])
        meta["params"]["draft"] = False
        engine.library.write_json(directory / "meta.json", meta)
        with self.assertRaises(ValueError):
            self.engine.finalize("song")


class Drafts(unittest.TestCase):
    def test_draft_steps_and_resubmitting_a_draft(self):
        p = engine.normalize_params({**STYLE, "draft": True, "ode_steps": 48})
        self.assertEqual((p["ode_steps"], p["final_steps"], p["draft"]), (engine.DRAFT_STEPS, 48, True))
        again = engine.normalize_params(p)  # another take of a draft keeps its full-quality steps
        self.assertEqual((again["ode_steps"], again["final_steps"]), (engine.DRAFT_STEPS, 48))
        full = engine.normalize_params({**STYLE, "ode_steps": 48})
        self.assertEqual((full["ode_steps"], full["draft"]), (48, False))
        self.assertNotIn("final_steps", full)


class Estimates(unittest.TestCase):
    def setUp(self):
        self.estimator = eta.Estimator()

    def test_stages(self):
        song = {"instrumental": True, "vocal_check": True, "max_seconds": 60, "ode_steps": 32, "cot": "full"}
        stages = self.estimator.stages(song)
        self.assertEqual(list(stages), ["load", "plan", "tokens", "synth", "decode", "check", "save"])
        self.assertAlmostEqual(stages["tokens"], 60 * 25 / self.estimator.tps, places=3)
        draft = self.estimator.stages({**song, "ode_steps": 12})
        self.assertLess(draft["synth"], stages["synth"] * 0.6)
        self.assertNotIn("plan", self.estimator.stages({**song, "abc": "X:1"}))
        final = self.estimator.stages({"max_seconds": 60, "duration": 30}, kind="finalize")
        self.assertEqual(list(final), ["load", "synth", "decode", "save"])
        self.assertIsNone(self.estimator.total({}, kind="transcribe"))

    def test_remaining_uses_live_progress(self):
        job = engine.Job(id="x", params={"instrumental": True, "max_seconds": 60, "ode_steps": 32, "cot": "full"})
        job.state, job.started = "running", time.time() - 20
        job.stage, job.stage_started = "Generating song", time.time() - 10
        job.completed = 500  # 50 tokens/s
        left, upper = self.estimator.remaining(job)
        expected = (1500 - 500) / 50 + sum(v for k, v in self.estimator.stages(job.params).items()
                                           if k in ("synth", "decode", "save"))
        self.assertAlmostEqual(left, expected, delta=0.5)
        self.assertFalse(upper)
        job.params["instrumental"] = False  # lyrics may end before the cap
        self.assertTrue(self.estimator.remaining(job)[1])
        job.stage, job.total, job.completed = "Synthesizing audio", 32, 8
        job.stage_started = time.time() - 4
        left, upper = self.estimator.remaining(job)
        self.assertGreater(left, 12)  # 24 steps at 0.5 s, plus decode and save
        self.assertFalse(upper)

    def test_the_second_model_load_belongs_to_synthesis(self):
        """Loading model runs at the start and again before synthesis (the weight swap); the second
        must not count as the job starting over."""
        job = engine.Job(id="x", params={"instrumental": True, "max_seconds": 60, "ode_steps": 32, "cot": "full"})
        job.state, job.started = "running", time.time() - 30
        job.enter("Loading model")
        start_left, _ = self.estimator.remaining(job)
        job.enter("Generating song")
        job.enter("Loading model")
        self.assertEqual(job.previous, "tokens")
        swap_left, _ = self.estimator.remaining(job)
        stages = self.estimator.stages(job.params)
        self.assertAlmostEqual(swap_left, stages["synth"] + stages["decode"] + stages["save"], delta=0.6)
        self.assertLess(swap_left, start_left)
        job.enter("Synthesizing audio")
        self.assertIn("synth", job.stage_seconds)  # the swap was recorded as synthesis

    def test_fit_from_history(self):
        import json
        root = Path(tempfile.mkdtemp(prefix="yue2-eta-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for i, seconds in enumerate([20, 40, 60, 80, 100, 120, 150]):
            directory = root / f"{i:02d}"
            directory.mkdir()
            meta = {"duration": seconds, "params": {"ode_steps": 32}, "stage_seconds": {"load": 2.0, "save": 1.0}}
            timing = {"semantic": {"output_tps": 50.0, "cfg_branches": 1}, "nar_seconds": 5 + 0.3 * seconds,
                      "vae_seconds": 1 + 0.05 * seconds}
            (directory / "meta.json").write_text(json.dumps(meta))
            (directory / "result.json").write_text(json.dumps({"timing": timing}))
        fitted = eta.Estimator.from_history(sorted(root.iterdir()))
        self.assertEqual(fitted.tps, 50.0)
        a, b, c = fitted.synth
        self.assertAlmostEqual(a + b * 90 + c * 90 ** 2, 5 + 0.3 * 90, delta=0.5)
        self.assertAlmostEqual(fitted.decode[1], 0.05, places=3)
        self.assertEqual(fitted.fixed["load"], 2.0)


if __name__ == "__main__":
    unittest.main()
