---
name: archive-reel
description: Archive an Instagram Reel URL into a local project or shared archive. Use for downloading a Reel, saving or refreshing its statistics, transcribing original speech, recovering on-screen captions, or extracting timestamped key frames.
---

# Archive a Reel

Run [the CLI](scripts/archive_reel.py) with the Reel URL and `--project` set to the user's project directory. Use this skill's `.venv/bin/python` if present, otherwise a configured Python 3.11+ environment. Read [setup](references/setup.md) if a dependency or model is missing.

```sh
python /path/to/archive-reel/scripts/archive_reel.py 'REEL_URL' --project '/path/to/user/project'
```

Read the JSON receipt. Pass any choices already made in the user's request. Otherwise, for a `needs_input` receipt, present the question and wait for the answer before rerunning.

- `archive_scope` — offer **Project archive** or **Shared archive** and pass the answer with `--scope`. Respect the selected boundary for all lookups.
- `archive_name` — when creating an archive, offer **Use video_archive** or **Enter a different name**. When the receipt lists existing archives, present those names. Pass `--name` and retain the selected scope.
- `statistics` — show the saved counts, unavailable fields and observation time. If the receipt includes a failed `last_attempt`, report its time and reason separately. Offer **Use saved statistics** or **Fetch latest statistics** and pass `--stats saved` or `--stats refresh`.

For an `error` with kind `login_required`, explain the access limit. Offer to retry using a cookies file explicitly supplied by the user or to process their local copy of the Reel. A partial receipt can also report `statistics_status: login_required` for its measurement. See [access and recovery](references/archive.md).

For `complete` or `partial`, open the returned `card`. Give the user a link to it and mention missing outputs that affect the request. Keep the original language of speech, post captions and screen text. For downstream processing, use the returned `manifest`.
