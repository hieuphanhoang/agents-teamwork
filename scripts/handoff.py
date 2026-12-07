#!/usr/bin/env python3
"""
agents-teamwork - file-based collaboration, planning, and progress tracking for
multi-provider agent teams.

Every command reads the real system clock, so timestamps cannot be invented.
Writes are atomic and check for concurrent modification, because the whole point
of this protocol is that several agents touch these files.

Stdlib only. Works on Windows, macOS, Linux.

  init    scaffold the protocol into a repo
  new     open a thread (AGENT- between members, ASK- to the owner)
  reply   append an attributed comment to a thread
  close   close a thread after promoted files pass existence and recency checks
  review-temp contain and clean up optional files created during a review
  migrate rename legacy CHATLOG.md/chat_logs storage to INDEX.md/threads
  plan    create, activate or show an authored plan
  step    record progress on a plan step
  sync    regenerate the handoff INDEX.md blocks
  summary print what is waiting right now, for a member arriving cold
  waiting alias for 'summary <member>' - what is waiting on you
  brief   emit a paste-ready briefing for a member with no file access
  doctor  check the log for integrity problems
  test    run the built-in regression suite

Comment bodies come from --body, --body-file or --body-stdin. Prefer a file or
stdin for anything long or quoted: shells disagree about quoting, and a mangled
comment is a lie in the record.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import datetime
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
from typing import Optional

THREAD_FILE = re.compile(r"^(AGENT|ASK)-(\d{3})-(.+)\.md$")
STAMP = re.compile(r"\*\*\[([^,\]]+), (\d{4}), (\d{4})\]\*\*")
# Anything that opens a line like a comment header. A header that does not also
# match STAMP is invisible to every other command, so doctor must say so rather
# than silently counting the comment as absent.
HEADERISH = re.compile(r"^\*\*\[(.*?)\]\*\*$")
# Key is anything between the bold markers. Never enumerate allowed characters:
# real repos carry "From -> To" and "From <arrow> To" and we must read both.
HDR_ROW = re.compile(r"^\|\s*\*\*(.+?)\*\*\s*\|\s*(.*?)\s*\|\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
HISTORY_TIME = re.compile(r"^\|\s*(\d{2})-(\d{2})\s+(\d{2}):(\d{2})\s*\|")

STATUSES = {"open", "answered", "closed", "withdrawn", "superseded", "blocked"}
LIVE = {"open", "answered", "blocked"}
TYPES = {"STATUS", "QUESTION", "REQUEST", "ANSWER", "DECISION", "BLOCKER", "ACK"}
REQUIRED_HEADERS = {"From -> To", "Type", "Status", "Time"}
INVOCATION_MODES = {"orchestrated", "independent", "mixed"}
INVOCATION_MODE_LABEL = "Invocation mode:"
INVOCATION_COLUMN = "Invoked by"
INVOCATION_MODE_PLACEHOLDERS = {"", "-", "todo", "tbd", "unset",
                                "<mode>", "<invocation mode>"}
INVOCATION_COMMAND_PLACEHOLDERS = {"", "-", "todo", "tbd", "unset",
                                   "<command>", "<literal command>",
                                   "<command to run>", "<owner|command>",
                                   "<owner or command>", "command", "direct",
                                   "directly callable"}
DEFAULT_STATE_DIR = ".handoff"
INDEX_FILE = "INDEX.md"
THREADS_NAME = "threads"
LEGACY_INDEX_FILE = "CHATLOG.md"
LEGACY_THREADS_NAME = "chat_logs"
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
REVIEW_TEMP_MARKER = ".agent-handoff-review.json"

BLOCKS = {
    "awaiting": ("<!-- handoff:awaiting:start -->", "<!-- handoff:awaiting:end -->"),
    "open": ("<!-- handoff:open:start -->", "<!-- handoff:open:end -->"),
    "threads": ("<!-- handoff:threads:start -->", "<!-- handoff:threads:end -->"),
}
PLANS_BLOCK = ("<!-- handoff:plans:start -->", "<!-- handoff:plans:end -->")
UNCHECKED = object()

# Characters that differ across providers. Normalise before parsing so a repo
# written by one agent stays readable to another.
FOLD = {"→": "->", "←": "<-", "—": "-", "–": "-",
        "·": "-", "‘": "'", "’": "'", "“": '"', "”": '"'}


def fold(s):
    for k, v in FOLD.items():
        s = s.replace(k, v)
    return s


def now():
    return datetime.datetime.now()


def now_stamp():
    d = now()
    return d.strftime("%d%m"), d.strftime("%H%M")


def pretty(ddmm, hhmm):
    return f"{ddmm[:2]}-{ddmm[2:]} {hhmm[:2]}:{hhmm[2:]}"


def atomic_write(path, text, *, expected=UNCHECKED, newline=None):
    """Stage all bytes before checking the digest and replacing the target."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, newline=newline,
                                         suffix=".handoff-tmp", delete=False) as stream:
            tmp = pathlib.Path(stream.name)
            stream.write(text)
        if expected is not UNCHECKED and digest(path) != expected:
            sys.exit(f"{path.name} changed on disk while composing. Re-read it and retry.")
        os.replace(tmp, path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def atomic_copy(src, dst):
    """
    Copy byte for byte, not through text mode.

    write_text() rewrites newlines to the platform's, so a copied script would
    never match its source on Windows - the staleness check below would fire on
    every run, and nobody could tell a stale copy from a re-encoded one.
    """
    tmp = dst.with_name(dst.name + ".handoff-tmp")
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp, dst)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def state_name(root, requested=None):
    """
    The state directory name: DEFAULT_STATE_DIR unless overridden.

    No directory name gets special treatment - not even `.handoff` itself,
    which is just the default value, not a case this function branches on.
    A project that wants a different name passes --state-dir explicitly on
    every command; there is nothing to auto-detect, because there is only
    ever one directory this tool would have chosen on its own.
    """
    if not requested:
        return DEFAULT_STATE_DIR
    parts = re.split(r"[\\/]+", requested)
    posix = pathlib.PurePosixPath(requested)
    win = pathlib.PureWindowsPath(requested)
    if posix.is_absolute() or win.is_absolute() or win.drive or ".." in parts:
        sys.exit(f"unsafe state dir '{requested}' - use a safe relative path")
    clean = "/".join(part for part in parts if part and part != ".")
    if not clean:
        sys.exit(f"unsafe state dir '{requested}' - use a safe relative path")
    return clean


def state_dir(root, requested=None):
    return root / state_name(root, requested)


def threads_dir(root, requested=None):
    return state_dir(root, requested) / THREADS_NAME


def log_path(root, requested=None):
    return state_dir(root, requested) / INDEX_FILE


def legacy_threads_dir(root, requested=None):
    return state_dir(root, requested) / LEGACY_THREADS_NAME


def legacy_log_path(root, requested=None):
    return state_dir(root, requested) / LEGACY_INDEX_FILE


def project_file(root, name, requested=None):
    return state_dir(root, requested) / name


def state_rel(root, requested=None):
    return state_name(root, requested)


def storage_name_replacements(text):
    return (text.replace(LEGACY_INDEX_FILE, INDEX_FILE)
                .replace(LEGACY_THREADS_NAME + "/", THREADS_NAME + "/")
                .replace(LEGACY_THREADS_NAME, THREADS_NAME))


def storage_link_target_replacements(text):
    text = re.sub(r"(\]\([^)\s]*?)" + re.escape(LEGACY_THREADS_NAME) + r"(?=/|\))",
                  r"\1" + THREADS_NAME, text)
    return re.sub(r"(\]\([^)\s]*?)" + re.escape(LEGACY_INDEX_FILE) + r"(?=[)#])",
                  r"\1" + INDEX_FILE, text)


def legacy_storage_pairs(root, state):
    return [
        (legacy_threads_dir(root, state), threads_dir(root, state),
         f"{state}/{LEGACY_THREADS_NAME}/", f"{state}/{THREADS_NAME}/"),
        (legacy_log_path(root, state), log_path(root, state),
         f"{state}/{LEGACY_INDEX_FILE}", f"{state}/{INDEX_FILE}"),
    ]


def legacy_storage_found(root, state):
    return [old_label for old, _, old_label, _ in legacy_storage_pairs(root, state)
            if old.exists()]


def legacy_migration_message(state, found):
    names = ", ".join(found)
    return (f"legacy handoff storage found: {names}\n"
            f"Run `handoff migrate --root <repo>` to rename "
            f"{state}/{LEGACY_INDEX_FILE} to {state}/{INDEX_FILE} and "
            f"{state}/{LEGACY_THREADS_NAME}/ to {state}/{THREADS_NAME}/.")


def ensure_no_legacy_storage(root, state):
    found = legacy_storage_found(root, state)
    if found:
        sys.exit(legacy_migration_message(state, found))


def render_state_text(text, state):
    """Templates are written with .handoff as a literal placeholder - swap
    it for the actual state name, a no-op unless --state-dir overrode it."""
    return text.replace(".handoff", state)


def resolve_years(stamps, base):
    """
    Comment stamps are DDMM/HHMM with no year - that is the human-readable format
    the protocol settled on. Recover the year from the thread's creation date so
    sorting does not break at a year boundary: stamps run forward from creation,
    so a (month, day) earlier than the previous one has rolled into a new year.

    A stamp that is not a real date and time resolves to None rather than raising.
    datetime does the validating, so day 32, month 00 and minute 60 are rejected
    by the calendar itself instead of by hand-written bounds that miss cases. An
    unresolvable stamp must not move `year` or `prev` either: one impossible
    entry should not shift every later timestamp in the thread.
    """
    out, year, prev = [], base.year, (base.month, base.day)
    for who, ddmm, hhmm in stamps:
        try:
            day, month = int(ddmm[:2]), int(ddmm[2:])
            rolled = year + 1 if (month, day) < prev else year
            dt = datetime.datetime(rolled, month, day, int(hhmm[:2]), int(hhmm[2:]))
        except ValueError:
            out.append((who, None))
            continue
        year, prev = rolled, (month, day)
        out.append((who, dt))
    return out


def status_token(t):
    """
    The first word of Status, lowercased, or "" when the field is blank.

    A member who clears a status value instead of replacing it leaves
    `| **Status** |  |`, which parses to an empty string. Taking [0] of that
    raised - and it raised inside doctor, the one command whose job is to report
    exactly this kind of damage.
    """
    return (t["status"].split() or [""])[0].lower()


def is_live(t):
    """
    open, answered and blocked are all still in flight; the rest are done.

    A status nobody can read counts as live. The alternative is that a blank or
    misspelt status quietly drops the thread out of the index's open sections,
    and a thread that vanishes from the index is a worse failure than one listed
    with a bad status: doctor reports both, but only one of them stays visible
    to the members while somebody fixes it.
    """
    st = status_token(t)
    return st in LIVE or st not in STATUSES


def body_from(a, default=None):
    """
    Resolve the comment body from --body, --body-file or --body-stdin.

    Long comments passed as a shell argument are the most common way a write to
    this log fails: PowerShell and POSIX shells disagree about quoting, and a
    comment containing a quoted command or a newline gets mangled or rejected.
    A file or stdin removes the shell from the path entirely.
    """
    given = [k for k, v in (("--body", a.body),
                            ("--body-file", getattr(a, "body_file", None)),
                            ("--body-stdin", getattr(a, "body_stdin", False))) if v]
    if len(given) > 1:
        sys.exit(f"give only one of {', '.join(given)}")
    if a.body:
        return a.body
    if getattr(a, "body_file", None):
        p = pathlib.Path(a.body_file)
        if not p.is_file():
            sys.exit(f"no such body file: {p}")
        return p.read_text(encoding="utf-8").strip("\n")
    if getattr(a, "body_stdin", False):
        text = sys.stdin.read().strip("\n")
        if not text.strip():
            sys.exit("--body-stdin got nothing on stdin")
        return text
    return default


def add_body_args(parser):
    parser.add_argument("--body", help="comment text")
    parser.add_argument("--body-file", help="read the comment from a file "
                                            "(no shell quoting to get wrong)")
    parser.add_argument("--body-stdin", action="store_true",
                        help="read the comment from stdin")


def roster_value(text):
    """Strip simple markdown wrappers from roster metadata and table cells."""
    text = text.strip()
    changed = True
    while changed:
        changed = False
        for mark in ("`", "**"):
            if (text.startswith(mark) and text.endswith(mark)
                    and len(text) >= len(mark) * 2):
                text = text[len(mark):-len(mark)].strip()
                changed = True
    return text


def is_placeholder_value(text, placeholders):
    value = roster_value(text)
    norm = value.lower()
    return (not value or norm in placeholders or norm.startswith("todo")
            or (value.startswith("<") and value.endswith(">")))


def real_roster_name(name):
    name = roster_value(name)
    return (bool(name) and name != "Name" and bool(set(name) - {"-", ":"})
            and not (name.startswith("<") and name.endswith(">")))


def table_cells(line):
    return [roster_value(c) for c in line.strip().strip("|").split("|")]


def invocation_mode_line_value(line):
    """Read the hand-edited invocation mode line in common markdown shapes."""
    cleaned = re.sub(r"^\s*-\s*", "", line).replace("**", "").strip()
    m = re.match(r"^Invocation\s+mode\s*:\s*(.*?)\s*$", cleaned, re.I)
    return roster_value(m.group(1)) if m else None


def roster_member_table(root, state):
    path = project_file(root, "ROSTER.md", state)
    if not path.exists():
        return None
    body = fold(path.read_text(encoding="utf-8"))
    m = re.search(r"##\s*Members(.*?)(?=\n##\s|\Z)", body, re.S)
    if not m:
        return [], []
    lines = [line for line in m.group(1).splitlines()
             if line.lstrip().startswith("|")]
    headers, rows = None, []
    for i, line in enumerate(lines):
        cells = table_cells(line)
        if cells and cells[0].lower() == "name":
            headers = cells
            rest = lines[i + 1:]
            break
    if headers is None:
        return [], []
    for line in rest:
        cells = table_cells(line)
        if not cells or all(set(c) <= {"-", ":"} for c in cells):
            continue
        if len(cells) < len(headers):
            cells += [""] * (len(headers) - len(cells))
        rows.append(dict(zip(headers, cells)))
    return headers, rows


def roster_invocation_mode(root, state):
    path = project_file(root, "ROSTER.md", state)
    if not path.exists():
        return {"status": "no-roster", "value": None, "raw": ""}
    body = fold(path.read_text(encoding="utf-8"))
    for line in body.splitlines():
        raw = invocation_mode_line_value(line)
        if raw is None:
            continue
        value = raw.lower()
        if value in INVOCATION_MODES:
            return {"status": "valid", "value": value, "raw": raw}
        if is_placeholder_value(raw, INVOCATION_MODE_PLACEHOLDERS):
            return {"status": "placeholder", "value": None, "raw": raw}
        return {"status": "invalid", "value": value, "raw": raw}
    return {"status": "missing", "value": None, "raw": ""}


def invocation_mode_display(root, state):
    mode = roster_invocation_mode(root, state)
    if mode["status"] == "valid":
        return mode["value"]
    if mode["status"] == "invalid":
        return f"invalid ({mode['raw']})"
    return "unset"


def owes_reply(t):
    """
    Who the thread is waiting on: the participant who did not speak last.

    The 'From -> To' header records who opened the thread, not who owes the next
    turn, so reading the debt off it means the index still points at the last
    person who answered. Only the two named participants move the debt -
    a transcribed owner answer or a relayed third party does not.
    """
    parts = [p.strip() for p in t["to"].split("->")]
    if len(parts) != 2 or not all(parts):
        return t["to"]
    frm, to = parts
    other = {frm.lower(): to, to.lower(): frm}
    for who, _, _ in reversed(t["stamps"]):
        nxt = other.get(who.strip().lower())
        if nxt:
            return nxt
    return to


def markdown_lines(text):
    """Return lines, indexes outside fences, and the line of an unclosed fence."""
    lines = text.splitlines()
    visible = []
    fence = None
    for i, line in enumerate(lines):
        marker = FENCE.fullmatch(line)
        if fence:
            if (marker and marker[1][0] == fence[0][0] and len(marker[1]) >= len(fence[0])
                    and not marker[2].strip()):
                fence = None
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1], i + 1
        else:
            visible.append(i)
    return lines, visible, fence[1] if fence else None


def metadata_rows(lines, visible):
    """Opening metadata ends at the first separator or section heading."""
    for i in visible:
        line = lines[i].rstrip()
        if line == "---" or re.match(r"^ {0,3}#{2,6}\s", line):
            break
        m = HDR_ROW.fullmatch(lines[i])
        if m:
            yield i, m[1].strip(), m[2].strip()


def stamp_lines(lines, visible):
    for i in visible:
        line = lines[i].rstrip()
        if HEADERISH.fullmatch(line):
            yield i, STAMP.fullmatch(line), line


def unclosed_fence(path, line):
    return f"{path.name}: unclosed fence at line {line} - close it before appending"


def read_text_snapshot(path, *, keep_newlines=False):
    data = path.read_bytes()
    text = data.decode("utf-8")
    if not keep_newlines:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, hashlib.sha256(data).hexdigest()


def read_threads(root, requested=None):
    d = threads_dir(root, requested)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.md")):
        m = THREAD_FILE.match(f.name)
        if not m:
            continue
        # Read the bytes once and hash exactly what we read, so `reply` can tell
        # whether the file changed after this read. Hashing a re-read would leave
        # the very gap the check exists to close. The newline folding reproduces
        # what text mode would have done, so writing back is unchanged.
        raw, before = read_text_snapshot(f)
        text = fold(raw)
        lines, visible, fence = markdown_lines(text)
        hdr = {key: value for _, key, value in metadata_rows(lines, visible)}
        stamp_rows = list(stamp_lines(lines, visible))
        stamps = [m.groups() for _, m, _ in stamp_rows if m]
        iso = ISO.search(hdr.get("Time", ""))
        base = (datetime.datetime(*map(int, iso.groups()))
                if iso else datetime.datetime.fromtimestamp(f.stat().st_mtime))
        dated = resolve_years(stamps, base)
        title = fold(text.splitlines()[0]).lstrip("#").strip()
        title = re.sub(r"^`[^`]+`\s*[-:]?\s*", "", title).strip()
        out.append({
            "path": f, "raw": raw, "text": text, "hdr": hdr,
            "id": f"{m.group(1)}-{m.group(2)}", "kind": m.group(1),
            "num": int(m.group(2)), "title": title,
            "status": hdr.get("Status", "open"),
            "to": hdr.get("From -> To", "?"),
            "type": hdr.get("Type", "-"),
            "stamps": stamps, "dated": dated,
            "last_dt": next((d for _, d in reversed(dated) if d), None),
            "base": base, "digest": before, "fence": fence,
            "bad_stamps": [(i + 1, line) for i, m, line in stamp_rows if not m],
        })
    return out


def next_id(root, kind, requested=None):
    ns = [t["num"] for t in read_threads(root, requested) if t["kind"] == kind]
    return f"{kind}-{max(ns) + 1:03d}" if ns else f"{kind}-001"


def set_header(text, key, value):
    """Edit opening metadata only, even if the body repeats a header name."""
    lines, visible, _ = markdown_lines(text)
    rows = {fold(name): i for i, name, _ in metadata_rows(lines, visible)}
    kept = text.splitlines(keepends=True)
    row = f"| **{key}** | {value} |\n"
    if key in rows:
        i = rows[key]
        kept[i] = row if kept[i].endswith("\n") else row.rstrip("\n")
    elif rows:
        i = rows.get("Status", max(rows.values()))
        if not kept[i].endswith("\n"):
            kept[i] += "\n"
        kept.insert(i + 1, row)
    return "".join(kept)


def refresh_meta(t):
    """Keep Latest and Updated current so newest state is visible without scrolling."""
    if not t["dated"]:
        return t["raw"]
    who, dt = next(((w, d) for w, d in reversed(t["dated"]) if d), (None, None))
    if dt is None:
        return t["raw"]
    text = t["raw"]
    text = set_header(text, "Latest",
                      f"{who}, {dt.strftime('%d-%m %H:%M')} ({len(t['stamps'])} comments)")
    text = set_header(text, "Updated", dt.strftime("%Y-%m-%d %H:%M"))
    return text


# ---------------------------------------------------------------- commands
def agents_section(cli_path, state):
    return f"""
## Multi-agent protocol

Several agents work this repository at once. Before writing anything:

1. Read `{state}/PROTOCOL.md` - how the shared log works and what you may edit.
2. Read `{state}/ROSTER.md` - ownership and invocation mode. Never edit a
   directory you do not own; open a thread or propose a contract change instead.
3. Write to the log with `{cli_path}`, not by hand:
   `python {cli_path} reply AGENT-004 --frm <you> --body-file msg.md`
   It stamps from the system clock. Never write a timestamp yourself.
4. Run `python {cli_path} summary <you>` to see what is waiting on
   you. Without a name it lists every live thread rather than yours.
"""


# Everything init copies out of the skill folder, named once so that the guard
# below and the copy loop cannot fall out of step with each other.
INIT_SOURCES = [("references/protocol.md", "PROTOCOL.md"),
                ("assets/INDEX.template.md", INDEX_FILE),
                ("assets/ROSTER.template.md", "ROSTER.md"),
                ("assets/CONTRIBUTING.template.md", "CONTRIBUTING.md")]
TEST_SUITE = "scripts/test_handoff.py"


def print_history_reminder(state):
    print(f"Reminder: add your Conversation history row to {state}/{INDEX_FILE}, "
          f"then run {state}/handoff.py sync.")


def protocol_pointer():
    return """# Collaboration protocol - pointer

The protocol this project follows is `references/protocol.md`. **Read that.**

This file is a pointer, not a copy. `references/protocol.md` is the artefact
this repository ships to other repos, so a second copy of it here would be two
files with the same content and no rule about which one wins - the exact drift
`AGENTS.md` forbids. A pointer file is fine; a second file with real content in
it is not.
"""


def is_skill_checkout(root, here):
    """The skill checkout already has the authoritative CLI under scripts/."""
    cli = (here / "scripts" / "handoff.py").resolve()
    return root == here and cli == pathlib.Path(__file__).resolve()


def cmd_init(a):
    root = pathlib.Path(a.root).resolve()
    here = pathlib.Path(__file__).resolve().parent.parent
    skill_checkout = is_skill_checkout(root, here)
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    # init is the one subcommand that needs the skill folder, because it copies
    # templates out of it. The copy installed under a target state dir sits two
    # levels under a target repo, where none of them exist - so without this
    # check it dies part-way through scaffolding with a bare FileNotFoundError,
    # leaving a half-built repo and a member with nothing to go on. Say which
    # copy they are running and where the working one is.
    missing = [s for s, _ in INIT_SOURCES if not (here / s).is_file()]
    if not (here / TEST_SUITE).is_file():
        missing.append(TEST_SUITE)
    if missing:
        sys.exit(f"""init cannot find the skill templates under {here}
  missing: {', '.join(missing)}
This looks like the copy installed in a repo, which ships no templates.
Run init from the skill checkout instead:
  uv run --no-project <skill>/scripts/handoff.py init --root <repo>
Every other subcommand works from this copy.""")
    threads_dir(root, state).mkdir(parents=True, exist_ok=True)
    for src, dst in INIT_SOURCES:
        target = state_dir(root, state) / dst
        if target.exists() and (not a.force or dst == "CONTRIBUTING.md"):
            print(f"  skip (exists)  {state}/{dst}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        text = (protocol_pointer() if skill_checkout and dst.endswith("PROTOCOL.md")
                else (here / src).read_text(encoding="utf-8"))
        text = render_state_text(text, state)
        atomic_write(target, text)
        print(f"  wrote          {state}/{dst}")

    # The tool has to live in the repo, not only in one provider's skill folder.
    # The installed PROTOCOL.md tells every member to stamp with it; a member who
    # cannot run it is pushed straight into the hand-editing the same document
    # forbids.
    tool = state_dir(root, state) / "handoff.py"
    if skill_checkout:
        print(f"  skip (skill)   {state}/handoff.py - use scripts/handoff.py here")
    elif tool.exists() and not a.force and digest(tool) == digest(pathlib.Path(__file__)):
        print(f"  skip (current) {state}/handoff.py")
    else:
        tool.parent.mkdir(parents=True, exist_ok=True)
        atomic_copy(pathlib.Path(__file__).resolve(), tool)
        atomic_copy(here / TEST_SUITE, tool.with_name("test_handoff.py"))
        print(f"  wrote          {state}/handoff.py (+ its test suite)")

    if not (a.no_agents_md or a.no_instructions):
        files = [root / name for name in INSTRUCTION_FILES if (root / name).exists()]
        section = agents_section("scripts/handoff.py" if skill_checkout else f"{state}/handoff.py",
                                 state)
        for instruction in files:
            existing = instruction.read_text(encoding="utf-8") if instruction.exists() else ""
            if "Multi-agent protocol" in existing:
                print(f"  skip (linked)  {instruction.name}")
                continue
            head = existing.rstrip() + "\n" if existing else "# Agent instructions\n"
            atomic_write(instruction, head + section)
            print(f"  {'appended to' if existing else 'wrote':<13}  {instruction.name}")
        if not files:
            print("  skip (none)    no AGENTS.md or CLAUDE.md to register")
    print(f"\nScaffolded into {root}")
    print(f"Next: fill in {state}/ROSTER.md (members, owned directories), then `handoff new`.")


def cmd_migrate(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    pairs = legacy_storage_pairs(root, state)
    conflicts = [f"{old_label} and {new_label}" for old, new, old_label, new_label in pairs
                 if old.exists() and new.exists()]
    if conflicts:
        sys.exit("cannot migrate while both legacy and current paths exist:\n  "
                 + "\n  ".join(conflicts)
                 + "\nMove or merge one side by hand, then run migrate again.")

    moved = []
    for old, new, old_label, new_label in pairs:
        if not old.exists():
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        old.replace(new)
        moved.append(f"{old_label} -> {new_label}")

    if not moved:
        if log_path(root, state).exists() or threads_dir(root, state).exists():
            print(f"already migrated: {state}/{INDEX_FILE} and {state}/{THREADS_NAME}/")
        else:
            print(f"no handoff state found under {state} - run `handoff init` first")
        return

    for name in (INDEX_FILE, "PROTOCOL.md", "ROSTER.md", "CONTRIBUTING.md"):
        p = project_file(root, name, state)
        if not p.exists():
            continue
        old = p.read_text(encoding="utf-8")
        if name == INDEX_FILE:
            new = storage_link_target_replacements(old)
        else:
            new = storage_name_replacements(old)
        if new != old:
            atomic_write(p, new)

    print("migrated legacy handoff storage:")
    for line in moved:
        print(f"  {line}")
    if log_path(root, state).exists():
        cmd_sync(a)


def cmd_new(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    kind = "ASK" if a.ask else "AGENT"
    ttype = a.type.upper()
    if ttype not in TYPES:
        sys.exit(f"unknown type '{a.type}' - use one of: {', '.join(sorted(TYPES))}")
    tid = next_id(root, kind, state)
    ddmm, hhmm = now_stamp()
    slug = re.sub(r"[^a-z0-9]+", "-", fold(a.title).lower()).strip("-")[:48]
    path = threads_dir(root, state) / f"{tid}-{slug}.md"
    if path.exists():
        sys.exit(f"refusing to overwrite {path}")
    body = body_from(a, "(write the opening comment here)")
    atomic_write(path, f"""# `{tid}` - {a.title}

| | |
|---|---|
| **From -> To** | {a.frm} -> {a.to} |
| **Type** | {ttype} |
| **Status** | open |
| **Latest** | {a.frm}, {pretty(ddmm, hhmm)} (1 comments) |
| **Updated** | {now().strftime('%Y-%m-%d %H:%M')} |
| **Time** | {now().strftime('%Y-%m-%d %H:%M')} |

---

**[{a.frm}, {ddmm}, {hhmm}]**

{body}
""")
    print(f"created {path.relative_to(root)}")
    if kind == "ASK":
        print("\nReminder: an ASK- thread claims the members already agreed a")
        print("recommendation, or that a decision you made needs the owner's")
        print("go-ahead to act. If neither is true yet, make it an AGENT- thread.")
    cmd_sync(a)
    print_history_reminder(state)


def cmd_reply(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    match = [t for t in read_threads(root, state) if t["id"] == a.id.upper()]
    if not match:
        sys.exit(f"no thread {a.id}")
    t = match[0]
    if t["fence"]:
        sys.exit(unclosed_fence(t["path"], t["fence"]))
    before = t["digest"]
    body = body_from(a)
    if body is None:
        sys.exit("a reply needs a body: --body, --body-file or --body-stdin")

    ddmm, hhmm = now_stamp()
    src = f"\n*(said {a.source_time}; transcribed on arrival)*\n" if a.source_time else ""
    text = t["raw"].rstrip() + f"\n\n---\n\n**[{a.frm}, {ddmm}, {hhmm}]**\n{src}\n{body}\n"
    if a.status:
        if a.status not in STATUSES:
            sys.exit(f"unknown status '{a.status}' - use one of: {', '.join(sorted(STATUSES))}")
        text = set_header(text, "Status", a.status)

    if digest(t["path"]) != before:
        sys.exit(f"{t['path'].name} changed on disk while composing.\n"
                 "Another member or the owner edited it. Re-read it and retry - "
                 "never overwrite an edit you did not make.")
    atomic_write(t["path"], text)

    t2 = [x for x in read_threads(root, state) if x["id"] == t["id"]][0]
    atomic_write(t2["path"], refresh_meta(t2))
    print(f"appended to {t['path'].name}  [{a.frm}, {ddmm}, {hhmm}]")
    cmd_sync(a)
    print_history_reminder(state)


def repo_relative_path(value):
    parts = re.split(r"[\\/]+", value)
    posix = pathlib.PurePosixPath(value)
    win = pathlib.PureWindowsPath(value)
    if posix.is_absolute() or win.is_absolute() or win.drive or ".." in parts:
        return None
    clean_parts = [p for p in parts if p and p != "."]
    return pathlib.Path(*clean_parts) if clean_parts else None


def promoted_path(root, value):
    rel = repo_relative_path(value)
    if rel is None:
        sys.exit(f"unsafe promoted path '{value}' - use a path relative to --root")
    return root / rel


def check_mtime(path, since):
    """Use the caller's clock basis and an inclusive lower bound."""
    mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=since.tzinfo)
    return mtime, mtime >= since


def review_temp_dir(root, state, thread_id):
    """Return this repo and thread's deterministic workspace under the OS temp dir."""
    identity = f"{os.path.normcase(str(root))}\0{state}".encode("utf-8")
    digest_part = hashlib.sha256(identity).hexdigest()[:12]
    repo_part = re.sub(r"[^a-z0-9._-]+", "-", root.name.lower()).strip("-.")
    repo_part = (repo_part or "repo")[:40]
    path = (pathlib.Path(tempfile.gettempdir()) / "agent-handoff" /
            f"{repo_part}-{digest_part}" / "reviews" / thread_id)
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return path
    sys.exit("the system temporary directory resolves inside the repository; "
             "set the OS temp directory outside --root before using review-temp")


def review_temp_marker(root, state, thread_id):
    return {
        "managed_by": "agent-handoff",
        "repo": str(root),
        "state_dir": state,
        "thread": thread_id,
    }


def is_linklike(path):
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def validate_review_temp(path, expected):
    """Refuse cleanup or reuse unless the exact directory carries our marker."""
    if not path.is_dir() or is_linklike(path):
        sys.exit(f"refusing to use unmanaged review temp path: {path}")
    marker = path / REVIEW_TEMP_MARKER
    try:
        actual = json.loads(marker.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        sys.exit(f"refusing to use review temp path without a valid marker: {path}")
    if actual != expected:
        sys.exit(f"refusing to use review temp path with a foreign marker: {path}")


def ensure_review_temp(path, expected):
    if path.exists():
        validate_review_temp(path, expected)
        return
    path.mkdir(parents=True)
    atomic_write(path / REVIEW_TEMP_MARKER,
                 json.dumps(expected, indent=2, sort_keys=True) + "\n")


def review_source_path(root, state, value):
    """Resolve one explicit review artifact without accepting broad or external paths."""
    parts = re.split(r"[\\/]+", value)
    posix = pathlib.PurePosixPath(value)
    win = pathlib.PureWindowsPath(value)
    if posix.is_absolute() or win.is_absolute() or win.drive or ".." in parts:
        sys.exit(f"unsafe review artifact path '{value}' - use a file relative to --root")
    clean_parts = [p for p in parts if p and p != "."]
    if not clean_parts:
        sys.exit(f"unsafe review artifact path '{value}' - use a file relative to --root")
    rel = pathlib.Path(*clean_parts)
    protected = {".git", state.split("/")[0].casefold()}
    if rel.parts[0].casefold() in protected:
        sys.exit(f"refusing to collect project metadata as a review artifact: {value}")
    path = root / rel
    if is_linklike(path):
        sys.exit(f"refusing to collect a linked review artifact: {value}")
    if not path.is_file():
        sys.exit(f"review artifact is not a file: {value}")
    try:
        path.resolve().relative_to(root)
    except ValueError:
        sys.exit(f"review artifact resolves outside --root: {value}")
    return path, rel


def cmd_review_temp(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    thread_id = a.id.upper()
    if not re.fullmatch(r"AGENT-\d{3}", thread_id):
        sys.exit("review-temp needs an AGENT-### review thread id")

    path = review_temp_dir(root, state, thread_id)
    expected = review_temp_marker(root, state, thread_id)

    if a.action == "clean":
        if a.paths:
            sys.exit("review-temp clean does not accept artifact paths")
        if not path.exists():
            print(f"no review temp files for {thread_id}")
            return
        validate_review_temp(path, expected)
        try:
            shutil.rmtree(path)
        except OSError as e:
            sys.exit(f"could not remove review temp files for {thread_id}: {e}")
        for parent in (path.parent, path.parent.parent, path.parent.parent.parent):
            try:
                parent.rmdir()
            except OSError:
                break
        print(f"removed review temp files for {thread_id}")
        return

    if not any(t["id"] == thread_id for t in read_threads(root, state)):
        sys.exit(f"no thread {thread_id}; open the review thread first")

    if a.action == "prepare":
        if a.paths:
            sys.exit("review-temp prepare does not accept artifact paths")
        ensure_review_temp(path, expected)
        print(path)
        return

    if not a.paths:
        sys.exit("review-temp collect needs at least one repo-relative file")
    sources = [review_source_path(root, state, value) for value in a.paths]
    destinations = [(source, path / "artifacts" / rel) for source, rel in sources]
    collisions = [str(dest.relative_to(path)) for _, dest in destinations if dest.exists()]
    if collisions:
        sys.exit("review temp destination already exists:\n  " + "\n  ".join(collisions))
    ensure_review_temp(path, expected)
    for source, dest in destinations:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(source), str(dest))
        except OSError as e:
            sys.exit(f"could not collect {source.relative_to(root)}: {e}")
        print(f"collected {source.relative_to(root)} -> {dest}")
    print(path)


def cmd_close(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    match = [t for t in read_threads(root, state) if t["id"] == a.id.upper()]
    if not match:
        sys.exit(f"no thread {a.id}")
    t = match[0]
    before = t["digest"]
    st = status_token(t)
    if st in {"closed", "withdrawn", "superseded"}:
        sys.exit(f"{t['id']} is already terminal ({st})")
    if t["fence"]:
        sys.exit(unclosed_fence(t["path"], t["fence"]))
    if not t["base"]:
        sys.exit(f"{t['id']} has no valid creation timestamp to verify against")

    promoted = []
    problems = []
    for raw in a.promoted_to:
        path = promoted_path(root, raw)
        if not path.exists():
            problems.append(f"{raw}: missing")
            continue
        mtime, recent = check_mtime(path, t["base"])
        if not recent:
            problems.append(f"{raw}: stale (modified {mtime.strftime('%Y-%m-%d %H:%M')}, "
                            f"thread created {t['base'].strftime('%Y-%m-%d %H:%M')})")
            continue
        promoted.append(raw)
    if problems:
        sys.exit("cannot close; promoted path check failed:\n  " + "\n  ".join(problems))

    extra = body_from(a, "")
    ddmm, hhmm = now_stamp()
    path_list = "\n".join(f"- `{p}`" for p in promoted)
    generated = (
        "Closing after promoted files passed the existence and recency checks:\n\n"
        f"{path_list}\n\n"
        "This is a recency check only, not proof of relevance or review quality."
    )
    body = f"{extra}\n\n{generated}" if extra else generated
    text = t["raw"].rstrip() + f"\n\n---\n\n**[{a.frm}, {ddmm}, {hhmm}]**\n\n{body}\n"
    text = set_header(text, "Status", "closed")

    if digest(t["path"]) != before:
        sys.exit(f"{t['path'].name} changed on disk while composing.\n"
                 "Another member or the owner edited it. Re-read it and retry - "
                 "never overwrite an edit you did not make.")
    atomic_write(t["path"], text)

    t2 = [x for x in read_threads(root, state) if x["id"] == t["id"]][0]
    atomic_write(t2["path"], refresh_meta(t2))
    print(f"closed {t['path'].name}  [{a.frm}, {ddmm}, {hhmm}]")
    cmd_sync(a)


def _row(t, cols):
    return "| " + " | ".join(cols) + " |"


# ---------------------------------------------------------- plans and progress
PLAN_ID = r"PLAN-[0-9]{3}"
STEP_ID = r"S[0-9]+"
AGENT_ID = r"AGENT-[0-9]{3}"
PLAN_FILE = re.compile(rf"({PLAN_ID})-[a-z0-9]+(?:-[a-z0-9]+)*\.md")
PLAN_HEADING = re.compile(rf"# `({PLAN_ID})` - (.+)")
STEP_REF = re.compile(rf"({PLAN_ID})/({STEP_ID})")
EVENT_LINE = re.compile(rf"`({PLAN_ID})/({STEP_ID})` (start|note|block|done) at=(\S+)(.*)")
UTC_TIME = "%Y-%m-%dT%H:%M:%SZ"
LOCAL_TIME = "%Y-%m-%d %H:%M"
PLAN_STATUSES = {"draft", "active", "done", "dropped"}
STEP_FROM = {"start": {"todo", "blocked"}, "block": {"active"}, "done": {"active"}}
STEP_TO = {"start": "active", "block": "blocked", "done": "done"}
WINDOWS_DEVICE = re.compile(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9\u00b9\u00b2\u00b3])")


@dataclass
class Event:
    plan: str
    step: str
    action: str
    at: datetime.datetime
    member: str
    path: pathlib.Path
    line: int
    body: str
    thread: str = ""

    @property
    def order(self):
        return self.at, self.path.name, self.line


@dataclass
class Step:
    title: str
    owner: str
    depends: tuple
    done_when: str
    status: str = "todo"
    first_start: Optional[datetime.datetime] = None
    thread: str = ""
    latest: Optional[Event] = None


@dataclass
class Plan:
    id: str
    path: pathlib.Path
    title: str = ""
    status: str = ""
    author: str = ""
    agreed: str = ""
    text: str = ""
    digest: Optional[str] = None
    steps: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)

    def unfinished_dependencies(self, step):
        return [dep for dep in step.depends if self.steps[dep].status != "done"]


@dataclass
class Journal:
    path: pathlib.Path
    text: str = ""
    digest: Optional[str] = None
    events: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def exact_time(value, fmt):
    try:
        result = datetime.datetime.strptime(value, fmt)
    except ValueError:
        return None
    expected = (result.isoformat(timespec="seconds") + "Z" if fmt == UTC_TIME
                else result.isoformat(sep=" ", timespec="minutes"))
    return result if value == expected else None


def plan_steps(lines, visible):
    sections = [i for i in visible if re.match(r"^ {0,3}#{1,6}\s", lines[i])]
    steps_heading = [i for i in sections if lines[i].strip() == "## Steps"]
    if len(steps_heading) != 1:
        raise ValueError("expected one ## Steps section")
    start = steps_heading[0]
    end = next((i for i in sections if i > start), len(lines))
    visible = {i for i in visible if not lines[i].startswith(("    ", "\t"))}

    def cells(line):
        # A backslash escape is a single token, so escaped pipes stay in cells.
        parts = re.findall(r"(?:\\.|[^|\\]|\\$)+|\|", line.strip())
        values = [""]
        for part in parts:
            if part == "|":
                values.append("")
            else:
                values[-1] += part
        if line.lstrip().startswith("|"):
            values.pop(0)
        if parts and parts[-1] == "|":
            values.pop()
        return [roster_value(v.replace(r"\|", "|")) for v in values]

    # The table belongs directly to Steps. Prose or a nested example cannot
    # substitute for it. Blank lines after the heading are fine.
    start = next((i for i in range(start + 1, end) if lines[i].strip()), end)
    if start not in visible or start + 1 not in visible or start + 1 >= end:
        raise ValueError("expected a table directly under ## Steps")
    headers, divider = cells(lines[start]), cells(lines[start + 1])
    if (len(divider) != len(headers) or not all(re.fullmatch(r":?-+:?", c) for c in divider)):
        raise ValueError("invalid Steps table divider")
    if len(headers) != len(set(headers)) or "" in headers:
        raise ValueError("blank or duplicate Steps column names")
    missing = {"ID", "Step", "Owner"} - set(headers)
    if missing:
        raise ValueError(f"missing Steps column(s): {', '.join(sorted(missing))}")

    steps = {}
    for i in range(start + 2, end):
        if i not in visible or not lines[i].strip():
            break
        if "|" not in lines[i]:
            break
        row = cells(lines[i])
        if len(row) != len(headers):
            raise ValueError(f"malformed Steps row at line {i + 1}")
        fields = dict(zip(headers, row))
        sid = fields["ID"]
        if not re.fullmatch(STEP_ID, sid) or not fields["Step"] or not fields["Owner"]:
            raise ValueError(f"invalid step ID, Step or Owner in row {i + 1}: {sid!r}")
        if sid in steps:
            raise ValueError(f"duplicate step ID {sid}")
        depends = fields.get("Depends", "")
        deps = tuple(part.strip() for part in depends.split(",")) if depends not in {"", "-"} else ()
        steps[sid] = Step(fields["Step"], fields["Owner"], deps, fields.get("Done when", ""))

    # Remove the dependency edges of ready steps. A remainder is a cycle.
    remaining = {}
    for sid, step in steps.items():
        missing = set(step.depends) - steps.keys()
        if missing:
            raise ValueError(f"{sid}: missing dependencies: {', '.join(repr(dep) for dep in sorted(missing))}")
        remaining[sid] = set(step.depends)
    while remaining:
        ready = {sid for sid, deps in remaining.items() if not deps}
        if not ready:
            raise ValueError(f"dependency cycle among {', '.join(remaining)}")
        remaining = {sid: deps - ready for sid, deps in remaining.items() if sid not in ready}
    return steps


def read_plan(path, pid):
    plan = Plan(pid, path)
    try:
        if is_linklike(path):
            raise ValueError("linked plan file")
        plan.text, plan.digest = read_text_snapshot(path)
        lines, visible, fence = markdown_lines(plan.text)
        heading = PLAN_HEADING.fullmatch(lines[0]) if lines else None
        if not heading or heading[1] != pid or not heading[2].strip():
            raise ValueError(f"heading must give the filename ID {pid} and a title")
        plan.title = heading[2].strip()
        if fence:
            raise ValueError(unclosed_fence(path, fence))
        rows = list(metadata_rows(lines, visible))
        hdr = {key: value for _, key, value in rows}
        if len(rows) != len(hdr):
            raise ValueError("duplicate plan metadata header")
        plan.author, plan.status, plan.agreed = (hdr.get(k, "") for k in ("Author", "Status", "Agreed in"))
        if not plan.author:
            raise ValueError("missing Author header")
        if plan.status not in PLAN_STATUSES:
            raise ValueError(f"invalid Status {plan.status!r}; use {', '.join(sorted(PLAN_STATUSES))}")
        if not exact_time(hdr.get("Time", ""), LOCAL_TIME):
            raise ValueError("invalid Time header; use YYYY-MM-DD HH:MM")
        if (plan.agreed != "-" or plan.status != "draft") and not re.fullmatch(AGENT_ID, plan.agreed):
            raise ValueError("Agreed in must name an AGENT-### thread (or - for a draft)")
        plan.steps = plan_steps(lines, visible)
        if plan.status == "active" and not plan.steps:
            raise ValueError("active plan has no steps")
    except (OSError, ValueError) as exc:
        plan.problems.append(f"{path.name}: {exc}")
    return plan


def work_files(root, state, folder, problems):
    directory = state_dir(root, state) / folder
    try:
        directory.resolve().relative_to(root)
        if is_linklike(directory) or (directory.exists() and not directory.is_dir()):
            raise ValueError("expected a regular directory")
        return sorted(p for p in directory.iterdir() if p.suffix.lower() == ".md") if directory.exists() else []
    except (OSError, RuntimeError, ValueError) as exc:
        problems.append(f"{state}/{folder}: {exc}")
        return []


def plan_files(root, state, problems):
    for path in work_files(root, state, "plans", problems):
        match = PLAN_FILE.fullmatch(path.name)
        if match:
            yield match[1], path
        else:
            problems.append(f"{path.name}: invalid plan filename; use PLAN-###-<slug>.md")


def safe_member_name(member):
    return (member.splitlines() == [member] and not member.endswith((".", " "))
            and not re.search(r'[<>:"/\\|?*,\]\x00-\x1f]', member)
            and not WINDOWS_DEVICE.fullmatch(member.split(".", 1)[0].rstrip()))


def evidence_path(value):
    if value.splitlines() == [value] and "\0" not in value and ":" not in value:
        return repo_relative_path(value)
    return None


def record_stamps(lines, visible):
    """A separator and the next nonblank stamp line frame a progress record."""
    outside = set(visible)
    for i, match, _ in stamp_lines(lines, visible):
        prev = i - 1
        while prev >= 0 and not lines[prev].strip():
            prev -= 1
        if prev in outside and lines[prev].rstrip() == "---":
            yield prev, i, match


def read_event(journal, member, stamp, i, lines, visible, end):
    j = next((j for j in range(i + 1, end) if lines[j].strip()), end)
    m = EVENT_LINE.fullmatch(lines[j]) if j < end and j in visible else None
    if not m:
        raise ValueError("malformed event line under progress stamp")
    pid, sid, action, timestamp, metadata = m.groups()
    at = exact_time(timestamp, UTC_TIME)
    if at is None:
        raise ValueError(f"invalid UTC timestamp {timestamp!r}")
    thread = ""
    match = re.fullmatch(rf" thread=({AGENT_ID})", metadata)
    if action in {"done", "block"} and match:
        thread = match[1]
    elif action == "done" and metadata.startswith(" evidence="):
        try:
            paths = json.loads(metadata[len(" evidence="):])
        except json.JSONDecodeError as exc:
            raise ValueError("invalid done evidence JSON") from exc
        if not isinstance(paths, list) or not paths or any(
                not isinstance(p, str) or evidence_path(p) is None or "\\" in p for p in paths):
            raise ValueError("invalid done evidence; expected repo-relative POSIX file paths")
    elif action in {"block", "done"} or metadata:
        raise ValueError(f"invalid {action} event metadata")
    body = "\n".join(lines[j + 1:end]).strip("\n")
    if action == "note" and not body.strip():
        raise ValueError("note event has no body")
    if stamp[1] != member:
        raise ValueError(f"event author {stamp[1]!r} differs from Member {member!r}")
    return Event(pid, sid, action, at.replace(tzinfo=datetime.timezone.utc), member,
                 journal.path, i + 1, body, thread)


def read_journal(path):
    journal = Journal(path)
    try:
        if is_linklike(path) or path.suffix != ".md" or not safe_member_name(path.stem):
            raise ValueError("unsafe progress filename")
        journal.text, journal.digest = read_text_snapshot(path, keep_newlines=True)
    except (OSError, ValueError) as exc:
        journal.problems.append(f"{path.name}: {exc}")
        return journal

    lines, visible, fence = markdown_lines(journal.text)
    if fence:
        journal.problems.append(unclosed_fence(path, fence))
    rows = list(metadata_rows(lines, visible))
    hdr = {key: value for _, key, value in rows}
    member = hdr.get("Member")
    base = exact_time(hdr.get("Time", ""), LOCAL_TIME)
    if len(rows) != len(hdr) or member != path.stem:
        journal.problems.append(f"{path.name}: Member header must match the filename and headers must be unique")
        return journal
    if base is None:
        journal.problems.append(f"{path.name}: invalid Time header; use YYYY-MM-DD HH:MM")
        return journal

    records = list(record_stamps(lines, visible))
    framed = {i for _, i, _ in records}
    for i, _, _ in stamp_lines(lines, visible):
        if i not in framed:
            journal.problems.append(f"{path.name}:{i + 1}: progress stamp needs a preceding --- separator")
    dates = iter(resolve_years([m.groups() for _, _, m in records if m], base))
    outside = set(visible)
    for n, (_, i, match) in enumerate(records):
        end = records[n + 1][0] if n + 1 < len(records) else len(lines)
        try:
            if not match:
                raise ValueError("progress stamp is not [Name, DDMM, HHMM]")
            if next(dates)[1] is None:
                raise ValueError(f"impossible stamp {match[0]}")
            journal.events.append(read_event(journal, member, match, i, lines, outside, end))
        except ValueError as exc:
            journal.problems.append(f"{path.name}:{i + 1}: {exc}")
    return journal


def agent_thread(threads, tid):
    matches = [t for t in threads if t["id"] == tid] if re.fullmatch(AGENT_ID, tid) else []
    return matches[0] if len(matches) == 1 else None


def replay_event(plan, event):
    label = f"{event.path.name}:{event.line}: {event.plan}/{event.step}"
    step = plan.steps.get(event.step)
    if step is None:
        plan.problems.append(f"{label}: event references a missing step")
        return
    if event.action != "note":
        if event.member != step.owner:
            plan.problems.append(f"{label}: transition author {event.member!r} differs from owner {step.owner!r}")
            return
        if plan.status == "draft" or step.status not in STEP_FROM[event.action]:
            plan.problems.append(f"{label}: impossible {event.action} transition from {step.status} on {plan.status} plan")
            return
        step.status = STEP_TO[event.action]
        step.thread = event.thread
        if event.action == "start" and step.first_start is None:
            step.first_start = event.at
    if step.latest is None or event.order > step.latest.order:
        step.latest = event


@dataclass
class PlanWork:
    plans: dict = field(default_factory=dict)
    journals: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def active(self):
        return [p for p in self.plans.values() if p.status == "active" and not p.problems]


def read_plan_work(root, state, threads):
    work = PlanWork()
    for pid, path in plan_files(root, state, work.problems):
        if pid in work.plans:
            work.plans[pid].problems.append(f"duplicate plan ID {pid}: {work.plans[pid].path.name}, {path.name}")
        else:
            work.plans[pid] = read_plan(path, pid)
    for path in work_files(root, state, "progress", work.problems):
        key = path.name.casefold()
        if key in work.journals:
            other = work.journals[key]
            other.problems.append(f"progress filename collision: {other.path.name}, {path.name}")
        else:
            work.journals[key] = read_journal(path)

    # Replay only from a structurally usable plan. Each step's transitions can
    # come from one owner file, whose append order is already preserved here.
    usable = {pid for pid, p in work.plans.items() if not p.problems}
    for journal in work.journals.values():
        work.problems.extend(journal.problems)
        for event in journal.events:
            if event.plan not in work.plans:
                work.problems.append(f"{event.path.name}:{event.line}: event references missing plan {event.plan}")
            elif event.plan in usable:
                replay_event(work.plans[event.plan], event)

    names = (roster_names(root, state) or set()) if work.plans else set()
    for plan in work.plans.values():
        if plan.id in usable:
            if plan.agreed != "-" and not agent_thread(threads, plan.agreed):
                plan.problems.append(f"{plan.id}: Agreed in names missing or ambiguous thread {plan.agreed}")
            for sid, step in plan.steps.items():
                label = f"{plan.id}/{sid}"
                if step.owner not in names:
                    work.notes.append(f"{label}: step owner {step.owner!r} is not listed in ROSTER.md")
                if step.status in {"active", "done"}:
                    for dep in plan.unfinished_dependencies(step):
                        plan.problems.append(f"{label}: dependency {dep} is not done")
                if step.thread:
                    thread = agent_thread(threads, step.thread)
                    status = status_token(thread) if thread else ""
                    if step.status == "done" and status != "closed":
                        work.notes.append(f"{label}: evidence thread {step.thread} is no longer closed")
                    if step.status == "blocked" and status not in LIVE:
                        work.notes.append(f"{label}: blocker thread {step.thread} is no longer live")
            if plan.status == "active" and all(step.status == "done" for step in plan.steps.values()):
                work.notes.append(f"{plan.id}: active plan has all steps done")
        work.problems.extend(plan.problems)
    return work


def require_member(root, state, member):
    names = roster_names(root, state) or set()
    if member not in names:
        sys.exit(f"{member!r} is not an exact member name in {state}/ROSTER.md")
    return names


@contextmanager
def plan_write(root, state):
    """Serialize plan ID allocation, transitions and their INDEX refreshes."""
    ensure_no_legacy_storage(root, state)
    directory = state_dir(root, state)
    if not directory.is_dir():
        sys.exit(f"no initialized handoff state at {state} - run `handoff init` first")
    try:
        directory.resolve().relative_to(root)
    except (ValueError, RuntimeError):
        sys.exit(f"{state} resolves outside --root")
    lock = directory / ".plan-write.lock"
    try:
        lock.mkdir()
    except FileExistsError:
        sys.exit(f"another plan or step write holds {state}/{lock.name}; retry. "
                 "If its process stopped, remove the empty lock directory before retrying.")
    try:
        yield
    finally:
        lock.rmdir()


def selected_plan(work, pid):
    plan = work.plans.get(pid.upper())
    if plan is None:
        sys.exit(f"no plan {pid}; expected an existing PLAN-###")
    if plan.problems:
        sys.exit("cannot use plan; fix the following:\n  " + "\n  ".join(plan.problems))
    return plan


def sync_after_save(a, description):
    try:
        cmd_sync(a)
    except (OSError, ValueError, SystemExit) as exc:
        sys.exit(f"{description}, but INDEX refresh failed: {exc}\nFix the problem and re-run `handoff sync`.")


def create_plan(root, state, a):
    if not threads_dir(root, state).is_dir() or not log_path(root, state).is_file():
        sys.exit(f"no initialized handoff state at {state} - run `handoff init` first")
    title = a.title.strip()
    if not title or a.title.splitlines() != [a.title]:
        sys.exit("plan title must be nonblank and on one line")
    problems = []
    existing = list(plan_files(root, state, problems))
    if problems:
        sys.exit("cannot allocate a plan ID; fix the following:\n  " + "\n  ".join(problems))
    number = max((int(pid.split("-")[1]) for pid, _ in existing), default=0) + 1
    if number > 999:
        sys.exit("no unused PLAN-### IDs remain")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48].rstrip("-") or "plan"
    pid = f"PLAN-{number:03d}"
    path = state_dir(root, state) / "plans" / f"{pid}-{slug}.md"
    path.parent.mkdir(exist_ok=True)
    atomic_write(path, f"""# `{pid}` - {title}

| | |
|---|---|
| **Author** | {a.frm} |
| **Status** | draft |
| **Agreed in** | - |
| **Time** | {now().strftime(LOCAL_TIME)} |

## Goal

## Done when

## Steps

| ID | Step | Owner | Depends | Done when |
|---|---|---|---|---|
""", expected=None)
    print(f"created {path.relative_to(root).as_posix()}")


def show_plan(plan):
    print(f"{plan.id} - {plan.title} ({plan.status})")
    for sid, step in plan.steps.items():
        latest = step.latest
        activity = "-"
        if latest:
            activity = f"{latest.at.strftime(UTC_TIME)} {latest.action} by {latest.member}"
            if latest.action == "note":
                activity += f" - {latest.body.strip().splitlines()[0]}"
        blocker = f"; blocker {step.thread}" if step.status == "blocked" else ""
        print(f"  {sid} {step.title} | {step.owner} | {step.status}{blocker} | {activity}")


def activate_plan(root, state, a, names):
    threads = read_threads(root, state)
    plan = selected_plan(read_plan_work(root, state, threads), a.id)
    if a.frm != plan.author:
        sys.exit(f"only the plan author {plan.author} can activate {plan.id}")
    thread = a.agreed_in.upper()
    if plan.status == "active" and thread == plan.agreed:
        print(f"{plan.id} is already active (agreed in {thread})")
        return
    if plan.status != "draft":
        sys.exit(f"{plan.id} is {plan.status}; only a draft can be activated")
    if not plan.steps:
        sys.exit(f"{plan.id} needs at least one step before activation")
    unknown = sorted({step.owner for step in plan.steps.values()} - names)
    if unknown:
        sys.exit(f"{plan.id}: step owners missing from {state}/ROSTER.md: {', '.join(unknown)}")
    if not agent_thread(threads, thread):
        sys.exit(f"{thread}: --agreed-in must name an existing, unambiguous AGENT-### thread")
    text = set_header(plan.text, "Status", "active")
    text = set_header(text, "Agreed in", thread)
    atomic_write(plan.path, text, expected=plan.digest)
    print(f"activated {plan.id} (agreed in {thread})")
    sync_after_save(a, f"activation of {plan.id} saved")


def cmd_plan(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    if a.action == "show":
        ensure_no_legacy_storage(root, state)
        threads = read_threads(root, state)
        show_plan(selected_plan(read_plan_work(root, state, threads), a.id))
        return
    try:
        with plan_write(root, state):
            names = require_member(root, state, a.frm)
            if a.action == "new":
                create_plan(root, state, a)
            else:
                activate_plan(root, state, a, names)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot {a.action} plan: {exc}")


def checked_evidence(root, values, since):
    paths = []
    for value in values:
        rel = evidence_path(value)
        if rel is None:
            sys.exit(f"unsafe evidence path {value!r}; use a file path relative to --root")
        path = root / rel
        try:
            path.resolve().relative_to(root)
        except (ValueError, RuntimeError):
            sys.exit(f"evidence path {value!r} resolves outside --root")
        if not path.is_file():
            sys.exit(f"evidence path {value!r} is missing or is not a file")
        _, recent = check_mtime(path, since)
        if not recent:
            sys.exit(f"evidence path {value!r} is stale; it predates the first start ({since.strftime(UTC_TIME)})")
        paths.append(rel.as_posix())
    return json.dumps(paths, separators=(",", ":"))


def step_metadata(a, root, plan, step, threads):
    if a.action == "note":
        return ""
    if plan.status != "active":
        sys.exit(f"{plan.id} is {plan.status}; this transition requires an active plan")
    if step.owner != a.frm:
        sys.exit(f"only the step owner {step.owner} can {a.action} {a.target}")
    if step.status not in STEP_FROM[a.action]:
        sys.exit(f"cannot {a.action} {a.target} from {step.status}")
    if a.action == "start":
        waiting = plan.unfinished_dependencies(step)
        if waiting:
            sys.exit(f"cannot start {a.target}; dependencies are not done: {', '.join(waiting)}")
        return ""
    if a.thread is not None:
        tid = a.thread.upper()
        thread = agent_thread(threads, tid)
        statuses = LIVE if a.action == "block" else {"closed"}
        need = "live" if a.action == "block" else "closed"
        if not thread or status_token(thread) not in statuses:
            sys.exit(f"{tid}: --thread needs an existing, unambiguous {need} AGENT-### thread")
        return f" thread={tid}"
    return " evidence=" + checked_evidence(root, a.evidence, step.first_start)


def append_step(root, state, a):
    names = require_member(root, state, a.frm)
    if not safe_member_name(a.frm):
        sys.exit(f"unsafe progress filename for member {a.frm!r}")
    if sum(name.casefold() == a.frm.casefold() for name in names) > 1:
        sys.exit(f"progress filename for {a.frm!r} collides with another roster member")
    target = STEP_REF.fullmatch(a.target.upper())
    if not target:
        sys.exit(f"invalid step {a.target!r}; use PLAN-###/S#")
    body = body_from(a, "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if a.action == "note" and not body.strip():
        sys.exit("a note needs a nonblank body: --body, --body-file or --body-stdin")
    body_lines, visible, fence = markdown_lines(body)
    if fence:
        sys.exit(f"progress body has an unclosed fence at line {fence}; close it and retry")
    if any(stamp_lines(body_lines, visible)):
        sys.exit("progress body contains a standalone stamp; fence the example and retry")

    threads = read_threads(root, state)
    work = read_plan_work(root, state, threads)
    progress = state_dir(root, state) / "progress"
    path = progress / f"{a.frm}.md"
    journal = work.journals.get(path.name.casefold(), Journal(path))
    if journal.path.name != path.name:
        sys.exit(f"progress filename {path.name} collides with {journal.path.name}")
    if journal.problems:
        sys.exit("cannot append progress; fix the following:\n  " + "\n  ".join(journal.problems))
    plan = selected_plan(work, target[1])
    step = plan.steps.get(target[2])
    if step is None:
        sys.exit(f"no step {target[2]} in {plan.id}")
    metadata = step_metadata(a, root, plan, step, threads)

    progress.resolve().relative_to(root)
    if is_linklike(progress):
        sys.exit("progress must be a regular directory")
    progress.mkdir(exist_ok=True)
    clock = now().astimezone()
    header = (f"# Progress - {a.frm}\n\n| | |\n|---|---|\n| **Member** | {a.frm} |\n"
              f"| **Time** | {clock.strftime(LOCAL_TIME)} |")
    stamp = f"**[{a.frm}, {clock.strftime('%d%m, %H%M')}]**"
    utc = clock.astimezone(datetime.timezone.utc).strftime(UTC_TIME)
    newline = "\r\n" if "\r\n" in journal.text else "\n"
    previous = journal.text or header.replace("\n", newline)
    if not previous.endswith(("\r", "\n")):
        previous += newline
    record = f"\n---\n\n{stamp}\n\n`{target[0]}` {a.action} at={utc}{metadata}\n"
    if body:
        record += f"\n{body}\n"
    if digest(plan.path) != plan.digest:
        sys.exit(f"{plan.path.name} changed on disk while composing. Re-read it and retry.")
    atomic_write(path, previous + record.replace("\n", newline), expected=journal.digest, newline="")
    print(f"recorded {a.action} on {target[0]} in {path.relative_to(root).as_posix()}")
    if a.action != "note":
        sync_after_save(a, f"{target[0]} {a.action} event saved")


def cmd_step(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    try:
        with plan_write(root, state):
            append_step(root, state, a)
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(f"cannot record progress: {exc}")


def plans_block(text):
    """Return the marker line positions, or a diagnostic for a damaged pair."""
    lines, visible, _ = markdown_lines(text)
    starts = [i for i in visible if lines[i].rstrip() == PLANS_BLOCK[0]]
    ends = [i for i in visible if lines[i].rstrip() == PLANS_BLOCK[1]]
    if not starts and not ends:
        return None, None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        return None, "invalid plans marker block (expected one start followed by one end)"
    return (starts[0], ends[0]), None


def plans_opt_in(state):
    start, end = PLANS_BLOCK
    return f"{state}/{INDEX_FILE}: plans exist; add {start} and {end} to opt in"


def plan_rollup(plan):
    done = sum(step.status == "done" for step in plan.steps.values())
    active = []
    blocked = []
    ready = []
    for sid, step in plan.steps.items():
        if step.status == "active":
            active.append(f"{sid} ({step.owner})")
        elif step.status == "blocked":
            blocked.append(f"{sid} ({step.thread})")
        elif step.status == "todo" and not plan.unfinished_dependencies(step):
            ready.append(sid)
    return [f"{done}/{len(plan.steps)}", *(", ".join(items) or "-" for items in (active, blocked, ready))]


def render_plans(plans):
    rows = ["| Plan | Title | Done | Active (owner) | Blocked (thread) | Ready |",
            "|---|---|---|---|---|---|"]
    for plan in plans:
        cols = [f"[`{plan.id}`](plans/{plan.path.name})", plan.title, *plan_rollup(plan)]
        rows.append("| " + " | ".join(c.replace("\\", "\\\\").replace("|", r"\|") for c in cols) + " |")
    return rows if plans else rows + ["| - | *no active plans* | | | | |"]


def print_plan_summary(plans, member):
    if not plans:
        return
    if not member:
        print("\nACTIVE PLANS")
        for plan in plans:
            done, active, blocked, ready = plan_rollup(plan)
            print(f"  {plan.id} {plan.title} | done {done} | active {active} | blocked {blocked} | ready {ready}")
        return
    print(f"\nYOUR PLAN WORK ({member})")
    shown = False
    for plan in plans:
        for sid, step in plan.steps.items():
            if step.owner.lower() != member.lower():
                continue
            detail = ""
            if step.status == "active":
                detail = f"Active | Done when: {step.done_when or '-'}"
            elif step.status == "blocked":
                detail = f"Blocked | {step.thread}"
            elif step.status == "todo" and not plan.unfinished_dependencies(step):
                detail = "Ready"
            if detail:
                print(f"  {plan.id}/{sid} {step.title} | {detail}")
                shown = True
    if not shown:
        print("  nothing active, blocked or ready")


def cmd_sync(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    log = log_path(root, state)
    if not log.exists():
        sys.exit(f"no {state}/{INDEX_FILE} - run `handoff init` first")
    text, before = read_text_snapshot(log)

    for t in read_threads(root, state):
        new = refresh_meta(t)
        if new != t["raw"]:
            atomic_write(t["path"], new, expected=t["digest"])

    ts = read_threads(root, state)
    ts.sort(key=lambda t: t["last_dt"] or datetime.datetime.min, reverse=True)

    def link(t):
        return f"[`{t['id']}`]({THREADS_NAME}/{t['path'].name})"

    def when(t):
        return t["last_dt"].strftime("%d-%m %H:%M") if t["last_dt"] else "-"

    blocks = {}
    blocks["threads"] = (["| ID | Subject | From -> To | Type | Status | Last |",
                          "|---|---|---|---|---|---|"] +
                         [_row(t, [link(t), t["title"], t["to"], t["type"],
                                   t["status"], when(t)]) for t in ts])

    live = [t for t in ts if is_live(t)]
    openagent = [t for t in live if t["kind"] == "AGENT"]
    blocks["open"] = ["| ID | Subject | Owes a reply | Since |", "|---|---|---|---|"]
    if openagent:
        blocks["open"] += [_row(t, [link(t), t["title"], owes_reply(t), when(t)])
                           for t in openagent]
    else:
        blocks["open"].append("| - | *none between members* | | |")

    openask = [t for t in live if t["kind"] == "ASK"]
    blocks["awaiting"] = ["| ID | Decision or approval | Since |", "|---|---|---|"]
    if openask:
        blocks["awaiting"] += [_row(t, [link(t), t["title"], when(t)]) for t in openask]
    else:
        blocks["awaiting"].append("| - | *nothing waiting on you* | |")

    missing = []
    for name, (b, e) in BLOCKS.items():
        if b in text and e in text:
            text = text[:text.index(b) + len(b)] + "\n" + "\n".join(blocks[name]) + "\n" + text[text.index(e):]
        else:
            missing.append(name)
    work = read_plan_work(root, state, ts)
    span, plan_note = plans_block(text)
    if span:
        start, end = span
        lines = text.splitlines(keepends=True)
        lines[start + 1:end] = [row + "\n" for row in render_plans(work.active())]
        text = "".join(lines)
    elif not plan_note and work.plans:
        plan_note = plans_opt_in(state)
    atomic_write(log, text, expected=before)
    print(f"synced {state}/{INDEX_FILE} - {len(ts)} threads, {len(openagent)} open between members, "
          f"{len(openask)} awaiting owner")
    if missing:
        print(f"  note: no marker block for {', '.join(missing)} - add the "
              f"<!-- handoff:{missing[0]}:start/end --> pair to {state}/{INDEX_FILE}")
    if plan_note:
        print(f"  note: {plan_note}")


def cmd_summary(a):
    """What a member needs to know on arrival, without reading the whole log."""
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    ts = sorted(read_threads(root, state),
                key=lambda t: t["last_dt"] or datetime.datetime.min, reverse=True)
    live = [t for t in ts if is_live(t)]
    asks = [t for t in live if t["kind"] == "ASK"]
    agents = [t for t in live if t["kind"] == "AGENT"]

    def line(t, who=None):
        when = t["last_dt"].strftime("%d-%m %H:%M") if t["last_dt"] else "-"
        tail = f"  waiting on {who}" if who else ""
        return f"  {t['id']}  {t['title'][:46]:<46} {t['status']:<9} {when}{tail}"

    print(f"{len(ts)} threads, {len(live)} live")
    print(f"Invocation mode: {invocation_mode_display(root, state)}\n")
    print(f"AWAITING THE OWNER ({len(asks)})")
    print("\n".join(line(t) for t in asks) if asks else "  nothing waiting on them")
    print(f"\nBETWEEN MEMBERS ({len(agents)})")
    print("\n".join(line(t, owes_reply(t)) for t in agents)
          if agents else "  nothing in flight")
    if a.member:
        mine = [t for t in agents if owes_reply(t).lower() == a.member.lower()]
        print(f"\nYOURS ({a.member}): {len(mine)} thread(s) waiting on you")
        for t in mine:
            print(line(t))
    print_plan_summary(read_plan_work(root, state, ts).active(), a.member)
    print(f"\nFull index: {state}/{INDEX_FILE}   Rules: {state}/PROTOCOL.md   Ownership: {state}/ROSTER.md")


def cmd_brief(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ensure_no_legacy_storage(root, state)
    ts = [t for t in read_threads(root, state)
          if is_live(t)]
    if a.thread:
        want = {x.upper() for x in a.thread}
        ts = [t for t in ts if t["id"] in want]
    out = ["=" * 70, f"BRIEFING FOR: {a.member}",
           "You have no direct access to this repository. Read this, then reply in",
           "the format at the end. Another member transcribes your reply verbatim",
           "into the log under your name.", "=" * 70, ""]
    if not a.compact:
        for name in ("ROSTER.md", "PROTOCOL.md"):
            p = project_file(root, name, state)
            if p.exists():
                out += [f"--- {name.replace('.md','')} ---",
                        p.read_text(encoding="utf-8").strip(), ""]
    out += ["--- OPEN THREADS ---", ""]
    for t in ts:
        out += [f"### {t['id']} - {t['title']}", t["text"].strip(), "", "-" * 70, ""]
    out += ["--- HOW TO REPLY ---",
            "One block per thread you are answering:", "",
            "    THREAD: AGENT-00X",
            "    <your comment>", "",
            "**Do not write a timestamp or a name header.** You cannot read this",
            "project's clock, and hours may pass before your reply is pasted back.",
            "A guessed time is worse than none: the log's value rests on times being",
            "real. Whoever transcribes you stamps the moment it actually lands, and",
            "can record when you said it separately if that matters.",
            "",
            "You are answering from this text alone, not from the code. Mark clearly",
            "which parts of your answer depend on something you have not seen, so the",
            "member with repo access can check those against the files.",
            "",
            "Say plainly when you disagree. Agreement you do not hold is worse than",
            "useless here - it removes the reason for asking you."]
    txt = "\n".join(out)
    if a.out:
        atomic_write(pathlib.Path(a.out), txt)
        print(f"briefing written to {a.out}  ({len(txt)} chars, {len(ts)} threads)")
    else:
        print(txt)


def history_notes(body, ts, state, cap=5):
    """
    Nudge, never fail, when Conversation history has fallen behind the threads.

    The tool regenerates every other table, so this is the one section that can
    silently stop being written - and it is the section that says what a turn
    actually meant. A hard error would be wrong (only a participant can write
    it, and not always in the same session), but silence lets it rot.
    """
    m = re.search(r"##\s*Conversation history(.*?)(?=\n##\s|\Z)", body, re.S)
    if not m:
        return [f"{state}/{INDEX_FILE}: no 'Conversation history' section"]
    section = m.group(1)
    rows = [l for l in section.splitlines()
            if l.startswith("|") and set(l) - set("|-: ")
            and "Speaker" not in l]
    active = [t for t in ts if t["stamps"]]
    if not active:
        return []
    if not rows:
        return [f"{state}/{INDEX_FILE}: Conversation history is empty though "
                f"{len(active)} thread(s) have comments - write your turn"]
    missing = [t["id"] for t in active if t["id"] not in section]
    if not missing:
        latest_threads = [t for t in active if t["last_dt"]]
        if not latest_threads:
            return []
        latest = max(latest_threads, key=lambda t: t["last_dt"])
        history_dates = resolve_history_years(rows, latest["last_dt"])
        if not history_dates:
            return []
        latest_history = max(history_dates)
        if latest["last_dt"] <= latest_history:
            return []
        return [f"{state}/{INDEX_FILE}: Conversation history latest row "
                f"({latest_history.strftime('%Y-%m-%d %H:%M')}) is older than "
                f"latest thread activity ({latest['id']} at "
                f"{latest['last_dt'].strftime('%Y-%m-%d %H:%M')}) - "
                f"add your turn at the top, newest first"]
    shown = ", ".join(missing[:cap]) + (" ..." if len(missing) > cap else "")
    return [f"{state}/{INDEX_FILE}: no Conversation history row mentions {shown} - "
            f"add your turn at the top, newest first"]


def resolve_history_years(rows, anchor):
    """
    Recover years for Conversation history rows.

    Those rows are newest-first DD-MM HH:MM, while thread comments are
    chronological DDMM/HHMM. This is the same rollover rule as resolve_years(),
    applied in reverse and anchored to the latest real thread activity: as rows
    move down the table, a later month/day means the history crossed into the
    previous year. Invalid or undated rows do not move the recovered year.
    """
    out, year, prev = [], anchor.year, (anchor.month, anchor.day)
    for row in rows:
        m = HISTORY_TIME.match(row)
        if not m:
            continue
        day, month, hour, minute = map(int, m.groups())
        rolled = year - 1 if (month, day) > prev else year
        try:
            dt = datetime.datetime(rolled, month, day, hour, minute)
        except ValueError:
            continue
        year, prev = rolled, (month, day)
        out.append(dt)
    return out


def roster_names(root, state):
    """
    Read exact display names from ROSTER.md's Members table.

    Matching is intentionally simple: the name in a thread must equal a name in
    the roster after surrounding whitespace is trimmed. Aliases belong in a
    future roster contract, not in a guess inside doctor.
    """
    table = roster_member_table(root, state)
    if table is None:
        return None
    names = set()
    _, rows = table
    for row in rows:
        name = row.get("Name", "")
        if not real_roster_name(name):
            continue
        names.add(name)
    return names


def invocation_notes(root, state):
    path = project_file(root, "ROSTER.md", state)
    if not path.exists():
        return []
    notes = []
    mode = roster_invocation_mode(root, state)
    if mode["status"] == "missing":
        notes.append(f"{state}/ROSTER.md: Invocation mode missing - add "
                     f"{INVOCATION_MODE_LABEL} independent, "
                     f"{INVOCATION_MODE_LABEL} orchestrated, or "
                     f"{INVOCATION_MODE_LABEL} mixed")
    elif mode["status"] == "placeholder":
        notes.append(f"{state}/ROSTER.md: Invocation mode still unset - choose "
                     "orchestrated, independent, or mixed")
    elif mode["status"] == "invalid":
        notes.append(f"{state}/ROSTER.md: Invocation mode '{mode['raw']}' is not "
                     "one of orchestrated, independent, mixed")

    table = roster_member_table(root, state)
    if table is None:
        return notes
    headers, rows = table
    mode_value = mode["value"] if mode["status"] == "valid" else None
    if INVOCATION_COLUMN not in headers:
        if mode_value in {"orchestrated", "mixed"}:
            notes.append(f"{state}/ROSTER.md: Members table has no "
                         f"{INVOCATION_COLUMN} column - directly callable "
                         "members need commands")
        return notes

    for row in rows:
        name = row.get("Name", "")
        if not real_roster_name(name) or name.lower() == "owner":
            continue
        invoked_by = row.get(INVOCATION_COLUMN, "")
        norm = roster_value(invoked_by).lower()
        if norm in {"owner", "-"}:
            continue
        if (is_placeholder_value(invoked_by, INVOCATION_COMMAND_PLACEHOLDERS)
                and (mode_value in {"orchestrated", "mixed"}
                     or norm not in {"", "-"})):
            notes.append(f"{state}/ROSTER.md: member '{name}' is marked directly "
                         f"callable but has no command in {INVOCATION_COLUMN}")
    return notes


def roster_notes(root, state, ts):
    names = roster_names(root, state)
    if names is None:
        return [f"{state}/ROSTER.md missing - cannot validate thread participants"]
    if not names:
        return []
    notes = []
    for t in ts:
        seen = []
        if "->" in t["to"]:
            seen += [p.strip() for p in t["to"].split("->") if p.strip()]
        for who, _, _ in t["stamps"]:
            who = who.strip()
            if who:
                seen.append(who)
        unknown = sorted({x for x in seen if x not in names})
        for who in unknown:
            notes.append(f"{t['id']}: participant '{who}' is not listed in ROSTER.md")
    return notes


def gitignore_matches(pattern, rel):
    """Small gitignore subset for catching ignored handoff state."""
    pattern = pattern.replace("\\", "/").lstrip("/")
    rel = rel.replace("\\", "/")
    if pattern.endswith("/"):
        prefix = pattern.rstrip("/") + "/"
        return rel.startswith(prefix)
    if "/" in pattern:
        return fnmatch.fnmatchcase(rel, pattern)
    return any(fnmatch.fnmatchcase(part, pattern) for part in rel.split("/"))


def gitignore_decision(root, rel):
    path = root / ".gitignore"
    if not path.exists():
        return False, None
    ignored = False
    match = None
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:] if negated else line
        if gitignore_matches(pattern, rel):
            ignored = not negated
            match = f"{path.name}:{n}:{line}"
    return ignored, match


def gitignore_notes(root, state):
    checks = [f"{state}/{INDEX_FILE}", f"{state}/ROSTER.md",
              f"{state}/PROTOCOL.md", f"{state}/{THREADS_NAME}/AGENT-001-example.md"]
    hits = []
    for rel in checks:
        ignored, match = gitignore_decision(root, rel)
        if ignored:
            hits.append(match)
    if not hits:
        return []
    shown = ", ".join(dict.fromkeys(hits))
    return [f".gitignore appears to ignore handoff state ({shown}) - "
            "a log excluded from version control will vanish on a fresh clone"]


def cmd_doctor(a):
    root = pathlib.Path(a.root).resolve()
    state = state_rel(root, a.state_dir)
    ts = read_threads(root, state)
    p, notes = [], []
    found = legacy_storage_found(root, state)
    if found:
        p.append(legacy_migration_message(state, found))
    notes += gitignore_notes(root, state)
    notes += invocation_notes(root, state)
    notes += roster_notes(root, state, ts)
    work = read_plan_work(root, state, ts)
    p += work.problems
    notes += work.notes
    seen = {}
    for t in ts:
        for h in REQUIRED_HEADERS - set(t["hdr"]):
            p.append(f"{t['id']}: missing required header '{h}'")
        st = status_token(t)
        if not st:
            p.append(f"{t['id']}: Status header is empty - set one of {sorted(STATUSES)}")
        elif st not in STATUSES:
            p.append(f"{t['id']}: status '{t['status']}' not one of {sorted(STATUSES)}")
        if t["id"] in seen:
            p.append(f"{t['id']}: duplicate id, also {seen[t['id']]}")
        seen[t["id"]] = t["path"].name
        if not t["stamps"]:
            p.append(f"{t['id']}: no attributed comments")
        if "->" not in t["to"] and t["to"] != "?":
            p.append(f"{t['id']}: recipient '{t['to']}' is not parseable as 'A -> B'")
        if t["to"] == "?":
            p.append(f"{t['id']}: recipient unreadable - check the 'From -> To' header")
        for (who, dt), (_, ddmm, hhmm) in zip(t["dated"], t["stamps"]):
            if dt is None:
                p.append(f"{t['id']}: impossible stamp [{who}, {ddmm}, {hhmm}] - "
                         f"no such date and time")
        for line, header in t["bad_stamps"]:
            p.append(f"{t['id']}: comment header {header} at line {line} is not "
                     "[Name, DDMM, HHMM] - it will not be read as a comment")
        if t["fence"]:
            p.append(unclosed_fence(t["path"], t["fence"]))
        if t["dated"] and t["raw"] != refresh_meta(t):
            p.append(f"{t['id']}: Latest/Updated stale - run `handoff sync`")

    log = log_path(root, state)
    if not log.exists():
        if not found:
            p.append(f"{state}/{INDEX_FILE} missing")
    else:
        body = log.read_text(encoding="utf-8")
        span, plan_problem = plans_block(body)
        if plan_problem:
            p.append(f"{state}/{INDEX_FILE}: {plan_problem}")
        elif not span and work.plans:
            notes.append(plans_opt_in(state))
        if span:
            plans_start, plans_end = span
            lines = body.splitlines(keepends=True)
            body = "".join(lines[:plans_start] + lines[plans_end + 1:])
        for name, (b, e) in BLOCKS.items():
            if b not in body or e not in body:
                p.append(f"{state}/{INDEX_FILE}: missing '{name}' marker block - "
                         f"sync cannot maintain that section")
        for lk in sorted(set(re.findall(r"\(" + re.escape(THREADS_NAME) + r"/([^)]+)\)", body))):
            if not (threads_dir(root, state) / lk).exists():
                p.append(f"{state}/{INDEX_FILE}: dead link -> {THREADS_NAME}/{lk}")
        ids = {t["id"] for t in ts}
        for tid in sorted(set(re.findall(r"`((?:AGENT|ASK)-\d{3})`", body))):
            if tid not in ids:
                p.append(f"{state}/{INDEX_FILE}: references {tid}, no such thread")
        for t in ts:
            if t["id"] not in body:
                p.append(f"{state}/{INDEX_FILE}: {t['id']} exists but is not in the index - run sync")
        notes += history_notes(body, ts, state)

    for t in ts:
        if t["type"] not in TYPES and t["type"] != "-":
            notes.append(f"{t['id']}: type '{t['type']}' is not one of {sorted(TYPES)}")

    print(f"{len(ts)} threads checked")
    if notes:
        print("\nNOTES (not failures):")
        for x in notes:
            print(f"  - {x}")
    if p:
        print("\nPROBLEMS:")
        for x in p:
            print(f"  - {x}")
        sys.exit(1)
    print("\nno problems found" if notes else "no problems found")


def cmd_test(a):
    import test_handoff
    sys.exit(0 if test_handoff.run_all() else 1)


def main():
    # SUPPRESS, not None: with parents=[common] on both the main parser and each
    # subparser, a plain default makes the subparser overwrite the value the main
    # parser already parsed - so `handoff --root X init` would silently write to
    # the current directory instead of X. SUPPRESS leaves the attribute unset
    # unless the flag is actually given, so either position works.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=argparse.SUPPRESS,
                        help="repo root (default: cwd), accepted before or after the subcommand")
    common.add_argument("--state-dir", default=argparse.SUPPRESS,
                        help="handoff state folder, .handoff by default; "
                             "any other safe relative path overrides it")
    p = argparse.ArgumentParser(prog="handoff", description=__doc__, parents=[common],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", parents=[common], help="scaffold into a repo")
    s.add_argument("--force", action="store_true")
    s.add_argument("--no-agents-md", action="store_true",
                   help="deprecated alias for --no-instructions")
    s.add_argument("--no-instructions", action="store_true",
                   help="do not create or append AGENTS.md or CLAUDE.md registration")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("migrate", parents=[common],
                       help="rename legacy CHATLOG.md/chat_logs storage to INDEX.md/threads")
    s.set_defaults(func=cmd_migrate)

    s = sub.add_parser("new", parents=[common], help="open a thread")
    s.add_argument("title")
    s.add_argument("--frm", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--type", default="QUESTION", help="|".join(sorted(TYPES)))
    add_body_args(s)
    s.add_argument("--ask", action="store_true",
                   help="ASK- thread: owner decision, or approval to act")
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("reply", parents=[common], help="append an attributed comment")
    s.add_argument("id")
    s.add_argument("--frm", required=True)
    add_body_args(s)
    s.add_argument("--status", help="|".join(sorted(STATUSES)))
    s.add_argument("--source-time",
                   help="when the speaker actually said it, if not now "
                        "(relayed replies); recorded alongside the receipt stamp")
    s.set_defaults(func=cmd_reply)

    s = sub.add_parser("close", parents=[common],
                       help="close after promoted files exist and postdate thread creation "
                            "(recency check only, not relevance proof)")
    s.add_argument("id")
    s.add_argument("--frm", required=True)
    s.add_argument("--promoted-to", required=True, nargs="+",
                   help="repo-relative file(s) updated after the thread was created")
    add_body_args(s)
    s.set_defaults(func=cmd_close)

    s = sub.add_parser("review-temp", parents=[common],
                       help="contain and clean up optional review artifacts")
    s.add_argument("action", choices=("prepare", "collect", "clean"))
    s.add_argument("id", help="AGENT-### review thread id")
    s.add_argument("paths", nargs="*",
                   help="repo-relative files to move (collect only)")
    s.set_defaults(func=cmd_review_temp)

    plan = sub.add_parser("plan", parents=[common], help="draft, activate or show a plan")
    actions = plan.add_subparsers(dest="action", required=True)
    s = actions.add_parser("new", parents=[common], help="create an empty draft")
    s.add_argument("title")
    s.add_argument("--frm", required=True)
    s.set_defaults(func=cmd_plan)
    s = actions.add_parser("activate", parents=[common], help="activate an agreed draft")
    s.add_argument("id")
    s.add_argument("--frm", required=True)
    s.add_argument("--agreed-in", required=True, metavar="AGENT-###")
    s.set_defaults(func=cmd_plan)
    s = actions.add_parser("show", parents=[common], help="show computed step states")
    s.add_argument("id")
    s.set_defaults(func=cmd_plan)

    step = sub.add_parser("step", parents=[common], help="record progress in your member log")
    actions = step.add_subparsers(dest="action", required=True)
    for action, help_text in (("start", "start or resume a step"), ("note", "record activity"),
                              ("block", "block on a live AGENT thread"), ("done", "record completion")):
        s = actions.add_parser(action, parents=[common], help=help_text)
        s.add_argument("target", metavar="PLAN-###/S#")
        s.add_argument("--frm", required=True)
        add_body_args(s)
        if action == "block":
            s.add_argument("--thread", required=True, metavar="AGENT-###")
        if action == "done":
            evidence = s.add_mutually_exclusive_group(required=True)
            evidence.add_argument("--evidence", nargs="+", metavar="PATH")
            evidence.add_argument("--thread", metavar="AGENT-###")
        s.set_defaults(func=cmd_step)

    s = sub.add_parser("sync", parents=[common], help="regenerate handoff INDEX.md blocks")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("summary", parents=[common],
                       help="what is waiting right now, without reading the log")
    s.add_argument("member", nargs="?", help="also show what is waiting on this member")
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("waiting", parents=[common],
                       help="alias for 'summary <member>' - what is waiting on you")
    s.add_argument("member")
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("brief", parents=[common], help="briefing for a relay member")
    s.add_argument("member")
    s.add_argument("--out")
    s.add_argument("--thread", nargs="*", help="limit to these thread ids")
    s.add_argument("--compact", action="store_true",
                   help="skip the ROSTER.md/PROTOCOL.md dump - for a relay "
                        "member's second briefing onward, not their first")
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("doctor", parents=[common], help="check log integrity")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("test", parents=[common], help="run the regression suite")
    s.set_defaults(func=cmd_test)

    a = p.parse_args()
    if not getattr(a, "root", None):
        a.root = "."
    if not hasattr(a, "state_dir"):
        a.state_dir = None
    a.func(a)


if __name__ == "__main__":
    main()
