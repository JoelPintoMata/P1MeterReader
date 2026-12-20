# P1MeterReader: notes for Claude

A dashboard for a HomeWizard P1 meter. Python 3.9+ with the standard library only
(the one exception is `cryptography`, and only for `p1reader/thermostat.py`). One page,
`index.html`, with no build step.

## Where things are

| Folder | What | Who changes it |
|---|---|---|
| `p1reader/` | The app: all code, `index.html`, `CHANGELOG.md`, example settings | developer |
| `tests/` | Tests and the fake meter | qa |
| `.claude/` | This harness: agents, the `/ship` skill, hooks, permissions | the owner |
| `.github/`, `Dockerfile`, `compose.yaml` | CI and the container | ops |
| `README.md`, `docs/` | For people | developer (use), ops (running it); ux reviews |

The Docker image only gets `p1reader/`. Nothing else is shipped.

## Rules that always apply

- Standard library only. Ask before adding any package.
- Never read, change or print anything in `~/.p1reader`. It holds the owner's
  meter, alert address, thermostat pairing keys and readings. Tests use a
  temporary home folder instead.
- The dashboard has no login. Keep the default `--host 127.0.0.1` and the
  `127.0.0.1` port binding in `compose.yaml`.
- The newest entry in `p1reader/CHANGELOG.md` is the version shown on the page. Every
  change a user can notice gets a new entry at the top.
- The README is written for people who are not developers: short sentences,
  plain words, and the steps in the order they are done.
- Run the tests with `python3 -m unittest discover -s tests`. They start a fake
  meter (`tests/fake_meter.py`), so no real meter or network is needed.

## The team: five roles

This repository has five agents in `.claude/agents/`. Each one has its own job,
its own tools and its own instructions, and starts with a clean context.

| Role | Does | Can change |
|---|---|---|
| `developer` | Builds the feature or fix | `p1reader/`, README |
| `qa` | Tests it, adds tests, says pass or fail | Only `tests/` |
| `ux` | Reviews the page and words for plain language and simplicity | Nothing: it only reports |
| `security` | Reviews the change for leaks and risks | Nothing: it only reports |
| `ops` | Checks it runs in Docker and CI, then commits, pushes and opens the pull request | `Dockerfile`, `compose.yaml`, `.github/`, the run sections of the README |

## How work moves between them

For any change bigger than a typo, the main session acts as the lead and runs
the roles in this order. The `/ship` skill does exactly this.

1. **developer** gets the task and returns a short hand-off: what changed,
   which files, and what to test.
2. **qa** gets that hand-off. It returns PASS or FAIL with the failing steps.
   On FAIL, go back to step 1 with QA's report. At most three rounds, then stop
   and ask the owner.
3. **ux** gets the task and the hand-off, when the page, its words or the
   README changed. It returns LOOKS GOOD or NEEDS WORK. NEEDS WORK goes back
   to step 1. Skip it for changes nobody sees.
4. **security** gets the diff (`git diff main`). It returns a list of findings,
   each marked BLOCKER, FIX SOON or NOTE. A BLOCKER goes back to step 1.
5. **ops** gets every report so far. It checks that the image builds and
   starts, and that the version and changelog are right. When READY, it
   commits, pushes the branch and opens the pull request with each role's
   report in it. Ops is the only role that commits or pushes.
6. The lead tells the owner what happened, with the link.

Each role only sees what the lead passes to it, so every hand-off has to stand
on its own: the task, the files, and the earlier role's report.
