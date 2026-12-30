# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""qd -- run it everywhere, keep what came back, read it any way you like.

Run
  qd run [HOSTS] [OPTIONS] -- COMMAND  on every host -> a dataset
  qd ask [HOSTS] [OPTIONS] -- COMMAND  then who agrees and who differs
  qd survey [HOSTS] | probe [NAME...]  the standard set; by name, or yours
  qd do [OPTIONS] -- TOOL ARGS...      mx, iperf, agree, reckon, dcprobe
  qd setup [HOSTS] | hosts [HOSTS]     first run, step by step; the host list
Read it back
  qd log [RUN] | show RUN | coverage   what is kept; a table; tests owed
  qd stats|freq|hist|outliers RUN      spread, who said which, far ones
  qd odd [RUN] | pivot|trend RUN       unlike the rest; wide; a sparkline
  qd view [RUN] | web                  full-screen; in a browser
Over time
  qd diff [OLD] NEW | again [RUN]      what changed; a run once more
  qd compare RUN --last N -c COL       N runs side by side; a study: --study S
  qd changes RUN -c COL [--last N]     where each host's level moved
Judge and report
  qd check RUN --against F [--rule R]  pass/fail by requirement, one verdict
  qd report RUN|campaign:NAME -o DIR   an evidence package
  qd peers define|ls|show|rm           hosts that should agree, named
  qd baseline set|ls|show|rm           blessed runs: compare --baseline
Larger jobs
  qd split [HOSTS] --by rack|--into N  one host list into several
  qd campaign new|run|status|retry|ls  a system in parts, progress kept
  qd doe new|init|plan|check|run|status|analyze|next|surface  experiments
  qd join RUN TELEMETRY                beside Splunk/Prometheus samples
Stores and output
  qd store new|ls|use|rename|rm|clear|export|import    named stores
  qd rm RUN... --yes | import PATH...  delete runs; output already on disk
  qd export RUN [--format F] | floor   CSV, JSON, HEC...; the floor plan
Help
  qd hints | doctor [HOST] | start | demo | help [VERB] | completion bash|zsh

The core loop:
  qd run -s hosts.txt -- uname -r      every host, every answer, kept
  qd freq latest A                     who said which (A: an unnamed column)
  qd outliers latest COL               who is far from the rest
  qd compare NAME -c COL --last 5      the last five runs, host by host
  qd web                               all of it, in a browser

Stored by provost: --store, QD_STORE, else its own choice.
RUN: latest, latest~1, an id or part of one, a --name, ds:NAME, a file; :TABLE
a table, @STORE a store (latest:hosts@wr01): docs/concepts.md: "Naming a run"

Exit status: 0 done, every host answered; 1 a finding (a host that did
not answer, a difference, a failed check); 2 usage error, or I/O failed.

New to qd? qd demo, then docs/getting-started.md; your own fleet: qd setup.
Full manual: https://github.com/MartinGallagher-code/quarterdeck/tree/main/docs
"""

import argparse
import contextlib
import datetime
import difflib
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from . import VERSION
from .common import (PROG, VERSION_TEXT, QdError, _stdio_safe, check_numbers,
                     die, env, env_float, env_int, plural, warn, write_text)
from . import diff as diffmod
from . import drives as drivesmod
from . import filing, fleet, hosts as hostmod, importers, launch, query
from . import pacing
from . import policy as policymod
from . import render, stats, store as storemod, table as tablemod, tools
from . import whoran
from .store import describe_entry, load_ref, now_iso, shown_id, \
    split_ref, split_store

# ---------------------------------------------------------------------------
# Safety: the same typo guard as agree's, for the same 3am reason
# ---------------------------------------------------------------------------
#
# canonical copy: binnacle/agree.py DANGER.  A typo guard, not security:
# --yes defeats it and so does quoting cleverness.

DANGER = [
    (r"\brm\s+(-\w+\s+)*-\w*[rf]", "rm -rf"),
    (r"\bmkfs(\.\w+)?\b", "mkfs"),
    (r"\bdd\b.*\bof=", "dd of="),
    (r">\s*/dev/[sh]d[a-z]", "writing to a raw disk"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "shutdown/reboot"),
    (r"\bsystemctl\s+(stop|restart|disable|mask)\b", "systemctl stop/restart"),
    (r"\b(apt|apt-get|yum|dnf|zypper)\b.*\b(remove|purge|erase)\b",
     "package removal"),
    (r"\buserdel\b|\bgroupdel\b", "user deletion"),
    (r"\bchmod\s+-R\b|\bchown\s+-R\b", "recursive chmod/chown"),
    (r"\btruncate\b", "truncate"),
    (r":\(\)\s*\{", "fork bomb"),
    (r"\biptables\s+-F\b|\bnft\s+flush\b", "firewall flush"),
    # qd's own, not yet in binnacle's copy (QD-067): fio writing a device,
    # which destroys what is on it; a file on its filesystem does not
    (r"\bfio\b(?=.*--?filename[= ]\s*/dev/(?!null\b|shm/|zero\b))"
     r"(?=.*--?(rw|readwrite)[= ]\s*(\w*write|rw|randrw|\w*trim\w*)\b)",
     "fio writing a raw device"),
]


def check_danger(command, yes, verb="run", again=None):
    """Refuse a command agree would refuse, unless --yes; `verb` is the qd
    command to repeat with --yes (run, campaign new, doe run), or `again`
    the whole line to repeat (a saved probe's)."""
    for pat, label in DANGER:
        if re.search(pat, command):
            if yes:
                return
            extra = ""
            if not hostmod.stdin_is_tty():
                extra = ("  (nothing is attached to this terminal, so there "
                         "is nobody to confirm)")
            die("refusing to run this on a fleet: it looks like %s.%s\n"
                "  If you meant it, add --yes:\n    %s"
                % (label, extra, again or "%s %s --yes ... -- %s"
                   % (PROG, verb, command)))


# ---------------------------------------------------------------------------
# Small shared pieces
# ---------------------------------------------------------------------------

def out(text=""):
    sys.stdout.write(text + "\n")


# the verbs that file into the store, or delete from it; and the actions
# that do, of the verbs that only sometimes do
WRITES = ("run", "probe", "do", "import", "rm", "again")
WRITE_ACTIONS = {"campaign": ("new", "run", "retry"),
                 "doe": ("run", "optimize", "restore"),
                 "peers": ("define", "rm"), "baseline": ("set", "rm")}


def store_of(args):
    """The store this command uses: --store NAME|DIR, QD_STORE, provost's
    explicit choice, the active store, provost's default (stores.py).  A
    remote store's copy is fetched first; a command that would file into
    one, or delete from it, is refused before it does anything."""
    from . import stores
    verb = getattr(args, "verb", None)
    # doctor and setup report the store in use themselves, a few lines on:
    # the "no store is active" warning would say it twice (QD-102)
    path, name, _ = stores.choose(getattr(args, "store", None),
                                  quiet=verb in ("doctor", "setup"),
                                  fetch=False)
    if verb in WRITES or getattr(args, "action", None) in \
            WRITE_ACTIONS.get(verb, ()):
        stores.refuse_writes(path, "delete from" if verb == "rm"
                             else "file into", name)
    else:
        stores.ready(path, name)
    return storemod.Store(path)


def home_store(args):
    """The command's own store (store_of), opened once per command."""
    cache = args.__dict__.setdefault("_stores", {})
    if None not in cache:
        cache[None] = store_of(args)
    return cache[None]


def named_store(args, name):
    """The registered store NAME, for a reference that names it
    (REF@STORE): opened once per command however many references name it,
    a remote store's copy fetched as store_of fetches it.  Only a
    registered name -- a directory is --store's job -- and an unknown one
    is an error, never the command's own store instead."""
    from . import stores
    cache = args.__dict__.setdefault("_stores", {})
    if name in cache:
        return cache[name]
    cfg = stores.load()
    if name not in cfg["stores"]:
        have = sorted(cfg["stores"])
        die("no store named %r (REF@STORE names a registered store): the "
            "stores are %s (qd store ls)"
            % (name, ", ".join(have) if have else
               "none yet -- qd store new NAME makes one"))
    path = os.path.abspath(os.path.expanduser(cfg["stores"][name]))
    own = stores.choose(getattr(args, "store", None), quiet=True,
                        fetch=False)[0]
    if os.path.abspath(own) == path:
        st = home_store(args)          # the command's own: no @ to show
    else:
        stores.ready(path, name, cfg)
        st = storemod.Store(path)
        st.via = name
    cache[name] = st
    return st


def ref_store(args, ref):
    """(store, REF) for a reference that may name its store: `REF@STORE`
    reads REF in the registered store STORE, a bare REF in the command's
    own.  Only the reading commands call this; the writing ones file into
    --store and nowhere else."""
    r, name = split_store(ref)
    if name is None:
        return home_store(args), ref
    return named_store(args, name), r


def manifest_argv():
    return tools.find_tool("manifest")


def collect(args, local=True):
    """The hosts a command runs on: --rerun's, --via srun's allocation, or
    every way of naming a fleet (hostmod.collect_hosts).  When nothing
    names one, this machine (QD-037), unless `local` is False: `qd split`
    and `qd campaign new` over one workstation are more likely a forgotten
    -s than meant, so they keep refusing.

    args._host_files is set to the host files the list was read from
    (absolute paths), or [] when anything else named a host or --first
    cut it: what `qd run` records for `qd again` (QD-061), which hands
    its hosts back in args._hosts_given."""
    args._host_files = []
    given = getattr(args, "_hosts_given", None)
    if given is not None:
        return list(given)
    if getattr(args, "rerun", None):
        if args.servers or args.server or args.layout or args.select:
            die("--rerun is the host list -- the hosts that were not ok in "
                "the run it names -- so it takes no -s, -S or --layout")
        hs = rerun_hosts(args)
        if not getattr(args, "via", None) and \
                getattr(args, "_rerun_via", None) == "local":
            # a run on this machine is rerun the way it ran
            args.via = "local"
        return hs[:args.first] if args.first is not None else hs
    if getattr(args, "via", None) == "srun" and not (
            args.servers or args.server or args.layout or args.select
            or env("SERVERS")):
        # inside an allocation its nodes are the fleet, not a hosts.txt
        # that happens to be in this directory
        hs = launch.allocation_hosts(launch.need_allocation(
            launch.allocation()))
        return hs[:args.first] if args.first is not None else hs
    files = []
    hs = hostmod.collect_hosts(
        servers=args.servers, inline=args.server, layout=args.layout,
        selectors=args.select, first=args.first,
        manifest_argv=manifest_argv() if args.layout else None,
        allow_none=True, files=files)
    if files and None not in files and args.first is None:
        args._host_files = files
    if hs is None:
        if not local:
            die(hostmod.NO_HOSTS)
        hs = this_machine(args)
    return hs


def this_machine(args):
    """The fleet when nothing names one (QD-037): this machine, one host,
    reached by --via local unless --via or QD_VIA says otherwise.  qd says
    so, once, unless --via local named it; and --sudo is refused on it
    unless it was named, so a forgotten -s never runs a command as root
    here."""
    h = hostmod.local_host()
    given = getattr(args, "via", None)
    if hasattr(args, "via") and not given:
        args.via = "local"
    if getattr(args, "sudo", False) and given != "local":
        die("--sudo with no hosts named would run the command as root on "
            "this machine, %s: name it to mean it (-S localhost, or --via "
            "local), or name the hosts (-s FILE, -S a,b,c)" % h.name)
    if given != "local" and not getattr(args, "_local_said", False):
        args._local_said = True
        how = "" if not hasattr(args, "via") else \
            ", reached without ssh (--via local)" if not given else \
            ", reached by --via %s at %s" % (given, h.addr)
        warn("no hosts named, so the fleet is this machine, %s%s; name "
             "hosts with -s FILE, -S a,b,c, QD_SERVERS or a hosts.txt here"
             % (h.name, how))
    return [h]


def rerun_hosts(args):
    """--rerun RUN (QD-027): the hosts whose last pass in RUN ended in
    anything but ok -- unreachable, timed out, failed, not-run -- with
    their addresses and attributes, in RUN's order.  The last try counts
    (--retries): a host that answered on its second try is ok.  Sets
    args._rerun_of, which the new run's qd.runs row carries."""
    hs, seen, ids, vias = [], set(), [], set()
    for ref in args.rerun:
        st, r = ref_store(args, ref)
        e = st.resolve(r)
        if not isinstance(e, storemod.Run) or e.meta.get("kind") != "run":
            die("--rerun %s: %s is not a run on the fleet (qd run, qd probe, "
                "a campaign's part or a design point): nothing to rerun"
                % (ref, shown_id(e)))
        ids.append(e.id)
        vias.add(e.meta.get("via") or "ssh")
        for h, row in last_pass_hosts(e):
            if row.get("status") == fleet.OK or h.name in seen:
                continue
            seen.add(h.name)
            hs.append(h)
    args._rerun_of = ids
    args._rerun_via = vias.pop() if len(vias) == 1 else None
    if not hs:
        die("nothing to rerun: every host in %s answered ok"
            % ", ".join(ids), 0)
    return hs


def last_pass_hosts(e):
    """[(Host, qd.hosts row)] for every host in run e's last pass, in its
    order, with the address and attributes it ran with; the row is the
    host's last try (--retries): a host that answered on its second try
    is ok.  --rerun's hosts are the ones not ok; `qd again`'s, all."""
    rows = e.store.host_rows(e.id)
    last = max([int(h.get("pass") or 1) for h in rows] or [1])
    final, order = {}, []
    for h in rows:
        if int(h.get("pass") or 1) != last:
            continue
        name = h.get("host", "")
        if name not in final:
            order.append(name)
        if name not in final or int(h.get("attempt") or 1) >= int(
                final[name].get("attempt") or 1):
            final[name] = h
    got = []
    for name in order:
        h = final[name]
        addr = h.get("addr") or ""
        got.append((hostmod.parse_host_token(
            "%s=%s" % (name, addr) if addr else name,
            storemod.split_attrs(h.get("attrs"))), h))
    return got


def strip_dashes(cmd):
    return cmd[1:] if cmd and cmd[0] == "--" else cmd


def subset(args, t):
    """The rows --where keeps, in --sort order, as a table."""
    rows = query.where(t, getattr(args, "where", None))
    if getattr(args, "sort", None):
        rows = query.sort_rows(t, rows, args.sort)
    s = t.derive(rows=rows)
    if getattr(args, "cols", None):
        s = s.derive(columns=[c.strip() for c in args.cols.split(",")
                              if c.strip()])
    return s


def scope(args, t, s):
    """What a report says about which rows it read."""
    bits = []
    if getattr(args, "where", None):
        bits.append("where " + " and ".join(args.where))
    if len(s.rows) != len(t.rows):
        bits.append("%d of %d rows" % (len(s.rows), len(t.rows)))
    else:
        bits.append(plural(len(t.rows), "row"))
    return ", ".join(bits)


def source_name(t):
    e = getattr(t, "entry", None)
    if e is not None:
        return shown_id(e, t.name if len(e.tables) > 1 else None)
    return t.source or t.name


def emit(args, t, text_lines):
    """Write a result as the format asked for: text for people, or the
    tidy table behind it for whatever comes next."""
    fmt = getattr(args, "format", None) or "text"
    dest = getattr(args, "output", None) or "-"
    if fmt == "text":
        write_text(dest, render.page(text_lines))
        return
    if fmt not in tablemod.WRITERS:
        die("unknown --format %r (want text, %s)"
            % (fmt, ", ".join(sorted(tablemod.WRITERS))))
    write_text(dest, tablemod.WRITERS[fmt](t))


def width_of(args):
    return render.terminal_width(getattr(args, "width", None))


def num_or_blank(v):
    return stats.fmt_num(v) if v is not None else ""


# ---------------------------------------------------------------------------
# hosts
# ---------------------------------------------------------------------------

def cmd_hosts(args):
    if args.selectors:
        if not args.layout:
            die("selectors need --layout FILE")
        args.select = (args.select or []) + args.selectors
    hs = collect(args)
    if args.csv:
        attrs = hostmod.attr_columns(hs)
        t = tablemod.Table(["host", "addr", "port"] + attrs, [
            [h.name, h.addr, str(h.port or "")] +
            [dict(h.attrs).get(a, "") for a in attrs] for h in hs], "hosts")
        sys.stdout.write(tablemod.to_csv(t))
        return 0
    for h in hs:
        out(h.token(plain=args.plain))
    return 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

# A host's stderr is kept in qd.hosts up to this much; the first line of it
# is the `error` column either way.
STDERR_KEEP = 16384


def outcome_counts(results):
    counts = {}
    for r in results:
        counts[r.outcome] = counts.get(r.outcome, 0) + 1
    return counts


def new_run_id(st, label, at=None):
    """A run's id: when it ran, in this machine's time, and its label.
    `at` (seconds since the epoch) is a time a caller gives the run --
    qd demo's, never a flag's -- written in UTC, so it is the same id on
    every machine."""
    stamp = time.strftime("%Y%m%d-%H%M%S") if at is None else \
        time.strftime("%Y%m%d-%H%M%S", time.gmtime(at))
    base = "%s-%s" % (stamp, tablemod.slug(label or "")[:32].strip("_")
                      or "run")
    taken = st.run_ids()
    held = id_claims(st)
    rid, k = base, 2
    while rid in taken or not claim_id(held, rid):
        rid = "%s-%d" % (base, k)
        k += 1
    return rid


def id_claims(st):
    """Where run ids are claimed for a store.  Two qd processes filing into
    one store each pick an id before either has filed, so the store alone
    cannot tell the second its id is taken -- two runs of `echo` in the
    same second were filed as one.  Kept in qd's cache, never the store,
    which provost commits whole; claims older than a day are dropped."""
    import hashlib
    d = os.path.join(storemod.cache_root(), "ids", hashlib.sha1(
        st.root.encode("utf-8")).hexdigest()[:16])
    try:
        os.makedirs(d, exist_ok=True)
        old = time.time() - 86400
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if os.path.getmtime(p) < old:
                os.rmdir(p)
    except OSError:
        pass
    return d


def claim_id(held, rid):
    """mkdir is atomic: of two processes claiming one id, one gets it."""
    try:
        os.mkdir(os.path.join(held, rid))
        return True
    except FileExistsError:
        return False
    except OSError:
        return True         # no cache to claim in: the store's word only


def run_row(rid, kind, name, command, created, **kw):
    """The qd.runs row: what ran, where, when, how it went."""
    d = {"run": rid, "kind": kind, "name": name, "command": command,
         "created": created, "finished": now_iso(), "cwd": os.getcwd(),
         "qd": VERSION}
    d.update(whoran.local())
    d.update(kw)
    return ["" if d.get(c) is None else str(d[c])
            for c in storemod.RUN_COLUMNS]


def host_row(rid, r):
    h = r.host
    # as a host line writes it, so it reads back the same: fd00::1:2222
    # would be another address, on port 22
    addr = ("[%s]" % h.addr if ":" in h.addr and h.port else h.addr) + (
        ":%d" % h.port if h.port else "")
    # ts to the millisecond: with duration_s it is the host's own window,
    # which `qd join` lines telemetry up against (a whole second, before
    # 0.12.0, left the window up to a second short)
    # a host qd never tried (not-run) has no rc, start, duration or
    # bytes: blank, never zero
    ran = r.outcome != fleet.NOT_RUN
    return [rid, h.name, addr if (h.addr != h.name or h.port) else "",
            str(r.pass_no), "" if r.started is None else "%.3f" % r.started,
            r.outcome, "" if r.rc is None else str(r.rc),
            "" if r.duration is None else "%.2f" % r.duration,
            str(len(r.stdout.encode("utf-8"))) if ran else "",
            r.error(), storemod.join_attrs(h.attrs),
            r.stderr[:STDERR_KEEP], str(r.attempt),
            (r.preamble or "")[:STDERR_KEEP]]


def filed(st, rid, notes, batch, cleanup=True):
    """The run just filed, read back from the store -- proof it is there.
    If it is not, the answers are still on disk, and how to file them is
    said: a fleet's answers are never thrown away for want of a store."""
    st.reset()
    for e in reversed(st.entries()):
        if e.id == rid:
            if cleanup:
                batch.cleanup()
            if notes:
                e.meta.setdefault("notes", []).extend(notes)
            return e
    die("provost did not file this run%s\n  what came back is kept in %s"
        % ((": " + notes[-1]) if notes else "", batch.dir))


def file_batch(prov, batch, what):
    try:
        return filing.notes_of(prov, batch, what)
    except QdError as exc:
        die("%s\n  what came back is kept in %s" % (exc, batch.dir), exc.code)


def cmd_run(args):
    got = start_run(args)
    if got is None:
        return 0
    command, hs, job = got
    report_run(args, command, hs, job)
    return job.rc


def start_run(args):
    """What `qd run` does before it reports: the hosts, the command, the
    fan-out and the filing.  -> (command, hosts, Job), or None for
    --dry-run.  `qd ask` runs this, so its run is qd run's."""
    cmd = strip_dashes(args.command)
    if args.script:
        if not os.path.isfile(args.script):
            die("no such script: %s" % args.script)
    elif not cmd:
        die("nothing to run: put the command after --, e.g.\n"
            "  %s %s --servers hosts.txt -- uptime"
            % (PROG, getattr(args, "verb", None) or "run"))
    hs = collect(args)
    check_limit(args, hs)
    push = list(args.push or [])
    for f in push:
        if not os.path.isfile(f):
            die("no such file to push: %s" % f)
    if args.script:
        push.append(args.script)
        command = remote_script(args, args.script, cmd)
    else:
        command = " ".join(cmd)
    check_danger(command, args.yes)
    label = args.name or (os.path.basename(args.script) if args.script
                          else os.path.basename(command.split()[0])
                          if command.split() else "run")
    # what `qd again` (QD-061) needs to run it again exactly, beside the
    # via and sudo every fan-out records
    again = {"timeout_s": "%g" % args.timeout, "pushed": len(push),
             "host_list": "\n".join(getattr(args, "_host_files", []))}
    job = fleet_run(args, hs, command, label, push, extra=again)
    args._job = job
    if job is None:
        return None
    return command, hs, job


def cmd_ask(args):
    """qd ask [HOSTS] -- CMD (QD-059): `qd run`, then `qd freq latest A`,
    in one step.  The run is start_run()'s, so it is filed exactly as qd
    run files it; the count is stats.freq's, as qd freq counts.  What it
    prints is the consensus -- each answer, how many gave it and who --
    and the hosts that did not answer.  An answer provost read as more
    than one column has no single value to count: qd run's own summary,
    said so.  Exit 1 names its step: the run (a host did not answer) or
    the count (the answers differ)."""
    got = start_run(args)
    if got is None:
        return 0
    command, hs, job = got
    t, entry = job.table, job.entry
    bad = [r for r in job.last if r.outcome != fleet.OK]
    ok = t.derive(rows=query.where(t, ["status=ok"]))
    filled = [c for c in data_columns(t)
              if ok.has(c) and ok.kind(c) != "empty"]
    if len(filled) > 1:
        out("%s ask: the answer is %d columns (%s), not one value to count:"
            " qd run's summary instead" % (
                PROG, len(filled), ", ".join(filled[:6]) +
                (" ..." if len(filled) > 6 else "")))
        report_run(args, command, hs, job, title=PROG + " ask")
        return job.rc
    lines = run_head_lines(command, hs, job, PROG + " ask")
    col = filled[0] if filled else None
    groups, silent = [], [r[ok.index("host")] for r in ok.rows]
    if col is not None:
        ci = ok.index(col)
        said = ok.derive(rows=[r for r in ok.rows if r[ci].strip()])
        silent = [r[ok.index("host")] for r in ok.rows
                  if not r[ci].strip()]
        groups = stats.freq(said, col)
    lines.extend(ask_answer_lines(groups, silent, len(ok.rows), col))
    lines.extend(did_not_answer_lines(bad))
    findings = []
    if bad:
        findings.append("%s did not answer (the run)"
                        % plural(len(bad), "host"))
    if len(groups) > 1:
        findings.append("%d different answers (the count)" % len(groups))
    if silent and groups:
        findings.append("%s answered with nothing (the count)"
                        % plural(len(silent), "host"))
    lines.append("")
    if findings:
        lines.append("  NOT ALIKE  " + "; ".join(findings))
    elif len(ok.rows) == 1:
        lines.append("  ALIKE  the one host answered%s" % (
            "" if groups else ", printing nothing"))
    elif groups:
        lines.append("  ALIKE  all %d hosts said the same" % len(ok.rows))
    else:
        lines.append("  ALIKE  all %d hosts answered, printing nothing"
                     % len(ok.rows))
    lines.extend(ask_next_steps(col, bad, groups))
    sys.stdout.write(render.page(lines))
    return 1 if findings else 0


def ask_answer_lines(groups, silent, answered, col, limit=8):
    """The answers, most common first: how many gave each, and who (cut
    short past `limit` hosts); then the hosts that answered with nothing,
    which is not an answer (blank is not measured)."""
    if not answered:
        return []
    if not groups:
        head = "%s answered, and printed nothing" % plural(answered, "host")
    else:
        head = "%s from %s%s" % (
            plural(len(groups), "different answer") if len(groups) > 1
            else "one answer", plural(answered, "host"),
            (" (column %s)" % col) if col else "")
    lines = ["", "  ANSWERS  " + head]
    w = len(str(max([n for _, n, _ in groups] + [len(silent)])))
    for v, n, labels in groups:
        vl = v.split("\n")
        lines.append("    %*d  %s%s" % (
            w, n, render.clip(vl[0], 70),
            ("  (+%s)" % plural(len(vl) - 1, "line")) if len(vl) > 1
            else ""))
        lines.append("    %*s  %s" % (w, "", label_list(labels,
                                                         limit=limit)))
    if silent:
        lines.append("    %*d  (printed nothing)" % (w, len(silent)))
        lines.append("    %*s  %s" % (w, "", label_list(silent,
                                                         limit=limit)))
    return lines


def ask_next_steps(col, bad, groups):
    """What qd ask ran, as the plain commands, and where to go next."""
    tips = []
    if col is not None:
        cut = any(len(lb) > 8 for _, _, lb in groups)
        tips.append(("%s freq latest %s%s" % (PROG, col,
                                             " --all-labels" if cut else ""),
                     "the count above, as qd freq gives it" +
                     (", every host named" if cut else "")))
    if bad:
        tips.append(("%s show latest --where status!=ok" % PROG,
                     "the %s that did not answer, with why"
                     % plural(len(bad), "host")))
        tips.append(("%s run --rerun latest -- ..." % PROG,
                     "the same again on only those %s"
                     % plural(len(bad), "host")))
    tips.append(("%s show latest" % PROG, "every host's answer, as a table"))
    tips.append(("%s view latest" % PROG, "explore it full-screen"))
    return next_steps(tips)


def policy_of(args):
    """The allow-list and read-only policy, read once per command."""
    pol = getattr(args, "_policy", None)
    if pol is None:
        pol = policymod.from_args(args)
        args._policy = pol
    return pol


def check_limit(args, hs):
    if args.limit is not None and len(hs) > args.limit and not args.yes:
        die("refusing to run on %d hosts: --limit is %d (add --yes)"
            % (len(hs), args.limit))


def remote_script(args, script, words):
    """A pushed script as the command runs it: from the directory it was
    pushed to (the run's own, in `--remote-dir`), where a command with
    pushed files runs."""
    return " ".join(
        [shlex.quote("./" + os.path.basename(script))] +
        [shlex.quote(a) for a in words])


class Job(object):
    """One fan-out, done and filed: what `qd run`, a probe, a campaign's
    part and a design point each are."""

    def __init__(self, results, interrupted, entry, table, stopped=None):
        self.results = results
        self.interrupted = interrupted
        self.entry = entry
        self.table = table
        # why --max-fail stopped the fan-out, or None (QD-027)
        self.stopped = stopped
        self.passes = max(r.pass_no for r in results)
        self.last = [r for r in results if r.pass_no == self.passes]
        self.rc = 0 if all(r.outcome == fleet.OK for r in self.last) \
            and not stopped else 1


def via_of(args):
    via = getattr(args, "via", None) or "ssh"
    if via not in launch.VIAS:
        die("--via %s (QD_VIA): not a launcher qd knows; one of %s"
            % (via, ", ".join(launch.VIAS)))
    return via


def new_runner(args, hs=None):
    via = via_of(args)
    if via == "srun" and args.user:
        warn("--user (QD_SSH_USER) is not used with --via srun: srun runs "
             "as you")
    elif via == "local" and args.user:
        warn("--user (QD_SSH_USER) is not used with --via local: the "
             "command runs here, as you")
    ssh_config, reuse = ssh_config_of(args), None
    if via == "ssh":
        reuse = reuse_of(args)
    elif ssh_config or getattr(args, "reuse", False):
        # pdsh and clush start their own ssh, and srun and local none
        warn("--ssh-config and --reuse are ssh's: --via %s does not use "
             "them" % via)
        ssh_config = None
    runner = launch.make(via, ssh=args.ssh, scp=args.scp,
                         user=None if via in ("srun", "local")
                         else args.user,
                         timeout=args.timeout, max_output=args.max_output,
                         remote_dir=args.remote_dir, sudo=args.sudo,
                         ssh_config=ssh_config, reuse=reuse,
                         keep_preamble=keep_preamble_of(args))
    problem = runner.check_hosts(hs or [])
    if problem:
        die(problem)
    return runner


def keep_preamble_of(args):
    """--keep-preamble (QD_KEEP_PREAMBLE=1): what each host's login shell
    prints before the command stays in its answer, as before 0.23.0."""
    return bool(getattr(args, "keep_preamble", False) or
                policymod._truthy(env("KEEP_PREAMBLE")))


def ssh_config_of(args):
    """--ssh-config (QD_SSH_CONFIG) as a path ssh reads from any directory,
    or None."""
    cfg = getattr(args, "ssh_config", None)
    if not cfg:
        return None
    return os.path.abspath(os.path.expanduser(cfg))


def reuse_of(args):
    """--reuse (QD_SSH_REUSE=1): one fleet.Reuse for the whole command, so
    a campaign's parts and a probe's runs share each host's connection.
    main() closes it when the command ends.  -> a Reuse, or None."""
    if not (getattr(args, "reuse", False) or
            policymod._truthy(env("SSH_REUSE"))):
        return None
    r = getattr(args, "_reuse", None)
    if r is None:
        # a master idles this long for the next call; a pass every S
        # seconds keeps it to the next pass
        every = getattr(args, "every", None) or 0
        persist = max(fleet.CONTROL_PERSIST, int(every + 0.999) + 30)
        r = args._reuse = fleet.Reuse(persist)
        r.close_on_signals()
    return r


def check_ssh_config(path):
    if path and not os.path.isfile(path):
        die("cannot read --ssh-config %s: no such file (QD_SSH_CONFIG) -- "
            "no host was contacted" % path)
    if path and not os.access(path, os.R_OK):
        die("cannot read --ssh-config %s: permission denied "
            "(QD_SSH_CONFIG) -- no host was contacted" % path)


def check_ssh_setup(runner):
    """--ssh-config is there to read, and --reuse has its directory: both
    refused before any host is contacted, --dry-run's lines included."""
    check_ssh_config(runner.ssh_config)
    if runner.reuse is not None:
        try:
            runner.reuse.directory()
        except OSError as exc:
            die("--reuse: %s -- no host was contacted" % exc)


def check_transport(runner, pushing, stdin=False):
    for tool in runner.needs(pushing, stdin):
        if not shutil.which(tool):
            die("cannot run %s: not found (%s) -- no host was contacted" % (
                tool, "--ssh/--scp, QD_SSH/QD_SCP" if runner.via == "ssh"
                else "--via %s" % runner.via))
    check_ssh_setup(runner)


def dry_run_lines(runner, hs, command, push=(), stdin=None, jobs=1,
                  one_by_one=False):
    if runner.batched and not one_by_one:
        # one call for every host, as it would run
        feed = ("%s/%s" % (runner.work_dir, launch.STDIN_NAME)) if stdin \
            else None
        out(" ".join(shlex.quote(a) for a in runner.fan_argv(
            hs, runner.command_for(command, bool(push), marked=False),
            runner.timeout, min(jobs, max(1, len(hs))), feed,
            marked=False)))
        return
    for h in hs:
        out(" ".join(shlex.quote(a) for a in runner.argv(
            h, runner.command_for(command, bool(push), marked=False))) +
            (" < %s" % shlex.quote(stdin) if stdin else ""))


def add_answers(b, rid, label, results, passes, context=()):
    """A run's answers into a batch, one input each.  -> how many."""
    ds = filing.dataset_name(label)
    # a host attribute by the name of something the run set (a design's
    # factor: mtu=9000 on the host, mtu=1500 the point) would overwrite it
    # in the rows -- provost keeps the last -- so it is carried as attr_
    set_here = set(k for k, _ in context)
    n = 0
    for r in tries(results):
        if r.stdout.strip():
            pairs = [("run", rid), ("host", r.host.name)] + (
                [("pass", str(r.pass_no))] if passes > 1 else []) + (
                [("attempt", str(r.attempt))] if r.attempt > 1 else []) + \
                list(context) + [(("attr_" + k) if k in set_here else k, v)
                                 for k, v in r.host.attrs]
            b.add(ds, filing.prologue(pairs) + filing.body(r.stdout))
            n += 1
    return n


def tries(results):
    """Every try at every host, in order: --retries (QD-027) keeps each
    one, so a flaky host is seen and not hidden by its last success."""
    out = []
    for r in results:
        out.extend(r.attempts())
    return out


def add_own_tables(b, rid, label, command, created, took, hs, results,
                   interrupted, passes, every, ncap, extra=None,
                   stopped=None):
    """A run's qd.hosts rows and qd.runs row into a batch, after every
    answer in it."""
    last = [r for r in results if r.pass_no == passes]
    b.add_own(storemod.HOSTS, filing.own_tsv(
        storemod.HOST_COLUMNS, [host_row(rid, r) for r in tries(results)]))
    counts = outcome_counts(last)
    fields = dict(extra or {})
    notes = [n for n in (interrupted_note(last, passes) if interrupted
        else None,
        ("stopped: %s" % stopped) if stopped else None,
        retried_note(results),
        left_running_note(results),
        fields.pop("policy", None), fields.pop("notes", None)) if n]
    b.add_own(storemod.RUNS, filing.own_tsv(storemod.RUN_COLUMNS, [run_row(
        rid, fields.pop("kind", "run"), label, command, created,
        duration_s=took, hosts=len(hs), ok=counts.get(fleet.OK, 0),
        failed=counts.get(fleet.FAILED, 0),
        timeout=counts.get(fleet.TIMEOUT, 0),
        unreachable=counts.get(fleet.UNREACHABLE, 0),
        push_failed=counts.get(fleet.PUSH_FAILED, 0),
        not_run=counts.get(fleet.NOT_RUN, 0), passes=passes,
        every=every, captures=ncap,
        notes="; ".join(notes) or None, **fields)]))


def interrupted_note(last, passes):
    """What Ctrl-C left: the pass it came in, or the passes before it."""
    skipped = sum(1 for r in last if r.outcome == fleet.NOT_RUN)
    if skipped:
        return ("interrupted (Ctrl-C)%s: kept the hosts that had answered; "
                "%s not-run" % (" in pass %d" % passes if passes > 1 else "",
                                plural(skipped, "host")))
    return "interrupted (Ctrl-C) after %s" % plural(passes, "pass", "passes")


def retried_note(results):
    """The hosts --retries tried more than once, or None."""
    again = [r for r in results if r.attempt > 1]
    if not again:
        return None
    names = []
    for r in again:
        if r.host.name not in names:
            names.append(r.host.name)
    shown = ", ".join(names[:8]) + (
        " and %d more" % (len(names) - 8) if len(names) > 8 else "")
    return "tried again (--retries) on %s: %s; every try is a row" % (
        plural(len(names), "host"), shown)


def left_running_note(results):
    """The hosts where qd gave up on the command and could not stop it
    there (QD-026), as a run's note and its summary say them; or None."""
    names = []
    for r in results:
        if r.left_running and r.host.name not in names:
            names.append(r.host.name)
    if not names:
        return None
    shown = ", ".join(names[:8]) + (
        " and %d more" % (len(names) - 8) if len(names) > 8 else "")
    return "may still be running on %s, where qd could not stop it: %s" % (
        plural(len(names), "host"), shown)


def say_preamble(results, rids=()):
    """Once a run: the hosts whose login shell printed before the command
    (QD-038), cut from their answers, and where that text is kept.
    Nothing when none did."""
    names = []
    for r in tries(results):
        if r.preamble and r.host.name not in names:
            names.append(r.host.name)
    if not names:
        return
    shown = ", ".join(names[:8]) + (
        " and %d more" % (len(names) - 8) if len(names) > 8 else "")
    where = ("kept in the preamble column (%s)" % ", ".join(
        "%s show %s:hosts" % (PROG, rid) for rid in rids)) if rids \
        else "not kept (--no-store)"
    warn("the login shell printed before the command on %s (%s): cut from "
         "the answers, %s; --keep-preamble leaves it in" % (
             plural(len(names), "host"), shown, where))


def say_filing(ncap):
    if ncap > 8 and sys.stderr.isatty():
        sys.stderr.write("%s: filing %s through provost ...\n"
                         % (PROG, plural(ncap, "answer")))


def failing_of(args):
    """(stop, retry) from --max-fail, --max-fail-on, --retries,
    --retry-delay and --retry-failed (QD-027): a fleet.MaxFail or None,
    and with_retries' (retries, delay, failed).  Read once per command;
    a bad value is refused before any host is contacted."""
    got = getattr(args, "_failing", None)
    if got is not None:
        return got[0], got[1]
    try:
        stop = fleet.MaxFail.parse(getattr(args, "max_fail", None),
                                   getattr(args, "max_fail_on", None)
                                   or "any")
    except ValueError as exc:
        die("%s (QD_MAX_FAIL, QD_MAX_FAIL_ON)" % exc)
    retries = getattr(args, "retries", None) or 0
    delay = getattr(args, "retry_delay", None) or 0.0
    failed = bool(getattr(args, "retry_failed", False))
    if failed and not retries:
        die("--retry-failed says which hosts --retries tries again: give "
            "--retries N too")
    args._failing = (stop, (retries, delay, failed))
    return args._failing


def failing_plan(args, stop, retry):
    """--dry-run's word on what the fan-out would do when hosts fail."""
    lines = []
    if stop is not None:
        lines.append("plan: " + stop.plan())
    retries, delay, failed = retry
    if retries:
        lines.append(
            "plan: --retries %d: a host that %s is tried again, up to %s, "
            "%s apart; every try is a row" % (
                retries, "did not answer ok" if failed
                else "was unreachable or timed out",
                plural(retries, "more time", "more times"),
                ("%gs" % delay) if delay else "no time"))
    if lines and getattr(args, "via", "ssh") in ("pdsh", "clush"):
        lines.append("plan: host by host, not one %s call, so qd can stop "
                     "or try again between hosts" % args.via)
    if getattr(args, "_rerun_of", None):
        lines.append("plan: --rerun: the hosts that were not ok in %s"
                     % ", ".join(args._rerun_of))
    return lines


def fleet_run(args, hs, command, label, push=(), context=(), extra=None,
              store=True, stdin=None, runner=None, at=None, per_drive=False,
              together=None):
    """Run `command` on every host, as args says (ssh, jobs, timeout,
    passes), and file what came back as one run named `label`.

    per_drive (qd doe run on hosts naming drives=, QD-073): hs are drive
    targets (drives.targets), each running the command with {drive} as
    its own file.  together: {host name: [its targets]}, hs being the
    hosts -- each host one task whose drives start at once, so --jobs,
    --rate and --max-fail count hosts -- and the run filed with a row per
    drive.

    context: (key, value) pairs every answer's prologue carries besides
    run and host -- a campaign's part, a design point's factors -- so they
    are columns of provost's rows too.  extra: fields of the qd.runs row
    (group, part, factors).  stdin: a local file fed to the command on
    every host.  Returns a Job, or None for --dry-run.

    runner and at are qd demo's (quarterdeck/demo.py), and no flag or
    variable reaches them: a launcher that answers from the demo's own
    files instead of --via's, and the time the run is filed as having
    started (seconds since the epoch), its id, created and finished read
    from that and from its hosts' answers rather than from the clock."""
    if args.count < 0 or (args.count == 0 and not args.every):
        die("--count wants 1 or more (0, meaning until Ctrl-C, needs "
            "--every)")
    if args.every is not None and args.every <= 0:
        die("--every wants a number of seconds above 0")
    gate = gate_of(args)        # a bad --rate is refused before any host
    pol = policy_of(args)
    shown = [drivesmod.fill(command, t) for t in drive_targets(hs, together)]\
        if per_drive else [command]
    for c in sorted(set(shown)):
        policymod.check(pol, c, getattr(args, "verb_name", "run"),
                        len(hs), bool(push), args.sudo,
                        (extra or {}).get("tool") == "probe")
    if pol.active:
        extra = dict(extra or {})
        extra["policy"] = pol.notes()
    stop, retry = failing_of(args)
    if getattr(args, "_rerun_of", None):
        extra = dict(extra or {})
        extra["rerun_of"] = ",".join(args._rerun_of)
    if runner is None:
        runner = new_runner(args, hs)
    if args.dry_run:
        check_ssh_setup(runner)
        for ln in failing_plan(args, stop, retry):
            warn(ln)
        if per_drive:
            for t in drive_targets(hs, together):
                dry_run_lines(runner, [t], drivesmod.fill(command, t), push,
                              stdin, 1, one_by_one=True)
            return None
        dry_run_lines(runner, hs, command, push, stdin, args.jobs,
                      one_by_one=stop is not None or bool(retry[0]))
        return None
    if per_drive:
        runner = drivesmod.PerDrive(runner, together)
    check_transport(runner, bool(push), bool(stdin))
    context = list(context) + runner.context()
    st = prov = None
    if store and not args.no_store:
        # before the fleet, not after: answers with nowhere to go are lost
        st = store_of(args)
        prov = filing.Provost(st)
        prov.require("keep the answers")
    count = args.count if args.count else 10 ** 9
    if st is not None:
        extra = dict(whoran.fan_out(runner, hs, args.jobs), **(extra or {}))
    t0 = time.time() if at is None else at
    created = now_iso(t0)
    many = None
    if runner.batched:
        def many(hosts, k, label):
            return runner.run_many(hosts, command, list(push) or None,
                                   not args.keep_remote, k, stdin,
                                   args.jobs, label)
    stop, retry = failing_of(args)
    if many is not None and (stop is not None or retry[0]):
        many = None          # --max-fail and --retries go host by host
    results, interrupted = fleet.run_passes(
        hs, fleet.with_retries(
            lambda h, k: runner.run_one(h, command, list(push) or None,
                                        not args.keep_remote, k, stdin),
            *retry),
        args.jobs, count, args.every or 0, gate=gate, many=many, stop=stop)
    if interrupted:
        launch.stop_local()
    if not results:
        die("interrupted before any pass started; nothing was kept", 130)
    if together:
        # a host's drives ran as one task: a row each, as they answered
        results = drivesmod.flatten(results, together)
        hs = drive_targets(hs, together)
    stopped = stop.why if stop is not None else None
    if push and args.keep_remote:
        warn("the pushed files are left on each host in %s"
             % runner.work_dir)
    if at is None:
        took = round(time.time() - t0, 2)
    else:
        # as long as its slowest host took, and finished then
        took = round(max([r.started + r.duration for r in tries(results)
                          if r.started is not None] or [at]) - at, 2)
        extra = dict(extra or {}, finished=now_iso(at + took))
    passes = max(r.pass_no for r in results)
    if st is None:
        say_preamble(results)
        return Job(results, interrupted, None, unfiled_table(results, passes),
                   stopped)
    # a part of a campaign or a design point carries its part in its id:
    # two workers on one campaign finish parts in the same second
    part = (extra or {}).get("part")
    rid = new_run_id(st, ("%s-%s" % (label, part)) if part else label, at)
    b = filing.Batch()
    ncap = add_answers(b, rid, label, results, passes, context)
    add_own_tables(b, rid, label, command, created, took, hs, results,
                   interrupted, passes, args.every, ncap, extra, stopped)
    say_preamble(results, [rid])
    say_filing(ncap)
    notes = file_batch(prov, b, "answers")
    entry = filed(st, rid, notes, b)
    return Job(results, interrupted, entry, entry.load("data"), stopped)


def drive_targets(hs, together):
    """The drive targets of a per-drive fan-out: hs themselves, or the
    targets of each host when its drives run together."""
    if not together:
        return list(hs)
    return [t for h in hs for t in together.get(h.name, [h])]


def fleet_runs_together(args, hs, specs, extra=None):
    """Several commands on every host at once, each filed as a run of its
    own -- `qd probe facts inventory`.  Every (command, host) pair goes
    through one pool of --jobs, and every run is filed in one provost call
    and one commit.  One after another, each paid its own round of ssh,
    its own wait on a dead host (8 s apiece), and its own provost call.

    specs: [(label, command, stdin)].  One pass.  -> [Job]"""
    pol = policy_of(args)
    for _, command, _ in specs:
        policymod.check(pol, command, "probe", len(hs), False, args.sudo,
                        (extra or {}).get("tool") == "probe")
    if pol.active:
        extra = dict(extra or {})
        extra["policy"] = pol.notes()
    stop, retry = failing_of(args)
    if getattr(args, "_rerun_of", None):
        extra = dict(extra or {})
        extra["rerun_of"] = ",".join(args._rerun_of)
    runners = [new_runner(args, hs) for _ in specs]
    check_transport(runners[0], False, any(s for _, _, s in specs))
    ctx = runners[0].context()
    st = store_of(args)
    prov = filing.Provost(st)
    prov.require("keep the answers")
    tasks = [(i, h) for i in range(len(specs)) for h in hs]
    extra = dict(whoran.fan_out(runners[0], hs, args.jobs), **(extra or {}))
    t0 = time.time()
    created = now_iso()

    def one(task, k):
        i, h = task
        _, command, stdin = specs[i]
        return runners[i].run_one(h, command, None, True, k, stdin)

    def skip(task, k, why):
        return fleet.not_run(task[1], k, why)

    gate = gate_of(args)
    interrupted = False
    if runners[0].batched and not (gate is not None and gate.active()) \
            and stop is None and not retry[0]:
        each = run_together(args, hs, specs, runners)
    else:
        results, interrupted = fleet.run_passes(
            tasks, fleet.with_retries(one, *retry), args.jobs, gate=gate,
            stop=stop, skip=skip)
        if interrupted:
            launch.stop_local()
        if not results:
            die("interrupted before any host answered; nothing was kept",
                130)
        each = [[] for _ in specs]
        for (i, _), r in zip(tasks, results):
            each[i].append(r)
    stopped = stop.why if stop is not None else None
    b = filing.Batch()
    rids, ncaps = [], []
    for (label, _, _), rs in zip(specs, each):
        rids.append(new_run_id(st, label))
        ncaps.append(add_answers(b, rids[-1], label, rs, 1, ctx))
    for (label, command, _), rs, rid, ncap in zip(specs, each, rids, ncaps):
        # a run took as long as its slowest host
        took = round(max([r.started + r.duration for r in rs
                          if r.started is not None] or [t0]) - t0, 2)
        add_own_tables(b, rid, label, command, created, took, hs, rs,
                       interrupted, 1, None, ncap, extra, stopped)
    say_preamble([r for rs in each for r in rs],
                 [rid for rid, rs in zip(rids, each)
                  if any(r.preamble for r in tries(rs))])
    say_filing(sum(ncaps))
    notes = file_batch(prov, b, "answers")
    entries = [filed(st, rid, notes, b, cleanup=False) for rid in rids]
    b.cleanup()
    return [Job(rs, interrupted, e, e.load("data"), stopped)
            for rs, e in zip(each, entries)]


def run_together(args, hs, specs, runners):
    """Several commands through pdsh or clush: one call each, side by
    side, --jobs shared between them.  -> [[Result]] per spec"""
    from concurrent.futures import ThreadPoolExecutor
    per = max(1, args.jobs // len(specs))

    def one(i):
        _, command, stdin = specs[i]
        return runners[i].run_many(hs, command, None, True, 1, stdin, per)

    try:
        with ThreadPoolExecutor(max_workers=len(specs)) as ex:
            return list(ex.map(one, range(len(specs))))
    except KeyboardInterrupt:
        die("interrupted before any host answered; nothing was kept", 130)


def unfiled_table(results, passes):
    """--no-store: what came back, with nothing parsed and nothing kept."""
    every = tries(results)
    many = any(r.attempt > 1 for r in every)
    cols = ["host"] + (["pass"] if passes > 1 else []) + (
        ["attempt"] if many else []) + [
        "status", "rc", "duration_s", "error", "stdout"]
    rows = []
    for r in every:
        rows.append([r.host.name] + ([str(r.pass_no)] if passes > 1
                                     else []) +
                    ([str(r.attempt)] if many else []) +
                    [r.outcome, "" if r.rc is None else str(r.rc),
                     "" if r.duration is None else "%.2f" % r.duration,
                     r.error(),
                     r.stdout.rstrip("\n")])
    return tablemod.Table(cols, rows, "data")


def data_columns(t):
    """What the hosts said, as provost read it: the columns after qd's own
    (host ... status, rc, duration_s, error, capture, and dataset)."""
    if "capture" in t.columns:
        rest = t.columns[t.columns.index("capture") + 1:]
    elif "stdout" in t.columns:
        rest = ["stdout"]
    else:
        rest = []
    return [c for c in rest if c != "dataset"]


def run_head_lines(command, hs, job, title=None):
    """A run's summary line, and where it was stored: what `qd run -q`
    prints, and what `qd ask` starts with."""
    t, entry = job.table, job.entry
    passes, interrupted, last = job.passes, job.interrupted, job.last
    counts = outcome_counts(last)
    parts = ["%d ok" % counts.get(fleet.OK, 0)] + [
        "%d %s" % (counts[k], k) for k in (fleet.FAILED, fleet.TIMEOUT,
                                           fleet.UNREACHABLE,
                                           fleet.PUSH_FAILED,
                                           fleet.NOT_RUN)
        if counts.get(k)]
    dcols = data_columns(t)
    if entry is None:
        shape = "not kept (--no-store)"
    else:
        names = entry.tables[0].get("datasets") or []
        shape = "provost: %s" % (", ".join(names) or "nothing to file")
        if dcols:
            shape += ": " + ", ".join(dcols[:6]) + (" ..." if len(dcols) > 6
                                                     else "")
    lines = ["%s -- %s: %s, %s%s   [%s]" % (
        title or (PROG + " run"),
        command if len(command) < 60 else command[:57] + "...",
        plural(len(hs), "host"), ", ".join(parts),
        (", %d passes" % passes) if passes > 1 else "", shape)]
    if job.stopped:
        lines.append("  STOPPED  %s; no new host was started, and the %s "
                     "not started are not-run rows (qd run --rerun %s)" % (
                         job.stopped, plural(counts.get(fleet.NOT_RUN, 0),
                                             "host"),
                         entry.id if entry is not None else "RUN"))
    if interrupted:
        lines.append("  %s" % interrupted_note(last, passes))
    stray = left_running_note(job.results)
    if stray:
        lines.append("  NOT STOPPED  the command %s" % stray)
    if entry is not None:
        caps = sorted(entry.captures(), key=storemod.cnum)
        lines.append("  stored   %s in %s  (%s%s)" % (
            entry.id, entry.store.shown(), plural(len(t.rows), "row"),
            (", %d captures %s..%s" % (len(caps), caps[0], caps[-1]))
            if len(caps) > 1 else (", capture %s" % caps[0]) if caps
            else ""))
        for n in entry.meta.get("notes", []):
            lines.append("  note     %s" % n)
    return lines


def did_not_answer_lines(bad):
    """DID NOT ANSWER: each host that was not ok, its status and why; the
    hosts never started, by name.  [] when every host answered."""
    lines = []
    tried = [r for r in bad if r.outcome != fleet.NOT_RUN]
    if bad:
        lines.append("")
        lines.append("  DID NOT ANSWER")
    if tried:
        w = max(len(r.host.name) for r in tried)
        for r in tried:
            what = r.outcome if r.outcome != fleet.FAILED else \
                "failed (exit %d)" % r.rc
            if r.attempt > 1:
                what += " (try %d)" % r.attempt
            lines.append("    %-*s  %-16s %s" % (w, r.host.name, what,
                                                 r.error()))
    skipped = [r.host.name for r in bad if r.outcome == fleet.NOT_RUN]
    if skipped:
        lines.append("    not-run: %s%s" % (", ".join(skipped[:12]), (
            " and %d more" % (len(skipped) - 12)) if len(skipped) > 12
            else ""))
    return lines


def report_run(args, command, hs, job, title=None, probe=None):
    """What a run found, and WHAT TO DO NEXT.  probe: the probe's name,
    when `qd probe` ran it."""
    t, entry = job.table, job.entry
    passes, last = job.passes, job.last
    dcols = data_columns(t)
    lines = run_head_lines(command, hs, job, title)
    if args.quiet:
        sys.stdout.write(render.page(lines))
        return
    bad = [r for r in last if r.outcome != fleet.OK]
    lines.extend(did_not_answer_lines(bad))
    ok_rows = [row for row in t.rows if row[t.index("status")] == fleet.OK]
    if args.preview and ok_rows:
        show = ["host"] + (["pass"] if passes > 1 else []) + (
            ["dataset"] if "dataset" in t.columns else []) + dcols[:8]
        sub = t.derive(rows=ok_rows[:args.preview], columns=show)
        lines.append("")
        lines.extend(render.render_table(sub, max_cell=48,
                                         width=width_of(args), indent="  "))
        if len(ok_rows) > args.preview:
            lines.append("  ... %d more row(s): %s show %s" % (
                len(ok_rows) - args.preview, PROG,
                entry.id if entry else "..."))
    lines.extend(run_next_steps(t, dcols, entry, bad, passes,
                                survey_tip(args, probe, entry, passes)))
    sys.stdout.write(render.page(lines))


def survey_tip(args, probe, entry, passes):
    """After `qd probe facts`: the same hosts, as `qd survey` would ask
    them next time -- facts and inventory, and one screen of who stands
    out (QD-065).  None for any other run, or one survey would refuse."""
    if probe != "facts" or entry is None or passes != 1 or args.every:
        return None
    argv = list(getattr(args, "_argv", None) or [])
    if "probe" not in argv:
        return None
    i = argv.index("probe")
    rest = argv[i + 1:]
    for n in args.names:
        if n in rest:
            rest.remove(n)
    argv = argv[:i] + ["survey"] + rest
    parser, _ = build_parser()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(argv)
    except SystemExit:
        return None
    return ("%s %s" % (PROG, " ".join(shlex.quote(a) for a in argv)),
            "next time: facts and inventory, and who stands out")


def run_next_steps(t, dcols, entry, bad, passes, survey=None):
    """WHAT TO DO NEXT after a run.  The beginner commands come in where
    they save steps (QD-065): qd odd for a run of several columns, in
    place of one column's qd outliers; qd again for a run that answered
    everywhere and has no earlier one to diff against; and survey, a
    `qd survey` after `qd probe facts`."""
    ref = "latest" if entry else "<run>"
    tips = []
    if bad:
        tips.append(("%s show %s --where status!=ok" % (PROG, ref),
                     "the %s that did not answer, with why"
                     % plural(len(bad), "host")))
        if entry is not None:
            tips.append(("%s run --rerun %s -- ..." % (PROG, ref),
                         "the same again on only those %s"
                         % plural(len(bad), "host")))
        tips.append(("reachable hosts.txt -i",
                     "binnacle: comment dead entries out of the list"))
    ok = t.derive(rows=query.where(t, ["status=ok"]))
    filled = [c for c in dcols if ok.has(c) and ok.kind(c) != "empty"]
    if ok.rows and len(filled) == 1 and ok.kind(filled[0]) != "num":
        distinct = len(set(ok.values(filled[0])))
        if distinct > 1:
            tips.append(("%s freq %s %s" % (PROG, ref, filled[0]),
                         "%d different answers: who said which" % distinct))
        else:
            tips.append(("", "every host that answered said the same thing"))
    nums = [c for c in filled if ok.kind(c) == "num" and c != "n"]
    many = bool(ok.rows) and len(filled) > 1
    if many:
        tips.append(("%s odd %s" % (PROG, ref),
                     "who is unlike the rest, in any of the %d columns"
                     % len(filled)))
    if nums:
        c = nums[0]
        if passes > 1:
            tips.append(("%s trend %s %s" % (PROG, ref, c),
                         "%s over the passes, host by host" % c))
        if not many:
            tips.append(("%s outliers %s %s" % (PROG, ref, c),
                         "who is far from the fleet's median"))
        attrs = [a for a in ("rack", "row", "room", "role") if t.has(a)]
        tips.append(("%s stats %s %s%s" % (PROG, ref, c,
                                          " --by " + attrs[0] if attrs
                                          else ""),
                     "centre and spread" + (" per " + attrs[0]
                                            if attrs else "")))
    if "dataset" in t.columns and "unsorted" in set(t.values("dataset")):
        tips.append(("provost triage",
                     "answers provost could not read as a table, and why"))
    if entry is not None:
        prev = entry.store.previous_like(entry)
        if prev is not None:
            tips.append(("%s diff %s" % (PROG, ref),
                         "against the last time this ran (%s)" % prev.id))
        elif not bad and isinstance(entry, storemod.Run):
            from . import again
            if again.why_not(sys.modules[__name__], entry) is None:
                tips.append(("%s again %s" % (PROG, ref),
                             "this again, as it ran; then what changed"))
        caps = entry.captures()
        n = storemod.first_row(entry.store.meta(caps[0])) if caps else None
        if n is not None:
            tips.append((entry.store.provost("source %d" % n),
                         "one host's answer exactly as it came back"))
    if survey:
        tips.append(survey)
    tips.append(("%s view %s" % (PROG, ref), "explore it full-screen"))
    return next_steps(tips)


def next_steps(tips):
    if not tips:
        return []
    lines = ["", "  WHAT TO DO NEXT"]
    w = max(len(c) for c, _ in tips if c) if any(c for c, _ in tips) else 0
    for c, why in tips:
        if c:
            lines.append("    * %-*s  %s" % (w, c, why))
        else:
            lines.append("    * %s" % why)
    return lines


# ---------------------------------------------------------------------------
# do: a tool from the toolchain, run here and filed
# ---------------------------------------------------------------------------

def written_mark(path):
    """What is at path now -- each file's name, size, mtime and inode --
    to tell afterwards whether a run wrote it; None when nothing is.  A
    comparison of two marks, never of a mark against the clock, so a
    file server's clock cannot make fresh output look old."""
    if not os.path.exists(path):
        return None
    if not os.path.isdir(path):
        s = os.stat(path)
        return ((path, s.st_size, s.st_mtime, s.st_ino),)
    marks = []
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(root, f)
            try:
                s = os.stat(p)
            except OSError:
                continue
            marks.append((p, s.st_size, s.st_mtime, s.st_ino))
    return tuple(marks)


def only_added(path, size, tables, log):
    """The rows a run added to a file it appends to: the file as it is,
    less the rows its first `size` bytes -- what it held before -- read to.
    A header and a !test block stay the file's own."""
    with open(path, "rb") as fh:
        was = fh.read(size).decode("utf-8-sig", "replace")
    try:
        old = tablemod.parse_text(was, tables[0].name if tables else "data",
                                  path) if was.strip() else []
    except QdError:
        old = []
    n = sum(len(t.rows) for t in old)
    out = []
    for t in tables:
        k = min(n, len(t.rows))
        n -= k
        if t.rows[k:]:
            t.rows = t.rows[k:]
            out.append(t)
    log.append("  - %s: appended to; only the rows this run added are "
               "filed" % path)
    return out


def run_teed(argv, tee=None):
    """Run argv with stdout shown live and kept; stderr and stdin stay the
    terminal's, so progress lines and prompts work as they always do.
    tee: where it is shown (stdout; a design's point shows it on stderr,
    so its own stdout is qd's lines; False, nowhere)."""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE)
    except OSError as exc:
        name = os.path.basename(argv[0])
        hint = tools.install_hint(name)
        die("cannot run %s: %s%s" % (argv[0], exc.strerror or exc,
                                     ("\n  " + hint) if hint else ""), 127)
    chunks = []
    try:
        while True:
            chunk = p.stdout.read1(65536) if hasattr(p.stdout, "read1") \
                else p.stdout.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if tee is False:
                continue
            to = tee or sys.stdout
            try:
                to.buffer.write(chunk)
                to.flush()
            except (AttributeError, ValueError):
                to.write(chunk.decode("utf-8", "replace"))
    except KeyboardInterrupt:
        p.wait()
    rc = p.wait()
    return rc, b"".join(chunks).decode("utf-8-sig", "replace")


def resolve_argv(cmd):
    """A bare tool name that is not on PATH but is installed as a module
    (or named by QD_<TOOL>) runs from there.  `python3 ./mx` and `./mx`
    already say where it is, and are run as they are."""
    name, rest = tools.tool_of(cmd)
    if len(cmd) - len(rest) == 1 and os.path.sep not in cmd[0] \
            and name in tools.TOOL_NAMES:
        import shutil
        if env(name.upper().replace("-", "_")) or not shutil.which(cmd[0]):
            found = tools.find_tool(name)
            if found:
                return found + cmd[1:]
    return cmd


def add_tables(b, rid, label, tables, context=()):
    """File each table qd read as a capture of its own: '#% run=RUN', a
    qd-table line with its name, notes and display metadata, then the
    table as plain TSV.  context: (key, value) pairs the prologue carries
    besides run -- a design point's design, point and factors (QD-084) --
    so they are columns of every row provost keeps.  Returns [(table
    name, dataset, rows, origin)]."""
    added, taken = [], set()
    for origin, t in tables:
        if not t.columns or not t.rows:
            continue
        base = tablemod.slug(t.name) or "data"
        name, k = base, 2
        while name in taken:
            name = "%s_%d" % (base, k)
            k += 1
        taken.add(name)
        ds = filing.dataset_name(label if name == tablemod.slug(label)
                                 else "%s.%s" % (label, name))
        info = {"name": name, "from": origin, "index": len(added)}
        if t.notes:
            info["notes"] = list(t.notes)
        if t.tests:
            info["tests"] = t.tests
        b.add(ds, filing.prologue([("run", rid)] + list(context),
                                  [storemod.table_line(info)])
              + filing.table_tsv(t))
        added.append((name, ds, len(t.rows), origin))
    return added


def cmd_do(args):
    cmd = strip_dashes(args.command)
    if not cmd:
        die("nothing to do: put the tool and its arguments after --, e.g.\n"
            "  %s do -- mx run --for 60" % PROG)
    policymod.check_do(policymod.from_args(args),
                       " ".join(shlex.quote(a) for a in cmd))
    cmd = resolve_argv(cmd)
    st = store_of(args)
    prov = filing.Provost(st)
    prov.require("keep what it leaves")
    name, _ = tools.tool_of(cmd)
    label = args.name or name or "do"
    cmdline = " ".join(shlex.quote(a) for a in strip_dashes(args.command))
    work = tempfile.mkdtemp(prefix="qd-do-")
    try:
        return _do(args, cmd, st, prov, name, label, cmdline, work)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


def _do(args, cmd, st, prov, name, label, cmdline, work):
    rc, entry, added, log, notes, took = do_once(
        cmd, st, prov, name, label, cmdline, work,
        imports=args.import_ or [], no_import=args.no_import)
    lines = ["", "%s do -- %s exited %d after %ss" % (PROG, name or cmd[0],
                                                     rc, took),
             "  stored   %s in %s" % (entry.id, st.shown())] + log + [
        "  note     %s" % n for n in notes]
    tips = []
    if added:
        tips.append(("%s view latest" % PROG, "explore what it left"))
        tips.append(("%s log latest" % PROG, "what was run and kept"))
        if len(added) > 1:
            tips.append(("%s stats latest:%s" % (PROG, added[0][0]),
                         "one table of several"))
    else:
        tips.append(("%s do --import PATH -- ..." % PROG,
                     "nothing was recognised as data; name the file"))
    lines.extend(next_steps(tips))
    sys.stderr.write(render.page(lines))
    return rc


def do_once(cmd, st, prov, name, label, cmdline, work, imports=(),
            no_import=False, context=(), extra=None, tee=None, part=None):
    """Run one toolchain command here and file what it left as a run of
    its own: `qd do`, and each point of a design that runs a `qd do` tool
    (QD-084).  name: the tool; label: what the run and its datasets are
    called.  context: (key, value) pairs every filed row carries (the
    design, the point, its factors); extra: fields of the qd.runs row
    (group, part, factors); part: the point, which the run's id carries,
    as a fan-out's does.  tee: where the tool's stdout is shown
    (run_teed).  -> (rc, the run filed, [(table, dataset, rows, origin)],
    log lines, provost's notes, seconds it took)"""
    plan = tools.plan(cmd, work)
    if no_import:
        plan.imports, plan.after = [], []
    # what the tool's outputs were before it ran: one it did not write is
    # an earlier run's, and is not this one's to file (--import is the
    # user's word, and is read whatever it holds)
    before = dict((path, written_mark(path)) for path, _ in plan.imports)
    # what an appended-to file held before: those rows are earlier runs'
    held = dict((path, os.path.getsize(path)) for path in plan.appends
                if os.path.isfile(path))
    for path in imports or []:
        before.pop(path, None)
        if path not in [p for p, _ in plan.imports]:
            plan.imports.append((path, None))
    shown = " ".join(shlex.quote(a) for a in plan.argv)
    sys.stderr.write("%s do: %s\n" % (PROG, shown))
    for n in plan.notes:
        sys.stderr.write("%s do: %s\n" % (PROG, n))
    created = now_iso()
    t0 = time.time()
    rc, stdout = run_teed(plan.argv, tee)
    took = round(time.time() - t0, 2)
    log = []
    # the follow-ups read what the tool left (mx export reads reports/):
    # from an earlier run's, they would file its numbers as this one's
    stale = [p for p, mark in before.items()
             if mark is not None and written_mark(p) == mark]
    for argv, outpath, tname in plan.after:
        if stale:
            log.append("  - %s: not run; it reads %s, which this run did "
                       "not write" % (" ".join(shlex.quote(a) for a in argv),
                                      ", ".join(stale)))
            continue
        log.append("  + %s" % " ".join(shlex.quote(a) for a in argv))
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
            _, err = p.communicate()
        except OSError as exc:
            log.append("    could not run it: %s" % exc)
            continue
        if p.returncode != 0:
            first = err.decode("utf-8", "replace").strip().splitlines()
            log.append("    exit %d: %s" % (p.returncode,
                                            first[-1] if first else ""))
        if os.path.exists(outpath):
            plan.imports.append((outpath, tname))
    tables = []
    for path, tname in plan.imports:
        if not os.path.exists(path):
            log.append("  - %s: not there, nothing read" % path)
            continue
        if before.get(path) is not None and written_mark(path) == before[path]:
            log.append("  - %s: not written by this run (an earlier run's), "
                       "not filed; --import %s files it as it is"
                       % (path, shlex.quote(path)))
            continue
        try:
            got = importers.read_path(path)
            if held.get(path):
                got = only_added(path, held[path], got, log)
        except QdError as exc:
            log.append("  - %s: %s" % (path, exc))
            continue
        for t in got:
            if tname and len(got) == 1:
                t.name = tname
            origin = "qd" if os.path.abspath(path).startswith(work + os.sep) \
                else os.path.abspath(path)
            tables.append((origin, t))
    rid = new_run_id(st, ("%s-%s" % (label, part)) if part else label)
    b = filing.Batch()
    added = add_tables(b, rid, label, tables, context)
    fmt = tablemod.detect(stdout)
    if stdout.strip() and (fmt not in ("lines", "empty") or not added):
        # what it printed is provost's to read, as any captured output is
        ds = filing.dataset_name("%s.stdout" % label)
        b.add(ds, filing.prologue([("run", rid)] + list(context), [
            storemod.table_line({"name": "stdout", "from": "stdout",
                                 "index": len(added)})]) +
            filing.body(stdout))
        added.append(("stdout", ds, None, "stdout"))
    ver = tools.tool_version(plan.argv[:len(plan.argv) - len(
        tools.tool_of(plan.argv)[1])]) if name in tools.TOOL_NAMES else ""
    b.add_own(storemod.RUNS, filing.own_tsv(storemod.RUN_COLUMNS, [run_row(
        rid, "do", label, cmdline, created, duration_s=took, rc=rc,
        captures=len(b.inputs), tool=name, ran=shown, version=ver,
        **(extra or {}))]))
    notes = file_batch(prov, b, "tables")
    entry = filed(st, rid, notes, b)
    rows = dict((t["name"], t.get("rows", 0)) for t in entry.tables)
    for tname, ds, _, origin in added:
        log.append("  + %-16s %6d rows  %s  <- %s" % (
            tname, rows.get(tname, 0), ds, origin))
    return rc, entry, added, log, notes, took


# ---------------------------------------------------------------------------
# import / log
# ---------------------------------------------------------------------------

def cmd_import(args):
    st = store_of(args)
    prov = filing.Provost(st)
    prov.require("file it")
    label = args.name or os.path.basename(os.path.abspath(args.paths[0]))
    for p in args.paths:
        if not os.path.exists(p):
            die("no such file or directory: %s" % p)
    telemetry = args.telemetry or args.map or args.alias
    tables = []
    if telemetry:
        tables.append((" ".join(os.path.abspath(p) for p in args.paths),
                       telemetry_import(args)))
    else:
        for p in args.paths:
            for t in importers.read_path(p, args.as_):
                tables.append((os.path.abspath(p), t))
    created = now_iso()
    rid = new_run_id(st, label)
    b = filing.Batch()
    added = add_tables(b, rid, label, tables)
    if not added:
        b.cleanup()
        die("nothing to file: no table with rows in %s" % " ".join(args.paths))
    b.add_own(storemod.RUNS, filing.own_tsv(storemod.RUN_COLUMNS, [run_row(
        rid, "import", label, " ".join(args.paths), created,
        captures=len(b.inputs))]))
    notes = file_batch(prov, b, "tables")
    entry = filed(st, rid, notes, b)
    rows = dict((t["name"], t.get("rows", 0)) for t in entry.tables)
    lines = ["%s import -- %s in %s" % (PROG, entry.id, st.shown())]
    for (origin, t), (tname, ds, _, _) in zip(
            [x for x in tables if x[1].columns and x[1].rows], added):
        lines.append("  + %-18s %6d rows  %s  %s  <- %s" % (
            tname, rows.get(tname, 0), ds, "results" if t.is_results() else
            plural(len(t.columns), "column"), origin))
    for n in notes:
        lines.append("  note     %s" % n)
    if telemetry:
        for n in tables[0][1].notes:
            lines.append("  #        %s" % n)
        tips = [("%s join RUN %s" % (PROG, entry.id),
                 "each row of a run beside these samples, by host and time"),
                ("%s show %s --limit 20" % (PROG, entry.id),
                 "the samples as they were kept")]
    else:
        tips = [("%s view latest" % PROG, "explore it"),
                ("%s stats latest" % PROG, "describe it")]
    lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    return 0


def telemetry_import(args):
    """`qd import --telemetry`: every path's samples as one table, named
    telemetry -- time (UTC), host, metric, value -- whatever shape each
    export arrived in."""
    cmap = importers.read_map(args.map) if args.map else None
    aliases = importers.read_aliases(args.alias) if args.alias else None
    rows, notes = [], []
    for p in args.paths:
        if os.path.isdir(p):
            die("--telemetry reads exports, one file each, and %s is a "
                "directory" % p)
        t = importers.telemetry_table(p, cmap, aliases)
        rows.extend(t.rows)
        many = len(args.paths) > 1
        notes.extend(("%s: %s" % (os.path.basename(p), n)) if many else n
                     for n in t.notes)
    if not rows:
        die("no samples in %s: %s" % (" ".join(args.paths), "; ".join(
            notes[1:]) or "nothing to read"))
    return tablemod.Table(list(importers.TELEMETRY), rows, "telemetry",
                          " ".join(args.paths), notes=notes)


def cmd_log(args):
    if args.ref:
        st, ref = ref_store(args, args.ref)
        e = st.resolve(ref)
        sys.stdout.write(render.page(describe_entry(e)))
        return 0
    st = home_store(args)
    entries = st.entries()
    if not entries:
        datasets = st.dataset_names()
        out("no runs in the store %s yet%s" % (
            st.shown(), " (provost ls lists its datasets)"
            if datasets else ""))
        if not datasets:
            # an empty store: the two ways in (QD-065)
            sys.stdout.write(render.page(next_steps([
                ("%s setup" % PROG,
                 "your own fleet: a store, a host list, who answers"),
                ("%s demo" % PROG,
                 "a practice fleet to learn on, no machines needed")])))
        return 0
    shown = entries if args.all else entries[-args.n:]
    rows = []
    for e in shown:
        cmdline = e.meta.get("command") or ""
        rows.append([e.id, e.meta.get("kind", ""),
                     str(e.table_count()), e.summary(),
                     e.meta.get("operator", ""),
                     cmdline if len(cmdline) <= 50 else cmdline[:47] + "..."])
    lines = render.render_rows(["run", "kind", "tables", "size", "operator",
                                "command"], rows, numeric=[2], max_cell=64,
                               width=width_of(args))
    if len(shown) < len(entries):
        lines.append("(%d earlier; --all lists them)"
                     % (len(entries) - len(shown)))
    sys.stdout.write(render.page(lines))
    return 0


# ---------------------------------------------------------------------------
# coverage: which hosts each named test has run on (QD-053)
# ---------------------------------------------------------------------------

COVERAGE_COLUMNS = ["host", "name", "status", "counted", "owed", "run",
                    "when", "listed"]


def cmd_coverage(args):
    from . import coverage as cov
    from . import split as splitmod
    st = home_store(args)
    hs = collect(args, local=False)
    listed, seen = [], set()
    for h in hs:
        if h.name not in seen:
            seen.add(h.name)
            listed.append(h)
    runs = cov.fleet_runs(st)
    every = cov.names_newest_first(runs)
    left = 0
    if args.names:
        names = []
        for n in args.names:
            if n in names:
                continue
            if n not in every:
                if any(e.name == n for e in st.entries()):
                    die("%s has runs in %s, but none on the fleet: coverage "
                        "reads the host rows that qd run, qd probe on the "
                        "hosts, a campaign's parts and a design's points "
                        "file" % (n, st.shown()))
                warn("no run named %s in the store %s (qd log lists them): "
                     "every host is never" % (n, st.shown()))
            names.append(n)
    else:
        if not every:
            die("no runs on the fleet in the store %s yet -- qd run or qd "
                "probe files one (or point --store at another)" % st.shown())
        names = every if args.all else every[:cov.DEFAULT_NAMES]
        left = len(every) - len(names)
    since, since_shown = None, ""
    if args.since:
        since, since_shown = cov.parse_since(st, args.since, st.resolve)
    grid = cov.latest(st, runs, names, since)

    # counts, the owed and the hosts no list holds, name by name
    counts, owe = {}, {}
    for n in names:
        c = dict((k, 0) for k in cov.COUNTED)
        owe[n] = []
        for h in listed:
            cell = grid[n].get(h.name)
            c[cov.NEVER if cell is None else cell["counted"]] += 1
            if cov.owed(cell):
                owe[n].append(h)
        counts[n] = c
    stray = {}
    for n in names:
        for host, cell in grid[n].items():
            if host not in seen:
                stray.setdefault(host, []).append((n, cell))
    owing = sum(len(owe[n]) for n in names)

    paths = {}
    if args.owed:
        groups = splitmod.unique([(splitmod.group_name("", n), owe[n])
                                  for n in names])
        written = splitmod.write_lists(
            groups, args.owed, how="never, or not ok (qd coverage%s)" % (
                ", since " + since_shown if since_shown else ""))
        paths = dict(zip(names, written))

    fmt = args.format or "text"
    if fmt != "text":
        rows = []
        for h in listed:
            for n in names:
                cell = grid[n].get(h.name)
                if cell is None:
                    rows.append([h.name, n, cov.NEVER, cov.NEVER, "yes", "",
                                 "", "yes"])
                else:
                    rows.append([h.name, n, cell["status"], cell["counted"],
                                 "yes" if cov.owed(cell) else "no",
                                 cell["run"], cell["when"], "yes"])
        for host in sorted(stray):
            for n, cell in stray[host]:
                rows.append([host, n, cell["status"], cell["counted"], "",
                             cell["run"], cell["when"], "no"])
        t = tablemod.Table(list(COVERAGE_COLUMNS), rows, "coverage")
        emit(args, t, [])
        return 1 if owing else 0

    lines = ["%s coverage -- %s against %s, in %s%s" % (
        PROG, plural(len(listed), "host"), plural(len(names), "name"),
        st.shown(), ", since " + since_shown if since_shown else "")]
    w = max(len(n) for n in names)
    for n in names:
        c = counts[n]
        lines.append("  %-*s  %d ok, %d failed, %d unreachable, %d never%s"
                     % (w, n, c[cov.OK], c[cov.FAILED], c[cov.UNREACHABLE],
                        c[cov.NEVER], "   (%d owed)" % len(owe[n])
                        if owe[n] else "   (none owed)"))
    if left:
        lines.append("  (%s more, older: --all shows them, or name them)"
                     % plural(left, "name"))
    lines.append("")
    rows = []
    for h in listed:
        row = [h.name]
        for n in names:
            cell = grid[n].get(h.name)
            row.append(cov.NEVER if cell is None else
                       "%s %s" % (cell["status"], cell["run"]))
        rows.append(row)
    lines.extend(render.render_rows(["host"] + names, rows, max_cell=48,
                                    width=width_of(args), indent="  "))
    if stray:
        lines.append("")
        lines.append("  not in the host list, and not counted: %s" % "; ".join(
            "%s (%s)" % (host, ", ".join("%s %s" % (n, cell["status"])
                                         for n, cell in stray[host]))
            for host in sorted(stray)))
    tips = []
    if paths:
        for n in names:
            if owe[n]:
                probe = any(e.name == n and e.meta.get("tool") == "probe"
                            for e in runs)
                tips.append(("%s probe %s -s %s" % (PROG, n, paths[n])
                             if probe else "%s run -s %s --name %s -- ..."
                             % (PROG, paths[n], n), "the %s that owe %s" % (
                                 plural(len(owe[n]), "host"), n)))
    elif owing:
        tips.append(("%s coverage ... --owed DIR" % PROG,
                     "write each name's owed hosts as a host list"))
    lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    return 1 if owing else 0


# ---------------------------------------------------------------------------
# Reading a dataset
# ---------------------------------------------------------------------------

def load(args, ref=None):
    st, ref = ref_store(args, ref or getattr(args, "ref", None) or "latest")
    return load_ref(st, ref, getattr(args, "as_", None))


def cmd_show(args):
    t = load(args)
    s = subset(args, t)
    rows = s.rows if args.limit is None else s.rows[:args.limit]
    s2 = s.derive(rows=rows)
    if args.vertical:
        lines = []
        w = max([len(c) for c in s2.columns] or [0])
        for n, r in enumerate(s2.rows, 1):
            lines.append("-- row %d" % n)
            for c, v in zip(s2.columns, r):
                vl = v.split("\n")
                lines.append("%-*s  %s" % (w, c, vl[0]))
                for more in vl[1:]:
                    lines.append("%-*s  %s" % (w, "", more))
        emit(args, s2, lines)
        return 0
    lines = render.render_table(s2, max_cell=None if args.full else 40,
                                width=None if args.full else width_of(args))
    if render.isatty() and (args.format or "text") == "text":
        lines.append("(%s from %s)" % (scope(args, t, s2), source_name(t)))
    emit(args, s2, lines)
    return 0


def _one_column_report(t, s, col, args):
    name = s.colname(col)
    kind = s.kind(name)
    vals = s.values(name)
    filled = [v for v in vals if v.strip()]
    lines = ["%s stats -- %s in %s (%s)" % (PROG, name, source_name(t),
                                            scope(args, t, s)), ""]
    lines.append("  kind      %s" % kind)
    lines.append("  measured  %d   blank %d   distinct %d"
                 % (len(filled), len(vals) - len(filled), len(set(filled))))
    unit = tools.column_unit(t, s, name)
    if s.is_results() and name == "value" and s.rows:
        tests = sorted(set(s.values("test")))
        if len(tests) > 1:
            lines.append("  note      value mixes %d tests here (%s); "
                         "--where test=NAME reads one" % (
                             len(tests), ", ".join(tests[:4]) +
                             (" ..." if len(tests) > 4 else "")))
    if kind in ("num", "mixed"):
        sm = stats.summary(s.numbers(name))
        if kind == "mixed":
            lines.append("  numbers   %d of the %d measured; the words are "
                         "left out of the figures below" % (sm["n"],
                                                             len(filled)))
        if sm["n"]:
            lines.append("  mean      %s   stdev %s%s" % (
                num_or_blank(sm["mean"]), num_or_blank(sm["stdev"]),
                ("   cv %s%%" % stats.fmt_num(100 * sm["stdev"] /
                                              abs(sm["mean"])))
                if sm.get("stdev") and sm["mean"] else ""))
            figures = tuple(num_or_blank(sm[k]) for k in (
                "min", "p05", "p25", "median", "p75", "p95", "max"))
            lines.append("  min       %s   p05 %s   p25 %s   median %s   "
                         "p75 %s   p95 %s   max %s" % figures +
                         ("  (%s)" % unit if unit else ""))
            lines.append("  sum       %s" % num_or_blank(sm["sum"]))
            lines.append("")
            lines.extend(hist_lines(s.numbers(name), None, 30, args))
    top = stats.freq(s, name)
    # Value counts of a continuous number are every value once: noise.
    if kind != "num" or (top and top[0][1] > 1 and len(top) <= 20):
        lines.append("")
        lines.append("  most common")
        for v, n, _ in top[:8]:
            lines.append("    %6d  %5.1f%%  %s" % (
                n, 100.0 * n / max(1, len(vals)),
                render.clip(render.first_line(v) if v else "(blank)", 70)))
    return lines


def peers_of(args, st=None):
    """--peers NAME: the peer group's definition, from the store."""
    from . import peers as peersmod
    name = getattr(args, "peers", None)
    if not name:
        return None
    return peersmod.load(st or home_store(args), name)


def cmd_stats(args):
    t = load(args)
    s = subset(args, t)
    by = []
    for b in args.by or []:
        by.extend(x.strip() for x in b.split(",") if x.strip())
    aggs = [a.strip() for a in args.agg.split(",")] if args.agg else None
    pg = peers_of(args)
    none = 0
    if pg is not None:
        # the peer group as a column of its own, grouped by first
        s, pcol, none = pg.tagged(s)
        by = [pcol] + by
    if by:
        g = stats.group_by(s, by, args.columns or None, aggs)
        lines = ["%s stats -- %s by %s (%s): %s" % (
            PROG, source_name(t), ", ".join(by) if pg is None else
            ", ".join(["peer group %s (%s)" % (pg.name, pg.how())] + by[1:]),
            scope(args, t, s), plural(len(g.rows), "group")), ""]
        lines.extend(render.render_table(g, width=width_of(args)))
        if none:
            lines.append("")
            lines.append("  %s in no peer group of %s: left out" % (
                plural(none, "row"), pg.name))
        emit(args, g, lines)
        return 0
    if len(args.columns or []) == 1 and (args.format or "text") == "text":
        lines = _one_column_report(t, s, args.columns[0], args)
        emit(args, stats.describe(s, args.columns), lines)
        return 0
    d = stats.describe(s, args.columns or None)
    lines = ["%s stats -- %s (%s), %s" % (
        PROG, source_name(t), scope(args, t, s),
        plural(len(s.columns), "column")), ""]
    lines.extend(render.render_table(d, max_cell=30, width=width_of(args)))
    if t.notes:
        lines.append("")
        for n in t.notes[:8]:
            lines.append("  # %s" % n)
    emit(args, d, lines)
    return 0


def cmd_freq(args):
    t = load(args)
    s = subset(args, t)
    lines, ft = report_freq(args, t, s)
    emit(args, ft, lines)
    return 0


def report_freq(args, t, s):
    col = s.colname(args.column)
    fr = stats.freq(s, col, loose=args.loose, label_col=args.label)
    total = len(s.rows)
    lines = ["%s freq -- %s in %s (%s): %s%s" % (
        PROG, col, source_name(t), scope(args, t, s),
        plural(len(fr), "distinct value"),
        "   [normalized: loose -- whitespace squeezed, numbers masked]"
        if args.loose else "")]
    if fr and len(fr) > 1:
        lines.append("  %d agree on the most common; %d do not"
                     % (fr[0][1], total - fr[0][1]))
    lines.append("")
    top_n = fr if args.top == 0 else fr[:args.top]
    biggest = fr[0][1] if fr else 1
    multi = any("\n" in v for v, _, _ in top_n)
    rows = []
    for k, (v, n, labels) in enumerate(top_n, 1):
        pct = 100.0 * n / max(1, total)
        shown = render.first_line(v) if v else "(blank)"
        if multi:
            lines.append("  GROUP %d  %d (%.1f%%)%s" % (
                k, n, pct, "  <- most common" if k == 1 else ""))
            if labels:
                lines.append("    hosts: %s" % label_list(labels, args.all_labels))
            if k == 1 or not fr[0][0] or "\n" not in fr[0][0]:
                for ln in v.split("\n")[:args.lines]:
                    lines.append("    | %s" % ln)
                extra = len(v.split("\n")) - args.lines
                if extra > 0:
                    lines.append("    | ... %d more line(s)" % extra)
            else:
                for ln in diffmod.text_diff(fr[0][0], v, args.lines):
                    lines.append("    %s" % ln)
            lines.append("")
        else:
            lines.append("  %6d  %5.1f%%  %-22s %s" % (
                n, pct, render.bar(n, biggest, 20), shown))
            if labels and len(fr) > 1 and (k > 1 or args.all_labels):
                lines.append(" " * 41 + label_list(labels, args.all_labels))
        rows.append([v, str(n), stats.fmt_num(pct), " ".join(labels)])
    if len(fr) > len(top_n):
        lines.append("  ... %d more value(s): --top 0 shows every one"
                     % (len(fr) - len(top_n)))
    ft = tablemod.Table([col, "count", "pct", "labels"], rows, "freq")
    return lines, ft


def label_list(labels, all_labels=False, limit=8):
    if all_labels or len(labels) <= limit:
        return " ".join(labels)
    return "%s (+%d more)" % (" ".join(labels[:limit]), len(labels) - limit)


def hist_lines(nums, bins, width, args):
    h = stats.histogram(nums, bins)
    if not h:
        return ["  nothing measured"]
    top = max(c for _, _, c in h)
    exact = all(lo == hi for lo, hi, _ in h)
    los = [stats.fmt_num(lo) for lo, _, _ in h]
    his = [stats.fmt_num(hi) for _, hi, _ in h]
    wl, wh = max(len(x) for x in los), max(len(x) for x in his)
    out_ = []
    for lo, hi, (_, _, c) in zip(los, his, h):
        lab = lo.rjust(wl) if exact else "%s - %s" % (lo.rjust(wl),
                                                      hi.rjust(wh))
        out_.append("  %s  %-*s %d" % (lab, width,
                                       render.bar(c, top, width), c))
    return out_


def cmd_hist(args):
    t = load(args)
    s = subset(args, t)
    lines, ht = report_hist(args, t, s)
    emit(args, ht, lines)
    return 0


def report_hist(args, t, s):
    col = s.colname(args.column)
    nums = s.numbers(col)
    sm = stats.summary(nums)
    if not sm["n"]:
        die("%s holds no numbers to bin (try qd freq for words)" % col, 1)
    lines = ["%s hist -- %s in %s (%s): %d measured, %d blank   min %s  "
             "median %s  max %s" % (
                 PROG, col, source_name(t), scope(args, t, s), sm["n"],
                 len(nums) - sm["n"], stats.fmt_num(sm["min"]),
                 stats.fmt_num(sm["median"]), stats.fmt_num(sm["max"])), ""]
    lines.extend(hist_lines(nums, args.bins, args.bar_width, args))
    h = stats.histogram(nums, args.bins)
    ht = tablemod.Table(["lo", "hi", "count"], [
        [stats.fmt_num(lo), stats.fmt_num(hi), str(c)] for lo, hi, c in h],
        "hist")
    return lines, ht


def cmd_outliers(args):
    t = load(args)
    s = subset(args, t)
    if args.categorical:
        lines, ot, found = report_categorical(args, t, s)
        emit(args, ot, lines)
        return 1 if found else 0
    if not args.column:
        die("outliers wants a column (or --categorical, to compare every "
            "column of words host by host)")
    if args.match:
        die("--match is --categorical's")
    lines, ot = report_outliers(args, t, s)
    emit(args, ot, lines)
    return 0


def categorical_groups(args, s):
    """The groups --categorical compares hosts within: the --peers group,
    else the rack, else the whole fleet.  (row -> group or None, the
    group's column name, how it is said, the columns grouped by -- which
    are not compared within the groups).  qd odd shares it."""
    pg = peers_of(args)
    if pg is not None:
        at = pg.assigner(s)
        gname, how = pg.name, "peer group %s (%s)" % (pg.name, pg.how())
    elif s.has("rack"):
        ri = s.index("rack")

        def at(row):
            return row[ri].strip() or None
        gname, how = s.colname("rack"), "rack"
    else:
        def at(row):
            return "(all)"
        gname, how = "group", "the whole fleet (no rack column: --peers " \
            "NAME groups them)"
    # what the hosts are grouped by is not compared within the groups
    by = [s.colname(b) for b in pg.by if s.has(b)] if pg is not None else []
    return at, gname, how, by


def report_categorical(args, t, s):
    """outliers --categorical: within each group of hosts that ought to be
    alike, the value most of them have, and every host that has another
    (QD-034)."""
    from . import differs
    cols = [c.strip() for c in args.column.split(",") if c.strip()] \
        if args.column else None
    match = [c.strip() for c in args.match.split(",") if c.strip()] \
        if args.match else None
    at, gname, how, by = categorical_groups(args, s)
    res = differs.find(s, at, cols, match, gname, by)
    differ = [r for r in res.rows if r[-1] == differs.DIFFERS]
    split = [r for r in res.rows if r[-1] == differs.SPLIT]
    lines = ["%s outliers --categorical -- %s (%s): %s compared within "
             "each %s%s" % (
                 PROG, source_name(t), scope(args, t, s),
                 plural(len(res.columns), "column"), how,
                 (", each %s against the same %s on the others" % (
                     ",".join(res.match), ",".join(res.match)))
                 if res.match else ""), ""]
    ot = tablemod.Table([gname] + differs.COLUMNS[1:], res.rows, "differs")
    if not res.match:
        ot = ot.derive(columns=[c for c in ot.columns if c != "match"])
    if res.rows:
        lines.extend(render.render_table(ot, width=width_of(args),
                                         indent="  "))
        lines.append("")
    hosts = sorted(set(r[3] for r in differ))
    lines.append("  %s differ from the majority of their group in %s; %s "
                 "split with no majority" % (
                     plural(len(hosts), "host"),
                     plural(len(set((r[0], r[1], r[2]) for r in differ)),
                            "column"),
                     plural(len(set((r[0], r[1], r[2]) for r in split)),
                            "column")))
    lines.append("  %s compared (a column in a group with 2 hosts or more "
                 "that measured it)" % plural(res.compared, "set"))
    if res.left_out:
        lines.append("  left out as per-host identities: %s (name one as "
                     "COL to compare it)" % ", ".join(res.left_out[:8]) +
                     (" ..." if len(res.left_out) > 8 else ""))
    blank = sorted(res.unmeasured)
    if blank:
        lines.append("  not measured, and not counted: %s" % "; ".join(
            "%s on %s" % (c, ", ".join(res.unmeasured[c][:4]) +
                          (" ..." if len(res.unmeasured[c]) > 4 else ""))
            for c in blank[:4]) + ("; ..." if len(blank) > 4 else ""))
    if res.none:
        lines.append("  %s in no group: left out" % plural(res.none, "row"))
    return lines, ot, bool(res.rows)


def cmd_check(args):
    from . import check as checkmod
    from . import rule as rulemod
    checks = checkmod.read_thresholds(args.against)
    level = (args.fail_level or "info").strip().lower()
    if level not in checkmod.SEVERITIES:
        die("--fail-level %s: want one of %s (QD_FAIL_LEVEL)" % (
            args.fail_level, ", ".join(checkmod.SEVERITIES)), 2)
    waivers = checkmod.read_waivers(args.waivers, checks) \
        if args.waivers else None
    manual = checkmod.read_manual(args.manual, checks) \
        if args.manual else None
    rule = None
    if (args.rule or "").strip():
        rule = rulemod.parse(args.rule, checks)
    t = load(args)
    s = subset(args, t)
    ref = check_reference(args, checkmod)
    e = getattr(t, "entry", None)
    run_day = checkmod.decided_on(
        (e.meta.get("created") or "")[:10]) if e is not None else None
    results = checkmod.run(s, checks, waivers, ref=ref, manual=manual,
                           run_day=run_day)
    overall = rulemod.evaluate(rule, results, level) if rule else None
    n = checkmod.counts(results)
    if args.each:
        cols = checkmod.columns(checkmod.EACH_COLUMNS, checks, waivers, ref,
                                manual)
        vt = tablemod.Table(cols, checkmod.each_rows(results, cols),
                            "check")
    else:
        cols = checkmod.columns(checkmod.SUMMARY_COLUMNS, checks, waivers,
                                ref, manual)
        vt = tablemod.Table(cols, checkmod.summary_rows(results, cols),
                            "check")
    head = "%s check -- %s against %s (%s): %s" % (
        PROG, source_name(t), args.against, scope(args, t, s),
        checkmod.counts_text(n, waivers is not None))
    if rule:
        head += "; rule %s: %s" % (overall, rule.why)
    lines = [head]
    if e is not None:
        m = e.meta
        lines.append("  run %s  %s  %s%s" % (
            shown_id(e), m.get("name") or "", m.get("created") or "",
            ("  " + m["command"]) if m.get("command") else ""))
    if waivers is not None:
        lines.append("  waivers %s: %d, %d expired" % (
            args.waivers, len(waivers),
            sum(1 for w in waivers if w.expired())))
    if manual is not None:
        early = [m for m in manual if run_day is not None and
                 m.day() is not None and m.day() < run_day]
        lines.append("  manual %s: %s by %s%s%s" % (
            args.manual, plural(len(manual), "result"),
            ", ".join(checkmod._uniq(m.by for m in manual)),
            ", %d undated" % sum(1 for m in manual if not m.date)
            if any(not m.date for m in manual) else "",
            ", %d dated before the run" % len(early) if early else ""))
    if ref is not None:
        lines.append("  limits relative to the baseline are held to %s"
                     % ref.describe())
    hard, soft = checkmod.failing(results, level)
    if soft:
        lines.append("  %s below --fail-level %s (%s): shown, not failing "
                     "the run" % (plural(len(soft), "failure"), level,
                                  ", ".join(r.chk.req for r in soft[:10])))
    if rule:
        lines.extend(rule_lines(rulemod, rule, results))
    lines.append("")
    lines.extend(render.render_table(vt, width=width_of(args), indent="  "))
    if rule:
        # the overall verdict as one more row, for every format and --keep
        vt.rows.append(rule_row(vt.columns, rule, overall))
    if args.keep:
        rid = keep_check(args, vt, t, len(checks))
        lines.append("")
        lines.append("  filed as %s: qd show %s, qd web, qd export %s"
                     % (rid, rid, rid))
    if (args.format or "").lower() == "junit":
        from . import exporters
        name, stamp, props = exporters.junit_suite(
            e, source_name(t), [("thresholds", args.against),
                                ("waivers", args.waivers),
                                ("manual", args.manual)])
        if level != "info":
            props.append(("fail_level", level))
        write_text(args.output or "-",
                   exporters.to_junit(vt, name, stamp, props))
    else:
        emit(args, vt, lines)
    if rule:
        return 0 if overall == checkmod.PASS else 1
    return 1 if hard else 0


def rule_lines(rulemod, rule, results):
    """--rule under the head: the rule, a line per call with its verdict
    and why, and the requirements it leaves out, which count for
    nothing."""
    out = rulemod.lines(rule, indent="  rule ")
    named = rulemod.named(rule)
    left = []
    for r in results:
        if r.chk.req not in named and r.chk.req not in left:
            left.append(r.chk.req)
    if left:
        out.append("    not in the rule, so not counted: %s" % ", ".join(
            left[:10]) + (" ..." if len(left) > 10 else ""))
    return out


def rule_row(cols, rule, overall):
    """The verdict table's row for --rule: req (rule), the rule as its
    limit, the why as its observed, the overall verdict."""
    from . import rule as rulemod
    cells = {"req": rulemod.ROW_REQ, "observed": rule.why,
             "limit": rule.shown, "verdict": overall}
    return [cells.get(c, "") for c in cols]


def check_reference(args, checkmod):
    """--baseline: a qualified baseline by its name, else an earlier run
    or a file, narrowed by the command's own --where as the run is."""
    ref = getattr(args, "baseline", None)
    if not ref:
        return None
    name = qualified_name(args)
    if name:
        from . import baseline as blmod
        return checkmod.Reference(name, bl=blmod.load(home_store(args),
                                                      name))
    bt = load(args, ref)
    return checkmod.Reference(source_name(bt), table=subset(args, bt))


def keep_check(args, vt, t, nchecks):
    """File a verdict table in the store as a run of its own, kind check,
    so qd web shows it and qd export writes it like any other."""
    st = store_of(args)
    prov = filing.Provost(st)
    prov.require("file the verdicts")
    label = "check-" + (run_label(t) or "data")
    created = now_iso()
    rid = new_run_id(st, label)
    b = filing.Batch()
    vt.name = "check"
    vt.notes = ["qd check %s --against %s%s%s%s" % (
        run_label(t) or getattr(t, "source", ""),
        os.path.abspath(args.against),
        (" --waivers %s" % os.path.abspath(args.waivers))
        if args.waivers else "",
        (" --manual %s" % os.path.abspath(args.manual))
        if getattr(args, "manual", None) else "",
        (" --baseline %s" % args.baseline) if args.baseline else "") +
        ((" --rule %s" % shlex.quote(args.rule.strip())) if (args.rule or "").strip()
         else "")]
    if getattr(args, "manual", None):
        # a manual result is a claim nobody can recheck: the run keeps
        # the file it came from by name and content (QD-052)
        from .exporters import _sha256
        vt.notes.append("manual %s sha256 %s" % (
            os.path.basename(args.manual), _sha256(args.manual)))
    added = add_tables(b, rid, label, [(os.path.abspath(args.against), vt)])
    if not added:
        b.cleanup()
        die("nothing to file")
    b.add_own(storemod.RUNS, filing.own_tsv(storemod.RUN_COLUMNS, [run_row(
        rid, "check", label, "check %s --against %s" % (
            run_label(t) or "", args.against), created,
        captures=len(b.inputs), notes="%d checks" % nchecks)]))
    notes = file_batch(prov, b, "the verdicts")
    filed(st, rid, notes, b)
    return rid


def report_outliers(args, t, s):
    col = s.colname(args.column)
    if s.is_results() and col == "value" and len(set(s.values("test"))) > 1:
        die("value mixes %d tests here; pick one: --where test=%s"
            % (len(set(s.values("test"))), s.values("test")[0]))
    per = None if args.no_per else (args.per or stats.default_per(s, col))
    method = getattr(args, "method", None) or "mad"
    k = getattr(args, "k", None) or 1.5
    pg = peers_of(args)
    if pg is not None:
        return report_peer_outliers(args, t, s, col, per, method, k, pg)
    rows, info = stats.outliers(s, col, per, args.z, method, k,
                                min_diff_of(args))
    if not info["n"]:
        die("%s holds no numbers to compare" % col, 1)
    who = per or ("host" if s.has("host") else "row")
    lines = ["%s outliers -- %s%s in %s (%s): %d %ss, median %s, %s, %s" % (
        PROG, col, " (median per %s)" % per if per else "",
        source_name(t), scope(args, t, s), info["n"], who,
        stats.fmt_num(info["median"]), spread_text(info),
        rule_text(method, args, k)), ""]
    ot = tablemod.Table([who, "value", "of_median", score_name(method),
                         "side"], [outlier_cells(r) for r in rows],
                        "outliers")
    if rows:
        lines.extend(render.render_table(ot, width=width_of(args),
                                         indent="  "))
        lines.append("")
        lines.append("  %d of %d %ss sit far from the rest%s" % (
            len(rows), info["n"], who,
            "; most of them agree exactly, so every value that differs is "
            "listed" if not (info["mad"] if method == "mad" else info["iqr"])
            else ""))
    else:
        lines.append("  none: every %s is %s" % (who, within_text(method,
                                                                args, k)))
    return lines, ot


def score_name(method):
    return "robust_z" if method == "mad" else "iqrs_out"


def spread_text(info):
    if info.get("method") == "iqr":
        return "quartiles %s .. %s" % (stats.fmt_num(info["q1"]),
                                       stats.fmt_num(info["q3"]))
    return "MAD %s" % stats.fmt_num(info["mad"])


def min_diff_of(args):
    """--min-diff PCT (QD-101), 0 when not given."""
    return getattr(args, "min_diff", None) or 0.0


def rule_text(method, args, k):
    d = min_diff_of(args)
    more = (" and %s%% from the median" % stats.fmt_num(d)) if d else ""
    if method == "iqr":
        return "past Tukey's fences (%s IQR beyond a quartile)%s" % (
            stats.fmt_num(k), more)
    return "robust z beyond %s%s" % (stats.fmt_num(args.z), more)


def within_text(method, args, k):
    d = min_diff_of(args)
    more = (", or within %s%% of it" % stats.fmt_num(d)) if d else ""
    if method == "iqr":
        return "inside Tukey's fences (%s IQR)%s" % (stats.fmt_num(k), more)
    return "within %s robust z of the median%s" % (stats.fmt_num(args.z),
                                                   more)


def outlier_cells(r):
    """One row as printed: stats.outlier_cells, which qd report shares."""
    return stats.outlier_cells([r])[0]


def report_peer_outliers(args, t, s, col, per, method, k, pg):
    """outliers --peers: each host held against its own peer group."""
    groups, none = pg.split(s)
    rows, infos = stats.peer_outliers(groups, col, per, args.z, method, k,
                                      min_diff_of(args))
    n = sum(i["n"] for _, i in infos)
    if not n:
        die("%s holds no numbers to compare in any peer group of %s"
            % (col, pg.name), 1)
    who = per or ("host" if s.has("host") else "row")
    lines = ["%s outliers -- %s%s in %s (%s): %d %ss in %s of %s (%s), "
             "each against its own group, %s" % (
                 PROG, col, " (median per %s)" % per if per else "",
                 source_name(t), scope(args, t, s), n, who,
                 plural(sum(1 for _, i in infos if i["n"]), "peer group"),
                 pg.name, pg.how(), rule_text(method, args, k)), ""]
    spread = "mad" if method == "mad" else "iqr"
    gt = tablemod.Table(
        ["peers", who + "s", "median", spread, "outliers"],
        [[p, str(i["n"]), stats.fmt_num(i.get("median")),
          stats.fmt_num(i.get(spread)),
          str(sum(1 for q, _ in rows if q == p))]
         for p, i in infos if i["n"]], "groups")
    lines.extend(render.render_table(gt, width=width_of(args), indent="  "))
    lines.append("")
    ot = tablemod.Table(["peers", who, "value", "of_median",
                         score_name(method), "side"],
                        [[p] + outlier_cells(r) for p, r in rows], "outliers")
    if rows:
        lines.extend(render.render_table(ot, width=width_of(args),
                                         indent="  "))
        lines.append("")
        lines.append("  %d of %d %ss sit far from their peers" % (
            len(rows), n, who))
    else:
        lines.append("  none: every %s is %s" % (
            who, within_text(method, args, k).replace("the median",
                                                      "its group's median")))
    if none:
        lines.append("  %s in no peer group of %s: left out" % (
            plural(none, "row"), pg.name))
    return lines, ot


# ---------------------------------------------------------------------------
# odd: every column at once, the hosts unlike the rest (QD-062)
# ---------------------------------------------------------------------------
#
# `qd outliers` asks about one column, and a newcomer does not know which
# to ask about.  qd odd runs the same two checks over every column of a
# run -- numbers by the median and MAD (stats.outliers, or
# stats.peer_outliers with --peers), words by the value most of the group
# has (differs.find, grouped as --categorical groups) -- and ranks what
# they find.  The two are ranked apart: a robust z has no ceiling and a
# rarity is a share, and one scale for both would rank by the choice of
# scale, not by how odd a host is.

ODD_LISTS = ("numbers", "values")
ODD_COLUMNS = ["list", "group", "host", "column", "value", "typical",
               "score", "agree"]


class OddResult(object):
    def __init__(self):
        self.numbers = []       # (column, group, row of stats.outliers)
        self.values = []        # (column, group, host, value, typical,
        #                          agree, measured, rarity)
        self.checked_numbers = []
        self.checked_values = []
        self.agree = []         # every host says the same
        self.blank = []         # fewer than half the rows measured it
        self.identities = []    # per-host identities, left out
        self.mixed_tests = []   # value, in a results table of several tests
        self.no_host = []       # words, in a table with no host column
        self.split = []         # (group, column): no majority
        self.not_ok = []        # (host, status): did not answer in the run
        self.none = 0           # rows in no peer group
        self.how = ""           # what the words are compared within

    def found(self):
        return bool(self.numbers or self.values)

    def hosts(self):
        return set([r[2][0] for r in self.numbers] +
                   [r[2] for r in self.values])


def odd_find(args, s):
    """Every column of s worth reading, through the outlier code that
    `qd outliers` and `qd outliers --categorical` use; an OddResult."""
    from . import differs
    res = OddResult()
    pg = peers_of(args)
    at, gname, res.how, by = categorical_groups(args, s)
    hc = differs.host_column(s)
    match = differs.match_columns(s) if hc else []
    cand, ident = differs.default_columns(
        s, set(match) | set([gname]) | set(by))
    if "capture" in s.columns or "stdout" in s.columns:
        # a qd run: what the hosts said, not the host list's attributes
        said = set(data_columns(s))
        cand = [c for c in cand if c in said]
        ident = [c for c in ident if c in said]
    res.identities = ident
    nrows = len(s.rows)
    nums, words = [], []
    for c in cand:
        kind = s.kind(c)
        filled = [v.strip() for v in s.values(c) if v.strip()]
        # blank is not measured: a column most rows left blank is not
        # read, and in the rest a blank is no value of its own
        if kind == "empty" or len(filled) * 2 < nrows:
            res.blank.append(c)
            continue
        if kind == "num":
            distinct = set(v for v in s.numbers(c) if v is not None)
        else:
            distinct = set(filled)
        if len(distinct) < 2:
            res.agree.append(c)
        elif kind != "num":
            (words if hc else res.no_host).append(c)
        elif s.is_results() and c == "value" and \
                len(set(s.values("test"))) > 1:
            res.mixed_tests.append(c)
        else:
            nums.append(c)
    groups = None
    if pg is not None:
        groups, res.none = pg.split(s)
    for c in nums:
        per = stats.default_per(s, c)
        if groups is not None:
            got, _ = stats.peer_outliers(groups, c, per, args.z)
        else:
            got = [("", r) for r in stats.outliers(s, c, per, args.z)[0]]
        res.checked_numbers.append(c)
        res.numbers.extend((c, g, r) for g, r in got)
    if words:
        found = differs.find(s, at, words, None, gname, by)
        if pg is None:
            res.none = found.none
        res.checked_values = list(words)
        same = {}
        for r in found.rows:
            if r[-1] == differs.DIFFERS:
                k = (r[0], r[1], r[2], r[4])
                same[k] = same.get(k, 0) + 1
        for g, m, c, h, v, maj, agree, measured, verdict in found.rows:
            if verdict == differs.SPLIT:
                if (g, c) not in res.split:
                    res.split.append((g, c))
                continue
            rarity = 1.0 - float(same[(g, m, c, v)]) / int(measured)
            res.values.append((c, g, h + ("/" + m if m else ""), v, maj,
                               int(agree), int(measured), rarity))
    # the ranking: numbers by how far out, in robust z; with the fleet in
    # exact agreement (MAD 0, every difference infinitely far), the column
    # fewer hosts differ in first
    hits = {}
    for c, g, r in res.numbers:
        hits[(c, g)] = hits.get((c, g), 0) + 1
    res.numbers.sort(key=lambda x: (-abs(x[2][4]), hits[(x[0], x[1])],
                                    x[0], str(x[1]), str(x[2][0])))
    # words by rarity: the share of the group that says something else
    res.values.sort(key=lambda x: (-x[7], -x[6], x[0], str(x[1]), x[2]))
    if s.has("status"):
        hi = s.index(hc) if hc else None
        si = s.index("status")
        for n, r in enumerate(s.rows, 1):
            st = r[si].strip()
            if st and st != fleet.OK:
                res.not_ok.append((r[hi] if hi is not None
                                   else "row %d" % n, st))
    return res


def odd_score(score):
    if abs(score) == float("inf"):
        return "+inf" if score > 0 else "-inf"
    return "%+.1f" % score


def odd_table(res, top):
    rows = []
    for c, g, (key, v, med, rel, score, side) in res.numbers[:top]:
        rows.append(["numbers", g, str(key), c, stats.fmt_num(v),
                     stats.fmt_num(med), odd_score(score), ""])
    for c, g, h, v, maj, agree, measured, rarity in res.values[:top]:
        rows.append(["values", g, h, c, v, maj,
                     "%.0f%%" % (100.0 * rarity),
                     "%d of %d" % (agree, measured)])
    return tablemod.Table(list(ODD_COLUMNS), rows, "odd")


def odd_names(cols, lim=6):
    return ", ".join(cols[:lim]) + (" ..." if len(cols) > lim else "")


def odd_command(args, column, words=False):
    """The `qd outliers` that shows one column of what qd odd found."""
    argv = ["qd", "outliers", args.ref or "latest", column]
    if words:
        argv.append("--categorical")
    elif args.z != env_float("Z", 3.5):
        argv.extend(["--z", stats.fmt_num(args.z)])
    if args.peers:
        argv.extend(["--peers", args.peers])
    for w in args.where or []:
        argv.extend(["--where", w])
    if args.store:
        argv.extend(["--store", args.store])
    return " ".join(shlex.quote(a) for a in argv)


def odd_next_steps(args, s, res):
    tips = []
    # the top column of each list, then each list's next: two at most
    tops = []
    for words, rows in ((False, res.numbers), (True, res.values)):
        cols = []
        for r in rows:
            if r[0] not in cols:
                cols.append(r[0])
        tops.append([(words, c) for c in cols[:2]])
    picks = []
    for depth in range(2):
        for cols in tops:
            if len(cols) > depth and len(picks) < 2:
                picks.append(cols[depth])
    for words, c in picks:
        tips.append((odd_command(args, c, words),
                     "every host's %s against %s, in full" % (
                         c, "its peers" if args.peers else "the rest")))
    first = None
    if res.numbers and s.has("host"):
        first = str(res.numbers[0][2][0])
    elif res.values and s.has("host"):
        first = res.values[0][2].split("/")[0]
    ref = args.ref or "latest"
    extra = ["--store", args.store] if args.store else []
    if first:
        argv = ["qd", "show", ref, "--where", "host=" + first,
                "--vertical"] + extra
        tips.append((" ".join(shlex.quote(a) for a in argv),
                     "everything %s said" % first))
    if not res.found():
        argv = ["qd", "stats", ref] + extra
        tips.append((" ".join(shlex.quote(a) for a in argv),
                     "every column's centre and spread"))
    return next_steps(tips)


def cmd_odd(args):
    """qd odd [RUN]: the hosts unlike the rest, in any column, ranked."""
    t = load(args)
    s = subset(args, t)
    res = odd_find(args, s)
    top = args.top
    ot = odd_table(res, top)
    pg_how = None
    if args.peers:
        pg_how = res.how
    hosts = res.hosts()
    ncols = len(res.checked_numbers) + len(res.checked_values)
    found_in = set(r[0] for r in res.numbers) | set(r[0] for r in res.values)
    lines = ["%s odd -- %s (%s): %s %s, in %d of %s checked" % (
        PROG, source_name(t), scope(args, t, s), plural(len(hosts), "host"),
        "stands out" if len(hosts) == 1 else "stand out", len(found_in),
        plural(ncols, "column")), ""]
    if res.numbers:
        lines.append("  Numbers far from the rest: robust z beyond %s, "
                     "against %s" % (
                         stats.fmt_num(args.z),
                         "the whole run's median" if pg_how is None else
                         "the median of each host's " + pg_how))
        nt = ot.derive(rows=[r for r in ot.rows if r[0] == "numbers"])
        keep = (["group"] if args.peers else []) + \
            ["host", "column", "value", "typical", "score"]
        nt = tablemod.Table(
            [("robust_z" if c == "score" else
              (args.peers if c == "group" else c)) for c in keep],
            [[r[ODD_COLUMNS.index(c)] for c in keep] for r in nt.rows],
            "odd")
        lines.extend(render.render_table(nt, width=width_of(args),
                                         indent="  "))
        if len(res.numbers) > top:
            lines.append("  ... and %d more (--top N shows more)"
                         % (len(res.numbers) - top))
        lines.append("")
    if res.values:
        lines.append("  Values unlike the rest of their %s: rarity is the "
                     "share of it that says otherwise" % (
                         "group" if res.how.startswith("the whole")
                         else res.how))
        vt = [r for r in ot.rows if r[0] == "values"]
        keep = ["group", "host", "column", "value", "typical", "score",
                "agree"]
        if res.how.startswith("the whole"):
            keep = keep[1:]
        gcol = args.peers or "rack"
        vt = tablemod.Table(
            [("rarity" if c == "score" else gcol if c == "group" else c)
             for c in keep],
            [[r[ODD_COLUMNS.index(c)] for c in keep] for r in vt],
            "odd")
        lines.extend(render.render_table(vt, width=width_of(args),
                                         indent="  "))
        if len(res.values) > top:
            lines.append("  ... and %d more (--top N shows more)"
                         % (len(res.values) - top))
        lines.append("")
    if not res.found():
        lines.append("  none: no host stands out in %s" % (
            "any of the %s checked" % plural(ncols, "column") if ncols
            else "any column: none had two values to compare"))
        lines.append("")
    lines.append("  checked: %s of numbers%s" % (
        plural(len(res.checked_numbers), "column"),
        " (%s)" % odd_names(res.checked_numbers)
        if res.checked_numbers else ""))
    lines.append("           %s of words%s" % (
        plural(len(res.checked_values), "column"),
        (" (%s), within each %s" % (odd_names(res.checked_values), res.how))
        if res.checked_values else ""))
    skipped = []
    if res.agree:
        skipped.append("every host agrees in %s" % odd_names(res.agree))
    if res.blank:
        skipped.append("mostly blank: %s" % odd_names(res.blank))
    if res.identities:
        skipped.append("per-host identities: %s" % odd_names(res.identities))
    if res.mixed_tests:
        skipped.append("value mixes tests (qd outliers RUN value --where "
                       "test=NAME)")
    if res.no_host:
        skipped.append("words, with no host column to name: %s"
                       % odd_names(res.no_host))
    if skipped:
        lines.append("  not checked: " + "; ".join(skipped))
    if res.split:
        lines.append("  split with no majority, so no host is the odd one: "
                     "%s" % ", ".join(
                         "%s in %s" % (c, g) if g != "(all)" else c
                         for g, c in res.split[:6]) +
                     (" ..." if len(res.split) > 6 else ""))
    if res.not_ok:
        lines.append("  did not answer in this run, so not measured: %s" % (
            ", ".join("%s (%s)" % hs for hs in res.not_ok[:6]) +
            (" ..." if len(res.not_ok) > 6 else "")))
    if res.none:
        lines.append("  %s in no %s: left out" % (
            plural(res.none, "row"),
            ("peer group of " + args.peers) if args.peers else "rack"))
    lines.extend(odd_next_steps(args, s, res))
    emit(args, ot, lines)
    return 1 if res.found() else 0


def cmd_pivot(args):
    t = load(args)
    s = subset(args, t)
    lines, p = report_pivot(args, t, s)
    emit(args, p, lines)
    return 0


def report_pivot(args, t, s):
    rows_c, cols_c, vals_c = args.rows, args.cols_, args.values
    if s.is_results():
        rows_c, cols_c = rows_c or "target", cols_c or "test"
        vals_c = vals_c or "value"
    if not rows_c or not cols_c:
        die("pivot wants --rows COL and --cols COL")
    p = stats.pivot(s, rows_c, cols_c, vals_c, args.agg)
    lines = ["%s pivot -- %s: %s by %s%s (%s)" % (
        PROG, source_name(t), rows_c, cols_c,
        ", %s of %s" % (args.agg, vals_c) if vals_c else ", counts",
        scope(args, t, s)), ""]
    lines.extend(render.render_table(p, max_cell=24, width=width_of(args)))
    return lines, p


def cmd_trend(args):
    t = load(args)
    s = subset(args, t)
    lines, tt = report_trend(args, t, s)
    emit(args, tt, lines)
    return 0


def report_trend(args, t, s):
    col = s.colname(args.column)
    by = args.by
    if by is None and s.has("host") and s.colname("host") != col:
        by = "host"
    if by is None and s.is_results():
        by = "target"
    over = args.over or stats.default_over(s)
    series = stats.trend(s, col, by, over)
    allv = [v for _, sr in series for v in sr if v is not None]
    if not allv:
        die("%s holds no numbers to draw" % col, 1)
    lo, hi = min(allv), max(allv)
    lines = ["%s trend -- %s%s over %s in %s (%s); one scale for all, %s .. %s"
             % (PROG, col, " by %s" % by if by else "",
                over or "row order", source_name(t), scope(args, t, s),
                stats.fmt_num(lo), stats.fmt_num(hi)), ""]
    rows = []
    for g, sr in series:
        xs = [v for v in sr if v is not None]
        if not xs:
            continue
        rows.append([g, str(len(xs)), stats.fmt_num(xs[0]),
                     stats.fmt_num(xs[-1]), stats.fmt_num(min(xs)),
                     stats.fmt_num(max(xs)),
                     render.sparkline(stats.resample(sr, args.points),
                                      lo, hi)])
    tt = tablemod.Table([by or "series", "n", "first", "last", "min", "max",
                         "trend"], rows, "trend")
    lines.extend(render.render_rows(tt.columns, rows, numeric=[1, 2, 3, 4, 5],
                                    max_cell=max(40, args.points),
                                    width=width_of(args), indent="  "))
    return lines, tt


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------

def cmd_diff(args):
    if len(args.refs) == 1:
        book, ref = ref_store(args, args.refs[0])
        ref, tname = split_ref(ref)
        if os.path.exists(ref):
            die("diff of a file needs two: %s diff OLD NEW" % PROG)
        new_e = book.resolve(ref)
        # the run before it in its own store, whichever store that is
        old_e = book.previous_like(new_e)
        if old_e is None:
            die("nothing earlier in the store ran what %s ran; name two "
                "runs: %s diff OLD NEW" % (shown_id(new_e), PROG))
        a, b = old_e.load(tname), new_e.load(tname)
    elif len(args.refs) == 2:
        a = load(args, args.refs[0])
        b = load(args, args.refs[1])
    else:
        die("diff wants one run (against the one before it) or two")
    if args.where:
        a = a.derive(rows=query.where(a, args.where))
        b = b.derive(rows=query.where(b, args.where))
    key = [k.strip() for k in args.key.split(",")] if args.key else None
    cols = [c.strip() for c in args.cols.split(",")] if args.cols else None
    res = diffmod.diff_tables(a, b, key, cols, args.tolerance, args.agg)
    lines = diff_report(a, b, res, args)
    emit(args, diffmod.as_table(res), lines)
    return 1 if res.differs else 0


def diff_report(a, b, res, args):
    lines = ["%s diff -- A %s (%s) -> B %s (%s), matched on %s" % (
        PROG, source_name(a), plural(len(a.rows), "row"), source_name(b),
        plural(len(b.rows), "row"), ",".join(res.key))]
    lines.append("  compared  %s" % (", ".join(res.cols) or "nothing"))
    if res.ignored:
        lines.append("  ignored   %s (they differ on every run by "
                     "construction; --cols compares them)"
                     % ", ".join(res.ignored))
    if args.tolerance:
        lines.append("  tolerance changes within %s%% are not counted"
                     % stats.fmt_num(args.tolerance))
    for n in res.notes:
        lines.append("  note      %s" % n)
    both = len(res.changed) + res.same
    lines.append("")
    lines.append("  %s in both: %d changed, %d the same; %d only in A "
                 "(gone), %d only in B (new)" % (
                     plural(both, "key"), len(res.changed), res.same,
                     len(res.only_a), len(res.only_b)))
    if res.col_summary:
        rows = []
        for c in res.col_summary:
            rows.append([c["column"], str(c["n"]), num_or_blank(c["mean_a"]),
                         num_or_blank(c["mean_b"]),
                         ("%+.1f%%" % c["mean_pct"]) if c["mean_pct"]
                         is not None else "",
                         num_or_blank(c["median_delta"]), str(c["rose"]),
                         str(c["fell"]), str(c["same"])])
        lines.append("")
        lines.extend(render.render_rows(
            ["column", "pairs", "mean A", "mean B", "change",
             "median delta", "rose", "fell", "same"], rows,
            numeric=range(1, 9), width=width_of(args), indent="  "))
    if res.changed:
        lines.append("")
        lines.append("  CHANGED")
        limit = len(res.changed) if args.limit == 0 else args.limit
        for k, changes in res.changed[:limit]:
            parts = []
            texts = []
            for ch in changes:
                if "\n" in ch.a or "\n" in ch.b:
                    texts.append(ch)
                    parts.append("%s: text changed" % ch.col)
                elif ch.kind in ("appeared", "went blank"):
                    parts.append("%s %s (%s)" % (
                        ch.col, ch.kind, ch.b if ch.b else ch.a))
                elif ch.pct is not None:
                    parts.append("%s %s -> %s (%+.1f%%)" % (
                        ch.col, ch.a, ch.b, ch.pct))
                else:
                    parts.append("%s %s -> %s" % (ch.col, ch.a, ch.b))
            lines.append("    %s  %s" % (" ".join(k), "   ".join(parts)))
            for ch in texts:
                for ln in diffmod.text_diff(ch.a, ch.b, args.lines):
                    lines.append("        %s" % ln)
        if len(res.changed) > limit:
            lines.append("    ... %d more: --limit 0 lists every one"
                         % (len(res.changed) - limit))
    for title, keys in (("ONLY IN A (gone)", res.only_a),
                        ("ONLY IN B (new)", res.only_b)):
        if keys:
            lines.append("")
            lines.append("  %s" % title)
            names = [" ".join(k) for k in keys]
            lines.append("    " + label_list(names, args.limit == 0, 20))
    if not res.differs:
        lines.append("")
        lines.append("  no differences")
    return lines


# ---------------------------------------------------------------------------
# join: a run beside another system's telemetry
# ---------------------------------------------------------------------------

def telemetry_of(args, ref):
    """The telemetry `qd join` reads: a file, read a line at a time, or a
    table in a store (REF[:TABLE][@STORE]; a run's `telemetry` table when
    it has one, as `qd import --telemetry` files it)."""
    if os.path.exists(ref):
        return importers.telemetry_source(ref)
    st, r = ref_store(args, ref)
    r, tname = split_ref(r)
    e = st.resolve(r)
    if tname is None and "telemetry" in e.table_names():
        tname = "telemetry"
    t = e.load(tname)
    return importers.table_source(t, shown_id(e, t.name if len(e.tables) > 1
                                              else None))


def cmd_join(args):
    from . import join as joinmod
    st, ref = ref_store(args, args.ref)
    t = load_ref(st, ref, args.as_)
    entry = getattr(t, "entry", None)
    cmap = importers.read_map(args.map) if args.map else None
    aliases = importers.read_aliases(args.alias) if args.alias else None
    margin = joinmod.parse_window(args.window)
    aggs = joinmod.parse_aggs(args.agg)
    # whose clocks were how far out: the latest `qd probe skew` beside the
    # run, another named, or none
    if args.skew == "none":
        skew = False
    elif args.skew:
        skew = joinmod.skew_offsets(*ref_store(args, args.skew))
    else:
        skew = joinmod.skew_offsets(st)
    source = telemetry_of(args, args.telemetry)
    j = joinmod.join(t, entry, source, cmap, aliases, margin, aggs,
                     joinmod.split_list(args.metrics),
                     joinmod.split_list(args.time), args.host_col, skew,
                     shown_id)
    s = subset(args, j.table)
    fmt = args.format or "text"
    lines = ["%s join -- %s with %s: %s; %s x %s; window %s" % (
        PROG, source_name(t), source.origin, plural(len(t.rows), "row"),
        plural(len(j.metrics), "metric"), ", ".join(aggs),
        joinmod.window_text(margin))]
    lines.append("  matched   %d of %s had samples in their window" % (
        j.rows_with, plural(len(t.rows), "row")))
    for n in j.notes:
        lines.append("  note      %s" % n)
    if args.where:
        lines.append("  where     %s: %s" % (" and ".join(args.where),
                                             plural(len(s.rows), "row")))
    lines.append("")
    shown = s
    if fmt == "text" and not args.cols:
        # the row's host first, then what the telemetry said, then the
        # rest of the run's own columns: a terminal cuts from the right
        figs = [c for c in s.columns[len(t.columns):]]
        lead = [c for c in t.columns if c in ("host", "pass") or
                c == (args.host_col or "")]
        rest = [c for c in t.columns if c not in lead]
        shown = s.derive(columns=lead + figs + rest)
    lines.extend(render.render_table(shown, max_cell=40,
                                     width=width_of(args)))
    if not j.rows_with:
        warn("no row had any telemetry in its window: see the notes")
    emit(args, s, lines)
    return 0 if j.rows_with else 1


# ---------------------------------------------------------------------------
# report: an evidence package
# ---------------------------------------------------------------------------

def cmd_report(args):
    from . import report as reportmod
    rep, where, zpath = reportmod.make(
        args, lambda ref: ref_store(args, ref),
        getattr(args, "_argv", None) or sys.argv[1:])
    s = rep.subject
    sums = os.path.join(where, "SHA256SUMS")
    lines = ["%s report -- %s %s: %s, %s in %s" % (
        PROG, s.kind, s.name, plural(len(rep.pkg.paths), "file"),
        human_bytes(rep.pkg.size()), storemod.tilde(where))]
    if s.kind != "run":
        lines.append("  parts     %d run, %d not yet  (%s)" % (
            len(s.latest), len(s.not_run), plural(len(s.runs), "run")))
    lines.append("  summary   %s  (and summary.md)"
                 % storemod.tilde(os.path.join(where, "summary.html")))
    if zpath:
        lines.append("  zip       %s" % storemod.tilde(zpath))
    head = rep.manifest["store"].get("head")
    if head:
        lines.append("  store     %s at %s" % (rep.st.shown(), head))
    lines.append("  sums      sha256 of SHA256SUMS: %s  (record it with the "
                 "report: it pins every file)" % reportmod.sha256_file(sums))
    if rep.findings:
        lines.append("")
        lines.append("  FINDINGS")
        for f in rep.findings[:12]:
            lines.append("    %s" % f)
        if len(rep.findings) > 12:
            lines.append("    ... %d more in the summary"
                         % (len(rep.findings) - 12))
    if rep.left_out:
        lines.append("")
        lines.append("  LEFT OUT")
        for x in rep.left_out:
            lines.append("    %-20s %s" % (x["section"], x["why"]))
    lines.extend(next_steps([
        ("cd %s && sha256sum -c SHA256SUMS" % shlex.quote(where),
         "every file as it was written"),
        ("open %s" % shlex.quote(os.path.join(where, "summary.html")),
         "the summary: static, no scripts, safe to attach")]))
    sys.stdout.write(render.page(lines))
    return 1 if rep.findings else 0


def human_bytes(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else \
                "%.1f %s" % (n, unit)
        n /= 1024.0


# ---------------------------------------------------------------------------
# export / floor
# ---------------------------------------------------------------------------

def run_label(t):
    e = getattr(t, "entry", None)
    return shown_id(e) if e is not None else None


def cmd_export(args):
    t = load(args)
    s = subset(args, t)
    fmt = args.format or (tablemod.format_for(args.output)
                          if args.output and args.output != "-" else "csv")
    if fmt in ("overlay", "results"):
        o = tools.to_overlay(s, args.run or run_label(t), args.prefix,
                             args.target)
        write_text(args.output or "-", tablemod.to_results(o))
        if args.output and args.output != "-":
            warn("%d samples over %s to %s" % (
                len(o.rows), plural(len(set(o.values("test"))), "overlay"),
                args.output))
        return 0
    if fmt == "hec":
        from . import exporters
        text, borrowed, untimed = exporters.to_hec(
            s, getattr(t, "entry", None), args.sourcetype, args.index)
        write_text(args.output or "-", text)
        if borrowed:
            warn("%s had no time of %s own: given the run's"
                 % (plural(borrowed, "row"),
                    "its" if borrowed == 1 else "their"))
        if untimed:
            warn("%s had no time and no run to take one from: sent "
                 "without one, Splunk stamps them on arrival"
                 % plural(untimed, "event"))
        return 0
    if fmt in ("openmetrics", "prom", "prometheus"):
        from . import exporters
        labels = [c for c in (args.labels or "").split(",") if c.strip()]
        write_text(args.output or "-", exporters.to_openmetrics(
            s, getattr(t, "entry", None), args.prefix, labels))
        return 0
    if fmt not in tablemod.WRITERS:
        die("unknown --format %r (want csv, tsv, json, ndjson, md, overlay, "
            "hec, openmetrics)" % fmt)
    write_text(args.output or "-", tablemod.WRITERS[fmt](s))
    return 0


def floor_dir(e):
    """Where a run's overlay is written: qd's cache, never the store
    (provost commits everything in it)."""
    return os.path.join(storemod.cache_root(), "floor",
                        re.sub(r"[^\w.@-]+", "_", shown_id(e)))


def cmd_floor(args):
    t = load(args)
    s = subset(args, t)
    o = tools.to_overlay(s, run_label(t), args.prefix, args.target)
    e = getattr(t, "entry", None)
    d = floor_dir(e) if e is not None else os.getcwd()
    path = os.path.join(d, "overlay.tsv" if e is not None
                        else "qd-overlay.tsv")
    write_text(path, tablemod.to_results(o))
    sys.stderr.write("%s floor: %d samples, %s -> %s\n" % (
        PROG, len(o.rows), plural(len(set(o.values("test"))), "overlay"),
        path))
    argv = tools.find_tool("dcviz")
    serve = ["serve", "-d", d, "--results", "files/" +
             os.path.basename(path)]
    if args.layout:
        if not os.path.isfile(args.layout):
            die("no such layout: %s" % args.layout)
        lay = os.path.join(d, os.path.basename(args.layout))
        if os.path.abspath(lay) != os.path.abspath(args.layout):
            import shutil
            shutil.copyfile(args.layout, lay)
        serve += ["--layout", "files/" + os.path.basename(lay)]
    else:
        serve += []
    if args.port:
        serve += ["-p", str(args.port)]
    if args.no_browser:
        serve += ["-n"]
    if argv is None:
        sys.stderr.write(
            "%s floor: the viewer is not installed here, so it is not "
            "started.\n  pip install datacenter-layout-viewer, then:\n    "
            "dcviz %s\n  or load %s into any copy of the viewer, with "
            "Build from data if there is no layout.\n"
            % (PROG, " ".join(shlex.quote(a) for a in serve), path))
        return 0
    full = argv + serve
    if not args.layout:
        sys.stderr.write("%s floor: no --layout, so open Structure -> Build "
                         "from data in the viewer to read a floor plan out "
                         "of the hostnames\n" % PROG)
    if args.dry_run:
        out(" ".join(shlex.quote(a) for a in full))
        return 0
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.call(full)
    except KeyboardInterrupt:
        return 0


# ---------------------------------------------------------------------------
# compare: N runs side by side
# ---------------------------------------------------------------------------

def cmd_compare(args):
    from . import compare as comparemod
    if args.campaigns:
        return compare_campaigns(args)
    if args.study:
        return compare_study(args)
    if args.sort:
        die("--sort orders a study's runs: it goes with --study")
    if args.per:
        die("--per groups a study's rows: it goes with --study")
    refs, last, st = list(args.refs), args.last, None
    if last is not None:
        m = re.match(r"^([0-9]+)(?:@(.+))?$", last)
        if not m or int(m.group(1)) < 1:
            die("--last wants a count, or COUNT@STORE: %r" % last)
        last = int(m.group(1))
        if m.group(2):
            # --last N@STORE: the runs are that store's, and so are the
            # references that name no store of their own
            st = named_store(args, m.group(2))
            refs = [r if split_store(r)[1] else r + "@" + m.group(2)
                    for r in refs] or ["latest@" + m.group(2)]
    st = st or home_store(args)
    where = lambda ref: ref_store(args, ref)  # noqa: E731
    if qualified_name(args):
        return compare_qualified(args, st, refs, last, where)
    entries, baseline = comparemod.with_baseline(
        st, comparemod.pick(st, refs, args.group, last, where),
        args.baseline, where)
    tables = [e.load(args.table) for e in entries]
    if args.where:
        tables = [t.derive(rows=query.where(t, args.where)) for t in tables]
    key = [k.strip() for k in args.key.split(",")] if args.key else None
    res = comparemod.compare(tables, args.column, key, args.drift, args.agg,
                             baseline, peers_of(args))
    lines = compare_report(res, args)
    emit(args, comparemod.peer_table(res) if res.peers is not None
         else comparemod.wide_table(res), lines)
    return 1 if any(flags for _, _, flags in res.keys) or \
        any(flags for _, _, flags in res.peer_rows) else 0


def compare_study(args):
    """compare --study STUDY: every run of every design of a study, a row
    per run and host, with every factor's level as a column (QD-070)."""
    from . import study as studymod
    for flag, v in (("--baseline", args.baseline), ("--last", args.last),
                    ("--peers", args.peers), ("--key", args.key),
                    ("--campaigns", args.campaigns), ("--table", args.table)):
        if v:
            die("--study lines up every run of a study's designs: leave %s "
                "out" % flag)
    if args.refs:
        die("--study STUDY names what is compared: no RUN as well")
    st = home_store(args)
    cols = [c.strip() for c in (args.column or "").split(",") if c.strip()]
    s = studymod.build(st, args.study, cols, args.agg, per=args.per,
                       group=args.group)
    t = s.table
    rows = query.where(t, args.where or [])
    if args.sort:
        rows = query.sort_rows(t, rows, args.sort)
    shown = t.derive(rows=rows)
    w = width_of(args)
    one = "drive" if s.drives else "host"
    lines = ["%s compare --study %s -- %s, %s (a run on one %s each)%s%s; "
             "each response the %s of the %s's rows, blank where not "
             "measured" % (
                 PROG, s.name, plural(len(s.designs), "design"),
                 plural(len(t.rows), "row"), one,
                 (", %d shown" % len(rows)) if len(rows) != len(t.rows)
                 else "",
                 (", only %s" % sel_heading(s.sel, s.members))
                 if s.sel is not None else "", s.agg, one)]
    import textwrap
    wrap = max(40, (w or 80) - 2)

    def said(text):
        lines.extend(textwrap.wrap(text, wrap, initial_indent="  ",
                                   subsequent_indent="      ",
                                   break_on_hyphens=False))
    for d in s.designs:
        how = d.operation.replace("_", " ") or "a design"
        if d.follows.get("design"):
            how += ", following %s for %s" % (d.follows["design"],
                                             d.follows.get("response", ""))
        holds = " ".join("%s=%s" % kv for kv in d.held
                         if kv[0] in s.factors)
        said("%s: %s, %d of %s measured; varies %s%s" % (
            d.name, how, d.measured, plural(len(d.points), "point"),
            " ".join(d.varied) or "nothing",
            ("; holds " + holds) if holds else ""))
    if s.constant:
        said("held by every design: " + " ".join("%s=%s" % kv
                                                 for kv in s.constant))
    named = ", ".join("%s=%s" % (n, c) for n, c in s.responses if n != c)
    if named:
        said("the responses: %s" % named)
    for n in s.notes:
        said("note: %s" % n)
    lines.append("")
    nums = [1] + [t.index(n) for n, _ in s.responses] + [
        i for i, c in enumerate(t.columns)
        if c in s.factors and all(tablemod.to_num(v) is not None
                                  for v in t.values(c) if v.strip())]
    tl = render.render_rows(t.columns, rows, numeric=nums, width=w,
                            indent="  ")
    if tl[-1].endswith("-- use --cols or --width)"):
        # compare has no --cols: say what does narrow it
        tl[-1] = tl[-1][:-len("-- use --cols or --width)")] + \
            "-- -c fewer responses, --width, or --format csv)"
    lines.extend(tl)
    tips = [("%s compare --study %s --sort -%s" % (
        PROG, s.name, s.responses[0][0]), "the best runs first")]
    if s.drives and s.sel is None:
        tips.append(("%s compare --study %s --per model --group MODEL" % (
            PROG, s.name), "one drive model's rows, and so on: --per "
            "drive, host"))
    tips += [
        ("%s compare --study %s --format csv" % (PROG, s.name),
         "every run, every factor, for a spreadsheet"),
        ("%s web" % PROG, "the study in a browser: sort, filter, chart")]
    lines.extend(next_steps(tips))
    emit(args, shown, lines)
    return 0


def compare_campaigns(args):
    """compare --campaigns A B: two whole campaigns (or designs), every
    part of each, side by side key by key (QD-036)."""
    from . import compare as comparemod
    a, b = args.campaigns
    for flag, v in (("--baseline", args.baseline), ("--group", args.group),
                    ("--last", args.last), ("--peers", args.peers)):
        if v:
            die("--campaigns compares two campaigns as wholes: leave %s out"
                % flag)
    if args.refs:
        die("--campaigns A B names what is compared: no RUN as well")
    st = home_store(args)
    sides = []
    for name in (a, b):
        es = comparemod.campaign_runs(st, name)
        ts = [e.load(args.table) for e in es]
        if args.where:
            ts = [t.derive(rows=query.where(t, args.where)) for t in ts]
        sides.append((name, es, comparemod.stacked(ts, name)))
    key = [k.strip() for k in args.key.split(",")] if args.key else None
    res = comparemod.campaigns(sides[0][2], sides[1][2], args.column, key,
                               args.drift, args.agg)
    t = comparemod.campaign_table(res)
    w = width_of(args)
    lines = ["%s compare --campaigns -- A %s against B %s, by %s (a change: "
             "a median moved past %s%%)" % (
                 PROG, a, b, ",".join(res.key), stats.fmt_num(res.drift))]
    for lab, (name, es, tt) in zip("AB", sides):
        lines.append("  %s  %s: %s, %s, %s" % (
            lab, name, plural(len(es), "run"), plural(len(tt.rows), "row"),
            plural(len(comparemod._keys_of(tt, res.key)),
                   ",".join(res.key))))
    for n in res.notes:
        lines.append("  note  %s" % n)
    lines.append("")
    flagged = [r for r in res.rows if r[-1]]
    if flagged:
        lim = len(flagged) if args.limit == 0 else args.limit
        lines.extend(render.render_rows(t.columns, flagged[:lim], width=w,
                                        indent="  "))
        if len(flagged) > lim:
            lines.append("  ... %d more: --limit 0 lists every one"
                         % (len(flagged) - lim))
        lines.append("")
    lines.append("  %d of %s moved past %s%%, across %s" % (
        res.changed, plural(len(res.rows), "value"),
        stats.fmt_num(res.drift), plural(len(res.columns), "column")))
    for lab, ks in zip("AB", res.only_keys):
        if ks:
            lines.append("  only in %s: %s %s" % (
                lab, plural(len(ks), ",".join(res.key)),
                ", ".join(",".join(k) for k in ks[:8]) +
                (" ..." if len(ks) > 8 else "")))
    for lab, ts in zip("AB", res.tests):
        if ts:
            lines.append("  tests only in %s: %s" % (lab, ", ".join(ts[:8])
                                                      + (" ..." if len(ts) > 8
                                                         else "")))
    for lab, cs in zip("AB", res.only_cols):
        if cs:
            lines.append("  columns only in %s: %s" % (lab, ", ".join(cs[:8])
                                                        + (" ..." if len(cs)
                                                           > 8 else "")))
    lines.extend(next_steps([
        ("%s compare --campaigns %s %s -c COLUMN" % (PROG, a, b),
         "one column, every key"),
        ("%s compare --campaigns %s %s --format csv" % (PROG, a, b),
         "every value, both sides, for a spreadsheet")]))
    emit(args, t, lines)
    differ = res.changed or any(res.only_keys) or any(res.tests) or \
        any(res.only_cols) or any(r[-1] for r in res.rows)
    return 1 if differ else 0


def qualified_name(args):
    """--baseline NAME, when NAME is a qualified baseline in the store
    (which a run of that name cannot be: `qd baseline set` refuses one)."""
    from . import baseline as blmod
    ref = getattr(args, "baseline", None)
    if not ref or split_store(ref)[1]:
        return None
    return ref if blmod.exists(home_store(args), ref) else None


def compare_qualified(args, st, refs, last, where):
    """compare --baseline NAME: later runs held against a qualified
    baseline -- drift, effect size and significance per peer group."""
    from . import baseline as blmod, compare as comparemod, \
        peers as peersmod
    home = home_store(args)
    bl = blmod.load(home, args.baseline)
    if args.peers and args.peers != bl.peers:
        die("the baseline %s is %s: compare against it groups the way it "
            "was set (leave --peers out)" % (
                bl.name, "by peer group %s" % bl.peers if bl.peers
                else "of every key together, no peer group"))
    if args.key and [k.strip() for k in args.key.split(",")] != bl.key:
        die("the baseline %s matches rows on %s: compare against it does "
            "too (leave --key out)" % (bl.name, ",".join(bl.key)))
    if args.agg not in ("median", bl.agg):
        die("the baseline %s reduced each key by %s: compare against it "
            "does too (leave --agg out)" % (bl.name, bl.agg))
    if not refs and not args.group:
        refs = [bl.like] if bl.like else []
    entries = comparemod.pick(st, refs, args.group, last, where, least=1)
    # the runs it was set from are not held against it a second time
    mine = set((home.root, rid) for rid in bl.runs)
    keep = [e for e in entries if comparemod.ident(e) not in mine]
    if not keep:
        die("every run picked is one the baseline %s was set from: compare "
            "later runs against it (%s compare RUN... --baseline %s)"
            % (bl.name, PROG, bl.name))
    tables = [blmod.table_of(e, bl, args.table) for e in keep]
    if args.where:
        tables = [t.derive(rows=query.where(t, args.where)) for t in tables]
    now = peersmod.load(home, bl.peers) if bl.peers and \
        peersmod.exists(home, bl.peers) else None
    res = blmod.against(bl, keep, tables, args.column, args.drift,
                        args.alpha, now, args.min_drift)
    if len(keep) < len(entries):
        res.notes.insert(0, "%s the baseline was set from: left out" % (
            plural(len(entries) - len(keep), "run")))
    lines = qualified_report(res, args)
    emit(args, blmod.group_table(res), lines)
    return 1 if blmod.flagged(res) else 0


def qualified_report(res, args):
    from . import baseline as blmod
    w = width_of(args)
    bl = res.baseline
    lines = ["%s compare -- %s against baseline %s (%s), by %s" % (
        PROG, plural(len(res.runs), "run"), bl.name, bl.summary(),
        ",".join(bl.key)),
        "  set by %s at %s from %s%s" % (
            bl.operator or "(nobody recorded)", bl.created,
            plural(len(bl.runs), "run"), ("; " + bl.note) if bl.note
            else ""),
        "  a change: a difference of %s%% or more that the Mann-Whitney U "
        "test finds significant (Holm-adjusted p below %s; %d runs a side "
        "or more), or a median moved past %s%%" % (
            stats.fmt_num(res.min_drift), stats.fmt_num(res.alpha),
            blmod.MIN_RUNS, stats.fmt_num(res.drift))]
    for r in res.runs:
        e = r["entry"]
        cmdline = render.first_line(e.meta.get("command") or "") \
            if e is not None else ""
        lines.append("  %-4s %s  %s" % (r["label"], r["id"], cmdline))
    for n in res.notes:
        lines.append("  note  %s" % n)
    lines.append("")
    gt = blmod.group_table(res)
    show = ["column"] if len(res.columns) > 1 else []
    show += ["peers", "base_runs", "base_median", "runs", "median",
             "drift_pct", "effect", "p", "p_holm", "verdict", "flags"]
    unit = bl.units.get(res.columns[0], "") if len(res.columns) == 1 else ""
    lines.append("  %s%s, each peer group: the baseline's runs against "
                 "these" % (", ".join(res.columns),
                            " (%s)" % unit if unit else ""))
    lines.extend(render.render_table(gt.derive(columns=show), width=w,
                                     indent="  "))
    changed = [g for g in res.groups if g["flags"]]
    lines.append("")
    lines.append("  %d of %s changed" % (
        len(changed), plural(len(res.groups), "peer group" if len(
            res.columns) == 1 else "column and peer group")))
    kt = blmod.key_table(res, only_flagged=True)
    nk = len(res.keys)
    lines.append("  %d of %s moved past %s%% from the baseline's median" % (
        len(kt.rows), plural(nk, "key"), stats.fmt_num(res.drift)))
    if kt.rows:
        lim = len(kt.rows) if args.limit == 0 else args.limit
        lines.extend(render.render_rows(kt.columns, kt.rows[:lim],
                                        max_cell=48, width=w, indent="  "))
        if len(kt.rows) > lim:
            lines.append("  ... %d more: --limit 0 lists every one"
                         % (len(kt.rows) - lim))
    tips = [("%s baseline show %s" % (PROG, bl.name),
             "what the baseline holds, run by run")]
    if any(g["verdict"] == "too few runs" for g in res.groups):
        tips.append(("%s compare %s --last %d --baseline %s" % (
            PROG, bl.like or "RUN", max(blmod.MIN_RUNS, 5), bl.name),
            "enough runs for the significance test"))
    tips.append(("%s compare ... --baseline %s --format csv" % (PROG,
                                                               bl.name),
                 "the table above, for a spreadsheet"))
    lines.extend(next_steps(tips))
    return lines


def compare_report(res, args):
    from . import compare as comparemod
    w = width_of(args)
    what = res.column or "every numeric column"
    lines = ["%s compare -- %d runs, %s by %s (baseline %s; a change is a "
             "median past %s%% or a status that is not ok)" % (
                 PROG, len(res.runs), what, ",".join(res.key),
                 res.runs[res.baseline]["label"], stats.fmt_num(res.drift))]
    for r in res.runs:
        e = r["entry"]
        bits = []
        if e is not None:
            m = e.meta
            if m.get("part"):
                bits.append("part %s" % m["part"])
            if m.get("factors"):
                # as read, not as stored: args=-w 1M, not args='-w 1M'
                bits.append("factors " + storemod.shown_attrs(m["factors"]))
            bits.append(render.first_line(m.get("command") or ""))
        lines.append("  %-4s %s  %s" % (r["label"], r["id"],
                                        "  ".join(b for b in bits if b)))
    for n in res.notes:
        lines.append("  note  %s" % n)
    lines.append("")
    if res.column:
        st_t = comparemod.summary_table(res)
        show = st_t.derive(columns=["run", "hosts_ok", "n", "median", "mean",
                                    "min", "p95", "max", "change_pct"])
        unit = (" (%s)" % res.unit) if res.unit else ""
        lines.append("  %s%s" % (res.column, unit))
        lines.extend(render.render_table(show, width=w, indent="  "))
        if res.peers is not None:
            pt = comparemod.peer_table(res)
            moved = sum(1 for _, _, f in res.peer_rows if f)
            lines.append("")
            lines.append("  by peer group %s (%s): each group's median of "
                         "its %ss; %d of %s changed" % (
                             res.peers.name, res.peers.how(),
                             ",".join(res.key), moved,
                             plural(len(res.peer_rows), "group")))
            lines.extend(render.render_table(pt, width=w, indent="  "))
    elif res.columns:
        cols = ["column"] + [r["label"] for r in res.runs] + ["change_pct"]
        rows = []
        for c, meds, d in comparemod.column_changes(res):
            rows.append([c] + [comparemod.num(m) for m in meds] +
                        [("%.1f" % d) if d not in (None, float("inf"),
                                                   float("-inf")) else ""])
        lines.append("  medians")
        lines.extend(render.render_rows(cols, rows,
                                        numeric=range(1, len(cols)),
                                        width=w, indent="  "))
    flagged = [(k, v, f) for k, v, f in res.keys if f]
    lines.append("")
    lines.append("  %d of %s changed" % (len(flagged),
                                         plural(len(res.keys), "key")))
    if flagged:
        lim = len(flagged) if args.limit == 0 else args.limit
        t = comparemod.wide_table(res)
        rows = [r for r in t.rows if r[-1]][:lim]
        lines.extend(render.render_rows(t.columns, rows, max_cell=48,
                                        width=w, indent="  "))
        if len(flagged) > lim:
            lines.append("  ... %d more: --limit 0 lists every one"
                         % (len(flagged) - lim))
    tips = []
    if res.column and flagged:
        tips.append(("%s show %s --where %s" % (
            PROG, res.runs[-1]["id"], "%s=%s" % (res.key[0],
                                                flagged[0][0][0])),
            "the latest run's rows for the first key that changed"))
    if not res.column and res.columns:
        tips.append(("%s compare ... -c %s" % (PROG, res.columns[0][0]),
                     "host by host, for one column"))
    tips.append(("%s compare ... --format csv" % PROG,
                 "every key's value per run, for a spreadsheet"))
    lines.extend(next_steps(tips))
    return lines


# ---------------------------------------------------------------------------
# changes: where in a series of runs each host's level moved
# ---------------------------------------------------------------------------

CHANGE_COLUMNS = ["status", "stretch", "first_run", "last_run", "runs",
                  "median", "mad", "change_pct", "change_mads", "change",
                  "reported", "best_to_latest_pct", "outliers", "missing"]


def cmd_changes(args):
    from . import changes as chmod, compare as comparemod
    if not args.column:
        die("changes follows one column: name it with -c COL")
    if not 0 < args.p < 1:
        die("--p wants a probability between 0 and 1, not %s" % args.p)
    if args.min_change < 0:
        die("--min-change wants a percentage, 0 or more")
    refs, last, st = list(args.refs), args.last, None
    if last is not None:
        m = re.match(r"^([0-9]+)(?:@(.+))?$", last)
        if not m or int(m.group(1)) < 1:
            die("--last wants a count, or COUNT@STORE: %r" % last)
        last = int(m.group(1))
        if m.group(2):
            st = named_store(args, m.group(2))
            refs = [r if split_store(r)[1] else r + "@" + m.group(2)
                    for r in refs] or ["latest@" + m.group(2)]
    st = st or home_store(args)
    where = lambda ref: ref_store(args, ref)  # noqa: E731
    # one run named: every run like it so far, not compare's five
    if last is None and len(refs) <= 1 and not args.group:
        last = 10 ** 9
    entries = comparemod.pick(st, refs, args.group, last, where)
    tables = [e.load(args.table) for e in entries]
    if args.where:
        tables = [t.derive(rows=query.where(t, args.where)) for t in tables]
    key = [k.strip() for k in args.key.split(",")] if args.key else None
    res = comparemod.compare(tables, args.column, key, 5.0, args.agg, 0,
                             peers_of(args))
    direction = "higher" if args.higher else "lower" if args.lower else None
    rows = res.peer_rows if res.peers is not None else res.keys
    found = chmod.find([(k if isinstance(k, tuple) else (k,), vals)
                        for k, vals, _ in rows], args.p, args.permutations,
                       args.min_change, direction)
    keycols = [res.peers.name] if res.peers is not None else list(res.key)
    t = changes_table(res, found, keycols)
    emit(args, t, changes_report(res, found, keycols, direction, args))
    return 1 if any(changes_flagged(s, direction) for s in found) else 0


def changes_flagged(s, direction):
    """A finding: a change past the floor (with a direction, a regression)
    or a slide from the best stretch to the latest."""
    if direction is None:
        return bool(s.changes()) or s.gap is not None
    return any(x.word == "regression" for x in s.changes()) or \
        s.gap is not None


def _run_id(res, i):
    return res.runs[i]["id"]


def _pct_cell(d):
    return ("%.1f" % d) if d not in (None, float("inf"), float("-inf")) \
        else ""


def changes_table(res, found, keycols):
    """One row a stretch (one a series, with too few runs): the key, the
    series' status, the stretch's runs, median, MAD and count, and the
    step into it."""
    from .compare import num
    rows = []
    for s in found:
        miss = ";".join(_run_id(res, i) for i in s.missing)
        outl = ";".join(_run_id(res, i) for i in s.outliers)
        gap = _pct_cell(s.gap[2]) if s.gap is not None else ""
        if s.too_few:
            rows.append(list(s.key) + [s.status(), "", "", "",
                                       str(len(s.xs)), "", "", "", "", "",
                                       "", "", "", miss])
            continue
        for n, x in enumerate(s.stretches):
            rows.append(list(s.key) + [
                s.status(), str(n + 1), _run_id(res, x.first),
                _run_id(res, x.last), str(x.n), num(x.median), num(x.mad),
                _pct_cell(x.pct), ("%.1f" % x.mads) if x.mads is not None
                else "", x.word, "yes" if x.reported else
                ("no" if n else ""), gap, outl, miss])
    return tablemod.Table(keycols + CHANGE_COLUMNS, rows, "changes")


def changes_report(res, found, keycols, direction, args):
    from .compare import num
    from . import changes as chmod
    w = width_of(args)
    lim = None if args.limit == 0 else args.limit
    first, latest = res.runs[0], res.runs[-1]
    what = res.column + ((" (%s)" % res.unit) if res.unit else "")
    lines = ["%s changes -- %s over %s, %s" % (
        PROG, what, plural(len(res.runs), "run"),
        "each peer group of %s (the median of its %ss)" % (
            res.peers.name, ",".join(res.key)) if res.peers is not None
        else "by " + ",".join(res.key)),
        "  runs: %s (%s) .. %s (%s)" % (
            first["id"], first["created"] or "?", latest["id"],
            latest["created"] or "?"),
        "  e-divisive means, permutation test: p %s, %d permutations, "
        "seed %d; a change: a step of %s%% or more; the newest run or two "
        "can lag" % (stats.fmt_num(args.p), args.permutations, chmod.SEED,
                     stats.fmt_num(args.min_change))]
    for n in res.notes:
        lines.append("  note  %s" % n)

    def name(s):
        return ",".join(s.key)

    def runs_of(x):
        return _run_id(res, x.first) if x.first == x.last else \
            "%s..%s" % (_run_id(res, x.first), _run_id(res, x.last))

    changed = [s for s in found if s.changes()]
    lines.append("")
    lines.append("  %d of %s changed" % (
        len(changed), plural(len(found), "peer group" if res.peers is not None
                             else "key")))
    if changed:
        cols = [",".join(keycols), "change", "between", "and", "before",
                "after", "pct", "MADs"]
        rows = []
        for s in changed:
            prev = None
            for x in s.stretches:
                if prev is not None and x.reported:
                    rows.append([name(s), x.word, _run_id(res, prev.last),
                                 _run_id(res, x.first), num(prev.median),
                                 num(x.median), "%+.1f%%" % x.pct,
                                 ("%.1f" % x.mads) if x.mads is not None
                                 else ""])
                prev = x
        shown = rows if lim is None else rows[:lim]
        lines.extend(render.render_rows(cols, shown, numeric=[4, 5, 6, 7],
                                        max_cell=48, width=w, indent="  "))
        if len(rows) > len(shown):
            lines.append("  ... %d more: --limit 0 lists every one"
                         % (len(rows) - len(shown)))
    slid = [s for s in found if s.gap is not None and
            (len(s.gap[3]) > 1 or not s.gap[3][0].reported)]
    if slid:
        lines.append("")
        lines.append("  %s from the %s stretch to the latest, step by step "
                     "(asv's rule: small steps that add up)" % (
                         plural(len(slid), "slide"),
                         "best" if direction else "farthest"))
        for s in slid[:lim]:
            best, now, d, steps = s.gap
            lines.append("    %s  %+.1f%%: %s (median %s) to %s (median %s), "
                         "in %s: %s" % (
                             name(s), d, runs_of(best), num(best.median),
                             runs_of(now), num(now.median),
                             plural(len(steps), "step"),
                             ", ".join("%+.1f%% at %s" % (
                                 x.pct, _run_id(res, x.first))
                                 for x in steps)))
    few = [s for s in found if s.too_few]
    still = [s for s in found if s.status() == "no change"]
    if still:
        lines.append("")
        lines.append("  no change: %s" % _names(still, name, lim))
    if few:
        lines.append("  too few runs (under %d measured): %s" % (
            chmod.MIN_RUNS, _names(few, lambda s: "%s (%d)" % (
                name(s), len(s.xs)), lim)))
    outl = [s for s in found if s.outliers]
    if outl:
        lines.append("  outliers, not steps: %s" % _names(outl, lambda s: (
            "%s in %s" % (name(s), ", ".join(_run_id(res, i)
                                             for i in s.outliers))), lim))
    gaps = [s for s in found if s.missing]
    if gaps:
        lines.append("  not measured, left out of the series: %s" % _names(
            gaps, lambda s: "%s in %s" % (name(s), _few_runs(res, s.missing)),
            lim))
    tips = []
    if changed:
        s = changed[0]
        x = s.changes()[0]
        prev = s.stretches[s.stretches.index(x) - 1]
        tips.append(("%s diff %s %s" % (PROG, _run_id(res, prev.last),
                                        _run_id(res, x.first)),
                     "what else changed between the two runs either side"))
    tips.append(("%s changes ... --format csv" % PROG,
                 "every stretch: its runs, median, MAD and the step into it"))
    lines.extend(next_steps(tips))
    return lines


def _names(items, show, lim):
    shown = [show(s) for s in (items if lim is None else items[:lim])]
    more = len(items) - len(shown)
    return ", ".join(shown) + ((" ... %d more" % more) if more else "")


def _few_runs(res, idx):
    ids = [_run_id(res, i) for i in idx]
    return ", ".join(ids) if len(ids) <= 4 else "%s and %d more" % (
        ", ".join(ids[:3]), len(ids) - 3)


# ---------------------------------------------------------------------------
# peers and baseline: peer groups, and what good looked like
# ---------------------------------------------------------------------------

def _words(values):
    out_ = []
    for v in values or []:
        out_.extend(x.strip() for x in v.split(",") if x.strip())
    return out_


def cmd_peers(args):
    from . import peers as peersmod
    st = store_of(args)
    what = args.action
    if what == "ls":
        ps = peersmod.every(st)
        rows = [[p.name, p.kind(), p.how(),
                 str(len(p.groups())) if p.members is not None else "",
                 str(len(p.members)) if p.members is not None else "",
                 p.created, p.operator, p.note] for p in ps]
        t = tablemod.Table(["peers", "kind", "how", "groups", "hosts",
                            "created", "operator", "note"], rows, "peers")
        if not ps:
            lines = ["no peer groups in the store %s yet: %s peers define "
                     "NAME --by COLUMN makes one" % (st.shown(), PROG)]
        else:
            lines = ["%s peers -- %s in %s" % (
                PROG, plural(len(ps), "peer group"), st.shown()), ""]
            lines.extend(render.render_table(t, width=width_of(args),
                                             indent="  "))
        emit(args, t, lines)
        return 0
    if not args.name:
        die("%s peers %s NAME: which peer group?" % (PROG, what))
    if what == "define":
        return peers_define(args, st, peersmod)
    if what == "show":
        p = peersmod.load(st, args.name)
        lines = ["%s peers -- %s: %s, defined by %s at %s%s" % (
            PROG, p.name, p.how(), p.operator or "(nobody recorded)",
            p.created, ("; " + p.note) if p.note else "")]
        if args.ref:
            t = load(args, args.ref)
            groups, none = p.split(t)
            hi = peersmod.host_index(t)
            rows = []
            for g, gt in groups:
                hosts = []
                if hi is not None:
                    for r in gt.rows:
                        if r[hi] not in hosts:
                            hosts.append(r[hi])
                rows.append([g, str(len(gt.rows)), str(len(hosts)),
                             label_list(hosts, False, 6)])
            st_t = tablemod.Table(["peers", "rows", "hosts", "members"],
                                  rows, "peers")
            lines.append("  in %s: %s%s" % (
                source_name(t), plural(len(groups), "group"),
                ", %s in none" % plural(none, "row") if none else ""))
        elif p.members is not None:
            by = {}
            for h in sorted(p.members):
                by.setdefault(p.members[h], []).append(h)
            st_t = tablemod.Table(["peers", "hosts", "members"], [
                [g, str(len(by[g])), label_list(by[g], False, 6)]
                for g in p.groups()], "peers")
        else:
            st_t = tablemod.Table(["peers", "by"], [[p.name, ",".join(p.by)]],
                                  "peers")
            lines.append("  a row's group is its value of %s: name a RUN "
                         "to see the groups it makes (%s peers show %s RUN)"
                         % (",".join(p.by), PROG, p.name))
        lines.append("")
        lines.extend(render.render_table(st_t, width=width_of(args),
                                         indent="  "))
        emit(args, st_t, lines)
        return 0
    if what == "rm":
        p = peersmod.load(st, args.name)
        out("%s peers rm: %s (%s), from %s" % (PROG, p.name, p.how(),
                                               st.shown()))
        if not args.yes:
            die("nothing removed: add --yes to remove it (the store's "
                "history keeps it, and baselines set by it keep their own "
                "record)")
        peersmod.remove(st, filing.Provost(st), p.name)
        out("%s peers rm: removed %s" % (PROG, p.name))
        return 0
    die("unknown peers action %r (define, ls, show, rm)" % what)


def peers_define(args, st, peersmod):
    peersmod.check_name(args.name)
    given = [f for f, v in (("--by", args.by), ("--from", args.from_file),
                            ("--facts", args.facts)) if v]
    if len(given) != 1:
        die("define it one way: --by COLS (a column says), --from FILE "
            "(host and group), or --facts COLS (what the latest facts run "
            "says of each host)%s" % (" (got %s)" % ", ".join(given)
                                      if given else ""))
    if args.run and not (args.by or args.facts):
        die("--run goes with --by COLS: each host's COLS as that run has it")
    prov = filing.Provost(st)
    prov.require("keep the peer group")
    blank = []
    if args.from_file:
        p = peersmod.Peers(args.name, (), peersmod.from_file(args.from_file),
                           os.path.abspath(args.from_file))
    elif args.facts or args.run:
        cols = _words([args.facts or args.by])
        ref = args.run or "facts"
        t = load(args, ref)
        e = getattr(t, "entry", None)
        members, blank = peersmod.from_run(t, cols, args.name)
        if not members:
            die("no host in %s has %s measured: nothing to group" % (
                source_name(t), ",".join(cols)))
        p = peersmod.Peers(args.name, [t.colname(c) for c in cols], members,
                           shown_id(e) if e is not None else ref)
    else:
        p = peersmod.Peers(args.name, _words([args.by]))
    p.note = args.note or ""
    peersmod.define(st, prov, p, args.replace)
    lines = ["%s peers -- defined %s: %s" % (PROG, p.name, p.how())]
    if p.members is not None:
        by = {}
        for h in sorted(p.members):
            by.setdefault(p.members[h], []).append(h)
        lines.append("  %s of %s" % (plural(len(by), "group"),
                                     plural(len(p.members), "host")))
        lines.extend(render.render_rows(
            ["peers", "hosts", "members"],
            [[g, str(len(by[g])), label_list(by[g], False, 6)]
             for g in p.groups()], numeric=[1], width=width_of(args),
            indent="  "))
    if blank:
        lines.append("  %s with %s blank, in no group: %s" % (
            plural(len(blank), "host"), ",".join(p.by),
            label_list(blank, False, 8)))
    lines.extend(next_steps([
        ("%s stats latest COLUMN --peers %s" % (PROG, p.name),
         "centre and spread, peer group by peer group"),
        ("%s outliers latest COLUMN --peers %s" % (PROG, p.name),
         "each host against its own peers"),
        ("%s baseline set NAME RUN --last 5 --peers %s" % (PROG, p.name),
         "what good looks like, per peer group, for compare --baseline")]))
    sys.stdout.write(render.page(lines))
    return 0


def cmd_baseline(args):
    from . import baseline as blmod, compare as comparemod, \
        peers as peersmod
    st = store_of(args)
    what = args.action
    if what == "ls":
        bls = [blmod.load(st, n) for n in blmod.names(st)]
        t = tablemod.Table(
            ["baseline", "created", "operator", "runs", "columns", "peers",
             "note"],
            [[b.name, b.created, b.operator, str(len(b.runs)),
              ",".join(b.columns), b.peers, b.note] for b in bls],
            "baselines")
        if not bls:
            lines = ["no baselines in the store %s yet: %s baseline set NAME "
                     "RUN --last 5 makes one" % (st.shown(), PROG)]
        else:
            lines = ["%s baseline -- %s in %s" % (
                PROG, plural(len(bls), "baseline"), st.shown()), ""]
            lines.extend(render.render_table(t, width=width_of(args),
                                             indent="  "))
        emit(args, t, lines)
        return 0
    if not args.name:
        die("%s baseline %s NAME: which baseline?" % (PROG, what))
    if what == "show":
        bl = blmod.load(st, args.name)
        t = blmod.show_table(bl)
        lines = baseline_head(bl)
        lines.append("")
        lines.extend(render.render_table(t, width=width_of(args),
                                         indent="  "))
        lines.extend(next_steps([("%s compare %s --last 5 --baseline %s" % (
            PROG, bl.like or "RUN", bl.name), "later runs against it")]))
        emit(args, t, lines)
        return 0
    if what == "rm":
        bl = blmod.load(st, args.name)
        out("%s baseline rm: %s (%s), from %s" % (PROG, bl.name,
                                                  bl.summary(), st.shown()))
        if not args.yes:
            die("nothing removed: add --yes to remove it (the store's "
                "history keeps it)")
        blmod.remove(st, filing.Provost(st), bl.name)
        out("%s baseline rm: removed %s" % (PROG, bl.name))
        return 0
    if what != "set":
        die("unknown baseline action %r (set, ls, show, rm)" % what)
    return baseline_set(args, st, blmod, comparemod, peersmod)


def baseline_set(args, st, blmod, comparemod, peersmod):
    blmod.check_name(st, args.name)
    if blmod.exists(st, args.name) and not args.replace:
        old = blmod.load(st, args.name)
        die("baseline %s is set already (by %s at %s): --replace files the "
            "new one over it (the old one stays in the store's history)"
            % (old.name, old.operator or "nobody recorded", old.created))
    if args.agg in ("distinct", "first", "last", "top", "worst", "auto") or \
            args.agg not in stats.AGGS:
        die("a baseline reduces a key's repeated rows to one number: --agg "
            "median, mean, min, max, sum, stdev, range, p05..p99 or count "
            "(not %s)" % args.agg)
    if not args.refs and not args.group:
        die("set it from which runs? %s baseline set NAME RUN [RUN...], or "
            "RUN --last N, or --group CAMPAIGN" % PROG)
    prov = filing.Provost(st)
    prov.require("keep the baseline")
    if len(args.refs) == 1 and not args.last and not args.group:
        entries = [st.resolve(args.refs[0])]
    else:
        entries = comparemod.pick(st, args.refs, args.group, args.last,
                                  least=1)
    seen, uniq = set(), []
    for e in entries:
        if not hasattr(e, "captures"):
            die("%s is a whole dataset, not a run: a baseline is set from "
                "runs" % e.id)
        if e.id not in seen:
            seen.add(e.id)
            uniq.append(e)
    entries = uniq
    tables = [e.load(args.table) for e in entries]
    if args.where:
        tables = [t.derive(rows=query.where(t, args.where)) for t in tables]
    key = [k.strip() for k in args.key.split(",")] if args.key else \
        comparemod._key_for(tables, None)
    for t in tables:
        for k in key:
            t.index(k)
    cols = _words(args.column)
    if cols:
        named = []
        for c in cols:
            have = [t for t in tables if t.has(c)]
            if not have:
                die("no run of these has a column %r (columns: %s)" % (
                    c, ", ".join(tables[0].columns)))
            named.append(have[0].colname(c))
        cols = named
    else:
        cols = comparemod.common_numeric(tables)
        if not cols:
            die("the runs share no numeric column to keep: name one with -c")
    pg = peersmod.load(st, args.peers) if args.peers else None
    bl = blmod.build(args.name, entries, tables, cols, key, args.agg, pg,
                     args.note or "")
    blmod.file_baseline(st, prov, bl)
    lines = ["%s baseline -- set %s" % (PROG, bl.name)] + \
        baseline_head(bl)[1:]
    lines.append("")
    lines.extend(render.render_table(blmod.show_table(bl),
                                     width=width_of(args), indent="  "))
    if len(entries) < blmod.MIN_RUNS:
        lines.append("")
        lines.append("  from %s: compare against it can say how far a later "
                     "run drifted, but testing whether that is more than "
                     "noise takes %d runs a side (4 a side to reach p 0.03)"
                     % (plural(len(entries), "run"), blmod.MIN_RUNS))
    lines.extend(next_steps([
        ("%s compare %s --last 5 --baseline %s" % (
            PROG, bl.like or "RUN", bl.name), "later runs against it"),
        ("%s baseline show %s" % (PROG, bl.name), "what it holds")]))
    sys.stdout.write(render.page(lines))
    return 0


def baseline_head(bl):
    lines = ["%s baseline -- %s: %s, reduced by %s per %s" % (
        PROG, bl.name, bl.summary(), bl.agg, ",".join(bl.key)),
        "  set by %s at %s%s" % (bl.operator or "(nobody recorded)",
                                 bl.created, ("; " + bl.note) if bl.note
                                 else ""),
        "  from %s" % " ".join(bl.runs)]
    if bl.peers:
        lines.append("  peer group %s, %s" % (
            bl.peers, ("by " + ",".join(bl.by)) if bl.by else
            "each host's group as it was then"))
    return lines


# ---------------------------------------------------------------------------
# split: one host list into several
# ---------------------------------------------------------------------------

SPLIT_MODES = ("by", "into", "deal", "size", "random", "ab", "canary",
               "pairs", "reachable", "answers")


def split_groups(args, hs, st=None):
    from . import split as splitmod
    chosen = [m for m in SPLIT_MODES if getattr(args, "split_" + m, None)
              not in (None, False)]
    if len(chosen) != 1:
        die("say how to split, once: --by ATTR, --into N, --deal N, --size "
            "N, --random N, --ab, --canary N, --pairs, --reachable or "
            "--answers RUN%s" % (" (got %s)" % ", ".join(
                "--" + c for c in chosen) if chosen else ""))
    m = chosen[0]
    if m == "by":
        return splitmod.by_attr(hs, args.split_by), "by %s" % args.split_by
    if m in ("into", "deal"):
        n = getattr(args, "split_" + m)
        return splitmod.into(hs, n, deal=(m == "deal")), \
            "%d shards%s" % (n, ", dealt" if m == "deal" else "")
    if m == "size":
        return splitmod.waves(hs, args.split_size), \
            "waves of %d" % args.split_size
    if m == "random":
        return splitmod.at_random(hs, args.split_random, args.seed,
                                  args.stratify), \
            "%d at random%s%s" % (args.split_random,
                                  " by " + args.stratify if args.stratify
                                  else "", ", seed %s" % args.seed
                                  if args.seed is not None else "")
    if m == "ab":
        return splitmod.ab(hs, args.seed, args.stratify), "A/B halves"
    if m == "canary":
        return splitmod.canary(hs, args.split_canary), \
            "canary of %d" % args.split_canary
    if m == "pairs":
        return splitmod.pairs(hs, args.ring), "pairs" + (
            " in a ring" if args.ring else "")
    if m == "reachable":
        return splitmod.reachable(hs, tools.find_tool("reachable")), \
            "reachable or not"
    e = (st or store_of(args)).resolve(args.split_answers)
    return splitmod.by_answers(hs, e), "by answer in %s" % e.id


def hosts_of_run(e):
    from .hosts import parse_host_token
    t = e.load("hosts")
    out = []
    for r in t.rows:
        name = r[t.index("host")]
        addr = r[t.index("addr")] if t.has("addr") and \
            r[t.index("addr")] else ""
        attrs = [(c, r[t.index(c)]) for c in t.columns[1:]
                 if c not in ("addr", "pass", "ts", "status", "rc",
                              "duration_s", "bytes", "error", "stderr",
                              "preamble", "capture") and r[t.index(c)]]
        if not any(h.name == name for h in out):
            out.append(parse_host_token("%s=%s" % (name, addr) if addr
                                        else name, attrs))
    return out


def any_hosts_given(args):
    return bool(args.servers or args.server or args.layout or
                env("SERVERS") or os.path.isfile("hosts.txt") or
                os.path.isfile("servers.txt"))


def cmd_split(args):
    from . import split as splitmod
    st = None
    if args.split_answers and not any_hosts_given(args):
        st = store_of(args)
        hs = hosts_of_run(st.resolve(args.split_answers))
    else:
        hs = collect(args, local=False)
    groups, how = split_groups(args, hs, st)
    fmt = args.format or "text"
    if fmt != "text":
        t = splitmod.as_table(groups)
        emit(args, t, [])
        return 0
    paths = []
    if args.out:
        paths = splitmod.write_lists(groups, args.out, args.prefix or "",
                                     how, plain=args.plain)
    lines = ["%s split -- %s into %s, %s" % (
        PROG, plural(len(hs), "host"), plural(len(groups), "list"), how)]
    rows = []
    for i, (g, members) in enumerate(groups):
        names = [h.name for h in members]
        rows.append([g, str(len(members)), paths[i] if paths else "",
                     label_list(names, False, 6)])
    lines.extend(render.render_rows(["list", "hosts", "file", "members"],
                                    rows, numeric=[1], max_cell=60,
                                    width=width_of(args), indent="  "))
    empty = [g for g, members in groups if not members]
    if empty:
        lines.append("  (empty: %s)" % ", ".join(empty))
    tips = []
    if paths:
        tips.append(("%s run -s %s -- ..." % (PROG, paths[0]),
                     "one list at a time"))
        tips.append(("%s campaign new NAME -s ... %s -- ..." % (
            PROG, split_flag(args)), "every list in turn, progress kept"))
    else:
        tips.append(("%s split ... --out lists/" % PROG,
                     "write each list to a file"))
    lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    return 0


def split_flag(args):
    for m in SPLIT_MODES:
        v = getattr(args, "split_" + m, None)
        if v not in (None, False):
            return "--%s" % m if v is True else "--%s %s" % (m, v)
    return ""


# ---------------------------------------------------------------------------
# probe: the catalogue
# ---------------------------------------------------------------------------

def cmd_probe(args):
    from . import probes
    if args.names and args.names[0] in ("add", "rm"):
        return probe_saved(args, probes)
    if args.command is not None:
        die("a command after -- is for `%s probe add NAME -- COMMAND`; a "
            "probe is asked for by name" % PROG)
    for flag, on in (("--note", args.note is not None),
                     ("--replace", args.replace)):
        if on:
            die("%s is for `%s probe add`" % (flag, PROG))
    if not args.names:
        return probe_catalogue(args, probes)
    names = probes.expand(args.names)
    missing = []
    for n in names:
        ok, where = probes.available(probes.get(n))
        if not ok:
            missing.append("%s (%s)" % (n, where))
    if missing:
        die("not available here: %s" % "; ".join(missing))
    return run_probes(args, names)[0]


def run_probes(args, names, say=True):
    """Ask the fleet the probes `names` (expanded, every one available
    here): those run on the hosts all together, each filed as a run of
    its own name, then the tools that drive the fleet themselves.  say:
    print each run's report, as qd probe does (qd survey prints its own).
    Returns (worst exit status, {name: Job} for the runs on the hosts)."""
    from . import probes
    hs = collect(args)
    check_limit(args, hs)
    # a saved probe is not one qd ships: its command answers to the
    # mutation guard and the allow-list as `qd run`'s does, and before any
    # probe runs, so a refusal leaves nothing half done
    pol = policy_of(args)
    for n in names:
        p = probes.get(n)
        if probes.is_saved(p):
            check_danger(p[2], args.yes, again="%s probe %s --yes ...   "
                         "(your probe %s runs: %s)" % (PROG, n, n, p[2]))
            policymod.check(pol, p[2], "probe", len(hs), False, args.sudo)
    worst = 0
    done = {}
    # the probes run on the hosts: (name, what, command, stdin, saved)
    on_hosts = []
    for n in names:
        name, kind, how, what, needs = probes.get(n)
        if kind == "script":
            # sent to `python3 -` on stdin, as why-slow --ssh sends itself:
            # one connection per host, and nothing written there to clean
            # up -- not a push, a chmod, a run and a removal
            command = probes.script_command(how, " ".join(
                ["python3", "-"] + [shlex.quote(a) for a in how[1]]))
            on_hosts.append((name, what, command,
                             probes.script_path(how[0]), False))
        elif kind == "command":
            on_hosts.append((name, what, how, None, False))
        elif kind == "saved":
            on_hosts.append((name, what or how, how, None, True))
    # qd's own run together; a saved probe is filed as `qd run --name NAME
    # -- COMMAND` files it, a run of its own with no tool
    ours = [o for o in on_hosts if not o[4]]
    together = len(ours) > 1 and args.count == 1 and not args.every \
        and not args.dry_run and not args.no_store
    jobs = {}
    if together:
        for o, job in zip(ours, fleet_runs_together(args, hs, [
                (name, command, stdin)
                for name, _, command, stdin, _ in ours],
                extra={"tool": "probe"})):
            jobs[o[0]] = job
    for name, _, command, stdin, saved in on_hosts:
        if name in jobs:
            continue
        jobs[name] = fleet_run(
            args, hs, command, name, stdin=stdin,
            extra={"notes": "your probe %s" % name} if saved
            else {"tool": "probe"})
    for name, what, _, _, _ in on_hosts:
        job = jobs[name]
        if job is None:
            continue
        done[name] = job
        if say:
            report_run(args, what, hs, job, title="%s probe %s" % (PROG,
                                                                   name),
                       probe=name)
        worst = max(worst, job.rc)
    # tools drive the fleet themselves, from here, one after another
    for n in names:
        name, kind, how, what, needs = probes.get(n)
        if kind == "tool":
            if via_of(args) != "ssh":
                warn("probe %s runs %s, which reaches the hosts over ssh "
                     "itself: --via %s does not apply to it"
                     % (name, how[0], via_of(args)))
            worst = max(worst, probe_tool(args, name, how, hs))
    return worst, done


def probe_catalogue(args, probes):
    """`qd probe`: qd's own, and the user's beside them, each saved
    probe's command in full so nobody runs one blind."""
    rows = []
    for name, kind, how, what, needs in probes.CATALOGUE:
        ok, where = probes.available((name, kind, how, what, needs))
        rows.append([name, kind, "yes" if ok else "no: " + where, what])
    mine = probes.load_saved()
    for n in sorted(mine):
        shadow = n in probes.NAMES or n in probes.GROUPS
        rows.append([n, "yours", "no: qd ships a probe of that name"
                     if shadow else "yes",
                     mine[n].get("note") or "(no note: its command is "
                     "below)"])
    lines = ["%s probe -- what to ask a fleet, by name" % PROG, ""]
    lines.extend(render.render_rows(["probe", "kind", "here", "what"],
                                    rows, max_cell=70,
                                    width=width_of(args), indent="  "))
    lines.append("")
    lines.append("  groups: " + "; ".join(
        "%s = %s" % (g, " ".join(ms))
        for g, ms in sorted(probes.GROUPS.items())))
    if mine:
        lines.append("")
        lines.append("  yours, from %s (run as `%s run --name NAME -- "
                     "COMMAND` runs them):" % (
                         storemod.tilde(probes.saved_path()), PROG))
        w = max(len(n) for n in mine)
        for n in sorted(mine):
            lines.append("    %-*s  %s" % (w, n, mine[n]["command"]))
    tips = [
        ("%s probe facts -s hosts.txt" % PROG,
         "two hundred readings per host, from why-slow"),
        ("%s probe inventory -s hosts.txt" % PROG,
         "what every host is: os, disks, mounts, NUMA, GPUs, packages"),
        ("%s compare facts -c cpu.busy_pct --last 5" % PROG,
         "the same probe over time")]
    if not mine:
        tips.append(("%s probe add NAME -- COMMAND" % PROG,
                     "a command of yours, asked for by name"))
    lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    return 0


def probe_saved(args, probes):
    """`qd probe add NAME [--note TEXT] [--replace] -- COMMAND` and `qd
    probe rm NAME...`: the user's own probes, in probes.json beside qd's
    config.json -- never in a store (QD-054)."""
    act, words = args.names[0], args.names[1:]
    if act == "add":
        if len(words) != 1:
            die("usage: %s probe add NAME [--note TEXT] [--replace] -- "
                "COMMAND" % PROG)
        command = " ".join(strip_dashes(args.command or []))
        entry, old = probes.add_saved(words[0], command, args.note,
                                      args.replace)
        out("%s probe %s: %s %s" % (
            PROG, words[0], "replaced, now" if old else "saved:",
            entry["command"]))
        out("  kept in %s, not in a store; run it with `%s probe %s -s "
            "hosts.txt`" % (storemod.tilde(probes.saved_path()), PROG,
                            words[0]))
        if any(re.search(pat, command) for pat, _ in DANGER):
            warn("it looks like something the mutation guard stops: every "
                 "run of it needs --yes")
        return 0
    if args.command is not None or args.note is not None or args.replace:
        die("usage: %s probe rm NAME..." % PROG)
    if not words:
        die("usage: %s probe rm NAME..." % PROG)
    for n, d in probes.rm_saved(words):
        out("%s probe %s: removed (it ran: %s)" % (PROG, n, d["command"]))
    return 0


def probe_tool(args, name, how, hs):
    """A probe that is a tool driving the fleet itself: run here with a
    host file made for it, and read back as `qd do` reads it."""
    tool, words = how
    st = store_of(args)
    prov = filing.Provost(st)
    prov.require("keep what it finds")
    work = tempfile.mkdtemp(prefix="qd-probe-")
    try:
        hosts_file = os.path.join(work, "hosts.txt")
        plain = tool not in tools.READS_ATTRIBUTES
        write_text(hosts_file, "".join(h.token(plain=plain) + "\n"
                                       for h in hs))
        cmd = [tool] + [w.replace("{hosts}", hosts_file).replace(
            "{out}", os.path.join(work, name + ".tsv")) for w in words]
        cmd = resolve_argv(cmd)
        ns = argparse.Namespace(**dict(vars(args), no_import=False,
                                       import_=None))
        cmdline = " ".join(shlex.quote(a) for a in [tool] + words)
        return _do(ns, cmd, st, prov, tool, name, cmdline, work)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# campaign: a system in parts, muster keeping count
# ---------------------------------------------------------------------------

def cmd_store(args):
    """Named stores: qd store [ls|new|use|rename|rm|clear|export|
    import]."""
    from . import stores
    act = args.action or "ls"
    words = list(args.words or [])

    def want(n, usage):
        if len(words) != n:
            die("usage: %s store %s" % (PROG, usage))

    if act == "ls":
        want(0, "ls")
        cfg = stores.load()
        try:
            path, name, how = stores.choose(args.store, quiet=True,
                                            fetch=False)
        except QdError as exc:
            # a bad --store or QD_STORE is no reason not to list the stores
            path, name, how = None, None, str(exc)
        rows = []
        for n in sorted(cfg["stores"]):
            p = cfg["stores"][n]
            runs = stores.run_count(p)
            spec = stores.remote_spec(n, cfg)
            where = ("%s   (a copy, fetched %s)" % (
                spec, stores.ago(stores.copy_age(p)))) if spec else \
                storemod.tilde(p) + ("" if os.path.isdir(p)
                                     else "   (not there)")
            rows.append(["*" if n == cfg.get("active") else "", n,
                         "" if runs is None else str(runs), where])
        lines = ["%s store -- %s" % (PROG, plural(len(rows), "named store"))]
        if rows:
            lines.append("")
            lines.extend(render.render_rows(["", "store", "runs", "path"],
                                            rows, numeric=[2],
                                            width=width_of(args),
                                            indent="  "))
        lines.append("")
        why = {"--store": "--store", "QD_STORE": "QD_STORE",
               "provost": "provost's PROVOST_WORKSPACE or controlled "
                          "directory", "active": "the active store",
               "default": "provost's default: no store is active"}
        if path is None:
            lines.append("  in use here: none -- %s" % how)
        else:
            lines.append("  in use here: %s%s  (%s)" % (
                name + " = " if name else "", storemod.tilde(path),
                why[how]))
        if how in ("--store", "QD_STORE", "provost") and cfg.get("active"):
            lines.append("  which goes before the active store, %s"
                         % cfg["active"])
        lines.extend(next_steps([
            ("%s store new NAME" % PROG, "a store of its own, in %s"
             % storemod.tilde(stores.data_root())),
            ("%s store use NAME" % PROG, "the store commands use from now on"),
            ("%s store export NAME FILE" % PROG,
             "one archive: its history, its answers, a manifest")]))
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    if act == "new":
        want(1, "new NAME [--path DIR | --remote HOST:PATH]")
        name = stores.check_name(words[0])
        cfg = stores.load()
        if name in cfg["stores"]:
            die("there is a store named %s already (%s)"
                % (name, storemod.tilde(cfg["stores"][name])))
        if args.remote:
            return new_remote(args, stores, cfg, name)
        path = os.path.abspath(os.path.expanduser(args.path)) if args.path \
            else os.path.join(stores.data_root(), name)
        if os.path.isdir(path) and os.listdir(path) \
                and not stores.is_store(path):
            die("%s holds files that are not a provost store: a store goes "
                "in an empty directory, or one that is a store already"
                % storemod.tilde(path))
        adopted = stores.is_store(path)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            die("cannot make %s: %s" % (path, exc))
        cfg["stores"][name] = path
        stores.save(cfg)
        out("%s store: %s = %s%s" % (PROG, name, storemod.tilde(path),
                                     "  (a store already: registered as it "
                                     "is)" if adopted else ""))
        if cfg.get("active") != name:
            out("  %s store use %s   makes it the store commands use"
                % (PROG, name))
        return 0
    if act == "use":
        want(1, "use NAME")
        cfg = stores.load()
        stores.registered(words[0], cfg)
        cfg["active"] = words[0]
        stores.save(cfg)
        out("%s store: %s is the active store (%s)" % (
            PROG, words[0], storemod.tilde(cfg["stores"][words[0]])))
        for var in ("QD_STORE", "PROVOST_WORKSPACE"):
            if os.environ.get(var):
                warn("%s is set in this shell, and goes before it" % var)
        return 0
    if act == "rename":
        want(2, "rename OLD NEW")
        old_name, new_name = words[0], stores.check_name(words[1])
        cfg = stores.load()
        path = stores.registered(old_name, cfg)
        if new_name in cfg["stores"]:
            die("there is a store named %s already" % new_name)
        new_path = path
        managed = os.path.join(stores.data_root(), old_name)
        if stores.remote_spec(old_name, cfg):
            managed = os.path.join(stores.remotes_root(), old_name)
            cfg["remotes"][new_name] = cfg["remotes"].pop(old_name)
        if os.path.abspath(path) == os.path.abspath(managed) \
                and os.path.isdir(path):
            # a store qd made moves with its name; one registered by --path
            # stays where it was put
            new_path = os.path.join(os.path.dirname(managed), new_name)
            if os.path.exists(new_path):
                die("%s is there already" % storemod.tilde(new_path))
            lock, owner = stores.hold_lock(path, "rename it")
            try:
                os.rename(path, new_path)
            except OSError as exc:
                stores.let_go(lock, owner)
                die("cannot move %s: %s" % (path, exc))
            stores.let_go(os.path.join(new_path, ".lock"), owner)
        del cfg["stores"][old_name]
        cfg["stores"][new_name] = new_path
        if cfg.get("active") == old_name:
            cfg["active"] = new_name
        stores.save(cfg)
        out("%s store: %s is now %s (%s)" % (PROG, old_name, new_name,
                                             storemod.tilde(new_path)))
        return 0
    if act == "rm":
        want(1, "rm NAME [--delete]")
        name = words[0]
        cfg = stores.load()
        path = stores.registered(name, cfg)
        spec = stores.remote_spec(name, cfg)
        if spec:
            # a copy is a cache: it goes, and the store it copies stays
            shutil.rmtree(path, ignore_errors=True)
            del cfg["stores"][name]
            del cfg["remotes"][name]
            if cfg.get("active") == name:
                cfg["active"] = None
            stores.save(cfg)
            out("%s store: %s forgotten, and its copy here deleted; the store "
                "on %s is as it was" % (PROG, name, stores.remote_host(spec)))
            return 0
        deleted = False
        if args.delete and os.path.isdir(path):
            if os.listdir(path) and not stores.is_store(path):
                die("%s holds files that are not a provost store: not "
                    "deleted (it is still registered)" % storemod.tilde(path))
            stores.hold_lock(path, "delete it")
            try:
                shutil.rmtree(path)
            except OSError as exc:
                die("could not delete all of %s: %s (it is still "
                    "registered)" % (storemod.tilde(path), exc))
            deleted = True
        del cfg["stores"][name]
        was_active = cfg.get("active") == name
        if was_active:
            cfg["active"] = None
        stores.save(cfg)
        out("%s store: %s %s%s" % (
            PROG, name, "deleted, with " + storemod.tilde(path)
            if deleted else "forgotten; " + (
                storemod.tilde(path) + " was not there" if args.delete
                else "its files stay in " + storemod.tilde(path)),
            "" if not was_active else
            "\n  no store is active now: %s store use NAME picks one" % PROG))
        return 0
    if act == "export":
        if len(words) not in (1, 2):
            die("usage: %s store export [NAME] FILE" % PROG)
        if len(words) == 2:
            path, name = stores.resolve(words[0])
            stores.ready(path, name)
        else:
            path, name, _ = stores.choose(args.store)
        name = name or os.path.basename(path.rstrip("/")).lstrip(".") \
            or "store"
        if not stores.NAME_RE.match(name):
            name = "store"
        m = stores.export(path, name, words[-1])
        kept = len(m.get("artifacts") or {})
        out("%s store export: %s -> %s  (%s, %s, %s%s, store format %d, "
            "%s bytes)" % (PROG, name, words[-1],
                           plural(m["runs"], "run"),
                           plural(m["captures"], "capture"),
                           plural(len(m["files"]), "file"),
                           (", " + plural(kept, "kept input")) if kept
                           else "",
                           m["store_format"],
                           "{:,}".format(os.path.getsize(words[-1]))))
        for cid in m.get("artifacts_missing") or []:
            warn("store export: %s was truncated, and its whole input is "
                 "not beside the store (%s): the archive has only the part "
                 "provost parsed" % (cid, storemod.Store(path)
                                     .kept_input(cid)[1]))
        return 0
    if act == "import":
        want(1, "import FILE [--as NAME]")
        if not os.path.isfile(words[0]):
            die("no such file: %s" % words[0])
        name, dest, m = stores.import_(words[0], args.as_name)
        kept = len(m.get("artifacts") or {})
        out("%s store import: %s = %s  (%s, %s, store format %d, exported "
            "%s by qd %s)" % (PROG, name, storemod.tilde(dest),
                              plural(m.get("runs", 0), "run"),
                              plural(len(m["files"]), "file"),
                              m["store_format"], m.get("exported", "?"),
                              m.get("qd", "?")))
        if kept:
            out("  %s, kept whole beside it: %s" % (
                plural(kept, "truncated capture's input", "truncated "
                       "captures' inputs"),
                storemod.tilde(dest + ".artifacts")))
        out("  %s store use %s   to make it the store commands use"
            % (PROG, name))
        return 0
    if act == "clear":
        if len(words) > 1:
            die("usage: %s store clear [NAME] [--yes]" % PROG)
        if words:
            path, name = stores.resolve(words[0])
        else:
            path, name, _ = stores.choose(args.store, fetch=False)
        stores.refuse_writes(path, "clear", name)
        st = storemod.Store(path)
        label = "%s (%s)" % (name, st.shown()) if name else st.shown()
        names = st.dataset_names() if st.exists() else []
        caps = st.capture_ids()
        if not names and not caps:
            out("%s store clear: %s is empty already" % (PROG, label))
            return 0
        out("%s store clear: %s holds %s, %s and %s: every one goes, qd's "
            "or not" % (PROG, label, plural(len(st.entries()), "run"),
                        plural(len(names), "dataset"),
                        plural(len(caps), "capture")))
        if not args.yes:
            die("nothing deleted: add --yes to clear it.  Its history stays "
                "(git -C %s log); for a store with none, %s store rm NAME "
                "--delete, then %s store new NAME" % (st.shown(), PROG, PROG))
        prov = filing.Provost(st)
        if names:
            prov.rm_datasets(names)
        st.reset()
        left = st.capture_ids()
        if left and prov.can_rm_captures():
            # captures that filed into no dataset (none that provost writes
            # today), so the store is as empty as a new one
            prov.rm_captures(left)
            left = []
        out("%s store clear: %s is empty%s; its history keeps what it held "
            "(git -C %s log)" % (PROG, label, (" but for %s that fed no "
                                              "dataset" % plural(len(left),
                                                                 "capture"))
                                 if left else "", st.shown()))
        return 0
    die("qd store: no such action %r" % act)



# qd's own records: a run is deleted from them, never one of them whole
OWN_DATASETS = (storemod.RUNS, storemod.HOSTS, "qd.campaigns", "qd.designs",
                "qd.peers", "qd.baselines")


def cmd_rm(args):
    """qd rm RUN...: delete runs -- their answers, their tables, their rows
    in qd.runs and qd.hosts -- and ds:NAME datasets, through provost."""
    for ref in args.refs:
        if split_store(ref)[1]:
            die("%s rm deletes from --store, not from REF@STORE: %s rm %s "
                "--store %s" % (PROG, PROG, split_store(ref)[0],
                                split_store(ref)[1]))
    st = store_of(args)
    if not st.exists():
        die("no store at %s yet: nothing to delete" % st.shown())
    runs, datasets = [], []
    for ref in args.refs:
        e = st.resolve(ref)
        if isinstance(e, storemod.Dataset):
            if re.sub(r"\.v\d+$", "", e.name) in OWN_DATASETS:
                die("%s is qd's own record, for every run: `%s rm RUN` "
                    "deletes a run from it, `%s store clear` empties the "
                    "store" % (e.id, PROG, PROG))
            if e.name not in datasets:
                datasets.append(e.name)
        elif e.id not in [r.id for r in runs]:
            runs.append(e)
    ids = set(r.id for r in runs)
    holders = st.own_holders() if runs else {}
    caps, rows = [], []
    for e in runs:
        mine = st.all_run_captures(e)
        for c in mine:
            others = sorted(r for r in holders.get(c, set()) - ids if r)
            if others:
                die("capture %s holds %s's rows as well as %s's: delete them "
                    "together (%s rm %s %s)" % (c, others[0], e.id, PROG,
                                                e.id, " ".join(others)))
        caps.extend(c for c in mine if c not in caps)
        rows.append([e.id, e.meta.get("kind", ""), e.name, e.summary(),
                     plural(len(mine), "capture")])
    for n in datasets:
        rows.append(["ds:" + n, "dataset", "", plural(
            storemod.Dataset(st, n).row_count(), "row"),
            "every run's rows in it"])
    what = " and ".join(x for x in (
        plural(len(runs), "run") if runs else "",
        plural(len(datasets), "dataset") if datasets else "") if x)
    out("%s rm: %s, from %s" % (PROG, what, st.shown()))
    out("\n".join(render.render_rows(["", "kind", "name", "size", "goes"],
                                     rows, width=width_of(args),
                                     indent="  ")))
    if not args.yes:
        die("nothing deleted: add --yes to delete %s (one commit in the "
            "store's history)" % ("it" if len(rows) == 1 else "them"))
    prov = filing.Provost(st)
    if caps:
        prov.rm_captures(caps)
    st.reset()
    # a dataset its runs' captures were all of is gone with them already
    left = [n for n in datasets if st.has_dataset(n)]
    if left:
        prov.rm_datasets(left)
    done = " and ".join(x for x in (
        "%s (%s)" % (plural(len(runs), "run"), plural(len(caps), "capture"))
        if runs else "", plural(len(datasets), "dataset") if datasets
        else "") if x)
    out("%s rm: deleted %s; the store's history keeps %s: git -C %s log"
        % (PROG, done, "it" if len(rows) == 1 else "them", st.shown()))
    st.reset()
    campaigns = set(r.get("campaign") for r in st._read_own("qd.campaigns"))
    designs = set(r.get("design") for r in st._read_own("qd.designs"))
    for e in runs:
        g, part = e.meta.get("group"), e.meta.get("part")
        if g and part and g in campaigns:
            out("  %s was part %s of campaign %s: %s campaign retry %s %s "
                "runs it again" % (e.id, part, g, PROG, g, part))
        elif g and part and g in designs:
            out("  %s was point %s of design %s: %s doe status %s shows "
                "what is left to run" % (e.id, part, g, PROG, g))
    return 0


def new_remote(args, stores, cfg, name):
    """qd store new NAME --remote [USER@]HOST:PATH: registered, and its
    copy made now, so that a store that cannot be reached is said at once.
    """
    if args.path:
        die("a store is here (--path) or on another machine (--remote), "
            "not both")
    spec = stores.check_remote(args.remote)
    path = os.path.join(stores.remotes_root(), name)
    # nothing but an old copy of a store by this name, which is a cache
    shutil.rmtree(path, ignore_errors=True)
    err = stores.fetch(spec, path)
    if err:
        die(err)
    if not stores.is_store(path):
        shutil.rmtree(path, ignore_errors=True)
        die("%s is a git repository, but not a provost store" % spec)
    cfg["stores"][name] = path
    cfg.setdefault("remotes", {})[name] = spec
    stores.save(cfg)
    runs = stores.run_count(path)
    out("%s store: %s = %s  (a copy here, fetched now: %s)" % (
        PROG, name, spec, plural(runs or 0, "run")))
    out("  read over ssh: %s log --store %s, %s web --store %s; nothing "
        "files into it" % (PROG, name, PROG, name))
    if cfg.get("active") != name:
        out("  %s store use %s   makes it the store commands use"
            % (PROG, name))
    return 0


def cmd_campaign(args):
    from . import campaign as camp
    st = store_of(args)
    what = args.action
    if getattr(args, "rerun", None) and what != "new":
        die("--rerun picks a run's hosts for a new run or a new campaign; "
            "a campaign's own parts run again with `%s campaign retry`"
            % PROG)
    if what == "ls":
        cs = camp.load_all(st)
        if not cs:
            out("no campaigns in the store %s yet: %s campaign new NAME ..."
                % (st.shown(), PROG))
            return 0
        rows = []
        for name in sorted(cs):
            c = cs[name]
            summ, _ = camp.describe(st, c)
            rows.append([name, str(len(c.parts)),
                         "%s/%s" % (summ.get("done", "?"),
                                    summ.get("total", len(c.parts))),
                         c.split, c.command[:50]])
        sys.stdout.write(render.page(render.render_rows(
            ["campaign", "parts", "done", "split", "command"], rows,
            numeric=[1], width=width_of(args))))
        return 0
    if not args.name:
        die("which campaign? %s campaign %s NAME" % (PROG, what))
    if what == "new":
        cmd = strip_dashes(args.command)
        if not cmd:
            die("a campaign runs a command: %s campaign new NAME -s hosts "
                "--by rack -- COMMAND" % PROG)
        command = " ".join(cmd)
        check_danger(command, args.yes, "campaign new")
        prov = filing.Provost(st)
        prov.require("keep the campaign")
        if args.name in camp.load_all(st):
            die("there is a campaign %s already (`%s campaign status %s`)"
                % (args.name, PROG, args.name))
        hs = collect(args, local=False)
        groups, how = split_groups(args, hs, st)
        groups = [(g, members) for g, members in groups if members]
        pool = os.path.abspath(args.pool) if args.pool else \
            camp.default_pool(args.name)
        pace = campaign_pacing(args)
        check_campaign_power(pace, [h for _, m in groups for h in m])
        camp.define(st, prov, args.name, groups, command, how, pool, pace)
        lines = ["%s campaign -- %s: %s, %s, %s" % (
            PROG, args.name, plural(len(groups), "part"),
            plural(sum(len(m) for _, m in groups), "host"), how),
            "  pool     %s (muster's: `muster status --pool %s`)"
            % (pool, pool)] + pacing_lines(pace)
        lines.extend(next_steps([
            ("%s campaign run %s" % (PROG, args.name),
             "every part in turn (--parts N for some)"),
            ("%s campaign run %s   (in another terminal)" % (PROG, args.name),
             "a second worker: muster never hands out a part twice")]))
        sys.stdout.write(render.page(lines))
        return 0
    c = camp.load(st, args.name)
    if what == "status":
        summ, rows = camp.describe(st, c)
        lines = ["%s campaign -- %s: %s, %s" % (
            PROG, c.name, plural(len(c.parts), "part"), c.split),
            "  command  %s" % c.command] + pacing_lines(
                {"max_per": c.max_per, "ramp": c.ramp,
                 "window": c.window, "max_watts": c.max_watts,
                 "watts": c.watts}) + [
            "  PROGRESS   " + camp.progress(c, summ), ""]
        t = tablemod.Table(camp.STATUS_COLUMNS, rows, "parts")
        lines.extend(render.render_table(t, width=width_of(args),
                                         indent="  "))
        failed = [r[0] for r in rows if r[6] == "hosts failed"]
        tips = []
        if summ and summ.get("available", "0") not in ("0", ""):
            tips.append(("%s campaign run %s" % (PROG, c.name),
                         "carry on: %s left" % summ["available"]))
        if failed:
            tips.append(("%s campaign retry %s" % (PROG, c.name),
                         "run the %s that had failures again"
                         % plural(len(failed), "part")))
        tips.append(("%s compare --group %s -c COLUMN" % (PROG, c.name),
                     "the parts side by side"))
        lines.extend(next_steps(tips))
        if (args.format or "text") != "text":
            emit(args, t, [])
        else:
            sys.stdout.write(render.page(lines))
        return 0
    if what == "retry":
        parts = camp.retry(c, st, args.parts_named)
        out("%s campaign -- %s: %s back in the pool%s" % (
            PROG, c.name, plural(len(parts), "part"),
            (": " + ", ".join(parts)) if parts else
            " (none had failures)"))
        return 0
    if what == "estimate":
        return campaign_estimate(args, st, c)
    if what != "run":
        die("unknown campaign action %r (new, run, status, retry, ls, "
            "estimate)" % what)
    if args.dry_run:
        # the time it would take first (QD-035), then what each part runs
        campaign_estimate(args, st, c, head_only=True)
        # what a run would do, part by part -- nothing taken from the pool,
        # so nothing is marked done
        states, _ = camp.pool_states(c, quiet=True)
        shown = 0
        for part, hs in c.parts:
            if states and states.get(part) != "available":
                continue
            if args.parts and shown >= args.parts:
                break
            out("# part %s" % part)
            fleet_run(args, hs, c.command, c.name,
                      context=[("campaign", c.name), ("part", part)],
                      extra={"group": c.name, "part": part})
            shown += 1
        return 0
    filing.Provost(st).require("keep the parts")
    pace = campaign_pacing(args, c)
    check_campaign_power(pace, [h for _, hs in c.parts for h in hs])
    windows = pacing.parse_windows([pace["window"]] if pace["window"]
                                   else [])
    args._gate = campaign_gate(pace)
    for ln in pacing_lines(pace):
        out(ln.strip())
    done, worst = 0, 0
    limit = args.parts or 10 ** 9
    while done < limit:
        now = local_now()
        if not pacing.in_window(windows, now):
            nxt = pacing.next_open(windows, now)
            out("%s campaign %s -- outside its windows (%s): no part "
                "started; the next opens %s" % (
                    PROG, c.name, pacing.windows_text(windows),
                    nxt.strftime("%a %Y-%m-%d %H:%M") if nxt else "never"))
            break
        part, held = camp.take(c, args.lease)
        if part is None:
            break
        try:
            hs = c.hosts(part)
            job = fleet_run(args, hs, c.command, c.name,
                            context=[("campaign", c.name), ("part", part)],
                            extra={"group": c.name, "part": part})
        except BaseException:
            camp.finish(c, held, done=False)   # back in the pool
            raise
        camp.finish(c, held, done=True)
        done += 1
        if job is None:
            continue
        worst = max(worst, job.rc)
        h = outcome_counts(job.last)
        out("%s campaign %s -- part %s: %d/%d ok  (%s)" % (
            PROG, c.name, part, h.get(fleet.OK, 0), len(hs), job.entry.id
            if job.entry else "not kept"))
    st.reset()
    summ, _ = camp.describe(st, c)
    out("PROGRESS   " + camp.progress(c, summ))
    if not done and pacing.in_window(windows, local_now()):
        out("  nothing was left to take: `%s campaign status %s`"
            % (PROG, c.name))
    return worst


def campaign_estimate(args, st, c, head_only=False):
    """campaign estimate NAME: wall time, windows, and the load on the
    fleet, from the store's history and the campaign's own pacing
    (QD-035).  head_only: the summary lines only, at the top of a
    dry run."""
    import json
    from . import estimate as est
    pace = campaign_pacing(args, c)
    check_campaign_power(pace, [h for _, hs in c.parts for h in hs])
    caps = pacing.parse_caps([pace["max_per"]] if pace["max_per"] else [])
    power = pacing.parse_power([pace["max_watts"]] if pace["max_watts"]
                               else [])
    draw = pacing.parse_draw(pace["watts"])
    spacing = pacing.parse_ramp(pace["ramp"])
    windows = pacing.parse_windows([pace["window"]] if pace["window"]
                                   else [])
    workers = getattr(args, "workers", None) or 1
    start = local_now()
    if getattr(args, "start", None):
        try:
            start = datetime.datetime.strptime(args.start, "%Y-%m-%dT%H:%M")
        except ValueError:
            die("--start wants YYYY-mm-ddTHH:MM, got %r" % args.start)
    hist, runs = est.history(st, c)
    times = est.part_times(c, hist, runs, getattr(args, "assume", None))
    sims = dict((w, est.simulate(c, times, w, args.jobs, workers, caps,
                                 power, draw, spacing, windows, start))
                for w in ("mid", "lo", "hi"))
    mid = sims["mid"]
    unknown = [pt.part for pt in times if pt.source == est.UNKNOWN]
    load = est.peaks(mid.intervals, caps, power, draw)
    data = {
        "campaign": c.name, "parts": len(c.parts),
        "hosts": sum(len(hs) for _, hs in c.parts),
        "workers": workers, "jobs": args.jobs, "start": start.isoformat(),
        "wall_s": mid.wall, "wall_p10_s": sims["lo"].wall,
        "wall_p90_s": sims["hi"].wall,
        "end": mid.end.isoformat() if mid.end else None,
        "unknown_parts": unknown,
        "windows": [{"opens": o.isoformat(), "closes": cl.isoformat()}
                    for o, cl in mid.windows],
        "overruns": [{"part": p, "past_close_s": s}
                     for p, s in mid.overruns],
        "peaks": [{"what": w, "value": v, "peak": pk, "limit": lim}
                  for w, v, pk, lim in load],
        "durations": [{"part": pt.part, "source": pt.source,
                       "values": pt.n, "runs": pt.runs,
                       "median_s": est._median(list(pt.mid.values())),
                       "p10_s": est._median(list(pt.lo.values())),
                       "p90_s": est._median(list(pt.hi.values()))}
                      for pt in times],
    }
    if getattr(args, "json", False) or (args.format or "").lower() == "json":
        if not head_only:
            sys.stdout.write(json.dumps(data, indent=2, sort_keys=True) +
                             "\n")
            return 0
    lines = ["%s campaign estimate -- %s: %s, %s, %s, %s at a time each"
             % (PROG, c.name, plural(len(c.parts), "part"),
                plural(data["hosts"], "host"), plural(workers, "worker"),
                args.jobs)]
    if unknown:
        lines.append("  wall time  unknown: no history of this command for "
                     "%s, and no --assume SECONDS" % (
                         plural(len(unknown), "part") + " (" +
                         ", ".join(unknown[:5]) +
                         (" ..." if len(unknown) > 5 else "") + ")"))
    elif mid.wall is None:
        lines.append("  wall time  never: no window ever opens")
    else:
        lines.append("  wall time  %s (p10-p90 %s - %s), from %s to %s" % (
            est_dur(mid.wall), est_dur(sims["lo"].wall),
            est_dur(sims["hi"].wall), start.strftime("%a %Y-%m-%d %H:%M"),
            mid.end.strftime("%a %Y-%m-%d %H:%M")))
        if windows:
            lines.append("  windows    %s: %s" % (
                plural(len(mid.windows), "window"), "; ".join(
                    "%s until %s" % (o.strftime("%a %m-%d %H:%M"),
                                     cl.strftime("%a %m-%d %H:%M"))
                    for o, cl in mid.windows)))
            for p, sec in mid.overruns:
                lines.append("             part %s runs %s past its window's "
                             "close (a window gates a part's start, not its "
                             "end)" % (p, est_dur(sec)))
        for w, v, pk, lim in load:
            lines.append("  at once    %s %s at most%s, of %s allowed" % (
                pacing._fmt(pk), w, (" (%s)" % v) if v else "",
                pacing._fmt(lim)))
    if head_only:
        for ln in lines:
            out("# " + ln.strip())
        return 0
    lines.append("")
    dt = tablemod.Table(
        ["part", "hosts", "source", "values", "median_s", "p10_s", "p90_s",
         "starts", "ends", "worker"],
        [[pt.part, str(len(hs)), pt.source, str(pt.n),
          num_or_blank(est._median(list(pt.mid.values()))),
          num_or_blank(est._median(list(pt.lo.values()))),
          num_or_blank(est._median(list(pt.hi.values())))] +
         (([p[2].strftime("%m-%d %H:%M"), p[3].strftime("%m-%d %H:%M"),
            str(p[1] + 1)]) if p else ["", "", ""])
         for (part, hs), pt, p in zip(
             c.parts, times, mid.parts if mid.parts else
             [None] * len(c.parts))], "estimate")
    lines.extend(render.render_table(dt, width=width_of(args), indent="  "))
    lines.append("")
    lines.append("  a host's duration: the median of its own earlier runs of "
                 "this command, else the fleet's, else --assume; caps and "
                 "power budgets are per worker, as in a run")
    if windows:
        lines.append("  a run stops when its window closes; the estimate "
                     "assumes `campaign run` is started again when the "
                     "next one opens")
    emit(args, dt, lines)
    return 1 if unknown else 0


def est_dur(sec):
    if sec is None:
        return "unknown"
    sec = int(round(sec))
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    if d:
        return "%dd %dh %02dm" % (d, h, m)
    if h:
        return "%dh %02dm" % (h, m)
    if m:
        return "%dm %02ds" % (m, s)
    return "%ds" % s


def gate_of(args):
    """The pacing a fan-out runs under: a campaign's (caps, ramp), and
    --rate, which spaces new connections whatever the verb.  Where both
    space starts, the slower wins.  None: nothing paces it."""
    gate = getattr(args, "_gate", None)
    rate = getattr(args, "rate", None)
    if rate:
        spacing = pacing.parse_rate(rate)
        if gate is None:
            gate = args._gate = pacing.Gate([], spacing)
        elif not gate.spacing or gate.spacing < spacing:
            gate.spacing = spacing
    return gate


def local_now():
    """The wall clock windows are read against, local time.  QD_NOW
    (YYYY-mm-ddTHH:MM) stands in for it, for the tests."""
    fake = env("NOW")
    if fake:
        try:
            return datetime.datetime.strptime(fake, "%Y-%m-%dT%H:%M")
        except ValueError:
            die("QD_NOW wants YYYY-mm-ddTHH:MM, got %r" % fake)
    return datetime.datetime.now().replace(second=0, microsecond=0)


def campaign_gate(pace):
    """The Gate a campaign's hosts start through: its caps, its power
    budget and its ramp.  `campaign run` and `campaign estimate` both
    make theirs here, so they cannot pace differently."""
    return pacing.Gate(
        pacing.parse_caps([pace["max_per"]] if pace["max_per"] else []),
        pacing.parse_ramp(pace["ramp"]),
        pacing.parse_power([pace["max_watts"]] if pace.get("max_watts")
                           else []),
        pacing.parse_draw(pace.get("watts")))


def check_campaign_power(pace, hosts):
    pacing.check_power(hosts, pacing.parse_power(
        [pace["max_watts"]] if pace.get("max_watts") else []),
        pacing.parse_draw(pace.get("watts")))


def campaign_pacing(args, c=None):
    """The pacing a campaign runs with, as text: the flags given, else
    what `campaign new` kept.  Every value is parsed here, so a bad one
    is refused before anything starts."""
    pace = {}
    for key, flag in (("max_per", args.max_per), ("ramp", args.ramp),
                      ("window", args.window),
                      ("max_watts", getattr(args, "max_watts", None)),
                      ("watts", getattr(args, "watts", None))):
        if isinstance(flag, list):
            flag = ";".join(flag) if key == "window" else ",".join(flag)
        pace[key] = flag or (getattr(c, key, "") if c is not None else "")
    pacing.parse_caps([pace["max_per"]] if pace["max_per"] else [])
    pacing.parse_ramp(pace["ramp"])
    pacing.parse_windows([pace["window"]] if pace["window"] else [])
    pacing.parse_power([pace["max_watts"]] if pace["max_watts"] else [])
    pacing.parse_draw(pace["watts"])
    if pace["watts"] and not pace["max_watts"]:
        die("--watts is a host's draw under a power budget: give the budget "
            "too (--max-watts pdu=7200)")
    return pace


def pacing_lines(pace):
    lines = []
    if pace.get("max_per"):
        lines.append("  at most  %s running at once" % ", ".join(
            "%d per %s" % (n, a) for a, n in
            pacing.parse_caps([pace["max_per"]])))
    if pace.get("max_watts"):
        lines.append("  power    at most %s drawn at once (a host's draw: "
                     "its watts attribute%s)" % (
                         ", ".join(("%sW per %s" % (pacing._fmt(w), a)) if a
                                   else "%sW in all" % pacing._fmt(w)
                                   for a, w in pacing.parse_power(
                                       [pace["max_watts"]])),
                         (", else %sW" % pacing._fmt(pacing.parse_draw(
                             pace["watts"]))) if pace.get("watts") else ""))
    if pace.get("ramp"):
        lines.append("  ramp     %s (a host start every %ss)" % (
            pace["ramp"], stats.fmt_num(pacing.parse_ramp(pace["ramp"]))))
    if pace.get("window"):
        ws = pacing.parse_windows([pace["window"]])
        now = local_now()
        if pacing.in_window(ws, now):
            when = "open now, until %s" % pacing.window_closes(
                ws, now).strftime("%a %H:%M")
        else:
            nxt = pacing.next_open(ws, now)
            when = "closed; the next opens %s" % (
                nxt.strftime("%a %Y-%m-%d %H:%M") if nxt else "never")
        lines.append("  windows  %s  (%s)" % (pacing.windows_text(ws), when))
    return lines


# ---------------------------------------------------------------------------
# doe: designed experiments, doe designing and analysing
# ---------------------------------------------------------------------------

def cmd_doe(args):
    from . import doe as doemod
    what = args.action
    if what is None:
        return doe_start(args)
    if what == "new":
        from . import doenew
        return doenew.cmd_new(sys.modules[__name__], args, doemod)
    if getattr(args, "do", False) and what not in ("run", "check"):
        die("--do is how qd doe run and check measure a design's points: a "
            "toolchain command run once a point, from here; give it to "
            "those (or as the config's metadata.qd_do)")
    sets = []
    for item in getattr(args, "sets", None) or []:
        name, eq, value = item.partition("=")
        if not eq or not name.strip() or not value.strip():
            die("--set takes NAME=VALUE, a fixed factor and what to hold it "
                "at (--set filename=/mnt/nvme1/qd-fio.dat): not %r" % item)
        sets.append((name.strip(), value.strip()))
    if sets and what != "init":
        die("--set holds a fixed factor in the config qd doe init writes; "
            "for a config already written, edit its fixed_factors")
    for on, flag in ((getattr(args, "list_starters", False), "--list"),
                     (getattr(args, "from_doe", None), "--from-doe")):
        if on and what != "init":
            die("%s is for qd doe init: %s" % (
                flag, "the starting experiments, and doe's templates"
                if flag == "--list" else "a config from one of doe's "
                "templates"))
    if what == "init" and getattr(args, "list_starters", False):
        for on, flag in ((args.target, args.target), (sets, "--set"),
                         (args.from_doe, "--from-doe"),
                         (args.from_cmd is not None, "--from")):
            if on:
                die("qd doe init --list lists what there is, and writes "
                    "nothing: it takes no %s" % flag)
        return doe_list(args, doemod)
    if what == "init" and getattr(args, "from_doe", None):
        return doe_init_from_doe(args, doemod)
    if args.target is None:
        die("qd doe %s needs %s" % (
            what, "a starting experiment (qd doe init --list names them), "
            "or NAME --from 'COMMAND {name}'" if what == "init" else
            "CONFIG.json" if what in ("plan", "check", "run") else
            "the design's name" if what in ("status", "restore", "analyze",
                                            "next", "surface") else
            "the study's name (or the design to start from)"))
    if what == "init" and getattr(args, "from_cmd", None) is not None:
        return doe_init_from(args, doemod)
    for dest, flag in FROM_FLAGS:
        if dest == "force" and what == "init":
            continue            # a starting experiment's, too (QD-082)
        if getattr(args, dest, None):
            die("%s is for qd doe init NAME --from 'COMMAND {name}', which "
                "writes a config for any command" % flag)
    if what == "init":
        path, cfg = doemod.init(args.target, sets=sets, force=args.force)
        reps = (cfg.get("settings") or {}).get("block_count") or 1
        lines = ["%s doe -- wrote %s: %s, %s%s" % (
            PROG, path, cfg["settings"]["operation"].replace("_", "-"),
            plural(len(cfg["factors"]), "factor"),
            ", each setting run twice (block_count 2)" if reps == 2 else
            ", each setting run %d times (block_count %d)" % (reps, reps)
            if isinstance(reps, int) and reps > 2 else "")]
        import textwrap
        rows = [[f["name"], " / ".join(f["levels"]), f.get("label", "")]
                for f in cfg["factors"]]
        left, how = doemod.unset_words(cfg, path)
        unset = dict(left)
        held = set(s.name for s, _ in doemod.settings_of(cfg)[1])
        rows += [[k, v, "to give: --set %s=VALUE" % k if k in unset else
                  "a host setting, held" if k in held else "held fixed"]
                 for k, v in doemod.fixed_of(cfg)]
        lines.extend(render.render_rows(["factor", "levels", "what"], rows,
                                        width=width_of(args), indent="  "))
        wrap = max(40, min(width_of(args) or 80, 100) - 2)
        meta = cfg.get("metadata") or {}
        for head, text in (
                ("responses", ", ".join(r["name"] for r in
                                        cfg.get("responses") or [])),
                ("command", doemod.command_of(cfg)),
                ("needs", ", ".join(meta.get("qd_needs") or [])),
                ("changes", meta.get("qd_changes") or ""),
                ("note", meta.get("qd_note") or "")):
            if text:
                lines.extend(textwrap.wrap(
                    text, wrap, initial_indent="  %-10s " % head,
                    subsequent_indent=" " * 13, break_on_hyphens=False))
        lines.append("  The reason for each factor and level is its "
                     "description in %s." % path)
        if left:
            lines.append("  %s %s still to give: qd doe run and check refuse "
                         "to start until %s." % (
                             " and ".join(k for k, _ in left),
                             "is" if len(left) == 1 else "are",
                             "it is" if len(left) == 1 else "they are"))
        lines.extend(next_steps(([
            (how, "give %s" % ", ".join(
                "%s, %s" % (k, v.strip().strip("<>")) for k, v in left))]
            if left else []) + [
            ("%s doe plan %s" % (PROG, path), "the points doe lays out"),
            ("%s doe check %s -s hosts.txt" % (PROG, path),
             "is each host ready for them (QD-079)"),
            ("%s doe run %s -s hosts.txt" % (PROG, path),
             "measure them, the config's command at each"),
            ("%s doe analyze %s" % (PROG, doemod.design_name(cfg, path)),
             "what moves each response")]))
        sys.stdout.write(render.page(lines))
        return 0
    if what == "plan":
        cfg = doemod.read_config(args.target)
        matrix = doemod.generate(cfg, doemod.seed_of(cfg, args.seed))
        pts = doemod.points(matrix)
        names = matrix.get("factor_names") or []
        rows = [[str(rid), str(blk)] + [v for _, v in lv]
                for rid, blk, lv in pts]
        lines = ["%s doe -- %s: %s of %s, %s" % (
            PROG, doemod.design_name(cfg, args.target, args.name),
            plural(len(pts), "point"), plural(len(names), "factor"),
            matrix.get("operation", "?"))]
        lines.extend(render.render_rows(["point", "block"] + names, rows,
                                        numeric=[0, 1], width=width_of(args),
                                        indent="  "))
        left, how = doemod.unset_words(cfg, args.target)
        if left:
            lines.append("  Still to give before it runs: %s (%s)." % (
                "; ".join("%s, %s" % (k, v.strip().strip("<>"))
                          for k, v in left), how))
        tool = doemod.do_of(cfg)
        lines.extend(next_steps([(
            ("%s doe run %s%s" % (PROG, args.target, " -s hosts.txt" if
                                  doemod.DO_HOSTS in doemod.FACTOR_RE.findall(
                                      tool) else "")) if tool else
            ("%s doe run %s -s hosts.txt" % (PROG, args.target))
            if doemod.command_of(cfg) else
            "%s doe run %s -s hosts.txt -- 'COMMAND %s'" % (
                PROG, args.target, " ".join("{%s}" % n for n in names)),
            "measure every point: its tool once a point, from here" if tool
            else "measure every point on the fleet")]))
        sys.stdout.write(render.page(lines))
        return 0
    if what not in ("analyze", "next", "surface", "optimize"):
        for flag in ("per", "group", "block"):
            if getattr(args, flag, None):
                die("--%s chooses the drives an analysis reads: analyze, "
                    "next, surface and optimize take it, not %s" % (
                        flag, what))
    if what not in ("run", "check", "optimize") and \
            getattr(args, "drives_together", False):
        die("--drives-together is how qd doe run measures a host's drives")
    st = store_of(args)
    if what in ("run", "check"):
        return doe_run(args, st, doemod)
    if what == "restore":
        return doe_restore(args, st, doemod)
    if what == "status":
        from . import study as studymod
        names = studymod.members(st, args.target)
        if names and not doemod.exists(st, args.target):
            return doe_study_status(args, st, studymod, names)
        row, rows, done = doemod.status_rows(st, args.target)
        _, scfg, _ = doemod.load(st, args.target)
        lines = ["%s doe -- %s: %d of %s measured" % (
            PROG, args.target, done, plural(len(rows), "point")),
            ("  qd do    %s  (once a point, from here)" if doemod.do_of(scfg)
             else "  command  %s") % row.get("command", "")]
        lines.extend(settings_status(st, doemod, args.target, scfg))
        meta = scfg.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("qd_drives"):
            gs = doemod.groups(st, args.target, "drive")
            own = drivesmod.from_meta(meta.get("qd_group"))
            lines.append("  drives   %s, %s%s; ok: the drives that answered" % (
                plural(len(gs), "drive"),
                "all of a host's at once" if meta["qd_drives"] ==
                drivesmod.TOGETHER else "one at a time on each host",
                (" (%s %s)" % (own.per, own.group))
                if own is not None and own.group else ""))
        if isinstance(meta, dict) and meta.get("qd_study"):
            fol = meta.get("qd_follows") or {}
            how = []
            if isinstance(fol, dict) and fol.get("design"):
                how.append("follows %s: %s" % (fol["design"],
                                               fol.get("response", "")))
            if meta.get("qd_like"):
                how.append("like %s" % meta["qd_like"])
            lines.append("  study    %s%s" % (
                meta["qd_study"], (" (%s)" % "; ".join(how)) if how else ""))
        lines.extend(render.render_rows(
            doemod.STATUS_COLUMNS, rows,
            numeric=[0, 1, 3], width=width_of(args), indent="  "))
        tips = []
        if len(names) > 1:
            # the screen's name is its study's: the study's designs too
            tl, sm, stot = study_lines(args, st, studymod, names)
            lines.append("")
            lines.append("  the study %s: %s, %d of %s measured" % (
                args.target, plural(len(names), "design"), sm,
                plural(stot, "point")))
            lines.extend(tl)
            tips.extend(study_tips(args.target))
        elif isinstance(meta, dict) and meta.get("qd_study") and \
                meta["qd_study"] != args.target:
            tips.append(("%s doe status %s" % (PROG, meta["qd_study"]),
                         "every design of its study"))
        if done < len(rows):
            tips.append(("%s doe run CONFIG ... --name %s" % (
                PROG, args.target), "measure the rest (measured points "
                "are kept, not run again)"))
        _, cfg, _ = doemod.load(st, args.target)
        tips.append(("%s doe analyze %s%s" % (
            PROG, args.target,
            "" if doemod.specs(cfg) else " -c COLUMN"),
            "effects, interactions, ANOVA: doe's analysis"))
        lines.extend(next_steps(tips))
        sys.stdout.write(render.page(lines))
        return 0
    if what == "analyze":
        cols = [c.strip() for c in (args.column or "").split(",")
                if c.strip()]
        _, rcfg, _ = doemod.load(st, args.target)
        sels = doe_sels(args, st, doemod, args.target, rcfg)
        if args.report is not None and len(sels) > 1:
            die("--report keeps one analysis: --group NAME, one of %s"
                % ", ".join(sel.group for sel, _ in sels))
        lines = []
        for sel, members in sels:
            if lines:
                lines.append("")
            lines.extend(doe_analyze_lines(args, st, doemod, rcfg, cols, sel,
                                           members))
        sys.stdout.write(render.page(lines))
        return 0
    if what == "next":
        return doe_next(args, st, doemod)
    if what == "surface":
        return doe_surface(args, st, doemod)
    if what == "optimize":
        return doe_optimize(args, st, doemod)
    die("unknown doe action %r (init, plan, check, run, status, restore, "
        "analyze, next, surface, optimize)" % what)


def doe_start(args):
    """qd doe with no action: where a beginner starts (QD-083), and the
    other ways in."""
    lines = ["%s doe -- designed experiments: doe designs, qd measures, doe "
             "analyses" % PROG,
             "  New to it?  %s doe new asks what to measure, what to vary and "
             "where, a question at a time, and writes the experiment." % PROG]
    lines.extend(next_steps([
        ("%s doe new" % PROG, "a designed experiment by answering questions"),
        ("%s doe init --list" % PROG, "the starting experiments, ready made"),
        ("%s doe init NAME --from 'CMD {x}' --vary x=1..16" % PROG,
         "any command, in one line"),
        ("%s help doe" % PROG, "every action and flag"),
        ("", 'docs/larger-jobs.md: "Designed experiments: qd doe"')]))
    sys.stdout.write(render.page(lines))
    return 0


# the flags only `qd doe init NAME --from COMMAND` takes (QD-080)
FROM_FLAGS = (("vary", "--vary"), ("fix", "--fix"), ("goal", "--goal"),
              ("directions", "--maximize/--minimize"),
              ("no_pilot", "--no-pilot"), ("force", "--force"))


def doe_init_from(args, doemod):
    """qd doe init NAME --from COMMAND --vary ... (QD-080): a designed
    experiment on any command, from one line.  The factors are the
    command's {name}s, their ranges --vary's (and --fix's, what is held);
    doe suggest chooses the design for their number and --goal; a pilot
    runs the command once at the middle levels, on the first host, so the
    numbers provost reads in its answer can be offered as the response;
    then NAME.json is written, every choice in it explained, and the plan:
    its points and how long they will take, from the pilot's time."""
    import json
    import math
    import textwrap
    name = args.target
    if doemod.design_name({"metadata": {"name": name}}, "") != name:
        die("qd doe init %s --from: a design's name is lower-case letters, "
            "digits, '.', '_' and '-' (%s, say)" % (
                name, doemod.design_name({"metadata": {"name": name}}, "")))
    path = args.output or name + ".json"
    if os.path.exists(path) and not args.force:
        die("%s is there already: move it, -o another file, or --force to "
            "write over it" % path)
    if getattr(args, "sets", None):
        die("--set holds a fixed factor of a ready-made config (qd doe init "
            "fio); with --from, --fix NAME=VALUE holds one")
    for on, flag in ((args.dry_run, "--dry-run"), (args.every, "--every"),
                     (args.count not in (None, 1), "--count"),
                     (getattr(args, "like", None), "--like"),
                     (args.redo, "--redo"), (args.blocks_by, "--blocks-by")):
        if on:
            die("qd doe init --from writes a config, running the command "
                "once only, at its pilot: it takes no %s (--no-pilot runs "
                "nothing)" % flag)
    template = args.from_cmd.strip()
    factors, fixed, held = doemod.from_factors(template, args.vary, args.fix)
    host_settings = [f["name"] for f in factors if "qd_setting" in f] + \
        sorted(held)
    goal = args.goal or "screen"
    budget = doemod.BUDGET if args.budget is None else args.budget
    if budget < 1:
        die("--budget wants a number of runs above 0")
    doemod.check_goal(factors, goal)
    wants, seen = [], set()
    for optimize, item in args.directions or ():
        for col in [c.strip() for c in item.split(",") if c.strip()]:
            if col in seen:
                die("%s is named twice as a response" % col)
            seen.add(col)
            wants.append((col, optimize, "as --%s %s said" % (optimize,
                                                              col)))
    if (args.directions or []) and not wants:
        die("--maximize and --minimize name a column: --maximize COL")
    if args.no_pilot and not wants:
        die("--no-pilot: then --maximize COL or --minimize COL names the "
            "response, the number to improve (the column qd show gives "
            "it): without the pilot there is nothing to choose it from")
    sug = doemod.suggestion(
        len(factors), budget, goal,
        sum(1 for f in factors if f["type"] == "categorical"))
    if goal == "optimum" and sug["operation"] not in doemod.SURFACES:
        die("doe suggest, for %s with a budget of %d runs, chose %s, not a "
            "central composite or Box-Behnken, which qd doe surface and "
            "optimize fit:\n  %s\n(%s)" % (
                plural(len(factors), "numeric factor"), budget,
                sug["operation"].replace("_", " "), "\n  ".join(sug["why"]),
                "a surface needs two numbers varied" if len(factors) < 2
                else "a larger --budget gives it room for one"))
    # doe lays the design out before anything runs: a config it refuses
    # costs no pilot, and the plan's count is doe's own, not an estimate
    draft = doemod.from_config(name, template, factors, fixed, goal, budget,
                               sug, [], held_settings=held)
    npoints = len(doemod.points(doemod.generate(draft,
                                                doemod.seed_of(draft))))
    hosts = per_drive = None
    pilot, found, took, timeout = None, None, None, None
    if not args.no_pilot:
        hosts = collect(args)
        if host_settings:
            # the pilot only finds the response's column: setting the
            # host for it would need keeping and putting back too
            out("%s doe %s -- the pilot leaves the host's settings as they "
                "are (%s): qd doe run sets them at each point" % (
                    PROG, name, ", ".join(host_settings)))
        pilot, found, took = doe_pilot(args, doemod, name, template, factors,
                                       fixed, hosts)
        if took * 3 > 60 or args.timeout > 60:
            # a point at other levels may take longer than the middle's:
            # three times the pilot before it is stopped, or --timeout
            timeout = max(int(math.ceil(took * 3)), int(args.timeout))
        per_drive = drivesmod.uses(template)
    elif args.timeout > 60:
        timeout = int(args.timeout)
    if found is not None:
        names = [c for c, _ in found]
        bad = [c for c, _, _ in wants if c not in names]
        if bad:
            listed, folded, groups = doemod.fold_columns(names)
            die("%s %s not a number the pilot found; it found %s%s" % (
                ", ".join(bad), "is" if len(bad) == 1 else "are",
                ", ".join(listed or names), (", and %d more in %s" % (
                    len(folded), ", ".join(groups)))
                if listed and folded else ""))
        if not wants:
            wants = ask_responses(doemod, found)
    values = dict(found or ())
    cfg = doemod.from_config(
        name, template, factors, fixed, goal, budget, sug,
        [(c, o, values.get(c), how) for c, o, how in wants], timeout,
        pilot, held_settings=held)
    write_text(path, json.dumps(cfg, indent=2) + "\n")
    lines = ["%s doe -- wrote %s: %s, %s, %s (--goal %s: %s)" % (
        PROG, path, sug["operation"].replace("_", "-"),
        plural(len(factors), "factor"), plural(npoints, "point"), goal,
        doemod.GOAL_WORDS[goal])]
    rows = [[f["name"], " .. ".join(f["levels"]) if f["type"] != "categorical"
             else " / ".join(f["levels"]),
             ("a sysctl: " if "qd_setting" in f else "") + (
                 "whole numbers" if f.get("dtype") == "int" else
                 "numbers" if f["type"] != "categorical" else "choices")]
            for f in factors]
    rows += [[k, v, "a sysctl, held fixed" if k in held else "held fixed"]
             for k, v in sorted(fixed.items())]
    lines.extend(render.render_rows(["factor", "levels", "what"], rows,
                                    width=width_of(args), indent="  "))
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    said = [
        ("design", "%s, doe suggest's choice for %s and a budget of %d "
         "runs%s: %s" % (
             sug["operation"].replace("_", " "),
             plural(len(factors), "factor"), budget,
             (" (it estimated %d; doe generate lays out %d)" % (
                 sug["estimated"], npoints))
             if sug["estimated"] not in (None, npoints) else "",
             " ".join(sug["why"][1:] + sug["notes"] or sug["why"]))),
        ("response", "; ".join(
            "%s%s, %sd%s" % (
                r["name"], "" if r["name"] == r["column"] else
                " (column %s)" % r["column"], r["optimize"],
                (", %s at the pilot" % values[r["column"]])
                if r["column"] in values else "")
            for r in cfg["responses"]))]
    if pilot:
        said.append(("pilot", "%s on %s, at %s: %s" % (
            "%.2f s" % took, pilot["host"], " ".join(
                "%s=%s" % kv for kv in sorted(pilot["levels"].items())),
            pilot["command"])))
        rounds = int(math.ceil(len(hosts) / float(args.jobs)))
        drives = max([len(drivesmod.drives_of(h)) for h in hosts] or [1]) \
            if per_drive else 1
        said.append(("how long", "about %s: %s x %.2f s, the pilot's time, "
                     "one point after another%s%s" % (
                         est_dur(npoints * took * rounds * drives),
                         plural(npoints, "point"), took,
                         (", each on %d hosts %d at a time (--jobs)" % (
                             len(hosts), args.jobs)) if rounds > 1 else
                         (", each on %s at once" % plural(len(hosts), "host")),
                         (", each drive in turn (%d a host)" % drives)
                         if drives > 1 else "")))
    else:
        said.append(("how long", "not known: --no-pilot ran nothing to time"))
    if timeout:
        said.append(("timeout", "%d s a point (metadata.qd_timeout): %s" % (
            timeout, "--timeout" if timeout == int(args.timeout) else
            "three times the pilot's time")))
    said.append(("command", template))
    for head, text in said:
        lines.extend(textwrap.wrap(
            text, wrap, initial_indent="  %-10s " % head,
            subsequent_indent=" " * 13, break_on_hyphens=False))
    if host_settings:
        said_settings = ("  %s %s the host's own: qd doe run reads %s on "
                         "each host before the first point, sets %s at "
                         "each, and puts %s back at the end (qd doe "
                         "restore %s, if a run stops where it cannot)." % (
                             " and ".join(host_settings),
                             "is" if len(host_settings) == 1 else "are",
                             "it" if len(host_settings) == 1 else "them",
                             "it" if len(host_settings) == 1 else "them",
                             "it" if len(host_settings) == 1 else "them",
                             name))
        lines.extend(textwrap.wrap(said_settings.strip(), wrap,
                                   initial_indent="  ",
                                   subsequent_indent="  ",
                                   break_on_hyphens=False))
    lines.append("  The reason for each factor, level and response, and doe's "
                 "for its design, are in %s." % path)
    lines.extend(next_steps([
        ("%s doe plan %s" % (PROG, path), "the points doe lays out"),
        ("%s doe run %s -s hosts.txt" % (PROG, path),
         "measure them, the command at each"),
        ("%s doe analyze %s" % (PROG, name),
         "which settings matter" if goal == "screen" else
         "what moves the response; then %s doe surface %s" % (PROG, name))]))
    sys.stdout.write(render.page(lines))
    return 0


def doe_list(args, doemod):
    """qd doe init --list (QD-082): qd's starting experiments, each with
    what it tunes and what it needs, then doe's own systems templates,
    factors only, for --from-doe."""
    import textwrap
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    w = max(len(k) for k, _, _, _, _ in doemod.STARTERS)
    lines = ["%s doe -- starting experiments: %s doe init NAME writes one, "
             "every factor, level and response explained" % (PROG, PROG)]
    for kind, _, _, tunes, needs in doemod.STARTERS:
        lines.extend(textwrap.wrap(
            tunes, wrap, initial_indent="  %-*s  " % (w, kind),
            subsequent_indent=" " * (w + 4), break_on_hyphens=False))
        # "--set X=Y" kept on one line: a break inside reads as two words
        lines.extend(x.replace("\0", " ") for x in textwrap.wrap(
            "needs " + needs.replace("--set ", "--set\0"), wrap,
            initial_indent=" " * (w + 4), subsequent_indent=" " * (w + 10),
            break_on_hyphens=False))
    got = doemod.doe_templates()
    lines.append("")
    if got is None:
        lines.append("doe's own templates are factors and levels to start "
                     "from (%s doe init NAME --from-doe TEMPLATE --from "
                     "'COMMAND {factor}'), and doe is not installed here: "
                     "pip install doehelper (it needs Python 3.10+)" % PROG)
    else:
        ours = [t for t in got if t[0] in doemod.SYSTEMS_TEMPLATES]
        lines.extend(textwrap.wrap(
            "doe's systems templates -- factors only, give the command: %s "
            "doe init NAME --from-doe TEMPLATE --from 'COMMAND {factor} "
            "...'" % PROG, wrap, break_on_hyphens=False))
        lines.extend(render.render_rows(
            ["template", "design", "factors", "what"],
            [[n, d, str(k), t] for n, d, k, t in ours], numeric=[2],
            width=width_of(args), indent="  "))
        if len(got) > len(ours):
            lines.append("  and %d more of doe's, about other things (doe "
                         "init --list): --from-doe takes any of them"
                         % (len(got) - len(ours)))
    lines.extend(next_steps([
        ("%s doe init tcp --set peer=HOST" % PROG,
         "write a starting experiment, with the value only you know"),
        ("%s doe init --from-doe tcp_congestion_control" % PROG,
         "a doe template's factors, and the command line to give it"),
        ("%s doe init NAME --from 'CMD {x}' --vary x=1..16" % PROG,
         "or any command of your own")]))
    sys.stdout.write(render.page(lines))
    return 0


def doe_init_from_doe(args, doemod):
    """qd doe init [NAME] --from-doe TEMPLATE --from COMMAND (QD-082): one
    of doe's templates, its simulation replaced by a real command.  The
    template's factors, levels, descriptions and responses; its design,
    unless --goal asks doe suggest for one; a pilot, as --from's, to find
    the responses' columns.  Without --from, what the template holds and
    the command line to give it."""
    import json
    import math
    import textwrap
    template = args.from_doe.strip()
    name = args.target or template
    if doemod.design_name({"metadata": {"name": name}}, "") != name:
        die("qd doe init %s --from-doe: a design's name is lower-case "
            "letters, digits, '.', '_' and '-' (%s, say)" % (
                name, doemod.design_name({"metadata": {"name": name}}, "")))
    if getattr(args, "sets", None):
        die("--set holds a fixed factor of a ready-made config (qd doe init "
            "tcp); with --from-doe, --fix NAME=VALUE holds one")
    for on, flag in ((args.dry_run, "--dry-run"), (args.every, "--every"),
                     (args.count not in (None, 1), "--count"),
                     (getattr(args, "like", None), "--like"),
                     (args.redo, "--redo"), (args.blocks_by, "--blocks-by")):
        if on:
            die("qd doe init --from-doe writes a config, running the "
                "command once only, at its pilot: it takes no %s" % flag)
    if args.from_cmd is None:
        for dest, flag in FROM_FLAGS + (("output", "-o"),
                                        ("budget", "--budget")):
            if getattr(args, dest, None) not in (None, False, []):
                die("%s goes with --from: qd doe init --from-doe %s alone "
                    "shows the template, and writes nothing" % (
                        flag, template))
    tcfg, title = doemod.doe_template(template)
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    if args.from_cmd is None:
        # what the template holds, and the line that would make it a qd
        # config: a factor each, in braces, where its value goes
        tf = [doemod.template_factor(f) for f in tcfg.get("factors") or []
              if isinstance(f, dict) and f.get("name")]
        lines = ["%s doe -- doe's template %s, \"%s\": %s, %s; factors "
                 "only, until you give the command" % (
                     PROG, template, title,
                     ((tcfg.get("settings") or {}).get("operation") or
                      "?").replace("_", "-"), plural(len(tf), "factor"))]
        lines.extend(render.render_rows(
            ["factor", "levels", "what"],
            [[f["name"], " / ".join(f["levels"]),
              (f.get("description") or "") +
              (" (%s)" % f["unit"] if f.get("unit") else "")]
             for f in tf] +
            [[k, str(v), "held fixed (by its simulation)"]
             for k, v in sorted((tcfg.get("fixed_factors") or {}).items())],
            width=width_of(args), indent="  ", max_cell=60))
        for r in tcfg.get("responses") or []:
            if isinstance(r, dict) and r.get("name"):
                lines.extend(textwrap.wrap(
                    "%s, %sd%s%s" % (
                        r["name"], r.get("optimize", "maximize"),
                        (" (%s)" % r["unit"]) if r.get("unit") else "",
                        (": " + r["description"]) if r.get("description")
                        else ""), wrap, initial_indent="  response   ",
                    subsequent_indent=" " * 13, break_on_hyphens=False))
        lines.extend(textwrap.wrap(
            "Its points run a simulation (%s); give the command that "
            "measures a point instead, each factor in braces where its "
            "value goes. A factor the command cannot take: --fix "
            "NAME=VALUE holds it out of the design. A response's column, "
            "the number the command prints: --maximize RESPONSE=COLUMN "
            "(the pilot shows them)." % (
                (tcfg.get("settings") or {}).get("test_script") or
                "a script"), wrap, initial_indent="  ",
            subsequent_indent="  ", break_on_hyphens=False))
        lines.extend(next_steps([
            ("%s doe init %s --from-doe %s --from 'COMMAND %s' -s hosts.txt"
             % (PROG, name, template, " ".join(
                 "{%s}" % f["name"] for f in tf)),
             "write %s.json, after one pilot run of it" % name)]))
        sys.stdout.write(render.page(lines))
        return 0
    path = args.output or name + ".json"
    if os.path.exists(path) and not args.force:
        die("%s is there already: move it, -o another file, or --force to "
            "write over it" % path)
    command = args.from_cmd.strip()
    if not command:
        die("--from wants the command a point runs, each factor of %s in "
            "braces where its value goes" % template)
    cfg, dropped, unmatched = doemod.from_template(
        name, template, title, tcfg, command, args.vary, args.fix,
        args.directions)
    factors = cfg["factors"]
    held = (cfg["metadata"].get("qd_settings") or {})
    if args.goal:
        doemod.check_goal(factors, args.goal)
        budget = doemod.BUDGET if args.budget is None else args.budget
        if budget < 1:
            die("--budget wants a number of runs above 0")
        sug = doemod.suggestion(
            len(factors), budget, args.goal,
            sum(1 for f in factors if f["type"] == "categorical"))
        cfg["settings"] = dict({"operation": sug["operation"],
                                "block_count": 1}, **sug["settings"])
        cfg["metadata"]["qd_suggest"] = {
            "goal": args.goal, "doe_goal": dict(doemod.GOALS)[args.goal],
            "budget": budget, "operation": sug["operation"],
            "estimated_runs": sug["estimated"],
            "why": sug["why"] + sug["notes"]}
    elif args.budget is not None:
        die("--budget is for --goal: without it the design is %s's own"
            % template)
    npoints = len(doemod.points(doemod.generate(cfg, doemod.seed_of(cfg))))
    found, took, timeout, hosts = None, None, None, None
    fixed = cfg["fixed_factors"]
    if not args.no_pilot:
        hosts = collect(args)
        host_settings = [f["name"] for f in factors if "qd_setting" in f] + \
            sorted(held)
        if host_settings:
            out("%s doe %s -- the pilot leaves the host's settings as they "
                "are (%s): qd doe run sets them at each point" % (
                    PROG, name, ", ".join(host_settings)))
        pilot, found, took = doe_pilot(args, doemod, name, command, factors,
                                       fixed, hosts)
        cfg["metadata"]["qd_pilot"] = pilot
        if took * 3 > 60 or args.timeout > 60:
            timeout = max(int(math.ceil(took * 3)), int(args.timeout))
        names = [c for c, _ in found]
        bad = [r["column"] for r in cfg["responses"]
               if r.get("column") and r["column"] not in names]
        if bad:
            listed, folded, groups = doemod.fold_columns(names)
            die("%s %s not a number the pilot found; it found %s%s" % (
                ", ".join(bad), "is" if len(bad) == 1 else "are",
                ", ".join(listed or names), (", and %d more in %s" % (
                    len(folded), ", ".join(groups)))
                if listed and folded else ""))
    elif args.timeout > 60:
        timeout = int(args.timeout)
    if timeout:
        cfg["metadata"]["qd_timeout"] = timeout
    write_text(path, json.dumps(cfg, indent=2) + "\n")
    lines = ["%s doe -- wrote %s: %s, %s, %s, from doe's template %s "
             "(\"%s\")" % (
                 PROG, path, cfg["settings"]["operation"].replace("_", "-"),
                 plural(len(factors), "factor"), plural(npoints, "point"),
                 template, title)]
    rows = [[f["name"], " / ".join(f["levels"]),
             ("a sysctl" if "qd_setting" in f else
              "from --vary" if "(--vary" in f.get("description", "") or
              "Levels from --vary" in f.get("description", "") else
              "the template's") + (", %s" % f["unit"] if f.get("unit")
                                   else "")]
            for f in factors]
    rows += [[k, v, "a sysctl, held fixed" if k in held else "held fixed"]
             for k, v in sorted(fixed.items())]
    lines.extend(render.render_rows(["factor", "levels", "what"], rows,
                                    width=width_of(args), indent="  "))
    said = []
    if dropped:
        said.append(("left out", "; ".join(
            "%s=%s (%s)" % d for d in dropped)))
    said.append(("design", "%s%s" % (
        cfg["settings"]["operation"].replace("_", " "),
        (", doe suggest's choice for --goal %s" % args.goal) if args.goal
        else ", %s's own" % template)))
    said.append(("response", "; ".join(
        "%s, %sd, %s" % (r["name"], r.get("optimize", "maximize"),
                         ("column %s" % r["column"]) if r.get("column")
                         else "no column yet")
        for r in cfg["responses"]) or "none"))
    if took is not None:
        said.append(("pilot", "%.2f s on %s" % (took, pilot["host"])))
    said.append(("command", command))
    for head, text in said:
        lines.extend(textwrap.wrap(
            text, wrap, initial_indent="  %-10s " % head,
            subsequent_indent=" " * 13, break_on_hyphens=False))
    tips = []
    if unmatched:
        lines.extend(textwrap.wrap(
            "%s %s no column yet: qd reads a response from a column of the "
            "filed run, and %s's are its simulation's names.%s" % (
                ", ".join(unmatched),
                "has" if len(unmatched) == 1 else "have", template,
                (" The pilot found %s." % ", ".join(
                    doemod.fold_columns([c for c, _ in found])[0] or
                    [c for c, _ in found])) if found else ""),
            wrap, initial_indent="  ", subsequent_indent="  ",
            break_on_hyphens=False))
        tips.append(("%s doe init %s --from-doe %s --from ... --maximize "
                     "%s=COLUMN --force" % (PROG, name, template,
                                            unmatched[0]),
                     "give each its column (or edit %s)" % path))
    tips += [("%s doe plan %s" % (PROG, path), "the points doe lays out"),
             ("%s doe run %s -s hosts.txt" % (PROG, path),
              "measure them, the command at each")]
    lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    return 0


def doe_pilot(args, doemod, name, template, factors, fixed, hosts):
    """The pilot of `qd doe init --from` (QD-080): the command once, at
    every factor's middle level, on the first host (its first drive, for a
    command naming {drive}), past the danger guard as a design's points
    are.  provost reads the answer in a scratch store that is gone
    afterwards, so nothing is kept anywhere.  Returns (the pilot as the
    config keeps it, [(column, value)] of the numbers provost found, its
    seconds); dies when it did not answer ok, or answered no number."""
    mids = [(f["name"], doemod.middle(f)) for f in factors]
    command = doemod.substitute(template, mids, sorted(fixed.items()))
    drivesmod.check(hosts[:1], template, [n for n, _ in mids] + list(fixed))
    per_drive = drivesmod.uses(template)
    on = drivesmod.targets(hosts[:1])[:1] if per_drive else hosts[:1]
    shown = drivesmod.fill(command, on[0]) if per_drive else command
    check_danger(shown, args.yes, again="%s doe init %s --from %s ... --yes" %
                 (PROG, name, shlex.quote(template)))
    out("%s doe %s -- the pilot: the command once, at the middle levels, on "
        "%s; nothing is kept (--no-pilot leaves it out):\n  %s" % (
            PROG, name, drivesmod.target_label(on[0].name,
                                               drivesmod.drive_of(on[0]))
            if per_drive else on[0].name, shown))
    sys.stdout.flush()
    work = tempfile.mkdtemp(prefix="qd-pilot-")
    saved = (args.store, args.no_store)
    args.store, args.no_store = work, False
    try:
        job = fleet_run(args, on, command, name, per_drive=per_drive)
        t = job.table
    finally:
        args.store, args.no_store = saved
        shutil.rmtree(work, ignore_errors=True)
    r = job.last[0]
    if r.outcome != fleet.OK:
        why = render.clip(r.error(), 200) or (
            ("exit %s" % r.rc) if r.rc not in (None, 0) else "")
        die("the pilot did not answer ok on %s: %s%s. Nothing was written: "
            "%s, or with --no-pilot name the response (--maximize COL)" % (
                r.host.name, r.outcome, (" (%s)" % why) if why else "",
                "give it a longer --timeout" if r.outcome == fleet.TIMEOUT
                else "fix the command"))
    ok = t.derive(rows=query.where(t, ["status=ok"]))
    own = set(["run", "host", "pass", "attempt"])
    for h in on:
        for k, _ in h.attrs:
            own.update([k, "attr_" + k])
    found = []
    for c in data_columns(t):
        if c in own or not ok.has(c) or ok.kind(c) != "num":
            continue
        vals = [row[ok.index(c)] for row in ok.rows if row[ok.index(c)]]
        found.append((c, vals[0] + ("" if len(vals) == 1 else
                                    " (first of %d rows)" % len(vals))))
    if not found:
        got = [c for c in data_columns(t) if c not in own]
        die("provost found no number in the pilot's answer%s: a response "
            "is a number the command prints. Have it print one (iperf3 -J, "
            "fio --output-format=json), or with --no-pilot name the column "
            "(--maximize COL)" % ((" (its columns: %s)" % ", ".join(got))
                                  if got else ", which was empty"))
    values = dict(found)
    listed, folded, groups = doemod.fold_columns([c for c, _ in found])
    if not listed:
        listed, folded = [c for c, _ in found], []
    lines = ["  the numbers provost found in its answer (%.2f s):" %
             (r.duration or 0.0)]
    lines.extend(render.render_rows(
        ["#", "column", "value"],
        [[str(i + 1), c, values[c]] for i, c in enumerate(listed)],
        numeric=[0], max_cell=120, width=width_of(args), indent="    "))
    if folded:
        lines.append("    and %d more, one for each item of a list (%s): "
                     "any of them can be named" % (len(folded),
                                                   ", ".join(groups)))
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()
    # a host setting is left as the host has it at the pilot (QD-081)
    own = set(f["name"] for f in factors if "qd_setting" in f)
    pilot = {"host": on[0].name, "seconds": round(r.duration or 0.0, 2),
             "levels": dict((n, v) for n, v in mids if n not in own),
             "command": shown}
    if per_drive:
        pilot["drive"] = drivesmod.drive_of(on[0])
    return pilot, found, r.duration or 0.0


def ask_responses(doemod, found):
    """The response, asked at a terminal: which of the pilot's numbers to
    improve, and which way.  Off a terminal, refused, naming the flag."""
    from . import firstrun
    names = [c for c, _ in found]
    listed, folded, groups = doemod.fold_columns(names)
    if not listed:
        listed, folded = names, []
    if not firstrun.at_terminal():
        die("which number is the response? --maximize COL or --minimize COL "
            "(the pilot found %s%s): nothing is asked, as nothing is "
            "attached to this terminal, and nothing was written" % (
                ", ".join(listed), (", and %d more in %s" % (
                    len(folded), ", ".join(groups))) if folded else ""))
    while True:
        a = firstrun.ask("  which to improve? its # or column (several: "
                         "1,3): ")
        if a is None:
            die("no response chosen: nothing was written")
        picked, bad = [], []
        for w in [w.strip() for w in a.split(",") if w.strip()]:
            if w.isdigit() and 1 <= int(w) <= len(listed):
                w = listed[int(w) - 1]
            if w not in names:
                bad.append(w)
            elif w not in picked:
                picked.append(w)
        if picked and not bad:
            break
        out("  %s: a # from 1 to %d, or a column the pilot found" % (
            ", ".join(bad) or "nothing chosen", len(listed)))
    got = []
    for c in picked:
        up = firstrun.agree("  %s: is higher better (maximize it)?" % c)
        if up is None:
            die("no direction for %s: nothing was written" % c)
        got.append((c, "maximize" if up else "minimize",
                    "as chosen at the pilot"))
    return got


def doe_sels(args, st, doemod, name, cfg, one=None):
    """The groups an analysis of the design `name` reads (QD-073), as
    doemod.selections chooses them from --per, --group and --block (qd
    web's picker chooses through it too, QD-085): [(drives.Selection or
    None, [its targets, host:drive])], None being every row with one value
    a point.  one: what needs a single group."""
    return doemod.selections(st, name, cfg, args.per, args.group,
                             args.block, one)


def sel_heading(sel, members):
    """'drive_model PM9A3: node01:/srv/a, node02:/srv/a' -- which rows."""
    if sel is None:
        return ""
    who = ", ".join(members[:6]) + (" and %d more" % (len(members) - 6)
                                    if len(members) > 6 else "")
    return "%s%s" % (sel.words(), (" (%s)" % who) if who and
                     (sel.group is None or who != sel.group) else "")


def doe_analyze_lines(args, st, doemod, rcfg, cols, sel, members):
    """`qd doe analyze`'s lines for one group (sel None: every row)."""
    report = None
    if args.report is not None:
        key = doemod.report_key(rcfg, cols)
        if key:
            key = doemod.sel_key(key, sel)
            report = doemod.report_dir(st, args.target, key,
                                       args.report or None)
    text, allr, effects, matrix = doemod.analyze(
        st, args.target, cols, args.agg, args.optimize, report=report,
        sel=sel)
    over = "the hosts that answered" if sel is None else \
        "its drives that answered" if sel.per != "host" or \
        doemod.has_drives(st, args.target) else "the host's answers"
    where = (", " + sel_heading(sel, members)) if sel is not None else ""
    if len(allr) == 1:
        rname, col, _, resp = allr[0]
        lv = dict((rid, " ".join("%s=%s" % kv for kv in levels))
                  for rid, _, levels in doemod.points(matrix))
        rows = [[str(rid), lv.get(rid, ""), str(n), num_or_blank(v)]
                for rid, v, n in resp]
        lines = ["%s doe -- %s%s: %s per point (%s over %s)" % (
            PROG, args.target, where, col, args.agg, over)]
        lines.extend(render.render_rows(
            ["point", "factors", "samples", col], rows,
            numeric=[0, 2, 3], width=width_of(args), indent="  "))
    else:
        # a column a response, blank where a point did not measure it
        vals = [dict((rid, v) for rid, v, _ in r[3]) for r in allr]
        rows = [[str(rid)] + [num_or_blank(d.get(rid)) for d in vals]
                for rid, _, _ in doemod.points(matrix)]
        lines = ["%s doe -- %s%s: %s per point (%s over %s; blank: not "
                 "measured)" % (PROG, args.target, where,
                                plural(len(allr), "response"), args.agg,
                                over)]
        lines.extend(render.render_rows(
            ["point"] + [r[0] for r in allr], rows,
            numeric=range(len(allr) + 1), width=width_of(args),
            indent="  "))
        named = ", ".join("%s=%s" % (r[0], r[1]) for r in allr
                          if r[0] != r[1])
        if named:
            import textwrap
            lines.extend(textwrap.wrap(
                "(the columns: %s)" % named,
                max(40, (width_of(args) or 80) - 2),
                initial_indent="  ", subsequent_indent="   ",
                break_on_hyphens=False))
    if sel is not None and sel.block:
        lines.append("  each %s's value at a point is an observation, in a "
                     "block of its own: doe's ANOVA has a Block row" %
                     sel.block)
    lines.append("")
    lines.append("  what moves each response: doe's main effects as "
                 "shares, largest first;")
    lines.append("  big: inside doe's %d%% Pareto line, with the level "
                 "that is best for it" % doemod.PARETO)
    lines.extend(doemod.ranking_lines(allr, effects, matrix,
                                      width_of(args)))
    lines.append("")
    lines.append("  doe analyze:")
    lines.extend("  " + ln for ln in text.splitlines())
    if report is not None:
        lines.extend(doe_report_lines(
            doemod, report, args,
            allr[0][1] if len(allr) == 1 and sel is None else None))
    return lines


def study_lines(args, st, studymod, names, indent="  "):
    """The designs of a study (QD-070) -- the screen, its follow-ups,
    every later round -- and how far each has got: (lines, measured,
    points)."""
    rows, total, measured = [], 0, 0
    for n in names:
        d = studymod.Design(st, n)
        total += len(d.points)
        measured += d.measured
        rows.append([n, d.operation.replace("_", "-"),
                     "%d/%d" % (d.measured, len(d.points)),
                     str(sum(len(rs) for rs in d.runs.values())),
                     d.follows.get("design", "") +
                     (" (%s)" % d.follows["response"]
                      if d.follows.get("design") and
                      d.follows.get("response") else ""),
                     " ".join(d.varied)])
    return render.render_rows(
        ["design", "type", "measured", "runs", "follows", "varies"],
        rows, numeric=[3], width=width_of(args), indent=indent), \
        measured, total


def study_tips(study):
    return [("%s compare --study %s" % (PROG, study),
             "every run of every design, each factor a column"),
            ("%s web" % PROG, "the study in a browser: sort, filter, chart")]


def doe_study_status(args, st, studymod, names):
    """qd doe status STUDY, when STUDY is no design's own name."""
    tl, measured, total = study_lines(args, st, studymod, names)
    lines = ["%s doe -- the study %s: %s, %d of %s measured" % (
        PROG, args.target, plural(len(names), "design"), measured,
        plural(total, "point"))]
    lines.extend(tl)
    lines.extend(next_steps([("%s doe status %s" % (PROG, names[-1]),
                              "one design's points")] +
                            study_tips(args.target)))
    sys.stdout.write(render.page(lines))
    return 0


def doe_next(args, st, doemod):
    """qd doe next SCREEN -c RESPONSE (QD-069): a central composite or
    Box-Behnken follow-up on the screen's few big factors, the rest held at
    their better level, written as a config `qd doe run --like` runs where
    the screen ran."""
    import json
    import textwrap
    screen = args.target
    row, cfg, smatrix = doemod.load(st, screen)
    cols = [c.strip() for c in (args.column or "").split(",") if c.strip()]
    if len(cols) != 1:
        names = [n for n, _, _ in doemod.specs(cfg)]
        die("a follow-up is for one response: -c NAME%s (%s doe analyze %s "
            "ranks what moves each)" % (
                (", one of %s" % ", ".join(names)) if names else
                " (a column, as qd show names it)", PROG, screen))
    (sel, members), = doe_sels(args, st, doemod, screen, cfg,
                               one="a follow-up")
    _, allr, effects, _ = doemod.analyze(st, screen, cols, sel=sel)
    rname, column, optimize, _ = allr[0]
    eff = effects.get(rname)
    if not eff:
        die("doe gave no main effects for %s%s: %s doe analyze %s -c %s "
            "says why" % (rname, (" (%s)" % sel.words()) if sel else "",
                          PROG, screen, cols[0]))
    best = doemod.best_levels(smatrix, eff, optimize, allr[0][3])
    picked = [f.strip() for f in (args.factors or "").split(",")
              if f.strip()]
    varied, held, said = doemod.choose(cfg, eff, best, picked)
    if not varied:
        die("nothing to fit a surface over: %s's %s %s; a central composite "
            "or Box-Behnken varies numbers (--factors names numeric ones)"
            % (rname, "chosen factors are" if picked else
               "big factors are", ", ".join(said) or "not numeric"))
    if len(varied) < doemod.MIN_FACTORS:
        # doe lays out no central composite or Box-Behnken over one factor
        # (pyDOE3 fails on it): a screen of one number, which qd doe init
        # --from makes easy, has no surface to follow it (QD-080)
        only = varied[0].get("name")
        others = [f.get("name") for f in cfg.get("factors") or []
                  if doemod.numeric(f) and f.get("name") != only]
        die("nothing to fit a surface over but %s: a central composite or "
            "Box-Behnken varies two numbers or more. %s" % (
                only, ("--factors names one; name another of the screen's "
                       "numbers too (--factors %s,%s)" % (only, others[0]))
                if picked and others else
                ("%s is the only number that moved %s in the screen; "
                 "--factors %s,%s varies %s too" % (
                     only, rname, only, others[0], others[0]))
                if others else
                ("the screen varied no other number: %s doe analyze %s -c "
                 "%s gives %s's best level" % (PROG, screen, rname, only))))
    budget = 30 if args.budget is None else args.budget
    if budget < 1:
        die("--budget wants a number of runs above 0")
    op, est, why, text = doemod.suggest(len(varied), budget)
    if op not in doemod.SURFACES:
        die("doe suggest, for %s with a budget of %d runs, chose %s, not a "
            "central composite or Box-Behnken:\n  %s\n(a larger --budget "
            "gives it room for one)" % (
                plural(len(varied), "numeric factor"), budget, op,
                "\n  ".join(why)))
    name, new = doemod.follow_up(screen, row, cfg, rname, column, optimize,
                                 varied, held, op,
                                 sel.group if sel is not None else None)
    if doemod.has_drives(st, screen):
        # the follow-up is for this group: --like runs it on the group's
        # drives, and its analysis reads them as this one did
        new["metadata"]["qd_group"] = sel.meta() if sel is not None else \
            {"per": "fleet"}
    path = args.output or (name + ".json")
    if os.path.exists(path):
        die("%s is there already: move it, or -o another file" % path)
    matrix = doemod.generate(new, doemod.seed_of(new))
    n = len(doemod.points(matrix))
    write_text(path, json.dumps(new, indent=2) + "\n")
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    pct = dict((f, p) for f, _, p in eff)

    def para(head, text):
        lines.extend(textwrap.wrap(text, wrap, initial_indent="  %-9s " % head,
                                   subsequent_indent=" " * 12,
                                   break_on_hyphens=False))
    lines = ["%s doe -- wrote %s: %s on %s, %s" % (
        PROG, path, op.replace("_", "-"), plural(len(varied), "factor"),
        plural(n, "point"))]
    para("for", "%s (%s, %s), as the screen %s ranked it%s" % (
        rname, column, "maximise" if optimize != "minimize" else "minimise",
        screen, (" for %s" % sel_heading(sel, members)) if sel is not None
        else ""))
    rows = [[f["name"], " / ".join(f["levels"]),
             "%.0f%%" % pct[f["name"]] if f["name"] in pct else "",
             "varied: the screen's range"] for f in varied]
    rows += [[nm, lv, "%.0f%%" % pct[nm] if nm in pct else "",
              "held: its better level" if how == "better" else
              "held: no effect seen, its first level"]
             for nm, lv, how in held]
    rows += [[k, v, "", "held, as in the screen"]
             for k, v in doemod.fixed_of(cfg)]
    lines.extend(render.render_rows(["factor", "level(s)", "effect", "why"],
                                    rows, width=width_of(args), indent="  "))
    for ln in said:
        para("note", ln)
    para("design", "%s, doe suggest's choice%s; doe generate lays out "
         "%s." % (op.replace("_", " "), (" (%s)" % " ".join(
             w.rstrip(".") for w in why[1:])) if len(why) > 1 else "",
             plural(n, "point")))
    for f, v in doemod.between(matrix, varied):
        para("warning", "%s's middle level is %s, and a count takes whole "
             "numbers: upgrade doe (doehelper 0.5.4 keeps it whole, "
             "DOE-005), or move a level of %s by one in %s so they sum to "
             "an even number" % (f, v, f, path))
    para("levels", "the screen's own range for each varied factor, not "
         "re-centred on its best corner: edit the levels in %s to move the "
         "region, then %s doe plan it" % (path, PROG))
    study = doemod.study_of(new, name)
    para("study", "%s, %s" % (study, "the screen's own" if study == screen
                               else "as %s is" % screen))
    lines.extend(next_steps([
        ("%s doe plan %s" % (PROG, path), "the points doe lays out"),
        ("%s doe check %s --like %s" % (PROG, path, screen),
         "its tool and every point's arguments, checked" if
         doemod.do_of(new) else
         "is the host ready for them: fio parses every point"),
        ("%s doe run %s --like %s" % (PROG, path, screen),
         ("measure them on the drives of %s %s that %s ran on" % (
             sel.per, sel.group, screen)) if sel is not None and
         sel.group is not None else
         ("measure them with %s's tool, as it ran it" % screen)
         if doemod.do_of(new) else
         "measure them on the host and target %s ran on" % screen)]))
    sys.stdout.write(render.page(lines))
    return 0


def doe_surface(args, st, doemod):
    """qd doe surface NAME -c RESPONSE (QD-071): doe's response surface for
    a central composite or Box-Behnken design -- its quadratic model and
    fit, the stationary point and its kind, the best point inside the
    design region -- and whether that optimum is inside the region (confirm
    it) or on its edge (another round)."""
    _, cfg, _ = doemod.load(st, args.target)
    cols = [c.strip() for c in (args.column or "").split(",") if c.strip()]
    if len(cols) > 1:
        die("a surface is of one response: -c COLUMN")
    rname, col, _ = doemod.surface_spec(cfg, cols[0] if cols else None)
    sels = doe_sels(args, st, doemod, args.target, cfg,
                    one="--json" if args.json else
                    "--report" if args.report is not None else None)
    lines = []
    for sel, members in sels:
        report = None
        if args.report is not None:
            key = doemod.sel_key(col, sel)
            report = doemod.report_dir(st, args.target, key,
                                       args.report or None)
        s = doemod.surface(st, args.target, col, args.agg, report=report,
                           grid=args.json, sel=sel)
        if args.json:
            import json
            sys.stdout.write(json.dumps(s, indent=1, sort_keys=True) + "\n")
            return 0
        if lines:
            lines.append("")
        lines.extend(doe_surface_lines(args, doemod, s, rname, col, report,
                                       sel, members))
    sys.stdout.write(render.page(lines))
    return 0


def doe_surface_lines(args, doemod, s, rname, col, report, sel, members):
    """`qd doe surface`'s lines for one group (sel None: every row)."""
    import textwrap
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    lines = ["%s doe surface -- %s%s: %s (%s, %s), %d of %d points "
             "measured" % (
                 PROG, s["design"],
                 (", " + sel_heading(sel, members)) if sel is not None
                 else "", rname, col,
                 "maximise" if s["optimize"] != "minimize" else "minimise",
                 s["measured"], s["total"])]

    def para(head, text, first=None):
        lines.extend(textwrap.wrap(
            text, wrap, initial_indent=first or "  %-10s " % head,
            subsequent_indent=" " * 13, break_on_hyphens=False))

    def num(v):
        return stats.fmt_num(v) if v is not None else "?"

    fit, m = s["fit"], s["model"]
    if m["terms"]:
        eq = []
        for t, b in m["terms"]:
            term = "" if t == "intercept" else " " + t
            eq.append(("%s %s%s" % ("-" if b < 0 else "+", num(abs(b)), term))
                      if eq else "%s%s" % (num(b), term))
        para("model", "doe's %s fit, each factor coded -1 to +1 over its "
             "levels: %s = %s" % (m["kind"], rname, " ".join(eq)))
    figs = []
    if fit["r_squared"] is not None:
        figs.append("R2 %.4f" % fit["r_squared"])
    if fit["adj_r_squared"] is not None:
        figs.append("adjusted %.4f" % fit["adj_r_squared"])
    if fit["predicted_r_squared"] is not None:
        figs.append("predicted %.4f" % fit["predicted_r_squared"])
    lof = fit["lack_of_fit"]
    if lof and lof["p"] is not None:
        figs.append("lack of fit p=%.4f (%s)" % (
            lof["p"], "the model misses structure" if lof["p"] < 0.05 else
            "none detected"))
    else:
        figs.append("lack of fit: doe gave none (no repeated points)")
    if fit["model"]:
        para("fit", "%s: %s" % (fit["model"], "; ".join(figs)))
    sp = s["stationary"]
    if sp:
        para("stationary", "a %s, %s design region: %s = %s%s" % (
            sp["kind"].replace("_", " "),
            "inside the" if sp["inside"] else "outside the",
            rname, num(sp["predicted"]),
            (", give or take %s (doe's cross-validated error; it gives no "
             "prediction interval)" % num(fit["rmse_cv"]))
            if fit["rmse_cv"] is not None else ""))
        rows = [[f, sp["settings"].get(f, ""),
                 "%+.3f" % sp["coded"][f] if sp["coded"].get(f) is not None
                 else ""] for f in s["factors"]]
        best = s["optimum"]
        if best:
            for r in rows:
                r.append(best["settings"].get(r[0], ""))
                c = best["coded"].get(r[0])
                r.append("%+.3f" % c if c is not None else "")
        lines.extend(render.render_rows(
            ["factor", "stationary", "coded"] +
            (["best inside", "coded"] if best else []), rows,
            numeric=[1, 2, 3, 4], width=width_of(args), indent="    "))
    best = s["optimum"]
    if best and best["predicted"] is not None:
        para("best", "inside the design region (doe optimize): %s = %s at "
             "%s" % (rname, num(best["predicted"]), " ".join(
                 "%s=%s" % kv for kv in sorted(
                     best["settings"].items(),
                     key=lambda kv: s["factors"].index(kv[0])
                     if kv[0] in s["factors"] else 0))))
    para("so", s["verdict"]["text"])
    if report is not None:
        lines.extend(doe_report_lines(doemod, report, args,
                                      col if sel is None else None))
    tips = []
    if report is None:
        tips.append(("%s doe surface %s -c %s%s --report" % (
            PROG, args.target, shlex.quote(rname),
            (" --per %s --group %s" % (sel.per, shlex.quote(sel.group)))
            if sel is not None and sel.group is not None else ""),
            "doe's surface plots, and its report, kept for qd web"
            if sel is None else "doe's surface plots, and its report"))
    tips.append(("%s web" % PROG, "the contours, on the design's page"
                 + (" (every drive pooled)" if sel is not None else "")))
    lines.extend(next_steps(tips))
    return lines


def optimize_start(st, doemod, studymod, target, column):
    """The design `qd doe optimize TARGET` starts from: TARGET itself when
    it names a design (a round's: the design its optimize started from);
    in a study, the design an optimize of this response began from, else
    the latest central composite or Box-Behnken that is no round."""
    if doemod.exists(st, target):
        _, cfg, matrix = doemod.load(st, target)
        meta = cfg.get("metadata") or {}
        rd = meta.get("qd_round") if isinstance(meta, dict) else None
        if isinstance(rd, dict) and rd.get("start"):
            return rd["start"]
        if (matrix.get("operation") or "") in doemod.SURFACES:
            return target
        # a screen's name is its study's: its follow-ups are there
        if not studymod.members(st, target):
            die("%s is a %s: optimize starts from a central composite or "
                "Box-Behnken follow-up (%s doe next %s -c RESPONSE writes "
                "one)" % (target, (matrix.get("operation") or "design")
                          .replace("_", " "), PROG,
                          doemod.study_of(cfg, target)))
    names = studymod.study_or_die(st, target)
    for n in names:
        _, cfg, _ = doemod.load(st, n)
        meta = cfg.get("metadata") or {}
        mark = meta.get("qd_optimize") if isinstance(meta, dict) else None
        if isinstance(mark, dict):
            sp = doemod.specs(cfg, [column] if column else None)
            if column is None and mark.get("response"):
                return n
            if sp and sp[0][0] == mark.get("response"):
                return n
    starts = []
    for n in names:
        _, cfg, matrix = doemod.load(st, n)
        meta = cfg.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("qd_round"):
            continue
        if (matrix.get("operation") or "") in doemod.SURFACES:
            starts.append(n)
    if not starts:
        die("the study %s has no central composite or Box-Behnken design "
            "to start from: %s doe next %s -c RESPONSE writes one, and %s "
            "doe run FOLLOWUP.json --like %s measures it"
            % (target, PROG, names[0], PROG, names[0]))
    return starts[-1]


def doe_optimize(args, st, doemod):
    """qd doe optimize STUDY -c RESPONSE --budget N (QD-072): further
    rounds, run by qd on the study's host and target until an optimum is
    found -- doe's steepest path while the best point is on the region's
    edge, a design around the best point measured, doe next-batch inside
    it, confirmation runs at doe's predicted optimum -- then the
    recommendation."""
    from . import optimize as optmod, study as studymod
    if args.budget is None:
        die("how many runs may it make? --budget N: every round's points "
            "count, it never makes more, and the runs an interrupted "
            "optimize made count too (%s doe optimize %s --budget 60)"
            % (PROG, args.target))
    if args.budget < 1:
        die("--budget wants a number of runs above 0")
    if args.min_gain < 0:
        die("--min-gain wants a percentage, 0 or more")
    for on, flag in ((args.every, "--every"), (args.dry_run, "--dry-run"),
                     (args.no_store, "--no-store"),
                     (args.blocks_by, "--blocks-by"), (args.redo, "--redo"),
                     (getattr(args, "like", None), "--like"),
                     (getattr(args, "drives_together", False),
                      "--drives-together (it measures drives as its start "
                      "design did)")):
        if on:
            die("optimize runs every round itself, on the hosts its study "
                "ran on, and files each one: it takes no %s" % flag)
    if args.servers or args.server or args.layout or args.select or \
            getattr(args, "rerun", None):
        die("optimize runs on the hosts its study ran on, so it takes no -s, "
            "-S, --layout, --select or --rerun")
    cols = [c.strip() for c in (args.column or "").split(",") if c.strip()]
    if len(cols) > 1:
        die("optimize is for one response: -c COLUMN")
    start = optimize_start(st, doemod, studymod, args.target,
                           cols[0] if cols else None)
    row, cfg, matrix = doemod.load(st, start)
    if row.get("blocks_by"):
        die("%s ran its blocks by %s, and optimize runs every point on the "
            "same hosts: start from a design run without --blocks-by"
            % (start, row["blocks_by"]))
    varied, held = doemod.settings_of(cfg)
    if varied or held:
        # QD-081 sets them in qd doe run; optimize's rounds do not yet,
        # and a round measured at the host's own values would mislead
        die("%s sets host settings (%s), which optimize does not set yet: "
            "run its follow-up with %s doe next %s -c COLUMN and %s doe run "
            "FOLLOWUP.json --like %s instead" % (
                start, ", ".join(s.name for s in varied + [
                    s for s, _ in held]), PROG, start, PROG, start))
    (sel, members), = doe_sels(args, st, doemod, start, cfg,
                               one="optimize")
    if doemod.do_of(cfg):
        return optimize_do(args, st, doemod, optmod, start, row, cfg,
                           matrix, cols, sel)
    hs = like_hosts(args, st, doemod, start)
    template = row.get("command") or doemod.command_of(cfg)
    per_drive = drivesmod.uses(template) and drivesmod.named(hs)
    meta = cfg.get("metadata") or {}
    mode = (meta.get("qd_drives") if isinstance(meta, dict) else None) or \
        drivesmod.EACH
    targets = []
    if per_drive:
        # the start design's drives, of the group optimised
        targets = [t for t in drivesmod.targets(hs)
                   if sel is None or sel.wants_target(t)]
        keep = set(t.name for t in targets)
        hs = [h for h in hs if h.name in keep]
    check_limit(args, hs)
    need = doemod.timeout_of(cfg)
    if need and need > args.timeout:
        warn("%s: --timeout %gs, as the config's metadata.qd_timeout asks "
             "(a point runs longer than %gs)" % (start, need, args.timeout))
        args.timeout = need
    prov = filing.Provost(st)
    prov.require("keep the measurements")
    fixed = doemod.fixed_of(cfg)
    pts = doemod.points(matrix)
    # the guard before anything runs: the target is the study's own (its
    # fixed factors, its drives), and every round keeps it
    first = doemod.substitute(template, pts[0][2] if pts else [], fixed)
    for t in targets or [None]:
        check_danger(drivesmod.fill(first, t) if t is not None else first,
                     args.yes, "doe optimize")

    def say(text):
        # with --json, stdout is the report alone: the rounds go to stderr
        (sys.stderr if args.json else sys.stdout).write(text + "\n")

    def run_point(name, rid, levels):
        command = doemod.substitute(template, levels, fixed)
        for t in targets or [None]:
            check_danger(drivesmod.fill(command, t) if t is not None
                         else command, args.yes, "doe optimize")
        factors = storemod.join_attrs(levels)
        runs = drive_runs(targets, mode, [], True) if per_drive else \
            [(hs, None, None, "")]
        for on, together, note, what in runs:
            extra = {"group": name, "part": str(rid), "factors": factors}
            if note:
                extra["notes"] = note
            job = fleet_run(args, on, command, name,
                            context=[("design", name), ("point", str(rid))] +
                            [(k, v) for k, v in levels],
                            extra=extra, per_drive=per_drive,
                            together=together)
            h = outcome_counts(job.last) if job else {}
            say("%s doe %s -- point %d (%s)%s: %d/%d ok  (%s)" % (
                PROG, name, rid, factors, what, h.get(fleet.OK, 0),
                len(job.last) if job else len(on),
                job.entry.id if job and job.entry else "not kept"))
            if job is not None and job.interrupted:
                die("interrupted (Ctrl-C) at %s point %d, which is kept as "
                    "not measured: the same command again carries on from "
                    "there (the runs made so far count against --budget)"
                    % (name, rid), 130)

    cost = len(drivesmod.slots(targets)) \
        if per_drive and mode != drivesmod.TOGETHER else 1
    opt = optmod.Optimizer(st, prov, start, cols[0] if cols else None,
                           args.agg, args.budget, args.confirm_runs,
                           args.batch, args.strategy, args.min_gain,
                           run_point, say, sel=sel, cost=cost)
    opt.begin()
    say("%s doe optimize -- %s: %s (%s, %s) from %s, on %s%s; %d of a "
        "budget of %s spent%s" % (
            PROG, opt.study, opt.rname, opt.column,
            "maximise" if opt.direction != "minimize" else "minimise",
            start, ", ".join(h.name for h in hs),
            drives_words(targets, sel) if per_drive else "", opt.spent(),
            plural(args.budget, "run"),
            ("; a point is %d runs, a drive at a time" % cost)
            if cost > 1 else ""))
    opt.loop()
    rep = opt.report()
    rep["drives"] = [drivesmod.target_label(t.name, drivesmod.drive_of(t))
                     for t in targets]
    if args.json:
        import json
        sys.stdout.write(json.dumps(rep, indent=1, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render.page(optimize_lines(args, rep)))
    return 0 if rep["stop"]["reason"] == "converged" else 1


def optimize_do(args, st, doemod, optmod, start, row, cfg, matrix, cols,
                sel):
    """qd doe optimize from a design whose points run a `qd do` tool
    (QD-084): every round's points run the tool once each, here, on the
    hosts the start design gave it ({hosts}) and holding what it held."""
    template = row.get("command") or doemod.do_of(cfg)
    fixed = doemod.fixed_of(cfg)
    got = (cfg.get("metadata") or {}).get("qd_do_hosts") or []
    hs = do_hosts(got)
    check_limit(args, hs)
    prov = filing.Provost(st)
    prov.require("keep the measurements")
    pts = doemod.points(matrix)
    work = tempfile.mkdtemp(prefix="qd-doe-do-")
    try:
        hosts_file = os.path.join(work, "hosts.txt")
        fx = list(fixed) + ([(doemod.DO_HOSTS, hosts_file)] if got else [])
        # the guard before anything runs, as qd doe run's
        first = doemod.do_argv(template, pts[0][2] if pts else [], fx)
        cmdline = " ".join(shlex.quote(a) for a in first)
        policymod.check_do(policy_of(args), cmdline)
        check_danger(cmdline, args.yes, "doe optimize")
        run = resolve_argv(first)
        tool = tools.tool_of(run)[0]
        if not do_runnable(run):
            hint = tools.install_hint(tool)
            die("%s: cannot run %s, its tool: not installed here%s" % (
                start, first[0], ("\n  " + hint) if hint else ""), 127)
        if got:
            plain = tool not in tools.READS_ATTRIBUTES
            write_text(hosts_file, "".join(h.token(plain=plain) + "\n"
                                           for h in hs))

        def say(text):
            (sys.stderr if args.json else sys.stdout).write(text + "\n")

        def run_point(name, rid, levels):
            argv = doemod.do_argv(template, levels, fx)
            line = " ".join(shlex.quote(a) for a in argv)
            policymod.check_do(policy_of(args), line)
            check_danger(line, args.yes, "doe optimize")
            factors = storemod.join_attrs(levels)
            rc, entry, added, _, _, took = do_once(
                resolve_argv(argv), st, prov, tool, name, line,
                tempfile.mkdtemp(prefix="point-", dir=work),
                context=[("design", name), ("point", str(rid))] +
                list(levels),
                extra={"group": name, "part": str(rid), "factors": factors},
                tee=False, part=str(rid))
            say("%s doe %s -- point %d (%s): exit %d after %ss, %s  (%s)" % (
                PROG, name, rid, factors, rc, took,
                plural(len(added), "table"), entry.id))
            if rc in (130, -2):
                die("interrupted (Ctrl-C) at %s point %d, which is kept as "
                    "not measured: the same command again carries on from "
                    "there (the runs made so far count against --budget)"
                    % (name, rid), 130)

        opt = optmod.Optimizer(st, prov, start, cols[0] if cols else None,
                               args.agg, args.budget, args.confirm_runs,
                               args.batch, args.strategy, args.min_gain,
                               run_point, say, sel=sel)
        opt.begin()
        say("%s doe optimize -- %s: %s (%s, %s) from %s, a run of %s a "
            "point from here%s; %d of a budget of %s spent" % (
                PROG, opt.study, opt.rname, opt.column,
                "maximise" if opt.direction != "minimize" else "minimise",
                start, tool, (", on %s in {hosts}" % plural(len(hs), "host"))
                if got else "", opt.spent(), plural(args.budget, "run")))
        opt.loop()
        rep = opt.report()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    rep["drives"] = []
    if args.json:
        import json
        sys.stdout.write(json.dumps(rep, indent=1, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render.page(optimize_lines(args, rep)))
    return 0 if rep["stop"]["reason"] == "converged" else 1


def optimize_lines(args, rep):
    """`qd doe optimize`'s report: why it stopped, every round, and the
    recommendation."""
    import textwrap
    wrap = max(40, min(width_of(args) or 80, 100) - 2)
    num = stats.fmt_num
    stop = rep["stop"]
    g = rep.get("group") or {}
    lines = ["", "%s doe optimize -- %s%s: %s, %s" % (
        PROG, rep["study"], (" (%s %s)" % (g["per"], g["group"]))
        if g.get("group") else "", rep["response"], {
            "converged": "an optimum found",
            "budget": "stopped: the budget",
            "stalled": "stopped: it cannot go on"}.get(stop["reason"],
                                                       stop["reason"]))]

    def para(head, text):
        lines.extend(textwrap.wrap(text, wrap, initial_indent="  %-10s " % head,
                                   subsequent_indent=" " * 13,
                                   break_on_hyphens=False))

    para("why", stop["text"])
    para("budget", "%d of %s made (%d in this run)" % (
        rep["spent"], plural(rep["budget"], "run"), rep["ran"]))
    rows = [[str(r["round"]), r["design"], r["kind"],
             "%d/%d" % (r["measured"], r["points"]), str(r["runs"]),
             num(r["best"]) if r["best"] is not None else "", r["note"]]
            for r in rep["rounds"]]
    lines.extend(render.render_rows(
        ["round", "design", "kind", "measured", "runs", "best", "what"],
        rows, numeric=[0, 4, 5], width=width_of(args), indent="  "))
    rec = rep["recommended"]
    if not rec:
        para("so", "nothing measured %s, so there is nothing to recommend"
             % rep["response"])
        return lines
    lines.append("")
    want = "maximum" if rep["optimize"] != "minimize" else "minimum"
    para("recommend", {
        "confirmed": "the settings confirmed at doe's predicted %s" % want,
        "confirmation": "the settings of the latest confirmation runs (not "
                        "yet confirmed by the rule)",
        "measured": "the best settings measured (not confirmed)"}.get(
            rec["source"], rec["source"]))
    start = rep["starting"]["settings"]
    rows = [[f, start.get(f, ""), rec["settings"].get(f, "")]
            for f in rep["factors"]]
    lines.extend(render.render_rows(["factor", "starting", "recommended"],
                                    rows, numeric=[1, 2],
                                    width=width_of(args), indent="    "))
    if rep["held"]:
        para("held", " ".join("%s=%s" % (k, v) for k, v in rep["held"]))
    m = rec["measured"]
    para("measured", "%s = %s, %s" % (
        rep["response"], num(m["mean"]),
        "mean of %d runs (%s to %s%s)" % (
            m["n"], num(m["min"]), num(m["max"]),
            (", sd %s" % num(m["sd"])) if m["sd"] is not None else "")
        if m["n"] > 1 else "one run"))
    if rec["predicted"] is not None:
        para("predicted", "%s%s (doe's model; the spread is twice its "
             "cross-validated error, as doe gives no prediction interval)"
             % (num(rec["predicted"]),
                (" +/- %s" % num(rec["interval"]))
                if rec["interval"] is not None else ""))
    sm = rep["starting"]["measured"]
    if sm is not None:
        ch = rep["change"]
        para("starting", "%s = %s at the centre of %s%s" % (
            rep["response"], num(sm), rep["starting"]["design"],
            (": the recommendation is %.1f%% %s" % (
                abs(ch), "better" if ch >= 0 else "worse"))
            if ch is not None else ""))
    else:
        para("starting", "the centre of %s was not measured"
             % rep["starting"]["design"])
    reg = ", ".join("%s %s to %s" % (f, num(rep["region"][f][0]),
                                     num(rep["region"][f][1]))
                    for f in rep["factors"] if f in rep["region"])
    ov = rep["overall"]
    if rec["source"] == "confirmed":
        text = "a local %s, the best of the region searched (%s)" % (
            want, reg)
    else:
        text = "not a confirmed %s: the best measured in the region "             "searched (%s)" % (want, reg)
    if ov["best"]:
        text += ", and the best the study has measured anywhere (%s)%s" % (
            plural(ov["points"], "point"),
            "; a region not searched may still hold a better one"
            if rec["source"] == "confirmed" else "")
    else:
        b = ov["better"][0]
        text += "; the study measured better elsewhere: %s = %s at %s "             "point %d (%s)" % (rep["response"], num(b["value"]),
                               b["design"], b["point"], " ".join(
                                   "%s=%s" % kv for kv in
                                   sorted(b["levels"].items())))
    para("optimum", text)
    para("command", rec["command"])
    if rep.get("drives"):
        g = rep.get("group") or {}
        para("on", "%s: %s%s" % (
            ("each drive of %s %s" % (g["per"], g["group"]))
            if g.get("group") else "each drive it ran on",
            ", ".join(rep["drives"]),
            ", {drive} being each one's file"
            if "{drive}" in rec["command"] else ""))
    tips = [("%s compare --study %s -c %s" % (PROG, rep["study"],
                                              rep["response"]),
             "every run of every round")]
    if stop["reason"] != "converged":
        tips.insert(0, ("%s doe optimize %s -c %s%s --budget %d" % (
            PROG, rep["study"], rep["response"],
            (" --per %s --group %s" % (g["per"], shlex.quote(g["group"])))
            if g.get("group") else "", rep["budget"] +
            max(10, rep["budget"] // 2)),
            "carry on from here with a larger budget"))
    lines.extend(next_steps(tips))
    return lines


def doe_report_lines(doemod, report, args, column=None):
    """Where doe's report and plots were kept, and how to see them."""
    html, plots = doemod.report_files(report)
    lines = [""]
    if html:
        lines.append("  doe's report: %s" % os.path.join(report, html))
    else:
        lines.append("  doe made no HTML report (its plots and results are "
                     "in %s)" % report)
    lines.append("  %s in %s%s" % (
        plural(len(plots), "plot"), report,
        (": " + ", ".join(plots)) if plots else ""))
    if not args.report and column:
        lines.append("  %s web links it from the design's page (column %s)"
                     % (PROG, column))
    return lines


def refuse_unset(doemod, cfg, path, template, action):
    """Refused, before anything runs: a fixed factor still <...> (QD-082)
    that the command or a host setting would use -- the peer, the NIC, the
    file only the user knows."""
    left = [(k, v) for k, v in doemod.unset_fixed(cfg)
            if k in doemod.names_used(cfg, template)]
    if left:
        die("qd doe %s %s: %s %s not given yet (%s): %s" % (
            action, path, " and ".join(k for k, _ in left),
            "is" if len(left) == 1 else "are",
            "; ".join("%s is %s" % (k, v.strip()) for k, v in left),
            doemod.unset_words(cfg, path, left)[1]))


def doe_run(args, st, doemod):
    from . import split as splitmod
    cmd = strip_dashes(args.command)
    cfg = doemod.read_config(args.target)
    like = getattr(args, "like", None)
    if like:
        lrow, lcfg = like_design(args, st, doemod, like, cfg)
    tool = do_template(args, doemod, cfg, cmd, lcfg if like else None)
    if tool is not None:
        return doe_do_run(args, st, doemod, cfg, tool, like,
                          lcfg if like else None)
    template = " ".join(cmd) or doemod.command_of(cfg) or \
        (lrow.get("command", "") if like else "")
    if not template:
        die("a design runs a command with its factors in braces: %s doe run "
            "CONFIG -s hosts -- 'iperf3 -c peer -P {streams}' (or the "
            "config's metadata.qd_command)" % PROG)
    refuse_unset(doemod, cfg, args.target, template, args.action)
    name = doemod.design_name(cfg, args.target, args.name)
    need = doemod.timeout_of(cfg)
    if need and need > args.timeout:
        warn("%s: --timeout %gs, as the config's metadata.qd_timeout asks "
             "(a point runs longer than %gs)" % (name, need, args.timeout))
        args.timeout = need
    prov = filing.Provost(st)
    prov.require("keep the measurements")
    new = not doemod.exists(st, name)
    if not new:
        row, old, matrix = doemod.load(st, name)
        if doemod.do_of(old):
            die("the design %s runs a qd do tool once a point, from here (%s),"
                " not a command on each host: --do, or --name a new design"
                % (name, row.get("command")))
        if doemod.fixed_of(old) != doemod.fixed_of(cfg):
            die("the design %s was run with other fixed factors (%s): "
                "--name a new design for these" % (name, " ".join(
                    "%s=%s" % kv for kv in doemod.fixed_of(old)) or "none"))
        if row.get("command") != template:
            die("the design %s was run with another command (%s): --name "
                "a new one for this command" % (name, row.get("command")))
        if (row.get("blocks_by") or "") != (args.blocks_by or ""):
            die("the design %s was run %s: give the same, or --name a new "
                "design" % (name, ("--blocks-by " + row["blocks_by"])
                            if row.get("blocks_by") else "without --blocks-by"))
        if settings_key(doemod, old) != settings_key(doemod, cfg):
            die("the design %s was run with other host settings (%s): "
                "--name a new design for these" % (name, ", ".join(
                    s.shown() for s in doemod.settings_of(old)[0] +
                    [s for s, _ in doemod.settings_of(old)[1]]) or "none"))
    else:
        seed = doemod.seed_of(cfg, args.seed)
        matrix = doemod.generate(cfg, seed)
    pts = doemod.points(matrix)
    fixed = doemod.fixed_of(cfg)
    # the factors that are the host's own settings (QD-081): set on the
    # host at each point, not put into the command
    varied, held = doemod.settings_of(cfg)
    hostset = set(s.name for s in varied)
    left = [f for f in doemod.unused(template, pts[0][2] if pts else [])
            if f not in hostset]
    if left:
        warn("the command does not use %s: those factors will not change "
             "anything" % ", ".join("{%s}" % f for f in left))
    if like:
        hs = like_hosts(args, st, doemod, like)
        if template != lrow.get("command"):
            warn("--like %s: this is not the command %s ran (%s)" % (
                like, like, lrow.get("command")))
    else:
        hs = collect(args)
    drivesmod.check(hs, template, [f for f, _ in (pts[0][2] if pts else [])] +
                    [k for k, _ in fixed])
    per_drive = drivesmod.uses(template) and drivesmod.named(hs)
    mode = drives_mode(args, cfg if new else old, like and lcfg, name, new,
                       per_drive)
    sel = drivesmod.from_meta((cfg.get("metadata") or {}).get("qd_group")) \
        if per_drive else None
    if sel is not None and sel.group is None:
        sel = None
    if like:
        ts = drivesmod.targets(hs) if per_drive else hs
        if sel is not None:
            ts = [t for t in ts if sel.wants_target(t)]
            if not ts:
                die("--like %s: none of its drives is in %s %s, the group "
                    "%s was made for" % (like, sel.per, sel.group,
                                          args.target))
            keep = set(t.name for t in ts)
            hs = [h for h in hs if h.name in keep]
        out("%s doe %s -- like %s: on %s %s%s, with %s, holding what it "
            "held (%s)" % (
                PROG, name, like, "its host" if len(hs) == 1 else
                "its %d hosts" % len(hs), ", ".join(h.name for h in hs),
                drives_words(ts, sel) if per_drive else "",
                "its command" if template == lrow.get("command") else
                "another command", " ".join(
                    "%s=%s" % kv for kv in doemod.fixed_of(lcfg)) or
                "nothing"))
    check_limit(args, hs)
    blocks = None
    if args.blocks_by:
        groups = splitmod.by_attr(hs, args.blocks_by)
        nblocks = len(set(b for _, b, _ in pts))
        if len(groups) < nblocks:
            die("the design has %d blocks but --blocks-by %s gives %s"
                % (nblocks, args.blocks_by, plural(len(groups), "group")))
        blocks = dict((i + 1, members) for i, (_, members)
                      in enumerate(groups))
        if len(groups) > nblocks:
            warn("the design has %s and --blocks-by %s gives %d groups: %s "
                 "will not be measured" % (
                     plural(nblocks, "block"), args.blocks_by, len(groups),
                     ", ".join(g for g, _ in groups[nblocks:])))

    def targets_of(hosts):
        ts = drivesmod.targets(hosts)
        return [t for t in ts if sel is None or sel.wants_target(t)]

    done = doemod.point_runs(st, name)
    worst, ran = 0, 0
    answered_on, missed = set(), {}
    # every point's command is checked before the first runs: a point the
    # guard refuses half way through would leave the design half measured
    for rid, blk, levels in pts:
        if not doemod.answered(done.get(rid, [])) or args.redo or per_drive:
            command = doemod.substitute(template, levels, fixed)
            if per_drive:
                for t in targets_of(blocks[blk] if blocks else hs):
                    check_danger(drivesmod.fill(command, t), args.yes,
                                 "doe %s" % args.action)
            else:
                check_danger(command, args.yes, "doe %s" % args.action)
    hset = None
    if (varied or held) and args.action == "run":
        hset = HostSettings(args, st, prov, doemod, name, varied, held)
        hset.check([p for p in pts if not doemod.answered(done.get(p[0], []))
                    or args.redo or per_drive], len(hs))
    if args.action == "check":
        # QD-079: every host (and drive) asked whether it is ready for
        # these points, after the same checks a run makes; nothing is
        # filed, and the design is not either
        todo = [(rid, doemod.substitute(template, levels, fixed))
                for rid, _, levels in pts
                if not doemod.answered(done.get(rid, [])) or args.redo or
                per_drive]
        on = hs
        if blocks:
            keep = set(h.name for members in blocks.values()
                       for h in members)
            on = [h for h in hs if h.name in keep]
        return doe_check(args, doemod, cfg, name, matrix, todo,
                         targets_of(on) if per_drive else on, per_drive,
                         mode)
    if hset is not None and args.dry_run:
        for ln in hset.plan_lines(pts):
            out(ln)
        hset = None
    elif hset is not None:
        # read and kept before the design is filed: a host that cannot be
        # read runs nothing, and a run no host can read files nothing
        keep = hset.keep(play_hosts(hs, blocks))
        names = set(h.name for h in keep)
        hs = [h for h in hs if h.name in names]
        if blocks:
            blocks = dict((b, [h for h in members if h.name in names])
                          for b, members in blocks.items())
    if new and not args.dry_run:
        if per_drive:
            meta = cfg.setdefault("metadata", {})
            if isinstance(meta, dict):
                meta["qd_drives"] = mode
        # filed only now, every check passed: a run refused before here
        # leaves no design behind tied to the command it refused.  Nor
        # does a dry run (QD-078): it runs nothing, so the config can
        # still change -- the file on the drive, the command -- before
        # the first real run
        doemod.file_design(st, prov, name, template, seed, args.blocks_by,
                           cfg, matrix)
        st.reset()
        done = doemod.point_runs(st, name)
    # a dry run's count: the points that would be measured, and the runs
    # that would measure them (a point is a run per drive slot on drives)
    dry_points, dry_runs = set(), 0
    stopped_by = None
    try:
        for rid, blk, levels in pts:
            hosts = blocks[blk] if blocks else hs
            command = doemod.substitute(template, levels, fixed)
            factors = storemod.join_attrs(levels)
            context = [("design", name), ("point", str(rid))] + \
                [(k, v) for k, v in levels]
            filed_factors = factors
            if not per_drive:
                if doemod.answered(done.get(rid, [])) and not args.redo:
                    continue
                runs = [(hosts, None, None, "")]
            else:
                runs = drive_runs(targets_of(hosts), mode, done.get(rid, []),
                                  args.redo)
            if hset is not None and runs:
                # the point's settings first, read back: measured only
                # where they took, and what was read back is a column
                hosts, actual, interrupted = hset.set_point(hosts, levels,
                                                            rid)
                if interrupted:
                    stopped_by = (rid, "interrupted (Ctrl-C)")
                    break
                if not hosts:
                    out("%s doe %s -- point %d/%d (%s): not measured, its "
                        "settings took on no host" % (
                            PROG, name, rid, len(pts), factors))
                    worst = max(worst, 1)
                    continue
                context += actual
                filed_factors = storemod.join_attrs(list(levels) + actual)
                runs = [(hosts, None, None, "")] if not per_drive else \
                    drive_runs(targets_of(hosts), mode, done.get(rid, []),
                               args.redo)
            failed_here = []
            for on, together, note, what in runs:
                extra = {"group": name, "part": str(rid),
                         "factors": filed_factors}
                if note:
                    extra["notes"] = note
                job = fleet_run(args, on, command, name, context=context,
                                extra=extra, per_drive=per_drive,
                                together=together)
                if job is None:
                    # --dry-run: the command was printed, nothing ran
                    dry_points.add(rid)
                    dry_runs += 1
                    continue
                ran += 1
                worst = max(worst, job.rc)
                for r in job.last:
                    who = drivesmod.target_label(r.host.name,
                                                 drivesmod.drive_of(r.host))
                    if r.outcome == fleet.OK:
                        answered_on.add(who)
                    else:
                        missed.setdefault(who, r.outcome)
                        if r.host.name not in failed_here:
                            failed_here.append(r.host.name)
                h = outcome_counts(job.last)
                out("%s doe %s -- point %d/%d (%s)%s: %d/%d ok  (%s)" % (
                    PROG, name, rid, len(pts), factors, what,
                    h.get(fleet.OK, 0), len(job.last),
                    job.entry.id if job.entry else "not kept"))
                if hset is not None and (job.interrupted or job.stopped):
                    # a design that changes its hosts stops here, and they
                    # are put back (below) before qd says so
                    stopped_by = (rid, "interrupted (Ctrl-C)"
                                  if job.interrupted else job.stopped)
                    break
            if stopped_by is not None:
                break
            if hset is not None and failed_here:
                # put back at once where the point failed: the next point
                # sets its own values there again
                hset.put_back(failed_here, "point %d failed there" % rid)
    finally:
        if hset is not None:
            hset.put_back(None, "the run %s" % (
                "ended" if stopped_by is None else "stopped"))
    st.reset()
    gone = [h for h in missed if h not in answered_on]
    if gone:
        # a host that answered at no point: said, never skipped in silence
        warn("%s answered at none of the %s run here (%s)%s: %s points "
             "there are not measured" % (
                 ", ".join(gone), plural(ran, "point"),
                 ", ".join("%s %s" % (h, missed[h]) for h in gone),
                 (" -- %s ran there; has it gone?" % like) if like else "",
                 "their" if len(gone) > 1 else "its"))
    measured = sum(1 for rs in doemod.point_runs(st, name).values()
                   if doemod.answered(rs))
    if hset is not None and (hset.failed or hset.skipped):
        # a setting not put back, or a point a host did not measure
        # because its settings did not take there: said above, and not 0
        worst = max(worst, 1)
    if stopped_by is not None:
        rid, why = stopped_by
        # the settings were put back above, or said where they were not
        tail = "%s doe %s -- %d of %s measured; stopped at point %d (%s)%s" % (
            PROG, name, measured, plural(len(pts), "point"), rid, why,
            "" if not hset.failed else "; %s not put back (above)" % plural(
                len(hset.failed), "setting"))
        out(tail)
        if why.startswith("interrupted"):
            die("interrupted (Ctrl-C) at point %d of %s, and the settings "
                "put back: the same command again carries on from the first "
                "point not measured" % (rid, name), 130)
        return max(worst, 1)
    if args.dry_run:
        # the last line says it was a dry run, and what a real one would
        # measure: never "nothing left to run" while points are left
        out("%s doe %s -- dry run: %s; nothing ran, and nothing was filed" % (
            PROG, name, ("%d of %s would be measured, in %s" % (
                len(dry_points), plural(len(pts), "point"),
                plural(dry_runs, "run"))) if dry_points else
            ("nothing left to run, %d of %s measured (--redo runs them "
             "again)" % (measured, plural(len(pts), "point")))))
        return worst
    out("%s doe %s -- %d of %s measured%s" % (
        PROG, name, measured, plural(len(pts), "point"),
        "" if ran else " (nothing left to run: --redo runs them again)"))
    if measured >= 2:
        out("  next: %s doe analyze %s%s" % (
            PROG, name, "" if doemod.specs(cfg) else " -c COLUMN"))
    return worst


# ---------------------------------------------------------------------------
# A design whose points run a `qd do` tool (QD-084)
# ---------------------------------------------------------------------------

SHELL_PLAIN = re.compile(r"^[\w@%+=:,./{}-]+$")


def do_template(args, doemod, cfg, cmd, lcfg=None):
    """The `qd do` command line a design's points run (QD-084) -- --do's,
    the config's metadata.qd_do, or the --like design's -- or None when
    they run a command on each host."""
    given = cmd[0].strip() if len(cmd) == 1 else " ".join(
        a if SHELL_PLAIN.match(a) else shlex.quote(a) for a in cmd)
    own = doemod.do_of(cfg)
    if own and doemod.command_of(cfg):
        die("%s names both metadata.qd_command, a command run on each host, "
            "and metadata.qd_do, a tool run once a point from here: keep the "
            "one its points run" % args.target)
    if getattr(args, "do", False):
        t = given or own or (doemod.do_of(lcfg) if lcfg else "")
        if not t:
            die("--do runs a toolchain command once a point, from here: give "
                "it after -- (%s doe run %s --do -- mx run --matrix matrix.csv "
                "--streams {streams}), or as the config's metadata.qd_do"
                % (PROG, args.target))
        return t
    if own:
        if given:
            die("%s runs a qd do tool once a point (metadata.qd_do: %s), and "
                "a command after -- would run on each host instead: --do -- "
                "TOOL ... runs another tool; a command on each host is a "
                "design of its own" % (args.target, own))
        return own
    if lcfg is not None and not given and not doemod.command_of(cfg) and \
            doemod.do_of(lcfg):
        return doemod.do_of(lcfg)       # --like a qd do design: its tool
    return None


def do_hosts(tokens):
    """The hosts a `qd do` design gave its tool (its metadata.qd_do_hosts,
    each as a host-list line writes it), as hosts again."""
    return [hostmod.parse_host_token(t, a)
            for t, a in hostmod.parse_lines("\n".join(tokens))]


def do_runnable(argv):
    """Whether argv[0] is a command this machine can start."""
    exe = argv[0] if argv else ""
    if os.sep in exe:
        return os.path.isfile(exe) and os.access(exe, os.X_OK)
    return bool(exe) and shutil.which(exe) is not None


def doe_do_run(args, st, doemod, cfg, template, like, lcfg):
    """qd doe run (and check) of a design whose points run a toolchain
    command `qd do` drives (QD-084): mx, iperf-orchestrator, netmesh --
    tools that measure across the whole fleet from this machine.  Each
    point runs the tool once, here, with its {factor}s in the tool's
    arguments ({hosts}: the hosts qd was given, as a file), and files what
    it left as `qd do` files it, with the design, the point and its
    factors on every row.  Everything is checked before the first point
    runs: the tool is installed, every point's arguments, --read-only."""
    path = args.target
    for on, flag in ((args.blocks_by, "--blocks-by"),
                     (getattr(args, "drives_together", False),
                      "--drives-together")):
        if on:
            die("%s runs a qd do tool once a point, from here, not a command "
                "on each host: it takes no %s" % (path, flag))
    varied, held = doemod.settings_of(cfg)
    if varied or held:
        die("%s sets host settings (%s), and its points run a qd do tool "
            "from here: a fleet-wide tool on hosts whose settings qd changes "
            "is not supported yet -- vary the tool's own options" % (
                path, ", ".join(s.name for s in varied + [
                    s for s, _ in held])))
    named = doemod.FACTOR_RE.findall(template)
    if drivesmod.PLACEHOLDER in named:
        die("{%s} is each drive's file on its host, and %s runs its tool "
            "once, from here: name the file as a factor of its own"
            % (drivesmod.PLACEHOLDER, path))
    refuse_unset(doemod, cfg, path, template, args.action)
    name = doemod.design_name(cfg, path, args.name)
    fixed = doemod.fixed_of(cfg)
    factor_names = set(f.get("name") for f in cfg.get("factors") or []
                       if isinstance(f, dict))
    hosts = doemod.DO_HOSTS
    uses_hosts = hosts in named and hosts not in factor_names and \
        hosts not in dict(fixed)
    if not uses_hosts and (args.servers or args.server or args.layout or
                           args.select or getattr(args, "rerun", None)):
        die("%s gives its tool no hosts -- the tool reaches the ones in its "
            "own arguments -- so it takes no -s, -S, --layout, --select or "
            "--rerun: put {hosts} where the tool reads a host file "
            "(iperf-orchestrator --servers {hosts}) and qd writes these "
            "hosts there" % path)
    prov = filing.Provost(st)
    prov.require("keep the measurements")
    new = not doemod.exists(st, name)
    seed = old = None
    if not new:
        row, old, matrix = doemod.load(st, name)
        if not doemod.do_of(old):
            die("the design %s runs a command on each host (%s): --name a new "
                "design for a qd do tool" % (name, row.get("command")))
        if doemod.fixed_of(old) != fixed:
            die("the design %s was run with other fixed factors (%s): "
                "--name a new design for these" % (name, " ".join(
                    "%s=%s" % kv for kv in doemod.fixed_of(old)) or "none"))
        if row.get("command") != template:
            die("the design %s ran another tool (%s): --name a new one for "
                "this tool" % (name, row.get("command")))
    else:
        seed = doemod.seed_of(cfg, args.seed)
        matrix = doemod.generate(cfg, seed)
    pts = doemod.points(matrix)
    left = [f for f in doemod.unused(template, pts[0][2] if pts else [])]
    if left:
        warn("the tool's arguments do not use %s: those factors will not "
             "change anything" % ", ".join("{%s}" % f for f in left))
    hs, tokens = [], []
    if uses_hosts:
        if like:
            # a qd do design's hosts are the ones it gave its tool
            got = (lcfg.get("metadata") or {}).get("qd_do_hosts") or []
            if not got:
                die("--like %s: it gave its tool no {hosts}, so it has no "
                    "hosts to give: leave out --like and give -s" % like)
            hs = do_hosts(got)
        else:
            hs = collect(args, local=False)
        check_limit(args, hs)
        tokens = [h.token() for h in hs]
        if old is not None and \
                (old.get("metadata") or {}).get("qd_do_hosts") != tokens:
            die("the design %s ran its tool on other hosts (%s): a fleet-wide "
                "measurement is of the hosts it ran on, so give the same, or "
                "--name a new design" % (name, ", ".join(
                    h.split()[0] for h in (old.get("metadata") or {}).get(
                        "qd_do_hosts") or []) or "none"))
    done = doemod.point_runs(st, name)
    todo = [(rid, blk, levels) for rid, blk, levels in pts
            if args.redo or not doemod.answered(done.get(rid, []))]
    work = tempfile.mkdtemp(prefix="qd-doe-do-")
    try:
        hosts_file = os.path.join(work, "hosts.txt")
        fx = list(fixed)
        if uses_hosts:
            fx.append((hosts, hosts_file))
        # every point's arguments, the tool and the policy checked before
        # the first point runs: one refused half way through would leave
        # the design half measured
        pol = policy_of(args)
        argvs, tool = {}, ""
        for rid, _, levels in todo or pts[:1]:
            argv = doemod.do_argv(template, levels, fx)
            cmdline = " ".join(shlex.quote(a) for a in argv)
            if args.action == "run":
                policymod.check_do(pol, cmdline)
            check_danger(cmdline, args.yes, "doe %s" % args.action)
            run = resolve_argv(argv)
            tool = tools.tool_of(run)[0]
            if not do_runnable(run):
                hint = tools.install_hint(tool)
                die("%s: cannot run %s, the design's tool: %s%s" % (
                    path, argv[0], (
                        "it is not installed here (not on PATH, not a "
                        "module, and no QD_%s)" % tool.upper().replace(
                            "-", "_")) if tool in tools.TOOL_NAMES else
                    "no such command here",
                    ("\n  " + hint) if hint else
                    "\n  the tools qd do knows: %s" % ", ".join(
                        t for t in tools.TOOL_NAMES if t not in (
                            "provost", "doe"))), 127)
            argvs[rid] = (run, cmdline)
        plain = tool not in tools.READS_ATTRIBUTES
        if uses_hosts:
            write_text(hosts_file, "".join(h.token(plain=plain) + "\n"
                                           for h in hs))
        where = (" on %s, in {hosts}" % plural(len(hs), "host")) \
            if uses_hosts else ""
        if args.action == "check":
            found = argvs[(todo or pts[:1])[0][0]][0]
            exe = found[:len(found) - len(tools.tool_of(found)[1])]
            ver = tools.tool_version(exe) if tool in tools.TOOL_NAMES else ""
            out("%s doe check %s -- %s of %s to run, each one run of %s "
                "(%s%s) from here%s; no host is asked: the tool reaches the "
                "fleet itself" % (
                    PROG, name, len(todo), plural(len(pts), "point"), tool,
                    " ".join([shutil.which(exe[0]) or exe[0]] + exe[1:]),
                    (", " + ver) if ver else "", where))
            for rid, _, levels in todo:
                out("  point %d (%s): %s" % (
                    rid, storemod.join_attrs(levels), argvs[rid][1]))
            return 0
        if new and not args.dry_run:
            # filed only now, every check passed (as doe_run files it)
            meta = cfg.setdefault("metadata", {})
            if isinstance(meta, dict):
                meta["qd_do"] = template
                meta.pop("qd_command", None)
                if uses_hosts:
                    meta["qd_do_hosts"] = tokens
            doemod.file_design(st, prov, name, template, seed, None, cfg,
                               matrix)
            st.reset()
        worst, ran = 0, 0
        for rid, _, levels in todo:
            run, cmdline = argvs[rid]
            factors = storemod.join_attrs(levels)
            head = "%s doe %s -- point %d/%d (%s)" % (PROG, name, rid,
                                                       len(pts), factors)
            if args.dry_run:
                out("%s: would run %s%s" % (head, cmdline, where))
                continue
            point = tempfile.mkdtemp(prefix="point-", dir=work)
            rc, entry, added, log, notes, took = do_once(
                run, st, prov, tool, name, cmdline, point,
                context=[("design", name), ("point", str(rid))] +
                list(levels),
                extra={"group": name, "part": str(rid), "factors": factors},
                tee=False if args.quiet else sys.stderr, part=str(rid))
            ran += 1
            if not args.quiet:
                for ln in log + ["  note     %s" % n for n in notes]:
                    sys.stderr.write(ln + "\n")
            ok = rc == 0 and bool(added)
            worst = max(worst, 0 if ok else 1)
            out("%s: %s after %ss, %s  (%s)" % (
                head, "exit %d" % rc, took, plural(len(added), "table"),
                entry.id))
            if rc in (130, -2):
                die("interrupted (Ctrl-C) at point %d of %s, which is kept "
                    "as not measured: the same command again carries on "
                    "from there" % (rid, name), 130)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.dry_run:
        out("%s doe %s -- dry run: %s; nothing ran, and nothing was filed" % (
            PROG, name, ("%d of %s would be measured, a run of %s each%s" % (
                len(todo), plural(len(pts), "point"), tool, where))
            if todo else ("nothing left to run, %d of %s measured (--redo "
                          "runs them again)" % (len(pts) - len(todo),
                                                 plural(len(pts), "point")))))
        return 0
    st.reset()
    measured = sum(1 for rs in doemod.point_runs(st, name).values()
                   if doemod.answered(rs))
    out("%s doe %s -- %d of %s measured%s" % (
        PROG, name, measured, plural(len(pts), "point"),
        "" if ran else " (nothing left to run: --redo runs them again)"))
    if measured >= 2:
        out("  next: %s doe analyze %s%s" % (
            PROG, name, "" if doemod.specs(cfg) else " -c COLUMN"))
        if not doemod.specs(cfg):
            cols = doemod.response_columns(st, name)
            if cols:
                out("  the columns its tool left: %s" % ", ".join(cols[:8]) +
                    (" and %d more" % (len(cols) - 8) if len(cols) > 8
                     else ""))
    return worst


# ---------------------------------------------------------------------------
# A design on the host's own settings (QD-081)
# ---------------------------------------------------------------------------

# the seconds a settings step may take on a host: reading or setting a
# value is quick, and a point's own --timeout may be an hour of fio
SETTING_TIMEOUT = 60


def settings_fan_out(args, hosts, command_of):
    """One settings step on hosts, command_of(host) the shell it runs
    there (doe.read_script and the rest): one try, one pass, --jobs at a
    time, and nothing filed as a run -- what it read and set is kept in
    qd.doe_settings, and said.  -> ([Result] in host order, interrupted)"""
    if not hosts:
        return [], False
    runner = new_runner(args, hosts)
    runner.timeout = min(runner.timeout, SETTING_TIMEOUT)
    check_transport(runner, False)
    results, interrupted = fleet.run_passes(
        hosts, lambda h, k: runner.run_one(h, command_of(h), None, True, k),
        args.jobs)
    if interrupted:
        launch.stop_local()
    by = dict((r.host.name, r) for r in results)
    return [by.get(h.name) or fleet.not_run(h, 1, "interrupted (Ctrl-C)")
            for h in hosts], interrupted


def step_failure(r):
    """Why a host's settings step said nothing qd reads."""
    if r.outcome != fleet.OK:
        why = render.clip(r.error(), 200)
        return "%s%s" % (r.outcome, (" (%s)" % why) if why else "")
    return "it printed nothing qd reads"


def check_setting_commands(args, design, settings, cmds, nhosts, reads):
    """Every read and set command a design's settings send (reads are the
    ones that only read), past the danger guard and the allow-list
    (QD-015) as a point's command is, before anything runs.  Under
    --read-only a set is refused outright: it changes the host."""
    pol = policy_of(args)
    if pol.read_only:
        sets = [c for c in cmds if c not in reads]
        if sets:
            names = []
            for x in settings:
                if x.shown() not in names:
                    names.append(x.shown())
            policymod.refuse(
                "doe %s" % args.action, sets[0],
                "read-only (--read-only, QD_READ_ONLY): the design %s %s "
                "host settings (%s), which changes the hosts" % (
                    design, "puts back" if args.action == "restore" else
                    "sets", ", ".join(names)))
    seen = set()
    for c in cmds:
        if c in seen:
            continue
        seen.add(c)
        check_danger(c, args.yes, again="%s doe %s %s ... --yes" % (
            PROG, args.action, args.target))
        policymod.check(pol, c, "doe %s" % args.action, nhosts, False,
                        args.sudo)


def restore_settings(args, st, prov, doemod, design, targets, said=None):
    """Put kept settings back: targets [(Host, [(Setting, kept value)])].
    Each is read first and left alone when it is the value kept already,
    else set and read back; said in a line a change, and filed in
    qd.doe_settings (restored, or failed and why).  -> (changed, unchanged,
    failed) lists of (host name, Setting, kept, found or why)"""
    targets = [(h, pairs) for h, pairs in targets if pairs]
    if not targets:
        return [], [], []
    scripts = dict((h.name, doemod.restore_script(pairs))
                   for h, pairs in targets)
    hosts = [h for h, _ in targets]
    results, interrupted = settings_fan_out(args, hosts,
                                            lambda h: scripts[h.name])
    changed, same, failed, rows = [], [], [], []
    detail = said or "%s doe restore" % PROG
    for (h, pairs), r in zip(targets, results):
        got = doemod.set_lines(r.stdout)
        for i, (s, kept) in enumerate(pairs):
            g = got.get(i, {})
            before, after = g.get("before"), g.get("after")
            if after is not None and doemod.same_value(after, kept):
                changed.append((h.name, s, kept, before))
                rows.append(doemod.setting_row(design, h, s, doemod.RESTORED,
                                               kept, before, detail))
            elif after is None and before is not None and \
                    doemod.same_value(before, kept):
                same.append((h.name, s, kept, before))
                rows.append(doemod.setting_row(
                    design, h, s, doemod.RESTORED, kept, before,
                    "%s: as kept already" % detail))
            else:
                why = ("it reads %s after it was set" % after) \
                    if after is not None else \
                    g.get("set-failed") or g.get("read-failed") or \
                    step_failure(r)
                failed.append((h.name, s, kept, why))
                rows.append(doemod.setting_row(design, h, s, doemod.FAILED,
                                               kept, before,
                                               "%s: %s" % (detail, why)))
    problems = doemod.file_settings(st, prov, rows)
    st.reset()
    for p in problems:
        warn("%s (the hosts were put back all the same)" % p)
    groups = []
    for host, s, kept, before in changed:
        key = (s.name, doemod.norm_value(before) if before else "?",
               doemod.norm_value(kept))
        for g in groups:
            if g[0] == key:
                g[1].append(host)
                break
        else:
            groups.append((key, [host]))
    for (setting, was, now_), names in groups:
        out("%s doe %s -- put back%s: %s %s -> %s on %s" % (
            PROG, design, (" (%s)" % said) if said else "", setting, was,
            now_, shown_names(names)))
    if same and not changed and not failed:
        out("%s doe %s -- the settings are as kept on %s%s: nothing to put "
            "back" % (PROG, design, plural(len(set(h for h, _, _, _ in same)),
                                           "host"),
                      (" (%s)" % said) if said else ""))
    for host, s, kept, why in failed:
        warn("error: %s was not put back on %s (to %s): %s -- %s doe "
             "restore %s -s %s puts it back once %s can be reached" % (
                 s.name, host, doemod.norm_value(kept), why, PROG, design,
                 host, host))
    if interrupted:
        warn("interrupted (Ctrl-C) while putting the settings back: %s doe "
             "restore %s puts back what is left" % (PROG, design))
    return changed, same, failed


def shown_names(names):
    names = list(names)
    return ", ".join(names[:8]) + (" and %d more" % (len(names) - 8)
                                   if len(names) > 8 else "")


class HostSettings(object):
    """A design's host settings for one `qd doe run` (QD-081): read on
    every host and kept before the first point, set at each point and read
    back, and put back -- on a host as soon as a point fails there, and on
    every host at the end, however the run ends (stop())."""

    def __init__(self, args, st, prov, doemod, name, varied, held):
        self.args, self.st, self.prov, self.doemod = args, st, prov, doemod
        self.name = name
        self.varied, self.held = list(varied), list(held)
        self.all = self.varied + [s for s, _ in self.held]
        self.kept = {}          # host name -> [its kept value per self.all]
        self.hosts = {}         # host name -> Host
        self.order = []         # host names, as kept
        self.dirty = []         # hosts set since they were last put back
        self.failed = []        # (host, Setting, kept, why) not put back
        self.skipped = 0        # hosts left out: unread, or not taken

    def gets(self):
        return [s.get_command() for s in self.all]

    def check(self, pts, nhosts):
        """Before anything runs: every read, and every set the points
        make, past the guard and the policy (check_setting_commands)."""
        cmds = list(self.gets())
        for _, _, levels in pts:
            lv = dict(levels)
            cmds.extend(s.set_command(lv.get(s.name, "")) for s in
                        self.varied)
        cmds.extend(s.set_command(v) for s, v in self.held)
        check_setting_commands(self.args, self.name, self.all, cmds, nhosts,
                               self.gets())

    def plan_lines(self, pts):
        """--dry-run's word on what the settings would do."""
        lines = ["plan: reads %s on each host before the first point (%s), "
                 "keeps it in the store, and puts it back after the last; "
                 "and on a host at once where a point fails" % (
                     ", ".join(s.name for s in self.all),
                     "; ".join(self.gets()))]
        for s, v in self.held:
            lines.append("plan: holds %s at %s at every point: %s" % (
                s.name, v, s.set_command(v)))
        for rid, _, levels in pts:
            lv = dict(levels)
            lines.append("plan: point %d sets %s" % (rid, "; ".join(
                s.set_command(lv.get(s.name, "")) for s in self.varied)))
        return lines

    def keep(self, hosts):
        """Read every setting on every host, and keep what was read in the
        store before anything is set: a run that dies still has it (qd
        doe restore).  A host whose read fails runs no point, and is said.
        A setting another design changed on a host and has not put back is
        refused: it would be kept as if it were the host's own.  -> the
        hosts that can run"""
        doemod = self.doemod
        others = doemod.outstanding(self.st)
        names = set(h.name for h in hosts)
        specs = dict((s.spec(), s) for s in self.all)
        for (design, host, spec), row in sorted(others.items()):
            if design != self.name and host in names and spec in specs:
                die("%s: the design %s changed %s there and has not put it "
                    "back (it is running, or it stopped where qd could not "
                    "put it back): wait for it, or put it back with %s doe "
                    "restore %s -s %s" % (host, design, specs[spec].shown(),
                                          PROG, design, host))
        script = doemod.read_script(self.all)
        results, interrupted = settings_fan_out(self.args, hosts,
                                                lambda h: script)
        if interrupted:
            die("interrupted (Ctrl-C) while reading the host settings: "
                "nothing was set", 130)
        rows, ready, cmds = [], [], []
        for h, r in zip(hosts, results):
            got = doemod.set_lines(r.stdout)
            vals, why = [], None
            for i, s in enumerate(self.all):
                g = got.get(i, {})
                if "now" not in g:
                    why = "its settings could not be read (%s: %s)" % (
                        s.shown(), g.get("read-failed") or step_failure(r))
                    break
                v = doemod.norm_value(g["now"])
                if doemod.keepable(v):
                    why = "%s cannot be put back: %s" % (
                        s.shown(), doemod.keepable(v))
                    break
                vals.append(v)
            if why:
                warn("%s runs no point of %s: %s" % (h.name, self.name,
                                                     why))
                self.skipped += 1
                continue
            for i, s in enumerate(self.all):
                row = others.get((self.name, h.name, s.spec()))
                if row is not None:
                    # this design changed it before and did not put it
                    # back: the value kept then is the host's own
                    if not doemod.same_value(row["held"], vals[i]):
                        warn("%s: %s is %s, as an earlier run of %s left "
                             "it (not put back); the value kept then, %s, "
                             "is the one put back" % (
                                 h.name, s.name, vals[i], self.name,
                                 row["held"]))
                    vals[i] = row["held"]
                else:
                    rows.append(doemod.setting_row(self.name, h, s,
                                                   doemod.KEPT, vals[i]))
                cmds.append(s.set_command(vals[i]))
            self.kept[h.name] = vals
            self.hosts[h.name] = h
            self.order.append(h.name)
            ready.append(h)
        if not ready:
            die("no host could read the design's settings (%s): nothing "
                "was set, and no point ran" % ", ".join(
                    s.shown() for s in self.all))
        # what puts each host back passes the same checks, before any set
        check_setting_commands(self.args, self.name, self.all, cmds,
                               len(ready), [])
        if rows:
            problems = doemod.file_settings(self.st, self.prov, rows)
            self.st.reset()
            if problems:
                die("the settings read could not be kept in the store (%s): "
                    "nothing was set" % problems[-1])
        out("%s doe %s -- kept %s on %s: %s" % (
            PROG, self.name, ", ".join(s.name for s in self.all),
            plural(len(ready), "host"), "; ".join(
                "%s=%s" % (s.name, shown_values(
                    [self.kept[n][i] for n in self.order]))
                for i, s in enumerate(self.all))))
        return ready

    def ready(self, hosts):
        """The hosts whose settings were kept."""
        return [h for h in hosts if h.name in self.kept]

    def set_point(self, hosts, levels, rid):
        """Set a point's values on hosts and read them back.  A host where
        one did not take, or the step failed, is put back at once and does
        not measure this point; said.  -> (the hosts that measure, [(NAME
        .actual, the value read back)], interrupted)"""
        doemod = self.doemod
        lv = dict(levels)
        pairs = [(s, lv.get(s.name, "")) for s in self.varied] + self.held
        hosts = self.ready(hosts)
        for h in hosts:
            if h.name not in self.dirty:
                self.dirty.append(h.name)
        script = doemod.set_script(pairs)
        results, interrupted = settings_fan_out(self.args, hosts,
                                                lambda h: script)
        if interrupted:
            return [], [], True
        ok, actual, bad = [], None, []
        for h, r in zip(hosts, results):
            got = doemod.set_lines(r.stdout)
            why, now_ = None, []
            for i, (s, v) in enumerate(pairs):
                g = got.get(i, {})
                if "after" in g and doemod.same_value(g["after"], v):
                    now_.append(doemod.norm_value(g["after"]))
                    continue
                why = ("%s=%s did not take: it reads %s" % (
                    s.name, v, doemod.norm_value(g["after"]))) \
                    if "after" in g else "%s=%s: %s" % (
                        s.name, v, g.get("set-failed") or
                        g.get("read-failed") or step_failure(r))
                break
            if why:
                bad.append((h, why))
                continue
            ok.append(h)
            if actual is None:
                actual = [(s.name + doemod.ACTUAL, x)
                          for (s, _), x in zip(pairs, now_)]
        self.skipped += len(bad)
        for h, why in bad:
            warn("point %d of %s is not measured on %s: %s" % (
                rid, self.name, h.name, why))
        if bad:
            self.put_back([h.name for h, _ in bad],
                          "point %d failed there" % rid)
        return ok, actual or [], False

    def put_back(self, names=None, said=None):
        """Put the kept values back on these hosts (by default every one
        set since it was last put back)."""
        names = [n for n in (self.dirty if names is None else names)
                 if n in self.kept]
        if not names:
            return
        _, _, failed = restore_settings(
            self.args, self.st, self.prov, self.doemod, self.name,
            [(self.hosts[n], list(zip(self.all, self.kept[n])))
             for n in names], said)
        bad = set(h for h, _, _, _ in failed)
        self.failed = [f for f in self.failed if f[0] not in names] + failed
        self.dirty = [n for n in self.dirty if n not in names or n in bad]


def settings_status(st, doemod, name, cfg):
    """qd doe status's line on a design's host settings (QD-081): what it
    sets, and where it has not put them back."""
    varied, held = doemod.settings_of(cfg)
    if not varied and not held:
        return []
    left = doemod.outstanding(st, name)
    hosts = []
    for (_, host, _), _ in sorted(left.items()):
        if host not in hosts:
            hosts.append(host)
    return ["  settings %s; %s" % (
        ", ".join([s.shown() for s in varied] +
                  ["%s held at %s" % (s.shown(), v) for s, v in held]),
        "put back everywhere it ran" if not hosts else
        "NOT put back on %s: %s doe restore %s" % (
            shown_names(hosts), PROG, name))]


def settings_key(doemod, cfg):
    """What a config sets on its hosts, to tell two configs' apart."""
    varied, held = doemod.settings_of(cfg)
    return ([(s.name, s.spec()) for s in varied],
            [(s.name, s.spec(), v) for s, v in held])


def play_hosts(hs, blocks):
    """The hosts a run measures on: every host, or with --blocks-by the
    ones in a block the design has."""
    if not blocks:
        return list(hs)
    keep = set(h.name for members in blocks.values() for h in members)
    return [h for h in hs if h.name in keep]


def shown_values(values):
    """A setting's values on several hosts, as one reads them: the value,
    when they agree."""
    seen = []
    for v in values:
        if v not in seen:
            seen.append(v)
    if len(seen) == 1:
        return seen[0]
    return "%s (%d values across the hosts)" % (" / ".join(seen[:3]),
                                                len(seen))


def doe_restore(args, st, doemod):
    """qd doe restore NAME [-s HOSTS] (QD-081): put back the host settings
    the store kept for the design -- what a run that stopped where qd
    could not left changed.  Every setting is read first, and one already
    as kept is left alone, so a second restore changes nothing."""
    name = args.target
    doemod.load(st, name)
    rows = doemod.setting_rows(st, name)
    if not rows:
        out("%s doe %s -- the design sets no host settings, or has not run: "
            "nothing to put back" % (PROG, name))
        return 0
    # the latest record of each setting on each host holds the value kept
    latest, order = {}, []
    for r in rows:
        key = (r.get("host"), r.get("spec"))
        if key not in latest:
            order.append(key)
        latest[key] = r
    by_host, hosts = {}, []
    for host, spec in order:
        r = latest[(host, spec)]
        if host not in by_host:
            by_host[host] = []
            hosts.append(doemod.row_host(r))
        by_host[host].append((doemod.setting_from_row(r), r["held"]))
    if args.servers or args.server or args.layout or args.select:
        named = collect(args)
        unknown = [h.name for h in named if h.name not in by_host]
        if unknown:
            die("%s: the design %s kept no settings there (it kept them on "
                "%s)" % (", ".join(unknown), name, shown_names(
                    h.name for h in hosts)))
        hosts = named           # reached as named now
    targets = [(h, by_host[h.name]) for h in hosts]
    cmds = []
    for _, pairs in targets:
        for s, v in pairs:
            cmds.extend([s.get_command(), s.set_command(v)])
    check_setting_commands(args, name, [s for _, ps in targets
                                        for s, _ in ps],
                           cmds, len(targets),
                           [s.get_command() for _, ps in targets
                            for s, _ in ps])
    if args.dry_run:
        for h, pairs in targets:
            out("%s: %s" % (h.name, "; ".join(s.set_command(v)
                                              for s, v in pairs)))
        out("%s doe %s -- dry run: would put back %s on %s, each read "
            "first; nothing ran" % (PROG, name, ", ".join(sorted(set(
                s.name for _, ps in targets for s, _ in ps))),
                plural(len(targets), "host")))
        return 0
    prov = filing.Provost(st)
    prov.require("keep what was put back")
    _, _, failed = restore_settings(args, st, prov, doemod, name, targets)
    return 1 if failed else 0


def doe_check(args, doemod, cfg, name, matrix, todo, ts, per_drive, mode):
    """qd doe check (QD-079): whether each host, or each drive, is ready
    for the points a run would measure, todo [(point, command)], on ts.
    One script a host or drive (quarterdeck/doecheck.py), nothing filed.
    Exits 1 when anything is not ready, and says how to fix each."""
    import textwrap
    from . import doecheck
    needs = (cfg.get("metadata") or {}).get("qd_needs") or []
    p = doecheck.plan(todo, needs if isinstance(needs, list) else [])
    numeric = [f for f in cfg.get("factors") or []
               if isinstance(f, dict) and f.get("levels") and
               f.get("type") != "categorical"]
    design = doecheck.level_rows(p.fio, doemod.between(matrix, numeric))
    if p.seconds and args.timeout <= p.seconds:
        design.append(("timeout", doecheck.FAIL, "a point runs %ds and "
                       "--timeout is %gs: qd would stop it part way" % (
                           p.seconds, args.timeout)))
    unit = "drive" if per_drive else "host"
    if not todo:
        out("%s doe %s -- check: nothing left to run (--redo checks every "
            "point again)" % (PROG, name))
        return 0
    job = fleet_run(args, ts, doecheck.command(p), name,
                    extra={"tool": "probe"}, store=False,
                    per_drive=per_drive)
    if job is None:
        # --dry-run: the check's own command was printed, nothing ran
        return 0
    wrap = max(48, min(width_of(args) or 100, 110))
    lines = ["%s doe %s -- check: %s to measure, on %s; the design is "
             "not run, and nothing is filed" % (
                 PROG, name, plural(len(todo), "point"),
                 plural(len(job.last), unit))]
    per = []
    for r in job.last:
        who = drivesmod.target_label(r.host.name, drivesmod.drive_of(r.host))
        per.append((who, doecheck.judge(p, doecheck.read(r.stdout),
                                        r.outcome == fleet.OK,
                                        r.error())))
    if design:
        per.append(("the design", design))
    width = max(len(c) for _, rows in per for c, _, _ in rows)
    for who, rows in per:
        lines.append("  %s" % who)
        for check, result, detail in rows:
            lines.extend(textwrap.wrap(
                detail, wrap, initial_indent="    %-4s  %-*s  " % (
                    result, width, check),
                subsequent_indent=" " * (12 + width),
                break_on_hyphens=False) or ["    %-4s  %s" % (result,
                                                             check)])
    if p.seconds:
        each = len(todo) * p.seconds
        slots = 1
        if per_drive and mode != drivesmod.TOGETHER:
            slots = max([len(g) for _, g in drivesmod.by_host(ts)] or [1])
        device = p.file.startswith("/dev/") and \
            not p.file.startswith("/dev/shm/")
        text = "%s%s of %d s (a %d s ramp, then %d s measured): %s of fio " \
            "on each %s%s%s" % (
                "" if p.timed else "up to ", plural(len(todo), "point"),
                p.seconds, p.ramp, p.run, minutes(each), unit,
                (", each of a host's %d drives in turn: %s in all" % (
                    slots, minutes(each * slots))) if slots > 1 else "",
                (", and before the first point fio lays out the %s file "
                 "where it is not there yet" % doecheck.human(p.size))
                if p.size and not device else "")
        lines.extend(textwrap.wrap(text, wrap, initial_indent="  time  ",
                                   subsequent_indent=" " * 8,
                                   break_on_hyphens=False))
    bad = [(who, c) for who, rows in per for c, res, _ in rows
           if res == doecheck.FAIL]
    if bad:
        # one fix a kind of problem, naming where it is: an engine's row
        # is named for the engine, and they share a fix
        lines.extend(["", "  TO FIX"])
        kinds = []
        for who, c in bad:
            key = c if c in doecheck.FIX else "engine"
            got = [k for k in kinds if k[0] == key]
            if not got:
                kinds.append((key, [], []))
                got = kinds[-1:]
            for seq, v in ((got[0][1], c), (got[0][2], who)):
                if v not in seq:
                    seq.append(v)
        for key, checks, where in kinds:
            lines.extend(textwrap.wrap(
                "%s (%s): %s" % (", ".join(checks), ", ".join(where),
                                 doecheck.FIX[key]), wrap,
                initial_indent="    * ", subsequent_indent=" " * 6,
                break_on_hyphens=False))
        where = sorted(set(w for w, _ in bad if w != "the design"))
        parts = []
        if where:
            parts.append(("on %d of %s" % (len(where),
                                           plural(len(job.last), unit)))
                         if len(where) < len(job.last) else
                         ("on %s" % plural(len(job.last), unit)))
        if any(w == "the design" for w, _ in bad):
            parts.append("in the design")
        lines.append("%s doe %s -- check: %s, %s: fix %s, then check "
                     "again" % (PROG, name, plural(len(bad), "problem"),
                                " and ".join(parts),
                                "it" if len(bad) == 1 else "them"))
        sys.stdout.write("\n".join(lines) + "\n")
        return 1
    lines.append("%s doe %s -- check: ready on %s: qd doe run measures "
                 "the %s" % (PROG, name, plural(len(job.last), unit),
                             plural(len(todo), "point")))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def minutes(seconds):
    """A time to wait, as people say it: 45 s, about 10 minutes."""
    if seconds < 120:
        return "%d s" % seconds
    import math
    m = int(math.ceil(seconds / 60.0))
    if m < 120:
        return "about %d minutes" % m
    return "about %.1f hours" % (m / 60.0)


def drives_mode(args, cfg, lcfg, name, new, per_drive):
    """How a design measures its drives: "each" (one at a time on each
    host, the default) or "together" (--drives-together).  A design keeps
    the way it was first run, and a follow-up (--like) the way its screen
    was."""
    asked = bool(getattr(args, "drives_together", False))
    if not per_drive:
        if asked:
            die("--drives-together runs a host's drives at once: the hosts "
                "name no drives (drives=FILE,FILE...), or the command has no "
                "{drive}")
        return None
    meta = cfg.get("metadata") if isinstance(cfg, dict) else None
    had = meta.get("qd_drives") if isinstance(meta, dict) else None
    lmeta = lcfg.get("metadata") if isinstance(lcfg, dict) else None
    lhad = lmeta.get("qd_drives") if isinstance(lmeta, dict) else None
    if not new:
        have = had or drivesmod.EACH
        if asked and have != drivesmod.TOGETHER:
            die("the design %s measured its drives one at a time: leave out "
                "--drives-together, or --name a new design" % name)
        return have
    if lcfg:
        have = lhad or drivesmod.EACH
        if asked and have != drivesmod.TOGETHER:
            die("--like %s: it measured its drives one at a time, and a "
                "follow-up measures them as its screen did (leave out "
                "--drives-together)" % args.like)
        return have
    return drivesmod.TOGETHER if asked else drivesmod.EACH


def drive_runs(ts, mode, runs, redo):
    """The runs a point makes on drive targets ts: [(hosts or targets, the
    together map or None, the run's note, what the line says)].  One drive
    at a time, a run per slot (the first drive of every host, then the
    second, ...), the hosts of a slot side by side; together, one run with
    every host's drives at once.  A slot, or a point run together, that
    had a drive answer already is not run again unless --redo."""
    from . import doe as doemod
    if not ts:
        return []
    groups = drivesmod.by_host(ts)
    if mode == drivesmod.TOGETHER:
        if doemod.answered(runs) and not redo:
            return []
        firsts = [g[0] for _, g in groups]
        return [(firsts, dict(groups), "drives together: %s at once" %
                 plural(len(ts), "drive"),
                 ", %s at once" % plural(len(ts), "drive"))]
    ok = set((h, d) for e in runs
             for h, d, _, s in doemod.run_targets(e) if s == "ok")
    slots = drivesmod.slots(ts)
    out = []
    for k, slot in enumerate(slots):
        if not redo and any((t.name, drivesmod.drive_of(t)) in ok
                            for t in slot):
            continue
        out.append((slot, None,
                    "drive %d of %d on each host, one at a time"
                    % (k + 1, len(slots)),
                    ", drive %d of %d" % (k + 1, len(slots))))
    return out


def drives_words(ts, sel=None):
    """', 3 drives (model PM9A3)' for a line that says where a design
    runs."""
    n = len([t for t in ts if drivesmod.drive_of(t)])
    if not n:
        return ""
    return ", %s%s" % (plural(n, "drive"),
                       (" (%s %s)" % (sel.per, sel.group))
                       if sel is not None and sel.group is not None else "")


def like_design(args, st, doemod, like, cfg):
    """--like SCREEN: the screen's design row and config.  The config is
    made to hold what the screen held (its fixed factors: the file, the
    size, the run time): one it leaves out is taken from the screen, one it
    sets otherwise is refused.  It joins the screen's study."""
    if args.servers or args.server or args.layout or args.select or \
            getattr(args, "rerun", None):
        die("--like is the host list -- the hosts %s ran on -- so it takes "
            "no -s, -S, --layout, --select or --rerun" % like)
    lrow, lcfg, _ = doemod.load(st, like)
    fixed = cfg.setdefault("fixed_factors", {})
    if not isinstance(fixed, dict):
        die("%s: fixed_factors is not an object" % args.target)
    names = set(f.get("name") for f in cfg.get("factors") or []
                if isinstance(f, dict))
    for k, v in doemod.fixed_of(lcfg):
        if k in names:
            die("--like %s: %s held %s at %s, and %s varies it: the target "
                "is not the screen's" % (like, like, k, v, args.target))
        if k not in fixed:
            fixed[k] = v
        elif str(fixed[k]) != v:
            die("--like %s: %s ran with %s=%s, and %s has %s=%s: the same "
                "host and target means the same %s (edit the config, or "
                "leave out --like)" % (like, like, k, v, args.target, k,
                                       fixed[k], k))
    meta = cfg.setdefault("metadata", {})
    if isinstance(meta, dict):
        meta.setdefault("qd_study", doemod.study_of(lcfg, like))
        meta["qd_like"] = like
    return lrow, lcfg


def like_hosts(args, st, doemod, like):
    """The hosts the design `like` ran its points on, with their addresses
    and attributes, in the order they first ran; the way they were reached
    too, when that was this machine (as --rerun does).  A host whose drives
    it ran on names them again, as its host line did: every drive it ran
    on, in the order they ran (drives=, drive_model=)."""
    rows = doemod.screen_hosts(st, like)
    if not rows:
        die("--like %s: none of its points has run, so it has no hosts to "
            "give (%s doe status %s)" % (like, PROG, like))
    order, by = [], {}
    for h, _ in rows:
        attrs = storemod.split_attrs(h.get("attrs"))
        a = dict(attrs)
        if h["host"] not in by:
            order.append(h["host"])
            by[h["host"]] = (h, [(k, v) for k, v in attrs
                                 if k not in (drivesmod.DRIVE,
                                              drivesmod.MODEL)], [])
        if a.get(drivesmod.DRIVE):
            by[h["host"]][2].append((a[drivesmod.DRIVE],
                                     a.get(drivesmod.MODEL, "")))
    hs = []
    for n in order:
        h, attrs, ds = by[n]
        if ds:
            models = [m for _, m in ds]
            attrs = attrs + [(drivesmod.DRIVES, ",".join(d for d, _ in ds))]
            if any(models):
                attrs.append((drivesmod.MODEL, models[0]
                              if len(set(models)) == 1 else ",".join(models)))
        addr = h.get("addr") or ""
        hs.append(hostmod.parse_host_token(
            "%s=%s" % (h["host"], addr) if addr else h["host"], attrs))
    vias = set(v for _, v in rows)
    if not getattr(args, "via", None) and vias == set(["local"]):
        args.via = "local"
    return hs[:args.first] if args.first is not None else hs


# ---------------------------------------------------------------------------
# view / doctor / hints / help
# ---------------------------------------------------------------------------

def cmd_view(args):
    from . import explore
    ref = args.ref
    # RUN@STORE: that store's, to page through from there
    book, ref_ = ref_store(args, ref) if ref else (home_store(args), None)
    # no RUN: everything in the store, to page through; --where and --sort
    # still mean the latest, as they did
    if ref is None and not (book.entries() or book.dataset_names()):
        die("nothing to view: no runs in the store %s yet -- give a file, "
            "or make one with qd run / qd do / qd import" % book.shown())
    if ref is None and not (args.where or args.sort or args.as_):
        return explore.run(None, book)
    t = load_ref(book, ref_ or "latest", args.as_)
    return explore.run(t, book, where=args.where, sort=args.sort)


def cmd_web(args):
    from . import web
    book = store_of(args)
    if not book.exists():
        die("no store at %s yet -- qd run, qd do or qd import makes one "
            "(or point --store at another)" % book.shown())
    return web.serve(book, host=args.host, port=args.port,
                     layout=args.layout, open_browser=not args.no_browser,
                     quiet=args.quiet, token=env("WEB_TOKEN"),
                     token_file=args.token_file,
                     tls_cert=args.tls_cert, tls_key=args.tls_key,
                     allow_writes=args.allow_writes)


def cmd_doctor(args):
    rows = tools.doctor_rows()
    lines = ["%s doctor -- what this machine can drive" % PROG, ""]
    lines.extend(render.render_rows(["tool", "here", "runs as", "version",
                                     "for"], rows, max_cell=44,
                                    width=width_of(args), indent="  "))
    missing = [r[0] for r in rows if r[1] != "ok"]
    book = store_of(args)
    lines.append("")
    if book.exists():
        what = "%s, %s" % (plural(len(book.entries()), "run"),
                           plural(len(book.dataset_names()), "dataset"))
    else:
        what = "not made yet; the first run makes it"
    lines.append("  store     %s (%s)" % (book.shown(), what))
    from . import stores
    spec = stores.remote_spec(stores.name_of(book.root))
    if spec:
        lines.append("            a copy of %s, fetched %s" % (
            spec, stores.ago(stores.copy_age(book.root))))
    prov = filing.Provost(book)
    if prov.argv:
        lines.append("  filing    %s" % (
            "provost batch: a run is one commit, its answers parsed in "
            "parallel" if prov.has_batch() else
            "one capture at a time (this provost has no batch; a newer "
            "one files a run as one commit)"))
    via = via_of(args)
    line, ok = launcher_line(via, [r[0] for r in rows if r[1] == "ok"])
    lines.append("  launcher  %s" % line)
    lines.append("  hosts     %s" % bare_hosts(args))
    ssh_ok = True
    if args.host:
        ssh_ok = doctor_ssh(args, lines)
    hints = sorted(set(tools.install_hint(m) for m in missing
                       if tools.install_hint(m)))
    if via == "ssh" and "ssh" in missing:
        hints.insert(0, "ssh/scp are needed for qd run: install openssh")
    tips = [("", h) for h in hints]
    if not book.exists() or not book.entries():
        # nothing to read back yet: the demo is something to learn on,
        # and qd setup the way onto your own fleet (QD-065)
        tips.append(("%s demo" % PROG, "nothing in this store yet: a "
                     "made-up fleet's week to learn on, no fleet needed "
                     "(docs/getting-started.md)"))
        tips.append(("%s setup" % PROG, "your own fleet: a store, a host "
                     "list, who answers"))
    if tips:
        lines.extend(next_steps(tips))
    sys.stdout.write(render.page(lines))
    if via == "ssh":
        return 1 if "ssh" in missing or "scp" in missing or not ssh_ok \
            else 0
    return 0 if ok and ssh_ok else 1


def bare_hosts(args):
    """Where, for `qd doctor`, a command run here with no -s, -S, --layout
    or --rerun gets its hosts: --via srun's allocation, QD_SERVERS, a
    hosts.txt or servers.txt in this directory, or this machine (QD-037),
    in that order."""
    via = getattr(args, "via", None)
    servers = env("SERVERS")
    if via == "srun" and not servers:
        return "the Slurm allocation's nodes (--via srun)"
    if servers:
        return "QD_SERVERS (%s)" % servers
    for name in ("hosts.txt", "servers.txt"):
        if os.path.isfile(name):
            return "%s in this directory" % name
    return ("none named here, so a command runs on this machine, %s, %s"
            % (hostmod.local_name(), "without ssh (--via local)"
               if via in (None, "local") else "by --via %s at %s"
               % (via, hostmod.LOCAL_ADDR)))


def launcher_line(via, here):
    """What `qd doctor` says of the launcher --via picks, and whether it
    can run from here."""
    if via == "ssh":
        return ("ssh, scp for pushed files (--via or QD_VIA for srun, pdsh, "
                "clush or local)", True)
    if via == "local":
        if not shutil.which("sh"):
            return "local: no sh here to run a command with", False
        return ("local: this machine only, without ssh (sh -c here, cp for "
                "pushed files)", True)
    if via == "srun":
        alloc = launch.allocation()
        if "srun" not in here:
            return "srun: not found here; --via srun needs Slurm", False
        if alloc is None:
            return ("srun: not inside a Slurm allocation (SLURM_JOB_ID is "
                    "not set); start qd in salloc or sbatch", False)
        what = ["job %s" % alloc["job"]]
        if alloc["partition"]:
            what.append("partition %s" % alloc["partition"])
        if alloc["nodelist"]:
            what.append("nodes %s" % alloc["nodelist"])
        if "scontrol" not in here:
            what.append("no scontrol, so give the hosts (-s)")
        return "srun, one step per host: %s" % ", ".join(what), True
    if via not in here:
        return "%s: not found here" % via, False
    copier = "pdcp" if via == "pdsh" else "clush --copy"
    extra = "" if via == "clush" or "pdcp" in here else \
        " (no pdcp here: --push, --script and script probes need it)"
    return ("%s, every host in one call; pushed files by %s%s"
            % (via, copier, extra), True)



# What `qd doctor HOST` shows of ssh -G, in this order: how the host is
# reached, the keys, Kerberos, connection sharing, and whether a prompt
# can be answered.  A key ssh does not print is shown as -.
DOCTOR_SSH_KEYS = [
    "user", "hostname", "port", "proxyjump", "proxycommand",
    "certificatefile", "identityfile", "gssapiauthentication",
    "gssapidelegatecredentials", "controlmaster", "controlpath",
    "controlpersist", "batchmode", "stricthostkeychecking"]


def doctor_hop(runner, spec):
    """The bastion's own settings, for `qd doctor HOST`: ssh reaches it
    with a second ssh that reads the config file and none of qd's -o
    options, so BatchMode and a host key check that will not ask have to
    be in the config, under the bastion's Host.  -> rows"""
    name, pairs, why = whoran.hop_settings(runner, spec)
    if pairs is None:
        return [("  bastion", "%s: ssh -G could not say: %s" % (name, why))]
    got = dict(pairs)
    batch = got.get("batchmode", "-")
    check = got.get("stricthostkeychecking", "-")
    rows = [("  bastion", "%s, as %s, port %s: its own settings, from the "
             "config alone (qd's -o options do not reach the hop)" % (
                 name, got.get("user", "-"), got.get("port", "-")))]
    rows.append(("  its batchmode", batch + (
        "" if batch == "yes" else ": the hop can stop at a password or "
        "host-key prompt; put BatchMode yes under its Host")))
    rows.append(("  its stricthostkeychecking", check + (
        ": an unknown bastion key fails every host; have it in known_hosts"
        if check in ("yes", "true", "ask") else "")))
    return rows


def doctor_ssh(args, lines):
    """`qd doctor HOST`: what qd's ssh resolves for HOST -- through which
    bastion, as whom, with which certificate, by Kerberos or not, over a
    master already open or not -- and the checks that need no connection.
    -> False when ssh -G could not say."""
    h = hostmod.parse_host_token(args.host)
    cfg = ssh_config_of(args)
    check_ssh_config(cfg)
    runner = fleet.Runner(ssh=args.ssh, user=args.user, ssh_config=cfg)
    lines.append("")
    lines.append("  ssh       %s, as qd's ssh resolves it (ssh -G%s; no host "
                 "is contacted)" % (args.host, " -F " + cfg if cfg else ""))
    pairs, why = whoran.ssh_settings(runner, h)
    if pairs is None:
        lines.append("            ssh -G failed: %s" % why)
        return False
    got = {}
    for k, v in pairs:
        got.setdefault(k, []).append(v)
    rows = []
    for k in DOCTOR_SSH_KEYS:
        vs = got.get(k) or []
        if k == "proxycommand" and (not vs or vs == ["none"]):
            continue
        if k == "identityfile":
            # ssh names its defaults whether they are there or not, and
            # offers only those that are
            here = [v for v in vs if os.path.exists(os.path.expanduser(v))]
            if vs and not here:
                rows.append((k, "- (none of the %d ssh would offer is here)"
                             % len(vs)))
            else:
                rows.extend((k, v) for v in here)
            continue
        if k == "certificatefile":
            for v in vs:
                if not os.path.exists(os.path.expanduser(v)):
                    say = "not here, so no certificate is offered"
                else:
                    valid = whoran.certificate_validity(v)
                    say = ("valid " + valid) if valid else \
                        "cannot be read as a certificate (ssh-keygen -L)"
                rows.append((k, "%s: %s" % (v, say)))
            if not vs:
                rows.append((k, "-"))
            continue
        val = vs[0] if vs else "-"
        if k == "proxyjump" and vs and vs[0] != "none":
            rows.append((k, val + "  (through this bastion)"))
            rows.extend(doctor_hop(runner, vs[0]))
            continue
        if k == "gssapiauthentication" and val == "yes":
            t = whoran.kerberos_ticket()
            val += {True: ": a Kerberos ticket is held (klist -s)",
                    False: ": no Kerberos ticket held (klist -s): kinit "
                    "first", None: ": klist is not here to say whether a "
                    "ticket is held"}[t]
        if k == "controlpath" and vs and vs[0] != "none":
            val += (": a master is open" if whoran.master_running(runner, h)
                    else ": no master is open")
        if k == "batchmode" and val == "yes":
            val += (": no password or one-time code can be typed; an "
                    "interactive login fails the host")
        rows.append((k, val))
    width = max(len(k) for k, _ in rows)
    for k, v in rows:
        lines.append("            %-*s  %s" % (width, k, v))
    return True


# The start card (QD-058): what bare `qd`, `qd start` and `qd help basics`
# print, the few commands a newcomer needs; `qd --help` and `qd -h` print
# the full card, the module docstring.  At most 25 lines of 80 columns,
# and every command on it must parse (tests/test_help.sh).  The beginner
# commands QD-057 designed are named here only once they land, each on
# its own line, under Getting started, after `qd demo`, in this order:
#     qd setup  (QD-063)  check this machine, make a store, test your hosts
#                         (before qd ask)
#     qd survey (QD-060)  everything about every host, and who stands out
#                         (landed: on the card, after the run line)
#     qd again  (QD-061)  run the last thing again; show what changed
#     qd odd    (QD-062)  landed: on the card, last of these
START = """\
qd -- run a command on many machines, keep every answer, and read it back.

Getting started
  qd demo                      a practice fleet to learn on, no machines needed
  qd setup                     check this machine, make a store, test your hosts
  qd ask -- uname -r           ask every host; see who agrees and who differs
  qd survey                    everything about every host, and who stands out
  qd again                     run the last thing again; show what changed
  qd odd                       which hosts are unlike the rest, and in what

Looking at what you have
  qd log                       what is kept
  qd show latest               the last answers, as a table
  qd web                       all of it in a browser

Everything else: qd --help    One command: qd help VERB    Ideas: qd hints
A first day with these, a question a step: docs/getting-started.md
The manual: https://github.com/MartinGallagher-code/quarterdeck/tree/main/docs
"""


def cmd_start(args):
    """The start card, as bare `qd` prints it."""
    sys.stdout.write(START)
    return 0


# The card's headings (the module docstring), in its order; qd hints
# prints its questions under the same ones (QD-040).
GROUPS = ["Run", "Read it back", "Over time", "Judge and report",
          "Larger jobs", "Stores and output", "Help"]

# qd hints' headings: the start card's own first, for the beginner
# commands (QD-065), then the full card's.  The full card has no room
# for another heading (50 lines), and needs none: every verb is on it.
HINT_GROUPS = ["Getting started"] + GROUPS

# (heading, question, command): grouped by what the question is for
HINTS = [
    ("Getting started", "First time on my own fleet: can I reach my hosts?",
     "qd setup   (or qd setup -s hosts.txt --yes in a script)"),
    ("Getting started", "Who agrees and who differs about X?",
     "qd ask --servers hosts.txt -- uname -r   (qd run, then qd freq latest A;"
     " A: the answer's unnamed column)"),
    ("Getting started", "What is every host like, and who stands out?",
     "qd survey -s hosts.txt   or   qd probe facts inventory -s hosts.txt"),
    ("Getting started", "The same again, and what changed",
     "qd again   (the last run, its hosts and options; or qd again RUN)"),
    ("Getting started", "Who is odd, and in what? Every column at once",
     "qd odd latest"),
    ("Run", "Is my host list even real?",
     "qd run --servers hosts.txt -- true            (then: reachable hosts.txt -i)"),
    ("Run", "A command I run often, by name (fio, say)",
     "qd probe add NAME -- COMMAND; qd probe NAME -s hosts.txt"),
    ("Run", "Settings as columns",
     "qd run -s hosts.txt -- 'sysctl net.core.somaxconn vm.swappiness'"),
    ("Run", "Watch it over time",
     "qd run -s hosts.txt --every 10 --count 30 -- cat /proc/loadavg"),
    ("Run", "The servers in racks 1-3",
     "qd run --layout floor.dc --select 'rack[1-3]' -- ...   (needs binnacle)"),
    ("Run", "Why is the fleet slow?",
     "qd do -- agree script why-slow --servers hosts.txt --fleet-csv -- --csv"),
    ("Run", "Packets per second, everyone to everyone",
     "qd do -- mx run --for 60"),
    ("Run", "TCP bandwidth, full mesh",
     "qd do -- iperf-orchestrator --servers hosts.txt run"),
    ("Run", "How is every host doing right now?",
     "qd do -- dcprobe scan --servers hosts.txt -o host_status.tsv"),
    ("Read it back", "Who is far from the rest?", "qd outliers latest COLUMN"),
    ("Read it back", "Centre and spread, per rack",
     "qd stats latest COLUMN --by rack"),
    ("Read it back", "One host's answer, exactly",
     "provost source cNNNN   (qd log latest names them)"),
    ("Read it back", "Look around",
     "qd view   (everything: ] [ page, Enter opens)"),
    ("Over time", "What changed since last time?", "qd diff latest"),
    ("Over time", "Has it changed over the last five runs?",
     "qd compare NAME -c COLUMN --last 5"),
    ("Over time", "When did it start to slide?",
     "qd changes NAME -c COLUMN --higher-is-better"),
    ("Over time", "Every run of it, ever",
     "qd show ds:NAME   or   provost show NAME"),
    ("Judge and report", "Was that what the hardware should do?",
     "qd do -- reckon floor.dc --mx reports/ --overlay reckon.tsv"),
    ("Judge and report", "Who is far from their own peers?",
     "qd peers define sku --by sku; qd outliers latest COLUMN --peers sku"),
    ("Judge and report", "Is a small slide real, or noise?",
     "qd baseline set gold NAME --last 5; qd compare NAME --last 5 "
     "--baseline gold"),
    ("Judge and report", "Evidence for a test report",
     "qd report latest --out evidence/ --check limits.tsv --zip"),
    ("Judge and report", "Has every host had its facts, iperf and burn-in?",
     "qd coverage facts iperf burnin -s hosts.txt --owed owed/"),
    ("Larger jobs", "A rack at a time, and know where I got to",
     "qd campaign new NAME -s hosts.txt --by rack -- CMD; qd campaign run NAME"),
    ("Larger jobs", "Set up an experiment by answering questions",
     "qd doe new"),
    ("Larger jobs", "Which settings matter, and how much?",
     "qd doe run design.json -s hosts.txt -- 'CMD {factor}'; qd doe analyze ..."),
    ("Larger jobs", "Which settings of any command matter?",
     "qd doe init NAME --from 'CMD -P {streams}' --vary streams=1..16; "
     "qd doe run NAME.json -s hosts.txt"),
    ("Larger jobs", "Which value of a sysctl is best (and put it back)?",
     "qd doe init NAME --from CMD --vary sysctl:KEY=LOW..HIGH; "
     "qd doe run NAME.json -s hosts.txt --sudo"),
    ("Larger jobs", "Which of fio's settings matter on this drive?",
     "qd doe init fio --set filename=FILE; "
     "qd doe run fio-screen.json -s hosts.txt; qd doe analyze fio-screen"),
    ("Larger jobs", "A ready-made experiment on TCP, a NIC, the CPU, memory",
     "qd doe init --list; qd doe init tcp --set peer=HOST; "
     "qd doe run tcp-screen.json -s hosts.txt --sudo"),
    ("Larger jobs", "Where is the best setting, and is it inside the region?",
     "qd doe surface FOLLOWUP -c read_iops --report; qd web"),
    ("Larger jobs", "Run the rounds until the best fio settings are found",
     "qd doe optimize STUDY -c read_iops --budget 60"),
    ("Larger jobs", "Half the fleet against the other half",
     "qd split -s hosts.txt --ab --out ab/"),
    ("Larger jobs", "What were temperature and power doing meanwhile?",
     "qd join RUN splunk-export.csv --window +-30 --agg mean,max"),
    ("Stores and output", "Keep one project's runs apart",
     "qd store new NAME; qd store use NAME"),
    ("Stores and output", "Into a spreadsheet", "qd export latest --format csv"),
    ("Stores and output", "On the floor plan",
     "qd floor latest --layout floor.dc"),
    ("Help", "New to qd? Somewhere to try it, no fleet needed",
     "qd demo   (then docs/getting-started.md: ten minutes, a question a step)"),
    ("Help", "Can this machine drive the toolchain?", "qd doctor"),
    ("Help", "Tab to complete verbs, flags, runs and columns",
     'eval "$(qd completion bash)"   (in ~/.bashrc; zsh: ~/.zshrc)'),
]


def cmd_demo(args):
    """qd demo: the store `demo`, a made-up fleet's week (demo.py)."""
    from . import demo
    if getattr(args, "store", None):
        die("qd demo files into the store named demo, and no other: "
            "--store is for the commands that read it (qd log --store demo)")
    return demo.cmd_demo(sys.modules[__name__], args)


def cmd_again(args):
    """qd again [RUN]: RUN once more, as it ran, then qd diff (again.py)."""
    from . import again
    return again.cmd_again(sys.modules[__name__], args)


def cmd_survey(args):
    """qd survey: every host asked the standard questions, and one screen
    of who stands out (survey.py, QD-060)."""
    from . import survey
    return survey.cmd_survey(sys.modules[__name__], args)


def cmd_setup(args):
    """qd setup: the first-run guide (firstrun.py)."""
    from . import firstrun
    return firstrun.cmd_setup(sys.modules[__name__], args)


def cmd_hints(args):
    """The hints under the start card's Getting started, then under the
    full card's headings, in its order."""
    w = max(len(q) for _, q, _ in HINTS)
    lines = ["%s hints -- what you want to know, and the command" % PROG]
    for group in HINT_GROUPS:
        rows = [(q, c) for g, q, c in HINTS if g == group]
        if rows:
            lines.extend(["", group])
        for q, c in rows:
            lines.append("  %-*s  %s" % (w, q, c))
    sys.stdout.write(render.page(lines))
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def add_common(p):
    p.add_argument("--store", metavar="NAME|DIR",
                   help="the store to file into and read: a name from qd "
                   "store ls, or a directory (QD_STORE; else PROVOST_"
                   "WORKSPACE or the controlled directory you are in, then "
                   "the active store, then ~/.provost)")
    p.add_argument("--width", type=int, metavar="N",
                   help="cut tables to N columns of text (default: the "
                   "terminal's, none when piped)")
    p.add_argument("--no-fetch", action="store_true",
                   help="a remote store: read its copy here as it is, "
                   "fetching nothing (QD_NO_FETCH=1)")


def add_hosts(p):
    g = p.add_argument_group("hosts")
    g.add_argument("-s", "--servers", action="append", metavar="FILE|SPEC",
                   help="a host file, a range like node[01-24], or - for "
                   "stdin; repeatable (QD_SERVERS; hosts.txt or "
                   "servers.txt if present; none: this machine, by --via "
                   "local)")
    g.add_argument("-S", "--server", action="append", metavar="a,b,c",
                   help="hosts inline, repeatable")
    g.add_argument("--layout", metavar="FILE",
                   help="a .dc layout to select hosts from (via binnacle's "
                   "manifest)")
    g.add_argument("--select", action="append", metavar="SEL",
                   help="manifest selector: rack[1-3], +gpu, model=hgx*; "
                   "repeatable")
    g.add_argument("--first", type=positive, metavar="N",
                   help="only the first N hosts -- the canary before the "
                   "fleet")
    g.add_argument("--rerun", action="append", metavar="RUN",
                   help="the hosts that were not ok in RUN (latest, an id, "
                   "a name): unreachable, timed out, failed or not-run, "
                   "with their attributes; repeatable")


def add_query(p, sort=True):
    p.add_argument("--where", action="append", metavar="EXPR",
                   help="keep rows matching EXPR (mbps<900, status!=ok, "
                   "host~^wr01); repeatable, all must hold")
    if sort:
        p.add_argument("--sort", metavar="COLS",
                       help="order by these columns, -col descending; blanks "
                       "last")
    p.add_argument("--as", dest="as_", metavar="FORMAT",
                   help="read a file as this format rather than detecting it "
                   "(results, csv, json, grid, table, lines)")


def add_format(p, default_hint="text", help_=None):
    p.add_argument("--format", metavar="FMT",
                   help=help_ or "text (default), csv, tsv, json, ndjson or "
                   "md: the table behind the report, for whatever comes next")
    p.add_argument("-o", "--output", metavar="FILE",
                   help="write there instead of stdout")


def positive(text):
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a whole number" % text)
    if v < 1:
        # A guard that reads 0 as "not given" is a guard that is not there.
        raise argparse.ArgumentTypeError("wants 1 or more, got %d" % v)
    return v


def nonnegative_float(text):
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number" % text)
    if not v >= 0:
        raise argparse.ArgumentTypeError("wants 0 or more, got %s" % text)
    return v


def nonneg(text):
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a whole number" % text)
    if v < 0:
        raise argparse.ArgumentTypeError("wants 0 or more, got %d" % v)
    return v


def seconds(text):
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number of seconds"
                                         % text)
    if v <= 0:
        raise argparse.ArgumentTypeError("wants more than 0 seconds")
    return v


def add_ssh(sp, again=False):
    """The ssh group; `again` leaves out --via, --timeout and --sudo,
    which `qd again` takes from the run it repeats (QD-061)."""
    g = sp.add_argument_group("ssh")
    if not again:
        g.add_argument("--via", default=env("VIA"), metavar="LAUNCHER",
                       help="how the hosts are reached: ssh (default), srun "
                       "(inside a Slurm allocation; its nodes by default), "
                       "pdsh, clush, or local: this machine without ssh, "
                       "the default when no hosts are named (QD_VIA)")
    g.add_argument("-u", "--user", default=env("SSH_USER"),
                   help="ssh user (QD_SSH_USER; default: your ssh config)")
    g.add_argument("-j", "--jobs", type=positive,
                   default=env_int("JOBS", 32),
                   help="hosts contacted at once (QD_JOBS, 32)")
    if not again:
        g.add_argument("--timeout", type=seconds,
                       default=env_float("TIMEOUT", 60.0),
                       help="per-host command timeout, seconds; past it the "
                       "command is stopped on the host (QD_TIMEOUT, 60)")
    g.add_argument("--max-output", type=positive, metavar="BYTES",
                   default=env_int("MAX_OUTPUT", 4 * 1024 * 1024),
                   help="per-host output cap; past it the command is "
                   "stopped on the host and reported (QD_MAX_OUTPUT, 4 MiB)")
    g.add_argument("--ssh", default=env("SSH", "ssh"), metavar="CMD",
                   help="ssh transport (QD_SSH)")
    g.add_argument("--scp", default=env("SCP", "scp"), metavar="CMD",
                   help="scp transport (QD_SCP)")
    g.add_argument("--ssh-config", default=env("SSH_CONFIG"), metavar="FILE",
                   help="ssh and scp read FILE (ssh -F), not ~/.ssh/config "
                   "(QD_SSH_CONFIG)")
    g.add_argument("--reuse", action="store_true",
                   help="one ssh connection per host for the whole command "
                   "(ControlMaster), closed at the end (QD_SSH_REUSE=1)")
    if not again:
        g.add_argument("--sudo", action="store_true",
                       help="run the command under sudo -n")
    g.add_argument("--rate", default=env("RATE"), metavar="N/s",
                   help="no more than N new connections a second, evenly "
                   "spaced: for a bastion's MaxStartups (QD_RATE)")
    g.add_argument("--remote-dir", default=env("REMOTE_DIR", "/var/tmp"),
                   help="pushed files go in a directory of the run's own "
                   "in here, removed afterwards (QD_REMOTE_DIR, /var/tmp)")
    g.add_argument("--keep-remote", action="store_true",
                   help="leave the run's directory on the hosts")
    g.add_argument("--keep-preamble", action="store_true",
                   help="keep what a host's login shell prints before the "
                   "command in its answer, uncut (QD_KEEP_PREAMBLE=1)")
    return g


def add_passes(sp):
    add_failing(sp)
    g = sp.add_argument_group("what comes back")
    g.add_argument("--every", type=seconds, metavar="S",
                   help="repeat: a pass every S seconds")
    g.add_argument("--count", type=nonneg, default=None, metavar="N",
                   help="passes to run (1; 0 with --every runs until Ctrl-C)")
    return g


def nonneg_seconds(text):
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number of seconds"
                                         % text)
    if v < 0:
        raise argparse.ArgumentTypeError("wants 0 or more seconds")
    return v


def add_failing(sp):
    """When hosts fail (QD-027): stop starting more, or try them again."""
    g = sp.add_argument_group("when hosts fail")
    g.add_argument("--max-fail", default=env("MAX_FAIL"), metavar="N|P%",
                   help="start no new host once more than N hosts, or P%% "
                   "of those started, are not ok; the rest are not-run "
                   "rows and the run exits 1 (QD_MAX_FAIL)")
    g.add_argument("--max-fail-on", default=env("MAX_FAIL_ON", "any"),
                   choices=["any", "unreachable"],
                   help="what --max-fail counts: any status but ok "
                   "(default), or only unreachable, timeout and push-failed "
                   "(QD_MAX_FAIL_ON)")
    g.add_argument("--retries", type=nonneg, default=env_int("RETRIES", 0),
                   metavar="N",
                   help="try an unreachable or timed-out host up to N more "
                   "times in the run; every try is a row (QD_RETRIES, 0)")
    g.add_argument("--retry-delay", type=nonneg_seconds,
                   default=env_float("RETRY_DELAY", 0.0), metavar="S",
                   help="seconds between tries (QD_RETRY_DELAY, 0)")
    g.add_argument("--retry-failed", action="store_true",
                   help="--retries also tries a command that ran and "
                   "failed (non-zero exit) again")
    return g


def add_report(g, preview=20):
    g.add_argument("--preview", type=nonneg, default=preview, metavar="N",
                   help="rows of the dataset to print (%d; 0 for none)"
                   % preview)
    g.add_argument("-q", "--quiet", action="store_true",
                   help="the summary line only")


def add_safety(sp):
    g = sp.add_argument_group("safety")
    g.add_argument("--dry-run", action="store_true",
                   help="print the ssh (srun) command per host, or the "
                   "pdsh or clush call, and stop (less the lines qd puts "
                   "ahead of the command: where it starts, and how to stop "
                   "it)")
    g.add_argument("--limit", type=positive, metavar="N",
                   help="refuse to run wider than N hosts without --yes")
    g.add_argument("--yes", action="store_true",
                   help="proceed past --limit and the mutation guard")
    g.add_argument("--allow", metavar="FILE",
                   help="only commands matching a pattern in FILE run; "
                   "others need --confirm (QD_ALLOW)")
    g.add_argument("--read-only", action="store_true",
                   help="only the probes and allow-listed commands; never "
                   "--push, --script or --sudo (QD_READ_ONLY=1)")
    g.add_argument("--confirm", action="store_true",
                   help="ask, at a terminal, to run a command the "
                   "allow-list does not name")


def add_fleet(sp, preview=20):
    """Everything a verb that runs on the fleet takes, as `qd run` does."""
    add_hosts(sp)
    add_ssh(sp)
    g = add_passes(sp)
    add_report(g, preview)
    add_safety(sp)
    sp.set_defaults(no_store=False)
    return g


def add_split(sp, required=False):
    g = sp.add_argument_group("how to split (one of)")
    g.add_argument("--by", dest="split_by", metavar="ATTR",
                   help="a list per value: rack, row, role, any attribute")
    g.add_argument("--into", dest="split_into", type=positive, metavar="N",
                   help="N shards in list order")
    g.add_argument("--deal", dest="split_deal", type=positive, metavar="N",
                   help="N shards dealt round-robin")
    g.add_argument("--size", dest="split_size", type=positive, metavar="N",
                   help="waves of N in list order")
    g.add_argument("--random", dest="split_random", type=positive,
                   metavar="N", help="N groups at random (--seed, "
                   "--stratify ATTR)")
    g.add_argument("--ab", dest="split_ab", action="store_true",
                   help="two halves for an A/B comparison")
    g.add_argument("--canary", dest="split_canary", type=positive,
                   metavar="N", help="the first N, then the rest")
    g.add_argument("--pairs", dest="split_pairs", action="store_true",
                   help="two by two (--ring: each with the next)")
    g.add_argument("--reachable", dest="split_reachable",
                   action="store_true",
                   help="up and down, as binnacle's reachable finds them")
    g.add_argument("--answers", dest="split_answers", metavar="RUN",
                   help="by what each host said in a stored run")
    g.add_argument("--seed", type=int, help="for --random and --ab")
    g.add_argument("--stratify", metavar="ATTR",
                   help="for --random and --ab: spread every value of ATTR "
                   "across the groups")
    g.add_argument("--ring", action="store_true", help="for --pairs")
    return g


def build_parser():
    p = argparse.ArgumentParser(
        prog=PROG, add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-h", "--help", action="store_true")
    p.add_argument("-V", "--version", action="store_true")
    sub = p.add_subparsers(dest="verb", metavar="VERB")

    def verb(name, helptext):
        sp = sub.add_parser(name, help=helptext, description=helptext,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
        add_common(sp)
        return sp

    sp = verb("hosts", "expand and print the host list")
    add_hosts(sp)
    sp.add_argument("selectors", nargs="*", metavar="SEL",
                    help="manifest selectors, with --layout")
    sp.add_argument("--csv", action="store_true",
                    help="host,addr,port and every attribute, as CSV")
    sp.add_argument("--plain", action="store_true",
                    help="name[=addr[:port]] only, no attributes: the list "
                    "agree, mx and iperf-orchestrator read")
    sp.set_defaults(fn=cmd_hosts)

    sp = verb("run", "run a command on every host and keep the answers")
    add_hosts(sp)
    g = add_ssh(sp)
    g.add_argument("--push", action="append", metavar="FILE",
                   help="copy FILE to each host first, repeatable")
    g.add_argument("--script", metavar="FILE",
                   help="push FILE and run it; the words after -- are its "
                   "arguments")
    g = add_passes(sp)
    g.add_argument("--name", help="the run's name: the provost dataset its "
                   "answers go to, and what `qd show NAME` finds")
    g.add_argument("--no-store", action="store_true",
                   help="print the answers but keep nothing")
    add_report(g)
    add_safety(sp)
    sp.add_argument("command", nargs=argparse.REMAINDER,
                    help="-- COMMAND...")
    sp.set_defaults(fn=cmd_run)

    sp = verb("ask", "run a command on every host and show who agrees and "
              "who differs: qd run, then qd freq latest A (A: the answer's "
              "unnamed column)")
    add_hosts(sp)
    g = add_ssh(sp)
    g.add_argument("--push", action="append", metavar="FILE",
                   help="copy FILE to each host first, repeatable")
    g.add_argument("--script", metavar="FILE",
                   help="push FILE and run it; the words after -- are its "
                   "arguments")
    g = add_failing(sp)
    g.add_argument("--name", help="the run's name: the provost dataset its "
                   "answers go to, and what `qd show NAME` finds")
    add_safety(sp)
    sp.add_argument("command", nargs=argparse.REMAINDER,
                    help="-- COMMAND...")
    # one pass, always kept: what qd run does with no --every, --count or
    # --no-store, and the preview qd run's summary shows when the answer
    # is more than one column
    sp.set_defaults(fn=cmd_ask, count=1, every=None, no_store=False,
                    preview=20, quiet=False)
    sp = verb("again", "run a run again as it ran -- its command, hosts, "
              "--via, --sudo, --timeout and --name -- and show what changed")
    sp.add_argument("ref", nargs="?", default="latest", metavar="RUN",
                    help="the run to repeat (latest): any reference qd diff "
                    "takes")
    add_ssh(sp, again=True)
    add_failing(sp)
    add_safety(sp)
    sp.set_defaults(fn=cmd_again)

    sp = verb("do", "run a toolchain command here and keep what it left")
    sp.add_argument("--name", help="the run's name (default the tool's)")
    sp.add_argument("--import", dest="import_", action="append",
                    metavar="PATH", help="also read this file or directory "
                    "afterwards; repeatable")
    sp.add_argument("--read-only", action="store_true",
                    help="refuse: qd do's tools change the hosts "
                    "(QD_READ_ONLY=1)")
    sp.add_argument("--no-import", action="store_true",
                    help="keep stdout only; read nothing back")
    sp.add_argument("command", nargs=argparse.REMAINDER,
                    help="-- TOOL ARGS...")
    sp.set_defaults(fn=cmd_do)

    sp = verb("import", "file output already on disk into the store")
    sp.add_argument("paths", nargs="+", metavar="PATH")
    sp.add_argument("--name", help="the run's name (default the first "
                    "path's)")
    sp.add_argument("--as", dest="as_", metavar="FORMAT",
                    help="read as this format rather than detecting it")
    g = sp.add_argument_group("telemetry (another system's samples, for "
                              "qd join)")
    g.add_argument("--telemetry", action="store_true",
                   help="keep the paths as one telemetry table: time (UTC), "
                   "host, metric, value -- from a long export (a row a "
                   "sample) or a wide one (a column a metric)")
    g.add_argument("--map", metavar="FILE",
                   help="which column is which: time, host, metric, value "
                   "or metrics, time_format, tz; implies --telemetry "
                   "(docs/telemetry-and-export.md: \"Telemetry exports\")")
    g.add_argument("--alias", metavar="FILE",
                   help="lines NAME ALIAS...: keep each ALIAS's samples "
                   "under NAME, the run's name for it; implies --telemetry")
    sp.set_defaults(fn=cmd_import)

    sp = verb("log", "list the runs in the store, or describe one")
    sp.add_argument("ref", nargs="?", metavar="RUN")
    sp.add_argument("-n", type=positive, default=20,
                    help="the last N runs (20)")
    sp.add_argument("--all", action="store_true", help="every run")
    sp.set_defaults(fn=cmd_log)

    sp = verb("coverage", "which hosts each named test has run on, and "
              "how it went; the hosts that still owe it")
    sp.add_argument("names", nargs="*", metavar="NAME",
                    help="a run's --name or a probe's (facts, iperf, "
                    "burnin); none: every name in the store, newest first")
    add_hosts(sp)
    sp.add_argument("--since", metavar="DATE|RUN",
                    help="a run that started before this (YYYY-MM-DD, UTC, "
                    "or a run: latest~3, an id, a name) counts as never")
    sp.add_argument("--all", action="store_true",
                    help="with no NAME, every name, not the newest 8")
    sp.add_argument("--owed", metavar="DIR",
                    help="write DIR/NAME.txt for each name: the hosts that "
                    "owe it (never, or not ok), with their attributes, a "
                    "host list qd run -s reads")
    add_format(sp)
    sp.set_defaults(fn=cmd_coverage)

    sp = verb("show", "print a dataset as a table")
    sp.add_argument("ref", nargs="?", metavar="RUN")
    add_query(sp)
    sp.add_argument("--cols", metavar="A,B", help="only these columns")
    sp.add_argument("--limit", type=nonneg, metavar="N",
                    help="the first N rows")
    sp.add_argument("--full", action="store_true",
                    help="no cell or line cut short")
    sp.add_argument("--vertical", action="store_true",
                    help="one field per line: for wide rows and long text")
    add_format(sp)
    sp.set_defaults(fn=cmd_show)

    sp = verb("stats", "describe columns, or one in depth, or per group")
    sp.add_argument("ref", nargs="?", metavar="RUN")
    sp.add_argument("columns", nargs="*", metavar="COL")
    sp.add_argument("--by", action="append", metavar="COL",
                    help="one row per value of COL (repeatable, or a,b)")
    sp.add_argument("--agg", metavar="LIST",
                    help="with --by: mean,median,min,max,sum,stdev,p05,p25,"
                    "p75,p95,p99,range,count,distinct,first,last,top,worst,"
                    "auto")
    sp.add_argument("--peers", metavar="NAME",
                    help="one row per peer group of NAME (qd peers ls), "
                    "before any --by")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_stats)

    sp = verb("freq", "how often each value occurs, and who holds it")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("column", metavar="COL")
    sp.add_argument("--top", type=nonneg, default=20,
                    help="the N most common (20; 0 for all)")
    sp.add_argument("--loose", action="store_true",
                    help="squeeze whitespace and mask numbers before "
                    "counting")
    sp.add_argument("--label", metavar="COL",
                    help="name holders by COL (default host)")
    sp.add_argument("--all-labels", action="store_true",
                    help="every holder, not the first few")
    sp.add_argument("--lines", type=positive, default=12,
                    help="lines of a multi-line value or its diff (12)")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_freq)

    sp = verb("hist", "a histogram of a numeric column")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("column", metavar="COL")
    sp.add_argument("--bins", type=positive, help="number of bins")
    sp.add_argument("--bar-width", type=positive, default=40,
                    help="longest bar, in characters (40)")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_hist)

    sp = verb("outliers", "who sits far from the rest (median and MAD), or "
              "differs from its rack-mates (--categorical)")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("column", metavar="COL", nargs="?",
                    help="the column; with --categorical, a comma list "
                    "(default: every column but per-host identities)")
    sp.add_argument("--categorical", action="store_true",
                    help="values, not numbers: each host whose value "
                    "differs from the majority of its rack (or --peers "
                    "group), as agree names the odd one out; exit 1 when "
                    "one does")
    sp.add_argument("--match", metavar="COLS",
                    help="with --categorical: the columns a host's rows "
                    "are told apart by (default nic, when a host has "
                    "several rows)")
    sp.add_argument("--per", metavar="COL",
                    help="one value per COL first, its median (default: per "
                    "host when hosts repeat)")
    sp.add_argument("--no-per", action="store_true",
                    help="every row is its own opinion")
    sp.add_argument("--z", type=float, default=env_float("Z", 3.5),
                    help="robust z-score past which a value is an outlier "
                    "(QD_Z, 3.5)")
    sp.add_argument("--method", choices=stats.OUTLIER_METHODS, default="mad",
                    help="mad: robust z, by the median and MAD (default); "
                    "iqr: Tukey's fences, by the quartiles")
    sp.add_argument("--k", type=float, default=1.5,
                    help="with --method iqr: how many IQRs past a quartile "
                    "is out (1.5)")
    sp.add_argument("--min-diff", type=nonnegative_float, metavar="PCT",
                    help="and at least PCT%% from the median, as a share of "
                    "it: what qd survey asks (35)")
    sp.add_argument("--peers", metavar="NAME",
                    help="each host against its own peer group of NAME, not "
                    "the whole fleet")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_outliers)

    sp = verb("odd", "which hosts are unlike the rest, in any column: "
              "every column's outliers at once, ranked")
    sp.add_argument("ref", metavar="RUN", nargs="?",
                    help="the run to read (default: latest)")
    sp.add_argument("--top", type=positive, default=20, metavar="N",
                    help="list at most N hosts of each kind, numbers and "
                    "values (20)")
    sp.add_argument("--peers", metavar="NAME",
                    help="each host against its own peer group of NAME, not "
                    "the whole run (numbers) or its rack (values)")
    sp.add_argument("--z", type=float, default=env_float("Z", 3.5),
                    help="robust z-score past which a number is out "
                    "(QD_Z, 3.5)")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_odd)

    sp = verb("check", "pass or fail against a thresholds file, by "
              "requirement")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("--against", required=True, metavar="FILE",
                    help="thresholds: req, column, op, limit [limit2, where, "
                    "agg, unit, note, severity, weight]; agg is each, mean, median, "
                    "min, max, sum, stdev, range, p05..p99, or unitless cv, "
                    "skew, kurtosis (excess), zmax (robust |z|, as qd "
                    "outliers) "
                    "(docs/judging.md: \"Against requirements: qd check\")")
    sp.add_argument("--waivers", default=env("WAIVERS"), metavar="FILE",
                    help="excuse failures: req, justification [expires, "
                    "where, expect, granted_by] (QD_WAIVERS)")
    sp.add_argument("--manual", default=env("MANUAL"), metavar="FILE",
                    help="a person's results for op manual reqs: req, "
                    "verdict (pass, fail), by [date, where, note] "
                    "(QD_MANUAL)")
    sp.add_argument("--fail-level", default=env("FAIL_LEVEL", "info"),
                    metavar="LEVEL", help="exit 1 only for a failure at or "
                    "above this severity: info, low, medium, high, critical "
                    "(QD_FAIL_LEVEL, info)")
    sp.add_argument("--baseline", metavar="RUN|NAME",
                    help="what a limit written baseline, baseline-5%%, "
                    "baseline+2 is held to: an earlier run, or a qualified "
                    "baseline from qd baseline set (host by host under "
                    "each)")
    sp.add_argument("--rule", default=env("RULE"), metavar="RULE",
                    help="one verdict from the reqs, which sets the exit "
                    "status: all(..), any(..), not(..), atleast(N, ..), "
                    "weighted(0.8, ..) over reqs and globs, quoted, e.g. "
                    "'all(SYS-1*, atleast(3, SYS-2*))'; weights from a "
                    "weight column, blank 1 (QD_RULE) "
                    "(docs/judging.md: \"One verdict from many: --rule\")")
    sp.add_argument("--each", action="store_true",
                    help="a row per host per check, not one per check")
    sp.add_argument("--keep", action="store_true",
                    help="file the verdicts in the store, for qd web and qd "
                    "export")
    add_query(sp, sort=False)
    add_format(sp, help_="text (default), csv, tsv, json, ndjson, md, or "
               "junit: JUnit XML for CI, a testcase per check (per host per "
               "check with --each)")
    sp.set_defaults(fn=cmd_check)

    sp = verb("report", "an evidence package for a run or a campaign: "
              "data, manifest, hashes, summary")
    sp.add_argument("ref", nargs="?", metavar="RUN|campaign:NAME",
                    help="a run (latest), or campaign:NAME for every part "
                    "of a campaign or a design")
    sp.add_argument("-o", "--out", metavar="DIR",
                    help="write the package here: a new or empty directory "
                    "(default qd-report-RUN)")
    sp.add_argument("--check", metavar="FILE",
                    help="check each run against these thresholds, as qd "
                    "check --against does (default: the verdicts qd check "
                    "--keep filed, if any)")
    sp.add_argument("--waivers", metavar="FILE",
                    help="with --check: the waivers, as qd check --waivers "
                    "reads them; copied into inputs/ (QD_WAIVERS)")
    sp.add_argument("--baseline", metavar="RUN",
                    help="compare every numeric column's median with this "
                    "run's, as qd compare does")
    sp.add_argument("--drift", type=float, default=env_float("DRIFT", 5.0),
                    metavar="PCT", help="with --baseline: a median moving "
                    "more than PCT %% is a finding (QD_DRIFT, 5)")
    sp.add_argument("--z", type=float, default=env_float("Z", 3.5),
                    help="outliers: robust z-score past which a value is "
                    "one (QD_Z, 3.5)")
    sp.add_argument("--zip", action="store_true",
                    help="also write DIR.zip")
    sp.set_defaults(fn=cmd_report)

    sp = verb("pivot", "long to wide: rows by columns")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("--rows", metavar="COL")
    sp.add_argument("--cols", dest="cols_", metavar="COL")
    sp.add_argument("--values", metavar="COL",
                    help="aggregate this (default: count)")
    sp.add_argument("--agg", default="auto",
                    help="how cells reduce (auto: numbers mean, verdicts "
                    "worst, words most common)")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_pivot)

    sp = verb("trend", "a sparkline per host over time")
    sp.add_argument("ref", metavar="RUN")
    sp.add_argument("column", metavar="COL")
    sp.add_argument("--by", metavar="COL",
                    help="one line per value (default host)")
    sp.add_argument("--over", metavar="COL",
                    help="order by (default ts, timestamp, time, pass, ...)")
    sp.add_argument("--points", type=positive, default=40,
                    help="sparkline width (40)")
    add_query(sp, sort=False)
    add_format(sp)
    sp.set_defaults(fn=cmd_trend)

    sp = verb("diff", "what changed between two datasets")
    sp.add_argument("refs", nargs="+", metavar="RUN",
                    help="OLD NEW, or one run against the last run of the "
                    "same thing")
    sp.add_argument("--key", metavar="COLS",
                    help="match rows on these (default: host, test+target, "
                    "src+dst ...)")
    sp.add_argument("--cols", metavar="COLS", help="compare only these")
    sp.add_argument("--tolerance", type=float, default=0.0, metavar="PCT",
                    help="numeric changes within PCT %% do not count")
    sp.add_argument("--agg", default="auto",
                    help="how a repeated key reduces (auto)")
    sp.add_argument("--limit", type=nonneg, default=30,
                    help="changed keys to list (30; 0 for all)")
    sp.add_argument("--lines", type=positive, default=12,
                    help="lines of a text diff (12)")
    sp.add_argument("--where", action="append", metavar="EXPR",
                    help="applied to both sides")
    add_format(sp)
    sp.set_defaults(fn=cmd_diff)

    sp = verb("join", "a run's rows beside another system's telemetry, "
              "by host and time window")
    sp.add_argument("ref", metavar="RUN",
                    help="the rows: a run (each host's own window), RUN:"
                    "TABLE, ds:NAME or a file with --time")
    sp.add_argument("telemetry", metavar="TELEMETRY",
                    help="an export (CSV, TSV, NDJSON or JSON; read a line at "
                    "a time), or what qd import --telemetry kept")
    sp.add_argument("--window", default="run", metavar="run|+-N",
                    help="each row's window as it is (run), or widened N "
                    "seconds either side: +-30, 30s, 2m (run)")
    sp.add_argument("--agg", metavar="LIST",
                    help="figures per metric, comma-separated: mean, max, "
                    "min, median, p05, p25, p75, p95, p99, stdev, count, "
                    "first, last, delta, rate (mean,max)")
    sp.add_argument("--metrics", metavar="A,B",
                    help="only these metrics; * and ? match (default every "
                    "one)")
    sp.add_argument("--map", metavar="FILE",
                    help="which column of the export is which "
                    "(docs/telemetry-and-export.md: \"Telemetry exports\")")
    sp.add_argument("--alias", metavar="FILE",
                    help="lines NAME ALIAS...: the run's name for a host, "
                    "then what the telemetry calls it")
    sp.add_argument("--time", metavar="COL[,COL]",
                    help="the rows' own times instead: an instant (with "
                    "--window +-N) or a start and an end")
    sp.add_argument("--host-col", metavar="COL",
                    help="the column naming each row's host (default host, "
                    "target, ...)")
    sp.add_argument("--skew", metavar="RUN|none",
                    help="the qd probe skew run that says how far the hosts' "
                    "clocks were out (default the latest in the store)")
    add_query(sp)
    sp.add_argument("--cols", metavar="A,B", help="only these columns")
    add_format(sp)
    sp.set_defaults(fn=cmd_join)

    sp = verb("compare", "line up N stored runs: summary, host by host, "
              "what moved")
    sp.add_argument("refs", nargs="*", metavar="RUN",
                    help="runs to compare; one RUN (default latest) with "
                    "--last N takes the last N runs like it")
    sp.add_argument("-c", "--column", metavar="COL",
                    help="the column to compare (default: the medians of "
                    "every numeric column)")
    sp.add_argument("--last", metavar="N[@STORE]",
                    help="the last N runs of the same thing (5), in "
                    "--store or STORE")
    sp.add_argument("--group", metavar="NAME",
                    help="every run of a campaign or a design; with "
                    "--study, only the rows of one group (--per)")
    sp.add_argument("--campaigns", nargs=2, metavar=("A", "B"),
                    help="two whole campaigns (or designs) side by side: "
                    "every part of each, host by host, each column's value "
                    "in A and in B and the change")
    sp.add_argument("--study", metavar="STUDY",
                    help="every run of every design of a study (a screen "
                    "and its follow-ups), each factor's level a column; "
                    "-c the responses (default the configs')")
    sp.add_argument("--sort", metavar="COLS",
                    help="--study: order the runs (-COL descending)")
    sp.add_argument("--per", choices=list(drivesmod.PERS),
                    help="--study: a group is each drive, drive model, host "
                    "or the fleet; --group NAME its rows (default: every "
                    "row)")
    sp.add_argument("--baseline", metavar="RUN|NAME",
                    help="what the others are measured against: a run (the "
                    "first), or a qualified baseline's NAME (qd baseline "
                    "ls), which adds the significance test")
    sp.add_argument("--peers", metavar="NAME",
                    help="with -c: each peer group's median per run too")
    sp.add_argument("--alpha", type=float, default=env_float("ALPHA", 0.05),
                    metavar="P", help="against a qualified baseline: a "
                    "Holm-adjusted p below P is significant (QD_ALPHA, 0.05)")
    sp.add_argument("--min-drift", type=float,
                    default=env_float("MIN_DRIFT", 1.0), metavar="PCT",
                    help="against a qualified baseline: a significant "
                    "difference smaller than PCT %% is not a change "
                    "(QD_MIN_DRIFT, 1)")
    sp.add_argument("--key", metavar="COLS",
                    help="match rows on these (default host, as diff does)")
    sp.add_argument("--drift", type=float, default=env_float("DRIFT", 5.0),
                    metavar="PCT", help="a median moving more than PCT %% "
                    "is a change (QD_DRIFT, 5)")
    sp.add_argument("--agg", default="median",
                    help="how a key's repeated rows reduce (median)")
    sp.add_argument("--table", metavar="NAME",
                    help="which table of each run (data)")
    sp.add_argument("--where", action="append", metavar="EXPR",
                    help="applied to every run")
    sp.add_argument("--limit", type=nonneg, default=30,
                    help="changed keys to list (30; 0 for all)")
    add_format(sp)
    sp.set_defaults(fn=cmd_compare)

    sp = verb("changes", "where each host's level moved over a series of "
              "runs: change points and stable stretches")
    sp.add_argument("refs", nargs="*", metavar="RUN",
                    help="the runs, oldest first; one RUN (default latest) "
                    "takes every run like it up to it, or --last N of them")
    sp.add_argument("-c", "--column", metavar="COL",
                    help="the column to follow (required)")
    sp.add_argument("--last", metavar="N[@STORE]",
                    help="the last N runs of the same thing (default every "
                    "one), in --store or STORE")
    sp.add_argument("--group", metavar="NAME",
                    help="every run of a campaign or a design")
    sp.add_argument("--peers", metavar="NAME",
                    help="one series per peer group (its median per run), "
                    "not per host")
    sp.add_argument("--p", type=float, default=env_float("CHANGE_P", 0.05),
                    metavar="P", help="a change point needs no more than P "
                    "of the permutations to score as high (QD_CHANGE_P, "
                    "0.05)")
    sp.add_argument("--permutations", type=positive, default=100,
                    metavar="N", help="shuffles per test (100)")
    sp.add_argument("--min-change", type=float,
                    default=env_float("MIN_CHANGE", 1.0), metavar="PCT",
                    help="a step smaller than PCT %% is listed, not reported "
                    "(QD_MIN_CHANGE, 1)")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--higher-is-better", dest="higher", action="store_true",
                   help="a fall is a regression, a rise an improvement")
    g.add_argument("--lower-is-better", dest="lower", action="store_true",
                   help="a rise is a regression, a fall an improvement")
    sp.add_argument("--key", metavar="COLS",
                    help="one series per value of these (default host, as "
                    "compare)")
    sp.add_argument("--agg", default="median",
                    help="how a key's repeated rows in a run reduce (median)")
    sp.add_argument("--table", metavar="NAME",
                    help="which table of each run (data)")
    sp.add_argument("--where", action="append", metavar="EXPR",
                    help="applied to every run")
    sp.add_argument("--limit", type=nonneg, default=30,
                    help="changes and names to list (30; 0 for all)")
    add_format(sp)
    sp.set_defaults(fn=cmd_changes)

    sp = verb("peers", "peer groups: hosts that should measure alike, "
              "named and kept (define, ls, show, rm)")
    sp.add_argument("action", choices=["define", "ls", "show", "rm"])
    sp.add_argument("name", nargs="?", metavar="NAME")
    sp.add_argument("ref", nargs="?", metavar="RUN",
                    help="show: the groups the hosts of RUN fall in")
    g = sp.add_argument_group("define (one of)")
    g.add_argument("--by", metavar="COLS",
                   help="a row's group is its value of COLS (rack, sku), in "
                   "whatever is read")
    g.add_argument("--from", dest="from_file", metavar="FILE",
                   help="host and group, from a file (TSV, CSV, or two "
                   "words a line)")
    g.add_argument("--facts", metavar="COLS",
                   help="each host's COLS in the latest facts run, frozen: "
                   "--by COLS --run facts")
    g.add_argument("--run", metavar="RUN",
                   help="with --by: freeze each host's group as RUN has it")
    sp.add_argument("--note", metavar="TEXT", help="define: why, kept with it")
    sp.add_argument("--replace", action="store_true",
                    help="define: file over a definition of that name")
    sp.add_argument("--yes", action="store_true",
                    help="rm: do it; without it, only say what would go")
    add_format(sp)
    sp.set_defaults(fn=cmd_peers)

    sp = verb("baseline", "qualified baselines: blessed runs' figures, kept, "
              "for compare --baseline NAME (set, ls, show, rm)")
    sp.add_argument("action", choices=["set", "ls", "show", "rm"])
    sp.add_argument("name", nargs="?", metavar="NAME")
    sp.add_argument("refs", nargs="*", metavar="RUN",
                    help="set: the runs it is made from; one RUN with "
                    "--last N takes the last N runs like it")
    sp.add_argument("--last", type=positive, metavar="N",
                    help="set: the last N runs like RUN")
    sp.add_argument("--group", metavar="NAME",
                    help="set: every run of a campaign or a design")
    sp.add_argument("--peers", metavar="NAME",
                    help="set: figures per peer group of NAME (default: "
                    "every key together)")
    sp.add_argument("-c", "--column", action="append", metavar="COL",
                    help="set: the columns to keep (repeatable, or a,b; "
                    "default every numeric column the runs share)")
    sp.add_argument("--key", metavar="COLS",
                    help="set: match rows on these (default host, as compare "
                    "does)")
    sp.add_argument("--agg", default="median",
                    help="set: how a key's repeated rows reduce (median)")
    sp.add_argument("--table", metavar="NAME",
                    help="set: which table of each run (data)")
    sp.add_argument("--where", action="append", metavar="EXPR",
                    help="set: applied to every run")
    sp.add_argument("--note", metavar="TEXT",
                    help="set: why these runs are what good looks like")
    sp.add_argument("--replace", action="store_true",
                    help="set: file over a baseline of that name")
    sp.add_argument("--yes", action="store_true",
                    help="rm: do it; without it, only say what would go")
    add_format(sp)
    sp.set_defaults(fn=cmd_baseline)

    sp = verb("split", "cut a host list into several: by rack, shards, "
              "waves, random, A/B, pairs ...")
    add_hosts(sp)
    add_split(sp)
    sp.add_argument("--out", metavar="DIR",
                    help="write each list to DIR/NAME.txt")
    sp.add_argument("--prefix", metavar="P", help="file names start with P")
    sp.add_argument("--plain", action="store_true",
                    help="names only in the files: for agree, mx and "
                    "iperf_orchestrator, which read an attribute as a host")
    add_format(sp)
    sp.set_defaults(fn=cmd_split)

    sp = verb("probe", "ask the fleet something by name: facts, health, "
              "sysctl, gpu ... (none: the list); add NAME -- COMMAND and "
              "rm NAME: your own")
    sp.add_argument("names", nargs="*", metavar="PROBE",
                    help="probes and groups to run; or add NAME, rm NAME")
    g = sp.add_argument_group("your own probes (add, rm)")
    g.add_argument("--note", metavar="TEXT",
                   help="add: what it measures, shown in the catalogue")
    g.add_argument("--replace", action="store_true",
                   help="add: save over a probe of yours of that name")
    add_fleet(sp, preview=12)
    sp.set_defaults(fn=cmd_probe, command=None)

    sp = verb("survey", "ask every host the standard questions (facts, "
              "inventory); one screen of who stands out")
    add_fleet(sp, preview=0)
    sp.set_defaults(fn=cmd_survey)

    sp = verb("rm", "delete runs from the store: their answers, tables "
              "and rows (--yes)")
    sp.add_argument("refs", nargs="+", metavar="RUN",
                    help="latest, a run id, a run's --name (its latest), "
                    "ds:NAME for a whole dataset")
    sp.add_argument("--yes", action="store_true",
                    help="delete them; without it, only say what would go")
    sp.set_defaults(fn=cmd_rm)

    sp = verb("store", "named stores: new, ls, use, rename, rm, clear, "
              "export, import")
    sp.add_argument("action", nargs="?", choices=[
        "ls", "new", "use", "rename", "rm", "clear", "export", "import"])
    sp.add_argument("words", nargs="*", metavar="ARG",
                    help="new NAME | use NAME | rename OLD NEW | rm NAME | "
                    "clear [NAME] | export [NAME] FILE | import FILE")
    sp.add_argument("--path", metavar="DIR",
                    help="new: put the store here (default %s/NAME)"
                    % "~/.local/share/quarterdeck/stores")
    sp.add_argument("--remote", metavar="[USER@]HOST:PATH",
                    help="new: a store on another machine, read here from a "
                    "copy fetched over ssh")
    sp.add_argument("--delete", action="store_true",
                    help="rm: delete the store's files too")
    sp.add_argument("--yes", action="store_true",
                    help="clear: do it; without it, only say what would go")
    sp.add_argument("--as", dest="as_name", metavar="NAME",
                    help="import: the name to give it (default the one it "
                    "was exported under)")
    sp.set_defaults(fn=cmd_store)

    sp = verb("campaign", "run a system in parts, progress kept by muster, "
              "every part in provost")
    sp.add_argument("action", choices=["new", "run", "status", "retry",
                                       "ls", "estimate"])
    sp.add_argument("name", nargs="?", metavar="NAME")
    sp.add_argument("parts_named", nargs="*", metavar="PART",
                    help="retry: these parts (default: the ones that had "
                    "failures)")
    add_fleet(sp, preview=0)
    add_split(sp)
    sp.add_argument("--pool", metavar="FILE",
                    help="new: muster's pool, somewhere every worker can "
                    "read (default qd's cache)")
    sp.add_argument("--parts", type=positive, metavar="N",
                    help="run: this many parts, then stop (default all)")
    sp.add_argument("--lease", default="2h",
                    help="run: how long a part is held before it comes back "
                    "(2h)")
    sp.add_argument("--max-per", action="append", metavar="ATTR=N",
                    help="no more than N hosts sharing ATTR's value at once, "
                    "e.g. pdu=4 (repeatable; new keeps it, run may override)")
    sp.add_argument("--ramp", metavar="RATE",
                    help="host starts no faster than RATE: 6/min, 1/s, 120/h")
    sp.add_argument("--window", action="append", metavar="SPEC",
                    help="start parts only inside these hours: \"Mon-Fri "
                    "18:00-06:00\" (repeatable, local time)")
    sp.add_argument("--max-watts", action="append", metavar="[ATTR=]W",
                    help="a power budget: no more than W watts drawn at "
                    "once per ATTR value (pdu=7200), or in all (30000); a "
                    "host's draw is its watts attribute, else --watts")
    sp.add_argument("--watts", metavar="W",
                    help="the draw of a host with no watts attribute, under "
                    "--max-watts")
    sp.add_argument("--workers", type=positive, metavar="N",
                    help="estimate: workers running the campaign at once, "
                    "each with caps of its own (1)")
    sp.add_argument("--assume", type=seconds, metavar="SECONDS",
                    help="estimate: a host's duration where nothing in the "
                    "store has run the command")
    sp.add_argument("--start", metavar="YYYY-mm-ddTHH:MM",
                    help="estimate: when it would start (default now)")
    sp.add_argument("--json", action="store_true",
                    help="estimate: the figures as JSON")
    add_format(sp)
    sp.set_defaults(fn=cmd_campaign, command=[])

    sp = verb("doe", "designed experiments: doe designs, qd measures, doe "
              "analyses")
    sp.add_argument("action", nargs="?",
                    choices=["new", "init", "plan", "check", "run", "status",
                             "restore", "analyze", "next", "surface",
                             "optimize"])
    sp.add_argument("target", metavar="CONFIG|NAME", nargs="?",
                    help="new: the new design's name (else it asks); "
                    "init: a starting experiment (--list names them), "
                    "or with --from or --from-doe the new design's name; "
                    "plan/check/run: a doe "
                    "config; status: a design's or a study's name; "
                    "restore: the design's; "
                    "analyze/next/surface: the design's name; optimize: "
                    "the study's (or the design to start from)")
    add_fleet(sp, preview=0)
    sp.add_argument("--name", help="the design's name (default the "
                    "config's)")
    sp.add_argument("--set", action="append", dest="sets",
                    metavar="NAME=VALUE",
                    help="init: hold the fixed factor NAME at VALUE in the "
                    "config it writes (filename=/mnt/nvme1/qd-fio.dat, "
                    "size=4G); once for each")
    sp.add_argument("--from", dest="from_cmd", metavar="COMMAND",
                    help="init NAME: a config for any command, its "
                    "settings as {name}s ('iperf3 -c peer -P {streams}'); "
                    "writes NAME.json")
    sp.add_argument("--list", action="store_true", dest="list_starters",
                    help="init: the starting experiments, what each tunes "
                    "and needs, and doe's systems templates")
    sp.add_argument("--from-doe", dest="from_doe", metavar="TEMPLATE",
                    help="init [NAME]: one of doe's templates (doe init "
                    "--list), its factors, levels and responses, with "
                    "--from's command in place of its simulation; without "
                    "--from, what it holds")
    sp.add_argument("--vary", action="append", metavar="NAME=LOW..HIGH",
                    help="init --from: {NAME} varies over a range of numbers, "
                    "or over choices (NAME=a,b,c); once for each")
    sp.add_argument("--fix", action="append", metavar="NAME=VALUE",
                    help="init --from: {NAME} is held at VALUE; once for "
                    "each")
    sp.add_argument("--goal", choices=["screen", "optimum"],
                    help="init --from: screen, which settings matter "
                    "(default), or optimum, the best settings: what doe "
                    "suggest chooses the design for")
    sp.add_argument("--maximize", action="append", dest="directions",
                    type=lambda c: ("maximize", c), metavar="COL",
                    help="init --from: the response, a column the pilot "
                    "found, and higher is better (else it asks); with "
                    "--from-doe, RESPONSE=COL gives a template's response "
                    "its column")
    sp.add_argument("--minimize", action="append", dest="directions",
                    type=lambda c: ("minimize", c), metavar="COL",
                    help="init --from: the response, lower is better")
    sp.add_argument("--no-pilot", action="store_true",
                    help="init --from: run nothing first (the pilot runs the "
                    "command once, at the middle levels, on the first host, "
                    "to find the response's column); needs --maximize or "
                    "--minimize")
    sp.add_argument("--force", action="store_true",
                    help="init: write over a config already there")
    sp.add_argument("--seed", type=int, help="doe's run-order seed")
    sp.add_argument("--blocks-by", metavar="ATTR",
                    help="run the design's blocks on host groups by ATTR")
    sp.add_argument("--redo", action="store_true",
                    help="measure points that are measured already")
    sp.add_argument("-c", "--column", metavar="COL[,COL]",
                    help="analyze: the response columns (default: the "
                    "config's responses that name one); surface, "
                    "optimize: one")
    sp.add_argument("--agg", default="median",
                    help="analyze: one number per point from its hosts "
                    "(median)")
    sp.add_argument("--optimize", action="store_true",
                    help="analyze: doe optimize's recommendation too")
    sp.add_argument("--factors", metavar="A,B",
                    help="next: the factors to vary (default: the big "
                    "numeric ones, 2 to 4)")
    sp.add_argument("--budget", type=int, metavar="N",
                    help="init --from, next: the runs doe suggest may plan "
                    "for (30); "
                    "optimize: the runs it may make in all, never more "
                    "(needed)")
    sp.add_argument("--confirm-runs", type=positive, default=3, metavar="N",
                    help="optimize: runs at the predicted optimum (3)")
    sp.add_argument("--batch", type=positive, default=4, metavar="N",
                    help="optimize: points doe next-batch adds a round (4)")
    sp.add_argument("--strategy", default="refine",
                    choices=["refine", "model_guided", "bayesian"],
                    help="optimize: doe next-batch's strategy (refine)")
    sp.add_argument("--min-gain", type=float, default=2.0, metavar="PCT",
                    help="optimize: stop once a confirmed round improves "
                    "the best by under PCT%% (2)")
    sp.add_argument("-o", "--output", metavar="FILE",
                    help="init --from, next: the config written "
                    "(default NAME.json)")
    sp.add_argument("--do", action="store_true",
                    help="run, check: the command after -- is a toolchain "
                    "command qd do drives (mx, iperf-orchestrator, netmesh), "
                    "run once a point from here, not on each host; {hosts} "
                    "in it is -s's hosts, as a file (or the config's "
                    "metadata.qd_do)")
    sp.add_argument("--like", metavar="DESIGN",
                    help="run, check: on the hosts (and drives) DESIGN ran "
                    "on, holding what it held")
    sp.add_argument("--drives-together", action="store_true",
                    help="run: start all of a host's drives (drives=) at "
                    "once, for the bottlenecks they share; without it, one "
                    "drive at a time on each host")
    sp.add_argument("--per", choices=list(drivesmod.PERS),
                    help="analyze/next/surface/optimize: a group is each "
                    "drive, drive model, host, or the fleet (default: model "
                    "where the hosts named drives, else fleet)")
    sp.add_argument("--group", metavar="NAME",
                    help="analyze/next/surface/optimize: only this group "
                    "(a model, a host, or host:drive)")
    sp.add_argument("--block", choices=list(drivesmod.BLOCKS),
                    help="analyze/next/surface/optimize: each host's (or "
                    "drive's) value at a point an observation in a block "
                    "of its own")
    sp.add_argument("--json", action="store_true",
                    help="surface: doe's figures, and qd web's contours, "
                    "as JSON; optimize: its report as JSON")
    sp.add_argument("--report", nargs="?", const="", metavar="DIR",
                    help="analyze/surface: keep doe's HTML report and "
                    "plots, in DIR or qd's cache (which qd web links)")
    sp.set_defaults(fn=cmd_doe, command=[])

    sp = verb("export", "write a dataset out: csv, tsv, json, ndjson, md, "
              "overlay, hec, openmetrics")
    sp.add_argument("ref", nargs="?", metavar="RUN")
    add_query(sp)
    sp.add_argument("--cols", metavar="A,B", help="only these columns")
    sp.add_argument("--format", metavar="FMT",
                    help="csv, tsv, json, ndjson, md, overlay (the "
                    "floor-plan viewer's results), hec (Splunk HEC "
                    "events) or openmetrics (Prometheus text); default "
                    "from -o's extension, else csv")
    sp.add_argument("-o", "--output", metavar="FILE")
    sp.add_argument("--prefix", default="qd_",
                    help="overlay, openmetrics: prefix on every test or "
                    "metric name (qd_)")
    sp.add_argument("--sourcetype", metavar="ST",
                    help="hec: the events' sourcetype (default qd:TABLE)")
    sp.add_argument("--index", metavar="NAME",
                    help="hec: the Splunk index (default the token's)")
    sp.add_argument("--labels", metavar="A,B",
                    help="openmetrics: columns to label samples by, beside "
                    "host, peer and run")
    sp.add_argument("--target", metavar="COL",
                    help="overlay: the column naming hosts (default host)")
    sp.add_argument("--run", metavar="LABEL",
                    help="overlay: tag samples run=LABEL (default the "
                    "run id)")
    sp.set_defaults(fn=cmd_export)

    sp = verb("floor", "paint a dataset on the floor plan (dcviz serve)")
    sp.add_argument("ref", nargs="?", metavar="RUN")
    add_query(sp)
    sp.add_argument("--layout", metavar="FILE", help="the .dc floor plan")
    sp.add_argument("--prefix", default="qd_",
                    help="prefix on every overlay name (qd_)")
    sp.add_argument("--target", metavar="COL",
                    help="the column naming hosts (default host)")
    sp.add_argument("-p", "--port", type=positive)
    sp.add_argument("-n", "--no-browser", action="store_true")
    sp.add_argument("--dry-run", action="store_true",
                    help="write the overlay, print the dcviz command, stop")
    sp.set_defaults(fn=cmd_floor)

    sp = verb("view", "explore the store full-screen: everything in it, "
              "] [ to page; or one RUN")
    sp.add_argument("ref", nargs="?", metavar="RUN",
                    help="open on this (default: the store's contents)")
    add_query(sp)
    sp.set_defaults(fn=cmd_view)

    sp = verb("web", "the store in a browser: tables, charts, diffs")
    sp.add_argument("--host", default=env("WEB_HOST", "127.0.0.1"),
                    help="address to listen on (QD_WEB_HOST, 127.0.0.1 -- "
                    "this machine only; 0.0.0.0 shares it)")
    sp.add_argument("-p", "--port", type=positive,
                    default=env_int("WEB_PORT", 8100),
                    help="port, or the next free one above it (QD_WEB_PORT, "
                    "8100)")
    sp.add_argument("--layout", metavar="FILE",
                    help="a .dc floor plan for the Floor plan button")
    sp.add_argument("-n", "--no-browser", action="store_true",
                    help="do not open a browser")
    sp.add_argument("-q", "--quiet", action="store_true",
                    help="do not log every request")
    sp.add_argument("--token-file", metavar="FILE",
                    default=env("WEB_TOKEN_FILE", None),
                    help="the token every request needs, from FILE's first "
                    "line (QD_WEB_TOKEN_FILE; or QD_WEB_TOKEN).  Beyond "
                    "127.0.0.1 one is made and printed if none is given")
    sp.add_argument("--tls-cert", metavar="FILE",
                    default=env("WEB_TLS_CERT", None),
                    help="serve https with this certificate (PEM; "
                    "QD_WEB_TLS_CERT)")
    sp.add_argument("--tls-key", metavar="FILE",
                    default=env("WEB_TLS_KEY", None),
                    help="its private key, if not in the cert file "
                    "(QD_WEB_TLS_KEY)")
    sp.add_argument("--allow-writes", action="store_true",
                    help="beyond 127.0.0.1, let Floor plan write its "
                    "overlay into qd's cache (refused otherwise)")
    sp.set_defaults(fn=cmd_web)

    sp = verb("doctor", "which of the toolchain this machine can drive; "
              "with HOST, what ssh resolves for it")
    sp.add_argument("host", nargs="?", metavar="HOST",
                    help="show what qd's ssh resolves for HOST (ssh -G): "
                    "user, bastion, certificate, Kerberos, master; contacts "
                    "nothing")
    g = sp.add_argument_group("ssh")
    g.add_argument("-u", "--user", default=env("SSH_USER"),
                   help="ssh user (QD_SSH_USER; default: your ssh config)")
    g.add_argument("--ssh", default=env("SSH", "ssh"), metavar="CMD",
                   help="ssh transport (QD_SSH)")
    g.add_argument("--ssh-config", default=env("SSH_CONFIG"), metavar="FILE",
                   help="ssh reads FILE (ssh -F), not ~/.ssh/config "
                   "(QD_SSH_CONFIG)")
    sp.add_argument("--via", default=env("VIA"), metavar="LAUNCHER",
                    help="check this launcher: ssh (default), srun, pdsh, "
                    "clush or local (QD_VIA); exit 1 if it cannot run from "
                    "here")
    sp.set_defaults(fn=cmd_doctor)
    sp = verb("setup", "first run: check this machine (qd doctor), make "
              "and select a store if none is active, find the host list "
              "or offer to write hosts.txt, and run true on every host; "
              "asks only at a terminal")
    add_hosts(sp)
    add_ssh(sp)
    g = sp.add_argument_group("setup")
    g.add_argument("--yes", action="store_true",
                   help="make and select the store without asking, for a "
                   "script; it never writes hosts.txt, and never picks "
                   "among stores already registered")
    g.add_argument("--store-name", metavar="NAME",
                   help="the store to make when none is active (main)")
    sp.set_defaults(fn=cmd_setup)
    sp = verb("hints", "what you want to know -> the command")
    sp.set_defaults(fn=cmd_hints)
    sp = verb("demo", "file a made-up fleet's week in the store demo, to "
              "learn qd on: no hosts, ssh or network needed")
    sp.add_argument("--rebuild", action="store_true",
                    help="delete the demo store and file it again")
    sp.add_argument("--limits", action="store_true",
                    help="print the demo's requirements, a CSV for qd check "
                    "--against, and file nothing")
    sp.set_defaults(fn=cmd_demo)
    sp = verb("start", "the start card: the few commands to begin with, "
              "as bare qd prints it (qd --help: every command)")
    sp.set_defaults(fn=cmd_start)
    sp = verb("completion", "print tab completion for a shell, to eval "
              "from its rc file: eval \"$(qd completion bash)\" in "
              "~/.bashrc, or zsh in ~/.zshrc")
    sp.add_argument("shell", choices=["bash", "zsh"])
    sp.set_defaults(fn=cmd_completion)
    sp = verb("help", "every verb and every flag; with VERB, that verb's "
              "help, as qd VERB --help prints it; qd help basics: the "
              "start card")
    sp.add_argument("topic", nargs="?", metavar="VERB",
                    help="the verb to print the help of, or basics")
    sp.set_defaults(fn=None)
    return p, sub


def full_help(parser, sub):
    parts = [__doc__.strip(), ""]
    for name, sp in sub.choices.items():
        if name == "help":
            continue
        parts.append("=" * 72)
        parts.append(sp.format_help().rstrip())
        parts.append("")
    return "\n".join(parts) + "\n"


def verb_help(sub, name):
    """`qd help NAME`: what `qd NAME --help` prints, or exit 2 naming the
    verbs closest to NAME."""
    sp = sub.choices.get(name)
    if sp is not None:
        sys.stdout.write(sp.format_help())
        return 0
    verbs = [v for v in sub.choices if v != "help"]
    close = difflib.get_close_matches(name, verbs, n=3, cutoff=0.6) or \
        difflib.get_close_matches(name, verbs, n=3, cutoff=0)
    warn("no verb %r; the closest: %s; qd --help lists them all"
         % (name, ", ".join(close)))
    return 2


def glue_sort(argv):
    """`--sort -mbps` means descending, but argparse reads any word that
    starts with a dash as a flag; glue the value on so it reads as one.
    Nothing after `--` is touched: that is somebody's command."""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            out.extend(argv[i:])
            break
        if a == "--sort" and i + 1 < len(argv) and \
                argv[i + 1].startswith("-") and argv[i + 1] != "--":
            out.append("--sort=" + argv[i + 1])
            i += 2
            continue
        out.append(a)
        i += 1
    return out


def cmd_completion(args):
    from . import complete
    sys.stdout.write(complete.script(args.shell))
    return 0


def main(argv=None):
    _stdio_safe()
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = glue_sort(argv)
    # `campaign`, `doe` and `probe add` take positionals and then a
    # command after --;
    # argparse would hand everything after the first positional to the
    # command, options included, so the command is cut off first.
    tail = None
    if argv and argv[0] in ("campaign", "doe", "probe") and "--" in argv:
        i = argv.index("--")
        argv, tail = argv[:i], argv[i + 1:]
    parser, sub = build_parser()
    if argv and argv[0] == "__complete":
        # what the completion script asks for (QD-097): never an error
        from . import complete
        return complete.main(argv[1:], parser, sub)
    if not argv:
        # bare qd: the start card; qd --help, the full one (QD-058)
        sys.stdout.write(START)
        return 0
    try:
        args, extra = parser.parse_known_args(argv)
        # qd doe's CONFIG|NAME may be left out (qd doe init --list), and
        # argparse before Python 3.13 fills such a positional before the
        # options in front of it are read: `qd doe run --sudo net.json`
        # leaves net.json over.  It is the target (QD-082).
        if (extra and getattr(args, "fn", None) is cmd_doe and
                getattr(args, "target", "") is None and len(extra) == 1 and
                not extra[0].startswith("-")):
            args.target, extra = extra[0], []
        if extra:
            parser.error("unrecognized arguments: %s" % " ".join(extra))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if getattr(args, "no_fetch", False):
        os.environ["QD_NO_FETCH"] = "1"
    if args.version:
        out(VERSION_TEXT)
        return 0
    if args.help:
        sys.stdout.write(__doc__.lstrip())
        return 0
    if not args.verb:
        sys.stdout.write(START)
        return 0
    if args.verb == "help":
        if args.topic == "basics":
            sys.stdout.write(START)
            return 0
        if args.topic is not None:
            return verb_help(sub, args.topic)
        sys.stdout.write(full_help(parser, sub))
        return 0
    if tail is not None:
        args.command = tail
    args._argv = list(argv)     # as typed: what a report says made it
    if getattr(args, "count", "x") is None:
        args.count = 0 if args.every else 1
    try:
        # past --help and --version, which always work, as do the verbs that
        # only print what is written here (QD-107)
        if args.fn not in (cmd_start, cmd_hints, cmd_completion):
            check_numbers()
        return args.fn(args) or 0
    except QdError as exc:
        warn(str(exc))
        return exc.code
    except BrokenPipeError:
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        return 0
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        return 130
    finally:
        # --reuse's masters, however the command ended
        if getattr(args, "_reuse", None) is not None:
            args._reuse.close(getattr(args, "jobs", 32) or 32)
        # and what --via local still has running here (Ctrl-C)
        launch.stop_local()


if __name__ == "__main__":
    sys.exit(main())
