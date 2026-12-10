"""Song library: names, folders, stars, tags, waveforms, export. Run from the repo root:
.venv/Scripts/python -m unittest discover tests"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import library  # noqa: E402

RATE = 48000


def tone(seconds=2.0, level=0.5):
    t = np.arange(int(seconds * RATE)) / RATE
    left = level * np.sin(2 * np.pi * 220 * t) * np.linspace(0, 1, len(t))
    right = level * np.sin(2 * np.pi * 330 * t)
    return np.stack([left, right], axis=1).astype(np.float32)


class LibraryCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="yue2-library-"))
        self.lib = library.Library(self.root)
        self.recycled = []
        patcher = mock.patch.object(library, "recycle", side_effect=self._recycle)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _recycle(self, path):
        self.recycled.append(Path(path).name)
        shutil.rmtree(path)

    def song(self, track_id, style="Lofi piano, warm", created="2026-12-01T10:00:00+00:00", folder="", **fields):
        directory = self.root / folder / track_id if folder else self.root / track_id
        directory.mkdir(parents=True)
        sf.write(directory / "audio.flac", tone(), RATE, subtype="PCM_24")
        meta = {"id": track_id, "created": created, "duration": 2.0, "params": {"style": style, "seed": 1}, **fields}
        (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return directory

    def where(self):
        return {i["id"]: i["folder"] for i in self.lib.items()}


class Names(unittest.TestCase):
    def test_default_name_reads_the_first_phrase(self):
        self.assertEqual(library.default_name("Indie rock, driving drums, jangly guitars"), "Indie rock")
        self.assertEqual(library.default_name("lofi, piano, chill"), "Lofi piano")
        self.assertEqual(library.default_name("cinematic orchestral flute theme with soaring strings"),
                         "Cinematic orchestral flute theme with")
        self.assertEqual(library.default_name("  "), "Untitled")

    def test_numbered_counts_past_the_highest(self):
        self.assertEqual(library.numbered("Lofi", set()), "Lofi")
        self.assertEqual(library.numbered("Lofi", {"Lofi"}), "Lofi 2")
        self.assertEqual(library.numbered("Lofi", {"Lofi", "Lofi 3", "Other"}), "Lofi 4")
        self.assertEqual(library.numbered("Lofi", {"lofi 2"}), "Lofi 3")

    def test_cleaning(self):
        self.assertEqual(library.clean_folder(" Game OST //  Boss\\ fights/../"), "Game OST/Boss/fights")
        self.assertEqual(library.clean_folder('Boss: "final"?/.hidden/con/trailing. '), "Boss_ _final__/hidden/con_/trailing")
        self.assertEqual(library.clean_tags("calm, Calm , dark,,"), ["calm", "dark"])
        with self.assertRaises(library.LibraryError):
            library.clean_name("   ")
        self.assertEqual(library.safe_filename('Boss: "final" fight?'), "Boss_ _final_ fight_")


class Items(LibraryCase):
    def test_songs_and_folders_on_disk(self):
        self.song("a", created="2026-12-01T10:00:00+00:00")
        self.song("b", style="Dark synthwave", created="2026-12-02T10:00:00+00:00", starred=True, folder="Synth/Night")
        (self.root / "Empty").mkdir()
        (self.root / ".saving-c").mkdir()  # being written: not a folder, not a song
        items = self.lib.items()
        self.assertEqual([i["id"] for i in items], ["b", "a"])  # newest first
        self.assertEqual((items[0]["name"], items[0]["folder"], items[0]["starred"]), ("Dark synthwave", "Synth/Night", True))
        self.assertEqual((items[1]["folder"], items[1]["tags"], items[1]["peaks"]), ("", [], None))
        self.assertEqual(self.lib.folders(), ["Empty", "Synth", "Synth/Night"])
        self.assertEqual(self.lib.track_dir("b"), self.root / "Synth" / "Night" / "b")
        with self.assertRaises(FileNotFoundError):
            self.lib.track_dir("../a")
        with self.assertRaises(FileNotFoundError):
            self.lib.track_dir(".saving-c")

    def test_a_song_copied_in_explorer_counts_once(self):
        self.song("a")
        shutil.copytree(self.root / "a", self.root / "Copies" / "a")
        self.assertEqual([i["id"] for i in self.lib.items()], ["a"])

    def test_moving_moves_the_folder_on_disk_and_keeps_the_id(self):
        self.song("a")
        version = self.lib.version
        item = self.lib.update(["a"], {"name": "  My   song ", "folder": "Game/Boss", "starred": 1, "tags": "dark, epic"})[0]
        self.assertEqual((item["id"], item["name"], item["folder"], item["starred"], item["tags"]),
                         ("a", "My song", "Game/Boss", True, ["dark", "epic"]))
        self.assertFalse((self.root / "a").exists())
        self.assertTrue((self.root / "Game" / "Boss" / "a" / "audio.flac").is_file())
        meta = json.loads((self.root / "Game" / "Boss" / "a" / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["params"]["style"], "Lofi piano, warm")  # the record is kept
        self.assertNotIn("folder", meta)  # where it is on disk says it
        self.assertGreater(self.lib.version, version)
        self.lib.update(["a"], {"folder": ""})
        self.assertEqual(self.where(), {"a": ""})
        self.assertEqual(self.lib.folders(), ["Game", "Game/Boss"])  # folders stay until deleted
        with self.assertRaises(library.LibraryError):
            self.lib.update(["a"], {"name": ""})
        with self.assertRaises(FileNotFoundError):
            self.lib.update(["nope"], {"starred": True})

    def test_a_folder_never_goes_through_a_song(self):
        self.song("a")
        self.song("b")
        with self.assertRaises(library.LibraryError):
            self.lib.update(["b"], {"folder": "a/inside"})
        with self.assertRaises(library.LibraryError):
            self.lib.create_folder("a/sub")
        with self.assertRaises(library.LibraryError):
            self.lib.create_folder("20261209-194733-879c60")  # named like a song
        self.assertTrue((self.root / "b" / "meta.json").is_file())

    def test_a_song_in_use_doesnt_move(self):
        self.song("a")
        with open(self.root / "a" / "audio.flac", "rb"), mock.patch.object(library, "MOVE_ATTEMPTS", 2):
            with self.assertRaises(PermissionError) as caught:
                self.lib.update(["a"], {"folder": "Elsewhere"})
        self.assertIn("in use", str(caught.exception))
        self.assertEqual(self.where(), {"a": ""})
        self.lib.update(["a"], {"folder": "Elsewhere"})  # once it's closed
        self.assertEqual(self.where(), {"a": "Elsewhere"})

    def test_rename_folder_moves_songs_and_subfolders(self):
        self.song("a", folder="Game/Boss")
        self.song("b", folder="Gamey")
        self.lib.create_folder("Game/Empty")
        self.lib.rename_folder("Game", "OST")
        self.assertEqual(self.where(), {"a": "OST/Boss", "b": "Gamey"})
        self.assertEqual(self.lib.folders(), ["Gamey", "OST", "OST/Boss", "OST/Empty"])
        self.assertEqual(self.lib.track_dir("a"), self.root / "OST" / "Boss" / "a")
        self.lib.rename_folder("OST", "ost")  # a change of case
        self.assertEqual(self.where()["a"], "ost/Boss")
        self.lib.rename_folder("ost/Boss", "Gamey/Boss")  # moved into another folder
        self.assertEqual(self.where()["a"], "Gamey/Boss")
        with self.assertRaises(library.LibraryError):
            self.lib.rename_folder("ost", "Gamey")
        with self.assertRaises(library.LibraryError):
            self.lib.rename_folder("Gamey", "Gamey/inner")
        with self.assertRaises(library.LibraryError):
            self.lib.rename_folder("Nope", "Other")

    def test_delete_folder_keeps_or_recycles_songs(self):
        self.song("a", folder="Game/Boss")
        self.song("b", folder="Game")
        result = self.lib.delete_folder("Game/Boss", songs="keep")
        self.assertEqual(result["moved"], ["a"])
        self.assertEqual(self.where(), {"a": "Game", "b": "Game"})
        self.assertEqual(self.recycled, ["Boss"])
        self.lib.delete_folder("Game", songs="recycle")
        self.assertEqual(self.recycled, ["Boss", "Game"])  # the songs went with it
        self.assertEqual(self.lib.items(), [])
        self.assertEqual(self.lib.folders(), [])

    def test_delete_goes_to_the_recycle_bin(self):
        self.song("a", folder="X")
        self.song("b")
        self.assertEqual(self.lib.delete(["a"]), ["a"])
        self.assertEqual(self.recycled, ["a"])
        self.assertEqual([i["id"] for i in self.lib.items()], ["b"])
        self.assertEqual(self.lib.folders(), ["X"])

    def test_new_songs_appear_only_when_complete(self):
        written, final = self.lib.new_song("song1", "Beats")
        self.assertEqual((written.name, final), (".saving-song1", self.root / "Beats" / "song1"))
        written.mkdir()
        (written / "meta.json").write_text(json.dumps({"id": "song1", "created": "x", "params": {"style": "s"}}))
        self.assertEqual(self.lib.items(), [])
        self.lib.finish_song(written, final)
        self.assertEqual(self.where(), {"song1": "Beats"})
        self.song("blocker")
        self.assertEqual(self.lib.new_song("song2", "blocker/inside")[1], self.root / "song2")  # never lost: the library itself

    def test_start_tidies_and_names_in_order(self):
        self.song("old", created="2026-11-01T10:00:00+00:00")
        self.song("new", created="2026-12-01T10:00:00+00:00", folder="F")
        self.song("named", created="2026-10-01T10:00:00+00:00", name="Lofi piano")
        self.song("draft", superseded_by="final")
        stale = self.root / ".saving-crashed"
        stale.mkdir()
        os.utime(stale, (time.time() - 3600, time.time() - 3600))
        (self.root / ".saving-busy").mkdir()  # might be saving right now
        self.lib.backfill()
        self.assertEqual({i["id"]: i["name"] for i in self.lib.items()},
                         {"named": "Lofi piano", "old": "Lofi piano 2", "new": "Lofi piano 3"})
        self.assertEqual(sorted(self.recycled), [".saving-crashed", "draft"])
        self.assertTrue((self.root / ".saving-busy").exists())
        item = self.lib.item("new")
        self.assertEqual(len(item["peaks"]), library.PEAK_COUNT)
        self.assertTrue((self.root / "F" / "new" / "waveform.f32").is_file())
        self.assertAlmostEqual(item["peak_db"], -6.0, delta=0.2)
        self.assertIsNotNone(item["lufs"])

    def test_start_makes_the_first_librarys_folders_real(self):
        # The first library kept a song's folder in its meta.json, and the folder list in library.json.
        for track_id, folder in (("a", "Game/Boss"), ("b", "")):
            meta = json.loads((self.song(track_id) / "meta.json").read_text())
            (self.root / track_id / "meta.json").write_text(json.dumps({**meta, "folder": folder}))
        (self.root / "library.json").write_text(json.dumps({"folders": ["Game/Boss", "Ideas/Later"]}))
        self.lib.backfill()
        self.assertEqual(self.where(), {"a": "Game/Boss", "b": ""})
        self.assertEqual(self.lib.folders(), ["Game", "Game/Boss", "Ideas", "Ideas/Later"])
        self.assertFalse((self.root / "library.json").exists())
        self.assertNotIn("folder", json.loads((self.root / "Game" / "Boss" / "a" / "meta.json").read_text()))
        self.assertNotIn("folder", json.loads((self.root / "b" / "meta.json").read_text()))

    def test_song_fields_number_takes(self):
        self.song("a", name="Lofi piano")
        self.assertEqual(self.lib.song_fields("Lofi piano, warm"), {"name": "Lofi piano 2", "starred": False, "tags": []})


class FindingFolders(LibraryCase):
    def test_names_match_whatever_their_style(self):
        fits = lambda a, b: library.name_similarity(a, b) >= library.MATCH  # noqa: E731
        for asked in ("christmas-defender-bot", "ChristmasDefender", "christmas_defender", "Christmas Defender",
                      "Chrismas Defender", "christmas defender game"):
            self.assertTrue(fits(asked, "Christmas Defender"), asked)
        self.assertEqual(library.name_words("XMLParser2Go-now"), ["xml", "parser2", "go", "now"])
        self.assertTrue(fits("Survival Skills", "Survival Skills"))
        self.assertTrue(fits("YuE2-Studio", "YuE2 Studio"))
        for asked, folder in (("Christmas Defender 2", "Christmas Defender"), ("christmas", "Christmas Defender"),
                              ("Game", "Game OST"), ("Survival", "Revival"), ("OST", "OSTs"),
                              ("wilderness-training", "Survival Skills")):
            self.assertFalse(fits(asked, folder), (asked, folder))
        self.assertEqual(library.project_folder_name("christmas-defender-bot"), "Christmas Defender Bot")
        self.assertEqual(library.project_folder_name("Survival Skills"), "Survival Skills")

    def test_find_folder(self):
        self.lib.create_folder("Games/Christmas Defender/Boss Music")
        self.lib.create_folder("Christmas Defender 2")
        self.lib.create_folder("Survival Skills")
        find = self.lib.find_folder
        self.assertEqual(find("christmas-defender-bot"), ("Games/Christmas Defender", True))
        self.assertEqual(find("Christmas Defender 2"), ("Christmas Defender 2", True))
        self.assertEqual(find("christmas defender/boss-music"), ("Games/Christmas Defender/Boss Music", True))
        self.assertEqual(find("christmas defender/Menu Themes"), ("Games/Christmas Defender/Menu Themes", False))
        self.assertEqual(find("Space Shooter"), ("Space Shooter", False))
        self.assertEqual(find("  "), ("", True))

    def test_the_shallowest_of_equal_fits_wins(self):
        self.lib.create_folder("Archive/Survival Skills")
        self.lib.create_folder("Survival Skills")
        self.assertEqual(self.lib.find_folder("survival-skills"), ("Survival Skills", True))


class Waveform(unittest.TestCase):
    def test_columns_match_a_direct_measurement(self):
        audio = tone(seconds=3.0)
        cols = library.wave_columns(audio, RATE)
        self.assertEqual(cols.shape, (6, library.WAVE_COLUMNS))
        decimated = audio[: len(audio) // 4 * 4].reshape(-1, 4, 2).mean(axis=1)
        top, bottom = decimated[:, 0], decimated[:, 1]
        n = len(top)
        x = 1234
        a, b = x * n // library.WAVE_COLUMNS, (x + 1) * n // library.WAVE_COLUMNS
        self.assertAlmostEqual(cols[0, x], max(0.0, top[a:b].max()), places=5)
        self.assertAlmostEqual(cols[1, x], max(0.0, -bottom[a:b].min()), places=5)
        level = np.sqrt(((top[a:b] ** 2).sum() + (bottom[a:b] ** 2).sum()) / (2 * (b - a)))
        self.assertAlmostEqual(cols[4, x], level, places=5)
        self.assertAlmostEqual(cols[2, x], np.abs(top[a:a + 5]).max(), places=5)

    def test_short_audio(self):
        cols = library.wave_columns(tone(seconds=0.1), RATE)
        self.assertEqual(cols.shape, (6, library.WAVE_COLUMNS))
        self.assertTrue(np.isfinite(cols).all())


class Export(LibraryCase):
    def test_formats(self):
        directory = self.song("a")
        for fmt, bits, rate, bitrate in (("mp3", 24, None, 192), ("flac", 16, 44100, 320), ("wav", 32, None, 320)):
            out = self.root / f"out.{fmt}"
            notes = library.export_audio(directory, out, fmt=fmt, bits=bits, rate=rate, bitrate=bitrate)
            self.assertEqual(notes, [])
            info = sf.info(out)
            self.assertEqual(info.samplerate, rate or RATE)
            self.assertAlmostEqual(info.duration, 2.0, delta=0.1)

    def test_normalize(self):
        directory = self.song("a")
        out = self.root / "peak.wav"
        library.export_audio(directory, out, fmt="wav", bits=32, normalize="peak:-1")
        audio, _ = sf.read(out)
        self.assertAlmostEqual(20 * np.log10(np.abs(audio).max()), -1.0, places=2)
        out = self.root / "loud.wav"
        notes = library.export_audio(directory, out, fmt="wav", bits=32, normalize="lufs:-30")
        audio, _ = sf.read(out, dtype="float32")
        self.assertEqual(notes, [])
        self.assertAlmostEqual(library.loudness(audio, RATE)["lufs"], -30.0, delta=0.2)
        notes = library.export_audio(directory, out, fmt="wav", bits=32, normalize="lufs:-1")  # would clip
        self.assertEqual(len(notes), 1)
        audio, _ = sf.read(out)
        self.assertLessEqual(np.abs(audio).max(), 10 ** (-1 / 20) + 1e-4)

    def test_refuses_what_it_doesnt_offer(self):
        for fmt, bits, rate, bitrate, normalize in (("ogg", 24, None, 320, None), ("flac", 32, None, 320, None),
                                                    ("mp3", 24, None, 100, None), ("wav", 24, 22050, 320, None),
                                                    ("wav", 24, None, 320, "lufs:+3")):
            with self.assertRaises(library.LibraryError):
                library.check_export(fmt, bits, rate, bitrate, normalize)


if __name__ == "__main__":
    unittest.main()
