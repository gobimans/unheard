#!/usr/bin/env python3
"""ListenBrainz helpers for the unheard skill.

Deterministic, repetitive work lives here so it is not rewritten every session.
No user data is stored in this file. Credentials come from the environment:

    LISTENBRAINZ_TOKEN   the user's ListenBrainz user token (listenbrainz.org/settings)

or from credentials.json in --store (written by the setup command). The username is read from the
token, so it is never typed separately.

Every command takes --store DIR (default: current directory), the working copy of the persistent
store. Output is JSON on stdout, diagnostics on stderr.

    setup      check the token (read on stdin) and save credentials.json
    history    build or refresh monthly.json, artists.json and top_tracks.json from the listen history
    profile    build or refresh profile.json and tags_cache.json from the history files
    discover   Discovery mode: new artists. Path B by default; path A with --tags, --artist or --era
    loved      Loved mode: playlist candidates from artists the user already loves
    forgotten  Forgotten mode: heavy past plays, none in the silence window
    verify     read a JSON list of {"artist", "track"} on stdin and check each artist against the history
    recent     plays per artist since a timestamp (feedback loop)

Data sources, all free and keyless except where the user's own token is needed:
    api.listenbrainz.org        listens, history export (token), MBID lookup (token), tags, popularity,
                                artist top recordings
    labs.api.listenbrainz.org   similar artists

Exit codes: 0 ok, 1 usage or credential problem, 2 some requests failed after retries.
This script never touches Spotify.
"""
import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

API = "https://api.listenbrainz.org/1/"
LABS = "https://labs.api.listenbrainz.org/"
SIMILAR_ALGO = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
UA = "unheard-skill/1.0 (+https://github.com/gobimans/unheard)"
THREADS = 4
RETRY_WAITS = (2, 5, 15)           # seconds; three retries, each with +-20% jitter
RETRY_AFTER_CAP = 60               # longest wait honoured from a rate-limit header, seconds
TRANSIENT_HTTP = {429, 500, 502, 503, 504}
EXPORT_POLL = 10                   # seconds between export status checks
EXPORT_TIMEOUT = 3600              # give up waiting for an export after this many seconds
LOOKUP_BATCH, META_BATCH, POP_BATCH = 50, 25, 100
_sleep = time.sleep                # replaced in tests

# Generic algorithm defaults. They are copied into profile.json, which is where they are edited
# (put overrides under "overrides" in profile.json). Derived values come from the user's own data.
DEFAULTS = {
    "cluster_window_months": 6, "min_seeds": 8, "second_level_cap": 100, "second_level_decay": 0.5,
    "info_cap": 200, "max_per_seed": 3, "forgotten_min_plays": 50, "forgotten_silence_months": 12,
    "new_window_days": 90, "hit_threshold": 3, "hit_bonus": 1.5, "min_data_threshold": 100,
    "seed_mass": 0.5, "seed_cap": 200, "cluster_mass": 0.6, "cluster_max_tags": 12,
    "band_sample": 300, "band_lo_pct": 0.10, "band_hi_pct": 0.90, "loved_pct": 0.75,
    "reserve": 12, "taste_map_artists_per_year": 25, "tag_index_artists": 1500,
}


class LBError(Exception):
    def __init__(self, status, message):
        super().__init__(f"ListenBrainz HTTP {status}: {message}")
        self.status = status


# --------------------------------------------------------------------------- plumbing

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


def creds(store="."):
    """Environment first, then credentials.json in the store (written by the setup command)."""
    token = os.environ.get("LISTENBRAINZ_TOKEN")
    saved = load_json(os.path.join(store, "credentials.json"), {})
    token = token or saved.get("token")
    if not token:
        sys.exit("No ListenBrainz token. Run the setup command first, or set LISTENBRAINZ_TOKEN.")
    return token, saved.get("user")


def _wait_hint(exc):
    """Seconds to wait from Retry-After or X-RateLimit-Reset-In, capped; None if absent."""
    for h in ("Retry-After", "X-RateLimit-Reset-In"):
        try:
            return max(0.0, min(float(exc.headers.get(h)), RETRY_AFTER_CAP))
        except (AttributeError, TypeError, ValueError):
            continue
    return None


def http(url, token=None, body=None, raw=False, timeout=60):
    """One HTTP call with retries on 429, 5xx and network errors. Other 4xx are raised at once."""
    headers = {"User-Agent": UA}
    if token:
        headers["Authorization"] = f"Token {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(len(RETRY_WAITS) + 1):
        wait = None
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
            return payload if raw else json.loads(payload.decode("utf-8") or "null")
        except urllib.error.HTTPError as exc:
            if exc.code not in TRANSIENT_HTTP:
                try:
                    msg = json.loads(exc.read().decode("utf-8")).get("error", "")
                except Exception:
                    msg = exc.reason
                raise LBError(exc.code, msg)
            last = exc
            wait = _wait_hint(exc)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
        if attempt < len(RETRY_WAITS):
            _sleep(wait if wait is not None else RETRY_WAITS[attempt] * random.uniform(0.8, 1.25))
    raise last


def q(params):
    return urllib.parse.urlencode(params)


class Ctx:
    """Credentials, store path and a failure counter shared by all calls of one run."""

    def __init__(self, store):
        self.token, self.user = creds(store)
        self.store = store
        os.makedirs(store, exist_ok=True)
        self.failed = 0

    def call(self, url, body=None):
        """Every call carries the token: ListenBrainz now refuses some read endpoints without one."""
        try:
            return http(url, self.token, body)
        except Exception as exc:                       # counted and reported, the run continues
            self.failed += 1
            print(f"warn: {url[:120]}: {exc}", file=sys.stderr)
            return None

    def path(self, name):
        return os.path.join(self.store, name)


def pmap(fn, items):
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        return list(pool.map(fn, items))


def chunks(seq, n):
    seq = list(seq)
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def norm(name):
    """Normalized artist name: lowercase, no diacritics, no feat./ft./& tail, no leading 'the '."""
    n = unicodedata.normalize("NFKD", (name or "").casefold())
    n = "".join(c for c in n if not unicodedata.combining(c))
    n = re.sub(r"\s*(feat\.|ft\.|&).*$", "", n).strip()
    return re.sub(r"^the\s+", "", n)


def key(name):
    """Matching key: norm() without punctuation or spaces, so apostrophe and spacing variants meet."""
    return re.sub(r"[^\w]", "", norm(name))


def month_label(ts):
    d = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    return f"{d.year:04d}-{d.month:02d}"


def label_idx(label):
    return int(label[:4]) * 12 + int(label[5:7]) - 1


def now_idx():
    d = dt.datetime.fromtimestamp(time.time(), dt.timezone.utc)
    return d.year * 12 + d.month - 1


def percentile_pair(values, lo_pct, hi_pct):
    v = sorted(values)
    return v[int(lo_pct * len(v))], v[max(0, int(hi_pct * len(v)) - 1)]


def cosine(u, v):
    keys = set(u) | set(v)
    dot = sum(u.get(k, 0) * v.get(k, 0) for k in keys)
    nu, nv = math.sqrt(sum(x * x for x in u.values())), math.sqrt(sum(x * x for x in v.values()))
    return dot / (nu * nv) if nu and nv else 0.0


# --------------------------------------------------------------------------- history

def parse_listen(item):
    """(ts, artist, track, album, [artist mbids], credit name of the first mapped artist) or None."""
    md = item.get("track_metadata") or {}
    artist, track = md.get("artist_name"), md.get("track_name")
    names = (md.get("additional_info") or {}).get("artist_names") or []
    if len(names) > 1 and artist and artist.startswith(names[0]):
        artist = names[0]                                   # Spotify joins all credited artists into one string
    if not artist or not track or not item.get("listened_at"):
        return None
    mp = md.get("mbid_mapping") or {}
    mbids = list(mp.get("artist_mbids") or [])
    credit = None
    if mp.get("artists"):
        credit = mp["artists"][0].get("artist_credit_name")
    return int(item["listened_at"]), artist, track, md.get("release_name") or "", mbids, credit


class History:
    """Accumulates listens into monthly.json, artists.json, known_mbids.json and top_tracks.json.

    top_tracks.json keeps each artist's 5 most played tracks; an incremental refresh adds new plays
    to those counts, so a track outside an artist's top 5 can only re-enter through new plays."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.months = load_json(ctx.path("monthly.json"), {})
        self.artists = load_json(ctx.path("artists.json"), {})        # name -> {"mbid", "plays"}
        tracks = load_json(ctx.path("top_tracks.json"), {})            # artist -> [[track, plays], ...]
        self.tracks = defaultdict(Counter, {a: Counter(dict(t)) for a, t in tracks.items()})
        self.mbids = set(load_json(ctx.path("known_mbids.json"), []))
        self.meta = load_json(ctx.path("monthly.meta.json"), {})
        self.rows = []                                                  # for history.csv

    def add(self, parsed):
        ts, artist, track, album, mbids, credit = parsed
        m = self.months.setdefault(month_label(ts), {})
        m[artist] = m.get(artist, 0) + 1
        a = self.artists.setdefault(artist, {"mbid": None, "plays": 0})
        a["plays"] += 1
        self.mbids.update(mbids)
        if not a["mbid"] and mbids:
            if len(mbids) == 1 or (credit and key(credit) == key(artist)):
                a["mbid"] = mbids[0]
        self.tracks[artist][track] += 1
        self.rows.append((ts, artist, album, track))

    def save(self, last_ts, keep_csv):
        ctx = self.ctx
        save_json(ctx.path("monthly.json"), dict(sorted(self.months.items())))
        save_json(ctx.path("artists.json"), self.artists)
        save_json(ctx.path("known_mbids.json"), sorted(self.mbids))
        save_json(ctx.path("top_tracks.json"), {a: c.most_common(5) for a, c in self.tracks.items()})
        self.meta.update({"user": ctx.user, "last_ts": last_ts, "last_refresh": month_label(time.time())})
        save_json(ctx.path("monthly.meta.json"), self.meta)
        if keep_csv and self.rows:
            path = ctx.path("history.csv")
            new = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["ts", "date_utc", "artist", "album", "track"])
                for ts, artist, album, track in sorted(self.rows):
                    w.writerow([ts, dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(), artist, album, track])


def read_export_zip(blob):
    """Yield listen dicts from a ListenBrainz export archive (listens/<year>/<month>.jsonl)."""
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for name in sorted(zf.namelist()):
            if "listens/" not in name or not name.endswith(".jsonl"):
                continue
            with zf.open(name) as fh:
                for line in io.TextIOWrapper(fh, encoding="utf-8"):
                    line = line.strip()
                    if line:
                        yield json.loads(line)


def run_export(ctx):
    """Queue a full-history export, wait for it, return the zip bytes."""
    try:
        exp = http(API + "export/", ctx.token, body={})
    except LBError as exc:
        if exc.status != 400:                          # 400: an export is already pending, reuse it
            raise
        exp = next(e for e in http(API + "export/list", ctx.token) if e["status"] in ("waiting", "in_progress"))
    eid, start = exp["export_id"], time.time()
    print(f"export {eid} queued", file=sys.stderr)
    while exp["status"] != "completed":
        if exp["status"] == "failed":
            raise RuntimeError(f"export {eid} failed: {exp.get('progress')}")
        if time.time() - start > EXPORT_TIMEOUT:
            raise RuntimeError(f"export {eid} not ready after {EXPORT_TIMEOUT}s: {exp.get('progress')}")
        _sleep(EXPORT_POLL)
        exp = http(API + f"export/{eid}", ctx.token)
    return http(API + f"export/{eid}/download", ctx.token, raw=True, timeout=600)


def fetch_since(ctx, since_ts):
    """Listens newer than since_ts, paged backwards from now with max_ts (bounded incremental read)."""
    out, max_ts = [], None
    while True:
        params = {"count": 1000}
        if max_ts:
            params["max_ts"] = max_ts
        page = http(API + f"user/{urllib.parse.quote(ctx.user)}/listens?" + q(params), ctx.token)
        listens = (page or {}).get("payload", {}).get("listens", [])
        if not listens:
            return out
        for item in listens:
            if int(item["listened_at"]) <= since_ts:
                return out
            out.append(item)
        max_ts = int(listens[-1]["listened_at"])


def resolve_mbids(ctx, hist, names):
    """Fill missing artist MBIDs with /metadata/lookup, using each artist's most played track."""
    todo = [a for a in names if not hist.artists.get(a, {}).get("mbid") and hist.tracks.get(a)
            and not hist.artists[a].get("lookup_done")]
    for batch in chunks(todo, LOOKUP_BATCH):
        body = {"recordings": [{"artist_name": a, "recording_name": hist.tracks[a].most_common(1)[0][0]}
                               for a in batch]}
        res = ctx.call(API + "metadata/lookup/", body=body)
        if res is None:
            continue
        for r in res:
            a = batch[r["index"]]
            hist.artists[a]["lookup_done"] = True
            mb = r.get("artist_mbids") or []
            if mb:
                hist.artists[a]["mbid"] = mb[0]
                hist.mbids.update(mb)
    return len(todo)


def cmd_history(args):
    ctx = Ctx(args.store)
    hist = History(ctx)
    since = int(hist.meta.get("last_ts") or 0)
    if not hist.months:
        if args.archive:
            with open(args.archive, "rb") as fh:
                blob = fh.read()
        else:
            print("first build: requesting a full-history export from ListenBrainz", file=sys.stderr)
            blob = run_export(ctx)
        items = read_export_zip(blob)
        source = "export"
    else:
        items = fetch_since(ctx, since)
        source = "incremental"
    last, added = since, 0
    for item in items:
        p = parse_listen(item)
        if p is None or p[0] <= since:
            continue
        hist.add(p)
        added += 1
        last = max(last, p[0])
    if not hist.months:
        print(json.dumps({"ok": False, "problem": "empty_history"}))
        return 1
    ranked = sorted(hist.artists, key=lambda a: hist.artists[a]["plays"], reverse=True)
    looked = resolve_mbids(ctx, hist, [a for a in ranked if hist.artists[a]["plays"] >= args.resolve_min_plays])
    hist.save(last, args.keep_csv or os.path.exists(ctx.path("history.csv")))
    mapped = sum(1 for a in hist.artists.values() if a.get("mbid"))
    print(json.dumps({"ok": ctx.failed == 0, "source": source, "listens_added": added,
                      "months": len(hist.months), "artists": len(hist.artists), "artists_with_mbid": mapped,
                      "mbid_lookups": looked, "last_refresh": hist.meta["last_refresh"],
                      "failed_calls": ctx.failed}))
    return 2 if ctx.failed else 0


# --------------------------------------------------------------------------- remote data

class Remote:
    """Tags, popularity, similar artists and top recordings, with an on-disk tag cache keyed by MBID."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.tag_path = ctx.path("tags_cache.json")
        self.tags = load_json(self.tag_path, {})                       # mbid -> [[tag, count], ...]

    def fetch_tags(self, mbids):
        need = [m for m in dict.fromkeys(mbids) if m and m not in self.tags]

        def one(batch):
            d = self.ctx.call(API + "metadata/artist/?" + q({"artist_mbids": ",".join(batch), "inc": "tag"}))
            out = {}
            for art in d or []:
                rows = ((art.get("tag") or {}).get("artist") or [])
                tags = sorted(((t["tag"].lower(), int(t.get("count", 1))) for t in rows), key=lambda x: -x[1])
                out[art["artist_mbid"]] = tags[:8]
            return out

        for res in pmap(one, chunks(need, META_BATCH)):
            self.tags.update(res)
        for m in need:
            self.tags.setdefault(m, [])                                 # untagged artists are cached as empty
        if need:
            save_json(self.tag_path, self.tags)

    def names(self, mbid):
        return {t for t, _ in self.tags.get(mbid) or []}

    def dominant(self, mbid):
        t = self.tags.get(mbid) or []
        return t[0][0] if t else None

    def weights(self, mbid):
        t = self.tags.get(mbid) or []
        s = sum(c for _, c in t) or 1
        return {n: c / s for n, c in t}

    def listeners(self, mbids):
        out = {}
        for batch in chunks([m for m in dict.fromkeys(mbids) if m], POP_BATCH):
            d = self.ctx.call(API + "popularity/artist", body={"artist_mbids": batch})
            for r in d or []:
                if r.get("total_user_count"):
                    out[r["artist_mbid"]] = int(r["total_user_count"])
        return out

    def similar(self, mbid):
        """[(mbid, name, match 0..1)] for one artist; match is the score relative to the best neighbour."""
        d = self.ctx.call(LABS + "similar-artists/json?" + q({"artist_mbids": mbid, "algorithm": SIMILAR_ALGO}))
        rows = [r for r in d or [] if r.get("artist_mbid") and r.get("artist_mbid") != mbid]
        top = max((r.get("score") or 0 for r in rows), default=0) or 1
        return [(r["artist_mbid"], r["name"], (r.get("score") or 0) / top) for r in rows]

    def top_track(self, mbid):
        d = self.ctx.call(API + f"popularity/top-recordings-for-artist/{mbid}")
        names = [r.get("recording_name") for r in d or [] if r.get("recording_name")]
        for n in names[:10]:
            if not re.search(r"remix|live|intro|edit|version", n, re.I):
                return n
        return names[0] if names else None


# --------------------------------------------------------------------------- profile

def play_tables(months, window_months):
    ni = now_idx()
    allt, last12, window = defaultdict(float), defaultdict(float), defaultdict(float)
    for label, chart in months.items():
        i = label_idx(label)
        for a, n in chart.items():
            allt[a] += n
            if i > ni - 12:
                last12[a] += n
            if i > ni - window_months:
                window[a] += n
    return allt, last12, window


def params_from(profile):
    p = dict(DEFAULTS)
    p.update(profile.get("overrides", {}))
    return p


def tag_mass(remote, artists, plays, amap):
    mass = defaultdict(float)
    for a in artists:
        for t, w in remote.weights(amap.get(a)).items():
            mass[t] += w * plays[a]
    return mass


def cluster_from(remote, window, amap, p):
    """Smallest set of top tags covering cluster_mass of the play-weighted tag mass in the window."""
    top = sorted(window, key=window.get, reverse=True)[:150]
    mass = tag_mass(remote, top, window, amap)
    total, out, cum = sum(mass.values()), [], 0.0
    for t in sorted(mass, key=mass.get, reverse=True):
        out.append(t)
        cum += mass[t]
        if cum >= p["cluster_mass"] * total or len(out) >= p["cluster_max_tags"]:
            break
    return out


def artist_map(ctx):
    return {a: v["mbid"] for a, v in load_json(ctx.path("artists.json"), {}).items() if v.get("mbid")}


def build_profile(ctx):
    months = load_json(ctx.path("monthly.json"), None)
    if months is None:
        sys.exit("monthly.json not found; run the history command first.")
    amap = artist_map(ctx)
    old = load_json(ctx.path("profile.json"), {})
    p = params_from(old)
    allt, last12, window = play_tables(months, p["cluster_window_months"])
    profile = {k: old[k] for k in ("response_language", "playlist_tag", "features", "overrides", "timezone",
                                    "storage", "timeline_artifact") if k in old}
    profile.setdefault("playlist_tag", "LB")
    profile.setdefault("features", {"time_patterns": {"enabled": False}})
    profile.update({"user": ctx.user, "source": "listenbrainz",
                    "built_at": dt.datetime.fromtimestamp(time.time(), dt.timezone.utc).isoformat(),
                    "known_count": len(allt), "params": p})
    if len(allt) < p["min_data_threshold"]:
        profile["low_data"] = True
        save_json(ctx.path("profile.json"), profile)
        return profile
    profile["low_data"] = False

    drift = 1 - cosine(allt, last12)
    rw = 0.5 + 0.5 * drift
    tot_all, tot_rec = sum(allt.values()), sum(last12.values()) or 1
    blend = {a: (1 - rw) * allt[a] / tot_all + rw * last12.get(a, 0) / tot_rec for a in allt}
    seeds, cum, tot = [], 0.0, sum(blend.values())
    for a in sorted(blend, key=blend.get, reverse=True):
        if a not in amap:                                # a seed without an MBID cannot be expanded
            continue
        seeds.append(a)
        cum += blend[a]
        if cum >= p["seed_mass"] * tot or len(seeds) >= p["seed_cap"]:
            break

    remote = Remote(ctx)
    per_year = defaultdict(lambda: defaultdict(float))
    for label, chart in months.items():
        for a, n in chart.items():
            per_year[label[:4]][a] += n
    year_top = {y: sorted(c, key=c.get, reverse=True)[:p["taste_map_artists_per_year"]] for y, c in per_year.items()}
    top_window = sorted(window, key=window.get, reverse=True)[:150]
    top_all = sorted(allt, key=allt.get, reverse=True)[:p["tag_index_artists"]]
    wanted = list(seeds) + top_window + top_all + [a for v in year_top.values() for a in v]
    remote.fetch_tags([amap[a] for a in wanted if a in amap])

    alltime_tag = tag_mass(remote, [a for a in top_all if a in amap], allt, amap)
    taste_map = {}
    for y, names in sorted(year_top.items()):
        m = tag_mass(remote, names, per_year[y], amap)
        taste_map[y] = sorted(m, key=m.get, reverse=True)[:8]

    eligible = sorted((a for a in allt if allt[a] >= 3 and a in amap), key=allt.get, reverse=True)
    step = max(1, len(eligible) // p["band_sample"])
    sample = eligible[::step][:p["band_sample"]]
    vals = list(remote.listeners([amap[a] for a in sample]).values())
    plays = sorted(allt[a] for a in allt if allt[a] >= 3)
    profile.update({
        "drift": round(drift, 4), "recent_weight": round(rw, 4), "seeds": seeds,
        "cluster_tags": cluster_from(remote, window, amap, p),
        "alltime_tags": dict(sorted(alltime_tag.items(), key=lambda kv: -kv[1])[:300]),
        "taste_map": taste_map,
        "band": list(percentile_pair(vals, p["band_lo_pct"], p["band_hi_pct"])) if vals else None,
        "loved_threshold": plays[int(p["loved_pct"] * len(plays))] if plays else None,
        "support_min": 2,
    })
    save_json(ctx.path("profile.json"), profile)
    return profile


def ensure_profile(ctx):
    prof = load_json(ctx.path("profile.json"), None)
    return prof if prof and prof.get("source") == "listenbrainz" else build_profile(ctx)


def cmd_profile(args):
    ctx = Ctx(args.store)
    prof = build_profile(ctx)
    brief = {k: prof.get(k) for k in ("known_count", "low_data", "drift", "recent_weight", "cluster_tags",
                                      "band", "loved_threshold")}
    brief["seeds"] = len(prof.get("seeds", []))
    brief["failed_calls"] = ctx.failed
    print(json.dumps(brief, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------- known set and verification

def self_reported(ctx):
    """Optional lists the skill writes next to the cache: liked_outside.json, rejected.json, playlist_log.json."""
    return {name: {key(a) for a in load_json(ctx.path(name + ".json"), [])}
            for name in ("liked_outside", "rejected", "playlist_log")}


class Known:
    """The user-known set: every artist name and MBID in the history, plus the self-reported lists."""

    def __init__(self, ctx, allt):
        self.keys = {key(a) for a in allt}
        for s in self_reported(ctx).values():
            self.keys |= s
        self.mbids = set(load_json(ctx.path("known_mbids.json"), []))
        self.mbids |= set(artist_map(ctx).values())

    def has(self, name, mbid=None):
        return key(name) in self.keys or (mbid is not None and mbid in self.mbids)


def check_one(item, known, mbid=None):
    out = {"artist": item["artist"], "track": item.get("track"), "new": not known.has(item["artist"], mbid)}
    if mbid:
        out["mbid"] = mbid
    return out


def cmd_verify(args):
    """Local check against the full history. Items may carry "mbid"; without one, the MBID is looked up."""
    ctx = Ctx(args.store)
    months = load_json(ctx.path("monthly.json"), None)
    if months is None:
        sys.exit("monthly.json not found; run the history command first.")
    allt, _, _ = play_tables(months, 1)
    known = Known(ctx, allt)
    items = json.load(sys.stdin)
    missing = [i for i in items if not i.get("mbid") and i.get("track")]
    for batch in chunks(missing, LOOKUP_BATCH):
        res = ctx.call(API + "metadata/lookup/",
                       body={"recordings": [{"artist_name": i["artist"], "recording_name": i["track"]} for i in batch]})
        for r in res or []:
            mb = r.get("artist_mbids") or []
            if mb:
                batch[r["index"]]["mbid"] = mb[0]
    results = [check_one(i, known, i.get("mbid")) for i in items]
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 0


# --------------------------------------------------------------------------- discover

def load_state(ctx):
    months = load_json(ctx.path("monthly.json"), None)
    if months is None:
        sys.exit("monthly.json not found; run the history command first.")
    prof = ensure_profile(ctx)
    p = params_from(prof)
    allt, last12, window = play_tables(months, p["cluster_window_months"])
    return months, prof, p, allt, last12, window


def related_tags(remote, mbids, words, limit=5):
    """Tags that most often co-occur with the given tags across the user's own tagged artists."""
    co = Counter()
    for m in mbids:
        names = remote.names(m)
        if names & words:
            co.update(names - words)
    return [t for t, _ in co.most_common(limit)]


def cmd_discover(args):
    ctx = Ctx(args.store)
    months, prof, p, allt, last12, window = load_state(ctx)
    amap = artist_map(ctx)
    low = prof.get("low_data", False)
    remote = Remote(ctx)
    known = Known(ctx, allt)
    rej = self_reported(ctx)["rejected"]
    needed = args.needed
    band = tuple(prof["band"]) if prof.get("band") else None
    meta = {"mode": "discovery", "low_confidence": low}

    if low:                                           # minimum-data gate: whole list, no weights, no tiers
        seeds = [a for a in allt if a in amap]
        weights = {a: 1.0 for a in seeds}
        fit, band = None, None
        meta["path"] = "low-data"
    elif args.artist:
        meta["path"] = "A-artist"
        res = ctx.call(API + "metadata/lookup/",
                       body={"recordings": [{"artist_name": args.artist, "recording_name": args.artist_track or ""}]})
        mbid = amap.get(args.artist) or next((r["artist_mbids"][0] for r in res or [] if r.get("artist_mbids")), None)
        if not mbid:
            print(json.dumps({"meta": {**meta, "problem": "artist_not_found",
                                       "hint": "pass --artist-track with one of the artist's song titles"}}))
            return 1
        near = remote.similar(mbid)
        inv = {v: a for a, v in amap.items()}
        seeds = [args.artist] + [inv[m] for m, _, _ in near if m in inv][:10]
        amap = {**amap, args.artist: mbid}
        weights = {a: allt.get(a, 1.0) for a in seeds}
        fit = None
    elif args.tags:
        words = {t.strip().lower() for t in args.tags.split(",") if t.strip()}
        meta["path"], meta["tags"] = "A-tags", sorted(words)
        pool = [a for a in sorted(allt, key=allt.get, reverse=True) if a in amap]
        remote.fetch_tags([amap[a] for a in pool[:p["tag_index_artists"]]])
        seeds = [a for a in pool if remote.names(amap[a]) & words]
        if len(seeds) < p["min_seeds"]:
            extra = set(related_tags(remote, [amap[a] for a in pool], words))
            meta["related_tags"] = sorted(extra)
            seeds += [a for a in pool if remote.names(amap[a]) & extra and a not in seeds]
        if not seeds:
            vocab = Counter(t for a in pool for t in remote.names(amap[a]))
            print(json.dumps({"meta": {**meta, "problem": "tag_unused",
                                       "user_tags": [t for t, _ in vocab.most_common(60)]}}, ensure_ascii=False))
            return 1
        seeds = seeds[:p["seed_cap"]]
        weights = {a: allt[a] for a in seeds}
        fit = lambda m: bool(remote.names(m) & words)
    elif args.era:
        y0, y1 = (int(x) for x in args.era.split("-"))
        meta["path"], meta["era"] = "A-era", args.era
        era = defaultdict(float)
        for label, chart in months.items():
            if y0 <= int(label[:4]) <= y1:
                for a, n in chart.items():
                    era[a] += n
        seeds = [a for a in sorted(era, key=era.get, reverse=True) if a in amap][:40]
        weights = {a: era[a] for a in seeds}
        fit = None
    else:
        meta["path"], meta["cluster_tags"] = "B", prof["cluster_tags"]
        cluster = set(prof["cluster_tags"])
        alltime = prof["alltime_tags"]
        rw = prof["recent_weight"]
        tot_all, tot_rec = sum(allt.values()), sum(last12.values()) or 1
        blend = {a: (1 - rw) * allt.get(a, 0) / tot_all + rw * last12.get(a, 0) / tot_rec for a in prof["seeds"]}
        remote.fetch_tags([amap[a] for a in prof["seeds"] if a in amap])
        seeds = [a for a in prof["seeds"] if a in amap and remote.names(amap[a]) & cluster
                 and remote.dominant(amap[a]) in alltime]
        weights = {a: blend[a] for a in seeds}
        fit = lambda m: bool(remote.names(m) & cluster) and remote.dominant(m) in alltime
    meta["seeds"] = len(seeds)

    def sim(a):
        return a, remote.similar(amap[a])

    score, support, bysrc, level1, names = (defaultdict(float), defaultdict(set),
                                            defaultdict(lambda: defaultdict(float)), defaultdict(float), {})
    for a, sl in pmap(sim, seeds):
        for m, n, match in sl:
            names[m] = n
            level1[m] += weights[a] * match
            if known.has(n, m) or key(n) in rej:
                continue
            score[m] += weights[a] * match
            support[m].add(a)
            bysrc[m][a] += weights[a] * match
    smin = 1 if low else 2
    while not low and smin < 4 and sum(1 for m in score if len(support[m]) >= smin) > 10 * needed:
        smin += 1
    pool = [m for m in score if len(support[m]) >= smin]
    second = False
    if len(pool) < needed:                            # first-level similarity exhausted by the user-known set
        second = True
        parents = sorted((m for m in level1 if known.has(names[m], m)), key=level1.get,
                         reverse=True)[:p["second_level_cap"]]
        for parent, sl in pmap(lambda m: (m, remote.similar(m)), parents):
            for m, n, match in sl:
                names.setdefault(m, n)
                if known.has(n, m) or key(n) in rej:
                    continue
                score[m] += level1[parent] * match * p["second_level_decay"]
                support[m].add(names[parent])
                bysrc[m][names[parent]] += level1[parent] * match * p["second_level_decay"]
        pool = [m for m in score if len(support[m]) >= smin]
    meta.update({"support_min": smin, "second_level": second, "pool": len(pool)})
    pool = sorted(pool, key=lambda m: score[m] * math.log(len(support[m]) + 1), reverse=True)[:p["info_cap"]]

    lis = remote.listeners(pool)
    lo, hi = band if band else (None, None)
    if band and args.reach == "wide":
        lo = (band[0] + band[1]) / 2
    if band and args.reach == "deep":
        hi = (band[0] + band[1]) / 2
    inband = [m for m in pool if m in lis and (band is None or lo <= lis[m] <= hi)]
    meta["band"], meta["in_band"] = [lo, hi] if band else None, len(inband)
    remote.fetch_tags(inband)
    if fit is not None:
        inband = [m for m in inband if fit(m)]
    meta["after_fit"] = len(inband)

    chosen, skipped, per_seed, per_tag = [], [], defaultdict(int), defaultdict(int)
    for m in inband:
        main = max(bysrc[m], key=bysrc[m].get) if bysrc.get(m) else None
        dom = remote.dominant(m)
        if (main and per_seed[main] >= p["max_per_seed"]) or (dom and per_tag[dom] >= max(3, needed // 4)):
            skipped.append(m)                         # diversity caps: at most N per seed and per dominant tag
            continue
        chosen.append(m)
        per_seed[main] += 1
        per_tag[dom] += 1
        if len(chosen) >= needed + p["reserve"]:
            break
    meta["diversity_relaxed"] = False
    if len(chosen) < needed + p["reserve"] and skipped:
        chosen += skipped[:needed + p["reserve"] - len(chosen)]
        meta["diversity_relaxed"] = True

    picked = dict(zip(chosen, pmap(remote.top_track, chosen)))
    rows = []
    for m in chosen:
        if not picked.get(m) or not check_one({"artist": names[m]}, known, m)["new"]:
            continue
        src = sorted(bysrc[m], key=bysrc[m].get, reverse=True)[:2] if bysrc.get(m) else []
        rows.append({"artist": names[m], "mbid": m, "track": picked[m], "similar_to": src,
                     "global_listeners": lis.get(m)})
    meta.update({"verified_new": min(len(rows), needed), "reserve": rows[needed:], "failed_calls": ctx.failed})
    print(json.dumps({"meta": meta, "tracks": rows[:needed]}, ensure_ascii=False, indent=1))
    return 2 if ctx.failed and len(rows) < needed else 0


# --------------------------------------------------------------------------- loved

def cmd_loved(args):
    ctx = Ctx(args.store)
    months, prof, p, allt, last12, window = load_state(ctx)
    amap = artist_map(ctx)
    remote = Remote(ctx)
    rej = self_reported(ctx)["rejected"]
    liked = load_json(ctx.path("liked_outside.json"), [])
    thr = prof.get("loved_threshold") or 0
    pool = [a for a in allt if allt[a] >= thr and key(a) not in rej]
    pool += [a for a in liked if a not in pool]
    rw = prof.get("recent_weight", 0.5)
    tot_all, tot_rec = sum(allt.values()), sum(last12.values()) or 1
    blend = {a: (1 - rw) * allt.get(a, 0) / tot_all + rw * last12.get(a, 0) / tot_rec for a in pool}
    pool.sort(key=blend.get, reverse=True)
    remote.fetch_tags([amap[a] for a in pool[:600] if a in amap])
    tagged = lambda a, ws: bool(remote.names(amap.get(a)) & ws)
    meta = {"mode": "loved", "pool": len(pool), "loved_threshold": thr}
    sel = []
    if args.tags:
        words = {t.strip().lower() for t in args.tags.split(",") if t.strip()}
        meta["tags"] = sorted(words)
        sel = [a for a in pool if tagged(a, words)]
        if len(sel) < p["min_seeds"]:
            extra = set(related_tags(remote, [amap[a] for a in pool if a in amap], words, 6))
            meta["related_tags"] = sorted(extra)
            sel = list(dict.fromkeys(sel + [a for a in pool if tagged(a, extra)]))
        if not sel:
            meta["fallback"] = "own recent-listening cluster"
    if not sel:
        cluster = set(prof.get("cluster_tags", []))
        meta["cluster_tags"] = sorted(cluster)
        sel = [a for a in pool if not cluster or tagged(a, cluster)] or pool
    sel = sel[:args.needed]
    mine = load_json(ctx.path("top_tracks.json"), {})
    rows = []
    for a in sel:
        tr = mine.get(a)
        track = tr[0][0] if tr else (remote.top_track(amap[a]) if a in amap else None)
        rows.append({"artist": a, "track": track, "track_plays": tr[0][1] if tr else None,
                     "artist_plays": int(allt.get(a, 0))})
    meta["failed_calls"] = ctx.failed
    print(json.dumps({"meta": meta, "tracks": rows}, ensure_ascii=False, indent=1))
    return 0


# --------------------------------------------------------------------------- forgotten

def forgotten_pool(months, min_plays, silence_months, today):
    """Pure function: artists with >= min_plays before the window and none inside it."""
    first_window = (today.year * 12 + today.month - 1) - (silence_months - 1)   # last N months incl. current
    totals, last_seen, per_year, names = {}, {}, {}, {}
    in_window = set()
    for label, chart in months.items():
        idx = label_idx(label)
        for name, plays in chart.items():
            k = name.casefold()
            names.setdefault(k, name)
            if idx >= first_window:
                in_window.add(k)
                continue
            totals[k] = totals.get(k, 0) + plays
            last_seen[k] = max(last_seen.get(k, ""), label)
            per_year.setdefault(k, {})
            per_year[k][label[:4]] = per_year[k].get(label[:4], 0) + plays
    pool = [{"artist": names[k], "total_plays": n, "last_played": last_seen[k],
             "peak_year": max(per_year[k], key=per_year[k].get)}
            for k, n in totals.items() if n >= min_plays and k not in in_window]
    return sorted(pool, key=lambda r: -r["total_plays"])


def cmd_forgotten(args):
    months = load_json(os.path.join(args.store, "monthly.json"), None)
    if months is None:
        sys.exit("monthly.json not found; run the history command first.")
    today = dt.datetime.fromtimestamp(time.time(), dt.timezone.utc).date()
    pool = forgotten_pool(months, args.min_plays, args.silence_months, today)
    mine = load_json(os.path.join(args.store, "top_tracks.json"), {})
    for r in pool:
        tr = mine.get(r["artist"])
        r["track"] = tr[0][0] if tr else None
    print(json.dumps(pool, ensure_ascii=False, indent=1))
    return 0


# --------------------------------------------------------------------------- recent

def cmd_recent(args):
    ctx = Ctx(args.store)
    plays = Counter()
    for item in fetch_since(ctx, args.since):
        p = parse_listen(item)
        if p:
            plays[p[1]] += 1
    print(json.dumps(dict(plays.most_common()), ensure_ascii=False, indent=1))
    return 0


# --------------------------------------------------------------------------- setup

def cmd_setup(args):
    """Check a ListenBrainz token and save it with the username it belongs to.

    The token is read from stdin so it never appears in a command line or a shell history."""
    token = sys.stdin.readline().strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", token):
        print(json.dumps({"ok": False, "problem": "token_format",
                          "hint": "A user token is 36 characters: letters a-f, digits and dashes."}))
        return 1
    try:
        res = http(API + "validate-token", token)
    except Exception as exc:
        print(json.dumps({"ok": False, "problem": "unreachable", "detail": str(exc)}))
        return 1
    if not res or not res.get("valid"):
        print(json.dumps({"ok": False, "problem": "bad_token"}))
        return 1
    user = res["user_name"]
    try:
        count = http(API + f"user/{urllib.parse.quote(user)}/listen-count")["payload"]["count"]
        page = http(API + f"user/{urllib.parse.quote(user)}/listens?count=1", token)["payload"]
        oldest = page.get("oldest_listen_ts") or 0
    except Exception as exc:
        print(json.dumps({"ok": False, "problem": "unreachable", "detail": str(exc)}))
        return 1
    os.makedirs(args.store, exist_ok=True)
    path = os.path.join(args.store, "credentials.json")
    with open(path, "w") as fh:
        json.dump({"user": user, "token": token}, fh)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    since = dt.datetime.fromtimestamp(oldest, dt.timezone.utc).date().isoformat() if oldest else None
    print(json.dumps({"ok": count > 0, "problem": None if count > 0 else "no_listens", "user": user,
                      "listens": count, "since": since}))
    return 0 if count > 0 else 1


# --------------------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("setup", help="check and save the ListenBrainz token (token on stdin)")
    sp.add_argument("--store", default=".", help="working copy of the persistent store")
    sp.set_defaults(fn=cmd_setup)
    for name, fn in (("history", cmd_history), ("profile", cmd_profile), ("discover", cmd_discover),
                     ("loved", cmd_loved), ("verify", cmd_verify), ("forgotten", cmd_forgotten),
                     ("recent", cmd_recent)):
        sp = sub.add_parser(name)
        sp.add_argument("--store", default=".", help="working copy of the persistent store")
        if name == "history":
            sp.add_argument("--archive", help="build from a ListenBrainz export zip already on disk")
            sp.add_argument("--keep-csv", action="store_true", help="also write per-listen history.csv")
            sp.add_argument("--resolve-min-plays", type=int, default=2,
                            help="look up MBIDs for unmapped artists with at least this many plays")
        if name == "forgotten":
            sp.add_argument("--min-plays", type=int, default=DEFAULTS["forgotten_min_plays"])
            sp.add_argument("--silence-months", type=int, default=DEFAULTS["forgotten_silence_months"])
        if name in ("discover", "loved"):
            sp.add_argument("--needed", type=int, default=24, help="artists wanted in the playlist")
            sp.add_argument("--tags", help="comma-separated tags (path A tag request, or mood tags for loved)")
        if name == "discover":
            sp.add_argument("--artist", help="path A: a named artist")
            sp.add_argument("--artist-track", help="one song title by --artist, used to find it if it is not in the history")
            sp.add_argument("--era", help="path A: a period of the user's history, e.g. 2009-2012")
            sp.add_argument("--reach", choices=("all", "wide", "deep"), default="all",
                            help="wide: upper half of the popularity band; deep: lower half")
        if name == "recent":
            sp.add_argument("--since", type=int, required=True, help="unix timestamp")
        sp.set_defaults(fn=fn)
    args = p.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
