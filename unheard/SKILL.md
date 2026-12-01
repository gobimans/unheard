---
name: "unheard"
description: "Finds artists a user has never listened to by mining their own listening history on ListenBrainz (including history imported from Last.fm), builds Spotify playlists (new-artist discovery, forgotten artists, comfort playlists from artists they already love), and analyzes listening statistics. Make sure to use this skill whenever the user mentions ListenBrainz, Last.fm, scrobbles, Spotify playlists, music recommendations, something new to listen to, artists they stopped playing, a playlist for a mood, or their listening history, even if they do not name a service or ask for a playlist explicitly."
---

# Unheard

Three playlist modes and one analysis mode:

- **Discovery** (default): artists this user has never listened to.
- **Forgotten**: artists this user once played heavily and then dropped.
- **Loved**: a mood or comfort playlist built only from artists this user already loves.
- **Analysis**: listening statistics and patterns.

Spotify's own algorithm sees only Spotify. This skill sees the user's full listening history on ListenBrainz: everything they submitted or imported there, often years of Last.fm scrobbles plus what ListenBrainz now records from Spotify. That is the advantage, so use it fully.

Data comes from ListenBrainz (MetaBrainz Foundation): the user's listens and history export, MusicBrainz identifiers (MBIDs), community tags, popularity counts and the labs similar-artists dataset. All of it is free. The only credential is the user's own ListenBrainz token. Since 1 December 2026 the Last.fm API needs a paid Pro subscription, so this skill no longer calls Last.fm at all.

## Maintenance rules (for anyone editing this file)

1. English only.
2. No data about any specific user in this file: no usernames, keys, artist names, thresholds, weights or taste lists. All of it lives in the per-user profile (see "Profile and persistence").
3. No genre, scene or artist names as examples anywhere in rule text. An example turns into a de facto limit for everything not named.
4. Never write bare "known" or "current" for artists or taste. Use the defined terms below.
5. Replace content that is wrong. Do not append exceptions to it.

## Terms (used exactly this way throughout)

- **Listen**: one play recorded in the user's ListenBrainz history (an imported Last.fm scrobble is a listen too).
- **User-known artist**: an artist this specific user has heard, shown by at least one listen in their own history or by their own statement (self-reported lists). It says nothing about how famous the artist is.
- **User-known set**: all user-known artists, as matching keys (lowercase, diacritics removed, leading `the ` and `feat./ft./&` tails dropped, then punctuation and spaces removed) plus every artist MBID that appears in the user's mapped listens.
- **New artist**: neither its matching key nor its MBID is in the user-known set.
- **Global listeners**: the number of ListenBrainz users who have listened to an artist (`total_user_count`). It measures general popularity and says nothing about whether this user knows the artist. It is on a smaller scale than Last.fm listener counts, which is why the popularity band is always derived from the user's own artists on the same scale.
- **Own recent-listening cluster**: the tags that dominate what this user actually played in the most recent months, computed from their own listens (see Step 2, path B).
- **Profile**: the per-user file built on first run from the user's own data.
- **Persistent store**: a location that survives across conversations (see "Profile and persistence"). The scratchpad is a working copy only and never the sole copy.

## Limitation: ListenBrainz sees only what reaches it

ListenBrainz records what the user's connected services and scrobblers submit, plus imported history. Music heard elsewhere (radio, a service that is not connected, a period before the history starts) is invisible. "Zero listens" therefore does not prove "never heard". Step 1b (MBID and name checks, self-reported lists) and Step 5 (likes check) exist to narrow this gap. They cannot close it. When ListenBrainz is connected to Spotify, Spotify plays are recorded directly; it reads the last 50 plays at each check, so very long sessions between checks can lose some.

## Access

- ListenBrainz user token: from `LISTENBRAINZ_TOKEN` in the environment, else from `credentials.json` in the persistent store (written by `setup`), else from the user's durable memory. The username is read from the token. If none has it, this is a first run: follow "First run". Response language and timezone come from the profile. The token can submit listens and manage the user's ListenBrainz data, so treat it as private: never repeat it back to the user or print it in a reply, and pass it to `setup` on stdin only.
- Hosts: `https://api.listenbrainz.org/1/` and `https://labs.api.listenbrainz.org/`. Call them with python urllib from Bash (the bundled script does). Run at most 4 parallel threads. Retry rules are in "Failure handling".
- Repetitive work is bundled in `scripts/listenbrainz.py` (next to this file): `setup` checks and saves the token, `history` builds or refreshes the history files, `profile` builds `profile.json`, `discover` runs Discovery (Steps 1c to 3 including the Step 1b checks), `loved` runs Loved mode, `forgotten` computes the Forgotten pool, `verify` runs the Step 1b checks on any list, `recent` counts plays per artist since a date for the feedback loop. The text of this file is the specification: if the script disagrees with it, fix the script. It reads the token from the environment or from `credentials.json` in `--store`, so the token never appears in later command lines, and it already applies the thread limit and the retry rules. Use it instead of rewriting the same loops each session. Run a command with `--help` for its options.
- Spotify: playlists are written through the Spotify Web API with `scripts/spotify.py` (next to this file; if it is missing there, copy `spotify.py` from the persistent store). It uses the user's own Spotify Development Mode app with Authorization Code + PKCE, so no client secret exists. State is `spotify.json` in `--store`: client id, refresh token, access token. `fill` finds each track, writes the list in order, reads the playlist back and reports whether the readback matches. `read` returns a playlist's contents. The Spotify connector (`generate_playlist`, `save_to_library`) is a fallback only, used when `spotify.json` is absent or the user declines the Web API setup.

## Spotify rules

- Default path: `python scripts/spotify.py fill --store <working dir> --name "<name>" --description "<text>"` (or `--playlist <id>` to fill an existing one), with a JSON list of `{"artist","track","fallback":[...]}` on stdin. Put 1-2 reserve candidates from the same run into `fallback` so a track missing from Spotify is replaced by a verified-new artist, never by a guess. The playlist is created by the user's account and appears in their library without `save_to_library`.
- The deliverable is the readback. Report it: what was written, what matched exactly, what was replaced by another track of the same artist or by a fallback, what is missing from Spotify. Claim exact contents only when `readback_matches` is true.
- Spotify rotates the refresh token on every refresh, and `spotify.json` changes after any call. Copy it back to the persistent store at the end of every run that touched Spotify (see "Profile and persistence"), or the next conversation cannot authenticate.
- Web API endpoints follow the February 2026 rules: `/playlists/{id}/items` (the old `/tracks` returns 403), `/me/playlists` for creation, search at most 10 results per call. Development Mode needs the app owner to have Premium, allows 5 users and one client id per developer, and authorization expires 6 months after the user first approved it; `spotify.json` holds `authorized` to compute that date.
- Fallback path (connector) only: `generate_playlist` is a generative tool that takes a natural-language prompt and may drop, swap or reorder tracks, or create an empty playlist for rare artists. It cannot be verified from here. If it is used, say so, never claim its contents, and call `save_to_library` with the returned URI. Connector `search` is never used.
- `remove_from_library`, `get_currently_playing` and any playback control are out of scope.
- "Has this user already heard this artist" is answered only by the user's own ListenBrainz history (Step 1b) and by their self-reported lists. Spotify likes, followed artists and history cannot be read in bulk. They enter this skill's data only when the user names them (Step 5).
- Failure behavior is defined in "Failure handling". There is no search-based workaround.

## Endpoints in use

| Task | Endpoint | Notes |
|---|---|---|
| Check token, get username | `GET /1/validate-token` | token in `Authorization: Token <t>` |
| Listen count, oldest listen | `GET /1/user/<u>/listen-count`, `GET /1/user/<u>/listens?count=1` | `oldest_listen_ts` |
| Full history (first build) | `POST /1/export/`, `GET /1/export/<id>`, `GET /1/export/<id>/download` | token; asynchronous; zip of `listens/<year>/<month>.jsonl`. Never page the whole history through the listens endpoint. |
| New listens since last refresh | `GET /1/user/<u>/listens?count=1000&max_ts=<t>` | paged backwards until the last refresh timestamp |
| Artist MBID from artist + track name | `POST /1/metadata/lookup/` | token; body `{"recordings":[{"artist_name","recording_name"}]}`, up to 50 per call |
| Tags | `GET /1/metadata/artist/?artist_mbids=<a,b>&inc=tag` | MusicBrainz community tags with counts, up to 25 MBIDs per call |
| Global popularity | `POST /1/popularity/artist` | body `{"artist_mbids": [...]}`, read `total_user_count` |
| Similar artists | `GET labs.api.listenbrainz.org/similar-artists/json?artist_mbids=<m>&algorithm=<a>` | score per neighbour; match = score / best score of that artist |
| Candidate tracks | `GET /1/popularity/top-recordings-for-artist/<mbid>` | ordered by listens |

There is no tag-to-artists or tag-similarity endpoint in use. The user's own tag index (tags of their top artists, `tag_index_artists`) replaces both: seeds for a tag are user-known artists carrying it, and related tags are the tags that co-occur with it across those artists.

## First run

A first run is any run with no saved token. Assume the user has no technical background: no terminal words, no file names, no jargon in what they read. Write it in the language of their message.

**1. Ask for the token, with the full instructions, in one message.** This is the one question of the turn. Use this content, in the user's language:

> I read your listening history from ListenBrainz, a free and open service run by a non-profit. If you already use it, skip to step 3.
>
> 1. **Create an account** at listenbrainz.org (it signs you in through a free MusicBrainz account).
> 2. **Bring your history in.** In ListenBrainz settings, open **Connect services**:
>    - If you have years of Last.fm scrobbles, connect **Last.FM** with your Last.fm username. ListenBrainz copies your whole history and then keeps adding new scrobbles. A big history can take a few hours to arrive.
>    - If you listen in Spotify, you can connect **Spotify** instead, so new plays are recorded directly. Connect only one of the two for new listening, or every play is counted twice.
> 3. **Copy your user token.** In ListenBrainz settings, open **User settings** (listenbrainz.org/settings) and copy the **User token** (36 letters, digits and dashes).
>
> Paste the token here. It is private to you: I use it only to read your history and look up music data, and I never show it again.

**2. Check and save it.** Run `python scripts/listenbrainz.py setup --store <working dir>` with the token passed on stdin. It answers with one JSON line. On a problem, say what to do in plain words and ask again:

- `token_format`: the pasted value is not a user token. Ask them to copy the line labelled User token.
- `bad_token`: ListenBrainz does not recognise the token. It may have been reset; ask them to copy it again from listenbrainz.org/settings.
- `no_listens`: the account has no listens yet. If they connected Last.fm or uploaded a file, the import may still be running; ask them to say "done" when the listen count on their profile stops growing.
- `unreachable`: ListenBrainz cannot be reached from this environment. Tell the user that Claude's sandbox here does not have internet access to ListenBrainz, so the skill cannot run in this place. Do not loop retries.

**3. Say what happens next, in one line**, using the numbers `setup` returned: "Found your account: N listens since <month year>. ListenBrainz is preparing a copy of your history now; a long history takes a few minutes, and only the first time."

**4. Build everything silently:** `history`, then `profile`. Save `credentials.json` with the rest of the persistent store (see "Profile and persistence") so the user is never asked again. If only durable memory is available, store the token there.

**5. Set up Spotify (one time).** Exact playlists need the user's own Spotify app. Send these steps in plain words, in the user's language:

> 1. Open developer.spotify.com/dashboard and press **Create app**.
> 2. App name: anything, for example Unheard. Description: anything. Redirect URI: `http://127.0.0.1:8888/callback`, press **Add**. Under "Which API/SDKs" tick **Web API**. Accept the terms and **Save**.
> 3. Open **Settings** and paste the **Client ID** here. The client secret is not needed.

Then run `spotify.py auth-url --client-id <id>` and send the returned link. Tell the user: press Agree; the browser then opens a 127.0.0.1 page that fails to load, which is expected; copy the whole address from the address bar and paste it here within a few minutes. Run `spotify.py auth-code --url <pasted>`. It returns the account name and the date by which to re-authorize. The app needs Spotify Premium on the user's account. If the user declines or has no Premium, fall back to the connector (`generate_playlist`) and say its playlists are approximate.

**6. Do what they asked.** If the first message already had a request, run it now. If they only set the skill up, end with one line of what they can ask, for example: "something new for tonight", "artists I used to play and dropped", "a cozy playlist from what I already love", "my top artists by year".

**Migration from the Last.fm version.** If the persistent store holds `credentials.json` with a Last.fm `api_key` and no `token`, the store was built by the old version. Ask for the ListenBrainz token as in step 1 (mention in one line that Last.fm now charges for API access). After `setup`, move the old `monthly.json`, `monthly.meta.json` and `tags_cache.json` aside (rename them with an `old-` prefix) and run `history` and `profile` as a first build. Leave `profile.json` in place: the rebuild replaces its derived values and keeps the user's settings (response language, playlist tag, features, overrides, timezone, storage, timeline artifact). The self-reported lists and the playlist log stay as they are.

## Profile and persistence

The profile is built automatically on first run from the user's own data and is the only place user-specific values live. The first-run build happens silently as part of the user's request. It is not an interview. Build it with `python scripts/listenbrainz.py profile --store <working dir>` after `history`; it also fills `tags_cache.json`. A rebuild keeps the user's own settings (response language, playlist tag, feature flags, `overrides`). Parameters the user wants changed go under `overrides` in `profile.json`.

**Where things are kept** (first available option; say once, in one line, where they went):

1. A folder named `unheard` in the user's connected cloud drive. With a drive connector that cannot overwrite file content, write a changed file as a new file of the same name in that folder, then trash the older copy; when reading, take the most recently modified file of each name.
2. A folder on the user's linked computer.
3. The user's durable memory, for the profile and the small lists only. Caches are too large for it, so with this option the caches stay in scratch and the user is told they will be rebuilt next conversation.

**Files in the persistent store:**

- `profile.json`: username, registration date, response language, timezone, playlist tag, derived parameters, taste map, own recent-listening cluster (with build date), feature flags, storage location, published timeline artifact URL if any.
- `credentials.json`: ListenBrainz username and token.
- `monthly.json`: month -> {artist: plays}, from the first listen onward. `monthly.meta.json` beside it holds the timestamp of the newest listen read (`last_ts`) and the last refresh month.
- `artists.json`: artist name as listened -> {MBID or null, total plays}.
- `known_mbids.json`: every artist MBID found in the user's mapped listens, including featured artists.
- `top_tracks.json`: artist -> the user's five most played tracks with play counts.
- `tags_cache.json`: MBID -> top tags, so tags are never fetched twice.
- `history.csv`: per-listen history, only if the time-pattern feature is enabled (see "Opt-in: time-pattern personalization").
- `spotify.json`: Spotify client id and tokens. Rewritten after every run that touched Spotify.
- `spotify.py`: a copy of the script, so a session without the bundled script still works.
- `external_pool.json`: candidates gathered from external sources (see "External pools") that passed the Step 1b checks but were not used yet, with source and date. Reused before gathering again; entries older than 60 days are rechecked with Step 1b.

**Where the small lists live:** the user's durable memory (self-reported "heard outside the history" artists, explicitly rejected artists, a playlist log of date, name, mode and artists). If memory is unavailable, they go in `profile.json`. Recognize these lists by meaning, not by exact label wording. Before running `discover` or `loved`, write them into the working directory as JSON arrays of artist names: `liked_outside.json`, `rejected.json`, `playlist_log.json`.

**Parameters.** Each parameter is either derived from the user's data or a generic algorithm default. All are written to `profile.json` on first run, and the profile is the only place they are edited.

| Parameter | Source | Value |
|---|---|---|
| `recent_weight` | derived | 0.5 + 0.5 x drift, where drift = 1 - cosine similarity between the user's all-time and last-12-month artist play vectors |
| `seed_count` | derived | top artists by blended weight until they cover 50% of total blended weight, capped at 200 |
| `cluster_window_months` | default | 6 |
| `cluster_tags` | derived | smallest set of top tags covering 60% of the play-weighted tag mass over the window, at most 12 |
| `taste_map` | derived | per calendar year, top tags by play-weighted share (from `monthly.json` and `tags_cache.json`) |
| `band` | derived | 10th to 90th percentile of global listeners across a sample of up to 300 of the user's artists with at least 3 plays and an MBID, taken evenly down the play-count ranking (sampling only the most played skews the band toward widely listened-to artists) |
| `min_seeds` | default | 8 |
| `support_min` | derived | start at 2; add 1 while the filtered candidate pool exceeds 10x the artists needed; never above 4 |
| `second_level_cap` / `second_level_decay` | default | 100 expansion parents / 0.5 |
| `info_cap` | default | 200 candidates looked up for popularity and tags |
| `tag_index_artists` | default | 1500 most played user-known artists whose tags form the user's tag index |
| `max_per_seed` | default | 3 |
| `loved_threshold` | derived | 75th percentile of per-artist play counts among artists with at least 3 plays |
| `forgotten_min_plays` / `forgotten_silence_months` | default | 50 / 12 |
| `new_window_days` | default | 90 |
| `hit_threshold` / `hit_bonus` | default | 3 plays / 1.5x seed weight |
| `min_data_threshold` | default | 100 user-known artists |
| `response_language` | derived | language of the user's first message; changed on request |
| `playlist_tag` | default | `LB`, unless the profile or the user's playlist log already shows a tag; changed on request |

Rebuild derived parameters when the user asks. Recompute `cluster_tags` at every run that uses path B.

## Request routing

- Default is Discovery. A request for a playlist that does not say whether the artists should be new or already loved runs as Discovery.
- Loved runs only on explicit signals (comfort, familiar, already love, my favorites, a mood from artists the user already likes).
- Forgotten runs only on explicit signals (forgotten, dropped, stopped playing).
- Analysis runs for statistics requests.
- Begin every reply with one line stating the mode that ran, and for Discovery path B the cluster tags that were used. Do not ask which mode the user meant.

## Step 1: user-known set (always first, Discovery and Loved)

- Copy the history files (`monthly.json`, `monthly.meta.json`, `artists.json`, `known_mbids.json`, `top_tracks.json`, and `history.csv` if present) from the persistent store into the working directory and run `python scripts/listenbrainz.py history --store <working dir>`, then copy the results back to the persistent store before doing anything else.
- First build: the script asks ListenBrainz for a full-history export, waits for it (minutes for a long history) and builds every file from it. If a ListenBrainz export zip is already on disk, pass it with `--archive <path>`. Refresh: the script reads only listens newer than `last_ts`.
- Artists whose listens are not linked to MusicBrainz yet get their MBID looked up from their most played track (`--resolve-min-plays`, default 2). Artists without an MBID still count as user-known by name; they only cannot serve as seeds.
- If the refresh fails after retries it exits with code 2 and leaves the files untouched, which feeds the cache rules in "Failure handling".
- User-known set = all artists in `artists.json` (by matching key) and all MBIDs in `known_mbids.json`, plus the self-reported lists, plus every artist in the playlist log (they are not new any more).

## Step 1b: verification of finalists (always, before a playlist is built)

- Every finalist is checked against the whole user-known set by matching key and by MBID. The MBID catches renamed acts, transliterations and spelling variants that name matching misses. `discover` already does this for its own output. For any other list (external pools, a list the user supplies), `scripts/listenbrainz.py verify` takes a JSON list of `{"artist", "track"}` (optionally `"mbid"`) on stdin, looks up missing MBIDs from artist and track, and returns `new` per item.
- A track can be listened to under a compilation curator or label rather than the performing artist. If the curator or label has plays above `loved_threshold` in this user's history, the performing artist may be familiar to them through that release. Prefer another candidate or flag it.
- A finalist whose MBID cannot be found is checked by name only; say in the reply how many finalists were name-checked only.

## Step 1c: minimum-data gate (Discovery)

If the user-known set has fewer than `min_data_threshold` artists, do not run the normal pipeline silently.

1. Say plainly that the history is too thin for the full discovery logic, and that more listening history or seed artists supplied by the user are needed. Invite the seed artists as the one question of the turn.
2. In the same reply, still run a low-confidence similarity search: seeds are the whole user-known list, with no weighting and no tiering, no derived parameters, no own recent-listening cluster. Rank candidates by number of distinct seeds pointing to them, then by summed match. Run Step 1b on the finalists.
3. Label the output "low confidence" and say why.
4. If the user supplies seed artists, run them as a named request (Step 2, path A, artist kind). The low-confidence label stays until the user-known set reaches the threshold.

Forgotten and Loved modes do not use discovery logic. They run on whatever the user-known set contains and state when the pool is thin.

## Step 2: seeds and filter (Discovery)

Two separate paths, chosen by whether the request names anything.

Run `python scripts/listenbrainz.py discover --store <working dir> --needed <n>` for the whole Discovery pipeline. No flag is path B. `--tags a,b` is path A for a genre, scene, theme or mood (you choose the tags, following the mood rule below). `--artist <name>` (with `--artist-track <title>` when the artist is not in the user's history) and `--era <y0-y1>` are the other path A kinds. `--reach wide` or `--reach deep` picks the upper or lower half of the popularity band. It returns JSON: `meta` (path, cluster or tags, second-level use, low-confidence flag, counts, `reserve` candidates) and the verified `tracks`. State the `meta` facts in the first line of the reply.

**Path A: named request.** The user gave a specific artist, genre, era, scene, theme or mood. Use exactly what was given. No cluster filtering is applied to seeds or candidates.

- Artist: seeds are that artist plus its nearest user-known neighbors (similar artists intersected with the user-known set). Candidates need no tag fit.
- Genre, scene, theme or mood word: treat the word as a tag. Seeds are user-known artists in the user's tag index that carry it. If fewer than `min_seeds` match, add user-known artists carrying the tags that co-occur with it most. Candidates must carry the requested tag(s) among their top 8 tags. Tags are MusicBrainz community tags, mostly genres; moods are rarely tagged, so the match can come back empty even though the user means something clear. `discover` then exits with `problem: tag_unused` and lists `user_tags`, the tags present in the user's own index. Choose up to three of them that express the same meaning, run again with those, and name them in the first line of the reply. Ask for another word or a seed artist only if none of them expresses it.
- Era: seeds are the user's top artists by plays inside that period of `monthly.json`. Candidates must still be new. No tag fit.

**Path B: no theme given.** Do not ask. Filter by the user's own recent-listening cluster.

- Build the cluster from `monthly.json` for the last `cluster_window_months` months: weight each artist's top tags (from `tags_cache.json`) by that artist's plays, keep the tags that make up `cluster_tags`.
- Seeds: the `seed_count` top artists by blended weight, where weight = (1 - `recent_weight`) x share of all-time plays + `recent_weight` x share of last-12-month plays. Keep seeds whose top 8 tags intersect the cluster and whose dominant tag has non-zero share in this user's own all-time tag distribution.
- Candidates must have top 8 tags that intersect the cluster and a dominant tag with non-zero share in this user's own all-time tag distribution.
- State to the user which cluster tags were used (first line of the reply).

## Step 3: candidates and scoring (Discovery)

1. For each seed, its similar artists (labs similar-artists). `score[c] += seed_weight x match`. Count `support[c]` = distinct seeds pointing to `c`. Candidates are identified by MBID.
2. Remove every candidate in the user-known set.
3. Require `support >= support_min`.
4. **Second-level expansion.** If fewer eligible candidates remain than the playlist needs, the dense user-known set has absorbed the first level. Expand through the first-level similar artists that are user-known, highest accumulated score first, up to `second_level_cap` parents: fetch the similar artists of each. A second-level candidate's score contribution = parent's score share x match x `second_level_decay`, and its support counts distinct parents. Apply steps 2 and 3 again. Never go deeper than two levels. Say in the reply that second-level similarity was used.
5. Popularity and tags for up to `info_cap` top candidates: read global listeners and tags. Drop candidates outside `band`. If the user asks for more widely listened-to artists, use the upper half of the band. If they ask for deep cuts, use the lower half.
6. Fit check: path A applies the requested-tag check from Step 2; path B applies the cluster check from Step 2.
7. Final score = score x log(support + 1). Take the top N (a 25-30 track playlist needs 20-26 artists).
8. Diversity: at most `max_per_seed` candidates driven mainly by the same single seed, and spread the picks across the candidates' dominant-tag groups instead of one block.
9. Run Step 1b on the finalists. Keep a reserve of extra candidates to replace drops.

## Step 4: tracks and playlist

- One track per artist (two for the top three): the artist's most listened recordings on ListenBrainz, number 1 or 2. Skip remixes, live versions and intros. `discover` returns track 1.
- Order: open with the three strongest matches, keep neighbouring tracks close in tempo and mood, avoid two similar-sounding artists back to back.
- Playlist name: short and specific, no clichés. Format `<Theme> · <playlist_tag> <yyyy-mm>`, in the response language. The connector may shorten it. The description names 3-4 of the user's own artists it was built from.
- Create and fill it with `spotify.py fill` (see "Spotify rules"), then copy `spotify.json` back to the persistent store.
- Reply with a table built from the readback: artist | track | which of the user's artists it is similar to (show the chain for second-level picks) | global listeners. Below it, one line per deviation (other track of the same artist, fallback artist, missing from Spotify). If the connector fallback was used instead, say the playlist is generated and unverified.

## Step 5: feedback loop

- After creating a playlist, append one line to the playlist log: date, name, mode, artists.
- Likes check: ask the user to name the tracks or artists they liked in Spotify, because ListenBrainz does not see likes. Store what they name in the self-reported "heard outside the history" list. Those artists are excluded from every later run and replaced in the current playlist on request. This is the one question of the reply (see "One question per turn").
- On the next run, or when asked what landed, run `scripts/listenbrainz.py recent --since <playlist unix time>`. An artist is a hit at `hit_threshold` or more plays. Report hits and misses.
- Hits become seeds with `hit_bonus`. Artists the user explicitly rejects are excluded for good (stored in the rejected list).
- **Limitation:** this loop detects re-listens only through listens recorded on ListenBrainz. Re-listening that never reaches ListenBrainz is invisible. A "miss" therefore means "no recorded plays", not "not liked", and a miss never triggers an automatic rejection.

## External pools (Discovery, on request)

Runs when the user asks for hidden gems, deep cuts, obscure music, or picks from music communities, critics or forums. Listening-based similarity favors artists that already have listeners; external pools reach artists it rarely surfaces.

- Sources, in order of reliability from this environment:
  - Bandcamp Daily (daily.bandcamp.com): reachable with curl. Article index pages list links; each article embeds players whose `data-player-infos` attribute holds JSON with `artist` and `track_title`. Use the Hidden Gems section and the monthly genre roundups that match the user's cluster tags, last 24 months.
  - Rate Your Music esoteric charts (`/charts/esoteric/album/all-time/g:<genre-slug>/`): the chart that weights rating against popularity, so it lists highly rated albums with few ratings. RYM blocks non-browser clients, so it needs the user's browser extension; without it, skip RYM and say so in one line. Fetch one genre per request; map the user's top cluster tags to RYM genre slugs. Run long fetch loops in the page without awaiting them, then poll, because a single script call times out after about 45 seconds; return results in small chunks, because tool output is truncated.
  - Reddit: its API requires prior approval and limits non-commercial access to moderation, and the browser extension does not open reddit.com. Use web search only, for threads and yearly best-of lists in subreddits that match the cluster; treat it as a minor source.
- Filter every gathered name exactly like Discovery candidates: run `verify` on the list (artist and track, which also finds the MBID), keep the new ones, keep global listeners within the band or its lower half, then intersect each one's similar artists with user-known artists (weight each hit by match x log(1 + user plays)); require at least 3 user-known similar artists. Tag fit is not required. A name with no MBID cannot pass the similarity check and is dropped.
- Store the unused survivors in `external_pool.json`. Reply table adds a source column.

## Mode: Forgotten

Not discovery. Candidates are user-known by definition, so there is no similarity search, no newness check and no cluster filter (the own recent-listening cluster would exclude exactly these artists).

- Pool: artists with at least `forgotten_min_plays` total plays before the silence window and 0 plays in the last `forgotten_silence_months` months, computed from `monthly.json` with no extra API calls beyond the refresh (`scripts/listenbrainz.py forgotten --min-plays <n> --silence-months <n>`, with the profile's values). Remove explicitly rejected artists.
- If the user named an era, genre or scene, apply it as in path A (era from `monthly.json`; tag fit by top 8 tags).
- Rank by historical plays and spread across the eras of the user's history (by each artist's peak year).
- Tracks: the artist's track this user played most, from `top_tracks.json` (`forgotten` returns it).
- Reply table: artist | track | total plays | last played month. Build the playlist as in Step 4, and log it with mode "forgotten".
- "Forgotten" means no recorded listens. Listening that never reached ListenBrainz is invisible (see Limitation).

## Mode: Loved (comfort or mood from already-loved artists)

Not discovery. No similarity search for new artists and no newness check. `python scripts/listenbrainz.py loved --store <working dir> --tags a,b --needed <n>` implements this mode (omit `--tags` when no mood was named).

- Pool: artists with plays at or above `loved_threshold`, plus self-reported liked artists. Remove explicitly rejected artists.
- Mood or theme named: treat the word as a tag and keep pool artists carrying it among their top 8 tags. If the pool is too small, add the tags that co-occur with it across the pool. Apply the same tag-choice rule as in Step 2 when the word itself is barely used as a tag. If the pool is still empty, fall back to the own recent-listening cluster and say so.
- No mood named: use the own recent-listening cluster over the pool, ranked by blended weight, so the playlist mixes long-term favorites with recent rotation.
- Tracks: the user's own most-played tracks for those artists (`top_tracks.json`), one or two per artist, no duplicates.
- Reply table: artist | track | user's plays. Build the playlist as in Step 4, and log it with mode "loved".

## Opt-in: time-pattern personalization

Off by default (`features.time_patterns.enabled = false` in the profile). It starts only when the user explicitly asks for it. It is never offered in a routine reply. If the user asks what the skill can do, it may be mentioned in one line.

- Enabling: rebuild the history with `history --keep-csv` from a fresh export (move `monthly.json` aside first, or pass a saved export with `--archive`). It writes `history.csv` (ts, date_utc, artist, album, track) to the store; every later `history` refresh appends new listens to it.
- Use: only when a request names a time-of-day or day-of-week context, or explicitly asks for pattern-based personalization. Compute the tag mass of the user's own plays in that slot (in the user's timezone) and use it as the filter in place of the path B cluster, in Discovery or Loved mode. Say that it was used.
- If the feature is off and a request names a time context, treat the words as a theme (path A, tag-based) and use no history.
- Disabling: stop using the history on request. Delete `history.csv` only if the user asks.

## Analysis

- One-off per-listen analyses (hour of day, weekday) need the full history. If the feature above is not enabled, hold the history in scratch only and do not persist it.
- Patterns:
  - Eras: top 5 artists per year, and the year each artist first appeared.
  - Dropped: the Forgotten pool definition above.
  - New: artists whose first listen falls within the last `new_window_days` days.
  - Time: plays by hour and weekday, in the user's timezone from the profile.
  - Shift: `3month` against `overall`.
- Do the analysis in pandas, not by paging through the conversation.
- If the profile lists a published timeline artifact, update it by URL after refreshing `monthly.json`.
- Long analysis or visuals go into an HTML artifact. Load the dataviz and artifact-design skills first if available.

## Failure handling

**ListenBrainz.** Retry HTTP 429 (waiting as long as `X-RateLimit-Reset-In` or `Retry-After` says, up to 60 seconds), HTTP 5xx and network timeouts up to 3 times with growing waits. Do not retry other 4xx: 401 means the token is wrong or was reset (ask for it again as in First run), 404 means the user or item does not exist. After retries are exhausted:

- History refresh fails and a cached copy exists: continue with the cache, state its last refresh date once. If no cache exists, stop. A partial user-known set would label heard artists as new.
- The first-build export fails or is not ready within an hour: stop, say so, and offer to try again later. ListenBrainz queues exports, and a busy day can delay them.
- Similarity, tag or popularity calls fail for some seeds or candidates: continue with the partial data only if enough verified candidates remain to fill the playlist. Say which seeds failed in one line. Otherwise stop and report.
- Track lookup fails for an artist: drop the artist and use a reserve candidate.
- A write to the persistent store fails: continue the task, and say the cache will not persist.
- Any stop: say what failed, what had completed, and whether the cache is intact. No silent fallbacks.

**Spotify.**

- `spotify.py` token error (`not_authorized`, or `invalid_grant` on refresh, usually after 6 months or a lost `spotify.json`): send a fresh `auth-url` link and ask the user to approve again. Deliver the track table meanwhile.
- `fill` exits 2 or `readback_matches` is false: run `read`, report what the playlist actually holds, and fix it with another `fill --playlist <id>` (it replaces the contents, so a repeat is safe). Never create a second playlist for the same list.
- Connector fallback: `generate_playlist` errors or returns no URI → report it, deliver the table, do not retry automatically. `save_to_library` fails → retry once, then give the URI. Connector unavailable → deliver the table.

## One question per turn

- A reply contains at most one question. A simple playlist request is answered with the playlist: no onboarding, no settings questions, no mode questions.
- Unspecified details are defaulted silently and stated in one line (mode, cluster, language).
- If several questions are possible, the order is: (1) missing information the task cannot run without (the token, an unusable tag word, seed artists for the minimum-data gate), (2) the Step 5 likes check after a delivered Discovery playlist, (3) nothing else.
- A reply carries at most one of: a likes check, an opt-in offer, a taste-shift report. The others wait for a later turn, or for the user to ask. An offer the user declined is not repeated.

## Output

- Reply in `response_language` from the profile. It is a per-user setting. The user can change it at any time, and the change is saved to the profile.
- Tables for track lists. Follow the user's own preferences on tone and length.

## Changelog

- v1.0 (2026-11-30): Last.fm put its API behind a paid Pro subscription from 1 December 2026, so every Last.fm call is gone. History, tags, popularity, similar artists and top recordings now come from ListenBrainz and MusicBrainz data (`scripts/listenbrainz.py`, replacing `scripts/lastfm.py`). The only credential is the user's ListenBrainz token. History is built once from a ListenBrainz export and refreshed incrementally. Newness is checked locally against the full history by matching key and MBID instead of per-artist play-count calls. Tag requests use the user's own tag index; related tags come from co-occurrence. First-run instructions now cover moving Last.fm history to ListenBrainz, and a migration path covers stores built by the old version.
- v0.1: access and methods.
- v0.2: discovery pipeline (user-known set, seeds, similarity scoring, support threshold, popularity band), Spotify playlists, feedback loop.
- v0.3: Last.fm does not see Spotify likes. Added per-finalist checks, self-reported lists, the real Spotify connector limits (generative playlists, mandatory save to library).
- v0.9 (2026-11-17): the connector's `generate_playlist` produced an empty playlist for a list of rare artists, and no connector tool could read or fix it. Playlists now go through the Spotify Web API (`scripts/spotify.py`, PKCE, user's own app) with exact track lists and readback. Persistent store moved to a Drive folder with write-new-then-trash updates, because the rotating Spotify refresh token must persist. Added External pools (Bandcamp Daily, RYM esoteric charts, Reddit via web search) for hidden-gem requests.
- v0.8 (2026-10-06): `lastfm.py` honours Retry-After on HTTP 429, adds jitter to backoff, retries HTTP 5xx, and stops at once on other 4xx and non-transient Last.fm codes. Unit tests in `tests/`.
- v0.7 (2026-10-06): renamed to Unheard. First-run onboarding for non-technical users: plain-language guide to getting a Last.fm API key, `setup` command that validates and saves credentials, specific fixes for each setup error.
- v0.6 (2026-10-06): after the first live playlist, Spotify added a known artist (not in the requested list). Rules now say the verified table is the deliverable, claims about playlist contents are forbidden, and the reply must warn that known artists may appear.
- v0.5 (2026-10-06): trigger-oriented description, bundled `scripts/lastfm.py` (cache build and refresh, profile build, Discovery, Loved, Forgotten, finalist verification), `evals/evals.json` with three test prompts. Fixes from the first test run: mood words that are barely used as Last.fm tags are mapped to up to three populated tags, and the popularity band is sampled across all of the user's artists with at least 3 plays instead of only the most played.
- v0.4 (2026-10-06): full rewrite. User-agnostic: history range derived from the registration date, all personal values moved to an auto-built profile, caches persisted outside scratch. Filter split into path A (named request) and path B (own recent-listening cluster). Spotify limited to `generate_playlist` and `save_to_library`. Added Forgotten and Loved modes, second-level similarity, minimum-data gate, failure handling, one-question rule, per-user response language, opt-in time-pattern personalization, and the scrobble-only limitation on the feedback loop.