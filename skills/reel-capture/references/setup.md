# Local setup

Install FFmpeg and Tesseract with the language data used in your videos. On macOS, Homebrew provides `ffmpeg`, `tesseract` and `tesseract-lang`. On Ubuntu, the corresponding packages include `ffmpeg`, `tesseract-ocr` and, for example, `tesseract-ocr-rus`. Use `tesseract --list-langs` to see installed languages.

Create the runtime once per computer. Keeping it outside the installed skill directory lets project and global installations reuse it across updates.

```sh
python3.12 -m venv ~/.local/share/instagram-reels-skills/venv
~/.local/share/instagram-reels-skills/venv/bin/python -m pip install yt-dlp
```

## Speech on Apple Silicon

The default model is [Parakeet Ultra for MLX](https://huggingface.co/ramakairi/parakeet-ultra-mlx). This is a conversion of [Moondream Parakeet Ultra](https://huggingface.co/moondream/parakeet-ultra). Install the local runtime and cache the tested model weights once. The command below downloads the pinned revision from Hugging Face.

```sh
~/.local/share/instagram-reels-skills/venv/bin/python -m pip install 'parakeet-mlx==0.5.2' 'py3langid==0.4.0' huggingface_hub
~/.local/share/instagram-reels-skills/venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('ramakairi/parakeet-ultra-mlx', revision='1cdea4c056d9a50eea95b8834f1dcd843f0cf8f3', allow_patterns=['config.json','*.safetensors','*.model','*.vocab','*.txt'])"
```

Use the skill's Python for the CLI or set `REEL_ARCHIVE_ASR_PYTHON` to the absolute path of a separate Python with this runtime. For a different local MLX model, pass `--model /path/to/model`. Original-language speech support depends on the model. On machines without the MLX backend the remaining stages work and the card records speech as unavailable. Retry in the same archive with a supported runtime to complete it.

## OCR

The visual stage records the Tesseract languages it used. Select explicit installed packs when you know the language, for example `--ocr-language rus+eng`. OCR works independently of speech and applies to videos with or without audio.
