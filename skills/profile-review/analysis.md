# Content, appearance and verification

Work in the user's language. If any material will go to a hosted current agent, identify which evidence that role will receive. Local-only analysis runs through local files; return file links. With mixed roles, give the profile analyst the publication findings and approved evidence for their role. Ask before switching a failed or unavailable executor.

## Publication analyst

- Reels use the sibling Reel Breakdown inspection, capture and analysis workflow. Group choices about reuse, model and scope for the batch. Use its fresh inspection to avoid loading prior findings on a redo. Reuse a previous report only for approved directions. Retain original timestamps. Save the detail or a copy with provenance at the review's selected detail path.
- For an image post or carousel run `review post-media @name SHORTCODE` after selection. The receipt points to a cached slide manifest, the caption, original-order numbered images/videos and individual gaps. On partial downloads offer a retry. For browser or owner-supplied material record corresponding numbers and gaps. For every available slide inspect the image or full video and audio if relevant, visible text, its relationship to the caption, role in the sequence and transition to the next slide. Explain the opening promise and final payoff. Cite slide numbers and video timecodes. Keep caption, visible text and inference distinct.
- Store the detailed report at the path returned by `sample`, including original sources, covered directions, executor, gaps, and explicit reuse. Retain any unresolved issues for the reviewer.

## Profile reviewer

Review the avatar, name, bio, visible links and pins when requested. For the main grid examine covers, readable headings and neighboring formats. For the Reels tab examine cover cropping, themes and series. If both are selected, explain how the first screen changes between tabs. Use a screenshot or other verified layout for claims about position. Read every selected publication detail before synthesis. Use IDs, slide numbers and timecodes to support patterns. Keep claims within the selected cohort and supply counts with denominators.

## Local engine

Use Reel Breakdown's [local setup](../reel-breakdown/local.md) and existing Gemma weights. Use its timed runner for Reels. For other publications, profile synthesis or rechecks, run [the local evaluator](scripts/evaluate.py) with `python3 scripts/evaluate.py --job JOB.json --body OUTPUT.md`. Provide evidence in order, with absolute paths. The job below illustrates a slide and its caption. Use `video` for motion, `image` for screenshot/slide/cover, and `text` for dated metrics, caption or an approved analysis. For synthesis include every selected detail using its shortcode as a label. Only pass relevant draft sections to each task.

```json
{"role":"publication","engine":"local","language":"English","question":"Analyze the slide and its caption.","inputs":[{"kind":"image","label":"Slide 1","path":"/work/001.jpg"},{"kind":"text","label":"Original caption","path":"/work/caption.txt"}]}
```

## Verification

Resolve a concrete disputed fact using the chosen verification role and its assigned engine. Supply the question, original source and location. With the publication role, return the answer and evidence to the profile reviewer. Use `role: verification` for local checks. Compare the observation to the claim and include the corrected result in the main report. Add a dated note with the frame/timecode/slide and verification role to the publication detail. When reusing an older archived detail, retain its wording and link a dated correction alongside it; keep the correction in the new snapshot as well. Mark an unresolved claim unconfirmed and omit it from profile patterns.
