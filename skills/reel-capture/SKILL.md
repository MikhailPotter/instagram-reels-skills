---
name: reel-capture
description: Capture an Instagram Reel from its URL in a local project or shared archive. Use to download a Reel and its statistics, transcribe speech, recover on-screen captions, extract timestamped frames, or set up Reel Capture on this computer.
---

# Reel Capture

On first use on a computer, on a setup request, or after a dependency failure, run [the setup checker](scripts/setup.py) with `python3 scripts/setup.py doctor` from this skill's folder. Include `--ocr-language` for requested OCR languages. If ready, continue with the Reel. Otherwise explain the affected outputs and offer [setup](references/setup.md) or capture with the available stages.

Run `python3 scripts/setup.py install` for the selected setup. Include `--system` for approved system packages and keep any requested OCR languages. On Apple Silicon, mention the 2.51 GB download if the model is missing and offer `--core-only` to defer speech. If doctor reports inaccessible Metal, rerun the check with GPU access. Resume the original Reel request when ready.

During initial setup, when Reel Breakdown is installed, also offer current-agent analysis, optional local Gemma 4 E4B on Apple Silicon, or asking each time. Offer to save `publication_analysis_engine` at project or computer scope using Reels Settings. For local selection, follow Reel Breakdown’s local setup. A deferred choice leaves the executor set to ask.

Run [the capture CLI](scripts/archive_reel.py) from the installed skill directory with `--project` set to the user's project directory. Use the managed interpreter below or another configured Python 3.11+ interpreter.

```sh
~/.local/share/instagram-reels-skills/venv/bin/python scripts/archive_reel.py 'REEL_URL' --project '/path/to/user/project'
```

Read the JSON receipt. Pass any choices already made in the user's request. Otherwise, for a `needs_input` receipt, present the question and wait for the answer before rerunning.

- `archive_scope` — offer **Project archive** or **Shared archive** and pass the answer with `--scope`. Respect the selected boundary for all lookups.
- `archive_name` — when creating an archive, offer **Use video_archive** or **Enter a different name**. When the receipt lists existing archives, present those names. Pass `--name` and retain the selected scope.
- `statistics` — show the saved counts, unavailable fields and observation time. If the receipt includes a failed `last_attempt`, report its time and reason separately. Offer **Use saved statistics** or **Fetch latest statistics** and pass `--stats saved` or `--stats refresh`.

For an `error` with kind `login_required`, explain the access limit. Offer to retry using a cookies file explicitly supplied by the user or to process their local copy of the Reel. A partial receipt can also report `statistics_status: login_required` for its measurement. See [access and recovery](references/archive.md).

For `complete` or `partial`, open the returned `card`. Give the user a link to it and mention missing outputs that affect the request. Keep the original language of speech, post captions and screen text. For downstream processing, use the returned `manifest`.
