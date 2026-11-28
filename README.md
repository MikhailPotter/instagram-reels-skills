# Instagram Reels Skills

[Reel Capture](skills/reel-capture/SKILL.md) archives a Reel with its video, available statistics, original-language subtitles and timestamped frames. [Reel Breakdown](skills/reel-breakdown/SKILL.md) analyzes one Reel or time range. [Profile Review](skills/profile-review/SKILL.md) compares publications and saves dated reports, and [Reels Settings](skills/reels-settings/SKILL.md) manages archive and analysis preferences. [Video Review](skills/video-review/SKILL.md) prepares a local video or supported URL for review with timestamped frames, subtitles and optional OCR.

## Install

Install all five skills with the [Skills CLI](https://github.com/vercel-labs/skills). You need Node.js 22.20 or later and a GitHub account with access to this private repository. Use your existing Git credentials, GitHub CLI login or SSH key.

```sh
npx skills add MikhailPotter/instagram-reels-skills -g --skill reel-capture reel-breakdown reels-settings profile-review video-review
```

For the four Instagram workflows, omit `video-review` from the list. Video Review can also be installed on its own with `--skill video-review`. For Capture alone, use `--skill reel-capture`. Profile Review uses Breakdown and Settings. All three use the archive helpers bundled with Capture. Choose your coding agent in the installer. For a project-only install, run the command in the project directory and omit `-g`. To update, run the same install command again.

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

## Analyze a Reel

Ask “Analyze the hook and editing from 0:08 to 0:15,” or “Break down this Reel” to choose several directions. [Reel Breakdown](skills/reel-breakdown/SKILL.md) checks the selected archive, captures missing Reels and saves each new report under the Reel’s `analysis/` folder. An explicit fresh analysis starts from the source material. For a previous report, choose whether to reuse or redo it.

Use the current agent or run **Gemma 4 E4B** locally on Apple Silicon. The optional 6.15 GB download includes the vision and audio projector. The local runner uses the original video and a separate audio pass for relevant questions. [Local model setup](skills/reel-breakdown/local.md)

Ask [Reels Settings](skills/reels-settings/SKILL.md) “Which archive and analysis settings am I using?” or “Always use detailed local analysis in this project.” It shows effective values and their origins. Changing archives leaves previous files in place.

## Review a profile

Ask “Review @username for the last month. Show statistics for all posts and Reels, analyze ten Reels, and look at both grids.” [Profile Review](skills/profile-review/SKILL.md) asks which sections and period to cover, inventories publications before sampling, and saves a dated report with linked details in the chosen archive. It accepts a public profile URL or handle, saved captures, and optional owner-provided Insights. Grid order comes from the displayed tab or a screenshot.

The optional public catalog and carousel downloader uses Instaloader. Install it in the Capture environment with `~/.local/share/instagram-reels-skills/venv/bin/python -m pip install 'instaloader>=4.14,<5'`. Archive, browser-assisted and statistics-only workflows can use the review helper without this package.

Choose the publication analyst and profile reviewer independently in Reels Settings. For example, analyze Reels and carousel slides locally with Gemma and have the current agent synthesize their reports. You also choose which role checks disputed evidence.

## Development

The [Linux CPU prototype](prototypes/linux-cpu/README.md) runs a local clip through whisper.cpp and Gemma in Docker. The [portability notes](docs/local-model-portability.md) compare runtime choices and describe the remaining validation.

The shared workflow installs the suite into the shared skills directory of an empty project and starts the command-line helpers. It also checks each skill's metadata and local Markdown links, and runs the offline tests on Linux with Python 3.11 and 3.12. To run the Python checks locally, use a development environment with FFmpeg, Tesseract English data and Poppler installed. Media tests generate synthetic clips.

```sh
python -m pip install yt-dlp PyYAML markdown-it-py 'instaloader>=4.14,<5'
python scripts/check_skills.py
python -m unittest discover -s tests -v
```

To exercise real speech inference on Apple Silicon, complete [local setup](skills/reel-capture/references/setup.md), then run this from the repository root:

```sh
~/.local/share/instagram-reels-skills/venv/bin/python scripts/check_parakeet.py
```

The smoke test synthesizes a short phrase with the local macOS Samantha voice and checks the words, subtitle timing and pinned Parakeet Ultra revision. In GitHub Actions, run **Checks** manually on the default branch and select **Run offline Parakeet Ultra inference**. The job uses a self-hosted Apple Silicon Mac labeled `parakeet-ultra`. Prepare its FFmpeg, voice and model cache as above and set the repository Actions variable `PARAKEET_PYTHON` to the absolute path of its prepared Python environment outside the checkout.
