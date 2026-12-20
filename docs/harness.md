# The agent harness, explained

This repository is set up so that Claude Code works on it as a small team:
a developer, QA, UX, security and ops. This page explains the parts, in the order
they matter.

## Where things are

The app is in `p1reader/`. That is all the Docker image gets. Everything else
at the top level is the harness around it: `.claude/` (the roles and rules),
`tests/`, `.github/` (CI) and `docs/`. Keeping them apart means the harness
can change without touching the app, and the app ships without the harness.

## The ideas

**Harness.** Everything around the model that decides how it works: what it
knows about the project, which roles exist, what each may touch, which checks
run on their own, and how work moves from one step to the next. The model is
the same; the harness makes it behave like a team instead of one generalist.

**Project memory: `CLAUDE.md`.** Claude reads this file at the start of every
session in this folder. It holds the rules that always apply (standard library
only, never touch `~/.p1reader`, keep the dashboard on `127.0.0.1`) and the
description of the team. Think of it as the onboarding page for a new
colleague.

**Agents (sub-agents): `.claude/agents/*.md`.** Each file is one role. The
top part says its name, when to use it and which tools it gets. The rest is
its instructions. When the main session hands a task to an agent, that agent
starts with a clean context: it only knows `CLAUDE.md`, its own instructions
and what it was handed. That is the point. QA does not see how the developer
reasoned, so it tests what the feature should do rather than repeating the
developer's assumptions. The security reviewer has no edit tools at all, so it
can only report.

Each role also has a point of view, written into its file. The UX reviewer
(`ux.md`) is the clearest example: it likes visuals and the odd emoji, wants
everything as simple as possible, and pushes back on technical words on the
page. Giving a role opinions like this is how you get a review that sounds
like a real colleague instead of a checklist.

**Hand-offs.** Because each agent starts fresh, the reports between them are
the only thing that carries over. Every agent ends with a fixed format
(CHANGED / FILES / TEST THIS, then PASS or FAIL, and so on), so the next one
gets what it needs and the lead can decide what happens next.

**Orchestration: the `/ship` skill, `.claude/skills/ship/SKILL.md`.** A skill
is a set of instructions you start by name. `/ship add a monthly budget` makes
the main session act as the lead: it sends the task to the developer, the
result to QA, the page to UX, the diff to security and everything to ops. It
loops back on a FAIL, NEEDS WORK or BLOCKER. The lead itself never writes code
or pushes: when everything has passed, ops commits, pushes and opens the pull
request with all the reports in it. Giving one role the only key to the door
means nothing reaches GitHub without going past every check first.

**Hooks: `.claude/settings.json` and `.claude/hooks/`.** A hook is a command
that Claude Code runs by itself at a fixed moment, whatever the model decides.
Here, after every edit, `check_python.py` checks the Python file still
compiles, and if it does not, the error goes straight back to Claude. Hooks are
for things that must always happen. Instructions are for things that need
judgement.

**Permissions: also in `.claude/settings.json`.** `allow` lists commands that
can run without asking you: the tests, `git diff`, and the commit, push and
pull request commands that ops uses. `deny` lists what is never allowed,
whatever an agent is told: here, reading your settings, readings and
thermostat keys in `~/.p1reader`, force-pushing, and pushing straight to
`main`. For ops to open pull requests on your Mac, the GitHub command line
tool must be installed and signed in (`brew install gh`, then `gh auth
login`).

**Tests: `tests/`.** QA needs something to run. `tests/fake_meter.py`
pretends to be the P1 meter, so the real app can be started and checked on
any computer. `test_units.py` checks single functions, `test_smoke.py` starts
the whole app.

**CI: `.github/workflows/ci.yml`.** The same tests run on GitHub for every
push and pull request, on Python 3.9 and 3.13, and the Docker image is built
and started against the fake meter. This is the ops role outside Claude: it
checks the work even if nobody asks.

## Try it

In this folder, start Claude Code (`claude`), then:

- `/agents` lists the five roles.
- "Ask the ux agent what it thinks of the dashboard" gets its opinion on the page as it is now.
- `/ship <what you want>` runs the whole team.
- "Ask the security agent to review p1reader/thermostat.py" runs one role on its own.
- `python3 -m unittest discover -s tests` runs the tests yourself.

## Changing the team

Edit the files in `.claude/agents/`. Things worth trying: give QA a rule it
must always check, give security a list of files it must always read, or add
another role, such as a `data` agent that checks the numbers on the page add
up.
