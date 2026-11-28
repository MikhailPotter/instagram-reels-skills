# Run video-review

Use Python 3.10 or newer and put `ffmpeg` and `ffprobe` 5.1 or newer on `PATH`. For downloads install `yt-dlp`. On macOS these tools are available via `brew install ffmpeg yt-dlp`.

For local speech, install `whisper-cpp` and download a multilingual GGML model compatible with `whisper-cli`. Pass its path as `--whisper-model` or set `VIDEO_REVIEW_WHISPER_MODEL`. Pass `--whisper-cli` if the executable is outside `PATH`. Tiny is suitable for checking the workflow. Select a larger model when names, accents, or noisy speech matter. No model download is triggered by the script. [whisper.cpp install and models](https://github.com/ggml-org/whisper.cpp#quick-start)

For OCR, install `tesseract`. Check the installed languages with `tesseract --list-langs`. `--ocr-language eng+rus` needs both language files. Pass `--ocr-language none` to skip OCR and `--no-transcript` to skip speech processing. Use `--captions FILE` with a UTF-8 SRT or WebVTT for a supplied transcript with timestamps. [Tesseract language data](https://tesseract-ocr.github.io/tessdoc/Data-Files.html)

## Examples

Run these commands from the skill directory. Choose a new output directory or file each time.

```sh
python3 scripts/video_review.py prepare 'clip.mp4' --out 'clip-review' --whisper-model '/absolute/path/to/ggml-small.bin'
python3 scripts/video_review.py prepare 'clip.mp4' --out 'opening-review' --start 0 --end 4
python3 scripts/video_review.py frame 'clip.mp4' --at 00:03.250 --out 'at-3-250.jpg'
python3 scripts/video_review.py download 'https://www.instagram.com/reel/EXAMPLE/' --out 'downloaded-reel'
```

The default frame budget is 24. Use `--max-frames` between 2 and 80. The opening of the requested range gets priority at 0.5-second increments where the budget permits. Scene detection and coverage fill the rest. For a specific timestamp, `frame` returns the first decoded frame at or after it and prints the time actually captured. A clip with a long gap between frames can return no image near its end.

For `prepare`, a range that starts between frames includes the image already on screen. The timeline labels it “displayed at range start” and retains its original presentation time, which can precede the requested start.

## Working with the result

- `manifest.json` records media details, a selection of source metadata, the requested range, frame times, OCR, and speech segments. The `media` field is relative to the manifest for a download and absolute for a local input. `video.duration` is measured by FFprobe. The container extension and the video/audio codecs are separate fields.
- `timeline.md` interleaves frame markers and speech intervals in source time. OCR snippets in this view are shortened. The manifest holds the full recognized text. Open the original JPEG for names, fine print, and precise numbers.
- `sheet-*.jpg` contain consecutive frames in left-to-right, top-to-bottom order. The span of frame numbers for each sheet is in the manifest and timeline.
- A missing model, missing OCR language, silent video, or optional processing error is recorded in the manifest. A successful preparation can contain useful frames with unavailable speech or OCR. An OCR or speech status of `ok` records that the tool ran successfully. Use the original frame to verify important details. Download or frame-extraction errors return a nonzero exit status.

Downloads use the final path reported by yt-dlp after merging tracks. Default downloads are anonymous. When a link is only available in a browser session you have chosen to use, pass `--cookies-from-browser BROWSER`. You can run preparation separately on a local file. An existing output directory is kept intact, so a failed rerun does not overwrite previous evidence. A completed packet can be read again for follow-up questions without reprocessing. [yt-dlp usage and output templates](https://github.com/yt-dlp/yt-dlp#output-template)
