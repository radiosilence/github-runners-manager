# github-runners-manager

Shows which GitHub Actions jobs hold a runner, and which are waiting for one, across every repository you own. It runs as a [Herdr app](https://herdr.dev) mod and as a command.

![The list](preview.png)

## Why

A personal account gets [five macOS jobs at a time](https://docs.github.com/en/actions/reference/limits), shared by all its repositories, and GitHub has no page or API that lists what is using them. A queued macOS job therefore has two very different explanations: your other jobs hold every slot, or slots are free and GitHub has no machine to give you. The list names the jobs in the first case and says so in the second.

## Install

Requires an authenticated [`gh`](https://cli.github.com) and `python3` (3.9 or later, standard library only).

```sh
mise run install
```

This copies the mod into `~/.config/herdr-app/mods` (or `HERDR_APP_HOME`) and prints the suggested key if it is not bound. It does not edit `keys.json` or a layout. Run it again after pulling.

- **List**: `alt-shift-r` once bound to `mod.open:runners`, or "GitHub runners" in the command palette. `↑` `↓` select, `↵` or a click opens the job on GitHub, `⌃R` checks now, `esc` closes.
- **Bar**: running and queued counts that open the list on a click. Add this block to a layout, for example in the status row:

  ```json
  { "id": "runners", "type": "block", "size": { "px": 340 }, "content": { "mod": "runners", "props": { "bar": true } } }
  ```

Outside Herdr, `mods/runners/collect.py` prints the same list, and `--json` prints the data.

## How it works

`collect.py` asks each repository for its `in_progress` and `queued` runs, then asks those runs for their jobs. Jobs waiting on an approval or a concurrency group are left out, since they are not waiting for a runner.

Each request carries the `ETag` of the previous answer, and GitHub does not count an unchanged answer (304) against the rate limit. About 90 repositories take 180 requests a check, of which roughly ten count while CI is busy. ETags are kept in `~/.cache/github-runners`; the first check has none and takes about 20 seconds, later ones about 6. The mod uses the collector because `fetch` in a mod does not expose response headers.

The mod checks every 30 seconds while the Herdr window is visible. After a rate limit, nothing is sent until the time GitHub gives.

Repositories are those the account owns that are not archived and either have workflow files on the default branch or were pushed to in the last 14 days, so a new repository appears within two minutes.

macOS jobs are recognised by label (`macos-*`, `xcode-*`, or a label containing `mac`). Only standard GitHub-hosted labels count towards the five slots. The message that slots are free appears once a macOS job has waited two minutes with fewer than five macOS jobs and fewer than 20 jobs in total running; 20 is the Free plan's total, so on Pro it can be withheld when it would be true.

## Development

`mise run lint`, `mise run test`, and `mise run check` to load the installed mod in `herdr-app`.
