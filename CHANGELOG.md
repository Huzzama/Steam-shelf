# Changelog

## [1.2.0] - 2026-11-29

### Disc art: a picture on the burned side of the disc
- New **Disc art** tab: put the game and a picture on the same disc. The picture
  is drawn by the data itself and shows in shades on the burned side, best with
  light at an angle.
- Layer editor: add the game's cover or any image, drag, resize (mouse wheel or
  slider), rotate, opacity, order, show/hide, dark or light background. Design in
  colour and check the **On disc** view, in up to 4 tones (smooth, no grain).
  Each game keeps its design.
- **Disc type** presets measured by the Disc Image Studio community (Ritek,
  Verbatim, Philips DVD±R/RW, CD-R), picked automatically from the disc in the
  drive. Thanks to them for sharing their measurements.
- Optional calibration for other discs: tone test, sweep discs and a spokes
  photo, measured on a photo in the app.
- "Stop drawing at": for cheap discs whose outer edge refuses to be written.
- DVDs on Linux and Windows (Windows: experimental); CDs on Linux (needs cdrdao).
- **Game discs are now left open**, so a picture can be added later to the same
  disc from the Disc art tab. Discs burned with older versions were closed and
  can't take a picture; the tab offers a new copy of the game on a blank disc
  (same disc identity, the old disc keeps working).
- A Steam Shelf disc made on another PC is added to this shelf (with its cover)
  when it goes in.

### Colour themes
- Settings → Theme: 15 presets (Violet Night, Cyberpunk, Forest, Ocean, Sakura,
  Noir, Daylight, Paper…) or your own accent and background, with a preview.
  Shared with Steam Curator and Steam Grunge Editor: pick it once, all three change.

### Other
- MIT license; TRADEMARKS.md (the PimpMySteam names and logos are not covered).

## [1.1.0] - 2026-11-03

- Linux, any distro: `curl -fsSL https://raw.githubusercontent.com/Huzzama/Steam-Shelf/main/install.sh | sh`
  installs the latest AppImage for your user with an app-menu entry (run again to update).
- Linux: the AppImage could not talk to PimpMySteam or SteamGridDB on Arch,
  Fedora or the Steam Deck ("offline" when saving a token) — the bundled OpenSSL
  looked for certificates where Ubuntu keeps them. Every https call now uses the
  certificate bundle shipped inside the app (certifi).
- Linux: no more `xkbcommon: ERROR: … unrecognized keysym` lines when a text
  field gets focus (the AppImage now uses the system's keyboard library), and
  no `OpenType support missing for "Inter"` warning.
- Discs burned on Windows are now read on Linux (ISO 9660 level-1 names were
  only looked up in the primary descriptor; the Joliet tree is used first).
- Settings → About: the version and **Check for updates** (GitHub releases),
  with a direct download for this OS when a newer version exists.

## [1.0.0] - 2026-10-06

First release. Windows and Linux.

- Burn one CD/DVD per game you own on Steam; put the disc in and the game starts
  (or its store page opens). A countdown card first, cancel if you want.
- Never launches a game at boot or wake-up: only a disc *inserted* while the PC is on.
- Game mode (background agent, starts when you log in) and burner mode (the
  window is open: discs are left alone).
- Test with a virtual disc, without burning anything. "Simulate the disc going in".
- Burning: IMAPI2 on Windows (what Explorer uses), xorriso on Linux. Erase and
  reuse rewritable discs; point any disc to another game.
- Third-party games (GOG, Epic, emulators…): add them to Steam, then burn them
  like any other.
- Steam Family: members' games count as yours to burn, tagged on the profile.
- Covers: your own art in Steam (Grunge Editor) first, Steam's library cache,
  Steam's official art; SteamGridDB (your key) for third-party games.
- Your Steam Shelf on your pimpmysteam.com profile: every game that reached a
  disc, with your own covers (60 per account; Ko-fi supporters: unlimited).
  Free accounts show 100 games; you pick which.
- Steam opens the game on the desktop or in Big Picture (Settings).
- 26 languages.
