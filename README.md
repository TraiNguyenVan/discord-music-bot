# Discord Music Bot

Play YouTube tracks and playlists in Discord voice channels, with a shared queue you can control from Discord or your browser.

![Desktop web picker showing the current song, YouTube search results, and the shared Up next queue](docs/media/web-picker.webp)

*Web picker with demo tracks.*

## Play music in Discord

Join a voice channel and run `/music`. Use **Add** for a song name, YouTube video link, or playlist link. The same panel lets you pause, skip, shuffle, loop, and adjust the volume.

```mermaid
flowchart LR
    Panel["Open /music"] --> Add["Add a song or playlist"]
    Panel --> Picker["Open Web picker"]
    Picker --> Search["Search, preview, and add"]
    Add --> Queue["Shared queue"]
    Search --> Queue
    Queue --> Voice["Play in Discord voice"]
```

## Find music in the browser

Open **Web picker** from the Discord panel to search YouTube, preview tracks, and add them to the shared queue. The browser player shows what's playing in Discord and gives you playback controls.

## Keep the queue going

Your picks play before autoplay suggestions. Choose **Chill**, **Normal**, or **Marathon** to set how many suggestions stay queued. Use **Nothing like this** to skip the current track and filter its uploader from autoplay for the rest of the session.

<img src="docs/media/mobile-queue.webp" width="390" alt="Mobile Up next panel showing listener picks above an autoplay suggestion and the Chill, Normal, and Marathon controls">

*Mobile queue with demo tracks.*

[How autoplay recommendations work](docs/RECOMMENDER.md)
