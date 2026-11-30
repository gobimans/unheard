"""Unit tests for unheard/scripts/listenbrainz.py. Standard library only, no network.

Run from the repository root:  python3 -m unittest discover -s tests -v
"""
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from email.message import Message
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("listenbrainz",
                                               os.path.join(ROOT, "unheard", "scripts", "listenbrainz.py"))
lb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lb)


def ts(y, m, d=1, h=0):
    return int(dt.datetime(y, m, d, h, tzinfo=dt.timezone.utc).timestamp())


def dump(obj, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def listen(t, artist, track, mbids=None, credit=None, album="Album"):
    md = {"artist_name": artist, "track_name": track, "release_name": album}
    if mbids is not None:
        md["mbid_mapping"] = {"artist_mbids": mbids,
                              "artists": [{"artist_credit_name": credit or artist, "artist_mbid": mbids[0]}]}
    return {"listened_at": t, "track_metadata": md}


# ---------------------------------------------------------------------------- names and dates

class Names(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(lb.norm("Björk"), "bjork")
        self.assertEqual(lb.norm("Nujabes feat. Shing02"), "nujabes")
        self.assertEqual(lb.norm("Simon & Garfunkel"), "simon")
        self.assertEqual(lb.norm("The xx"), "xx")
        self.assertEqual(lb.norm("Theatre of Tragedy"), "theatre of tragedy")

    def test_key_joins_punctuation_and_spacing_variants(self):
        self.assertEqual(lb.key("Guns N' Roses"), lb.key("Guns N Roses"))
        self.assertEqual(lb.key("AK-47"), lb.key("AK47"))
        self.assertEqual(lb.key("Sigur Rós"), lb.key("sigur ros"))
        self.assertNotEqual(lb.key("Air"), lb.key("Airiel"))

    def test_none_safe(self):
        self.assertEqual(lb.norm(None), "")


class Dates(unittest.TestCase):
    def test_month_label_and_index(self):
        self.assertEqual(lb.month_label(ts(2019, 3, 31, 23)), "2019-03")
        self.assertEqual(lb.label_idx("2008-01") - lb.label_idx("2007-12"), 1)

    def test_percentile_pair(self):
        self.assertEqual(lb.percentile_pair(list(range(1, 101)), 0.1, 0.9), (11, 90))
        self.assertEqual(lb.percentile_pair([5], 0.1, 0.9), (5, 5))

    def test_cosine(self):
        self.assertAlmostEqual(lb.cosine({"a": 1}, {"a": 2}), 1.0)
        self.assertEqual(lb.cosine({"a": 1}, {"b": 1}), 0.0)


# ---------------------------------------------------------------------------- history

class ParseListen(unittest.TestCase):
    def test_mapped(self):
        p = lb.parse_listen(listen(100, "Bonobo", "Kerala", ["m1"]))
        self.assertEqual(p, (100, "Bonobo", "Kerala", "Album", ["m1"], "Bonobo"))

    def test_joined_spotify_credit_uses_first_artist(self):
        item = listen(7, "DJ Shadow, Gift Of Gab", "Rocket Fuel")
        item["track_metadata"]["additional_info"] = {"artist_names": ["DJ Shadow", "Gift Of Gab"]}
        self.assertEqual(lb.parse_listen(item)[1], "DJ Shadow")

    def test_unmapped(self):
        self.assertEqual(lb.parse_listen(listen(5, "X", "Y"))[4], [])

    def test_incomplete_skipped(self):
        self.assertIsNone(lb.parse_listen({"listened_at": 1, "track_metadata": {"artist_name": "X"}}))
        self.assertIsNone(lb.parse_listen({"track_metadata": {"artist_name": "X", "track_name": "Y"}}))


class _Ctx:
    def __init__(self, d):
        self.store, self.user, self.token, self.failed = d, "u", "t", 0

    def path(self, name):
        return os.path.join(self.store, name)


class HistoryBuild(unittest.TestCase):
    def test_accumulate_and_save(self):
        with tempfile.TemporaryDirectory() as d:
            h = lb.History(_Ctx(d))
            for item in (listen(ts(2015, 3, 2), "Air", "Playground Love", ["a1"]),
                         listen(ts(2015, 3, 9), "Air", "Playground Love", ["a1"]),
                         listen(ts(2015, 4, 1), "Air", "Kelly", ["a1"]),
                         listen(ts(2016, 1, 1), "Nujabes", "Aruarian Dance"),
                         listen(ts(2016, 1, 2), "DJ Shadow", "Six Days", ["s1", "g1"], "DJ Shadow")):
                h.add(lb.parse_listen(item))
            h.save(ts(2016, 1, 2), keep_csv=True)
            months = read(os.path.join(d, "monthly.json"))
            self.assertEqual(months["2015-03"], {"Air": 2})
            arts = read(os.path.join(d, "artists.json"))
            self.assertEqual(arts["Air"], {"mbid": "a1", "plays": 3})
            self.assertIsNone(arts["Nujabes"]["mbid"])
            self.assertEqual(arts["DJ Shadow"]["mbid"], "s1")         # credit name matches: first MBID
            self.assertEqual(set(read(os.path.join(d, "known_mbids.json"))), {"a1", "s1", "g1"})
            top = read(os.path.join(d, "top_tracks.json"))
            self.assertEqual(top["Air"][0], ["Playground Love", 2])
            meta = read(os.path.join(d, "monthly.meta.json"))
            self.assertEqual(meta["last_ts"], ts(2016, 1, 2))
            with open(os.path.join(d, "history.csv")) as fh:
                self.assertEqual(len(fh.read().strip().splitlines()), 6)

    def test_multi_artist_credit_without_match_leaves_mbid_empty(self):
        with tempfile.TemporaryDirectory() as d:
            h = lb.History(_Ctx(d))
            h.add(lb.parse_listen(listen(1, "Shing02", "Luv(sic)", ["n1", "s2"], "Nujabes")))
            self.assertIsNone(h.artists["Shing02"]["mbid"])
            self.assertEqual(h.mbids, {"n1", "s2"})

    def test_incremental_merges_top_tracks(self):
        with tempfile.TemporaryDirectory() as d:
            h = lb.History(_Ctx(d))
            h.add(lb.parse_listen(listen(1, "Air", "Kelly", ["a1"])))
            h.save(1, keep_csv=False)
            h2 = lb.History(_Ctx(d))
            h2.add(lb.parse_listen(listen(2, "Air", "Kelly", ["a1"])))
            h2.add(lb.parse_listen(listen(3, "Air", "Highschool Lover", ["a1"])))
            h2.save(3, keep_csv=False)
            top = read(os.path.join(d, "top_tracks.json"))
            self.assertEqual(top["Air"], [["Kelly", 2], ["Highschool Lover", 1]])
            self.assertEqual(read(os.path.join(d, "artists.json"))["Air"]["plays"], 3)


class ExportZip(unittest.TestCase):
    def test_reads_jsonl_months_only(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("user.json", "{}")
            zf.writestr("listens/2015/3.jsonl", json.dumps(listen(1, "A", "B")) + "\n\n" +
                        json.dumps(listen(2, "C", "D")) + "\n")
            zf.writestr("feedback.jsonl", json.dumps({"x": 1}) + "\n")
        items = list(lb.read_export_zip(buf.getvalue()))
        self.assertEqual([i["track_metadata"]["artist_name"] for i in items], ["A", "C"])


# ---------------------------------------------------------------------------- known set

class KnownSet(unittest.TestCase):
    def test_name_and_mbid_matching(self):
        with tempfile.TemporaryDirectory() as d:
            dump(["m-known"], os.path.join(d, "known_mbids.json"))
            dump({"Guns N' Roses": {"mbid": "g1", "plays": 3}}, os.path.join(d, "artists.json"))
            dump(["Told Me Myself"], os.path.join(d, "liked_outside.json"))
            k = lb.Known(_Ctx(d), {"Guns N' Roses": 3})
            self.assertTrue(k.has("Guns N Roses"))                    # spelling variant
            self.assertTrue(k.has("Renamed Act", "m-known"))          # different name, same MBID
            self.assertTrue(k.has("Other", "g1"))
            self.assertTrue(k.has("told me myself"))                  # self-reported list
            self.assertFalse(k.has("Somebody New", "m-new"))
            self.assertIs(lb.check_one({"artist": "Somebody New", "track": "x"}, k, "m-new")["new"], True)
            self.assertIs(lb.check_one({"artist": "GUNS N ROSES"}, k)["new"], False)


class Forgotten(unittest.TestCase):
    TODAY = dt.date(2026, 10, 6)
    MONTHS = {
        "2015-03": {"Old Favourite": 40, "Still Playing": 30, "Light": 10},
        "2016-07": {"Old Favourite": 25, "Still Playing": 30},
        "2024-12": {"Old Favourite": 1},
        "2026-02": {"Still Playing": 5},
    }

    def test_pool(self):
        pool = lb.forgotten_pool(self.MONTHS, 50, 12, self.TODAY)
        self.assertEqual([r["artist"] for r in pool], ["Old Favourite"])
        self.assertEqual((pool[0]["total_plays"], pool[0]["last_played"], pool[0]["peak_year"]),
                         (66, "2024-12", "2015"))

    def test_threshold_and_window(self):
        self.assertEqual(lb.forgotten_pool(self.MONTHS, 67, 12, self.TODAY), [])
        self.assertEqual(lb.forgotten_pool(self.MONTHS, 50, 24, self.TODAY), [])


class RelatedTags(unittest.TestCase):
    def test_cooccurrence(self):
        class R:
            tags = {"1": {"trip hop", "downtempo"}, "2": {"trip hop", "downtempo", "electronic"},
                    "3": {"rock"}}

            def names(self, m):
                return self.tags.get(m, set())
        self.assertEqual(lb.related_tags(R(), ["1", "2", "3"], {"trip hop"}, 1), ["downtempo"])


# ---------------------------------------------------------------------------- network layer

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def ok(obj):
    return _Resp(json.dumps(obj).encode())


def http_error(code, body=b"", headers=None):
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError("https://api.listenbrainz.org/1/x", code, "err", msg, io.BytesIO(body))


class Http(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self._p = mock.patch.object(lb, "_sleep", self.sleeps.append)
        self._p.start()

    def tearDown(self):
        self._p.stop()

    def run_http(self, *responses):
        seq = list(responses)

        def fake(*a, **k):
            r = seq.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.object(lb.urllib.request, "urlopen", side_effect=fake) as m:
            try:
                return lb.http("https://api.listenbrainz.org/1/x", "tok"), m.call_count
            except Exception as exc:
                return exc, m.call_count

    def test_success(self):
        self.assertEqual(self.run_http(ok({"a": 1})), ({"a": 1}, 1))

    def test_4xx_raised_at_once_with_message(self):
        res, n = self.run_http(http_error(401, b'{"code": 401, "error": "Invalid authorization token."}'))
        self.assertIsInstance(res, lb.LBError)
        self.assertEqual((res.status, n, self.sleeps), (401, 1, []))
        self.assertIn("Invalid authorization", str(res))

    def test_429_honours_reset_header(self):
        res, n = self.run_http(http_error(429, b"", {"X-RateLimit-Reset-In": "7"}), ok({}))
        self.assertEqual((res, n, self.sleeps), ({}, 2, [7.0]))

    def test_429_wait_capped(self):
        self.run_http(http_error(429, b"", {"Retry-After": "3600"}), ok({}))
        self.assertEqual(self.sleeps, [lb.RETRY_AFTER_CAP])

    def test_5xx_retried_with_backoff(self):
        res, n = self.run_http(http_error(503), http_error(502), ok({"ok": 1}))
        self.assertEqual((res, n), ({"ok": 1}, 3))
        self.assertTrue(2 * 0.8 <= self.sleeps[0] <= 2 * 1.25)

    def test_gives_up_after_all_retries(self):
        res, n = self.run_http(*[http_error(500) for _ in range(4)])
        self.assertIsInstance(res, urllib.error.HTTPError)
        self.assertEqual((n, len(self.sleeps)), (4, 3))

    def test_network_error_retried(self):
        self.assertEqual(self.run_http(urllib.error.URLError("down"), ok({"f": 1})), ({"f": 1}, 2))

    def test_auth_header_and_body(self):
        seen = {}

        def fake(req, timeout):
            seen["auth"] = req.get_header("Authorization")
            seen["body"] = req.data
            return ok([])
        with mock.patch.object(lb.urllib.request, "urlopen", side_effect=fake):
            lb.http("https://api.listenbrainz.org/1/y", "tok", body={"k": 1})
        self.assertEqual(seen, {"auth": "Token tok", "body": b'{"k": 1}'})


class Similar(unittest.TestCase):
    def test_match_is_relative_and_self_excluded(self):
        ctx = mock.Mock()
        ctx.call.return_value = [{"artist_mbid": "a", "name": "A", "score": 50},
                                 {"artist_mbid": "b", "name": "B", "score": 100},
                                 {"artist_mbid": "self", "name": "Self", "score": 999}]
        with tempfile.TemporaryDirectory() as d:
            ctx.path = lambda n: os.path.join(d, n)
            r = lb.Remote(ctx).similar("self")
        self.assertEqual(r, [("a", "A", 0.5), ("b", "B", 1.0)])


if __name__ == "__main__":
    unittest.main()
