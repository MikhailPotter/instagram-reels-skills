# Instagram Reels Skills

[Reel Capture](skills/reel-capture/SKILL.md) turns an Instagram Reel link into a local folder with the video, available statistics, original-language subtitles and timestamped frames. Open its index to read the caption, inspect the frames and see which metrics Instagram returned.

## Install

Install Reel Capture with the [Skills CLI](https://github.com/vercel-labs/skills). You need Node.js 22.20 or later and a GitHub account with access to this private repository. Use your existing Git credentials, GitHub CLI login or SSH key.

```sh
npx skills add MikhailPotter/instagram-reels-skills -g --skill reel-capture
```

Choose your coding agent in the installer. For a project-only install, run the command in the project directory and omit `-g`. To update, run the same install command again.

If you previously linked `archive-reel` manually, remove the old link from your agent's skills directory after installing Reel Capture. Your existing Reel folders and saved archive choice work with the new name.

### First use

Ask your agent **“Set up Reel Capture on this computer”**, or send your first Reel link. The agent checks the local tools, reports missing dependencies and can finish setup for you. If you need a particular OCR language, include it in the request.

Video, statistics, frames and OCR work on macOS and Linux. On Apple Silicon, setup can also prepare original-language speech transcription with Parakeet Ultra. Its model files are about 2.51 GB and are downloaded once. You can defer speech and add it later. For terminal commands and supported platforms, see [local setup](skills/reel-capture/references/setup.md).

## Capture a Reel

In your project, ask your agent:

> Capture this Instagram Reel. Save the video, its statistics, subtitles and key frames.

Include the Reel URL. The first time, choose the project archive or the shared archive. If the chosen archive already exists, its name is reused. When creating one, choose `video_archive` or enter a different folder name. The next request in the same project remembers the choice.

On a repeat request, the skill shows the saved statistics and their observation time. You can keep them or fetch a new snapshot. Unavailable metrics stay distinguishable from zero. A project archive is isolated from the shared archive.

### From the command line

Run the CLI from the skill directory printed by the installer.

```sh
~/.local/share/instagram-reels-skills/venv/bin/python scripts/archive_reel.py 'https://www.instagram.com/reel/SHORTCODE/' --project /path/to/project
```

The command prints a JSON receipt. A `needs_input` receipt identifies the decision to take. Repeat the command with the choice. For example, use `--scope project` and, when asked for a new name, `--name video_archive`. On a repeat request, use `--stats saved` or `--stats refresh`. You can supply choices together when you already know them. Use the Python environment prepared during [setup](skills/reel-capture/references/setup.md).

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

Speech subtitles preserve the spoken language. A separate visual pass attempts to recover burned-in captions and other on-screen text across the timeline. Its timestamps depend on sampling, and stylized captions can be missed or misclassified. Public statistics depend on what Instagram exposes. Sign-in uses only an explicitly supplied session. See the [archive format and CLI receipts](skills/reel-capture/references/archive.md).

## Development

The shared workflow installs Reel Capture into the shared skills directory of an empty project and starts its CLI. It also checks each skill's metadata and local Markdown links, and runs the offline tests on Linux with Python 3.11 and 3.12. To run the Python checks locally, use a development environment with FFmpeg, Tesseract English data and Poppler installed. Media tests generate synthetic clips.

```sh
python -m pip install yt-dlp PyYAML markdown-it-py
python scripts/check_skills.py
python -m unittest discover -s tests -v
```

To exercise real speech inference on Apple Silicon, complete [local setup](skills/reel-capture/references/setup.md), then run this from the repository root:

```sh
~/.local/share/instagram-reels-skills/venv/bin/python scripts/check_parakeet.py
```

The smoke test synthesizes a short phrase with the local macOS Samantha voice and checks the words, subtitle timing and pinned Parakeet Ultra revision. In GitHub Actions, run **Checks** manually on the default branch and select **Run offline Parakeet Ultra inference**. The job uses a self-hosted Apple Silicon Mac labeled `parakeet-ultra`. Prepare its FFmpeg, voice and model cache as above and set the repository Actions variable `PARAKEET_PYTHON` to the absolute path of its prepared Python environment outside the checkout.
