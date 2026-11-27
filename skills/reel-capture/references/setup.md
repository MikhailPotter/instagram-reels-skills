# Local setup

From the installed skill directory, check what this computer can run. This command checks locally and returns 0 when the requested setup is ready.

```sh
python3 scripts/setup.py doctor
```

For a specific OCR language, pass the same option to doctor and install, for example `--ocr-language rus+eng`. The output lists the usable languages and identifies missing packs. Automatic OCR uses the language selection from the capture pipeline.

## Prepare this computer

1. Start with Python 3.11 or newer and venv support. Python 3.12 is the tested speech setup. If Python is missing, install it through your OS package manager. On macOS with Homebrew, use `brew install python@3.12` and invoke the setup script with `python3.12`. On Debian/Ubuntu, install `python3` and the matching `python3-venv` package for a supported version.
2. Check the proposed system packages. FFmpeg includes ffprobe. Tesseract needs language data for the text you want to read. Homebrew supplies extra languages through `tesseract-lang`. Debian and Ubuntu package them separately, for example `tesseract-ocr-rus`.
3. Run install as your normal user. Add `--system` to let setup install the missing media tools and OCR packs with Homebrew or apt. On Debian and Ubuntu, apt may prompt for administrator credentials. With another package manager, install the listed dependencies first. Setup then creates or reuses the shared Python environment, installs the Instagram extractor and prepares speech on supported hardware.

```sh
python3 scripts/setup.py install --system
```

On Apple Silicon the first full installation can fetch about 2.51 GB of [Parakeet Ultra model files](https://huggingface.co/ramakairi/parakeet-ultra-mlx), plus Python packages. To prepare video, statistics, frames and OCR now and defer speech, run `python3 scripts/setup.py install --core-only`. Run the full install later to add speech. On Linux and Intel Macs the same install command prepares the available stages and reports the Apple Silicon requirement for this speech backend.

The environment lives at `~/.local/share/instagram-reels-skills/venv`. All projects and agent installations reuse it. The model stays in the Hugging Face cache. Setup checks the pinned revision locally before downloading. Reel processing uses the cached model offline. Repeat the same install command after an interrupted setup. The final output reports readiness for the options you requested.

If you already use a separate Python environment for speech, set `REEL_ARCHIVE_ASR_PYTHON` to its absolute Python executable. Setup checks its speech packages and uses its model cache. It installs Python packages only into the managed environment. For an explicitly chosen local MLX model, pass `--model /path/to/model` when capturing a Reel. Doctor checks the default Parakeet Ultra model.
