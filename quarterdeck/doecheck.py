# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""Is each host ready for a design's points?  `qd doe check` (QD-079).

`qd doe run` would find out at its first point: fio not installed, the
test file's directory not there, too little room on the drive for the
file, a filesystem that refuses O_DIRECT, a fio or a kernel without
io_uring, a level fio cannot take.  The check finds them all first, on
every host (and every drive, drives=), and says how to fix each.

One small POSIX sh script a host (or a drive), so one ssh each, which
reports facts in `QDCHECK|key|value` lines; qd judges them here, so what
counts as ready is Python, and tested.  On the host it runs:

  command -v and --version      the command's program (fio, for fio)
  command -v                    every other tool the config needs
                                (metadata.qd_needs: ethtool, sysbench)
  df -PkT on the file's dir     the filesystem, and its free space
  a 4 KiB scratch file          beside the test file (noclobber), with
                                dd oflag=direct when direct=1 is a level,
                                then 4 KiB fio jobs, one per ioengine
                                among the levels, and removed on exit
  fio --parse-only              each point's own command (once, where
                                points share one), which runs nothing
                                and opens no file

It writes nothing else, never the test file itself, and nothing at all
when the test file is a device: a run would write the device (which qd
doe run refuses without --yes), and the check never does.  qd files
nothing: the store is not touched.

fio 3.36's --parse-only takes --numjobs=4.5, --iodepth=16.5 and
--bs=4.5k without a word, then runs 4 jobs, 16 I/Os and blocks of 4
*bytes*, while the point is filed at the level given.  So a whole-number
factor at a level that is not one (doe before 0.5.4 put a Box-Behnken's
middle of 1..32 at 16.5, DOE-005) is refused here, by qd, not left to
fio's parse.

The manual: docs/larger-jobs.md: "Designed experiments: qd doe", and the
first real run of a fio study, docs/fio-study.md: "The first real run".
"""

import os
import re
import shlex

MARK = "QDCHECK|"

# a command that is more than one program and its arguments: a shell
# would read these, so its words are not fio's
SHELL_OPS = re.compile(r"[|;&<>`$()\\]")

OK, FAIL, SKIP, NOTE = "ok", "FAIL", "skip", "note"

# what to do about each check that fails, by its name in the table
FIX = {
    "host": "reach the host as qd run does (qd run -s HOSTS -- true says "
            "why it does not answer), then check again",
    "check": "the check stopped part way on the host: run it again, and "
             "with --timeout longer if the host is slow to answer",
    "program": "install it on the host, on the PATH a non-interactive "
               "ssh session has (apt install or dnf install it: fio, "
               "iperf3, sysbench and ethtool go by their own names)",
    "file": "fio's --filename is a file: name one, not a directory",
    "directory": "create it on the drive under test, or point "
                 "fixed_factors.filename (each host's drives=) at a file "
                 "on a filesystem that is mounted there",
    "space": "free that much on the drive, or make fixed_factors.size "
             "smaller (it is the file fio writes, and the span of the "
             "drive its I/O covers)",
    "write": "fio writes its file as this user too: make the directory "
             "writable for it, or run with --sudo",
    "O_DIRECT": "put the file on a filesystem that takes O_DIRECT (ext4 "
                "and xfs do; some tmpfs, nfs and fuse mounts do not), or "
                "take direct=1 out of the levels",
    "engine": "install a fio built with it, or take it out of the "
              "ioengine levels; io_uring also needs Linux 5.1 or later "
              "and kernel.io_uring_disabled 0 (1 allows it only to root "
              "and io_uring_group, 2 to nobody)",
    "points": "fix that level (or the command) in the config: it is what "
              "fio refuses",
    "levels": "fio runs a whole number there, not the level the point is "
              "filed at: upgrade doe (doehelper 0.5.4 keeps a "
              "Box-Behnken's middle whole, DOE-005), use "
              "settings.operation central_composite, or levels whose "
              "middle is a whole number (1 and 33)",
}


class Plan(object):
    """What the check looks for, read from the commands the points
    would run: the program, and for fio its file, size, engines, O_DIRECT,
    time a point, and each point's words for --parse-only."""

    def __init__(self):
        self.prog = ""
        self.needs = []         # the other tools it needs (qd_needs)
        self.fio = False        # a plain fio command: fio's checks apply
        self.file = ""          # --filename ({drive} on drives)
        self.files = []         # every file the points name
        self.size = None        # bytes, when --size is a number of them
        self.size_text = ""
        self.engines = []
        self.direct = False     # some point has --direct=1
        self.parse = []         # [("1,9", [words])]: each distinct
                                # command once, with the points that run it
        self.seconds = None     # a point's --ramp_time + --runtime
        self.ramp = None
        self.run = None
        self.timed = False      # --time_based: exactly that long
        self.points = 0


def words_of(command):
    """A plain command's words, or None: one program and its arguments,
    nothing a shell would read as more."""
    if SHELL_OPS.search(command):
        return None
    try:
        return shlex.split(command)
    except ValueError:
        return None


def program_of(command):
    """The program a command runs: its first word that is not a VAR=value
    in front of it."""
    words = words_of(command) or command.split()
    for w in words:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            continue
        return w
    return ""


def fio_options(words):
    """{option: value} of a fio command line's --name=value words, the
    last of each winning, as it does in fio."""
    out = {}
    for w in words[1:]:
        if w.startswith("--"):
            k, eq, v = w[2:].partition("=")
            out[k] = v if eq else ""
    return out


def fio_bytes(text, kb_base="1024"):
    """fio's size as bytes, or None where it is not a whole number of
    them (a share of the device, 50%, or a fraction fio misreads: 4.5k is
    4 bytes to fio 3.36).  fio's default kb_base=1024 is its compatibility
    mode: k, KB and K are 1024, and KiB 1000; kb_base=1000 swaps them."""
    m = re.match(r"^\s*(\d+)\s*([kmgtpe]?)(i?)(b?)\s*$", text or "", re.I)
    if not m:
        return None
    n, unit, iec = int(m.group(1)), m.group(2).lower(), bool(m.group(3))
    if not unit:
        return n
    if iec and not m.group(4):
        return None             # "4ki" is not a unit
    power = "kmgtpe".index(unit) + 1
    si = (str(kb_base).strip() == "1000")
    base = 1000 if iec != si else 1024
    return n * base ** power


def fio_seconds(text):
    """fio's runtime or ramp_time in seconds (60, 60s, 2m, 1h), or None."""
    m = re.match(r"^\s*(\d+)\s*(s|sec|m|min|h)?\s*$", text or "", re.I)
    if not m:
        return None
    mult = {"": 1, "s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600}
    return int(m.group(1)) * mult[(m.group(2) or "").lower()]


NEED_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def plan(commands, needs=()):
    """The Plan for commands, [(point, command)]: the points a run would
    measure, {drive} left in each for the drive it runs on; needs, the
    other tools the config names (metadata.qd_needs, QD-082)."""
    p = Plan()
    p.points = len(commands)
    if not commands:
        return p
    p.prog = program_of(commands[0][1])
    for n in needs:
        n = ("%s" % n).strip()
        if NEED_RE.match(n) and n != p.prog and n not in p.needs:
            p.needs.append(n)
    words0 = words_of(commands[0][1])
    p.fio = bool(words0) and os.path.basename(words0[0]) == "fio"
    if not p.fio:
        return p
    sizes, secs, ramps, runs = [], [], [], []
    for point, command in commands:
        words = words_of(command)
        if not words or os.path.basename(words[0]) != "fio":
            p.fio = False       # the points do not all run a plain fio
            return p
        o = fio_options(words)
        cmd = [words[0], "--parse-only"] + words[1:]
        # a replicated design (block_count 2, QD-079) runs each command
        # once a block: fio parses it once, for every point that runs it
        for i, (pts, seen) in enumerate(p.parse):
            if seen == cmd:
                p.parse[i] = ("%s,%s" % (pts, point), seen)
                break
        else:
            p.parse.append((str(point), cmd))
        f = o.get("filename", "")
        if f and f not in p.files:
            p.files.append(f)
        if "size" in o:
            p.size_text = o["size"]
            sizes.append(fio_bytes(o["size"], o.get("kb_base", "1024")))
        e = o.get("ioengine", "")
        if e and e not in p.engines:
            p.engines.append(e)
        if o.get("direct", "").strip().lower() in ("1", "true", "on",
                                                   "yes"):
            p.direct = True
        run = fio_seconds(o.get("runtime", ""))
        ramp = fio_seconds(o.get("ramp_time", "0"))
        secs.append(None if run is None or ramp is None else run + ramp)
        ramps.append(ramp)
        runs.append(run)
        p.timed = p.timed or "time_based" in o
    p.file = p.files[0] if p.files else ""
    # the largest size a point asks for; none at all when one cannot be read
    p.size = None if not sizes or None in sizes else max(sizes)
    if secs and None not in secs:
        p.seconds, p.ramp, p.run = max(secs), max(ramps), max(runs)
    p.engines.sort()
    return p


# The host's side: facts, one `QDCHECK|key|value` line each.  POSIX sh
# (dash, busybox ash and bash alike); set -f, so no word is globbed.
BODY = r"""
say() { printf 'QDCHECK|%s|%s\n' "$1" "$(printf '%s' "$2" | tr '\n|' '  ')"; }
last() { printf '%s\n' "$1" | grep -v '^[[:space:]]*$' | tail -n 1; }
said() { printf '%s\n' "$1" | grep -m 1 -e 'error=' -e '^fio: ' || last "$1"; }
say user "$(id -un 2>/dev/null)"
HAVE=0
if P=$(command -v "$PROG" 2>/dev/null); then
  HAVE=1
  if [ "$FIO" = 1 ]; then
    say prog "$P, $("$PROG" --version 2>&1 | head -n 1)"
  else
    say prog "$P"
  fi
else
  say prog_missing "$PATH"
fi
for N in $NEEDS; do
  if P=$(command -v "$N" 2>/dev/null); then say need "$N $P"; else say need_missing "$N"; fi
done
S=""
if [ -n "$F" ]; then
  DEV=0
  case "$F" in /dev/shm/*) ;; /dev/*) DEV=1 ;; esac
  if [ -b "$F" ] || [ -c "$F" ]; then DEV=1; fi
  D=$(dirname -- "$F")
  if [ "$DEV" = 1 ]; then
    say dev "$F"
  elif [ -d "$F" ]; then
    say isdir "$F"
  elif [ ! -d "$D" ]; then
    say dir_missing "$D"
  else
    say dir "$D"
    L=$(df -PkT -- "$D" 2>/dev/null | tail -n 1)
    if [ -n "$L" ]; then
      set -- $L
      say fs "${2:-}"; say avail_kib "${5:-}"; say mount "${7:-}"
    else
      L=$(df -Pk -- "$D" 2>/dev/null | tail -n 1)
      set -- $L
      say avail_kib "${4:-}"; say mount "${6:-}"
    fi
    if [ -f "$F" ]; then
      say file_bytes "$(stat -c %s -- "$F" 2>/dev/null || wc -c < "$F")"
    fi
    S="$D/.qd-check.$$"
    if E=$( { set -C; : > "$S"; } 2>&1 ); then
      trap 'rm -f -- "$S"' EXIT
      trap 'exit 130' HUP INT TERM
      if [ "$DIRECT" = 1 ]; then
        if E=$(dd if=/dev/zero of="$S" bs=4096 count=1 oflag=direct conv=notrunc 2>&1); then
          say direct_ok "$S"
        else
          say direct_fail "$(last "$E")"
        fi
      fi
    else
      say scratch_fail "$(last "$E")"
      S=""
    fi
  fi
fi
if [ "$HAVE" = 1 ] && [ "$FIO" = 1 ] && [ -n "$S" ]; then
  for E in $ENGINES; do
    if O=$("$PROG" --name=qd-check --filename="$S" --size=4k --bs=4k --rw=write --ioengine="$E" --direct=0 2>&1); then
      say engine_ok "$E"
    else
      say engine_fail "$E $(said "$O")"
    fi
  done
fi
if [ -r /proc/sys/kernel/io_uring_disabled ]; then
  say uring_disabled "$(cat /proc/sys/kernel/io_uring_disabled)"
fi
pt() { n=$1; shift; if O=$("$@" 2>&1); then say parse_ok "$n"; else say parse_fail "$n $(said "$O")"; fi; }
"""


def script(p):
    """The shell script the check runs on each host, {drive} in it where
    the points' file is each drive's."""
    head = ["set -f",
            "F=%s" % shlex.quote(p.file),
            "PROG=%s" % shlex.quote(p.prog),
            "NEEDS=%s" % shlex.quote(" ".join(p.needs)),
            "FIO=%d" % (1 if p.fio else 0),
            "DIRECT=%d" % (1 if p.direct else 0),
            "ENGINES=%s" % shlex.quote(" ".join(p.engines))]
    tail = []
    if p.fio and p.parse:
        tail.append('if [ "$HAVE" = 1 ]; then')
        tail.append('  if O=$("$PROG" --parse-only --name=qd-check '
                    '--size=4k 2>&1); then')
        for point, words in p.parse:
            tail.append("    pt %s %s" % (point, " ".join(
                shlex.quote(w) for w in words)))
        tail.append("  else")
        tail.append('    say parse_none "$(last "$O")"')
        tail.append("  fi")
        tail.append("fi")
    tail.append("say done 1")
    return "\n".join(head) + BODY + "\n".join(tail) + "\n"


def command(p):
    """What runs on a host: the script, under sh whatever its login shell
    is."""
    return "sh -c %s" % shlex.quote(script(p))


def read(text):
    """The facts a host reported: {key: [values]}, in order."""
    facts = {}
    for ln in (text or "").splitlines():
        if not ln.startswith(MARK):
            continue
        k, _, v = ln[len(MARK):].partition("|")
        facts.setdefault(k, []).append(v.strip())
    return facts


def human(n):
    """Bytes as fio and df people read them: 8 GiB, 58.7 GiB."""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if n < 1024 or unit == "PiB":
            text = ("%d" % n) if n == int(n) else ("%.1f" % n)
            return "%s %s" % (text, unit)
        n /= 1024.0
    return "%d B" % n


def one(facts, key):
    vals = facts.get(key) or []
    return vals[-1] if vals else None


def judge(p, facts, answered, error=""):
    """[(check, result, detail)] for one host or drive.  answered: the
    host ran the script (fleet.OK); error: why not, when it did not."""
    rows = []
    if "done" not in facts:
        if not answered:
            return [("host", FAIL, error or "did not answer")]
        return [("check", FAIL, "the host did not run the check to its "
                 "end%s" % ((": " + error) if error else ""))]
    user = one(facts, "user") or "this user"
    if "prog_missing" in facts:
        rows.append(("program", FAIL, "%s is not installed: not on the "
                     "PATH (%s)" % (p.prog, one(facts, "prog_missing"))))
    else:
        rows.append(("program", OK, one(facts, "prog") or p.prog))
    found = dict(v.split(" ", 1) for v in facts.get("need") or []
                 if " " in v)
    missing = facts.get("need_missing") or []
    for n in p.needs:
        if n in missing:
            rows.append(("program", FAIL, "%s is not installed: not on the "
                         "PATH, and the design needs it" % n))
        elif n in found:
            rows.append(("program", OK, found[n]))
    if not p.fio:
        return rows
    have_fio = "prog_missing" not in facts
    if not p.file:
        rows.append(("file", SKIP, "the command names no --filename"))
    elif "dev" in facts:
        rows.append(("file", SKIP, "%s is a device: the check writes "
                     "nothing to it (a run writes the device itself)"
                     % one(facts, "dev")))
    elif "isdir" in facts:
        rows.append(("file", FAIL, "%s is a directory" % one(facts,
                                                              "isdir")))
    elif "dir_missing" in facts:
        rows.append(("directory", FAIL, "%s does not exist"
                     % one(facts, "dir_missing")))
    elif "dir" in facts:
        fs, mnt = one(facts, "fs"), one(facts, "mount")
        rows.append(("directory", OK, "%s%s%s" % (
            one(facts, "dir"), (", on %s" % mnt) if mnt else "",
            (" (%s)" % fs) if fs else "")))
        rows.append(space_row(p, facts))
    writable = bool(facts.get("dir")) and "scratch_fail" not in facts
    if "scratch_fail" in facts:
        rows.append(("write", FAIL, "cannot write in %s as %s: %s" % (
            one(facts, "dir"), user, one(facts, "scratch_fail"))))
    nowhere = ("not checked: %s" % (
        "the file is a device" if "dev" in facts else
        "nowhere to write the 4 KiB scratch file"))
    if p.direct:
        if "direct_ok" in facts:
            rows.append(("O_DIRECT", OK, "4 KiB written with O_DIRECT, "
                         "and removed"))
        elif "direct_fail" in facts:
            rows.append(("O_DIRECT", FAIL, "%s refuses O_DIRECT (direct=1 "
                         "is a level): %s" % (
                             one(facts, "dir"), one(facts, "direct_fail"))))
        else:
            rows.append(("O_DIRECT", SKIP, nowhere))
    ok_e = set(facts.get("engine_ok") or [])
    bad_e = dict((v.split(" ", 1) + [""])[:2]
                 for v in facts.get("engine_fail") or [])
    uring = one(facts, "uring_disabled")
    for e in p.engines:
        if e in ok_e:
            rows.append((e, OK, "4 KiB written with it, and removed"))
        elif e in bad_e:
            rows.append((e, FAIL, "fio cannot use it here: %s%s" % (
                bad_e[e], (" (kernel.io_uring_disabled is %s)" % uring)
                if e.startswith("io_uring") and uring not in (None, "", "0")
                else "")))
        elif not have_fio:
            rows.append((e, SKIP, "not checked: no %s" % p.prog))
        else:
            rows.append((e, SKIP, nowhere if not writable else
                         "not checked"))
    if not have_fio:
        rows.append(("points", SKIP, "not checked: no %s" % p.prog))
    elif "parse_none" in facts:
        rows.append(("points", SKIP, "not checked: this fio has no "
                     "--parse-only (%s)" % one(facts, "parse_none")))
    elif p.parse:
        fails = facts.get("parse_fail") or []
        for v in fails:
            point, _, why = v.partition(" ")
            rows.append(("points", FAIL, "%s %s: %s" % (
                "points" if "," in point else "point",
                point.replace(",", ", "), why)))
        if not fails:
            rows.append(("points", OK, "%d of %d commands parse (fio "
                         "--parse-only)%s" % (
                             len(facts.get("parse_ok") or []), len(p.parse),
                             ", the %d points' distinct ones" % p.points
                             if p.points > len(p.parse) else "")))
    return rows


def space_row(p, facts):
    """Free space against the file: what --size needs, less what of the
    file is there already (fio reuses a file that is large enough)."""
    if p.size is None:
        return ("space", SKIP, "not checked: --size=%s is not a number of "
                "bytes" % p.size_text if p.size_text else
                "not checked: the command gives no --size")
    try:
        avail = int(one(facts, "avail_kib")) * 1024
    except (TypeError, ValueError):
        return ("space", SKIP, "not checked: df gave no free space for %s"
                % one(facts, "dir"))
    try:
        have = int(one(facts, "file_bytes") or 0)
    except ValueError:
        have = 0
    gap = max(0, p.size - have)
    there = (", %s of it there already" % human(have)) if have else ""
    if avail >= gap:
        return ("space", OK, "%s free; the file needs %s%s" % (
            human(avail), human(p.size), there))
    return ("space", FAIL, "%s free; the file needs %s%s, %s more than "
            "is free" % (human(avail), human(p.size), there,
                         human(gap - avail)))


def level_rows(fio, between):
    """The design's own check, the same on every host: a whole-number
    factor at a level that is not a whole number.  between: doe.between's
    [(factor, level)]."""
    if not between:
        return []
    text = ", ".join("%s %s" % (n, v) for n, v in between)
    if fio:
        return [("levels", FAIL, "%s: fio takes a whole number there and "
                 "says nothing (--numjobs=4.5 runs 4 jobs, --bs=4.5k is 4 "
                 "bytes), so the point would be filed at a level it did "
                 "not run" % text)]
    return [("levels", NOTE, "%s, between two whole-number levels: "
             "check the command takes a fraction there" % text)]
