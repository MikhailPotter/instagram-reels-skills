# Local analysis on Apple Silicon

The supported local configuration uses native arm64 Python 3.11+, FFmpeg, llama.cpp with Metal and its sibling binaries `llama-mtmd-cli` and `llama-completion`, and Google's Gemma 4 E4B QAT Q4_0 weights with the matching projector. Other platforms can use the current agent. Speech transcription uses Reel Capture's separate Parakeet Ultra setup.

Run [the checker](scripts/local_model.py) with `python3 scripts/local_model.py doctor`. It reports platform, FFmpeg, runtime and checksum-verified weights. The tested llama.cpp build is b12816. For a missing runtime, install the official macOS arm64 release of llama.cpp with its bundled libraries or use Homebrew (`brew install llama.cpp ffmpeg`). Set `REELS_LLAMA_CLI` to the absolute path to `llama-mtmd-cli` if it is outside PATH.

When the user chooses local analysis, offer the **6.15 GB** download. Run `python3 scripts/local_model.py install` once accepted and recheck readiness. Existing pinned files can be reused via `REELS_GEMMA_DIR`; use the publisher's original GGUF filenames. The default location is `~/.local/share/instagram-reels-skills/gemma-4-e4b`. Inference runs offline. A Metal access error requires running with access to the Mac GPU.

[The runner](scripts/analyze.py) reads original media from the prepared job, samples chronological frames including scene changes, selects the corresponding subtitle cues, and listens to separate local audio excerpts for sound, delivery, custom and hook requests. It combines observations across the selected interval. Sampled timestamps approximate visual events. Use original frames for frame-exact questions.
