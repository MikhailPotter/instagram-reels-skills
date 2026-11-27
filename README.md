# Instagram Reels Skills

Archive an Instagram Reel as a folder you can open, search and use again. The [archive-reel skill](skills/archive-reel/SKILL.md) saves the video, available statistics, speech and screen subtitles, timestamped frames and an English index. Recognition runs on your computer.

## Install

Clone this repository with an account that has access. Place or symlink the entire `skills/archive-reel` directory in your agent's skills directory. The skill works with agents that support the [Agent Skills format](https://agentskills.io/specification). Its CLI also works independently.

```sh
git clone git@github.com:MikhailPotter/instagram-reels-skills.git
cd instagram-reels-skills
```

For example, to install in a user's skills directory:

```sh
mkdir -p ~/.agents/skills
ln -s "$PWD/skills/archive-reel" ~/.agents/skills/archive-reel
```

Use Python 3.11 or newer on macOS or Linux, plus FFmpeg (including ffprobe), yt-dlp and Tesseract. The default speech setup uses Apple Silicon, Python 3.12 and Parakeet Ultra. Follow the [local setup guide](skills/archive-reel/references/setup.md) to install the dependencies and cache the model once. A missing speech model or OCR language is reported on the card.

## Archive a Reel

In your project, ask your agent:

> Archive this Instagram Reel. Save the video, its statistics, subtitles and key frames.

Include the Reel URL. The first time, choose the project archive or the shared archive. If the chosen archive already exists, its name is reused. When creating one, choose `video_archive` or enter a different folder name. The next request in the same project remembers the choice.

On a repeat request, the skill shows the saved statistics and their observation time. You can keep them or fetch a new snapshot. Unavailable metrics stay distinguishable from zero. A project archive is isolated from the shared archive.

### From the command line

```sh
python3 skills/archive-reel/scripts/archive_reel.py 'https://www.instagram.com/reel/SHORTCODE/' --project /path/to/project
```

The command prints a JSON receipt. A `needs_input` receipt identifies the decision to take. Repeat the command with the choice. For example, use `--scope project` and, when asked for a new name, `--name video_archive`. On a repeat request, use `--stats saved` or `--stats refresh`. You can supply choices together when you already know them. Use the Python environment prepared during [setup](skills/archive-reel/references/setup.md).

## What you get

```text
video_archive/
  @author/
    SHORTCODE/
      index.md
      manifest.json
      publication.json
      statistics.json
      media.mp4
      speech/speech.srt
      visual/screen-captions.srt
      visual/on-screen-text.json
      visual/contact-sheet.jpg
      visual/frames/
```

Open **index.md** to read the original caption, see the latest counts, inspect subtitles and jump to key frames. **manifest.json** names the actual media and generated files, their stages and statuses. The original media container and availability of individual outputs vary by Reel. A Reel with an unresolved author goes into `unknown-author/` and moves when a subsequent lookup identifies the author.

Speech subtitles preserve the spoken language. A separate visual pass attempts to recover burned-in captions and other on-screen text across the timeline. Its timestamps depend on sampling, and stylized captions can be missed or misclassified. Public statistics depend on what Instagram exposes. Sign-in uses only an explicitly supplied session. See the [archive format and CLI receipts](skills/archive-reel/references/archive.md).

## Development

Run the offline suite from the repository root. Media tests use synthetic clips. The standalone skill, its Python helpers and its references live together under `skills/archive-reel/`.

```sh
python3 -m unittest discover -s tests -v
```
