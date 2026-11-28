# Archive and receipts

An archive records Reels by shortcode. Alternate URL spellings of a Reel resolve to the same item within the chosen archive. The project remembers its choice in `.reel-archive.json`. A project archive lives directly under the project. A shared archive starts under the user's home directory by default. Set `REEL_ARCHIVE_SHARED_PARENT` to choose a different parent before creating the shared archive. Its registered path is kept under the user's XDG configuration directory. The marker `.reel-archive-format.json` identifies archives even when they have custom names.

An explicit `--name` selects that archive or creates it in the chosen scope. If that name belongs to an unrelated file or a nonempty folder, the command reports the conflict and keeps the previous selection.

## Repeat requests

Show the saved numbers and their observation time before asking whether to refresh. A refresh appends an observation to `statistics.json`. JSON null represents an unavailable counter. The card displays it as `unavailable`. Zero is an observed count. After a failed refresh, the card and repeat prompt show the last successful observation alongside the time and reason for the failed request. Each successful observation stands on its own, including its unavailable counters.

Media and stage results are checked on reuse. An ordinary repeat preserves the Reel's saved speech model and OCR setting. Pass a new explicit value to change one. A failed replacement can leave the last successful artifact in use, with the attempted setting and failure recorded in the manifest.

Before replacing an edited `index.md`, media file, subtitle, or generated visual, Capture saves the edited file beside its replacement with a `.before-rebuild` suffix. It adds `~` when the backup name is occupied. A failed media download leaves the local edit in place. Personal files stay in the stage folder.

Partial OCR resumes from saved samples. The text evidence records which earlier readings were used when recognition failed. A contact-sheet failure leaves the available subtitles and individual frames on the card. When a retry repairs images but recovers only part of an older text track, the card links the repaired images and the retained OCR files. The manifest records the original OCR settings in `retained_ocr_key`.

`manifest.json` describes the media, the latest stage receipts, artifact paths relative to each stage directory and notes. `index.md` is the human entry point. Shortcodes are case-sensitive. On a case-insensitive volume a folder name can gain a suffix when another Reel differs only in letter case. Read the original shortcode from the manifest.

## Access and recovery

A public fetch is the normal route. On an access restriction, the user can explicitly supply a Netscape-format cookies file with `--cookies PATH`. Use a local file the user has chosen. For a Reel file already in the user's possession, pass `--media PATH` with the matching Reel URL. The CLI still attempts to retrieve available statistics on a new item. Credentials are excluded from the archive.

| Exit code | Receipt | Agent action |
| ---: | --- | --- |
| 0 | `complete` | Open the card. |
| 2 | `partial` | Open the card, explain the affected stages and reuse the same archive after resolving the issue. |
| 3 | `needs_input` | Ask the indicated question and pass the user's choice on the next call. |
| 1 | `error` | Read the error kind and message. A login prompt is appropriate only for an access restriction. |

A missing audio stream is recorded as `no_audio_track`. `no_speech_detected` means the speech stage found no usable speech. `audio_removed_by_instagram` requires explicit platform evidence. A failed transcription remains retryable.
