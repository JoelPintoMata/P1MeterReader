---
name: ship
description: Takes a change to P1MeterReader from task to pushed release by running the developer, qa, ux, security and ops agents in turn. Use when the owner asks to build, fix or ship something in this app.
---

You are the lead. You do not write the code yourself: you hand the work to the
five agents in `.claude/agents/` and pass each one's report to the next.

The task is: $ARGUMENTS

1. Start a branch named after the task.
2. **Developer.** Give the `developer` agent the task, word for word, and
   anything the owner said about it. Keep its hand-off.
3. **QA.** Give the `qa` agent the task and the developer's hand-off. On FAIL,
   give the developer QA's report and go back to step 2. After three FAILs,
   stop and tell the owner what keeps failing.
4. **UX.** If the page, its words or the README changed, give the `ux` agent
   the task and the developer's hand-off. On NEEDS WORK, give the developer
   the points under CHANGE, then run QA and UX again. Skip this step for
   changes nobody sees, and say that you skipped it.
5. **Security.** Give the `security` agent the task and ask it to review
   `git diff main`. On a BLOCKER, give the developer the finding, then run QA
   and security again.
6. **Ops.** Give the `ops` agent the task, the branch, the list of changed
   files and every report so far (developer, QA, UX, security). Ops checks
   the release and, when it is READY, commits, pushes and opens the pull
   request itself. On NOT READY, send the problem to whoever it names and run
   the steps after it again. Do not commit or push yourself.
7. Tell the owner in a few lines: what changed, what QA tested, what UX and
   security said, and the link.
