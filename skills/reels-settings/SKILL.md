---
name: reels-settings
description: Show, change or reset Instagram Reels preferences including archive location, analysis depth and publication and profile analysis engines, and verification roles for this project or computer.
---

# Reels Settings

Run [the preferences helper](scripts/preferences.py) as `python3 scripts/preferences.py --project PROJECT` from this skill’s folder with one of the commands below. Show values in the user's language. Preserve machine-readable enum values when calling the helper.

| Request | Command after the project argument |
|---|---|
| Show effective preferences and their origins | `show` |
| Always analyze locally in this project | `set project publication_analysis_engine local` |
| Ask each time across projects | `set global publication_analysis_engine ask` |
| Use the current agent for profile reviews | `set project profile_review_engine agent` |
| Have the publication analyst verify originals | `set project verification_role publication` |
| Change default depth | `set project depth detailed` |
| Remove an override and inherit the next level | `reset project depth` |
| Switch this project's archive | `archive project` or `archive shared` |
| Forget this project's archive choice | `archive reset` |

Levels are `global` and `project`. Per-project values take priority. Depth options are `brief`, `detailed`, `annotated`. Both engines accept `ask`, `agent`, `local`. Verification roles are `ask`, `profile` and `publication`. Older `executor` settings apply to publication analysis. In the user-facing settings list show its canonical name `publication_analysis_engine` once. Set a persistent preference when requested. If its scope is unclear, offer project or computer. A one-off executor choice applies only to that analysis.

For a one-off change from the effective depth, run `depth-once`. At the next request without an explicit depth, `confirm_next_depth` means ask once which depth to use. After their answer run `depth-confirmed`; update the saved default if requested. A further one-off depth in that confirmation applies to that analysis. On normal requests apply the effective default.

For archive changes, pass the chosen scope, relay any existing/new folder choices, then rerun with `--name NAME` when requested. Show the resulting path. Switching or resetting the choice only affects future requests. A request to move or merge files is a separate operation.
