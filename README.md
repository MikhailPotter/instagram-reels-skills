# Instagram Reels Skills

Archive an Instagram Reel as a folder you can open, search and use again. The [archive-reel skill](skills/archive-reel/SKILL.md) saves the video, available statistics, speech and screen subtitles, timestamped frames and an English index. Recognition runs on your computer.

## Install

Clone this repository with an account that has access. Each folder under `skills/` is a portable [Agent Skills](https://agentskills.io/specification) package with its own `SKILL.md`. The CLI also runs directly.

```sh
git clone git@github.com:MikhailPotter/instagram-reels-skills.git
cd instagram-reels-skills
```

Use the skills directory configured for your agent. For agents that read the shared user directory, run:

```sh
mkdir -p ~/.agents/skills
ln -s "$PWD/skills/archive-reel" ~/.agents/skills/
```

For a project-only installation, link the whole skill folder into the project's skills directory. Updates to this checkout reach each linked installation.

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

The shared workflow checks every skill's frontmatter, directory name and local Markdown links. It also runs the offline suite on Linux with Python 3.11 and 3.12. To run both checks locally, use a development environment with FFmpeg, Tesseract English data and Poppler installed. Media tests generate synthetic clips.

```sh
python -m pip install yt-dlp PyYAML markdown-it-py
python scripts/check_skills.py
python -m unittest discover -s tests -v
```

To exercise real speech inference on Apple Silicon, follow the [speech setup](skills/archive-reel/references/setup.md#speech-on-apple-silicon) once, then run this from the repository root:

```sh
skills/archive-reel/.venv/bin/python scripts/check_parakeet.py
```

The smoke test synthesizes a short phrase with the local macOS Samantha voice and checks the words, subtitle timing and pinned Parakeet Ultra revision. In GitHub Actions, run **Checks** manually on the default branch and select **Run offline Parakeet Ultra inference**. The job uses a self-hosted Apple Silicon Mac labeled `parakeet-ultra`. Prepare its FFmpeg, voice and model cache as above and set the repository Actions variable `PARAKEET_PYTHON` to the absolute path of its prepared Python environment outside the checkout.
