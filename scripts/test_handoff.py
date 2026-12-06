#!/usr/bin/env python3
"""
Regression suite for handoff.py. Run with `handoff.py test` or directly.

Covers the cases that have actually bitten: legacy Unicode headers, year
boundaries, an edit landing between a read and its write, who the index says
owes a reply, impossible timestamps, a status field emptied by hand, init run
from the copy installed in a repo, instruction-file registration, relay
stamping, optional review artifact cleanup, ignored handoff state, and index
completeness.
Stdlib only, no pytest.
"""
import argparse
import datetime
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
CLI = HERE / "handoff.py"
PASS, FAIL = [], []


def run(root, *args, expect_ok=True, stdin_text=None):
    r = subprocess.run([sys.executable, str(CLI), "--root", str(root), *args],
                       capture_output=True, text=True, input=stdin_text)
    if expect_ok and r.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
    return r


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  <- {detail}" if not cond and detail else ""))


def fresh():
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-test-"))
    run(d, "init")
    return d


def meta(root, name, state=".handoff"):
    return root / state / name


def logs(root, state=".handoff"):
    return root / state / "threads"


def remove_review_workspace(path):
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)
    for parent in (path.parent, path.parent.parent, path.parent.parent.parent):
        try:
            parent.rmdir()
        except OSError:
            break


def write_legacy_state(root, state=".handoff"):
    base = root / state
    old_threads = base / "chat_logs"
    old_threads.mkdir(parents=True)
    (base / "CHATLOG.md").write_text("""# CHATLOG

## Awaiting owner
<!-- handoff:awaiting:start -->
| ID | Decision or approval | Since |
|---|---|---|
| - | *nothing waiting on you* | |
<!-- handoff:awaiting:end -->

## Open threads
<!-- handoff:open:start -->
| ID | Subject | Owes a reply | Since |
|---|---|---|---|
| [`AGENT-001`](chat_logs/AGENT-001-legacy-layout.md) | Legacy layout | Codex | 01-01 12:00 |
<!-- handoff:open:end -->

## Conversation history

| Time | Speaker | Thread | Note |
|---|---|---|---|
| 01-01 12:00 | Opus | AGENT-001 | opened from the old chat_logs path |

## All messages
<!-- handoff:threads:start -->
| ID | Subject | From -> To | Type | Status | Last |
|---|---|---|---|---|---|
| [`AGENT-001`](chat_logs/AGENT-001-legacy-layout.md) | Legacy layout | Opus -> Codex | QUESTION | open | 01-01 12:00 |
<!-- handoff:threads:end -->
""", encoding="utf-8")
    (base / "ROSTER.md").write_text("""# ROSTER

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |
""", encoding="utf-8")
    (base / "PROTOCOL.md").write_text(
        "Members read .handoff/CHATLOG.md and write .handoff/chat_logs/.\n",
        encoding="utf-8")
    (base / "CONTRIBUTING.md").write_text(
        "Decisions about work go in chat_logs/ and CHATLOG.md indexes them.\n",
        encoding="utf-8")
    (old_threads / "AGENT-001-legacy-layout.md").write_text("""# `AGENT-001` - Legacy layout

| | |
|---|---|
| **From -> To** | Opus -> Codex |
| **Type** | QUESTION |
| **Status** | open |
| **Latest** | Opus, 01-01 12:00 (1 comments) |
| **Updated** | 2026-01-01 12:00 |
| **Time** | 2026-01-01 12:00 |

---

**[Opus, 0101, 1200]**

Written before the storage rename.
""", encoding="utf-8")


# ------------------------------------------------------------------ tests
def t_init():
    d = fresh()
    try:
        for f in ("PROTOCOL.md", "INDEX.md", "ROSTER.md", "CONTRIBUTING.md"):
            check(f"init writes .handoff/{f}", meta(d, f).exists())
        check("init creates .handoff/threads/", logs(d).is_dir())
        check("bare init leaves root instruction files alone",
              not (d / "AGENTS.md").exists() and not (d / "CLAUDE.md").exists())
        check("init leaves no root-level protocol files",
              not any((d / f).exists()
                      for f in ("PROTOCOL.md", "INDEX.md", "ROSTER.md",
                                "CONTRIBUTING.md", "threads")))
        body = meta(d, "INDEX.md").read_text(encoding="utf-8")
        for blk in ("awaiting", "open", "threads"):
            check(f"template has '{blk}' marker block",
                  f"<!-- handoff:{blk}:start -->" in body)
        check("template has an Open threads section", "## Open threads" in body)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_init_ships_the_tool():
    """A member without the skill folder must still be able to run the tool."""
    d = fresh()
    try:
        tool = d / ".handoff" / "handoff.py"
        check("init installs the CLI into the repo", tool.is_file())
        check("the installed copy is byte-identical",
              tool.read_bytes() == CLI.read_bytes())
        check("its test suite comes along",
              (d / ".handoff" / "test_handoff.py").is_file())
        r = subprocess.run([sys.executable, str(tool), "--root", str(d), "doctor"],
                           capture_output=True, text=True)
        check("the installed copy runs", r.returncode == 0, r.stdout + r.stderr)

        # Re-running must not duplicate the section or clobber what is there.
        (d / "AGENTS.md").write_text("# Mine\n\nkeep this\n", encoding="utf-8")
        run(d, "init")
        ag2 = (d / "AGENTS.md").read_text(encoding="utf-8")
        check("re-init preserves existing AGENTS.md content", "keep this" in ag2)
        check("init points AGENTS.md at the protocol", "PROTOCOL.md" in ag2)
        check("AGENTS.md points at .handoff/PROTOCOL.md", ".handoff/PROTOCOL.md" in ag2)
        check("AGENTS.md names the in-repo tool", ".handoff/handoff.py" in ag2)
        check("AGENTS.md tells members to pass their own name to summary",
              "summary <you>" in ag2)
        check("AGENTS.md sends members to ROSTER.md for invocation mode",
              "invocation mode" in ag2.lower(), ag2)
        run(d, "init")
        ag3 = (d / "AGENTS.md").read_text(encoding="utf-8")
        check("re-init does not duplicate the pointer section",
              ag3.count("## Multi-agent protocol") == 1)

        e = pathlib.Path(tempfile.mkdtemp(prefix="handoff-noag-"))
        try:
            run(e, "init", "--no-agents-md")
            check("--no-agents-md leaves AGENTS.md alone", not (e / "AGENTS.md").exists())
        finally:
            shutil.rmtree(e, ignore_errors=True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_init_registers_existing_instruction_files_once():
    """
    Root instruction files are registration hooks, not ongoing handoff state.

    A project may already have AGENTS.md, CLAUDE.md, both, or neither. init
    should point existing harness files at the state folder once, then leave
    them alone; the mutable handoff work belongs under .handoff/.
    """
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-existing-instructions-"))
    try:
        (d / "AGENTS.md").write_text("# Agents\n\nkeep agents\n", encoding="utf-8")
        (d / "CLAUDE.md").write_text("# Claude\n\nkeep claude\n", encoding="utf-8")
        run(d, "init")

        ag = (d / "AGENTS.md").read_text(encoding="utf-8")
        cl = (d / "CLAUDE.md").read_text(encoding="utf-8")
        check("init registers an existing AGENTS.md", ".handoff/PROTOCOL.md" in ag)
        check("init registers an existing CLAUDE.md", ".handoff/PROTOCOL.md" in cl)
        check("registration preserves AGENTS.md content", "keep agents" in ag)
        check("registration preserves CLAUDE.md content", "keep claude" in cl)

        before = {name: (d / name).read_text(encoding="utf-8")
                  for name in ("AGENTS.md", "CLAUDE.md")}
        run(d, "init")
        run(d, "new", "After register", "--frm", "Opus", "--to", "Codex",
            "--body", "x")
        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "y",
            "--status", "answered")
        run(d, "sync")
        after = {name: (d / name).read_text(encoding="utf-8")
                 for name in ("AGENTS.md", "CLAUDE.md")}
        check("handoff commands do not touch registered instruction files",
              before == after)

        e = pathlib.Path(tempfile.mkdtemp(prefix="handoff-no-instructions-"))
        try:
            run(e, "init", "--no-instructions")
            check("--no-instructions leaves root instruction files alone",
                  not (e / "AGENTS.md").exists() and not (e / "CLAUDE.md").exists())
        finally:
            shutil.rmtree(e, ignore_errors=True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_init_can_use_custom_state_dir():
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-custom-state-"))
    custom = ".team-handoff"
    try:
        (d / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        run(d, "init", "--state-dir", custom)
        check("init can write state under a custom directory",
              meta(d, "INDEX.md", custom).is_file())
        check("custom init does not also create .handoff", not (d / ".handoff").exists())
        ag = (d / "AGENTS.md").read_text(encoding="utf-8")
        check("registration points at custom PROTOCOL.md",
              f"{custom}/PROTOCOL.md" in ag)
        check("registration names custom handoff.py",
              f"{custom}/handoff.py" in ag)
        run(d, "new", "Custom state", "--frm", "Opus", "--to", "Codex",
            "--body", "x", "--state-dir", custom)
        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "y",
            "--status", "answered", "--state-dir", custom)
        check("commands work against custom state when explicit",
              bool(list(logs(d, custom).glob("AGENT-001-*.md"))))
        out = run(d, "summary", "Opus", "--state-dir", custom).stdout
        check("summary works against custom state",
              "YOURS (Opus): 1 thread(s)" in out, out)
        run(d, "doctor", "--state-dir", custom)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_migrate_legacy_storage():
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-legacy-storage-"))
    try:
        write_legacy_state(d)

        r = run(d, "summary", expect_ok=False)
        check("commands refuse legacy storage before migration",
              r.returncode != 0 and "handoff migrate" in r.stderr,
              r.stdout + r.stderr)

        r = run(d, "doctor", expect_ok=False)
        check("doctor reports legacy storage",
              r.returncode != 0 and "legacy handoff storage" in r.stdout,
              r.stdout + r.stderr)

        run(d, "migrate")
        check("migrate renames CHATLOG.md to INDEX.md",
              meta(d, "INDEX.md").is_file() and not meta(d, "CHATLOG.md").exists())
        check("migrate renames chat_logs to threads",
              logs(d).is_dir() and not (d / ".handoff" / "chat_logs").exists())
        check("migrated thread file is preserved",
              (logs(d) / "AGENT-001-legacy-layout.md").is_file())

        body = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("migrate rewrites index links",
              "threads/AGENT-001-legacy-layout.md" in body and "chat_logs/" not in body,
              body)
        check("migrate leaves history prose unchanged",
              "opened from the old chat_logs path" in body,
              body)
        proto = meta(d, "PROTOCOL.md").read_text(encoding="utf-8")
        contrib = meta(d, "CONTRIBUTING.md").read_text(encoding="utf-8")
        check("migrate rewrites state docs",
              "INDEX.md" in proto and "threads/" in proto
              and "INDEX.md" in contrib and "threads/" in contrib,
              proto + contrib)

        r = run(d, "doctor")
        check("doctor accepts migrated storage", r.returncode == 0, r.stdout + r.stderr)
        out = run(d, "summary", "Codex").stdout
        check("summary reads migrated threads",
              "YOURS (Codex): 1 thread(s)" in out and "AGENT-001" in out,
              out)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_migrate_refuses_split_storage():
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-split-storage-"))
    try:
        write_legacy_state(d)
        meta(d, "INDEX.md").write_text("new index\n", encoding="utf-8")
        logs(d).mkdir()
        r = run(d, "migrate", expect_ok=False)
        check("migrate refuses to overwrite current storage",
              r.returncode != 0 and "cannot migrate" in r.stderr,
              r.stdout + r.stderr)
        check("migrate leaves legacy index untouched on conflict",
              meta(d, "CHATLOG.md").is_file())
        check("migrate leaves legacy threads untouched on conflict",
              (d / ".handoff" / "chat_logs" / "AGENT-001-legacy-layout.md").is_file())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_state_dir_rejects_unsafe_paths():
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-bad-state-"))
    try:
        for label, bad in [("parent segment", "../evil"),
                           ("absolute path", str(d / "outside"))]:
            r = run(d, "init", "--state-dir", bad, expect_ok=False)
            check(f"state dir rejects {label}", r.returncode != 0)
            check(f"state dir {label} failure is clean",
                  "safe relative path" in r.stderr and "Traceback" not in r.stderr,
                  r.stdout + r.stderr)
        check("unsafe state dirs do not create parent output",
              not (d.parent / "evil").exists())
        check("unsafe state dirs do not create absolute output",
              not (d / "outside").exists())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_init_ignores_vendor_directories():
    """
    .claude/ and .agents/ get no special treatment - not even avoidance logic.

    init always writes .handoff/ and never reads or writes anything under a
    vendor directory. This is a narrower claim than the old special-casing
    tests made (there is no more branching on these names to test), but the
    one thing worth a permanent regression guard is that init never touches
    another tool's own files sitting in a directory that happens to share a
    dot-prefix convention.
    """
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-vendor-dirs-"))
    try:
        (d / ".claude").mkdir()
        (d / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (d / ".claude" / "commands").mkdir()
        (d / ".agents").mkdir()
        (d / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
        run(d, "init")
        check("init uses .handoff regardless of .claude/.agents being present",
              (d / ".handoff" / "INDEX.md").is_file())
        check("nothing is written into .claude", not (d / ".claude" / "INDEX.md").exists())
        check("nothing is written into .agents", not (d / ".agents" / "INDEX.md").exists())
        check("an unrelated file already in .claude is untouched",
              (d / ".claude" / "settings.json").read_text(encoding="utf-8") == "{}")
        check("an unrelated directory already in .claude is untouched",
              (d / ".claude" / "commands").is_dir())
        cl = (d / "CLAUDE.md").read_text(encoding="utf-8")
        check("CLAUDE.md registration names .handoff", ".handoff/" in cl)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_init_needs_the_skill_folder():
    """
    The copy installed at .handoff/handoff.py ships no templates, so its init
    cannot work. It used to die part-way through scaffolding with a bare
    FileNotFoundError - the least useful thing to hand the one member who has no
    skill folder to compare against, and it left a half-built repo behind.
    """
    d = fresh()
    e = pathlib.Path(tempfile.mkdtemp(prefix="handoff-target-"))
    try:
        tool = d / ".handoff" / "handoff.py"
        r = subprocess.run([sys.executable, str(tool), "--root", str(e), "init"],
                           capture_output=True, text=True)
        check("init from the installed copy fails", r.returncode != 0)
        check("it explains rather than raising", "Traceback" not in r.stderr, r.stderr)
        check("it points at the skill checkout", "skill" in r.stderr.lower(), r.stderr)
        check("it scaffolds nothing before giving up",
              not (e / ".handoff" / "threads").exists()
              and not (e / ".handoff" / "PROTOCOL.md").exists())
        check("every other subcommand still runs from the installed copy",
              subprocess.run([sys.executable, str(tool), "--root", str(d), "doctor"],
                             capture_output=True, text=True).returncode == 0)
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(e, ignore_errors=True)


def t_init_inside_skill_skips_installed_copy():
    """
    The skill repo can dogfood the protocol without creating a second CLI copy.

    The authoritative tool is already scripts/handoff.py. Installing another
    copy under .handoff/ would give this repo two CLIs that can drift apart.
    """
    source = HERE.parent
    d = pathlib.Path(tempfile.mkdtemp(prefix="handoff-skill-"))
    try:
        skill = d / "agents-collaboration-protocol"
        skill.mkdir()
        for name in ("SKILL.md", "README.md"):
            shutil.copy2(source / name, skill / name)
        for name in ("scripts", "assets", "references"):
            shutil.copytree(source / name, skill / name)
        tool = skill / "scripts" / "handoff.py"
        r = subprocess.run([sys.executable, str(tool), "--root", str(skill), "init"],
                           capture_output=True, text=True)
        check("self-init succeeds in the skill checkout", r.returncode == 0,
              r.stdout + r.stderr)
        check("self-init writes the log scaffold", meta(skill, "INDEX.md").is_file())
        proto = meta(skill, "PROTOCOL.md").read_text(encoding="utf-8")
        check("self-init writes a protocol pointer", "references/protocol.md" in proto)
        check("self-init avoids a duplicate protocol copy",
              proto != (skill / "references" / "protocol.md").read_text(encoding="utf-8"))
        check("self-init skips a duplicate installed CLI",
              not (skill / ".handoff" / "handoff.py").exists(), r.stdout)
        check("self-init tells members which CLI to use",
              "use scripts/handoff.py here" in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_body_input():
    """Long or quoted comments must not have to survive a shell."""
    d = fresh()
    try:
        awkward = 'He said "run `git log --oneline | head -3`" -- then $PATH broke.\n\nTwo paragraphs.'
        f = d / "msg.md"
        f.write_text(awkward, encoding="utf-8")
        run(d, "new", "Quoting", "--frm", "Opus", "--to", "Codex", "--body-file", str(f))
        th = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        check("--body-file lands verbatim", awkward in th, th[-300:])

        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body-stdin",
            stdin_text="from stdin, with 'quotes' and | pipes")
        th = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        check("--body-stdin lands verbatim", "with 'quotes' and | pipes" in th)

        r = run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "a",
                "--body-file", str(f), expect_ok=False)
        check("two body sources are refused", r.returncode != 0)
        r = run(d, "reply", "AGENT-001", "--frm", "Codex", expect_ok=False)
        check("a reply with no body is refused", r.returncode != 0)
        r = run(d, "reply", "AGENT-001", "--frm", "Codex", "--body-file",
                str(d / "nope.md"), expect_ok=False)
        check("a missing body file is refused", r.returncode != 0)

        r = run(d, "new", "Bad type", "--frm", "Opus", "--to", "Codex",
                "--type", "MUSING", "--body", "x", expect_ok=False)
        check("an unknown thread type is refused", r.returncode != 0, r.stdout + r.stderr)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_review_temp_lifecycle():
    """Optional review files stay outside the repo and cleanup is idempotent."""
    d = fresh()
    workspace = None
    try:
        run(d, "new", "Review temporary files", "--frm", "Opus", "--to", "Codex",
            "--type", "REQUEST", "--body", "Review this branch")

        r = run(d, "review-temp", "clean", "AGENT-001")
        check("review cleanup is a no-op when no files were created",
              "no review temp files" in r.stdout, r.stdout)

        r = run(d, "review-temp", "prepare", "AGENT-001")
        workspace = pathlib.Path(r.stdout.strip())
        check("review workspace is created", workspace.is_dir(), r.stdout)
        try:
            workspace.resolve().relative_to(d.resolve())
            outside_repo = False
        except ValueError:
            outside_repo = True
        check("review workspace stays outside the repository", outside_repo, workspace)
        check("review workspace carries a management marker",
              (workspace / ".agent-handoff-review.json").is_file())

        (d / "review-prompt.md").write_text("prompt", encoding="utf-8")
        (d / "review-output").mkdir()
        (d / "review-output" / "result.json").write_text("{}", encoding="utf-8")
        (d / "screenshot.png").write_bytes(b"png")
        r = run(d, "review-temp", "collect", "AGENT-001", "review-prompt.md",
                "review-output/result.json", "screenshot.png")
        check("collect removes explicit artifacts from the working tree",
              not (d / "review-prompt.md").exists()
              and not (d / "review-output" / "result.json").exists()
              and not (d / "screenshot.png").exists(), r.stdout)
        check("collect preserves artifact paths in the review workspace",
              (workspace / "artifacts" / "review-prompt.md").is_file()
              and (workspace / "artifacts" / "review-output" / "result.json").is_file()
              and (workspace / "artifacts" / "screenshot.png").is_file(), r.stdout)

        r = run(d, "review-temp", "clean", "AGENT-001")
        check("review cleanup removes the managed workspace",
              not workspace.exists() and "removed review temp files" in r.stdout, r.stdout)
        workspace = None
        r = run(d, "review-temp", "clean", "AGENT-001")
        check("review cleanup stays idempotent after removal",
              "no review temp files" in r.stdout, r.stdout)
    finally:
        remove_review_workspace(workspace)
        shutil.rmtree(d, ignore_errors=True)


def t_review_temp_safety():
    """Cleanup needs our marker, and collection never sweeps broad or unsafe paths."""
    d = fresh()
    workspace = None
    try:
        (d / "keep.txt").write_text("keep", encoding="utf-8")
        r = run(d, "review-temp", "collect", "AGENT-999", "keep.txt",
                expect_ok=False)
        check("review collection needs an existing thread",
              r.returncode != 0 and (d / "keep.txt").is_file(), r.stderr)

        run(d, "new", "Safe review cleanup", "--frm", "Opus", "--to", "Codex",
            "--body", "Review this branch")
        r = run(d, "review-temp", "collect", "AGENT-001", "keep.txt", "missing.json",
                expect_ok=False)
        check("collection preflights every file before moving any",
              r.returncode != 0 and (d / "keep.txt").is_file(), r.stderr)

        r = run(d, "review-temp", "collect", "AGENT-001", ".handoff/INDEX.md",
                expect_ok=False)
        check("review collection refuses handoff metadata",
              r.returncode != 0 and meta(d, "INDEX.md").is_file(), r.stderr)

        outside = d.parent / f"{d.name}-outside-review-artifact.txt"
        outside.write_text("outside", encoding="utf-8")
        try:
            r = run(d, "review-temp", "collect", "AGENT-001", f"../{outside.name}",
                    expect_ok=False)
            check("review collection refuses parent traversal",
                  r.returncode != 0 and outside.is_file(), r.stderr)
        finally:
            outside.unlink(missing_ok=True)

        r = run(d, "review-temp", "prepare", "AGENT-001")
        workspace = pathlib.Path(r.stdout.strip())
        (workspace / ".agent-handoff-review.json").unlink()
        (workspace / "unknown.txt").write_text("do not delete", encoding="utf-8")
        r = run(d, "review-temp", "clean", "AGENT-001", expect_ok=False)
        check("review cleanup refuses an unmarked directory",
              r.returncode != 0 and (workspace / "unknown.txt").is_file(), r.stderr)
    finally:
        remove_review_workspace(workspace)
        shutil.rmtree(d, ignore_errors=True)


def t_history_row_reminder():
    """The nudge has to fire where the manual history row is usually missed."""
    d = fresh()
    try:
        reminder = ("Reminder: add your Conversation history row to "
                    ".handoff/INDEX.md, then run .handoff/handoff.py sync.")

        out = run(d, "new", "History row", "--frm", "Opus", "--to", "Codex",
                  "--body", "x").stdout
        check("new reminds about the Conversation history row",
              reminder in out, out)

        out = run(d, "reply", "AGENT-001", "--frm", "Codex",
                  "--body", "done").stdout
        check("reply reminds about the Conversation history row",
              reminder in out, out)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_summary():
    d = fresh()
    try:
        run(d, "new", "Retry budget", "--frm", "Opus", "--to", "Codex", "--body", "x")
        run(d, "new", "Buy a licence", "--frm", "Opus", "--to", "Owner",
            "--ask", "--type", "REQUEST", "--body", "y")
        out = run(d, "summary").stdout
        check("summary separates owner items", "AWAITING THE OWNER (1)" in out, out)
        check("summary lists member threads", "BETWEEN MEMBERS (1)" in out, out)
        check("summary says who each thread waits on", "waiting on Codex" in out, out)
        mine = run(d, "summary", "Codex").stdout
        check("summary can answer 'what is waiting on me'",
              "YOURS (Codex): 1 thread(s)" in mine, mine)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_invocation_mode_summary():
    d = fresh()
    try:
        meta(d, "ROSTER.md").write_text("""# ROSTER

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |
""", encoding="utf-8")
        out = run(d, "summary", "Codex").stdout
        check("summary surfaces an unset invocation mode",
              "Invocation mode: unset" in out, out)

        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: mixed

## Members

| Name | Model / harness | File access | Invoked by | Owns | Reads instructions from |
|---|---|---|---|---|---|
| Owner | human | direct | owner | final say | - |
| Opus | Claude | direct | owner | docs | AGENTS.md |
| Codex | GPT | direct | codex exec | scripts | AGENTS.md |
""", encoding="utf-8")
        out = run(d, "summary", "Codex").stdout
        check("summary prints the roster invocation mode",
              "Invocation mode: mixed" in out, out)

        for label, mode_line, expected in [
                ("bold label with inner colon",
                 "**Invocation mode:** Orchestrated", "orchestrated"),
                ("bold label with outer colon",
                 "**Invocation mode**: mixed", "mixed"),
                ("list marker with loose spacing and case",
                 " -  Invocation Mode :  INDEPENDENT  ", "independent")]:
            meta(d, "ROSTER.md").write_text(f"""# ROSTER

{mode_line}

## Members

| Name | Model / harness | File access | Invoked by | Owns | Reads instructions from |
|---|---|---|---|---|---|
| Owner | human | direct | owner | final say | - |
| Opus | Claude | direct | owner | docs | AGENTS.md |
| Codex | GPT | direct | codex exec | scripts | AGENTS.md |
""", encoding="utf-8")
            out = run(d, "summary", "Codex").stdout
            check(f"summary accepts {label}",
                  f"Invocation mode: {expected}" in out, out)
            r = run(d, "doctor")
            check(f"doctor accepts {label}",
                  "Invocation mode missing" not in r.stdout
                  and "Invocation mode still unset" not in r.stdout
                  and "is not one of orchestrated" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_waiting_alias():
    d = fresh()
    try:
        run(d, "new", "Retry budget", "--frm", "Opus", "--to", "Codex", "--body", "x")
        summary = run(d, "summary", "Codex").stdout
        waiting = run(d, "waiting", "Codex", expect_ok=False)
        check("waiting <member> succeeds", waiting.returncode == 0,
              waiting.stdout + waiting.stderr)
        check("waiting <member> matches summary <member>",
              waiting.stdout == summary, waiting.stdout)
        missing = run(d, "waiting", expect_ok=False)
        check("waiting requires a member argument",
              missing.returncode != 0
              and "the following arguments are required: member" in missing.stderr,
              missing.stdout + missing.stderr)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_missing_promotion_refuses_without_write():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        p = next(logs(d).glob("AGENT-001-*.md"))
        before = p.read_text(encoding="utf-8")

        r = run(d, "close", "AGENT-001", "--frm", "Codex",
                "--promoted-to", "missing.md", expect_ok=False)

        after = p.read_text(encoding="utf-8")
        check("close refuses a missing promoted path", r.returncode != 0, r.stdout + r.stderr)
        check("close names the missing promoted path", "missing.md" in r.stderr,
              r.stdout + r.stderr)
        check("close writes nothing when promoted path is missing", after == before)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_stale_promotion_refuses_without_write():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        promoted = d / "contract.md"
        promoted.write_text("old contract\n", encoding="utf-8")
        old = datetime.datetime(2000, 1, 1, 0, 0).timestamp()
        os.utime(promoted, (old, old))
        p = next(logs(d).glob("AGENT-001-*.md"))
        before = p.read_text(encoding="utf-8")

        r = run(d, "close", "AGENT-001", "--frm", "Codex",
                "--promoted-to", "contract.md", expect_ok=False)

        after = p.read_text(encoding="utf-8")
        check("close refuses a stale promoted path", r.returncode != 0,
              r.stdout + r.stderr)
        check("close names the stale promoted path", "contract.md" in r.stderr,
              r.stdout + r.stderr)
        check("close writes nothing when promoted path is stale", after == before)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_succeeds_with_fresh_promotion():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        promoted = d / "contract.md"
        promoted.write_text("new contract\n", encoding="utf-8")

        run(d, "close", "AGENT-001", "--frm", "Codex",
            "--promoted-to", "contract.md")

        thread = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("close sets status to closed", "| **Status** | closed |" in thread, thread)
        check("close appends a closing comment", "[Codex," in thread and "contract.md" in thread,
              thread)
        check("close comment says recency is not relevance proof",
              "recency check only" in thread, thread)
        check("close sync reflects closed status",
              "AGENT-001" in log and "| closed |" in log, log)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_allows_answered_and_blocked_threads():
    d = fresh()
    try:
        for status in ("answered", "blocked"):
            run(d, "new", f"Live {status}", "--frm", "Opus", "--to", "Codex",
                "--body", "x")
            tid = f"AGENT-{len(list(logs(d).glob('AGENT-*.md'))):03d}"
            run(d, "reply", tid, "--frm", "Codex", "--body", status,
                "--status", status)
            promoted = d / f"{status}.md"
            promoted.write_text(status, encoding="utf-8")

            run(d, "close", tid, "--frm", "Codex", "--promoted-to", promoted.name)

            thread = next(logs(d).glob(f"{tid}-*.md")).read_text(encoding="utf-8")
            check(f"close allows {status} thread",
                  "| **Status** | closed |" in thread and promoted.name in thread,
                  thread)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_accepts_file_changed_before_report_comment():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        p = next(logs(d).glob("AGENT-001-*.md"))
        text = p.read_text(encoding="utf-8")
        created = next(l for l in text.splitlines() if "**Time**" in l)
        base = datetime.datetime.strptime(created.split("|")[2].strip(),
                                          "%Y-%m-%d %H:%M")

        promoted = d / "contract.md"
        promoted.write_text("new contract\n", encoding="utf-8")
        promoted_at = (base + datetime.timedelta(minutes=1)).timestamp()
        os.utime(promoted, (promoted_at, promoted_at))

        # Normal workflow: the file changes during the thread, then the member's
        # final report comment lands after the file edit. close must compare
        # against thread creation, not the latest report comment.
        report_time = base + datetime.timedelta(minutes=2)
        p.write_text(text.rstrip() +
                     f"\n\n---\n\n**[Codex, {report_time.strftime('%d%m')}, "
                     f"{report_time.strftime('%H%M')}]**\n\nimplemented\n",
                     encoding="utf-8")

        run(d, "close", "AGENT-001", "--frm", "Codex",
            "--promoted-to", "contract.md")

        thread = p.read_text(encoding="utf-8")
        check("close accepts file changed before final report comment",
              "| **Status** | closed |" in thread and "contract.md" in thread,
              thread)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_requires_all_promoted_paths_fresh():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        fresh_path = d / "fresh.md"
        fresh_path.write_text("fresh\n", encoding="utf-8")
        stale_path = d / "stale.md"
        stale_path.write_text("stale\n", encoding="utf-8")
        old = datetime.datetime(2000, 1, 1, 0, 0).timestamp()
        os.utime(stale_path, (old, old))
        p = next(logs(d).glob("AGENT-001-*.md"))
        before = p.read_text(encoding="utf-8")

        r = run(d, "close", "AGENT-001", "--frm", "Codex",
                "--promoted-to", "fresh.md", "stale.md", expect_ok=False)

        after = p.read_text(encoding="utf-8")
        check("close refuses when any promoted path is stale", r.returncode != 0,
              r.stdout + r.stderr)
        check("close is all-or-nothing across promoted paths", after == before)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_rejects_unsafe_promoted_paths():
    d = fresh()
    try:
        run(d, "new", "Cache contract", "--frm", "Opus", "--to", "Codex", "--body", "x")
        p = next(logs(d).glob("AGENT-001-*.md"))
        before = p.read_text(encoding="utf-8")

        for bad in ("..", "../outside.md", ".", str(d / "contract.md")):
            r = run(d, "close", "AGENT-001", "--frm", "Codex",
                    "--promoted-to", bad, expect_ok=False)
            check(f"close rejects unsafe promoted path {bad!r}",
                  r.returncode != 0 and "unsafe promoted path" in r.stderr,
                  r.stdout + r.stderr)

        after = p.read_text(encoding="utf-8")
        check("close writes nothing for unsafe promoted paths", after == before)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_refuses_terminal_threads():
    d = fresh()
    try:
        for status in ("closed", "withdrawn", "superseded"):
            run(d, "new", f"Terminal {status}", "--frm", "Opus", "--to", "Codex",
                "--body", "x")
            tid = f"AGENT-{len(list(logs(d).glob('AGENT-*.md'))):03d}"
            run(d, "reply", tid, "--frm", "Codex", "--body", "terminal",
                "--status", status)
            promoted = d / f"{status}.md"
            promoted.write_text(status, encoding="utf-8")

            r = run(d, "close", tid, "--frm", "Codex",
                    "--promoted-to", promoted.name, expect_ok=False)

            check(f"close refuses already {status} thread",
                  r.returncode != 0 and "already terminal" in r.stderr,
                  r.stdout + r.stderr)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_close_does_not_replace_reply_closed():
    d = fresh()
    try:
        run(d, "new", "Manual close", "--frm", "Opus", "--to", "Codex", "--body", "x")
        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "checked manually",
            "--status", "closed")
        thread = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")

        check("reply --status closed still works",
              "| **Status** | closed |" in thread and "checked manually" in thread,
              thread)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_history_nudge():
    """Conversation history is hand-written, so doctor nudges rather than fails."""
    d = fresh()
    try:
        run(d, "new", "Cache key", "--frm", "Opus", "--to", "Codex", "--body", "x")
        r = run(d, "doctor")
        check("an unwritten history row is only a note", r.returncode == 0, r.stdout)
        check("doctor names the section", "Conversation history" in r.stdout, r.stdout)
        th = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        updated = next(l for l in th.splitlines() if "**Updated**" in l)
        row_time = datetime.datetime.strptime(updated.split("|")[2].strip(),
                                              "%Y-%m-%d %H:%M").strftime("%d-%m %H:%M")
        log = meta(d, "INDEX.md")
        log.write_text(log.read_text(encoding="utf-8").replace(
            "| | | | |",
            f"| {row_time} | Opus | AGENT-001 | asked who owns the cache key |"),
            encoding="utf-8")
        r = run(d, "doctor")
        check("a written row clears the nudge",
              "Conversation history" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_history_stale_across_year_boundary():
    """A mentioned thread can still be newer than the hand-written history."""
    d = fresh()
    try:
        p = logs(d) / "AGENT-001-rollover.md"
        p.write_text("""# `AGENT-001` - Rollover

| | |
|---|---|
| **From -> To** | Opus -> Codex |
| **Type** | QUESTION |
| **Status** | open |
| **Time** | 2026-12-31 23:55 |

---

**[Opus, 3112, 2355]**

December.

---

**[Codex, 0101, 0005]**

January, the following year.
""", encoding="utf-8")
        run(d, "sync")
        log = meta(d, "INDEX.md")
        log.write_text(log.read_text(encoding="utf-8").replace(
            "| | | | |",
            "| 31-12 23:59 | Codex | AGENT-001 | mentioned but stale |"),
            encoding="utf-8")

        r = run(d, "doctor")
        check("a stale history row is only a note", r.returncode == 0, r.stdout)
        check("doctor notes stale Conversation history",
              "older than latest thread activity" in r.stdout, r.stdout)

        log.write_text(log.read_text(encoding="utf-8").replace(
            "| 31-12 23:59 | Codex | AGENT-001 | mentioned but stale |",
            "| 01-01 00:05 | Codex | AGENT-001 | current |"),
            encoding="utf-8")
        r = run(d, "doctor")
        check("a current history row clears the stale note",
              "older than latest thread activity" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_notes_ignored_log():
    """A log hidden by .gitignore will disappear from a fresh clone."""
    d = fresh()
    try:
        (d / ".gitignore").write_text(".handoff/\n", encoding="utf-8")
        r = run(d, "doctor")
        check("doctor notes when .gitignore hides handoff state",
              "ignore handoff state" in r.stdout, r.stdout)
        check("the ignored-log note is non-fatal", r.returncode == 0, r.stdout)

        (d / ".gitignore").write_text(".handoff/handoff.py\n"
                                      ".handoff/test_handoff.py\n",
                                      encoding="utf-8")
        r = run(d, "doctor")
        check("ignoring only installed CLI copies is accepted",
              "ignore handoff state" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_notes_unknown_roster_participants():
    """Thread participants should match ROSTER.md member names exactly."""
    d = fresh()
    try:
        meta(d, "ROSTER.md").write_text("""# ROSTER

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |

## Shared, jointly owned

| Path | Purpose | Change rule |
|---|---|---|
| INDEX.md | index | shared |
""", encoding="utf-8")
        run(d, "new", "Known", "--frm", "Opus", "--to", "Codex", "--body", "x")
        r = run(d, "doctor")
        check("known roster participants do not produce a roster note",
              "not listed in ROSTER.md" not in r.stdout, r.stdout)

        run(d, "new", "Unknown", "--frm", "Opus", "--to", "Codex CLI", "--body", "x")
        r = run(d, "doctor")
        check("unknown roster participant is only a note", r.returncode == 0, r.stdout)
        check("doctor notes unknown roster participant",
              "Codex CLI" in r.stdout and "not listed in ROSTER.md" in r.stdout,
              r.stdout)

        run(d, "reply", "AGENT-001", "--frm", "Sol", "--body", "relayed")
        r = run(d, "doctor")
        check("doctor also checks comment authors against roster",
              "Sol" in r.stdout and "not listed in ROSTER.md" in r.stdout,
              r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_notes_invocation_mode_status():
    """Invocation mode is owner intent, so unset values need visible notes."""
    d = fresh()
    try:
        meta(d, "ROSTER.md").write_text("""# ROSTER

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("missing invocation mode is only a note", r.returncode == 0, r.stdout)
        check("doctor notes missing invocation mode",
              "Invocation mode missing" in r.stdout, r.stdout)

        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: TODO

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("doctor notes placeholder invocation mode",
              "Invocation mode still unset" in r.stdout, r.stdout)

        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: independent

## Members

| Name | Model / harness | File access | Owns | Reads instructions from |
|---|---|---|---|---|
| Owner | human | direct | final say | - |
| Opus | Claude | direct | docs | AGENTS.md |
| Codex | GPT | direct | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("valid invocation mode clears mode notes",
              "Invocation mode missing" not in r.stdout
              and "Invocation mode still unset" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_notes_callable_member_without_command():
    """A callable member needs a literal command, not a placeholder."""
    d = fresh()
    try:
        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: mixed

## Members

| Name | Model / harness | File access | Invoked by | Owns | Reads instructions from |
|---|---|---|---|---|---|
| Owner | human | direct | owner | final say | - |
| Opus | Claude | direct | owner | docs | AGENTS.md |
| Codex | GPT | direct | <command> | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("callable member without command is only a note",
              r.returncode == 0, r.stdout)
        check("doctor notes callable member without command",
              "Codex" in r.stdout and "directly callable" in r.stdout
              and "no command" in r.stdout, r.stdout)

        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: mixed

## Members

| Name | Model / harness | File access | Invoked by | Owns | Reads instructions from |
|---|---|---|---|---|---|
| Hiru | human | direct | - | final say | - |
| Opus | Claude | direct | owner | docs | AGENTS.md |
| Codex | GPT | direct | codex exec | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("dash in Invoked by is not-applicable, not a missing command",
              "directly callable" not in r.stdout, r.stdout)

        meta(d, "ROSTER.md").write_text("""# ROSTER

Invocation mode: mixed

## Members

| Name | Model / harness | File access | Invoked by | Owns | Reads instructions from |
|---|---|---|---|---|---|
| Owner | human | direct | owner | final say | - |
| Opus | Claude | direct | owner | docs | AGENTS.md |
| Codex | GPT | direct | codex exec | scripts | AGENTS.md |
""", encoding="utf-8")
        r = run(d, "doctor")
        check("callable member with command clears command note",
              "directly callable" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_skips_unfilled_roster_template():
    """A fresh init roster is placeholders only, so there is nothing to validate yet."""
    d = fresh()
    try:
        run(d, "new", "Fresh roster", "--frm", "Opus", "--to", "Codex", "--body", "x")
        r = run(d, "doctor")
        check("unfilled roster template does not produce roster notes",
              "not listed in ROSTER.md" not in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_roundtrip():
    d = fresh()
    try:
        run(d, "new", "Cache key", "--frm", "Opus", "--to", "Sol", "--body", "hash or query?")
        run(d, "reply", "AGENT-001", "--frm", "Sol", "--body", "query", "--status", "answered")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("thread appears in index", "AGENT-001" in log)
        check("recipient parsed, not '?'", "Opus -> Sol" in log, log)
        check("open-thread block lists who owes a reply", "Sol" in log)
        th = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        check("status updated in thread", "| **Status** | answered |" in th)
        check("Updated header maintained", "| **Updated** |" in th)
        check("both speakers stamped", "[Opus," in th and "[Sol," in th)
        run(d, "doctor")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_unicode_legacy():
    """A repo written by another agent using Unicode arrows and middle dots."""
    d = fresh()
    try:
        p = logs(d) / "AGENT-001-legacy.md"
        p.write_text("""# `AGENT-001` · Legacy thread

| | |
|---|---|
| **From → To** | Opus → Sol |
| **Type** | QUESTION |
| **Status** | open |
| **Time** | 2026-08-24 23:45 +0700 |

---

**[Opus, 2408, 2345]**

Written by a different agent, with Unicode punctuation.
""", encoding="utf-8")
        run(d, "sync")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("Unicode 'From -> To' header is read", "Opus -> Sol" in log, log)
        check("no '?' recipient from Unicode header", "| ? |" not in log)
        check("Unicode title parsed without the id prefix", "Legacy thread" in log)
        r = run(d, "doctor", expect_ok=False)
        check("doctor accepts a valid Unicode thread", r.returncode == 0, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_year_boundary():
    d = fresh()
    try:
        p = logs(d) / "AGENT-001-rollover.md"
        p.write_text("""# `AGENT-001` - Rollover

| | |
|---|---|
| **From -> To** | Opus -> Sol |
| **Type** | QUESTION |
| **Status** | open |
| **Time** | 2026-12-30 10:00 |

---

**[Opus, 3012, 1000]**

December.

---

**[Sol, 0201, 0900]**

January, the following year.
""", encoding="utf-8")
        run(d, "sync")
        th = p.read_text(encoding="utf-8")
        check("January stamp resolves to the next year",
              "| **Updated** | 2027-01-02 09:00 |" in th,
              [l for l in th.splitlines() if "Updated" in l])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_sort_across_years():
    d = fresh()
    try:
        for i, (tid, time, ddmm) in enumerate([
                ("AGENT-001", "2026-12-30 10:00", "3012"),
                ("AGENT-002", "2027-01-05 10:00", "0501")]):
            (logs(d) / f"{tid}-t{i}.md").write_text(
                f"""# `{tid}` - Thread {i}

| | |
|---|---|
| **From -> To** | Opus -> Sol |
| **Type** | QUESTION |
| **Status** | open |
| **Time** | {time} |

---

**[Opus, {ddmm}, 1000]**

body
""", encoding="utf-8")
        run(d, "sync")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        rows = [l for l in log.splitlines() if l.startswith("| [`AGENT-")]
        first = rows[0] if rows else ""
        check("2027 thread sorts above 2026 thread", "AGENT-002" in first, first)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_external_edit():
    """An edit already on disk when reply starts must survive it."""
    d = fresh()
    try:
        run(d, "new", "Race", "--frm", "Opus", "--to", "Sol", "--body", "x")
        p = next(logs(d).glob("AGENT-001-*.md"))
        p.write_text(p.read_text(encoding="utf-8") +
                     "\n\n---\n\n**[IKN, 0101, 0101]**\n\nowner edit\n", encoding="utf-8")
        run(d, "reply", "AGENT-001", "--frm", "Sol", "--body", "mine")
        after = p.read_text(encoding="utf-8")
        check("reply appends after an edit already on disk", "owner edit" in after)
        check("reply's own comment lands too", "mine" in after)
        check("atomic write leaves no .handoff-tmp files",
              not list(logs(d).glob("*.handoff-tmp")))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_concurrent():
    """
    reply must refuse to clobber an edit that lands *after* it read the file.

    This is the case the guard exists for and the only one that distinguishes a
    real check from a decorative one, so it has to be driven in-process: the edit
    is injected in the window between read_threads returning and the write.
    """
    d = fresh()
    try:
        run(d, "new", "Race", "--frm", "Opus", "--to", "Sol", "--body", "x")
        p = next(logs(d).glob("AGENT-001-*.md"))
        sys.path.insert(0, str(HERE))
        import handoff

        real, fired = handoff.read_threads, []

        def racing(root, requested=None):
            try:
                ts = real(root, requested)
            except TypeError:
                ts = real(root)
            if not fired:                      # only the first read races
                fired.append(True)
                p.write_text(p.read_text(encoding="utf-8") +
                             "\n\n---\n\n**[IKN, 0101, 0101]**\n\nowner edit\n",
                             encoding="utf-8")
            return ts

        handoff.read_threads = racing
        args = argparse.Namespace(root=str(d), id="AGENT-001", frm="Sol",
                                  body="stale reply", status=None, source_time=None,
                                  state_dir=None)
        try:
            handoff.cmd_reply(args)
            refused = False
        except SystemExit:
            refused = True
        finally:
            handoff.read_threads = real

        after = p.read_text(encoding="utf-8")
        check("reply refuses to write over an edit that landed after its read", refused)
        check("the racing edit survives", "owner edit" in after)
        check("the stale reply is not written", "stale reply" not in after)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_owes_reply():
    """The index must point at whoever owes the next turn, not at the opener."""
    d = fresh()
    try:
        run(d, "new", "Cache key", "--frm", "Opus", "--to", "Sol", "--body", "hash or query?")
        log = meta(d, "INDEX.md")

        def open_block():
            b = log.read_text(encoding="utf-8")
            return b[b.index("handoff:open:start"):b.index("handoff:open:end")]

        check("a fresh thread waits on the recipient", "| Sol |" in open_block(),
              open_block())
        run(d, "reply", "AGENT-001", "--frm", "Sol", "--body", "query",
            "--status", "answered")
        check("after the recipient answers, the opener owes the turn",
              "| Opus |" in open_block(), open_block())
        run(d, "reply", "AGENT-001", "--frm", "Opus", "--body", "why?")
        check("and it hands back again on the next comment",
              "| Sol |" in open_block(), open_block())
        run(d, "reply", "AGENT-001", "--frm", "Grok", "--body", "passing thought")
        check("a relayed third party does not take on the debt",
              "| Sol |" in open_block(), open_block())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_relay_stamping():
    d = fresh()
    try:
        run(d, "new", "Retry budget", "--frm", "Sol", "--to", "Opus", "--body", "burn")
        b = d / "brief.txt"
        run(d, "brief", "Grok", "--out", str(b))
        txt = b.read_text(encoding="utf-8")
        check("briefing tells the relay member not to stamp",
              "Do not write a timestamp" in txt)
        check("briefing contains no pre-filled stamp for the member",
              "[Grok," not in txt, txt[-400:])
        check("briefing asks them to flag unverifiable claims",
              "have not seen" in txt)
        run(d, "reply", "AGENT-001", "--frm", "Grok", "--body", "cap it",
            "--source-time", "yesterday 14:00")
        th = next(logs(d).glob("AGENT-001-*.md")).read_text(encoding="utf-8")
        check("relayed reply is attributed to the speaker", "[Grok," in th)
        check("source time recorded alongside receipt stamp",
              "yesterday 14:00" in th and "transcribed on arrival" in th)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_brief_compact_flag():
    d = fresh()
    try:
        run(d, "new", "Retry budget", "--frm", "Sol", "--to", "Opus", "--body", "burn")

        full = d / "full.txt"
        run(d, "brief", "Grok", "--out", str(full))
        full_txt = full.read_text(encoding="utf-8")
        check("default briefing includes the ROSTER dump", "--- ROSTER ---" in full_txt)
        check("default briefing includes the PROTOCOL dump", "--- PROTOCOL ---" in full_txt)

        compact = d / "compact.txt"
        run(d, "brief", "Grok", "--out", str(compact), "--compact")
        compact_txt = compact.read_text(encoding="utf-8")
        check("--compact drops the ROSTER dump", "--- ROSTER ---" not in compact_txt)
        check("--compact drops the PROTOCOL dump", "--- PROTOCOL ---" not in compact_txt)
        check("--compact still includes the open thread",
              "AGENT-001" in compact_txt and "Retry budget" in compact_txt)
        check("--compact still includes the reply-format block",
              "HOW TO REPLY" in compact_txt and "Do not write a timestamp" in compact_txt)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_ask_and_approval():
    d = fresh()
    try:
        run(d, "new", "Approve installing CUDA toolkit", "--frm", "Opus + Sol",
            "--to", "IKN", "--ask", "--type", "REQUEST", "--body", "3-5 GB")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("ASK- appears in the awaiting-owner block",
              "ASK-001" in log.split("handoff:awaiting:start")[1].split("handoff:awaiting:end")[0])
        check("awaiting block covers approvals, not just decisions",
              "approval" in log.lower())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_blank_status():
    """
    A Status field emptied by hand must not take the tooling down with it.

    `| **Status** |  |` parses to an empty string, and taking the first word of
    that raised - in every command that reads a thread, doctor included, which
    is the one whose job is to report this kind of damage. The thread must also
    stay listed while it is wrong: a thread that silently drops out of the open
    sections is the failure the index exists to prevent.
    """
    d = fresh()
    try:
        run(d, "new", "Blanked", "--frm", "Opus", "--to", "Sol", "--body", "x")
        f = next(logs(d).glob("AGENT-001-*.md"))
        f.write_text(f.read_text(encoding="utf-8").replace(
            "| **Status** | open |", "| **Status** |  |"), encoding="utf-8")

        for cmd in ("sync", "summary"):
            r = run(d, cmd, expect_ok=False)
            check(f"{cmd} survives a blank status", r.returncode == 0,
                  r.stdout + r.stderr)

        r = run(d, "doctor", expect_ok=False)
        check("doctor survives a blank status", "Traceback" not in r.stderr, r.stderr)
        check("doctor reports the blank status",
              "Status header is empty" in r.stdout, r.stdout)

        run(d, "sync")
        log = meta(d, "INDEX.md").read_text(encoding="utf-8")
        block = (log.split("<!-- handoff:open:start -->")[1]
                    .split("<!-- handoff:open:end -->")[0])
        check("a thread with an unreadable status stays in the open section",
              "AGENT-001" in block, block)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_doctor_catches():
    d = fresh()
    try:
        run(d, "new", "Good", "--frm", "Opus", "--to", "Sol", "--body", "x")
        bad = logs(d) / "AGENT-002-malformed.md"
        bad.write_text("""# `AGENT-002` - Malformed

| | |
|---|---|
| **Type** | QUESTION |
| **Status** | frobnicated |

---

**[Opus, 9999, 9999]**

no From->To header, bogus status, implausible stamp
""", encoding="utf-8")
        r = run(d, "doctor", expect_ok=False)
        o = r.stdout
        check("doctor flags missing required header", "missing required header" in o, o)
        check("doctor flags unknown status", "not one of" in o, o)
        check("doctor flags impossible stamp", "impossible stamp" in o, o)
        check("doctor exits non-zero on problems", r.returncode != 0)

        # The cases hand-written bounds missed: a day past the end of the month,
        # month zero, minute 60. Each is well-formed enough to reach the log and
        # wrong enough to make every other stamp in it untrustworthy.
        for label, stamp in [("day 32", "3212, 1200"), ("month 00", "0100, 1200"),
                             ("minute 60", "0101, 1260"), ("31 Feb", "3102, 1200")]:
            odd = logs(d) / "AGENT-003-odd.md"
            odd.write_text("# `AGENT-003` - Odd\n\n| | |\n|---|---|\n"
                           "| **From -> To** | Opus -> Sol |\n| **Type** | QUESTION |\n"
                           "| **Status** | open |\n| **Time** | 2026-01-01 12:00 |\n\n"
                           f"---\n\n**[Opus, {stamp}]**\n\nbad\n", encoding="utf-8")
            r = run(d, "doctor", expect_ok=False)
            check(f"doctor rejects {label}", "impossible stamp" in r.stdout, r.stdout)
        (logs(d) / "AGENT-003-odd.md").unlink()

        # A header in some other shape is not a comment to any command that reads
        # this file, so doctor has to say so rather than report zero comments.
        shape = logs(d) / "AGENT-004-shape.md"
        shape.write_text("# `AGENT-004` - Shape\n\n| | |\n|---|---|\n"
                         "| **From -> To** | Opus -> Sol |\n| **Type** | QUESTION |\n"
                         "| **Status** | open |\n| **Time** | 2026-01-01 12:00 |\n\n"
                         "---\n\n**[Opus, 1 Jan 2026, 12:00]**\n\nhi\n", encoding="utf-8")
        r = run(d, "doctor", expect_ok=False)
        check("doctor flags a comment header in the wrong shape",
              "not [Name, DDMM, HHMM]" in r.stdout, r.stdout)
        shape.unlink()

        run(d, "sync")
        log = meta(d, "INDEX.md")
        log.write_text(log.read_text(encoding="utf-8").replace(
            "<!-- handoff:open:start -->", "<!-- removed -->"), encoding="utf-8")
        r = run(d, "doctor", expect_ok=False)
        check("doctor flags a missing marker block", "marker block" in r.stdout, r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


PLAN_START = "<!-- handoff:plans:start -->"
PLAN_END = "<!-- handoff:plans:end -->"
STEPS = "| ID | Step | Owner | Depends | Done when |\n|---|---|---|---|---|\n"
CREATED = "2026-01-01 12:00"
EVENT_TIME = "2026-01-01T12:00:00Z"


def write_roster(root, *extra, state=".handoff"):
    meta(root, "ROSTER.md", state).write_text(
        "# Roster\n\nInvocation mode: independent\n\n## Members\n\n"
        "| Name | Invoked by |\n|---|---|\n"
        + "".join(f"| {name} | owner |\n" for name in ("Opus", "Codex", "Sol", *extra)),
        encoding="utf-8")


def write_plan(root, table, *, plan="PLAN-001", title="Parser", status="active",
               author="Opus", filename=None, created=CREATED):
    folder = meta(root, "plans")
    folder.mkdir(exist_ok=True)
    path = folder / (filename or f"{plan}-parser.md")
    agreed = "-" if status == "draft" else "AGENT-001"
    path.write_text(f"# `{plan}` - {title}\n\n| | |\n|---|---|\n"
                    f"| **Author** | {author} |\n| **Status** | {status} |\n"
                    f"| **Agreed in** | {agreed} |\n| **Time** | {created} |\n\n"
                    f"## Goal\n\nGoal prose.\n\n## Steps\n\n{table}", encoding="utf-8")
    return path


def event(action, *, step="PLAN-001/S1", author="Codex", at=EVENT_TIME,
          metadata="", body="", stamp="0101, 1200"):
    return (f"\n---\n\n**[{author}, {stamp}]**\n\n`{step}` {action} at={at}"
            f"{metadata}\n\n{body}\n")


def write_progress(root, name, records, member=None):
    folder = meta(root, "progress")
    folder.mkdir(exist_ok=True)
    path = folder / f"{name}.md"
    path.write_text(f"# Progress - {name}\n\n| | |\n|---|---|\n"
                    f"| **Member** | {member or name} |\n| **Time** | {CREATED} |\n"
                    + records, encoding="utf-8")
    return path


def step(root, action, *args, member="Codex", target="PLAN-001/S1", expect_ok=True):
    return run(root, "step", action, target, "--frm", member, *args, expect_ok=expect_ok)


def refused(name, result, clue, code=1):
    output = result.stdout + result.stderr
    check(name, result.returncode == code and clue.lower() in output.lower()
          and "Traceback" not in output, output)


def add_thread(root, status="open", *, ask=False):
    run(root, "new", "Discussion", "--frm", "Opus", "--to", "Codex", "--body", "Opening",
        *( ["--ask"] if ask else []))
    path = max(logs(root).glob(f"{'ASK' if ask else 'AGENT'}-*.md"))
    if status != "open":
        path.write_text(path.read_text(encoding="utf-8").replace(
            "**Status** | open", f"**Status** | {status}"), encoding="utf-8")
    return path


def t_plan_create_and_activate():
    with tempfile.TemporaryDirectory(prefix="handoff-plan-") as tmp:
        d = pathlib.Path(tmp)
        refused("plan new needs initialized state", run(d, "plan", "new", "Parser", "--frm",
                "Opus", expect_ok=False), "init")
        run(d, "init")
        write_roster(d)
        check("init leaves plans and progress lazy", not meta(d, "plans").exists()
              and not meta(d, "progress").exists())
        for title in ("   ", "one\ntwo"):
            refused("plan new refuses a blank or multiline title", run(d, "plan", "new", title,
                    "--frm", "Opus", expect_ok=False), "title")
        refused("plan author must match exact roster case", run(d, "plan", "new", "Parser",
                "--frm", "opus", expect_ok=False), "roster")
        for title in ("!!!", "Parse | stamps"):
            r = run(d, "plan", "new", title, "--frm", "Opus")
            check("plan new prints its relative path", "plans" in r.stdout and ".md" in r.stdout)
        plans = sorted(meta(d, "plans").glob("*.md"))
        check("plan new allocates IDs and a nonempty fallback slug",
              len(plans) == 2 and plans[0].name.startswith("PLAN-001-")
              and len(plans[0].stem) > len("PLAN-001-") and plans[1].name.startswith("PLAN-002-"))
        draft = plans[1]
        first = draft.read_bytes()
        check("draft has authored metadata and sections", all(x in first for x in (
            b"**Author** | Opus", b"**Status** | draft", b"**Agreed in** | -", b"**Time**",
            b"## Goal", b"## Done when", b"## Steps", b"| ID | Step | Owner | Depends | Done when |")))
        check("plan show permits an empty draft and is read-only",
              "draft" in run(d, "plan", "show", "PLAN-002").stdout and draft.read_bytes() == first)
        add_thread(d)
        add_thread(d, ask=True)

        def activate(thread="AGENT-001", member="Opus", ok=False):
            return run(d, "plan", "activate", "PLAN-002", "--frm", member,
                       "--agreed-in", thread, expect_ok=ok)

        refused("activation requires steps", activate(), "step")
        draft.write_bytes(first.rstrip() + b"\n| S2 | Fix parser | Codex | - | Green tests |\n")
        refused("activation is author-only", activate(member="Sol"), "author")
        refused("activation requires an existing thread", activate("AGENT-009"), "AGENT-009")
        refused("ASK thread is not eligible for activation", activate("ASK-001"), "AGENT-")
        write_plan(d, STEPS + "| S1 | Bad unrelated plan | Codex | S9 | - |\n",
                   status="draft", filename=plans[0].name)
        activate(ok=True)
        active_text = draft.read_bytes()
        check("one-speaker thread supports author attestation", b"**Status** | active" in active_text
              and b"**Agreed in** | AGENT-001" in active_text)
        check("identical activation is a read-only success", "already active" in activate(ok=True).stdout
              and draft.read_bytes() == active_text)
        add_thread(d)
        refused("active plan cannot change its agreement", activate("AGENT-002"), "active")
        idx = meta(d, "INDEX.md").read_text(encoding="utf-8")
        check("activation sync escapes title pipes and shows ready steps",
              r"Parse \| stamps" in idx and "0/1" in idx and "S2" in idx)
        missing = run(d, "plan", "show", "PLAN-009", expect_ok=False)
        refused("plan show diagnoses a missing ID", missing, "PLAN-009")
        draft.write_bytes(active_text.replace(b"**Status** | active", b"**Status** | dropped"))
        check("plan show supports dropped history", "dropped" in run(d, "plan", "show", "PLAN-002").stdout)
        refused("dropped plan cannot reactivate", activate(), "dropped")


def t_plan_table_and_doctor():
    d = fresh()
    try:
        write_roster(d)
        add_thread(d)
        valid = ("| Extra | Owner | Step | ID | Depends |\n|---|---|---|---|---|\n"
                 "| ignored | Codex | First | S1 | |\n| - | Sol | Second | S2 | - |\n"
                 "| - | Opus | Third | S3 | S1, S2 |\n\n"
                 "## Examples\n\n| ID | Step | Owner |\n|---|---|---|\n| invalid | x | x |\n")
        write_plan(d, valid, status="draft")
        r = run(d, "plan", "show", "PLAN-001", expect_ok=False)
        check("Steps table uses column names, accepts blank/comma dependencies and ignores later tables",
              r.returncode == 0 and all(x in r.stdout for x in ("S1", "S2", "S3", "todo", "Codex", "Sol")),
              r.stdout + r.stderr)
        for table, clue in (
            ("| ID | Step | Thing |\n|---|---|---|\n", "Owner"),
            ("| ID | Step | Owner | Owner |\n|---|---|---|---|\n", "duplicate"),
            ("```md\n" + STEPS + "```\n", "Steps"),
            (STEPS + "| S1 | Too short |\n", "row"),
            (STEPS + "| X1 | Wrong ID | Codex | - | - |\n", "X1"),
            (STEPS + "| S1 | A | Codex | - | - |\n| S1 | B | Sol | - | - |\n", "duplicate"),
            (STEPS + "| S1 | A | Codex | S4 | - |\n", "S4"),
            (STEPS + "| S1 | A | Codex | S2 | - |\n| S2 | B | Sol | S1 | - |\n", "cycle"),
        ):
            write_plan(d, table, status="draft")
            refused(f"doctor checks plan table: {clue}", run(d, "doctor", expect_ok=False), clue)
        write_plan(d, STEPS + "| S1 | A | Gone | - | - |\n", status="draft")
        doctor = run(d, "doctor")
        check("unknown step owners are doctor notes", "NOTES" in doctor.stdout and "Gone" in doctor.stdout)
        refused("unknown step owner prevents activation", run(d, "plan", "activate", "PLAN-001",
                "--frm", "Opus", "--agreed-in", "AGENT-001", expect_ok=False), "Gone")
        write_plan(d, valid, status="draft", created="2026-02-30 12:00")
        refused("doctor checks plan metadata date", run(d, "doctor", expect_ok=False), "Time")
        write_plan(d, valid, plan="PLAN-009", filename="PLAN-001-parser.md", status="draft")
        refused("plan heading ID must match filename", run(d, "plan", "show", "PLAN-001",
                expect_ok=False), "heading")
        r = run(d, "summary")
        check("malformed plan does not hide normal thread summary", "AGENT-001" in r.stdout)
        check("malformed plan does not break normal INDEX sync", "1 threads" in run(d, "sync").stdout)
        write_plan(d, valid, status="draft")
        write_plan(d, valid, status="draft", filename="PLAN-001-also.md")
        refused("doctor diagnoses duplicate plan IDs", run(d, "doctor", expect_ok=False), "duplicate")
        refused("plan show refuses ambiguous IDs", run(d, "plan", "show", "PLAN-001", expect_ok=False),
                "duplicate")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_step_lifecycle():
    d = fresh()
    try:
        write_roster(d)
        add_thread(d)
        add_thread(d, "closed")
        bad = add_thread(d, "typo")
        plan = write_plan(d, STEPS + "| S1 | First | Codex | - | Green tests |\n"
                          "| S2 | Second | Sol | S1 | Docs landed |\n"
                          "| S3 | Third | Codex | - | Ship it |\n")
        refused("step start checks dependencies", step(d, "start", member="Sol", target="PLAN-001/S2",
                expect_ok=False), "S1")
        refused("step start requires the owner", step(d, "start", member="Sol", expect_ok=False), "owner")
        refused("step start has no force flag", step(d, "start", "--force", expect_ok=False), "--force", 2)
        refused("step note needs a nonblank body", step(d, "note", "--body", " ", expect_ok=False), "body")
        refused("step note needs an exact roster name", step(d, "note", "--body", "x", member="sol",
                expect_ok=False), "roster")
        refused("step note requires an existing step", step(d, "note", "--body", "x", target="PLAN-001/S9",
                expect_ok=False), "S9")
        step(d, "start")
        step(d, "start", target="PLAN-001/S3")
        log = meta(d, "progress/Codex.md")
        first = log.read_bytes()
        refused("already active start is refused", step(d, "start", expect_ok=False), "active")
        check("start retry does not rewrite evidence clock", log.read_bytes() == first)
        evidence = d / "file space.md"
        evidence.write_text("test proof", encoding="utf-8")
        evidence2 = d / "sub" / "second.md"
        evidence2.parent.mkdir()
        evidence2.write_text("more proof", encoding="utf-8")
        refused("block rejects a closed thread", step(d, "block", "--thread", "AGENT-002", expect_ok=False),
                "live")
        refused("block rejects an invalid thread status", step(d, "block", "--thread", "AGENT-003",
                expect_ok=False), "live")
        refused("block is owner-only", step(d, "block", "--thread", "AGENT-001", member="Sol",
                expect_ok=False), "owner")
        refused("done is owner-only", step(d, "done", "--thread", "AGENT-002", member="Sol",
                expect_ok=False), "owner")
        refused("done rejects a live evidence thread", step(d, "done", "--thread", "AGENT-001",
                expect_ok=False), "closed")
        refused("done requires one form of evidence", step(d, "done", expect_ok=False), "required", 2)
        refused("done rejects conflicting evidence flags", step(d, "done", "--evidence", evidence.name,
                "--thread", "AGENT-002", expect_ok=False), "not allowed", 2)
        check("failed transitions do not append", log.read_bytes() == first)
        step(d, "block", "--thread", "AGENT-001")
        idx = meta(d, "INDEX.md").read_bytes()
        body = d / "note.txt"
        body.write_text("Quoted `text` and | pipes.\nSecond line.\n", encoding="utf-8")
        step(d, "note", "--body-file", str(body), member="Sol")
        check("note preserves INDEX and round-trips body", meta(d, "INDEX.md").read_bytes() == idx
              and body.read_text(encoding="utf-8").strip()
              in meta(d, "progress/Sol.md").read_text(encoding="utf-8"))
        waiting = run(d, "waiting", "cOdEx").stdout
        check("waiting equals summary and shows active and blocked work", waiting == run(d, "summary", "cOdEx").stdout
              and all(x in waiting for x in ("YOUR PLAN WORK", "S1", "AGENT-001", "S3", "Ship it")))
        all_work = run(d, "summary").stdout
        check("bare summary includes active plan overview", "ACTIVE PLANS" in all_work and "0/3" in all_work)
        step(d, "start")
        check("resume clears the blocker", "AGENT-001" not in run(d, "plan", "show", "PLAN-001").stdout)
        stale = d / "stale.md"
        stale.touch()
        os.utime(stale, (946684800, 946684800))
        for path, clue in ((stale.name, "stale"), ("absent.md", "absent.md"), ("sub", "file"),
                           (str(evidence), "relative"), ("../escape", "relative"),
                           ("C:drive.md", "relative"), ("bad\npath", "path")):
            refused(f"step evidence rejects {clue}", step(d, "done", "--evidence", evidence.name, path,
                    expect_ok=False), clue)
        step(d, "done", "--evidence", evidence.name, r"sub\second.md")
        check("done records canonical JSON paths and accepts evidence before resume",
              'evidence=["file space.md","sub/second.md"]' in log.read_text(encoding="utf-8"))
        refused("done step is terminal", step(d, "start", expect_ok=False), "done")
        check("completed dependency unlocks another member's ready step",
              "Second" in run(d, "waiting", "Sol").stdout and "Ready" in run(d, "waiting", "Sol").stdout)
        bad.write_text(bad.read_text(encoding="utf-8").replace("Status** | typo", "Status** | blocked"),
                       encoding="utf-8")
        step(d, "start", member="Sol", target="PLAN-001/S2")
        step(d, "block", "--thread", "AGENT-003", member="Sol", target="PLAN-001/S2")
        step(d, "start", member="Sol", target="PLAN-001/S2")
        step(d, "done", "--thread", "AGENT-002", member="Sol", target="PLAN-001/S2")
        step(d, "done", "--thread", "AGENT-002", target="PLAN-001/S3")
        check("doctor notes an active plan with all steps done", "all steps" in run(d, "doctor").stdout)
        plan.write_text(plan.read_text(encoding="utf-8").replace("**Status** | active", "**Status** | done"),
                        encoding="utf-8")
        run(d, "step", "note", "PLAN-001/S1", "--frm", "Sol", "--body-stdin", stdin_text="historical note\n")
        check("historical plan show retains done states and latest note",
              all(x in run(d, "plan", "show", "PLAN-001").stdout for x in ("done", "note", "Sol")))
        refused("step transitions require an active plan", step(d, "start", expect_ok=False), "active")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_progress_ordering_and_doctor():
    d = fresh()
    try:
        write_roster(d)
        add_thread(d)
        add_thread(d, "closed")
        table = STEPS + "| S1 | First | Codex | - | Proof |\n| S2 | Second | Sol | - | - |\n"
        write_plan(d, table)
        first = event("start")
        block = event("block", metadata=" thread=AGENT-001")
        done = event("done", metadata=" thread=AGENT-002")
        own = write_progress(d, "Codex", first + block + first + done)
        later_name = event("note", author="Sol", body=("~~~md\n" + event("block", author="Sol", metadata=
                            " thread=AGENT-001").strip() + "\n~~~\n"))
        write_progress(d, "Sol", later_name + event("note", author="Sol", body="Last tied note"))
        r = run(d, "plan", "show", "PLAN-001", expect_ok=False)
        check("append order decides transitions and filename then record position break activity ties",
              r.returncode == 0 and all(x in r.stdout for x in ("done", "note", "Sol", EVENT_TIME, "Last tied note")),
              r.stdout + r.stderr)
        check("fenced fake events do not enter replay", "PROBLEMS" not in run(d, "doctor").stdout)
        run(d, "reply", "AGENT-002", "--frm", "Codex", "--body", "Reopened", "--status", "answered")
        check("doctor notes a reopened evidence thread", "no longer closed" in run(d, "doctor").stdout)
        write_progress(d, "Codex", first + block)
        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "Closed", "--status", "closed")
        check("doctor notes when a current blocker stops being live", "no longer live" in run(d, "doctor").stdout)
        for records, clue in (
            (first + first, "transition"),
            (event("start", step="PLAN-001/S9"), "S9"),
            (event("note", step="PLAN-099/S1", body="x"), "PLAN-099"),
            (event("start", author="Sol"), "author"),
            (event("start", at="2026-02-30T12:00:00Z"), "timestamp"),
            (event("start", stamp="3102, 1260"), "impossible stamp"),
            ("\n**[Codex, 0101, 1200]**\n\n`PLAN-001/S1` start at=" + EVENT_TIME + "\n", "separator"),
            (event("start", metadata=" thread=AGENT-001"), "metadata"),
            (first + event("block", metadata=" thread=ASK-001"), "metadata"),
            (first + event("done", metadata=" evidence=[7]"), "evidence"),
            (first + event("done", metadata=' evidence=["../invalid.md"]'), "evidence"),
            (first + event("done", metadata=' evidence=["valid.md"] trailing'), "evidence"),
        ):
            write_progress(d, "Codex", records)
            refused(f"doctor detects corrupt progress: {clue}", run(d, "doctor", expect_ok=False), clue)
        write_progress(d, "Codex", first, member="Optimus")
        refused("doctor compares progress Member header with filename", run(d, "doctor", expect_ok=False),
                "Member")
        write_progress(d, "Codex", first)
        write_plan(d, table.replace("First | Codex", "First | Sol"))
        refused("doctor catches ownership edits that invalidate recorded history",
                run(d, "doctor", expect_ok=False), "owner")
        write_plan(d, table.replace("First | Codex | -", "First | Codex | S2"))
        refused("doctor catches dependency edits that invalidate recorded history",
                run(d, "doctor", expect_ok=False), "dependency")
        write_plan(d, table)
        with own.open("a", encoding="utf-8") as out:
            out.write("\n```md\n")
        before = own.read_bytes()
        refused("progress append refuses a target with an unclosed fence", step(d, "note", "--body", "x",
                expect_ok=False), "unclosed fence at line")
        check("refused progress append leaves bytes intact", own.read_bytes() == before)
        refused("doctor locates an unclosed progress fence", run(d, "doctor", expect_ok=False),
                "unclosed fence at line")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_plan_index_optional():
    d = fresh()
    try:
        index = meta(d, "INDEX.md")
        original = index.read_text(encoding="utf-8")
        check("new indexes ship the optional plans markers", PLAN_START in original and PLAN_END in original)
        without_pair = original[:original.index(PLAN_START)] + original[original.index(PLAN_END) + len(PLAN_END):]
        index.write_text(without_pair, encoding="utf-8")
        check("old no-plan index sync emits no plans warning", "plans" not in run(d, "sync").stdout)
        check("old no-plan doctor emits no plans warning", "plans" not in run(d, "doctor").stdout)
        check("no-plan summaries have no new sections", "PLAN" not in run(d, "summary", "Codex").stdout
              and "PLAN" not in run(d, "summary").stdout)
        write_roster(d)
        add_thread(d)
        write_plan(d, STEPS + "| S1 | A | Codex | - | - |\n", title="Proof for `AGENT-090`")
        check("opt-in note supplies both markers once a plan exists", all(marker in run(d, "sync").stdout
              for marker in (PLAN_START, PLAN_END)))
        check("missing optional markers stay a doctor note", "plans" in run(d, "doctor").stdout)
        for broken in (f"{PLAN_START}\nkeep this", f"{PLAN_END}\nkeep this", f"{PLAN_END}\nkeep this\n{PLAN_START}",
                       f"{PLAN_START}\n{PLAN_START}\nkeep this\n{PLAN_END}"):
            index.write_text(without_pair + "\n" + broken + "\n", encoding="utf-8")
            check("sync diagnoses and preserves damaged plans markers",
                  "plans" in run(d, "sync").stdout and broken in index.read_text(encoding="utf-8"))
            refused("doctor treats damaged plans markers as a problem", run(d, "doctor", expect_ok=False),
                    "plans marker")
        index.write_text(without_pair + f"\n{PLAN_START}\nbody\n{PLAN_END}\n", encoding="utf-8")
        run(d, "sync")
        updated = index.read_text(encoding="utf-8")
        check("sync maintains opt-in plan table without rewriting history prose",
              "0/1" in updated and "Conversation history" in updated and "| Blocked (thread) |" in updated)
        check("doctor does not read plan titles as thread references", run(d, "doctor").returncode == 0)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_plan_custom_state_and_member_paths():
    with tempfile.TemporaryDirectory(prefix="handoff-plans-custom-") as tmp:
        d = pathlib.Path(tmp)
        state = "team/handoff"
        run(d, "init", "--state-dir", state)
        write_roster(d, state=state)
        run(d, "--state-dir", state, "new", "Agree", "--frm", "Opus", "--to", "Codex")
        run(d, "--state-dir", state, "plan", "new", "Parser", "--frm", "Opus")
        plan = next(meta(d, "plans", state).glob("*.md"))
        with plan.open("a", encoding="utf-8") as out:
            out.write("| S1 | A | Codex | - | - |\n")
        run(d, "plan", "--state-dir", state, "activate", "PLAN-001", "--frm", "Opus", "--agreed-in", "AGENT-001")
        run(d, "step", "start", "--state-dir", state, "PLAN-001/S1", "--frm", "Codex", "--root", str(d))
        check("nested commands carry state and root at all parser levels", meta(d, "progress/Codex.md", state).is_file()
              and not meta(d, "plans").exists() and "active" in run(d, "plan", "show", "PLAN-001", "--state-dir", state).stdout)
        write_roster(d, "CON", "LPT1.log", "C:stream", "name?", "../slip", "trailing.", "codex", state=state)
        for member in ("CON", "LPT1.log", "C:stream", "name?", "../slip", "trailing.", "codex"):
            refused(f"step rejects an unsafe or colliding progress filename for {member}",
                    run(d, "step", "note", "PLAN-001/S1", "--frm", member, "--body", "x",
                        "--state-dir", state, expect_ok=False), "filename")
        check("unsafe names create no progress files", len(list(meta(d, "progress", state).iterdir())) == 1)


def t_plan_concurrent_writes_and_failed_sync():
    d = fresh()
    try:
        write_roster(d)
        base = [sys.executable, str(CLI), "--root", str(d)]
        procs = [subprocess.Popen(base + ["plan", "new", title, "--frm", "Opus"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for title in ("One", "Two", "Three", "Four")]
        outputs = ["".join(p.communicate(timeout=15)) for p in procs]
        files = list(meta(d, "plans").glob("*.md"))
        check("concurrent plan creation never allocates one ID to two slugs",
              len(files) == sum(p.returncode == 0 for p in procs) > 0
              and len({f.name.split("-", 2)[1] for f in files}) == len(files)
              and all(p.returncode == 0 or (p.returncode == 1 and "retry" in output)
                      for p, output in zip(procs, outputs)), "\n".join(outputs))
        add_thread(d)
        write_plan(d, STEPS + "| S1 | A | Codex | - | - |\n", plan="PLAN-099")
        procs = [subprocess.Popen(base + ["step", "start", "PLAN-099/S1", "--frm", "Codex"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        outputs = ["".join(p.communicate(timeout=15)) for p in procs]
        check("competing member transitions commit only one start", sorted(p.returncode for p in procs) == [0, 1]
              and meta(d, "progress/Codex.md").read_text(encoding="utf-8").count("`PLAN-099/S1` start") == 1,
              "\n".join(outputs))
        index = meta(d, "INDEX.md")
        before = index.read_bytes()
        index.unlink()
        r = step(d, "block", "--thread", "AGENT-001", target="PLAN-099/S1", expect_ok=False)
        refused("failed INDEX refresh reports that the event was saved", r, "event saved")
        check("post-commit failure names sync recovery and keeps the event",
              "sync" in (r.stdout + r.stderr) and "`PLAN-099/S1` block"
              in meta(d, "progress/Codex.md").read_text(encoding="utf-8"))
        step(d, "note", "--body", "INDEX is still missing", target="PLAN-099/S1")
        check("notes can be saved independently of the INDEX", not index.exists())
        index.write_bytes(before)
        check("sync recovers after a saved event", run(d, "sync").returncode == 0)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_fence_aware_threads():
    d = fresh()
    try:
        write_roster(d)
        path = add_thread(d)
        raw = path.read_text(encoding="utf-8")
        examples = ("\n````md\n| **Status** | draft |\n---\n**[Codex, 0201, 1200]**\n"
                    "```\n**[Codex, 1 Jan 2026, 1200]**\n````\n"
                    "\n   ~~~ markdown\n**[Sol, 0301, 1200]**\n   ~~~\n"
                    "\n    **[Sol, 0401, 1200]**\n\nInline **[Sol, 0501, 1200]** example.\n"
                    "\n| **Status** | dropped |\n| **Updated** | example |\n")
        path.write_text(raw + examples, encoding="utf-8")
        summary = run(d, "summary").stdout
        check("thread header examples cannot change live state", "1 threads, 1 live" in summary and "open" in summary)
        run(d, "sync")
        check("backtick, tilde, indented and inline stamp examples are ignored", "(1 comments)" in
              path.read_text(encoding="utf-8"))
        check("doctor shares the same fence scan", "PROBLEMS" not in run(d, "doctor", expect_ok=False).stdout)
        # With the opening Status absent, reply must never patch the body table.
        path.write_text(path.read_text(encoding="utf-8").replace("| **Status** | open |\n", "", 1), encoding="utf-8")
        run(d, "reply", "AGENT-001", "--frm", "Codex", "--body", "Real reply", "--status", "answered")
        after = path.read_text(encoding="utf-8")
        check("reply updates only opening metadata", "| **Status** | answered |" in after.split("\n---\n")[0]
              and "| **Status** | dropped |" in after and "| **Updated** | example |" in after)
        check("real reply outside fences counts", "(2 comments)" in after)
        path.write_text(after + "\n~~~~md\n~~~\n", encoding="utf-8")
        before = path.read_bytes()
        refused("reply refuses an unclosed fence with a line number", run(d, "reply", "AGENT-001",
                "--frm", "Codex", "--body", "Invisible", expect_ok=False), "unclosed fence at line")
        check("refused reply leaves the thread intact", path.read_bytes() == before)
        refused("doctor locates unclosed thread fence", run(d, "doctor", expect_ok=False), "unclosed fence at line")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_plan_digest_guards_and_evidence_clock():
    d = fresh()
    try:
        write_roster(d)
        add_thread(d)
        table = STEPS + "| S1 | Proof | Codex | - | - |\n"
        plan = write_plan(d, table, status="draft")
        journal = write_progress(d, "Codex", event("note", body="Trailing hard break.  "))
        old_body = journal.read_bytes().replace(b"\r\n", b"\n")
        journal.write_bytes(old_body)
        step(d, "note", "--body", "Keep prior bytes")
        check("progress append preserves the exact previous bytes", journal.read_bytes().startswith(old_body))

        import handoff

        real_digest = handoff.digest

        def race(path):
            def edit_on_check(target):
                if target == path:
                    with target.open("ab") as out:
                        out.write(b"\nConcurrent edit.\n")
                return real_digest(target)
            return mock.patch.object(handoff, "digest", side_effect=edit_on_check)

        common = {"root": str(d), "state_dir": None}
        for path, command, args in (
            (plan, handoff.cmd_plan, argparse.Namespace(**common, action="activate", frm="Opus",
                                                        id="PLAN-001", agreed_in="AGENT-001")),
            (journal, handoff.cmd_step, argparse.Namespace(**common, action="note", frm="Codex",
                                                          target="PLAN-001/S1", body="stale write")),
        ):
            failure = ""
            with race(path):
                try:
                    command(args)
                except SystemExit as exc:
                    failure = str(exc)
            text = path.read_text(encoding="utf-8")
            check(f"digest guard preserves a concurrent edit to {path.name}", "changed on disk" in failure
                  and "Concurrent edit." in text and "stale write" not in text and "**Status** | active" not in text,
                  failure)
        check("failed digest guards clean up their temporary files", not list(d.glob("**/*.handoff-tmp")))
        write_plan(d, table)
        write_progress(d, "Codex", event("start") + event("block", metadata=" thread=AGENT-001")
                       + event("start", at="2026-01-01T13:00:00Z"))
        exact = d / "exact.json"
        exact.touch()
        timestamp = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(exact, (timestamp, timestamp))
        step(d, "done", "--evidence", exact.name)
        check("first start is the inclusive evidence boundary, even after resume",
              'evidence=["exact.json"]' in journal.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def run_all():
    print("agents-collaboration-protocol regression suite\n")
    for fn in (t_init, t_init_ships_the_tool,
               t_init_registers_existing_instruction_files_once,
               t_init_can_use_custom_state_dir, t_migrate_legacy_storage,
               t_migrate_refuses_split_storage, t_state_dir_rejects_unsafe_paths,
               t_init_ignores_vendor_directories, t_init_needs_the_skill_folder,
               t_init_inside_skill_skips_installed_copy, t_body_input,
               t_review_temp_lifecycle, t_review_temp_safety,
               t_history_row_reminder,
               t_summary, t_invocation_mode_summary, t_waiting_alias,
               t_close_missing_promotion_refuses_without_write,
               t_close_stale_promotion_refuses_without_write,
               t_close_succeeds_with_fresh_promotion,
               t_close_allows_answered_and_blocked_threads,
               t_close_accepts_file_changed_before_report_comment,
               t_close_requires_all_promoted_paths_fresh,
               t_close_rejects_unsafe_promoted_paths,
               t_close_refuses_terminal_threads,
               t_close_does_not_replace_reply_closed,
               t_history_nudge, t_history_stale_across_year_boundary,
               t_doctor_notes_ignored_log, t_doctor_notes_unknown_roster_participants,
               t_doctor_notes_invocation_mode_status,
               t_doctor_notes_callable_member_without_command,
               t_doctor_skips_unfilled_roster_template,
               t_roundtrip, t_unicode_legacy, t_year_boundary,
               t_sort_across_years, t_external_edit, t_concurrent,
               t_owes_reply, t_relay_stamping, t_brief_compact_flag, t_ask_and_approval,
               t_blank_status, t_doctor_catches, t_fence_aware_threads,
               t_plan_create_and_activate, t_plan_table_and_doctor, t_step_lifecycle,
               t_progress_ordering_and_doctor, t_plan_index_optional,
               t_plan_custom_state_and_member_paths, t_plan_concurrent_writes_and_failed_sync,
               t_plan_digest_guards_and_evidence_clock):
        print(f"{fn.__name__}:")
        try:
            fn()
        except Exception as e:
            FAIL.append(fn.__name__)
            print(f"  ERROR {fn.__name__}: {e}")
        print()
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("failed: " + ", ".join(FAIL))
    return not FAIL


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
