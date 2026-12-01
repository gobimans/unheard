# Unheard

A Claude skill that finds artists you have never played, using your own listening history instead of Spotify's recommendations.

Spotify recommends what it thinks you like. After years of scrobbling that mostly means more of what you already know. Unheard reads your whole history on [ListenBrainz](https://listenbrainz.org), takes the artists you actually play, looks at who is similar, and throws out everyone you have ever played. Each remaining artist is checked once more against your full history before it reaches you.

**Moved off Last.fm.** From 1 December 2026 the Last.fm API only works with a paid Pro subscription. Unheard now runs entirely on ListenBrainz, the free and open listening service of the MetaBrainz Foundation. You can keep scrobbling to Last.fm as before; ListenBrainz imports your Last.fm history and keeps it in sync, or records your Spotify plays directly.

## What you can ask

- "Find me something new to listen to." New artists you have never scrobbled, close to what you play these days.
- "Something new like Massive Attack" or "new 90s hip-hop for me". The same, around a theme you name.
- "Artists I used to play all the time and dropped." Artists with 50+ plays and nothing in the last 12 months.
- "A cozy playlist, only stuff I already love." A mood playlist from your own favourites.
- "My top artists by year." Statistics from your history.

You get a table: artist, track, which of your artists it is similar to, and how many listeners it has on ListenBrainz. If Spotify is connected, Claude also creates the playlist in your Spotify library.

## Setup

You need a ListenBrainz account with some listening history (free; your Last.fm history can be imported). Spotify is optional.

### Step 1. Turn on code execution in Claude

The skill runs a small script, so Claude needs permission to run code.

1. Open [claude.ai](https://claude.ai) and go to **Settings → Capabilities**.
2. Turn on **Code execution and file creation**.

On a Team or Enterprise plan, an admin does this in **Organization settings**.

### Step 2. Add the skill to Claude

1. Download [unheard.zip](https://github.com/gobimans/unheard/raw/main/unheard.zip). Do not unzip it.
2. In Claude, open **Customize → Skills** ([claude.ai/customize/skills](https://claude.ai/customize/skills)).
3. Press **+**, then **Create skill**, then **Upload a skill**.
4. Choose `unheard.zip`.

### Step 3. Connect Spotify (optional)

Without Spotify you still get the list of artists and tracks. With it, Claude also makes the playlist for you.

1. In Claude's settings, open **Connectors**.
2. Find **Spotify**, press **Connect** and log in to your Spotify account.

Spotify's playlist generator needs a Spotify Premium account.

### Step 4. Put your history on ListenBrainz and copy your token

1. Create an account at [listenbrainz.org](https://listenbrainz.org). It signs you in with a free MusicBrainz account.
2. Open **Settings → Connect services**.
   - Years of Last.fm scrobbles? Connect **Last.FM** with your username. ListenBrainz copies the whole history and keeps adding new scrobbles. A long history can take a few hours to arrive.
   - Listen in Spotify? Connect **Spotify** to record new plays directly.
   - Connect only one of the two for new listening, otherwise every play is counted twice.
3. Open **Settings → User settings** ([listenbrainz.org/settings](https://listenbrainz.org/settings)) and copy your **User token**. It is 36 letters, digits and dashes. Keep it private.

### Step 5. Ask for music

Start a new chat and write something like "find me something new to listen to".

The first time, Claude asks for your ListenBrainz token. Paste it in. Claude checks it, then asks ListenBrainz for a copy of your history. A long history takes a few minutes, and only the first time. After that it remembers you.

## If something goes wrong

- **"This is not a user token."** Copy the line labelled User token in ListenBrainz settings.
- **"ListenBrainz does not recognise the token."** It may have been reset. Copy it again from [listenbrainz.org/settings](https://listenbrainz.org/settings).
- **"No listens yet."** Your import is probably still running. Wait until the listen count on your ListenBrainz profile stops growing.
- **"ListenBrainz cannot be reached."** The place where Claude runs code has no internet access to ListenBrainz. This depends on your Claude plan and settings. Use Claude Code (below) instead.
- **Claude doesn't use the skill.** Mention ListenBrainz, Last.fm or your listening history in the message, or check that the skill is turned on in Customize → Skills.

## Claude Code

If you use Claude Code in a terminal:

```
git clone https://github.com/gobimans/unheard
cp -r unheard/unheard ~/.claude/skills/
```

Then ask Claude for music as in Step 5. You can also put the token in your environment instead of pasting it in chat:

```
export LISTENBRAINZ_TOKEN=your_token
```

## Exact Spotify playlists

Claude's Spotify connector builds playlists from a description: it can swap or drop tracks, and for rare artists it can leave the playlist empty. So the skill writes playlists through the Spotify Web API with your own Spotify app (`unheard/scripts/spotify.py`). The track list is exact, and the skill reads the playlist back to check it.

One-time setup, which Claude walks you through on first run:

1. [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) → Create app. Redirect URI `http://127.0.0.1:8888/callback`, API: Web API. Copy the Client ID (no secret needed).
2. Paste the Client ID to Claude, open the link it sends, press Agree, and paste back the address of the page that fails to load.

Spotify's rules for such apps: the owner needs Premium, up to 5 users, and the approval has to be renewed every 6 months. Without Premium the skill falls back to the connector and says the playlist is approximate.

Running locally in Claude Code with a browser on the same machine? `contrib/spotify_export.py` does the same from a terminal:

```
python3 unheard/scripts/listenbrainz.py discover --store DIR --needed 24 | python3 contrib/spotify_export.py --store DIR --name "Unheard"
```

## Tests

```
python3 -m unittest discover -s tests -v
```

## Good to know

- **ListenBrainz only sees what reaches it.** If you heard an artist somewhere that is not connected, the skill thinks you never heard them. Tell Claude which artists you already knew and they are excluded next time.
- **Tracks missing from Spotify.** Some artists Unheard finds are not on Spotify. The skill then takes another track by the same artist or a reserve artist that passed the same checks, and lists every such swap under the table.
- **Where your data goes.** Your history is saved as files in a folder named `unheard` (in your connected cloud drive or on your computer, if Claude has access to one), so it is not downloaded again each time. Nothing is sent anywhere except ListenBrainz and, for playlists, Spotify.
- **Where the data comes from.** Your listens, MusicBrainz tags, popularity counts and the similar-artists dataset, all from ListenBrainz. Popularity counts are ListenBrainz users, a smaller number than Last.fm listeners used to show.
- **Tested** on one account with 19 years of history (about 166,000 listens and 17,900 artists). Accounts with fewer than 100 artists get a simpler mode with a warning.

## Files

- `unheard/SKILL.md`: the instructions Claude follows.
- `unheard/scripts/listenbrainz.py`: the ListenBrainz script (no extra packages needed).
- `unheard/scripts/spotify.py`: writes exact playlists through your own Spotify app.
- `unheard/evals/evals.json`: test prompts used to check the skill.
- `unheard.zip`: the same folder, packed for uploading to Claude.
- `contrib/spotify_export.py`: optional exact-playlist export (see above).
- `tests/`: unit tests, standard library only.
