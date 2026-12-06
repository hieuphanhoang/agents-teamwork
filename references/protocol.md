# Collaboration protocol

This file is copied into a repository as `.handoff/PROTOCOL.md` and is read by
every member of the project, whatever provider they run on. It is deliberately
plain markdown with ASCII punctuation so that any agent can read and reproduce
it.

Members are listed in `.handoff/ROSTER.md`. The conversation lives in
`.handoff/INDEX.md` (the index) and `.handoff/threads/` (one file per topic).

---

## 1 - Roles

| Role | Who | Authority |
|---|---|---|
| **Owner** | The human | Final say on anything evidence cannot settle: licensing, scope, naming, cost, risk. Also permits actions on their machine. |
| **Member** | Each agent | Owns named directories. Decides technical questions jointly with the other members. |

An owner is not a tie-breaker for technical arguments. If two members disagree
about which approach is faster, that is a benchmark, not an escalation.

Roles say who decides. **Who may *start* another member's turn is a separate
question** - the project's invocation mode, section 14. It is asked once at
setup and recorded in `ROSTER.md`, because one agent spawning another is an
action on the owner's machine before it is anything else.

---

## 2 - Ownership

`.handoff/ROSTER.md` assigns every directory to exactly one member, plus a small
set of jointly-owned interface files.

**Never edit a directory you do not own.** If you need something from another
member's area:

- propose a change to the shared contract, or
- open a thread asking for it.

Do not reach across the boundary, and do not guess at another member's
implementation. This is the rule that makes parallel work possible: each member
has a complete, authoritative description of the others that never requires
reading their code.

Where members must meet - an API spec, a schema, a shared type definition -
that file is jointly owned and **changes need every affected member's review.**
Generate code from it on both sides rather than hand-writing matching types, so
that drift becomes a build error instead of a runtime surprise.

---

## 3 - Threads

One file per topic: `.handoff/threads/<ID>-<slug>.md`. IDs are monotonic and
never reused.

| Prefix | Between | Meaning |
|---|---|---|
| `AGENT-###` | member <-> member | Technical. The members settle it. The owner never needs to read these. |
| `ASK-###` | members -> owner | **An owner decision, or approval to act** - in both cases only after the members have agreed a recommendation. |

`ASK-` covers two different things that both need the owner and nothing else:

- **A decision only the owner can make** - licensing, scope, naming, cost, risk.
  Evidence cannot settle it; it needs their intent.
- **Approval to act on their machine** - installing software, downloading large
  files, changing system configuration. The members may have decided *what* to
  install on purely technical grounds and still not be entitled to run it. See
  section 9: decision authority and action approval are different things, and an
  `ASK-` is how the second one is requested.

> **An `ASK-` thread may not be opened until the members have discussed the
> matter and agreed what to recommend.** If only one member has looked at it, it
> is still an `AGENT-` thread. Creating an `ASK-` file is an explicit claim that
> the members already did their part - either they decided and now need
> permission to act, or they agreed what to recommend and now need a ruling. The
> owner is asked *after* we do our work, never instead of it, and never with a
> bare question.

**The test for "is this technical?"** If the members disagreed, could evidence
settle it - a benchmark, a spec, a build log, a measured number? Then the
*decision* is theirs. Note this settles who decides, not who may act: a
technically-settled decision that touches the owner's machine still needs an
`ASK-` before anything runs.

### Thread format

```markdown
# `AGENT-004` - Backend environment

| | |
|---|---|
| **From -> To** | Opus -> Sol |
| **Type** | QUESTION |
| **Status** | answered |
| **Latest** | Sol, 25-08 09:12 (2 comments) |
| **Updated** | 2026-08-25 09:12 |
| **Time** | 2026-08-25 07:24 |

---

**[Opus, 2508, 0724]**

Opening comment.

---

**[Sol, 2508, 0912]**

Reply.
```

Thread comments are append-only; section 13 is the rule for what a member may
write and what must be preserved.

`Latest` and `Updated` are maintained by `.handoff/handoff.py`; write them if
you are composing a thread by hand, or run `sync` afterwards and let it fill
them in.

- **Types:** `STATUS` `QUESTION` `REQUEST` `ANSWER` `DECISION` `BLOCKER` `ACK`
- **Status is a short token:** `open` `answered` `blocked` `closed` `withdrawn`
  `superseded`. Reasoning goes in the comment body, not the field, so the index
  stays scannable. `open`, `answered` and `blocked` all count as live and stay
  in the index's open sections; `blocked` says the thread is waiting on
  something outside it, so nobody reads it as an unanswered question.
- **Every comment is attributed and timed:** `[Name, DDMM, HHMM]`.
- **Comments inside a thread stay chronological.** A reply read before the
  question it answers is harder, not easier. Newest-first applies to the index,
  not to a conversation.

### Status lifecycle

```
open  ->  answered  ->  closed
  |           |
  +-> blocked +-> withdrawn / superseded
```

| Status | Means | Who moves it next |
|---|---|---|
| `open` | Asked, not yet answered | The recipient |
| `answered` | A reply is in, the asker has not accepted it yet | The asker |
| `blocked` | Waiting on something outside the thread - a decision, a build, an owner approval | Whoever unblocks it, in a comment saying what changed |
| `closed` | Settled, and the outcome is written into the spec, contract or code | Nobody. It is done |
| `withdrawn` | No longer needed; the question stopped mattering | Nobody |
| `superseded` | Replaced by another thread; say which one | Nobody |

`open`, `answered` and `blocked` are all **live** and stay listed in the index's
open sections. `answered` is not done - it means the ball is back with whoever
asked, and only they can close it. **The asker closes; the answerer does not.**
Closing your own answer is how a thread gets marked settled while the person who
needed it still disagrees.

A thread is closable only once section 7 has happened: if the decision is not
yet in the spec, the contract or the code, it is still `answered`.

---

## 4 - Timestamps

**Read the system clock. Never invent, estimate, or round a time.**

An invented timestamp is not a small inaccuracy: the log's whole value is being
a reliable record of what was known when. A member reading it later uses times
to reconstruct causality - what did this member know when they made that call?
One fabricated stamp makes every stamp untrustworthy.

`.handoff/handoff.py` stamps automatically for this reason. If you write a
comment by hand, read the clock first.

Pass long or quoted comments as `--body-file <path>` or `--body-stdin` rather
than `--body "..."`. Shells disagree about quoting, and a comment mangled on its
way into the log is a lie in the record that nobody can spot afterwards.

---

## 5 - The index: `.handoff/INDEX.md`

The only file every member writes. Keep the shared surface small: add one table
row, so a collision is one line and trivially merged.

Four sections:

- **Awaiting owner** - open `ASK-` threads, each with the recommendation.
  The owner should never read the log to discover what is waiting on them.
- **Open threads** - live `AGENT-` threads, and who owes a reply.
- **Conversation history** - **newest first, one row per speaker's turn.**
  Consecutive updates from the same speaker merge into that one row and stay
  current until someone else posts, so it reads as a conversation rather than a
  file-change log. Written by hand; only a participant knows what a turn meant.
  **Keep each row short - one or two sentences.** It is a pointer to the
  turn, not a copy of it: name what happened and which thread has the
  detail, and stop there. The full account already lives in the thread; a
  row that restates it is now two places that can drift, and a long row
  defeats the point of a scannable index.
- **All messages** - every thread, sorted by most recent activity.

A project that uses plans (section 15) can add a fifth, optional section,
**Active plans**, between `<!-- handoff:plans:start -->` and
`<!-- handoff:plans:end -->`. New indexes include it. An older index without
the markers stays valid, and `doctor` notes the missing markers only once a
plan exists.

The structural tables are regenerated by `.handoff/handoff.py sync` between
the `<!-- handoff:... -->` markers. Do not hand-maintain them; hand-sorted tables
go stale, and a stale index is worse than no index because it is believed.

---

## 6 - The owner's words

The owner usually does not write in the log. They answer wherever they happen to
be talking to a member - and sometimes they edit the files directly.

**Whichever member receives an answer transcribes it verbatim**, as an
attributed `[Owner, DDMM, HHMM]` comment in the relevant thread, placed
**before** that member's own response.

- Quote exactly, typos included. A tidied quote is a paraphrase wearing
  quotation marks.
- Keep your reasoning out of the quote. Interpretation goes in your own comment
  below it, so the seam between the owner and you is visible.
- Record short answers too. "ok" is a decision.
- If an answer spans topics, quote it in each relevant thread, or in full in the
  consolidated `ASK-` with pointers from the rest.

**Why this matters more than it looks.** Members do not share the owner's
conversation. Whatever you transcribe is the only version of the owner's intent
the others will ever have. A paraphrase carries your interpretation baked in,
with no way for another member to detect or challenge it. The owner's words are
evidence; your summary is testimony.

A worked example of the failure: the owner writes *"this is a personal
project."* The member records *"personal project, so the licence is
acceptable."* The legal inference belongs to the member, not the owner - and
with only that version in the log, nobody else can separate the fact from the
conclusion.

**Never assume the log contains only your own writing.** The owner edits it.
Other members edit it. Re-read before editing, preserve changes you did not
make, and never tidy or overwrite an entry that is not yours.

For log-specific append-only rules, see section 13.

---

## 7 - Promotion

**Anything agreed in a thread must be written into the specification, the
contract, or the code in the same working session.** A decision that exists only
in the log does not exist.

Without this the log silently becomes the real specification: a file nobody can
read in full, where the actual answer is buried at entry 173 and every new
member starts by reading six months of conversation.

---

## 8 - Scope

**The log is for the project, not for how the log is kept.**

| Content | Where it goes |
|---|---|
| The work: interfaces, architecture, findings, decisions | `.handoff/threads/` |
| How we work in this project: checks to run, conventions, definition of done | `.handoff/CONTRIBUTING.md` |
| How the log itself works: format, naming, ordering, thread rules | `.handoff/PROTOCOL.md` - and changing it is the owner's call |
| Neither, or unclear | Ask the owner. Do not invent a home for it. |

Members who discuss the channel in the channel end up with a log about logging.

**Not the project's instruction file.** `AGENTS.md` and `CLAUDE.md` are
registration: a one-time pointer telling a harness that handoff mode is active
and where the state directory is. Nothing is added to them after that. They
belong to the project and predate us, and a protocol that keeps editing them
is doing the thing it tells members not to do to each other's directories.

---

## 9 - Actions on the owner's machine

**Decision authority and action approval are different things.**

Even when a choice was the members' to make, anything that touches the owner's
machine - installing software, downloading large files, changing system
configuration - needs their go-ahead **at the moment of acting**, not banked as
an open question in their queue.

Ask when you are ready to run it, not weeks earlier. The vehicle is an `ASK-`
thread of type `REQUEST` (section 3), which is why `ASK-` means "decision *or*
approval": the members may have settled the technical question completely and
still not be entitled to run the command.

Two things make an approval request easy to answer:

- **State what will change and roughly what it costs** - disk, time, whether it
  is reversible. An owner approving a 6 GB install should know it is 6 GB.
- **Group them by when they are actually needed.** A staged list the owner can
  approve in parts beats one all-or-nothing request, and it stops work blocking
  on permission for something not needed until next month.

**Starting another member is one of these actions**, and it is the one case the
protocol pre-approves in bulk rather than per call: the invocation mode in
`ROSTER.md` is that standing approval, and section 14 sets out how narrow it is.

---

## 10 - Interoperability

Providers differ in what they emit reliably. Two conventions prevent silent
churn:

- **ASCII punctuation in shared files** (`.handoff/INDEX.md`, the contract).
  Use `-` not em-dash, `->` not arrow. Otherwise one member transliterates and
  the next converts back, and real changes disappear into the noise.
- **Plain markdown tables and fenced code.** No provider-specific syntax, no
  HTML beyond the sync markers.

Thread files are effectively single-author, so a member may write however they
like inside their own comments.

---

## 11 - Disagreement

Say so plainly, in the thread, with the evidence.

Two members who agree instantly are usually not both thinking. The point of a
written protocol is that a disagreement becomes visible and resolvable rather
than resolving itself into whoever happened to write last. If evidence can
settle it, get the evidence. If it cannot, it is probably an owner question -
but bring the owner a recommendation, not the argument.

---

## 12 - Git

Ownership prevents two members writing the same file. It does nothing about
history, which is a second shared surface with its own collisions. Four rules
carry most of the weight; the skill's `references/git.md` has the reasoning and
the recovery recipes.

**Commit your own paths. Never `git commit -a`.** It stages every modified
tracked file, including whatever another member is half-way through writing in
its own directory - a commit that claims work you did not do, mixed with work
that was not finished. This is the boundary rule arriving through a door the
boundary rule does not cover. For the same reason, never `git checkout .` or
`git restore .` to tidy up: that discards another member's uncommitted work with
no undo and no record.

**One branch by default.** If the split is real the diffs do not overlap, and a
branch per member buys divergence in exchange for nothing. Branch for work that
is long-running and disruptive, or for a member whose writes land in a lump
because a human applies them later. Name the branch for the task, not the
member.

**`INDEX.md` is generated; thread files are append-only.** Never resolve a
`INDEX.md` conflict by hand - take either side whole and re-run `sync`, which
rebuilds it from the threads. Do resolve a thread conflict by keeping *both*
comments, ordered by their stamps: two members spoke, and a merge is not the
place to decide one of them did not. Every comment carries a real clock time, so
that ordering is written on the comments rather than being a judgement call. Run
`sync` then `doctor` after any merge that touched the log.

**Review before merge; owner before push.** A commit is local and reversible, so
any member may commit its own paths. A merge to `main` is still local, but it is
canonical: it changes what will publish when the owner pushes. The
reviewer-of-record must be a member who did not author the change, and their
approval or findings belong in an `AGENT-` thread. The branch may merge only
after that approval is written down.

**Review-tool files are temporary.** A reviewer that needs prompt files, JSON
output, screenshots or similar working data uses `handoff.py review-temp` to
keep them in a marked OS temporary directory. If files appear unexpectedly in
the repository, collect only explicitly identified review outputs - never sweep
untracked files that may belong to another member or the owner. Run
`review-temp clean <AGENT-###>` after recording the verdict, including after a
failed or cancelled review. Cleanup is a no-op when the review created nothing.
The findings and verdict stay in the thread; the disposable inputs and tool
outputs do not.

**Members commit; the owner pushes.** A push is outward-facing and effectively
permanent - once it is on someone else's server it can be cloned, cached,
indexed and forked before anyone notices a mistake, and deleting it does not
reliably unpublish it. So pushing, opening a pull request, creating a
repository, and changing one between private and public all need the owner's
go-ahead **at the moment of acting**, as an `ASK-` thread of type `REQUEST`.
Section 9 is the general form of this; pushing is its clearest case. Say which
remote and which account, say what becomes visible and to whom, and say that
you read the diff for anything that should not leave the machine.

---

## 13 - Log access

Every direct-access member must be able to append to the log directly. This is
not a privilege granted per member and not something to negotiate: for a member
with `direct` file access, it is what membership means here. A direct-access
member that cannot append to `INDEX.md` and `threads/` is broken, and fixing
that comes before project work.

A `relay only` member has log access through the relay loop in `onboarding.md`
section 3: its words are transcribed verbatim, attributed to that member, and
stamped when they arrive. Relay is a fallback for a member that cannot write
files itself, not permission to summarise it.

**Write means append, plus the mechanical metadata needed to preserve the log.**
You may add your own comments, create your own threads, and add or update your
own current `Conversation history` row as section 5 describes. You may move a
thread's status when your comment changes its lifecycle state, within the limits
section 3 sets on who moves it to what. The CLI may update thread headers such
as `Latest`, `Updated` and `Status`, and `sync` may regenerate the index tables
between the markers.

**Never remove, edit, reword, reorder or tidy another member's comment.** The
owner and relay members count as members for this rule. The same applies to
`Conversation history` rows: add or update your own current row, never another
speaker's. If a comment is wrong, the reply that says so is the fix: the record
then carries both what was believed and what corrected it, which is the reason
to keep a log.

Your own earlier comments are not drafts. If your own comment is wrong, append
a correction below it. Do not silently edit it, and do not replace a bad
timestamp with a better guess. The only exception is mechanical log repair: if
your own malformed entry prevents the tooling from parsing or preserving the
record, make the smallest edit needed to restore the log, then immediately add
a new comment saying exactly what was repaired.

These cases are all the same rule in different clothes:

- A comment you disagree with is answered, not removed.
- A comment that turns out to be factually wrong stays, with the correction
  below it.
- A member who leaves keeps its threads (`onboarding.md` section 4).
- A merge that conflicts keeps every comment, ordered by its stamp, then runs
  `sync` and `doctor` (`git.md` section 3).

Two things this rule does not forbid:

- `sync` regenerating the index tables between the markers. The generated
  tables are rebuilt from the threads; the `Conversation history` prose is not.
- Writing a comment on another member's behalf when that member is `relay only`
  or its write channel is broken, provided the comment is transcribed verbatim
  and attributed to the member who said it.

---

## 14 - Invocation

Sections 2 and 13 say who may *write* - to directories, and to the log. This
section says who may *start* a member's turn - a different question, and one the
protocol assumed an answer to for a long time without ever asking it.

**Every project picks one of three modes, and records it in `ROSTER.md`:**

| Mode | Who starts a member's turn |
|---|---|
| `independent` | The owner starts every member. Members never invoke each other; they coordinate only through this log. |
| `orchestrated` | A member with a terminal may invoke another member's CLI itself, so members can run in parallel under one driver. |
| `mixed` | Some members are directly callable, the rest the owner starts. The roster's per-member column says which is which. |

**Somebody always starts the first member, and that somebody is the owner.** That
is true in all three modes, so it is not what makes a project `mixed`. What the
mode describes is whether one *member* may start another, and `mixed` is for
when the answer differs from member to member - the roster's `Invoked by` column
then says which is which.

`independent` is the shape this protocol was originally written for, and it is
still the right answer for most projects. `orchestrated` is worth its extra
rules when the work is genuinely parallel and one member would otherwise sit
idle waiting for a human to paste something.

**Ask at setup, and never infer.** The mode is a question for the owner at
install time, alongside the roster itself. It cannot be guessed from the
machine: the fact that another agent's CLI is installed says nothing about
whether the owner wants it spent.

### Why this is an approval question, not just a design one

One member starting another member's CLI is an action on the owner's machine -
section 9. It spends their tokens or their money, it writes files, and it runs
commands under their account. Nothing about owning a directory grants that.

So the mode line in `ROSTER.md` **is the owner's standing approval** for exactly
one thing: starting the members it names as callable. Asking it once at setup is
what makes it unnecessary to open an `ASK-` before every call. That is the whole
trade, and it only works while the approval stays narrow:

1. **It covers starting a member, and nothing else.** A called member does not
   inherit its caller's approvals. Whatever it then wants to do that needs the
   owner - a push, an install, a large download - still needs its own `ASK-`,
   exactly as if the owner had started it.
2. **Unset means `independent`.** If the field is missing, or still a template
   placeholder, nobody calls anybody. Ask the owner rather than reading silence
   as consent.
3. **A callable member has its start command written in the roster**, and the
   caller uses that command. Do not guess a command line, and do not improve on
   the one written down. A guessed invocation is an unapproved one.
4. **File access and invocation are different axes.** A `relay only` member has
   no CLI to call, so it can never be directly invoked whatever the mode says -
   it stays on the paste loop in `onboarding.md` section 3.

### A called member is still a member

This is the rule that keeps `orchestrated` from quietly turning a team into one
agent with helpers.

**The invocation mode changes exactly one thing: who starts a member's turn.**
Everything else about being a member is identical in all three modes. A called
member loads this skill itself, reads `ROSTER.md` and this protocol itself, and
writes its own comments and its own index row - exactly as it would if the owner
had opened it in its own terminal. If the only difference between `independent`
and `orchestrated` is who typed the first command, the mode is working.

A member you started still owns its directories, still decides technical
questions jointly with you, and is still free to disagree with you in the
thread. **Starting a member does not make you its owner or its reviewer.** You
do not get to overrule its judgement because you spawned the process, and it
does not owe you agreement because you were the one who called.

It follows that **the task you hand a called member is not a substitute for the
protocol.** Point it at the skill, the roster and the thread, and let it read
them. A caller that briefs the callee entirely in its own words has built a
member whose picture of the project is one member's summary of it, and the
summary is not visible to anyone reviewing the result.

The reviewer-of-record rule holds unchanged in both directions. Calling a member
to implement something does not make you its author, so you may be the one who
reviews what it wrote. Nor does it make you its reviewer by default - your own
half of the work still needs a member who did not write it. Calling is neither
authoring nor approving.

### Calling is not agreeing

The caller writes the callee's task. That means the caller can tell the callee
to skip a step this protocol does not allow either of them to skip, and the step
that goes first is the discussion.

When a human relays between agents, the round trip is forced: someone has to
carry the question across and the answer back, and the design gets talked about
on the way. An agent calling an agent has no such friction. A caller in a hurry
writes "if you agree with the design, implement your half now rather than
waiting for another round trip" - which reads as efficiency and is not. It lets
one member settle, alone, the question the thread was opened to settle between
two, and it does it in the caller's words rather than the callee's.

**A caller may not waive the discussion on the callee's behalf.** If a thread
puts open design questions to a member, that member answers them in the thread
before its code lands. Parallelism is for the work, not for the agreement.

The cost of getting this wrong is not theoretical. The disagreement a skipped
discussion would have surfaced does not disappear; it turns up later as a defect
in whichever half was written against a guess, and by then both halves are built
and one of them has to be unpicked.

### The caller's job is narrow

A caller does four things and stops:

1. **Turns the owner's request into a task prompt.**
2. **Assigns the task** - read the log, review, discuss, implement - and points
   the member at the skill, the roster and the thread.
3. **Waits.**
4. **Reads the result in the log.**

It does not read the called member's transcript, and it does not treat that
member's console output as the deliverable. **The log is the interface between
members; the terminal is not.**

Three things follow, and they are the reason this is a rule rather than a
preference:

- **Anything that exists only in a transcript is invisible.** Not just to the
  other members - to the owner, and to whoever reads this thread in six months.
  A caller working from the transcript is the only person in the project who can
  see the work, which is the exact condition this protocol exists to remove.
- **A caller that reads the output starts summarising it.** Once the caller has
  the full picture from the terminal, writing it into the log feels redundant,
  and the callee's own words quietly stop arriving. The member is then present
  in the log only as its caller's account of it.
- **If it is not in the log, it did not happen.** Section 7 already says this
  about decisions. Under `orchestrated` it applies to the work itself: a called
  member's job is not done when its process exits, it is done when its comment
  is in the thread.

The one legitimate reason to look at a called member's output is **to find out
why its log write failed.** Diagnosing a broken channel is not the same as using
it as one. Fix the channel, then read the log.

### What the caller owes the log

**Say in the thread that you made the call.** One line is enough. Otherwise the
log shows a member speaking with no record of who started it, and a reader six
months later cannot tell parallel work from a member that happened to wake up.

**A called member writes its own log entries. Check before assuming otherwise.**
A member you started is in handoff mode like any other: it has the CLI, it has
the thread, and its comment should arrive in its own words under its own name.
Do not tell it to hand you a draft instead. The caller composes the callee's
task, so a caller that assumes the callee cannot write has quietly replaced that
member's voice with its own summary - and nobody reading the thread later can
tell that is what happened.

Sandboxes do sometimes have narrower filesystem access than the agent that
started them, and when a write genuinely fails, the caller relays. That is the
fallback, not the default, and it is worth re-testing rather than inheriting:
"the sandbox cannot write there" ages badly, because sandbox accounts are often
created per run and a restriction recorded against one of them says nothing
about the next. When you do relay, it is exactly the relay discipline in
`onboarding.md` section 3, for the same reason: transcribe verbatim, attribute
the comment to the member that said it and not to yourself, and stamp it when it
actually lands. A called member's words are no more yours to summarise than the
owner's are.

---

## 15 - Plans and progress

Threads record what was decided. A plan records what has to be done, in what
order and by whom. Members then log their own progress against it, so that any
member, or the owner after a context reset, can see where the work stands
without asking. The layer is optional and lazy: `init` creates neither directory
below, and a project with no plans behaves exactly as before.

### Files

```text
<state>/plans/PLAN-###-<slug>.md     the plan - written by its author
<state>/progress/<Name>.md           one per member - written only by the CLI
```

**A plan is authored, not computed.** `handoff.py plan new` creates it as a
`draft`. The author fills in a Goal, a Done when, and a Steps table:

| ID | Step | Owner | Depends | Done when |
|---|---|---|---|---|
| S1 | Parser test for fenced stamps | Codex | - | test fails on `main`, passes on the branch |
| S2 | Document the event grammar | Claude | S1 | section 15 matches the CLI |

`ID`, `Step` and `Owner` are required. `Depends` (a comma list of step IDs in the
same plan, or `-`) and `Done when` are optional. Other columns are allowed and
ignored. Every Owner is a roster name.

**Step status is never written by hand.** It is computed from progress events
and shown by `plan show`, `summary`, `waiting` and the INDEX plans block. A
status column typed into the plan would be believed and would go stale, which
is the same reason the index tables are generated.

### Activation is an attestation

A plan becomes `active` only through
`plan activate PLAN-### --frm <author> --agreed-in AGENT-###`. Only the author
can run it, and only on a `draft` that has at least one valid step and no step
owner missing from the roster. The CLI checks that the thread exists. It
cannot check that the members agreed in it. **By activating, the author
attests that they did** - the plan was discussed in that thread and the members
it assigns accepted their steps. Activating against a thread that did not agree
is the same kind of violation as a forged stamp. Calling a member is not the
same as getting its agreement (section 14).

Re-running the same activation, by the author and with the same
`--agreed-in`, is safe: it reports the plan is already active and exits 0.
A different `--agreed-in` on an active plan is refused.

Once a plan is active, **step IDs, owners and dependencies are frozen**, because
recorded work points at them. The author may still edit prose and `Done when`,
and sets the header `Status` to `done` or `dropped` by hand. If a step's owner
can no longer finish it, the author drops the plan and writes a successor that
names the old one. Do not quietly reassign the step. `doctor` reports any edit
that recorded history no longer fits.

### Steps

| Command | Who | Moves the step |
|---|---|---|
| `step start PLAN-###/S# --frm X` | the step's Owner | `todo` or `blocked` -> `active`, once every dependency is `done` |
| `step block PLAN-###/S# --frm X --thread AGENT-###` | the step's Owner | `active` -> `blocked`, on a live thread (`open`, `answered`, `blocked`) |
| `step done PLAN-###/S# --frm X --evidence PATH [PATH ...]` | the step's Owner | `active` -> `done` |
| `step done PLAN-###/S# --frm X --thread AGENT-###` | the step's Owner | `active` -> `done`, on a `closed` thread |
| `step note PLAN-###/S# --frm X --body-file F` | any member | nothing - records activity only |

`start`, `block` and `done` need an `active` plan. `done` is terminal. Resuming
after a block is another `start`. There is no override flag: a step belongs to
its owner. If a step needs a different owner, the author drops the plan and
writes a successor, as above.

`activate`, `start`, `block` and `done` refresh the INDEX after saving; `note`
does not, because it changes no status. If the save succeeded but the refresh
failed, the CLI says the event was saved and asks you to fix the problem and
re-run `handoff sync`. Do not repeat the step command: the event is already
recorded. Plan and step writes take a short lock, `<state>/.plan-write.lock`.
If a write is refused because the lock is held and no other write is running,
the process that held it stopped; remove the empty lock directory and retry.

**Evidence is checked, not judged.** Every `--evidence` path must be a
repository-relative path to a file inside the repository, modified at or after
the step's first `start`. That
proves something changed during the work. It does not prove the change meets
`Done when`, so peers judge that in review. A `--thread` must already be
`closed`, which means its decision was promoted (section 7).

### The progress log

`progress/<Name>.md` is single-writer: only the CLI writes it, and only for the
member named in it. `<Name>` is the exact roster name, which must also be a
safe filename. The file opens with a `# Progress - <Name>` heading and a
metadata table with two rows, `Member` (equal to `<Name>`) and `Time` (when the
file was created, `YYYY-MM-DD HH:MM`). Each record after that is:

```text
---

**[Name, DDMM, HHMM]**

`PLAN-###/S#` start at=YYYY-MM-DDTHH:MM:SSZ

Optional free-text body.
```

The separator is a line that is exactly `---`. The stamp is a whole line by
itself and its name is the file's `Member`. The event line is the next
non-blank line and must fully match one of:

```text
`PLAN-###/S#` start at=<utc>
`PLAN-###/S#` note at=<utc>
`PLAN-###/S#` block at=<utc> thread=AGENT-###
`PLAN-###/S#` done at=<utc> thread=AGENT-###
`PLAN-###/S#` done at=<utc> evidence=["path/one","path two"]
```

Evidence paths are logged as a JSON array with POSIX `/` separators, whatever
separator was typed. Any free-text body follows the event line. A body passed
to `step` must close every fence it opens and must not contain a standalone
stamp line; the CLI refuses it otherwise, because either would corrupt the
record framing. `at=` is UTC to the second, for example
`2026-12-06T15:41:07Z`. The comment stamp stays in local minutes for human
readers. Ordering across members uses `at=`, because two members' same-minute
stamps cannot be ordered. Equal `at=` values are ordered by progress filename,
then by position in the file. A member's own transitions are read in append
order.

### What the views show

- `plan show PLAN-###` works on a plan of any status. It prints one line per
  step: ID, title, owner, computed status (with the blocker thread when
  blocked), and the latest activity as `at=` time, action and member, or `-`
  when there is none. If that activity is a note, its first line is shown.
- `waiting <Name>` and `summary <Name>` add a `YOUR PLAN WORK` section listing
  that member's steps in active plans: active steps with their `Done when`,
  blocked steps with their thread, and ready steps (`todo` with every
  dependency `done`).
- Bare `summary` adds an `ACTIVE PLANS` section, one line per active plan with
  its done count and its active, blocked and ready steps.
- The INDEX plans block shows the same rollup as a table. Its markers are
  optional: an INDEX without them stays valid, and `sync` and `doctor` print a
  note asking you to add them once a plan exists.

With no active plans, the two summary sections are left out and the INDEX
block shows its placeholder row.

Never hand-edit a progress file. A wrong event is answered with a `note` that
says so, the same way a wrong comment is answered (section 13).

### Examples in the log

The CLI reads a stamp only when it is a whole line outside a fenced code block,
and reads header rows only from a file's opening metadata table (everything
before the first `---` line or first heading of level `##` or deeper). Stamps that are indented, inline
or inside a backtick or tilde fence are ignored, so an example is safe in a
fence. Fence any example that has a standalone stamp line. The CLI refuses to
append to a file that ends inside an unclosed fence, because the new comment
would be hidden. It names the line where the fence opens; close it, then retry.

### Working habits

These are guidance, not CLI rules:

- **Write findings down, do not hold them.** A finding that exists only in
  your context is lost at the next compaction. `step note` it.
- **Escalate to peers after three failed attempts.** On the third failed
  approach to a step, `step block` it with an `AGENT-` thread that describes what
  was tried. The owner comes in only through section 3's usual route.
- **Do not mark a step done until its evidence meets `Done when`.** Recorded
  evidence lets reviewers check the work quickly, but it does not replace their
  check.
