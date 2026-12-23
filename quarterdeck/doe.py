# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""Designed experiments on a fleet: doe designs and analyses, qd measures.

    qd doe init fio --set filename=FILE      a starting config: fio's screen
    qd doe init --list                       every starting experiment
    qd doe init tcp --set peer=HOST          TCP's sysctls, by iperf3
    qd doe init NAME --from 'CMD {x}' --vary x=1..16   any command's
    qd doe init NAME --from-doe TEMPLATE --from 'CMD {x}'  doe's template's
    qd doe plan CONFIG.json                  the design doe makes of it
    qd doe check CONFIG.json -s hosts.txt    is each host ready to run it
    qd doe run CONFIG.json -s hosts.txt -- 'iperf3 -c peer -P {streams}'
    qd doe status NAME                       which points are measured
    qd doe analyze NAME -c COLUMN[,COL...]   doe's effects, ANOVA, power
    qd doe analyze NAME -c COLUMN --report   and doe's plots and HTML report
    qd doe next NAME -c RESPONSE             a CCD/Box-Behnken follow-up
    qd doe run FOLLOWUP.json --like NAME     where NAME ran, as it held
    qd doe surface NAME -c RESPONSE          doe's response surface
    qd doe optimize STUDY -c RESPONSE --budget N   rounds until an optimum
    qd doe restore NAME [-s HOSTS]           put back the host settings it set

The design is design_of_experiments' (`doe`, pip install doehelper): its
config file (factors, levels, the design to use -- full or fractional
factorial, Plackett-Burman, Latin hypercube, central composite, ...), its
generator, its analysis.  qd adds the part doe leaves to a test script:
running each point of the design on the fleet, with every {factor} in the
command replaced by that point's level, and keeping what came back.

Each point is a qd run filed in provost like any other -- named after the
design, with the design, the point and its factor levels on every row --
so it can be shown, compared (`qd compare --group NAME -c mbps`) and
re-measured.  With --blocks-by ATTR the design's blocks run on different
host groups (one rack a block, say), which is what blocking is for.  A
point already measured is not run again unless asked (--redo), so an
interrupted design carries on where it stopped.

`qd doe analyze` reduces each point's runs to one response per column (the
median of COLUMN over the hosts, or --agg), writes them the way doe reads
results -- run_<id>.json beside the design's design_matrix.json, one key per
response, and no key at all for a response a point did not measure -- and
hands them to `doe analyze` (and `doe optimize` with --optimize).  Several
responses go to doe in one go, and doe's main effects (its --csv tables)
are ranked per response, the big factors being those inside doe's own 80%
Pareto line.  doe needs Python 3.10 and numpy; qd runs it as a command, so
qd itself keeps its 3.6 floor.

A config may carry what qd needs beyond doe's own keys, which doe ignores:
`metadata.qd_command`, the command a point runs (so `qd doe run CONFIG`
needs no command after --), `metadata.qd_timeout`, the seconds one point
needs (qd doe run's --timeout is at least that), and a `column` on each response, the column of
the filed run it is read from.  doe's `fixed_factors` -- what the design
holds still -- are put into the command by {name} like the factors.
`qd doe init fio` writes such a config: QD-067's Plackett-Burman screen of
fio's parameters on one drive of one host.  QD-082 added more starting
experiments -- fio-latency, tcp, nic, cpu and memory, the last four on the
host's own settings (below) -- and `qd doe init --list` says what each
tunes and needs.  A value only the user knows (the peer, the NIC, the
file) is a fixed factor left as <...>, which run and check refuse until
it is given (--set).  `--from-doe TEMPLATE` takes one of doe's own
templates' factors, levels and responses, with a real command in place
of the simulation it runs.

`qd doe next` (QD-069) takes a screen's ranked effects for one response
and writes a follow-up config: the big numeric factors varied, the rest
held at their better level, the design doe suggest's response-surface
choice, the study the screen's (metadata.qd_study).  `qd doe run --like`
runs it on the hosts the screen ran on, holding what the screen held.
The screen and its follow-ups are a study; quarterdeck/study.py lines up
every run of it (`qd compare --study`, qd web's study view, QD-070).

`qd doe optimize` (QD-072, quarterdeck/optimize.py) runs further rounds
until an optimum is found, with doe's steepest path and next batch (the
last section here) choosing the points.

A factor can be one of a host's settings (QD-081): `"qd_setting":
"sysctl:KEY"`, or `"qd_get"` and `"qd_set"` commands (`{value}` in the set
one).  `qd doe run` reads them on every host and keeps them in the store
(qd.doe_settings) before the first point, sets each point's values and
reads them back -- a host where one did not take does not measure that
point, and the values read go beside the factors as NAME.actual -- and
puts the kept values back: on a host as soon as a point fails there, and
everywhere when the run ends or stops.  `qd doe restore` puts back
whatever a run could not.  The section "The host's own settings as
factors" below.

On hosts that name their drives (drives=FILE,FILE, QD-073,
quarterdeck/drives.py), {drive} is each drive's file and every point runs
on every drive; responses() and the analyses built on it read one group
of drives (a drives.Selection: --per, --group, --block), and doe_results
writes each host's or drive's value as an observation of its own when
they are blocks.

A design's measurement can be a toolchain command `qd do` drives instead
(QD-084): `metadata.qd_do` in the config, or `qd doe run CONFIG --do --
TOOL ARGS`.  mx, iperf-orchestrator and netmesh measure across the whole
fleet from this machine, so each point runs the tool once, here, with
its {factor}s in the tool's arguments, and files what it left as `qd do`
files it -- every table a capture, the design, the point and its factors
on every row.  Such a point is measured when the tool exited 0 and left
something to file; its response is read from the first of its tables
that has the column (a results-format table, test/target/value, read as
a column a test), its hosts from the table's host column (host, target,
...), and a row whose own status says it failed is left out.  No host
list is given: the tool reaches its own, named in its arguments.

With --report doe's plots and HTML report are kept (in qd's cache unless a
directory is named), where qd web links them.  qd web's charts of a design
-- main effects, interactions, a Pareto of effect sizes -- are effects()'s
plain means of the points measured; the statistics stay doe's.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile

from .common import die, read_text, write_text
from . import drives as drivesmod, filing, hosts as hostmod, \
    store as storemod, table as tablemod, tools

DESIGNS = "qd.designs"
COLUMNS = ("design", "created", "command", "seed", "blocks_by", "config",
           "matrix")
FACTOR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_.-]*)\}")


def doe_argv():
    argv = tools.find_tool("doe")
    if not argv:
        die("designs come from design_of_experiments' doe, which is not "
            "installed here: pip install doehelper (it needs Python 3.10+)")
    return argv


def run_doe(args, cwd=None):
    try:
        p = subprocess.Popen(doe_argv() + list(args), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, cwd=cwd)
        out, _ = p.communicate()
    except OSError as exc:
        die("cannot run doe: %s" % exc)
    return p.returncode, out.decode("utf-8", "replace")


def read_config(path):
    if not os.path.isfile(path):
        die("no such design config: %s" % path)
    try:
        cfg = json.loads(read_text(path))
    except ValueError as exc:
        die("%s is not JSON: %s" % (path, exc))
    if not isinstance(cfg, dict) or not cfg.get("factors"):
        die("%s has no factors: a doe config names its factors and their "
            "levels (see `doe init --list`)" % path)
    return cfg


def design_name(cfg, path, name=None):
    if name:
        return filing.dataset_name(name)
    meta = cfg.get("metadata") or {}
    base = meta.get("name") or os.path.splitext(os.path.basename(path))[0]
    return filing.dataset_name(re.sub(r"\s+", "-", base.strip()).lower())


def seed_of(cfg, seed=None):
    """doe's run-order seed: the one given, else one drawn from the config
    itself, so `qd doe plan` shows the order `qd doe run` will use."""
    if seed is not None:
        return seed
    text = json.dumps(cfg, sort_keys=True).encode("utf-8")
    return int(hashlib.sha1(text).hexdigest()[:8], 16) % 1000003


def generate(cfg, seed=None):
    """The design doe makes of cfg: its design_matrix.json, parsed."""
    work = tempfile.mkdtemp(prefix="qd-doe-")
    try:
        cfg = json.loads(json.dumps(cfg))
        settings = cfg.setdefault("settings", {})
        settings["out_directory"] = os.path.join(work, "out")
        settings.setdefault("test_script", "true")
        conf = os.path.join(work, "config.json")
        write_text(conf, json.dumps(cfg, indent=2))
        args = ["generate", "--config", conf, "--output",
                os.path.join(work, "runner.sh")]
        if seed is not None:
            args += ["--seed", str(seed)]
        rc, out = run_doe(args, cwd=work)
        path = os.path.join(work, "out", "design_matrix.json")
        if rc != 0 or not os.path.isfile(path):
            die("doe generate made no design (exit %d):\n%s"
                % (rc, out.strip()[-1500:]))
        return json.loads(read_text(path))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def points(matrix):
    """[(run_id, block_id, [(factor, level)])] in the design's run order."""
    names = matrix.get("factor_names") or []
    out = []
    for r in matrix.get("runs") or []:
        fv = r.get("factor_values") or {}
        out.append((int(r["run_id"]), int(r.get("block_id") or 1),
                    [(n, str(fv.get(n, ""))) for n in names]))
    return out


def fixed_of(cfg):
    """doe's fixed_factors: what the design holds still, {name: value}."""
    fx = cfg.get("fixed_factors") or {}
    if not isinstance(fx, dict):
        return []
    return [(str(k), str(v)) for k, v in sorted(fx.items())]


def command_of(cfg):
    """The command the config names for its points (metadata.qd_command),
    or ""."""
    meta = cfg.get("metadata") or {}
    cmd = meta.get("qd_command") if isinstance(meta, dict) else None
    return cmd.strip() if isinstance(cmd, str) else ""


# {hosts} in a `qd do` design's tool, where it is no factor of its own: the
# hosts qd was given (-s, -S, --layout, --select), written to a file the
# tool reads, as `qd probe` gives a tool its hosts (QD-084)
DO_HOSTS = "hosts"


def do_of(cfg):
    """The `qd do` command line the config names for its points
    (metadata.qd_do, QD-084), or "": a tool run once a point, here."""
    meta = cfg.get("metadata") or {}
    cmd = meta.get("qd_do") if isinstance(meta, dict) else None
    return cmd.strip() if isinstance(cmd, str) else ""


def is_do(e):
    """Whether a point's run is a `qd do` of the design's tool (QD-084),
    not a fan-out over hosts."""
    return e.meta.get("kind") == "do"


def do_argv(template, levels, fixed=()):
    """A `qd do` design's point as the argv the tool runs: the template
    split as a shell would, then each word's {factor}s replaced -- so a
    level with a space in it is still one argument."""
    try:
        words = shlex.split(template)
    except ValueError as exc:
        die("the design's tool does not read as a command line (%s): %s"
            % (exc, template))
    return [substitute(w, levels, fixed) for w in words]


def timeout_of(cfg):
    """The seconds one point needs (metadata.qd_timeout), or None.  qd doe
    run uses at least this as its per-host --timeout, so a point that runs
    longer than qd's 60 s default is not stopped part-way."""
    meta = cfg.get("metadata") or {}
    v = meta.get("qd_timeout") if isinstance(meta, dict) else None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def substitute(template, levels, fixed=()):
    """{factor} replaced by its level, {name} of a fixed factor by its
    value; a {name} that is neither is an error, not a silent literal --
    except {drive}, each drive's own file, which is left for the drive it
    runs on (drives.fill, QD-073)."""
    d = dict(fixed)
    d.update(dict(levels))

    def one(m):
        if m.group(1) not in d:
            if m.group(1) == drivesmod.PLACEHOLDER:
                return m.group(0)
            die("the command names {%s}, which is not a factor of the "
                "design (factors: %s%s)" % (
                    m.group(1), ", ".join(k for k, _ in levels),
                    ("; held fixed: %s" % ", ".join(k for k, _ in fixed))
                    if fixed else ""))
        return d[m.group(1)]
    return FACTOR_RE.sub(one, template)


def unused(template, levels):
    named = set(FACTOR_RE.findall(template))
    return [k for k, _ in levels if k not in named]


# A fixed factor whose value is <...> is one only the user knows -- the
# peer, the NIC, the file -- left for them by a starting experiment
# (QD-082): qd doe run and check refuse to start while it is unset.
UNSET_RE = re.compile(r"^<[^<>]*>$")


def unset_fixed(cfg):
    """[(name, its <text>)]: the fixed factors still to be given."""
    return [(k, v) for k, v in fixed_of(cfg) if UNSET_RE.match(v.strip())]


def names_used(cfg, template):
    """The {name}s the command and the host settings' get and set commands
    use, and the fixed factors that are host settings themselves."""
    texts = [template]
    for f in cfg.get("factors") or []:
        if isinstance(f, dict):
            texts += [str(f.get("qd_get") or ""), str(f.get("qd_set") or "")]
    meta = cfg.get("metadata") or {}
    specs = meta.get("qd_settings") if isinstance(meta, dict) else None
    used = set()
    if isinstance(specs, dict):
        for n, spec in specs.items():
            used.add(n)
            if isinstance(spec, dict):
                texts += [str(spec.get("qd_get") or ""),
                          str(spec.get("qd_set") or "")]
    for t in texts:
        used.update(FACTOR_RE.findall(t))
    return used


def fill_fixed(text, fixed):
    """A host setting's command with each {name} of a fixed factor
    replaced by its value ({iface} in an ethtool's, QD-082); {value}, and
    any other {...} -- an awk program's, say -- left as they are."""
    d = dict((k, v) for k, v in fixed if k != "value")
    return FACTOR_RE.sub(lambda m: d.get(m.group(1), m.group(0)), text)


def file_design(st, prov, name, command, seed, blocks_by, cfg, matrix):
    b = filing.Batch()
    b.add_own(DESIGNS, filing.own_tsv(COLUMNS, [[
        name, storemod.now_iso(), command, "" if seed is None else str(seed),
        blocks_by or "", storemod.escape(json.dumps(cfg, sort_keys=True)),
        storemod.escape(json.dumps(matrix, sort_keys=True))]]))
    try:
        filing.notes_of(prov, b, "design")
    finally:
        b.cleanup()


def exists(st, name):
    return any(r.get("design") == name for r in st._read_own(DESIGNS))


def load(st, name):
    """The latest design filed under name: (row, cfg, matrix)."""
    rows = [r for r in st._read_own(DESIGNS) if r.get("design") == name]
    if not rows:
        known = sorted(set(r.get("design") for r in st._read_own(DESIGNS)))
        # a design is filed when it first runs, never by --dry-run
        # (QD-078): its absence says it has not been run here
        die("no design %r in the store %s%s: it has not been run there (a "
            "design is filed when it first runs; --dry-run files none)" % (
                name, st.shown(), (" (designs: %s)" % ", ".join(known))
                if known else ""))
    row = rows[-1]
    try:
        cfg = json.loads(storemod.unescape(row.get("config", "")))
        matrix = json.loads(storemod.unescape(row.get("matrix", "")))
    except ValueError:
        die("the design %s in the store is damaged (its config or matrix "
            "is not JSON)" % name)
    return row, cfg, matrix


def point_runs(st, name):
    """{run_id: [qd runs of that point, oldest first]}."""
    out = {}
    for e in st.entries():
        if e.meta.get("group") == name and \
                str(e.meta.get("part", "")).isdigit():
            out.setdefault(int(e.meta["part"]), []).append(e)
    return out


def answered(runs, sel=None):
    """Whether any of a point's runs had a host answer ok: a point every
    run of which failed everywhere has measured nothing, and `qd doe run`
    runs it again.  With sel (drives.Selection) naming a group, a target
    of that group must have answered."""
    if sel is None or sel.group is None:
        return any(do_answered(e) if is_do(e) else
                   ((e.meta.get("hosts") or {}).get("ok") or 0) > 0
                   for e in runs)
    return any(s == "ok" and sel.wants(h, d, m) and
               (do_answered(e) or not is_do(e))
               for e in runs for h, d, m, s in run_targets(e))


def do_answered(e):
    """A `qd do` point measured: the tool exited 0 and something it left
    was filed (QD-084)."""
    return e.meta.get("rc") == 0 and (e.meta.get("captures") or 0) > 0


# what a tool's own status column says of a row it did not measure: a
# `qd do` point's rows (QD-084) are the tool's, whose words vary (OK,
# PASS, FAILED, timeout), so a row is left out only when it says it failed
FAILED_WORDS = ("failed", "fail", "error", "timeout", "timed-out",
                "unreachable", "push-failed", "not-run", "down")


def do_row_ok(si, r):
    return si is None or r[si].strip().lower() not in FAILED_WORDS


def host_index(t):
    """Which of a `qd do` table's columns names the host a row is of: the
    first of host, target, ... (tools.TARGET_COLS) it has, or None."""
    for c in tools.TARGET_COLS:
        i = t.find(c, prefix=False)
        if i is not None:
            return i
    return None


def run_targets(e):
    """[(host, drive, model, status)]: a run's qd.hosts rows, every try at
    every target (a host, or one drive of it).  A `qd do` point's
    (QD-084) are its tables' rows, by their host column, ok unless the
    row's own status says it failed."""
    if is_do(e):
        out = []
        for t in point_tables(e):
            hi = host_index(t)
            if hi is None:
                continue
            si = t.find("status", prefix=False)
            for r in t.rows:
                if r[hi].strip():
                    out.append((r[hi], "", "", "ok" if do_row_ok(si, r)
                                else r[si].strip().lower()))
        return out
    out = []
    for h in e.store.host_rows(e.id):
        a = dict(storemod.split_attrs(h.get("attrs")))
        out.append((h.get("host", ""), a.get(drivesmod.DRIVE, ""),
                    a.get(drivesmod.MODEL, ""), h.get("status", "")))
    return out


def has_drives(st, name):
    """Whether the design's points ran on drives (hosts naming drives=)."""
    for rs in point_runs(st, name).values():
        for e in rs:
            if any(d for _, d, _, _ in run_targets(e)):
                return True
    return False


def groups(st, name, per):
    """[(group, [its targets, as host:drive])] the design's runs fall in
    under --per, in the order first run."""
    order, out = [], {}
    for _, rs in sorted(point_runs(st, name).items()):
        for e in rs:
            for h, d, m, _ in run_targets(e):
                if not h:
                    continue
                g = drivesmod.key(per, h, d, m)
                if g not in out:
                    order.append(g)
                    out[g] = []
                t = drivesmod.target_label(h, d)
                if t not in out[g]:
                    out[g].append(t)
    return [(g, out[g]) for g in order]


def own_group(cfg):
    """The drive group a design was made for (a follow-up's
    metadata.qd_group), as a drives.Selection, or None."""
    meta = cfg.get("metadata") or {}
    return drivesmod.from_meta(meta.get("qd_group")) \
        if isinstance(meta, dict) else None


def default_per(st, name, cfg):
    """--per when none is given: the design's own (a follow-up's), else
    model where its hosts named drives, else fleet."""
    own = own_group(cfg)
    return (own.per if own else None) or \
        ("model" if has_drives(st, name) else "fleet")


def selections(st, name, cfg, per=None, group=None, block=None, one=None):
    """The groups an analysis of the design `name` reads (QD-073):
    [(drives.Selection or None, [its targets, host:drive])], None being
    every row with one value a point, as before drives.  per defaults as
    default_per says; group picks one group, which a follow-up made for one
    group also names; block makes each host's or drive's value an
    observation.  one: what needs a single group (the words of the refusal
    when there are several).  `qd doe analyze`, next, surface and optimize
    read --per, --group and --block through this, and qd web its picker
    (QD-085), so the two choose alike."""
    from .common import PROG, plural
    own = own_group(cfg)
    per = per or default_per(st, name, cfg)
    same = own is not None and own.per == per
    block = block if block else (own.block if same else None)
    if group is None and same and own.group is not None:
        group = own.group
    drivesmod.Selection(per, None, block)       # refuses what cannot be
    if per == "fleet":
        if group not in (None, "fleet"):
            die("--group %s with --per fleet: the fleet is one group (--per "
                "model, host or drive to pick one)" % group)
        if not block:
            return [(None, [])]
        return [(drivesmod.Selection("fleet", None, block),
                 [t for _, ts in groups(st, name, "drive") for t in ts])]
    gs = groups(st, name, per)
    if group is not None:
        known = dict(gs)
        if group not in known:
            die("%s has no %s %r%s" % (
                name, per, group, (": its %ss are %s" % (
                    per, ", ".join(g for g, _ in gs))) if gs else
                " (none of its points has run)"))
        gs = [(group, known[group])]
    if not gs:
        die("%s: none of its points has run, so it has no %ss to analyse "
            "(%s doe status %s)" % (name, per, PROG, name))
    if one and len(gs) > 1:
        die("%s is for one group, and %s has %s under --per %s: --group "
            "NAME, one of %s (or --per fleet: every drive as one)" % (
                one, name, plural(len(gs), per), per,
                ", ".join(g for g, _ in gs)))
    return [(drivesmod.Selection(per, g, block), ts) for g, ts in gs]


def pers_of(st, name):
    """What a design's rows can be grouped by, as qd web's picker offers
    it: model and drive where its hosts named drives, host where it has
    run anywhere, and the fleet always."""
    out = []
    if has_drives(st, name):
        out.extend(["model", "drive"])
    if any(h for rs in point_runs(st, name).values() for e in rs
           for h, _, _, _ in run_targets(e)):
        out.append("host")
    return out + ["fleet"]


def view(st, name, cfg, per=None, group=None):
    """The one group of a design qd web shows at a time (QD-085): ({"per",
    "group" (None: every row), "members" (its targets), "pers" (what the
    picker offers), "default_per" (the terminal's --per when none is
    given), "groups" ([[group, [members]]] under per)}, the
    drives.Selection the engine reads it with: None, every row pooled).
    per defaults as `qd doe analyze`'s does, and group to the design's
    own, else the first: the terminal prints every group in turn, the page
    one at a time."""
    per = per or default_per(st, name, cfg)
    gs = groups(st, name, per) if per != "fleet" else []
    if group is None and gs:
        own = own_group(cfg)
        group = own.group if own is not None and own.per == per and \
            own.group is not None else gs[0][0]
    (sel, members), = selections(st, name, cfg, per, group)
    return {"per": per, "group": sel.group if sel is not None else None,
            "members": members, "pers": pers_of(st, name),
            "default_per": default_per(st, name, cfg),
            "groups": [[g, ts] for g, ts in gs]}, sel


def point_targets(runs, sel=None):
    """(targets that answered ok, every target) of a point's runs, each
    (host, drive), in the order they ran."""
    seen, ok = [], set()
    for e in runs:
        for h, d, m, s in run_targets(e):
            if sel is not None and not sel.wants(h, d, m):
                continue
            if (h, d) not in seen:
                seen.append((h, d))
            if s == "ok":
                ok.add((h, d))
    return [t for t in seen if t in ok], seen


def names(st):
    """Every design in the store, in the order they were first filed."""
    out = []
    for r in st._read_own(DESIGNS):
        if r.get("design") and r["design"] not in out:
            out.append(r["design"])
    return out


STATUS_COLUMNS = ["point", "block", "factors", "runs", "last_run", "ok"]


def status_rows(st, name, sel=None):
    """(the design's row, a STATUS_COLUMNS row per point, how many points
    have been measured: a host answered ok).  With sel (drives.Selection)
    naming a group, of that group alone (qd web's picker, QD-085): a
    point's runs that ran on one of its targets, and its targets that
    answered of those they ran on."""
    row, _, matrix = load(st, name)
    runs = point_runs(st, name)
    drives = has_drives(st, name)
    one = sel is not None and sel.group is not None
    rows, done = [], 0
    for rid, blk, lv in points(matrix):
        rs = runs.get(rid, [])
        if one:
            rs = [e for e in rs if any(sel.wants(h_, d, m)
                                       for h_, d, m, _ in run_targets(e))]
        done += 1 if answered(rs, sel if one else None) else 0
        last = rs[-1] if rs else None
        h = (last.meta.get("hosts") or {}) if last else {}
        if last is not None and is_do(last):
            # a `qd do` point (QD-084): how its tool exited, or that it
            # left nothing to file
            rows.append([str(rid), str(blk),
                         " ".join("%s=%s" % kv for kv in lv), str(len(rs)),
                         last.id, "ok" if do_answered(last) else
                         "exit %s" % last.meta.get("rc", "?")
                         if last.meta.get("rc") != 0 else "nothing filed"])
            continue
        if one and rs:
            okd, alld = point_targets(rs, sel)
            h = {"ok": len(okd), "total": len(alld)}
        elif drives and rs:
            # a point is a run per drive slot (or one with every drive):
            # the drives that answered of all it ran on
            okd, alld = point_targets(rs)
            h = {"ok": len(okd), "total": len(alld)}
        rows.append([str(rid), str(blk), " ".join("%s=%s" % kv for kv in lv),
                     str(len(rs)), last.id if last else "",
                     ("%d/%d" % (h.get("ok", 0), h.get("total", 0))) if h
                     else ""])
    return row, rows, done


def point_tables(e):
    """What a point's run measured, as tables: a fan-out's data table, or
    every table a `qd do` point's tool left (QD-084), in the order qd read
    them, a results-format table (test, target, value) read as a column a
    test.  Read once a run."""
    if not is_do(e):
        return [e.load("data")]
    got = getattr(e, "_point_tables", None)
    if got is None:
        got = [widen_results(e.load_info(info)) for info in e.tables]
        e._point_tables = got
    return got


def widen_results(t):
    """A results-format table (test, target, value, ...) as a table with
    a row a target (and whatever else its rows carry: peer, run) and a
    column a test, so a response is read from it by the test's name
    (mx_pps) as from any column; any other table as it is."""
    if not t.is_results():
        return t
    rest = [i for i in range(3, len(t.columns))]
    keys, tests, by = [], [], {}
    for r in t.rows:
        k = tuple([r[1]] + [r[i] for i in rest])
        if k not in by:
            keys.append(k)
            by[k] = {}
        if r[0] not in tests:
            tests.append(r[0])
        by[k][r[0]] = r[2]
    cols = ["target"] + [t.columns[i] for i in rest] + tests
    rows = [list(k) + [by[k].get(x, "") for x in tests] for k in keys]
    w = tablemod.Table(cols, rows, t.name, t.source, notes=list(t.notes))
    w.entry = getattr(t, "entry", None)
    return w


def do_table(e, column):
    """The table of a `qd do` point's run its response COLUMN is read
    from: the first, in the order qd read them, with a column of that
    name, else the first with a column it is a unique prefix of; None."""
    tabs = point_tables(e)
    for prefix in (False, True):
        for t in tabs:
            if t.find(column, prefix) is not None:
                return t
    return None


def point_cells(runs, column, sel=None):
    """[(host, drive, model, value)]: every row of a point's runs that
    answered ok with a COLUMN, of the group sel names (every row when sel
    is None or names none)."""
    out = []
    for e in runs:
        if is_do(e):
            t = do_table(e, column)
            if t is None:
                continue
            ci, hi = t.find(column), host_index(t)
            si = t.find("status", prefix=False)
            for r in t.rows:
                v = tablemod.to_base(r[ci])[0]
                if v is None or not do_row_ok(si, r):
                    continue
                h = r[hi] if hi is not None else ""
                if sel is None or sel.wants(h, "", ""):
                    out.append((h, "", "", v))
            continue
        t = e.load("data")
        if not t.has(column):
            continue
        si = t.index("status") if t.has("status") else None
        hi = t.index("host") if t.has("host") else None
        di = t.index(drivesmod.DRIVE) if t.has(drivesmod.DRIVE) else None
        mi = t.index(drivesmod.MODEL) if t.has(drivesmod.MODEL) else None
        # each cell on its family's base scale (bytes, seconds): one
        # point's 900M and another's 1.2G are one scale across runs
        nums = [tablemod.to_base(c)[0] for c in t.values(column)]
        for r, v in zip(t.rows, nums):
            if (si is not None and r[si] != "ok") or v is None:
                continue
            h = r[hi] if hi is not None else ""
            d = r[di] if di is not None else ""
            m = r[mi] if mi is not None else ""
            if sel is None or sel.wants(h, d, m):
                out.append((h, d, m, v))
    return out


def _agg(agg, cells):
    from .stats import AGGS
    v = AGGS[agg]([repr(c) for c in cells]) if cells else None
    if v is not None and not isinstance(v, float):
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = None
    return v


def _check_agg(agg):
    from .stats import AGGS
    if agg not in AGGS:
        die("unknown --agg %r" % agg)


def responses(st, name, column, agg="median", sel=None):
    """[(run_id, value or None, n)]: each point's response, one number
    from all its runs' rows (hosts that answered) -- of one group's
    drives, when sel (drives.Selection) names a group."""
    _check_agg(agg)
    _, _, matrix = load(st, name)
    runs = point_runs(st, name)
    out = []
    for rid, _, _ in points(matrix):
        cells = [v for _, _, _, v in point_cells(runs.get(rid, []), column,
                                                 sel)]
        out.append((rid, _agg(agg, cells), len(cells)))
    return out


def observations(st, name, column, agg="median", sel=None):
    """[(run_id, unit, value, n)]: under --block, each host's (or drive's)
    value at each point -- the --agg of its rows there -- in the design's
    run order, the units in the order first seen."""
    _check_agg(agg)
    _, _, matrix = load(st, name)
    runs = point_runs(st, name)
    out = []
    for rid, _, _ in points(matrix):
        order, by = [], {}
        for h, d, m, v in point_cells(runs.get(rid, []), column, sel):
            u = sel.unit(h, d)
            if u not in by:
                order.append(u)
                by[u] = []
            by[u].append(v)
        for u in order:
            out.append((rid, u, _agg(agg, by[u]), len(by[u])))
    return out


def doe_results(st, name, matrix, usable, agg, sel=None):
    """What doe reads for these responses: (the design matrix, {run_id:
    {response: value}}).  One run a point, its value the --agg over the
    group's rows; under --block a run a point and host (or drive), each
    unit its own block, so doe's ANOVA has a Block term.  A response a run
    did not measure is no key: blank, never 0."""
    per = {}
    if sel is None or not sel.block:
        for rname, _, _, resp in usable:
            for rid, v, _ in resp:
                if v is not None:
                    per.setdefault(rid, {})[rname] = v
        return matrix, per
    base = dict((int(r["run_id"]), r) for r in matrix.get("runs") or [])
    keys, units, vals = [], [], {}
    for rname, col, _, _ in usable:
        for rid, u, v, _ in observations(st, name, col, agg, sel):
            if v is None:
                continue
            if (rid, u) not in vals:
                vals[(rid, u)] = {}
                keys.append((rid, u))
            if u not in units:
                units.append(u)
            vals[(rid, u)][rname] = v
    order = dict((rid, i) for i, (rid, _, _) in enumerate(points(matrix)))
    keys.sort(key=lambda k: (order.get(k[0], 0), units.index(k[1])))
    runs = []
    for i, (rid, u) in enumerate(keys, 1):
        r = json.loads(json.dumps(base[rid]))
        r["run_id"], r["block_id"] = i, units.index(u) + 1
        runs.append(r)
        per[i] = vals[(rid, u)]
    mx = json.loads(json.dumps(matrix))
    mx["runs"] = runs
    meta = mx.get("metadata")
    if isinstance(meta, dict):
        meta["n_blocks"], meta["n_total_runs"] = len(units), len(runs)
    return mx, per


def response_name(column):
    """A response's name as doe keeps it: the column, made a word."""
    return re.sub(r"[^A-Za-z0-9_]+", "_", column).strip("_") or "response"


def specs(cfg, columns=None):
    """[(response name, column, optimize)]: the -c columns given (each a
    column, or a response of the config by name), else every response of
    the config that names its column; [] when neither says."""
    rs = [r for r in cfg.get("responses") or [] if isinstance(r, dict)]
    by_name = dict((r.get("name"), r) for r in rs)
    by_col = dict((r.get("column"), r) for r in rs if r.get("column"))
    out = []
    if columns:
        for c in columns:
            r = by_col.get(c) or by_name.get(c) or \
                by_name.get(response_name(c)) or {}
            col = r.get("column") or c
            out.append((r.get("name") if r.get("column") else
                        response_name(col), col,
                        r.get("optimize", "maximize")))
    else:
        out = [(r["name"], r["column"], r.get("optimize", "maximize"))
               for r in rs if r.get("name") and r.get("column")]
    seen = set()
    for n, _, _ in out:
        if n in seen:
            die("two responses are both named %s: -c each column once" % n)
        seen.add(n)
    return out


PARETO = 80.0   # doe's pareto_threshold: its Pareto chart's line


def big_factors(effects):
    """The first of doe's ranked effects whose contributions reach its 80%
    Pareto line: the few that matter, the rest being the trivial many."""
    out, total = [], 0.0
    for f, _, pct in effects:
        if total >= PARETO or not pct:
            break
        out.append(f)
        total += pct
    return out


def level_key(x):
    """Numbers by value, then the rest by name: the order a factor's two
    levels are taken in when the points say nothing of which is better."""
    try:
        return (0, float(x), "")
    except ValueError:
        return (1, 0.0, x)


def best_levels(matrix, effects, optimize, resp=None):
    """{factor: the better of its two levels for this response}.

    doe's effect is one level's mean less the other's, but which level is
    "the second" has changed between doe's releases (0.9 takes a
    categorical factor's text levels in the config's order, where 0.8
    took them by name), so its sign alone cannot say which level is
    better.  The points can: resp, [(run_id, value or None, n)] as
    responses() gives them, is the same numbers doe was given, and the
    better level is the one whose points' mean is better.  Without resp,
    or where both levels' means are equal, the sign is read with the
    levels in level_key's order."""
    lv, at = {}, {}
    for rid, _, levels in points(matrix):
        for f, v in levels:
            lv.setdefault(f, set()).add(v)
            at.setdefault(f, {})[rid] = v
    got = dict((r[0], r[1]) for r in resp or () if r[1] is not None)
    out = {}
    for f, eff, _ in effects:
        ls = sorted(lv.get(f, ()), key=level_key)
        if len(ls) != 2 or not eff:
            continue
        sums = dict((l, [0.0, 0]) for l in ls)
        for rid, v in at.get(f, {}).items():
            if rid in got:
                sums[v][0] += got[rid]
                sums[v][1] += 1
        means = [sums[l][0] / sums[l][1] if sums[l][1] else None for l in ls]
        if None not in means and means[0] != means[1]:
            up = means[1] > means[0]
        else:
            up = eff > 0
        higher, lower = (ls[1], ls[0]) if up else (ls[0], ls[1])
        out[f] = higher if optimize != "minimize" else lower
    return out


def read_effects(path):
    """doe's main_effects_<response>.csv: [(factor, effect, % contribution)]
    in doe's order, largest first; [] when doe wrote none."""
    import csv
    if not os.path.isfile(path):
        return []
    out = []
    with open(path) as f:
        for r in csv.DictReader(f):
            try:
                out.append((r["factor_name"], float(r["main_effect"]),
                            float(r["pct_contribution"])))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def read_tables(csv_dir, rname):
    """doe's other --csv tables for one response, as rows of text:
    {"model_adequacy": [[metric, value]], "stationary_point": ...,
    "cross_validation": ...}; a table doe did not write is not there."""
    import csv
    safe = rname.replace("/", "_").replace(" ", "_")
    out = {}
    for t in ("model_adequacy", "stationary_point", "cross_validation"):
        path = os.path.join(csv_dir, "%s_%s.csv" % (t, safe))
        if os.path.isfile(path):
            with open(path) as f:
                out[t] = [r for r in csv.reader(f)][1:]
    return out


def analyze(st, name, columns=None, agg="median", optimize=False, extra=(),
            report=None, detail=None, sel=None):
    """Write the responses as doe reads them and run doe analyze (and
    optimize) on all of them at once.  Returns (doe's text, the responses
    [(name, column, optimize, [(run_id, value or None, n)])], doe's ranked
    effects {name: [(factor, effect, pct)]}, the design's matrix).  With
    report (a directory, from report_dir), doe's plots and HTML report are
    kept there, with the results and config that made them.  With detail
    (a dict), doe's own texts and the rest of its --csv tables are put in
    it: "analyze", "optimize" and "csv" {response: {table: rows}}.  sel
    (drives.Selection): one group's drives, and --block (doe_results)."""
    row, cfg, matrix = load(st, name)
    sp = specs(cfg, columns)
    if not sp:
        die("analyze what? -c COLUMN[,COLUMN...]: the responses, as qd show "
            "names them (or a config whose responses name their column)")
    allr = [(n, c, o, responses(st, name, c, agg, sel)) for n, c, o in sp]
    usable = [r for r in allr if sum(1 for x in r[3] if x[1] is not None) >= 2]
    if not usable:
        n = max(sum(1 for x in r[3] if x[1] is not None) for r in allr)
        die("only %d of the design's %d points have a %s to analyse%s: "
            "`qd doe status %s` says which are measured" % (
                n, len(allr[0][3]), " or ".join(c for _, c, _, _ in allr),
                (" for %s" % sel.words()) if sel is not None and
                sel.group is not None else "", name))
    work = tempfile.mkdtemp(prefix="qd-doe-")
    try:
        out_dir = os.path.join(report or work, "results")
        csv_dir = os.path.join(work, "effects")
        os.makedirs(out_dir)
        # one run_<id>.json a point, a key per response it measured: a
        # response not measured is no key -- blank, never 0 -- and doe
        # leaves that point out of that response's analysis
        mx, per = doe_results(st, name, matrix, usable, agg, sel)
        write_text(os.path.join(out_dir, "design_matrix.json"),
                   json.dumps(mx, indent=2))
        for rid, vals in sorted(per.items()):
            write_text(os.path.join(out_dir, "run_%d.json" % rid),
                       json.dumps(vals, sort_keys=True))
        cfg = json.loads(json.dumps(cfg))
        cfg["responses"] = [{"name": rname, "optimize": o}
                            for rname, _, o, _ in usable]
        settings = cfg.setdefault("settings", {})
        settings["out_directory"] = out_dir
        settings.setdefault("test_script", "true")
        if report:
            settings["processed_directory"] = report
        conf = os.path.join(report or work, "config.json")
        write_text(conf, json.dumps(cfg, indent=2))
        args = ["analyze", "--config", conf, "--results-dir", out_dir] + \
            ([] if report else ["--no-plots", "--no-report"]) + \
            ["--partial", "--csv", csv_dir] + list(extra)
        rc, text = run_doe(args, cwd=work)
        if rc != 0:
            die("doe analyze failed (exit %d):\n%s" % (rc, text[-2000:]))
        if report:
            keep_report(out_dir, report)
        effects = {}
        for rname, _, _, _ in usable:
            safe = rname.replace("/", "_").replace(" ", "_")
            effects[rname] = read_effects(
                os.path.join(csv_dir, "main_effects_%s.csv" % safe))
        if detail is not None:
            detail["analyze"] = text
            detail["csv"] = dict((r[0], read_tables(csv_dir, r[0]))
                                 for r in usable)
        if optimize:
            rc, more = run_doe(["optimize", "--config", conf, "--results-dir",
                                out_dir, "--partial"], cwd=work)
            text += "\n" + more
            if detail is not None:
                detail["optimize"] = more
        return clean(text), allr, effects, matrix
    finally:
        shutil.rmtree(work, ignore_errors=True)


def ranking_lines(allr, effects, matrix, width=80, indent="  "):
    """Lines a response: its big factors, each with its share of the
    effect and the level that is better for that response, then the rest
    in doe's order."""
    import textwrap
    lines = []
    head = max([len(r[0]) for r in allr] + [8]) + 2
    pad = indent + " " * head
    wrap = max(40, (width or 80))

    def put(first, text):
        lines.extend(textwrap.wrap(text, wrap, initial_indent=first,
                                   subsequent_indent=pad,
                                   break_on_hyphens=False) or [first])

    for rname, _, o, resp in allr:
        first = indent + rname.ljust(head)
        eff = effects.get(rname)
        if eff is None:
            n = sum(1 for x in resp if x[1] is not None)
            put(first, "not analysed: %d point%s measured it" % (
                n, "" if n == 1 else "s"))
            continue
        if not eff:
            put(first, "doe gave no main effects")
            continue
        big = big_factors(eff)
        best = best_levels(matrix, eff, o, resp)
        put(first, "big: " + ", ".join(
            "%s %.0f%%%s" % (f, p, (" (%s %s)" % (
                "max" if o != "minimize" else "min", best[f]))
                if f in best else "")
            for f, _, p in eff if f in big))
        rest = ["%s %.0f%%" % (f, p) for f, _, p in eff if f not in big]
        if rest:
            put(pad, "then: " + ", ".join(rest))
    return lines


# ---------------------------------------------------------------------------
# The follow-up: `qd doe next SCREEN -c RESPONSE` (QD-069)
# ---------------------------------------------------------------------------

SURFACES = ("central_composite", "box_behnken")
MAX_FACTORS = 4     # a surface over more is rarely worth its runs
MIN_FACTORS = 2     # and one over fewer has no shape to show
BUDGET = 30         # doe suggest's room: a CCD on 2, a Box-Behnken on 3 or 4


def study_of(cfg, name):
    """The study a design belongs to: its metadata.qd_study, else its own
    name (a screen starts one)."""
    meta = cfg.get("metadata") or {}
    s = meta.get("qd_study") if isinstance(meta, dict) else None
    return s if isinstance(s, str) and s.strip() else name


def numeric(factor):
    """Whether a factor can be a surface's axis: not categorical, and two
    levels that are numbers."""
    if not isinstance(factor, dict) or factor.get("type") == "categorical":
        return False
    lv = factor.get("levels") or []
    if len(lv) != 2:
        return False
    try:
        float(lv[0])
        float(lv[1])
    except (TypeError, ValueError):
        return False
    return True


def suggest(n, budget):
    """doe suggest --goal response_surface for n numeric factors:
    (operation, doe's estimate of its runs, doe's reasons, doe's text)."""
    rc, text = run_doe(["suggest", "--factors", str(n), "--budget",
                        str(budget), "--goal", "response_surface"])
    m = re.search(r"operation\s*:\s*(\S+)", text)
    if rc != 0 or not m:
        die("doe suggest gave no design (exit %d):\n%s"
            % (rc, text.strip()[-1500:]))
    est = re.search(r"estimated runs\s*:\s*(\d+)", text)
    why = [ln.strip()[2:] for ln in text.splitlines()
           if ln.strip().startswith("- ")]
    return m.group(1), int(est.group(1)) if est else None, why, text


def choose(cfg, effects, best, picked=None):
    """Which of the screen's factors the follow-up varies.  Returns
    (varied [factor dicts], held [(name, level, why)], said [lines]).

    By default the big factors (inside doe's Pareto line) that are numeric,
    at most MAX_FACTORS, topped up to MIN_FACTORS from the next numeric
    factors that moved the response at all; with `picked`, those.  A
    categorical factor is never varied: it is held at its better level,
    and said.  Every factor not varied is held: at its better level for
    this response, or, where the screen saw no effect, at its first."""
    facs = [f for f in cfg.get("factors") or [] if isinstance(f, dict)]
    by = dict((f.get("name"), f) for f in facs)
    pct = dict((f, p) for f, _, p in effects)
    order = [f for f, _, _ in effects if f in by] + \
        [f.get("name") for f in facs if f.get("name") not in pct]
    said = []
    if picked:
        bad = [p for p in picked if p not in by]
        if bad:
            die("--factors: %s %s not a factor of the screen (its factors: "
                "%s)" % (", ".join(bad), "is" if len(bad) == 1 else "are",
                         ", ".join(f.get("name") for f in facs)))
        want = list(picked)
    else:
        big = big_factors(effects)
        want = [f for f in big if numeric(by[f])][:MAX_FACTORS]
        dropped = [f for f in big if numeric(by[f])][MAX_FACTORS:]
        if dropped:
            said.append("%s also inside the Pareto line: a surface over "
                        "more than %d factors is rarely worth its runs "
                        "(--factors to choose)" % (", ".join(dropped),
                                                   MAX_FACTORS))
        if len(want) < MIN_FACTORS:
            more = [f for f in order if f not in want and numeric(by[f])
                    and pct.get(f)][:MIN_FACTORS - len(want)]
            if more:
                said.append("%s added: the next largest numeric effect%s, "
                            "so the surface has two dimensions" % (
                                ", ".join(more),
                                "" if len(more) == 1 else "s"))
            want += more
    varied, held = [], []
    for name in order:
        f = by[name]
        if name in want and numeric(f):
            varied.append(f)
            continue
        level = best.get(name)
        if name in want or (not picked and name in big_factors(effects)):
            kind = "categorical" if f.get("type") == "categorical" else \
                "not numeric"
            said.append("%s is %s: a central composite or Box-Behnken "
                        "varies a number between two levels, so it is "
                        "held at %s%s" % (
                            name, kind, level or (f.get("levels") or [""])[0],
                            ", its better level" if level else
                            ", its first level"))
        if level is not None:
            held.append((name, level, "better"))
        else:
            held.append((name, str((f.get("levels") or [""])[0]), "first"))
    return varied, held, said


def follow_up(screen, row, cfg, rname, column, optimize, varied, held,
              operation, group=None):
    """The follow-up's doe config: the varied factors at the screen's
    levels, the rest and the screen's own fixed factors held, the
    screen's command and responses, and the study it belongs to.  group:
    the drive group (QD-073) it is for, which its name carries."""
    meta = dict((k, v) for k, v in (cfg.get("metadata") or {}).items()
                if k not in ("name", "description", "qd_note", "qd_like",
                             "qd_group", "qd_do_hosts"))
    name = filing.dataset_name("%s-%s-%s%s" % (
        screen, rname.replace("_", "-"),
        (safe_part(group).lower().replace("_", "-") + "-") if group else "",
        "ccd" if operation == "central_composite" else
        "bbd" if operation == "box_behnken" else operation))
    fixed = dict(fixed_of(cfg))
    for n, v, _ in held:
        fixed[n] = v
    # a host setting the screen varied and this holds is still set, at the
    # level held (QD-081): its keys go with it, to metadata.qd_settings
    specs = dict(meta.get("qd_settings") or {})
    for f in cfg.get("factors") or []:
        s = setting_of(f)
        if s is not None and s.name in fixed:
            specs[s.name] = s.config()
    if specs:
        meta["qd_settings"] = specs
    meta.update({
        "name": name,
        "description": "%s on %s of %s's factors, for %s (QD-069): %s "
                       "held." % (operation.replace("_", " "),
                                  " and ".join(f["name"] for f in varied),
                                  screen, rname,
                                  ", ".join("%s=%s" % (n, v)
                                            for n, v, _ in held) or
                                  "nothing else"),
        "qd_command": row.get("command") or command_of(cfg),
        "qd_study": study_of(cfg, screen),
        "qd_follows": {"design": screen, "response": rname,
                       "column": column, "optimize": optimize},
    })
    if do_of(cfg):
        # the screen ran a `qd do` tool once a point (QD-084): so does
        # its follow-up, and never a command on each host as well
        meta["qd_do"] = meta.pop("qd_command")
    factors = []
    for f in varied:
        f = json.loads(json.dumps(f))
        f["type"] = "continuous"
        factors.append(f)
    out = {"metadata": meta, "factors": factors, "fixed_factors": fixed,
           "responses": json.loads(json.dumps(cfg.get("responses") or [])),
           "settings": {"operation": operation, "block_count": 1}}
    return name, out


def between(matrix, varied):
    """[(factor, level)]: a level the design lays out between a factor's
    two whole-number levels that is not a whole number itself (doe
    before 0.5.4 put a Box-Behnken's middle of 1..32 at 16.5, DOE-005),
    which a tool counting jobs or I/Os cannot take."""
    out = []
    for f in varied:
        try:
            whole = all(float(x).is_integer() for x in f["levels"])
        except (TypeError, ValueError):
            continue
        if not whole:
            continue
        seen = set()
        for _, _, levels in points(matrix):
            for n, v in levels:
                if n != f["name"] or v in seen:
                    continue
                seen.add(v)
                try:
                    if not float(v).is_integer():
                        out.append((n, v))
                except ValueError:
                    pass
    return out


def screen_hosts(st, name):
    """The hosts a design's points ran on, in the order they first ran:
    [(host row of its latest point run there, via)] -- one for each drive
    of a host that named its drives (the row's drive= attribute says
    which).  A host or drive is there whether it answered or not."""
    runs = point_runs(st, name)
    seen, out = {}, []
    for rid in sorted(runs):
        for e in runs[rid]:
            for h in e.store.host_rows(e.id):
                n = h.get("host", "")
                if not n:
                    continue
                d = dict(storemod.split_attrs(h.get("attrs"))).get(
                    drivesmod.DRIVE, "")
                if (n, d) not in seen:
                    out.append((n, d))
                seen[(n, d)] = (h, e.meta.get("via") or "ssh")
    return [seen[k] for k in out]


def clean(text):
    """doe's report, less the warning about the stand-in test script qd
    gives it (qd ran the tests; doe only reads their results)."""
    return "\n".join(ln for ln in text.splitlines()
                     if "test_script" not in ln).strip("\n")


# ---------------------------------------------------------------------------
# Starting configs: `qd doe init NAME`
# ---------------------------------------------------------------------------

# QD-067: a Plackett-Burman screen of fio's parameters on one drive of one
# host.  The factors, levels and the reason for each are the proposal the
# owner approves (or changes) before the first real run; the manual says
# the same at more length,
# docs/larger-jobs.md: "A screen of fio's parameters: qd doe init fio"
FIO_COMMAND = (
    "fio --name=qd-screen --filename={filename} --size={size} --time_based "
    "--runtime={runtime} --ramp_time={ramp_time} --group_reporting "
    "--output-format=json --rw={rw} --rwmixread={rwmixread} --bs={bs}k "
    "--iodepth={iodepth} --numjobs={numjobs} --ioengine={ioengine} "
    "--direct={direct}")

FIO_SCREEN = {
    "metadata": {
        "name": "fio-screen",
        "description": "Plackett-Burman screen of fio's parameters on one "
                       "drive of one host (QD-067): which of them move "
                       "IOPS, bandwidth and latency most. Run twice "
                       "(block_count 2, QD-079): the second pass gives doe "
                       "a measure of run-to-run noise, so its ANOVA has "
                       "p-values, and its block term shows a drive that "
                       "changed between the passes (an SSD's write cache "
                       "filling, or heat).",
        "qd_command": FIO_COMMAND,
        # one point is the 10 s ramp and the 60 s run, plus fio's start
        # and the file's laying out: past qd's 60 s default --timeout
        "qd_timeout": 180,
        "qd_note": "fixed_factors.filename is the file fio writes: a file "
                   "on the drive under test (qd doe init fio --set "
                   "filename=/mnt/nvme1/qd-fio.dat names it); qd doe run "
                   "refuses to start until it is named. A /dev path writes "
                   "the raw device and destroys what is on it: qd doe run "
                   "refuses it without --yes.",
    },
    "factors": [
        {"name": "bs", "label": "block size",
         "levels": ["4", "128"], "type": "continuous",
         "unit": "KiB",
         "description": "Block size: 4k is the small random I/O that "
                        "IOPS is quoted for, 128k the large I/O streaming "
                        "work issues. It trades IOPS for bandwidth more "
                        "than any other setting."},
        {"name": "iodepth", "label": "I/Os in flight per job",
         "levels": ["1", "32"], "type": "continuous",
         "description": "I/Os each job keeps in flight: 1 is latency-bound, "
                        "one at a time; 32 fills a SATA/SAS queue and goes "
                        "a long way towards an NVMe drive's."},
        {"name": "numjobs", "label": "jobs submitting at once",
         "levels": ["1", "8"], "type": "continuous",
         "description": "Jobs (processes) submitting at once: parallelism "
                        "on the host side, which iodepth alone does not "
                        "give an NVMe drive's many queues. 8 stays under "
                        "a server's core count."},
        {"name": "rwmixread", "label": "share of reads",
         "levels": ["30", "70"], "type": "continuous",
         "unit": "% reads", "qd_min": 1, "qd_max": 99,
         "description": "Share of reads. Kept off 0 and 100 so every point "
                        "does reads and writes, and every response is "
                        "measured at every point: fio reports 0 for a "
                        "direction that did no I/O, which would read as a "
                        "measurement. qd_min and qd_max keep qd doe "
                        "optimize's later rounds inside 1 to 99."},
        {"name": "rw", "label": "sequential or random",
         "levels": ["rw", "randrw"], "type": "categorical",
         "description": "Access pattern, sequential (rw) or random "
                        "(randrw), both mixed so rwmixread applies at every "
                        "point. Categorical: a central composite or "
                        "Box-Behnken follow-up holds it at its better "
                        "level."},
        {"name": "ioengine", "label": "how fio submits I/O",
         "levels": ["libaio", "io_uring"],
         "type": "categorical",
         "description": "How fio submits I/O: both asynchronous, so iodepth "
                        "means the same at both levels (a synchronous "
                        "engine such as psync ignores iodepth). io_uring "
                        "needs Linux 5.1+ and a fio built with it (fio "
                        "--enghelp lists it)."},
        {"name": "direct", "label": "page cache or O_DIRECT",
         "levels": ["0", "1"], "type": "categorical",
         "description": "1 bypasses the page cache (O_DIRECT) and measures "
                        "the drive; 0 goes through it, and measures what "
                        "applications that do not use O_DIRECT get. libaio "
                        "is only asynchronous with direct=1, an interaction "
                        "a screen cannot separate from the main effects."},
    ],
    "fixed_factors": {
        "filename": "<a file on the drive under test>",
        "size": "8G",
        "runtime": "60",
        "ramp_time": "10",
    },
    "responses": [
        {"name": "read_iops", "column": "jobs.0.read.iops",
         "optimize": "maximize", "unit": "IO/s"},
        {"name": "write_iops", "column": "jobs.0.write.iops",
         "optimize": "maximize", "unit": "IO/s"},
        {"name": "read_bw", "column": "jobs.0.read.bw_bytes",
         "optimize": "maximize", "unit": "B/s"},
        {"name": "write_bw", "column": "jobs.0.write.bw_bytes",
         "optimize": "maximize", "unit": "B/s"},
        {"name": "read_lat_mean", "column": "jobs.0.read.clat_ns.mean",
         "optimize": "minimize", "unit": "ns"},
        {"name": "read_lat_p99",
         "column": "jobs.0.read.clat_ns.percentile.99.000000",
         "optimize": "minimize", "unit": "ns"},
        {"name": "write_lat_mean", "column": "jobs.0.write.clat_ns.mean",
         "optimize": "minimize", "unit": "ns"},
        {"name": "write_lat_p99",
         "column": "jobs.0.write.clat_ns.percentile.99.000000",
         "optimize": "minimize", "unit": "ns"},
    ],
    "settings": {"operation": "plackett_burman", "block_count": 2},
}

# QD-073: the same screen on every drive of every host.  The drives are
# the host lines' (drives=FILE,FILE drive_model=MODEL); {drive} is each
# one's file, so the config holds no filename of its own.
FIO_DRIVES_SCREEN = json.loads(json.dumps(FIO_SCREEN))
FIO_DRIVES_SCREEN["metadata"].update({
    "name": "fio-drives-screen",
    "description": "Plackett-Burman screen of fio's parameters on every "
                   "drive of every host (QD-073): which of them move IOPS, "
                   "bandwidth and latency most, per drive model. Run "
                   "once (QD-079): a model's drives measure each point "
                   "again, so qd doe analyze --block drive gives doe its "
                   "noise, and every drive run twice would double a "
                   "fleet's time.",
    "qd_command": FIO_COMMAND.replace("{filename}", "{drive}"),
    "qd_note": "Name each host's drives on its host line: node01 "
               "drives=/srv/nvme0/qd-fio.dat,/srv/nvme1/qd-fio.dat "
               "drive_model=PM9A3 -- a file on each drive's filesystem, "
               "which {drive} in the command becomes. A /dev path writes "
               "the raw device and destroys what is on it: qd doe run "
               "refuses it without --yes. One drive at a time on each host "
               "by default; --drives-together runs a host's drives at once."})
del FIO_DRIVES_SCREEN["fixed_factors"]["filename"]
FIO_DRIVES_SCREEN["settings"]["block_count"] = 1

# QD-082: fio's screen aimed at latency rather than IOPS -- the low queue
# depths latency-bound work runs at, every point through O_DIRECT and
# random, and the responses the p99 and p99.9 completion latencies.
FIO_LATENCY_COMMAND = (
    "fio --name=qd-latency --filename={filename} --size={size} --time_based "
    "--runtime={runtime} --ramp_time={ramp_time} --group_reporting "
    "--output-format=json --rw=randrw --rwmixread={rwmixread} --bs={bs}k "
    "--iodepth={iodepth} --numjobs={numjobs} --ioengine={ioengine} "
    "--direct=1")

FIO_LATENCY_SCREEN = {
    "metadata": {
        "name": "fio-latency-screen",
        "description": "Plackett-Burman screen of fio's parameters for "
                       "latency on one drive of one host (QD-082): which of "
                       "them move the p99 and p99.9 completion latency at "
                       "the low queue depths latency-bound work (a database, "
                       "a log) runs at. Random I/O, mixed, through O_DIRECT, "
                       "so the drive is measured and not the page cache. "
                       "Run twice (block_count 2) for doe's measure of "
                       "noise, as the fio screen is.",
        "qd_command": FIO_LATENCY_COMMAND,
        "qd_timeout": 180,
        "qd_needs": ["fio"],
        "qd_changes": "nothing on the host: fio writes the file you name, "
                      "and nothing else",
        "qd_note": "fixed_factors.filename is the file fio writes: a file "
                   "on the drive under test (qd doe init fio-latency --set "
                   "filename=/mnt/nvme1/qd-fio.dat names it); qd doe run "
                   "refuses to start until it is named. A /dev path writes "
                   "the raw device and destroys what is on it: qd doe run "
                   "refuses it without --yes.",
    },
    "factors": [
        {"name": "bs", "label": "block size",
         "levels": ["4", "16"], "type": "continuous", "dtype": "int",
         "unit": "KiB",
         "description": "Block size: 4k is the page a database or a "
                        "filesystem's metadata asks for, 16k a database's "
                        "larger page. A bigger I/O takes longer to move, so "
                        "it shows how much of the latency is transfer."},
        {"name": "iodepth", "label": "I/Os in flight per job",
         "levels": ["1", "8"], "type": "continuous", "dtype": "int",
         "description": "I/Os each job keeps in flight: 1 is one at a time, "
                        "the drive's own service time; 8 queues a little, as "
                        "a busy service does. Kept low on purpose: deep "
                        "queues are the IOPS screen's business, and every "
                        "I/O queued adds to the next one's wait."},
        {"name": "numjobs", "label": "jobs submitting at once",
         "levels": ["1", "4"], "type": "continuous", "dtype": "int",
         "description": "Jobs (processes) submitting at once: contention "
                        "for the drive and for the host's submission path, "
                        "which is where tail latency often comes from."},
        {"name": "rwmixread", "label": "share of reads",
         "levels": ["50", "90"], "type": "continuous", "dtype": "int",
         "unit": "% reads", "qd_min": 1, "qd_max": 99,
         "description": "Share of reads: 90 is a read-mostly service, 50 an "
                        "even mix. Writes in the mix stall reads behind "
                        "them (garbage collection on an SSD), the effect a "
                        "latency screen most needs to see. Kept off 0 and "
                        "100 so both directions are measured at every "
                        "point."},
        {"name": "ioengine", "label": "how fio submits I/O",
         "levels": ["libaio", "io_uring"], "type": "categorical",
         "description": "How fio submits I/O: libaio, the long-standing "
                        "asynchronous interface, or io_uring, with less "
                        "work per I/O in the kernel. io_uring needs Linux "
                        "5.1+ and a fio built with it (fio --enghelp lists "
                        "it)."},
    ],
    "fixed_factors": {
        "filename": "<a file on the drive under test>",
        "size": "8G",
        "runtime": "60",
        "ramp_time": "10",
    },
    "responses": [
        {"name": "read_lat_p99",
         "column": "jobs.0.read.clat_ns.percentile.99.000000",
         "optimize": "minimize", "unit": "ns",
         "description": "The read completion time 99 reads in 100 beat "
                        "(fio's clat, from submission to completion), "
                        "over every job: the tail a user waiting on a "
                        "read sees."},
        {"name": "read_lat_p999",
         "column": "jobs.0.read.clat_ns.percentile.99.900000",
         "optimize": "minimize", "unit": "ns",
         "description": "The same at 999 in 1000: the rarer stalls (a "
                        "flush, garbage collection) p99 can hide."},
        {"name": "write_lat_p99",
         "column": "jobs.0.write.clat_ns.percentile.99.000000",
         "optimize": "minimize", "unit": "ns",
         "description": "The write completion time 99 writes in 100 beat."},
        {"name": "write_lat_p999",
         "column": "jobs.0.write.clat_ns.percentile.99.900000",
         "optimize": "minimize", "unit": "ns",
         "description": "The write completion time 999 writes in 1000 "
                        "beat."},
        {"name": "read_iops", "column": "jobs.0.read.iops",
         "optimize": "maximize", "unit": "IO/s",
         "description": "Reads a second, beside the latencies: a setting "
                        "that buys a shorter tail with much less work "
                        "done shows here."},
        {"name": "write_iops", "column": "jobs.0.write.iops",
         "optimize": "maximize", "unit": "IO/s",
         "description": "Writes a second, for the same reason."},
    ],
    "settings": {"operation": "plackett_burman", "block_count": 2},
}


def _unless(get, put):
    """A set command that leaves the setting alone when it is the value
    already: some ethtools refuse a change that changes nothing, and a NIC
    resized resets its link."""
    return '[ "$(%s)" = {value} ] || %s' % (get, put)


# QD-082: TCP on the host sending (iperf3 -c sends to its peer), the
# settings a sender's throughput depends on.  The two sysctl ceilings on
# a buffer a program asks for itself (net.core.rmem_max, wmem_max) are left
# out: iperf3 asks for none without -w, and the kernel's autotuning is
# capped by tcp_wmem's maximum instead, which is a factor.
IPERF_PEER = "<a host running iperf3 -s>"
TCP_WMEM_GET = "sysctl -n net.ipv4.tcp_wmem | awk '{print $3}'"
TCP_WMEM_SET = ('sysctl -w "net.ipv4.tcp_wmem=$(sysctl -n net.ipv4.tcp_wmem '
                '| awk \'{print $1, $2}\') {value}"')
IPERF_RESPONSES = [
    {"name": "throughput", "column": "end.sum_received.bits_per_second",
     "optimize": "maximize", "unit": "bit/s",
     "description": "What the receiver got, over the whole test less the "
                    "omitted start: iperf3 -J's end.sum_received."},
    {"name": "retransmits", "column": "end.sum_sent.retransmits",
     "optimize": "minimize",
     "description": "Segments the sender sent again: loss, or a queue "
                    "somewhere overflowing."},
]

TCP_SCREEN = {
    "metadata": {
        "name": "tcp-screen",
        "description": "Full factorial of the TCP settings a sending host's "
                       "throughput depends on (QD-082): congestion control, "
                       "the most the kernel lets a send buffer grow to, and "
                       "parallel streams, measured by iperf3 -c to a peer. "
                       "Three factors at two levels each, every combination "
                       "(8), run twice (block_count 2) for doe's measure of "
                       "noise.",
        "qd_command": "iperf3 -c {peer} -J -t {seconds} -O {omit} "
                      "-P {streams}",
        "qd_needs": ["iperf3", "sysctl", "awk"],
        "qd_changes": "two sysctls, net.ipv4.tcp_congestion_control and "
                      "net.ipv4.tcp_wmem, for every connection on the host "
                      "while it runs; qd doe run puts them back",
        "qd_note": "fixed_factors.peer is the host iperf3 sends to (qd doe "
                   "init tcp --set peer=HOST names it); qd doe run refuses "
                   "to start until it is named. Start the server there "
                   "first: iperf3 -s -D. It serves one test at a time, so "
                   "with more than one host run them in turn (-j 1). "
                   "Setting a sysctl needs root: run with --sudo, or log in "
                   "as root. bbr needs the tcp_bbr module (modprobe "
                   "tcp_bbr); a host where it does not take measures none "
                   "of its points, and the run says so.",
    },
    "factors": [
        {"name": "congestion", "label": "TCP congestion control",
         "levels": ["cubic", "bbr"], "type": "categorical",
         "qd_setting": "sysctl:net.ipv4.tcp_congestion_control",
         "description": "The host's TCP congestion control "
                        "(net.ipv4.tcp_congestion_control), which the sender "
                        "runs: cubic, Linux's default, backs off on loss; "
                        "bbr paces to the bandwidth and round trip it "
                        "measures, and suffers less from shallow buffers or "
                        "a little loss. The host lists what it can use in "
                        "net.ipv4.tcp_available_congestion_control."},
        {"name": "send_buffer", "label": "most a send buffer grows to",
         "levels": ["4194304", "67108864"], "type": "continuous",
         "dtype": "int", "unit": "bytes",
         "qd_get": TCP_WMEM_GET, "qd_set": TCP_WMEM_SET,
         "description": "The third value of net.ipv4.tcp_wmem: the most the "
                        "kernel's autotuning lets a socket's send buffer "
                        "grow to. 4 MiB is Linux's default, 64 MiB what "
                        "fast or long paths are tuned to. A send buffer "
                        "under the path's bandwidth x round trip caps a "
                        "stream's throughput. The other two values are left "
                        "as the host has them."},
        {"name": "streams", "label": "parallel streams",
         "levels": ["1", "8"], "type": "continuous", "dtype": "int",
         "description": "Connections at once (iperf3 -P): one stream is "
                        "bound by one window and one CPU, eight show what "
                        "the link carries when the work is spread."},
    ],
    "fixed_factors": {
        "peer": IPERF_PEER,
        "seconds": "10",
        "omit": "2",
    },
    "responses": IPERF_RESPONSES,
    "settings": {"operation": "full_factorial", "block_count": 2},
}

# QD-082: the NIC's receive path -- its ring and interrupt coalescing --
# with the host receiving (iperf3 -R: the peer sends), where they matter.
# {iface} is filled into the ethtool commands from the fixed factors.
RX_RING_GET = ("ethtool -g {iface} | awk '/^Current hardware settings/{c=1} "
               "c && $1==\"RX:\"{print $2; exit}'")
RX_USECS_GET = "ethtool -c {iface} | awk '$1==\"rx-usecs:\"{print $2; exit}'"
ADAPTIVE_GET = "ethtool -c {iface} | awk '$1==\"Adaptive\"{print $3; exit}'"
# a NIC resized resets its link on most drivers: wait (20 s at most) for
# it to come back before the point measures
LINK_WAIT = ("for qd_i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 "
             "20; do case \"$(cat /sys/class/net/{iface}/operstate "
             "2>/dev/null)\" in up|unknown) break;; esac; sleep 1; done")

NIC_SCREEN = {
    "metadata": {
        "name": "nic-screen",
        "description": "Full factorial of the receive-side NIC settings "
                       "(QD-082): the receive ring's size, the interrupt "
                       "coalescing delay, and parallel streams, with the "
                       "host receiving from a peer (iperf3 -R). Three "
                       "factors at two levels each, every combination (8), "
                       "run twice (block_count 2) for doe's measure of "
                       "noise.",
        "qd_command": "iperf3 -c {peer} -J -R -t {seconds} -O {omit} "
                      "-P {streams}",
        "qd_timeout": 90,
        "qd_needs": ["iperf3", "ethtool", "awk"],
        "qd_changes": "the NIC's receive ring and coalescing (ethtool -G "
                      "and -C), with adaptive-rx off, for all of its "
                      "traffic while it runs; qd doe run puts them back. A "
                      "ring resized resets the link on most drivers",
        "qd_note": "fixed_factors.peer is the host that sends (qd doe init "
                   "nic --set peer=HOST), running iperf3 -s -D; "
                   "fixed_factors.iface is the NIC under test as `ip link` "
                   "names it, the same on every host (--set iface=ens1f0). "
                   "qd doe run refuses to start until both are named. Use a "
                   "NIC that does not carry your ssh session: resizing its "
                   "ring drops the link for a second or more. The ring's "
                   "levels must be within what `ethtool -g IFACE` lists as "
                   "its pre-set maximums. Needs root (--sudo). iperf3 -s "
                   "serves one test at a time: with more than one host, run "
                   "them in turn (-j 1).",
        "qd_settings": {
            "adaptive_rx": {"qd_get": ADAPTIVE_GET,
                            "qd_set": _unless(
                                ADAPTIVE_GET,
                                "ethtool -C {iface} adaptive-rx {value}")},
        },
    },
    "factors": [
        {"name": "rx_ring", "label": "receive ring entries",
         "levels": ["512", "4096"], "type": "continuous", "dtype": "int",
         "unit": "descriptors",
         "qd_get": RX_RING_GET,
         "qd_set": _unless(RX_RING_GET,
                           "{ ethtool -G {iface} rx {value} && %s; }"
                           % LINK_WAIT),
         "description": "Descriptors in the NIC's receive ring (ethtool -G "
                        "rx): packets that arrive while the host is busy "
                        "wait here, and are dropped when it is full. 512 "
                        "is a common default, 4096 a common maximum; a "
                        "bigger ring drops less in a burst but holds more "
                        "in cache. Resizing resets the link on most NICs, "
                        "so the set waits for it to come back up."},
        {"name": "rx_usecs", "label": "interrupt coalescing delay",
         "levels": ["4", "64"], "type": "continuous", "dtype": "int",
         "unit": "microseconds",
         "qd_get": RX_USECS_GET,
         "qd_set": _unless(RX_USECS_GET,
                           "ethtool -C {iface} adaptive-rx off rx-usecs "
                           "{value}"),
         "description": "How long the NIC waits after a packet before it "
                        "interrupts the host (ethtool -C rx-usecs): 4 us "
                        "interrupts almost at once, for low latency and "
                        "much CPU; 64 us batches packets, for less CPU per "
                        "byte. Adaptive coalescing is turned off while it "
                        "runs (adaptive_rx, held), so the value set is the "
                        "one used."},
        {"name": "streams", "label": "parallel streams",
         "levels": ["1", "8"], "type": "continuous", "dtype": "int",
         "description": "Connections at once (iperf3 -P): with one, one "
                        "receive queue and one CPU take everything; with "
                        "eight the NIC spreads them over its queues (RSS)."},
    ],
    "fixed_factors": {
        "peer": IPERF_PEER,
        "iface": "<the NIC under test, as ip link names it>",
        "seconds": "10",
        "omit": "2",
        "adaptive_rx": "off",
    },
    "responses": IPERF_RESPONSES + [
        {"name": "cpu", "column": "end.cpu_utilization_percent.host_total",
         "optimize": "minimize", "unit": "%",
         "description": "The receiving host's CPU while it ran: what "
                        "coalescing less often saves."},
    ],
    "settings": {"operation": "full_factorial", "block_count": 2},
}

# QD-082: the CPU's frequency policy, measured by sysbench's prime
# numbers.  The energy-performance preference is left out: under
# intel_pstate or amd-pstate in active mode the performance governor
# fixes it, and refuses any other value, so it cannot vary beside the
# governor.
CPUFREQ = "/sys/devices/system/cpu"
GOVERNOR_GET = "cat %s/cpu0/cpufreq/scaling_governor" % CPUFREQ
GOVERNOR_SET = ("for f in %s/cpu[0-9]*/cpufreq/scaling_governor; do "
                "echo {value} > \"$f\" || exit 1; done" % CPUFREQ)
BOOST_GET = ("if [ -e %(d)s/cpufreq/boost ]; then cat %(d)s/cpufreq/boost; "
             "elif [ -e %(d)s/intel_pstate/no_turbo ]; then "
             "echo $((1 - $(cat %(d)s/intel_pstate/no_turbo))); "
             "else echo 'no %(d)s/cpufreq/boost or intel_pstate/no_turbo' "
             ">&2; exit 1; fi" % {"d": CPUFREQ})
BOOST_SET = ("if [ -e %(d)s/cpufreq/boost ]; then "
             "echo {value} > %(d)s/cpufreq/boost; "
             "else echo $((1 - {value})) > %(d)s/intel_pstate/no_turbo; fi"
             % {"d": CPUFREQ})

CPU_SCREEN = {
    "metadata": {
        "name": "cpu-screen",
        "description": "Full factorial of the CPU's frequency policy "
                       "(QD-082): the governor, turbo boost, and threads, "
                       "measured by sysbench cpu (prime numbers: events per "
                       "second, and each event's 95th-percentile time). "
                       "Three factors at two levels each, every combination "
                       "(8), run twice (block_count 2) for doe's measure of "
                       "noise.",
        "qd_command": "sysbench cpu --threads={threads} --time={seconds} "
                      "--cpu-max-prime={max_prime} run",
        "qd_needs": ["sysbench"],
        "qd_changes": "every CPU's cpufreq governor and the turbo switch, "
                      "in /sys, for everything on the host while it runs; "
                      "qd doe run puts them back",
        "qd_note": "Nothing to name: qd doe run -s hosts.txt --sudo (writing "
                   "/sys needs root). A host without cpufreq (most virtual "
                   "machines) or without a turbo switch (cpufreq/boost, or "
                   "intel_pstate/no_turbo) runs none of its points, and the "
                   "run says why. The governor is read from cpu0 and put "
                   "back on every CPU.",
    },
    "factors": [
        {"name": "governor", "label": "cpufreq governor",
         "levels": ["performance", "powersave"], "type": "categorical",
         "qd_get": GOVERNOR_GET, "qd_set": GOVERNOR_SET,
         "description": "Every CPU's cpufreq governor: performance holds "
                        "the frequency high, powersave lets it fall when "
                        "idle and rise with load (under intel_pstate, as "
                        "its energy-performance preference says). Both "
                        "exist under every cpufreq driver."},
        {"name": "boost", "label": "turbo boost",
         "levels": ["0", "1"], "type": "categorical",
         "qd_get": BOOST_GET, "qd_set": BOOST_SET,
         "description": "Turbo boost off (0) or on (1): cpufreq/boost, or "
                        "intel_pstate's no_turbo the other way round. On, "
                        "a few busy cores run above base frequency while "
                        "power and heat allow; off, the speed is steadier "
                        "from run to run."},
        {"name": "threads", "label": "sysbench threads",
         "levels": ["1", "8"], "type": "continuous", "dtype": "int",
         "description": "sysbench's threads: one core busy, where boost "
                        "helps most, or eight, where the package's power "
                        "limit shares the boost out."},
    ],
    "fixed_factors": {
        "seconds": "10",
        "max_prime": "20000",
    },
    "responses": [
        {"name": "events_per_second", "column": "events per second",
         "optimize": "maximize", "unit": "events/s",
         "description": "sysbench's CPU speed: prime-number events a "
                        "second, all threads together."},
        {"name": "latency_p95", "column": "95th percentile",
         "optimize": "minimize", "unit": "ms",
         "description": "The 95th percentile of one event's time."},
    ],
    "settings": {"operation": "full_factorial", "block_count": 2},
}

# QD-082: transparent huge pages, measured by sysbench memory moving a
# fixed amount (--time=0: no time limit), so the time it takes is the
# response.  sysbench prints its rate inside a line of text, which
# provost files as a key, not as a number.
THP = "/sys/kernel/mm/transparent_hugepage"
# the kernel shows every choice with the one in force in brackets: that
# one ("always [madvise] never" -> madvise); a line without brackets as
# it is
THP_GET = "sed -n '/\\[/!p; s/.*\\[\\(.*\\)\\].*/\\1/p' %s/%%s" % THP
THP_SET = "echo {value} > %s/%%s" % THP

MEMORY_SCREEN = {
    "metadata": {
        "name": "memory-screen",
        "description": "Plackett-Burman screen of transparent huge pages "
                       "and how memory is used (QD-082): THP on or off, how "
                       "hard the kernel works to find huge pages, sequential "
                       "or random access, and the block each thread works "
                       "over, measured by the time sysbench memory takes to "
                       "move a fixed 16 GiB. Run twice (block_count 2) for "
                       "doe's measure of noise.",
        "qd_command": "sysbench memory --threads={threads} --time=0 "
                      "--memory-total-size={total} "
                      "--memory-block-size={block} "
                      "--memory-access-mode={access} "
                      "--memory-oper={oper} run",
        "qd_timeout": 300,
        "qd_needs": ["sysbench", "sed"],
        "qd_changes": "transparent huge pages' enabled and defrag, in /sys, "
                      "for every process on the host while it runs; qd doe "
                      "run puts them back",
        "qd_note": "Nothing to name: qd doe run -s hosts.txt --sudo (writing "
                   "/sys needs root). Huge pages matter most where memory "
                   "is touched at random over more than the TLB covers, "
                   "which is why access and block are factors. A process "
                   "already running keeps the pages it has.",
    },
    "factors": [
        {"name": "thp", "label": "transparent huge pages",
         "levels": ["always", "never"], "type": "categorical",
         "qd_get": THP_GET % "enabled", "qd_set": THP_SET % "enabled",
         "description": "Transparent huge pages (%s/enabled): always backs "
                        "large anonymous memory with 2 MiB pages, so one TLB "
                        "entry covers 512 times as much; never uses 4 KiB "
                        "pages only. madvise, the usual default, acts as "
                        "never for sysbench, which does not ask." % THP},
        {"name": "defrag", "label": "huge page defragmentation",
         "levels": ["madvise", "always"], "type": "categorical",
         "qd_get": THP_GET % "defrag", "qd_set": THP_SET % "defrag",
         "description": "How hard a fault tries for a huge page "
                        "(%s/defrag): always stalls to compact memory "
                        "until one is free, madvise only for memory that "
                        "asked. Matters only where thp is always, and most "
                        "on a host whose memory is fragmented." % THP},
        {"name": "access", "label": "access pattern",
         "levels": ["seq", "rnd"], "type": "categorical",
         "description": "sysbench's access mode: sequential, which the "
                        "prefetchers hide, or random, which misses the TLB "
                        "and is where huge pages help."},
        {"name": "block", "label": "block each thread works over",
         "levels": ["4M", "1G"], "type": "categorical",
         "description": "The block each thread reads and writes over "
                        "(--memory-block-size): 4 MiB fits in a large cache "
                        "and in a few huge pages, 1 GiB in neither."},
    ],
    "fixed_factors": {
        "threads": "1",
        "total": "16G",
        "oper": "write",
    },
    "responses": [
        {"name": "total_time", "column": "total time",
         "optimize": "minimize", "unit": "s",
         "description": "The time sysbench took to move the fixed total: "
                        "lower is faster memory."},
    ],
    "settings": {"operation": "plackett_burman", "block_count": 2},
}

# qd doe init NAME: the starting experiments, in --list's order -- the
# file each writes, its config, what it tunes and what it needs
STARTERS = (
    ("fio", "fio-screen.json", FIO_SCREEN,
     "fio's parameters on one drive of one host: IOPS, bandwidth, latency",
     "fio; a file on the drive (--set filename=FILE)"),
    ("fio-drives", "fio-drives-screen.json", FIO_DRIVES_SCREEN,
     "the same screen on every drive of every host, per drive model",
     "fio; each host's drives= on its host line"),
    ("fio-latency", "fio-latency-screen.json", FIO_LATENCY_SCREEN,
     "fio's parameters for p99 and p99.9 latency at low queue depths",
     "fio; a file on the drive (--set filename=FILE)"),
    ("tcp", "tcp-screen.json", TCP_SCREEN,
     "TCP sending: congestion control, send buffer, streams (sysctls)",
     "iperf3; a peer running iperf3 -s (--set peer=HOST); root"),
    ("nic", "nic-screen.json", NIC_SCREEN,
     "the NIC receiving: ring size, interrupt coalescing (ethtool)",
     "iperf3, ethtool; a peer (--set peer=HOST), the NIC (--set "
     "iface=NAME); root"),
    ("cpu", "cpu-screen.json", CPU_SCREEN,
     "the CPU's frequency: governor, turbo boost, threads (sysbench cpu)",
     "sysbench; cpufreq in /sys; root"),
    ("memory", "memory-screen.json", MEMORY_SCREEN,
     "transparent huge pages and defrag (sysbench memory)",
     "sysbench; root"),
)
for _kind, _, _cfg, _, _ in STARTERS:
    _cfg["metadata"].setdefault("qd_starter", _kind)
EXAMPLES = dict((k, (path, cfg)) for k, path, cfg, _, _ in STARTERS)


def init(kind, path=None, sets=(), force=False):
    """Write the starting config `kind` (EXAMPLES) to path (its own name in
    this directory by default); returns (path, config).  sets, [(name,
    value)] from --set (QD-079), holds those fixed factors at those values
    in what is written, so the config needs no editing by hand: the file
    on the drive under test, a smaller size.  force: write over a file
    there already."""
    if kind not in EXAMPLES:
        die("no starting config %r: %s (qd doe init --list says what "
            "each tunes)" % (kind, ", ".join(k for k, _, _, _, _ in STARTERS)))
    default, cfg = EXAMPLES[kind]
    path = path or default
    if os.path.exists(path) and not force:
        die("%s is there already: move it, edit it, or --force to write "
            "over it" % path)
    cfg = json.loads(json.dumps(cfg))
    fixed = cfg.get("fixed_factors") or {}
    varied = [f.get("name") for f in cfg.get("factors") or []]
    for name, value in sets or ():
        if name in varied:
            die("--set %s: the %s design varies %s (its levels are in the "
                "config's factors): --set holds a fixed factor, one of %s"
                % (name, kind, name, ", ".join(sorted(fixed)) or "none"))
        if name not in fixed:
            die("--set %s: the %s design holds no %s fixed; it holds %s%s"
                % (name, kind, name, ", ".join(sorted(fixed)) or "none",
                   "; its drives' files are each host's drives= (the "
                   "config's qd_note)" if name == "filename" else ""))
        if UNSET_RE.match(value):
            die("--set %s=%s: give the value itself, not <...>" % (
                name, value))
        fixed[name] = value
    write_text(path, json.dumps(cfg, indent=2) + "\n")
    return path, cfg


def unset_words(cfg, path, left=None):
    """What to say of a config's fixed factors still to be given (left, by
    default every one): ([(name, <text>)], the --set that writes them, or
    the file to edit)."""
    left = unset_fixed(cfg) if left is None else left
    kind = (cfg.get("metadata") or {}).get("qd_starter")
    if kind not in EXAMPLES or (path is not None and os.path.abspath(path)
                                != os.path.abspath(EXAMPLES[kind][0])):
        # init writes its own file here: a config kept anywhere else (or
        # under another name) is edited where it is
        return left, "edit fixed_factors in %s" % path
    # a value given already is given again, or --force would write the
    # starter's placeholder back over it
    own = dict(fixed_of(EXAMPLES[kind][1]))
    unset = set(k for k, _ in left)
    kept = [(k, v) for k, v in fixed_of(cfg)
            if k not in unset and own.get(k) != v]
    return left, "qd doe init %s %s --force" % (kind, " ".join(
        ["--set %s=VALUE" % k for k, _ in left] +
        ["--set %s" % shlex.quote("%s=%s" % (k, v)) for k, v in kept]))


# ---------------------------------------------------------------------------
# Any command: `qd doe init NAME --from COMMAND --vary ...` (QD-080)
# ---------------------------------------------------------------------------

# --goal's words, and the goal doe suggest knows each by
GOALS = (("screen", "screening"), ("optimum", "response_surface"))
GOAL_WORDS = {"screen": "which settings matter",
              "optimum": "the best settings"}
# columns every point's rows carry already: qd's own, the design's and its
# point's, and a drive's.  A factor by one of these names would be lost
# among them (provost keeps the last of two keys alike).
OWN_KEYS = frozenset(set(hostmod.RESERVED) | set([
    "design", "point", "attempt", drivesmod.MODEL]))
RANGE_RE = re.compile(r"^\s*([^,]*?)\s*\.\.\s*([^,]*?)\s*$")
WHOLE_RE = re.compile(r"^[+-]?\d+$")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")    # FACTOR_RE's {name}


def _num(text):
    """float(text), or None for anything that is not a finite number."""
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _pair(flag, item, what):
    """--vary/--fix NAME=VALUE -> (name, value), refused unless both are
    there."""
    name, eq, value = item.partition("=")
    name, value = name.strip(), value.strip()
    if not eq or not name or not value:
        die("%s takes NAME=%s: not %r" % (flag, what, item))
    if not NAME_RE.match(name):
        die("%s %s: a name is a letter or _, then letters, digits, _, . "
            "or -, as {NAME} in the command" % (flag, name))
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        die("%s %s: a value is one line of text, put into the command as "
            "it is" % (flag, name))
    return name, value


def vary_factor(item):
    """A --vary NAME=LOW..HIGH or NAME=A,B,C as doe's factor: a range of
    numbers is continuous (and whole-number, dtype int, when both ends
    are), a list of choices categorical."""
    name, value = _pair("--vary", item, "LOW..HIGH or NAME=A,B,C")
    m = RANGE_RE.match(value)
    if "," not in value and m:
        lo, hi = m.group(1), m.group(2)
        a, b = _num(lo), _num(hi)
        if a is None or b is None:
            die("--vary %s=%s: a range is two numbers, LOW..HIGH (%s is "
                "not one); choices are A,B,C" % (
                    name, value, lo if a is None else hi))
        if a == b:
            die("--vary %s=%s: one level, and a factor varies between two; "
                "to hold it there, --fix %s=%s" % (name, value, name, lo))
        if a > b:
            die("--vary %s=%s: LOW..HIGH, the low end first (--vary "
                "%s=%s..%s)" % (name, value, name, hi, lo))
        whole = bool(WHOLE_RE.match(lo) and WHOLE_RE.match(hi))
        f = {"name": name, "levels": [lo, hi], "type": "continuous"}
        if whole:
            f["dtype"] = "int"
        f["description"] = (
            "Varied from %s to %s (--vary %s=%s..%s)%s." % (
                lo, hi, name, lo, hi,
                ": both ends are whole numbers, so every level doe lays "
                "out is one too (dtype int)" if whole else ""))
        return f
    if "," not in value:
        die("--vary %s=%s: one level, and a factor varies over two or more: "
            "LOW..HIGH for a number, A,B,C for choices; to hold it, --fix "
            "%s=%s" % (name, value, name, value))
    levels = [v.strip() for v in value.split(",")]
    if any(not v for v in levels):
        die("--vary %s=%s: an empty choice; choices are A,B,C" % (name, value))
    seen = set()
    for v in levels:
        if v in seen:
            die("--vary %s=%s: %s is there twice" % (name, value, v))
        seen.add(v)
    return {"name": name, "levels": levels, "type": "categorical",
            "description": "One of %s (--vary %s=%s): choices, not a range "
                           "of numbers, so doe treats it as categorical." % (
                               ", ".join(levels), name, ",".join(levels))}


def placeholders(template):
    """The {name}s of a command, in the order it first names them, less
    {drive}: each drive's own file (QD-073), never a factor."""
    out = []
    for n in FACTOR_RE.findall(template):
        if n not in out and n != drivesmod.PLACEHOLDER:
            out.append(n)
    return out


def setting_item(flag, item):
    """--vary/--fix sysctl:KEY=... (QD-081) -> (KEY, "KEY=...") for a
    setting of the host, the factor named by its key; (None, item) for a
    {name} of the command."""
    if not item.startswith(SYSCTL):
        return None, item
    rest = item[len(SYSCTL):]
    key = rest.partition("=")[0].strip()
    if not SYSCTL_RE.match(key):
        die("%s %s: sysctl:KEY=..., KEY as `sysctl -a` lists it "
            "(sysctl:net.core.rmem_max=212992..16777216)" % (flag, item))
    if not NAME_RE.match(key):
        die("%s %s: the factor is named by the key, and %s cannot be a "
            "factor's name (letters, digits, _ . -): write the config with "
            "\"qd_setting\": \"sysctl:%s\" on a factor named otherwise" % (
                flag, item, key, key))
    return key, rest


def from_factors(template, varies, fixes):
    """The factors and fixed factors --vary and --fix give a command's
    {name}s -> ([factor dicts], {name: value}, {name: its keys}, the last
    the fixed factors that are host settings).  Every {name} must be one
    or the other, and every --vary and --fix a {name} of the command, or
    nothing is written -- but for sysctl:KEY (QD-081), a setting of the
    host that the command need not name."""
    if not template.strip():
        die("--from wants the command a point runs, its settings as {name}: "
            "--from 'iperf3 -c peer01 -J -P {streams}'")
    named = placeholders(template)
    factors, fixed, given, held = [], {}, {}, {}
    for item in varies or ():
        key, item = setting_item("--vary", item)
        f = vary_factor(item)
        if f["name"] in given:
            die("--vary %s: %s is given twice (%s)" % (
                f["name"], f["name"], given[f["name"]]))
        given[f["name"]] = "--vary"
        if key:
            f["qd_setting"] = SYSCTL + key
            f["description"] = (
                "The host's sysctl %s (--vary sysctl:%s): qd doe run reads "
                "it on each host before the first point, sets it at each "
                "point, and puts it back at the end. %s" % (
                    key, item, re.sub(r" \(--vary [^)]*\)", "",
                                      f["description"])))
        factors.append(f)
    for item in fixes or ():
        key, item = setting_item("--fix", item)
        name, value = _pair("--fix", item, "VALUE")
        if name in given:
            die("--fix %s: %s is given twice (%s)" % (
                name, name, given[name]))
        given[name] = "--fix"
        fixed[name] = value
        if key:
            held[name] = {"qd_setting": SYSCTL + key}
    for name in list(given):
        if name == drivesmod.PLACEHOLDER:
            die("%s drive: {drive} is each host's drive (drives=FILE,... on "
                "its host line), never a factor; call the factor something "
                "else" % given[name])
        if name in OWN_KEYS:
            die("%s %s: every point's rows have a column %s already (qd's "
                "own), so a factor by that name would be lost among them; "
                "call it something else, in the command too" % (
                    given[name], name, name))
        host = name in held or any(f["name"] == name and "qd_setting" in f
                                   for f in factors)
        if name not in named and not host:
            die("%s %s: the command has no {%s}%s" % (
                given[name], name, name,
                (" (it names %s)" % ", ".join("{%s}" % n for n in named))
                if named else ": put {%s} where its value goes" % name))
    left = [n for n in named if n not in given]
    if left:
        die("the command names %s, which no --vary or --fix gives: --vary "
            "%s=LOW..HIGH (or A,B,C) to vary it, --fix %s=VALUE to hold it"
            % (", ".join("{%s}" % n for n in left), left[0], left[0]))
    if not factors:
        die("nothing varies: --vary NAME=LOW..HIGH (or A,B,C) for at least "
            "one {name} of the command, or sysctl:KEY=LOW..HIGH for a "
            "setting of the host")
    # the command's {name}s in its order, then the host's settings in the
    # order they were given
    order = dict((n, i) for i, n in enumerate(named))
    factors.sort(key=lambda f: order.get(f["name"], len(named)))
    return factors, dict(sorted(fixed.items())), held


def check_goal(factors, goal):
    """Refuse factors the goal's designs cannot take, before doe is asked:
    a screen's designs try two levels of everything, and a response
    surface varies numbers."""
    if goal == "screen":
        many = [f for f in factors if len(f["levels"]) > 2]
        if many:
            f = many[0]
            die("--vary %s=%s: a screen tries two levels of each setting "
                "(doe's fractional factorial or Plackett-Burman), and %s has "
                "%d: give two choices, or hold it with --fix %s=%s" % (
                    f["name"], ",".join(f["levels"]), f["name"],
                    len(f["levels"]), f["name"], f["levels"][0]))
        return
    cats = [f for f in factors if f["type"] == "categorical"]
    if cats:
        f = cats[0]
        die("--goal optimum fits a surface over numbers, and %s is a choice "
            "(%s): hold it with --fix %s=%s, or find which settings matter "
            "first with --goal screen" % (f["name"], ",".join(f["levels"]),
                                          f["name"], f["levels"][0]))
    if len(factors) < MIN_FACTORS:
        die("--goal optimum fits a surface, and %s is the only setting "
            "varied: a central composite or Box-Behnken varies %d or more "
            "(--vary another), or --goal screen tries %s's two ends" % (
                factors[0]["name"], MIN_FACTORS, factors[0]["name"]))


def suggestion(n, budget, goal, categorical=0):
    """doe suggest for n factors, `categorical` of them choices, a budget
    and a --goal word -> {operation, estimated, settings (what doe says to
    put in the config's settings), why (doe's reasons), notes, text}."""
    rc, text = run_doe(["suggest", "--factors", str(n), "--budget",
                        str(budget), "--goal", dict(GOALS)[goal]] +
                       (["--categorical", str(categorical)]
                        if categorical else []))
    m = re.search(r"operation\s*:\s*(\S+)", text)
    if rc != 0 or not m:
        die("doe suggest gave no design (exit %d):\n%s"
            % (rc, text.strip()[-1500:]))
    est = re.search(r"estimated runs\s*:\s*(\d+)", text)
    settings = {}
    for key in ("block_count", "replicate_center", "min_resolution"):
        s = re.search(r"^\s*%s\s*:\s*(\d+)\s*$" % key, text, re.M)
        if s:
            settings[key] = int(s.group(1))
    lines = [ln.strip() for ln in text.splitlines()]
    return {"operation": m.group(1),
            "estimated": int(est.group(1)) if est else None,
            "settings": settings,
            "why": [ln[2:] for ln in lines if ln.startswith("- ")],
            "notes": [ln[5:].strip() for ln in lines
                      if ln.startswith("Note:")],
            "text": text}


INDEX_RE = re.compile(r"(?:(?<=\.)|^)\d+(?=\.|$)")


def fold_columns(names):
    """The pilot's columns as they are offered (QD-080): (listed, folded,
    groups).  A column one of several alike but for a number in its name
    -- one per stream, interval or connection, as iperf3 -J gives
    hundreds -- is folded, and its group named by what its kind share
    (intervals.*); the rest, a run's totals, are listed.  fio's
    jobs.0.read.iops is listed: there is no jobs.1 beside it."""
    shapes = {}
    for c in names:
        shapes.setdefault(INDEX_RE.sub("*", c), []).append(c)
    listed = [c for c in names if len(shapes[INDEX_RE.sub("*", c)]) == 1]
    folded = [c for c in names if len(shapes[INDEX_RE.sub("*", c)]) > 1]
    groups = []
    for c in folded:
        same = shapes[INDEX_RE.sub("*", c)]
        head = os.path.commonprefix(same)
        head = head[:head.rfind(".") + 1] if "." in head else ""
        g = head + "*"
        if g not in groups:
            groups.append(g)
    return listed, folded, groups


def middle(f):
    """A factor's middle level, where the pilot runs: halfway along a range
    (a whole number when its ends are), the first of a list of choices."""
    if f["type"] == "categorical":
        return f["levels"][0]
    lo, hi = f["levels"]
    if f.get("dtype") == "int":
        a, b = int(lo), int(hi)
        return str(a + (b - a) // 2)
    return "%.6g" % ((float(lo) + float(hi)) / 2.0)


def from_config(name, template, factors, fixed, goal, budget, sug,
                responses, timeout=None, pilot=None, held_settings=None):
    """The doe config `qd doe init NAME --from` writes: the factors and
    fixed factors, doe suggest's design and why, the responses
    [(column, optimize, value at the pilot or None, how it was chosen)],
    and each choice explained, as
    `qd doe init fio` explains its own.  pilot: {host, seconds, command},
    the pilot run the responses were chosen from, or None.  held_settings:
    {name: its keys}, the fixed factors that are host settings (QD-081),
    as metadata.qd_settings."""
    words = GOAL_WORDS[goal]
    meta = {
        "name": name,
        "description": "%s of %s over %s (qd doe init --from, QD-080): %s, "
                       "doe suggest's design for %s and a budget of %d runs."
                       % ("Screen" if goal == "screen" else
                          "Response surface",
                          (template.split() or ["the command"])[0],
                          " and ".join(f["name"] for f in factors),
                          sug["operation"].replace("_", " "),
                          "%s (--goal %s: %s)" % (
                              "1 factor" if len(factors) == 1 else
                              "%d factors" % len(factors), goal, words),
                          budget),
        "qd_command": template,
        "qd_suggest": {"goal": goal, "doe_goal": dict(GOALS)[goal],
                       "budget": budget, "operation": sug["operation"],
                       "estimated_runs": sug["estimated"],
                       "why": sug["why"] + sug["notes"]},
    }
    if timeout:
        meta["qd_timeout"] = timeout
    if pilot:
        meta["qd_pilot"] = pilot
    rs, seen = [], set()
    for column, optimize, value, how in responses:
        r = {"name": response_name(column), "column": column,
             "optimize": optimize}
        if r["name"] in seen:
            die("%s and another column are both the response %s: name one "
                "of them" % (column, r["name"]))
        seen.add(r["name"])
        r["description"] = "%s, %s: provost's column %s, %s." % (
            "Maximized" if optimize == "maximize" else "Minimized", how,
            column, ("%s at the pilot's middle levels" % value)
            if value is not None else "not seen yet (--no-pilot)")
        rs.append(r)
    settings = {"operation": sug["operation"], "block_count": 1}
    settings.update(sug["settings"])
    out = {"metadata": meta, "factors": factors, "fixed_factors": fixed,
           "responses": rs, "settings": settings}
    if held_settings:
        meta["qd_settings"] = dict(held_settings)
    return out


# ---------------------------------------------------------------------------
# doe's own templates: `qd doe init NAME --from-doe TEMPLATE --from CMD`
# (QD-082)
# ---------------------------------------------------------------------------
#
# design_of_experiments ships use-case templates (`doe init --list`), each
# a config whose factors, levels and responses are sensible but whose
# points run a simulation (its settings.test_script, sim.sh).  qd takes
# the factors, levels, descriptions and responses, and the command given
# in place of the simulation.

# doe's templates about hosts, networks, storage and the software on them:
# what `qd doe init --list` shows (doe keeps no categories of its own, so
# this is qd's choice; --from-doe takes any of doe's)
SYSTEMS_TEMPLATES = (
    "tcp_congestion_control", "network_buffer_sizing", "infiniband_network",
    "interconnect_topology_routing", "vpn_tunnel_mtu",
    "http2_stream_multiplexing", "tls_handshake_optimization",
    "dns_resolver_caching", "load_balancer_algorithm",
    "numa_memory_placement", "cpu_cross_numa_bandwidth", "cache_blocking",
    "prefetch_strategy", "compiler_flags", "parallel_io_tuning",
    "mpi_collective_tuning", "gpu_kernel_optimization", "gpu_comm_overlap",
    "distributed_training", "job_scheduler_packing",
    "container_resource_limits", "database_performance_tuning",
    "database_connection_pooling", "message_queue_consumer",
    "mqtt_broker_tuning", "encryption_pipeline",
)
# a template's settings that are about doe running the simulation itself
TEMPLATE_DROPS = ("test_script", "out_directory", "processed_directory")
TEMPLATE_RE = re.compile(r"^(\S+)\s+(\S.*?)\s+(\d+)\s+(\S.*)$")


def doe_templates():
    """doe's templates as `doe init --list` lists them: [(name, design,
    factors, title)]; None where doe is not installed."""
    if not tools.find_tool("doe"):
        return None
    rc, text = run_doe(["init", "--list"])
    out = []
    for ln in text.splitlines():
        m = TEMPLATE_RE.match(ln.strip())
        if m:
            out.append((m.group(1), m.group(2).strip(), int(m.group(3)),
                        m.group(4).strip()))
    if rc != 0 or not out:
        die("doe init --list listed no templates (exit %d):\n%s"
            % (rc, text.strip()[-1500:]))
    return out


def doe_template(name):
    """(the config, its title) of doe's template NAME, as `doe init
    --template` writes it, into a directory that is gone afterwards.  A
    name doe does not have is refused, with the ones it may have meant."""
    import difflib
    got = doe_templates()
    if got is None:
        die("--from-doe reads design_of_experiments' templates, and doe is "
            "not installed here: pip install doehelper (it needs Python "
            "3.10+)")
    names = [t[0] for t in got]
    if name not in names:
        near = difflib.get_close_matches(name, names, 3, 0.6) or \
            [n for n in names if name in n][:5]
        die("doe has no template %r%s: qd doe init --list shows its systems "
            "ones, doe init --list every one" % (
                name, (" (%s?)" % ", ".join(near)) if near else ""))
    work = tempfile.mkdtemp(prefix="qd-doe-template-")
    try:
        rc, text = run_doe(["init", "--template", name, "--output-dir",
                            work])
        path = os.path.join(work, name, "config.json")
        if not os.path.isfile(path):
            die("doe init --template %s wrote no config.json (exit %d):\n%s"
                % (name, rc, text.strip()[-1500:]))
        try:
            cfg = json.loads(read_text(path))
        except ValueError as exc:
            die("doe's template %s is not a config qd can read: %s"
                % (name, exc))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("factors"), list):
        die("doe's template %s has no factors" % name)
    return cfg, dict((t[0], t[3]) for t in got)[name]


def template_factor(f):
    """One of a template's factors, as qd keeps it: its name, levels (as
    text), type, and the words that explain it."""
    out = {"name": str(f.get("name", "")),
           "levels": [str(v) for v in f.get("levels") or []],
           "type": f.get("type") or "continuous"}
    for k in ("label", "unit", "dtype", "description"):
        if f.get(k) not in (None, ""):
            out[k] = f[k]
    return out


def from_template(name, template, title, tcfg, command, varies, fixes,
                  directions):
    """The qd config `--from-doe TEMPLATE --from COMMAND` writes -> (config,
    dropped [(name, value, why)], unmatched [response names with no column
    yet]).  The template's factors, levels, descriptions, responses and
    design settings, the command in place of its simulation (test_script
    and the runner dropped).  --vary NAME=... gives a factor of the
    template other levels, or adds one (sysctl:KEY a host setting, as with
    --from); --fix NAME=VALUE holds one of its factors out of the design,
    or holds something else.  directions [(maximize|minimize, item)]: RESP=COL
    gives the template's response RESP its column, COL alone adds a
    response.  A factor the command does not use is refused; a value held
    that it does not use is left out, and said."""
    tf = [template_factor(f) for f in tcfg.get("factors") or []
          if isinstance(f, dict) and f.get("name")]
    tfix = tcfg.get("fixed_factors") or {}
    tfix = dict((str(k), str(v)) for k, v in tfix.items()) \
        if isinstance(tfix, dict) else {}
    own = set(f["name"] for f in tf)
    factors = list(tf)
    fixed = dict(tfix)
    held, given = {}, {}
    for item in varies or ():
        key, item = setting_item("--vary", item)
        f = vary_factor(item)
        if f["name"] in given:
            die("--vary %s: %s is given twice" % (f["name"], f["name"]))
        given[f["name"]] = "--vary"
        if key:
            f["qd_setting"] = SYSCTL + key
            f["description"] = "The host's sysctl %s (--vary sysctl:%s)." % (
                key, item)
        old = [x for x in factors if x["name"] == f["name"]]
        if old and not key:
            o = old[0]
            o["description"] = (o.get("description", "").rstrip(".") +
                                ". Levels from --vary %s; %s's were %s."
                                % (item, template, " / ".join(o["levels"]))
                                ).lstrip(". ")
            o["levels"], o["type"] = f["levels"], f["type"]
            o.pop("dtype", None)
            if "dtype" in f:
                o["dtype"] = f["dtype"]
        elif old:
            die("--vary sysctl:%s: %s is one of %s's factors already; name "
                "the setting's factor another way" % (item, f["name"],
                                                      template))
        else:
            factors.append(f)
    left_out = set()
    for item in fixes or ():
        key, item = setting_item("--fix", item)
        n, v = _pair("--fix", item, "VALUE")
        if n in given:
            die("--fix %s: %s is given twice (%s)" % (n, n, given[n]))
        given[n] = "--fix"
        if n in own:
            factors = [f for f in factors if f["name"] != n]
            left_out.add(n)
        fixed[n] = v
        if key:
            held[n] = {"qd_setting": SYSCTL + key}
    named = placeholders(command)
    host = set(f["name"] for f in factors if "qd_setting" in f) | set(held)
    for f in factors:
        n = f["name"]
        if n in OWN_KEYS or n == drivesmod.PLACEHOLDER:
            die("%s's factor %s has the name of a column every point has "
                "already: --fix %s=VALUE to hold it, and name it otherwise "
                "with --vary" % (template, n, n))
        if n not in named and n not in host:
            die("the command has no {%s}: %s is one of %s's factors (%s, %s). "
                "Put {%s} where its value goes, or --fix %s=VALUE to hold "
                "it out of the design" % (
                    n, n, template, (f.get("description") or "no "
                                     "description").rstrip("."),
                    " / ".join(f["levels"]), n, n))
    for n in named:
        if n not in fixed and not any(f["name"] == n for f in factors):
            die("the command names {%s}, which is none of %s's factors (%s): "
                "--vary %s=LOW..HIGH to vary it, --fix %s=VALUE to hold it"
                % (n, template, ", ".join(f["name"] for f in tf) or "none",
                   n, n))
    dropped = []
    for n in sorted(fixed):
        if n in named or n in held:
            continue
        if n in tfix or n in left_out:
            dropped.append((n, fixed.pop(n), "held, and the command does "
                            "not use it" if n in left_out else
                            "%s held it for its simulation, and the "
                            "command does not use it" % template))
        else:
            die("--fix %s: the command has no {%s}%s" % (
                n, n, (" (it names %s)" % ", ".join(
                    "{%s}" % x for x in named)) if named else ""))
    if not factors:
        die("nothing varies: every one of %s's factors is held (--fix); "
            "vary one, or --vary another" % template)
    rs = []
    for r in tcfg.get("responses") or []:
        if isinstance(r, dict) and r.get("name"):
            rs.append(dict((k, r[k]) for k in ("name", "optimize", "unit",
                                                 "description", "weight")
                           if k in r))
    by = dict((r["name"], r) for r in rs)
    for optimize, item in directions or ():
        for part in [c.strip() for c in item.split(",") if c.strip()]:
            rname, eq, col = part.partition("=")
            rname, col = rname.strip(), col.strip()
            if eq and rname in by:
                if not col:
                    die("--%s %s=: give the column %s is read from" % (
                        optimize, rname, rname))
                r = by[rname]
                r["column"] = col
                # the template's unit was its simulation's number's; the
                # column's own is whatever the command prints
                r.pop("unit", None)
                if r.get("optimize") not in (None, optimize):
                    r["description"] = (r.get("description", "").rstrip(".")
                                        + ". %sd here, where %s %sd it." % (
                                            optimize.capitalize(), template,
                                            r["optimize"])).lstrip(". ")
                r["optimize"] = optimize
                continue
            if eq:
                die("--%s %s: %s has no response %s; its responses are %s "
                    "(--%s RESPONSE=COLUMN), or --%s COLUMN adds one" % (
                        optimize, part, template, rname,
                        ", ".join(by) or "none", optimize, optimize))
            r = {"name": response_name(part), "column": part,
                 "optimize": optimize}
            if r["name"] in by:
                die("--%s %s: %s has a response %s already: --%s %s=%s "
                    "gives it this column" % (optimize, part, template,
                                              r["name"], optimize,
                                              r["name"], part))
            by[r["name"]] = r
            rs.append(r)
    unmatched = [r["name"] for r in rs if not r.get("column")]
    meta = tcfg.get("metadata") if isinstance(tcfg.get("metadata"),
                                              dict) else {}
    settings = dict((k, v) for k, v in (tcfg.get("settings") or {}).items()
                    if k not in TEMPLATE_DROPS)
    settings.setdefault("block_count", 1)
    out = {
        "metadata": {
            "name": name,
            "description": "%s (doe's template %s, \"%s\", with a real "
                           "command in place of its simulation: qd doe init "
                           "--from-doe, QD-082)." % (
                               (meta.get("description") or title).rstrip("."),
                               template, title),
            "qd_command": command,
            "qd_template": template,
        },
        "factors": factors,
        "fixed_factors": dict(sorted(fixed.items())),
        "responses": rs,
        "settings": settings,
    }
    if held:
        out["metadata"]["qd_settings"] = held
    return out, dropped, unmatched


# ---------------------------------------------------------------------------
# The host's own settings as factors (QD-081)
# ---------------------------------------------------------------------------
#
# A factor can be a setting of the host itself rather than of the command:
# "qd_setting": "sysctl:KEY", or "qd_get": CMD (prints the value) with
# "qd_set": CMD ({value} where the value goes).  A fixed factor can be one
# too, named in metadata.qd_settings.  qd doe run reads each on every host
# before the first point and keeps it in SETTINGS (filed before anything is
# set), sets the point's values and reads them back before measuring, and
# puts every one back at the end, on Ctrl-C, on --max-fail's stop, and on a
# host as soon as a point fails there.  qd doe restore puts back what was
# kept, for a run that stopped where qd could not.

SETTINGS = "qd.doe_settings"
# held is the value kept (the one put back), found what the host had when
# it was put back: as the host printed them, tabs and newlines as spaces
SETTING_COLUMNS = ("design", "at", "host", "addr", "attrs", "factor", "spec",
                   "event", "held", "found", "detail")
KEPT, RESTORED, FAILED = "kept", "restored", "failed"
SETTING_KEYS = ("qd_setting", "qd_get", "qd_set")
SYSCTL = "sysctl:"
SYSCTL_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
ACTUAL = ".actual"          # a setting's column: what the host read back
QDSET_RE = re.compile(r"^QDSET\|(\d+)\|([a-z-]+)\|(.*)$")


class Setting(object):
    """A setting of the host a design varies or holds: its factor's name,
    and how it is read and set -- kind "sysctl" (key), or "command" (get,
    put: the commands, {value} in put)."""

    def __init__(self, name, kind, key="", get="", put=""):
        self.name, self.kind = name, kind
        self.key, self.get, self.put = key, get, put

    def spec(self):
        """How it is read and set, as the store keeps it (JSON text)."""
        return json.dumps({"sysctl": self.key} if self.kind == "sysctl"
                          else {"get": self.get, "set": self.put},
                          sort_keys=True)

    def identity(self):
        return (self.kind, self.key or self.get)

    def shown(self):
        return (SYSCTL + self.key) if self.kind == "sysctl" else \
            "qd_get %r, qd_set %r" % (self.get, self.put)

    def get_command(self):
        if self.kind == "sysctl":
            return "sysctl -n %s" % shlex.quote(self.key)
        return self.get

    def set_command(self, value):
        """The command that sets it to value: what the allow-list and the
        danger guard see, and what the host runs."""
        if self.kind == "sysctl":
            return "sysctl -w %s" % shlex.quote("%s=%s" % (self.key, value))
        return self.put.replace("{value}", shlex.quote(value))

    def config(self):
        """The keys a factor (or metadata.qd_settings) names it by."""
        if self.kind == "sysctl":
            return {"qd_setting": SYSCTL + self.key}
        return {"qd_get": self.get, "qd_set": self.put}


def sysctl_setting(name, text, where):
    key = text[len(SYSCTL):].strip() if isinstance(text, str) and \
        text.startswith(SYSCTL) else None
    if not key:
        die("%s %s: qd_setting is sysctl:KEY (sysctl:net.core.rmem_max); "
            "for any other setting, qd_get and qd_set name the commands that "
            "read and set it" % (where, name))
    if not SYSCTL_RE.match(key):
        die("%s %s: %r is not a sysctl key (letters, digits, _ . / -, as "
            "`sysctl -a` lists them)" % (where, name, key))
    return Setting(name, "sysctl", key=key)


def setting_of(f, where="factor"):
    """The Setting a factor dict names (qd_setting, or qd_get with
    qd_set), or None for a factor of the command."""
    if not isinstance(f, dict) or not any(k in f for k in SETTING_KEYS):
        return None
    name = f.get("name")
    if "qd_setting" in f:
        if "qd_get" in f or "qd_set" in f:
            die("%s %s: qd_setting (a sysctl), or qd_get with qd_set (any "
                "setting), not both" % (where, name))
        return sysctl_setting(name, f["qd_setting"], where)
    get, put = f.get("qd_get"), f.get("qd_set")
    if not (isinstance(get, str) and get.strip() and isinstance(put, str)
            and put.strip()):
        die("%s %s: a setting read and set by commands needs both: qd_get "
            "(prints its value) and qd_set (sets it, {value} where the value "
            "goes)" % (where, name))
    if "{value}" not in put:
        die("%s %s: qd_set %r has no {value}: put {value} where the value "
            "goes (qd_set \"cpupower frequency-set -g {value}\")" % (
                where, name, put))
    return Setting(name, "command", get=get.strip(), put=put.strip())


def settings_of(cfg):
    """A config's host settings: (varied [Setting], held [(Setting,
    value)]) -- the factors that name one, and the fixed factors
    metadata.qd_settings names.  Refused: one setting named twice, or a
    held one that is not a fixed factor."""
    varied = [s for s in (setting_of(f) for f in cfg.get("factors") or [])
              if s is not None]
    meta = cfg.get("metadata") or {}
    specs = meta.get("qd_settings") if isinstance(meta, dict) else None
    held = []
    if specs:
        if not isinstance(specs, dict):
            die("metadata.qd_settings names the fixed factors that are host "
                "settings: {\"NAME\": {\"qd_setting\": \"sysctl:KEY\"}}")
        fixed = dict(fixed_of(cfg))
        for name in sorted(specs):
            if name not in fixed:
                die("metadata.qd_settings names %s, which is not a fixed "
                    "factor: a setting held still is a fixed factor "
                    "(fixed_factors), at the value to hold it at" % name)
            s = setting_of(dict(specs[name], name=name)
                           if isinstance(specs[name], dict) else {},
                           "metadata.qd_settings")
            if s is None:
                die("metadata.qd_settings %s: {\"qd_setting\": \"sysctl:KEY\"}"
                    ", or qd_get with qd_set" % name)
            held.append((s, fixed[name]))
    # {name} of a fixed factor in a get or set command is its value, so
    # the store keeps the command the host ran (QD-082)
    fixed = fixed_of(cfg)
    for s in varied + [s for s, _ in held]:
        if s.kind == "command":
            s.get, s.put = fill_fixed(s.get, fixed), fill_fixed(s.put, fixed)
    seen = {}
    for s in varied + [s for s, _ in held]:
        if s.name in seen or s.identity() in seen:
            die("%s and %s are the same setting (%s): a design sets each "
                "once" % (seen.get(s.name) or seen[s.identity()], s.name,
                          s.shown()))
        seen[s.name] = seen[s.identity()] = s.name
    return varied, held


def setting_names(cfg):
    """The names of a config's factors that are host settings."""
    return [s.name for s in settings_of(cfg)[0]]


# The shell every settings step runs (under sh, whatever the login shell):
# qd_get_I prints setting I, qd_set_I sets it.  Each line it prints is
# QDSET|I|STATE|TEXT -- now/before/after and the value, or read-failed and
# set-failed and why -- and qd judges them; the exit status is not read.
SET_LIB = r"""qd_one() { printf '%s' "$1" | tr '\t\r\n' '   '; }
qd_norm() { qd_one "$1" | tr -s ' ' | sed 's/^ //; s/ $//'; }
qd_say() { printf 'QDSET|%s|%s|%s\n' "$1" "$2" "$(qd_one "$3")"; }
qd_read() {
  qd_v=$(qd_get_$1 2>/dev/null); qd_rc=$?
  if [ "$qd_rc" -eq 0 ]; then
    if [ -n "$(qd_norm "$qd_v")" ]; then qd_say "$1" "$2" "$qd_v"; return 0; fi
    qd_say "$1" read-failed "it printed nothing"
  else
    qd_e=$(qd_get_$1 2>&1 >/dev/null)
    qd_say "$1" read-failed "${qd_e:-exit $qd_rc}"
  fi
  return 1
}
qd_put() {
  qd_e=$(qd_set_$1 2>&1); qd_rc=$?
  [ "$qd_rc" -eq 0 ] && return 0
  qd_say "$1" set-failed "${qd_e:-exit $qd_rc}"; return 1
}
"""


def _func(name, body):
    return "%s() {\n%s\n}\n" % (name, body)


def _script(pairs, step):
    """[(Setting, value or None)] -> the shell; step(i, value) its lines
    for setting i."""
    parts = [SET_LIB]
    for i, (s, v) in enumerate(pairs):
        parts.append(_func("qd_get_%d" % i, s.get_command()))
        if v is not None:
            parts.append(_func("qd_set_%d" % i, s.set_command(v)))
    for i, (_, v) in enumerate(pairs):
        parts.append(step(i, v))
    return "sh -c %s" % shlex.quote("".join(parts) + "exit 0\n")


def read_script(settings):
    """Each setting's value now, as it is kept before the first point."""
    return _script([(s, None) for s in settings],
                   lambda i, v: "qd_read %d now\n" % i)


def set_script(pairs):
    """Each setting set to a point's value, then read back."""
    return _script(pairs, lambda i, v: "qd_put %d && qd_read %d after\n"
                   % (i, i))


def restore_script(pairs):
    """Each setting put back to the value kept, then read back; one that
    is already that value (as the shell compares it) is left alone."""
    return _script(pairs, lambda i, v: (
        'if ! qd_read %d before || [ "$(qd_norm "$qd_v")" != "$(qd_norm %s)" ]'
        '; then qd_put %d && qd_read %d after; fi\n' % (
            i, shlex.quote(v), i, i)))


def set_lines(text):
    """{I: {STATE: TEXT}}: what a settings step's QDSET lines said."""
    got = {}
    for ln in (text or "").splitlines():
        m = QDSET_RE.match(ln.rstrip("\r"))
        if m:
            got.setdefault(int(m.group(1)), {})[m.group(2)] = m.group(3)
    return got


def _number(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def same_value(a, b):
    """Whether a host's value is the one meant, as the kernel reports it:
    tabs, newlines and runs of spaces are one space (tcp_rmem reads back
    `4096<TAB>87380<TAB>6291456`), and numbers compare as numbers."""
    a, b = " ".join((a or "").split()), " ".join((b or "").split())
    if a == b:
        return True
    x, y = _number(a), _number(b)
    return x is not None and y is not None and x == y


def norm_value(text):
    return " ".join((text or "").split())


def setting_row(design, host, s, event, held, found=None, detail=""):
    """A qd.doe_settings row: setting s of host, kept (event KEPT, held
    the value read), put back (RESTORED, found what it had), or not
    (FAILED); detail says what put it back (a failed point, the run's end,
    qd doe restore), and for FAILED why it was not."""
    return [design, storemod.now_iso(), host.name, host.token(plain=True),
            storemod.join_attrs(host.attrs), s.name,
            storemod.escape(s.spec()), event, held, found or "", detail]


def file_settings(st, prov, rows):
    """File qd.doe_settings rows in one provost call.  -> the problems
    (a list; empty when filed)."""
    b = filing.Batch()
    b.add_own(SETTINGS, filing.own_tsv(SETTING_COLUMNS, rows, spaces=True))
    try:
        return filing.notes_of(prov, b, "kept settings")
    finally:
        b.cleanup()


def keepable(value):
    """Why a value read cannot be kept exactly, or None: provost's reader
    takes a double quote for its own (a cell "q" comes back q), so a value
    with one is refused rather than put back changed."""
    if '"' in value:
        return "its value, %s, has a double quote in it, which the store " \
            "cannot keep exactly" % value
    return None


def spec_text(raw):
    """A qd.doe_settings row's spec as Setting.spec() writes it.  It is
    filed escaped (setting_row): provost's TSV reader dropped double quotes
    until 2.2.0, and PyPI's 2.1.0 still does, which left the JSON
    unreadable and a design's settings with no way back (QD-087).  A row
    filed before that is plain JSON, and reads as it is; an escaped one is
    not JSON (\\x22 outside a string), so it is unescaped first.  Either
    way the same setting gives the same text, so old and new rows of it
    still match.  Neither -> the text as found, which setting_from_row
    calls damaged."""
    for text in (raw, storemod.unescape(raw)):
        try:
            spec = json.loads(text or "")
        except ValueError:
            continue
        if isinstance(spec, dict):
            return json.dumps(spec, sort_keys=True)
    return raw or ""


def setting_rows(st, design=None):
    """qd.doe_settings rows (a design's, or every one), oldest first, each
    spec as Setting.spec() gives it (spec_text)."""
    rows = []
    for r in st._read_own(SETTINGS):
        if design is None or r.get("design") == design:
            r = dict(r)
            r["spec"] = spec_text(r.get("spec"))
            rows.append(r)
    return rows


def setting_from_row(r):
    """The Setting a qd.doe_settings row kept."""
    try:
        spec = json.loads(r.get("spec") or "")
    except ValueError:
        spec = None
    if isinstance(spec, dict) and spec.get("sysctl"):
        return Setting(r.get("factor", ""), "sysctl", key=spec["sysctl"])
    if isinstance(spec, dict) and spec.get("get") and spec.get("set"):
        return Setting(r.get("factor", ""), "command", get=spec["get"],
                       put=spec["set"])
    die("the store's record of %s's setting %s on %s is damaged (spec %r)"
        % (r.get("design"), r.get("factor"), r.get("host"),
           r.get("spec")))


def row_host(r):
    """The host a qd.doe_settings row was kept on, reached as it was."""
    return hostmod.parse_host_token(r.get("addr") or r.get("host"),
                                    storemod.split_attrs(r.get("attrs")))


def outstanding(st, design=None):
    """{(design, host, spec): latest row} for each setting a design changed
    on a host and has not put back: its latest row kept (it is running,
    or stopped where qd could not put it back) or failed."""
    latest = {}
    for r in setting_rows(st):
        latest[(r.get("design"), r.get("host"), r.get("spec"))] = r
    return dict((k, r) for k, r in latest.items()
                if r.get("event") != RESTORED and
                (design is None or k[0] == design))


# ---------------------------------------------------------------------------
# doe's report kept, and the figures qd web draws (QD-068)
# ---------------------------------------------------------------------------

REPORT_MARK = ".qd-doe-report"


def report_root():
    """Where qd keeps doe's reports when no directory is named: its cache
    (never the store, which provost commits whole), what qd web serves at
    /doe/."""
    return os.path.join(storemod.cache_root(), "doe")


def safe_part(text):
    return re.sub(r"[^A-Za-z0-9_.@-]+", "_", text).strip("._") or "_"


def store_key(st):
    return hashlib.sha1(st.root.encode("utf-8")).hexdigest()[:12]


def report_rel(st, name, column):
    """The report's place under report_root(): the store, the design, the
    column -- so two stores' designs of one name never share one."""
    return "/".join([store_key(st), safe_part(name), safe_part(column)])


def report_path(st, name, column):
    """The cache's place for a design's report on one column."""
    return os.path.join(report_root(),
                        *report_rel(st, name, column).split("/"))


def report_key(cfg, columns=None):
    """What a report is kept under: the one response's column, or the
    columns joined when one analysis covers several (qd web links the
    one-column reports from a design's page); None when -c names none."""
    sp = specs(cfg, columns)
    if not sp:
        return None
    return ",".join(c for _, c, _ in sp)


def sel_key(key, sel):
    """What one group's report is kept under (sel, a drives.Selection):
    the key, @ the group (or the per), -by- the block -- `qd doe analyze
    --per --group --report` keeps it there, and qd web links it."""
    if sel is None:
        return key
    return key + "@" + (sel.group or sel.per) + (
        "-by-" + sel.block if sel.block else "")


def report_dir(st, name, column, where=None):
    """The directory doe's report goes in, made ready: the one asked for,
    else the cache's.  A directory qd made before is emptied first (so no
    plot from an earlier analysis is left beside a new report); one that
    holds anything else is refused, never emptied."""
    path = os.path.abspath(os.path.expanduser(where)) if where else \
        report_path(st, name, column)
    if os.path.exists(path) and not os.path.isdir(path):
        die("--report %s is a file, not a directory" % path)
    if os.path.isdir(path) and os.listdir(path):
        if not os.path.isfile(os.path.join(path, REPORT_MARK)):
            die("--report %s holds files qd did not put there: name a new "
                "or empty directory" % path)
        for f in os.listdir(path):
            p = os.path.join(path, f)
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
    try:
        if not os.path.isdir(path):
            os.makedirs(path)
        write_text(os.path.join(path, REPORT_MARK),
                   "doe's report for design %s, column %s, made by qd doe "
                   "analyze --report; qd empties this directory when it "
                   "makes the report again\n" % (name, column))
    except (IOError, OSError) as exc:
        die("cannot make the report directory %s: %s"
            % (path, getattr(exc, "strerror", None) or exc))
    return path


def keep_report(out_dir, report):
    """doe's HTML report, where qd keeps it.  doe wrote it in the config's
    processed_directory, the report directory, until a release on 2026-12-15
    put --results-dir first (doehelper 0.8.8): there it is in out_dir, a
    scratch directory qd removes, so it is moved beside the plots, which
    still go to the report directory.  Wherever doe put it, it ends in
    report."""
    src = os.path.join(out_dir, "report.html")
    dst = os.path.join(report, "report.html")
    if os.path.isfile(src) and not os.path.exists(dst):
        try:
            shutil.move(src, dst)
        except (IOError, OSError) as exc:
            die("cannot keep doe's report in %s: %s"
                % (report, getattr(exc, "strerror", None) or exc))


def report_files(path):
    """What doe left in a report directory: (the HTML report or None, its
    plots), names relative to path."""
    if not os.path.isdir(path):
        return None, []
    names_ = sorted(os.listdir(path))
    html = "report.html" if "report.html" in names_ else None
    return html, [f for f in names_ if f.lower().endswith(".png")]


def response_columns(st, name):
    """The numeric columns of the design's runs, less its factors, the
    hosts' attributes and qd's bookkeeping (compare's rule): what a
    response can be, in the order first seen."""
    from .compare import VOLATILE
    from .stats import BOOKKEEPING
    _, _, matrix = load(st, name)
    factors = set(matrix.get("factor_names") or [])
    out = []
    for _, es in sorted(point_runs(st, name).items()):
        for e in es:
            skip = factors | set(BOOKKEEPING) | set(VOLATILE) | \
                set(("status", "error"))
            if hasattr(e, "setting_columns"):
                skip |= e.setting_columns()
            for t in point_tables(e):
                for c in t.columns:
                    if c in out or c in skip:
                        continue
                    if t.kind(c) == "num":
                        out.append(c)
    return out


def level_order(levels, declared):
    """A factor's levels in the order a chart's axis wants them: by value
    when every one is a number, else as the config lists them."""
    try:
        return sorted(levels, key=float)
    except ValueError:
        pass
    known = [str(v) for v in declared or []]
    return sorted(levels, key=lambda v: (known.index(v) if v in known
                                         else len(known), levels.index(v)))


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else None


def effects(st, name, column, agg="median", sel=None):
    """The figures qd web charts for one response: each point's value (as
    `qd doe analyze` reduces it), each factor's level means (main effects),
    each pair's cell means (interactions) and a Pareto of effect sizes.
    Plain means of the points measured -- a point with no value is left
    out of every mean, never counted as zero; significance, ANOVA and the
    rest are doe's (qd doe analyze, and its report)."""
    _, cfg, matrix = load(st, name)
    pts = points(matrix)
    factors = matrix.get("factor_names") or []
    declared = dict((f.get("name"), f.get("levels"))
                    for f in cfg.get("factors") or [] if isinstance(f, dict))
    resp = dict((rid, (v, n)) for rid, v, n in
                responses(st, name, column, agg, sel))
    levels = {}
    for f in factors:
        seen = []
        for _, _, lv in pts:
            v = dict(lv)[f]
            if v not in seen:
                seen.append(v)
        levels[f] = level_order(seen, declared.get(f))
    point_rows = []
    for rid, blk, lv in pts:
        v, n = resp.get(rid, (None, 0))
        point_rows.append({"point": rid, "block": blk,
                           "levels": dict(lv), "value": v, "samples": n})
    measured = [p for p in point_rows if p["value"] is not None]

    def cell(conds):
        xs = [p["value"] for p in measured
              if all(p["levels"][f] == v for f, v in conds)]
        return {"mean": _mean(xs), "n": len(xs)}

    main = []
    for f in factors:
        cells = [dict(cell([(f, v)]), level=v) for v in levels[f]]
        means = [c["mean"] for c in cells if c["mean"] is not None]
        first = cells[0]["mean"] if cells else None
        last = cells[-1]["mean"] if cells else None
        main.append({
            "factor": f, "levels": cells,
            # the last level's mean less the first's (high less low)
            "effect": last - first if first is not None and
            last is not None and len(cells) > 1 else None,
            # the spread of the level means: what the Pareto ranks
            "size": max(means) - min(means) if len(means) > 1 else None})
    inter = []
    for i, a in enumerate(factors):
        for b in factors[i + 1:]:
            grid = [[cell([(a, va), (b, vb)]) for va in levels[a]]
                    for vb in levels[b]]
            eff = None
            if len(levels[a]) == 2 and len(levels[b]) == 2 and \
                    all(c["mean"] is not None for r in grid for c in r):
                # two-level factors: half the difference between a's
                # effect at b's high level and at b's low one
                eff = ((grid[1][1]["mean"] - grid[1][0]["mean"]) -
                       (grid[0][1]["mean"] - grid[0][0]["mean"])) / 2.0
            inter.append({"a": a, "b": b, "a_levels": levels[a],
                          "b_levels": levels[b], "cells": grid,
                          "effect": eff,
                          "size": abs(eff) if eff is not None else None})
    pareto = [{"term": m["factor"], "kind": "main", "effect": m["effect"],
               "size": m["size"]} for m in main if m["size"] is not None]
    pareto += [{"term": "%s x %s" % (x["a"], x["b"]), "kind": "interaction",
                "effect": x["effect"], "size": x["size"]}
               for x in inter if x["size"] is not None]
    pareto.sort(key=lambda r: -r["size"])
    return {"design": name, "column": column, "agg": agg,
            "factors": factors, "levels": levels,
            "points": point_rows, "measured": len(measured),
            "total": len(point_rows), "main": main,
            "interactions": inter, "pareto": pareto}


# ---------------------------------------------------------------------------
# The response surface: `qd doe surface NAME -c RESPONSE` (QD-071)
# ---------------------------------------------------------------------------
#
# doe fits the surface and finds its optima: `doe analyze` the quadratic
# model's adequacy and its stationary point (what kind, where, the response
# there; its --csv tables), `doe optimize` the model's coefficients and the
# best point inside the design region (L-BFGS-B).  qd reads those back and
# says what they mean for the study, and for qd web evaluates doe's own
# fitted polynomial, in doe's coding, on a grid of each pair of factors.

EDGE = 0.98      # a coded setting this near -1 or +1 is on the region's edge
GRID = 25        # points along each axis of qd web's contours
WANTED = {"maximize": "maximum", "minimize": "minimum"}


def _num(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def metrics(rows):
    """doe's metric,value table as {metric: value text}."""
    return dict((r[0], r[1]) for r in rows or [] if len(r) >= 2)


def lack_of_fit(text, rname):
    """doe's Lack of Fit row of the response's ANOVA (df, F, p), or None:
    doe prints one when the design repeats points (pure error)."""
    sec = text.split("=== ANOVA Table: %s ===" % rname, 1)
    if len(sec) < 2:
        return None
    body = sec[1].split("\n=== ", 1)[0]
    m = re.search(r"^Lack of Fit\s+(\d+)\s+\S+\s+\S+(?:[ \t]+(\S+))?"
                  r"(?:[ \t]+(\S+))?[ \t]*$", body, re.M)
    if not m:
        return None
    return {"df": int(m.group(1)), "f": _num(m.group(2)),
            "p": _num(m.group(3))}


def optimize_text(text, rname):
    """What doe optimize printed for one response: its models
    {"linear"/"quadratic": {"r_squared", "adj_r_squared", "terms"
    [(term, coefficient)]}}, and its surface optimum (the model it used,
    {factor: setting}, the predicted response) -- None where doe printed
    none."""
    sec = text.split("=== Optimization: %s ===" % rname, 1)
    out = {"models": {}, "optimum": None}
    if len(sec) < 2:
        return out
    body = sec[1].split("\n=== ", 1)[0]
    cur = None
    for ln in body.splitlines():
        m = re.match(r"\s*RSM Model \((\w+), R\S* = (\S+), Adj R\S* = "
                     r"([^)\s]+)\):", ln)
        if m:
            cur = out["models"][m.group(1)] = {
                "r_squared": _num(m.group(2)),
                "adj_r_squared": _num(m.group(3)), "terms": []}
            continue
        if cur is None:
            continue
        m = re.match(r"\s{4}(\S+)\s+([-+]?\S+)\s*$", ln)
        if m and _num(m.group(2)) is not None:
            cur["terms"].append((m.group(1), float(m.group(2))))
        elif ln.strip() and ln.strip() != "Coefficients:":
            cur = None
        elif not ln.strip() and cur["terms"]:
            cur = None
    m = re.search(r"Surface optimum \(via [^,]+, (\w+) model\):\n"
                  r"((?:[ \t]+.*\n?)+)", body)
    if m:
        sets, pv = {}, None
        for ln in m.group(2).splitlines():
            ln = ln.strip()
            if ln.startswith("Predicted value:"):
                pv = _num(ln.split(":", 1)[1])
            elif " = " in ln:
                k, v = ln.split(" = ", 1)
                sets[k.strip()] = v.strip()
        out["optimum"] = {"model": m.group(1), "settings": sets,
                          "predicted": pv}
    return out


def coding(cfg, factors):
    """{factor: (centre, half range, levels)} in doe's coding: a numeric
    factor's -1..+1 over its levels' lowest to highest; a categorical one's
    two levels, sorted, as -1 and +1 (rsm._encode_factor_value)."""
    decl = dict((f.get("name"), f) for f in cfg.get("factors") or []
                if isinstance(f, dict))
    out = {}
    for f in factors:
        d = decl.get(f) or {}
        lv = [str(x) for x in d.get("levels") or []]
        nums = [_num(x) for x in lv]
        if lv and d.get("type") != "categorical" and \
                all(v is not None for v in nums):
            lo, hi = min(nums), max(nums)
            out[f] = ((lo + hi) / 2.0, (hi - lo) / 2.0, None)
        else:
            out[f] = (0.0, 1.0, sorted(lv))
    return out


def to_coded(code, f, value):
    centre, half, cats = code[f]
    if cats is not None:
        return -1.0 if cats and str(value) == cats[0] else 1.0
    v = _num(value)
    if v is None:
        return None
    return (v - centre) / half if half else 0.0


def to_natural(code, f, c):
    centre, half, cats = code[f]
    return centre + c * half if cats is None else c


def predict(terms, factors, x):
    """doe's fitted polynomial (its own terms: intercept, A, A*B, A^2) at
    coded settings x {factor: value} -- rsm.optimize_surface's sum."""
    v = 0.0
    for term, b in terms:
        if term == "intercept":
            v += b
        elif term.endswith("^2"):
            v += b * x.get(term[:-2], 0.0) ** 2
        elif "*" in term:
            p, q = term.split("*", 1)
            v += b * x.get(p, 0.0) * x.get(q, 0.0)
        else:
            v += b * x.get(term, 0.0)
    return v


def nice_levels(lo, hi, n=6):
    """About n round contour levels strictly inside lo..hi."""
    import math
    if hi <= lo:
        return []
    raw = (hi - lo) / float(n)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    v = math.floor(lo / step) * step + step
    out = []
    while v < hi - step * 1e-9:
        if v > lo + step * 1e-9:
            out.append(round(v, 12))
        v += step
    return out


def contour_segments(xs, ys, z, level):
    """Marching squares: the line segments of z == level over the grid
    (z[j][i] at xs[i], ys[j]), as [x1, y1, x2, y2]."""
    segs = []

    def cut(p, q, zp, zq):
        t = (level - zp) / (zq - zp) if zq != zp else 0.5
        return (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))

    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            c = [((xs[i], ys[j]), z[j][i]), ((xs[i + 1], ys[j]), z[j][i + 1]),
                 ((xs[i + 1], ys[j + 1]), z[j + 1][i + 1]),
                 ((xs[i], ys[j + 1]), z[j + 1][i])]
            pts = []
            for k in range(4):
                (p, zp), (q, zq) = c[k], c[(k + 1) % 4]
                if (zp < level) != (zq < level):
                    pts.append(cut(p, q, zp, zq))
            if len(pts) == 2:
                segs.append([pts[0][0], pts[0][1], pts[1][0], pts[1][1]])
            elif len(pts) == 4:
                segs.append([pts[0][0], pts[0][1], pts[1][0], pts[1][1]])
                segs.append([pts[2][0], pts[2][1], pts[3][0], pts[3][1]])
    return segs


def surface_spec(cfg, column=None):
    """(response name, column, optimize) the surface is fitted to: the one
    asked for, else the response a follow-up was made for
    (metadata.qd_follows), else the config's only one."""
    sp = specs(cfg, [column] if column else None)
    if not column:
        meta = cfg.get("metadata") or {}
        fol = meta.get("qd_follows") if isinstance(meta, dict) else None
        if isinstance(fol, dict) and fol.get("response"):
            sp = [s for s in sp if s[0] == fol["response"]] or sp
    if not sp:
        die("a surface of what? -c COLUMN: the response, as qd show names "
            "it (or a config whose responses name their column)")
    if len(sp) > 1:
        die("a surface of which response? -c one of: %s"
            % ", ".join(s[0] for s in sp))
    return sp[0]


def surface(st, name, column=None, agg="median", report=None, grid=True,
            sel=None):
    """doe's response surface for one response of a design, and what it
    means: the fitted model and its fit, the stationary point and its kind,
    the best point inside the design region and whether it is on the
    region's edge (another round is needed) or inside it; with grid, each
    pair of numeric factors' contours of doe's model, the other factors
    held at doe's optimum.  Every statistic is doe's."""
    row, cfg, matrix = load(st, name)
    rname, col, optimize = surface_spec(cfg, column)
    detail = {}
    text, allr, _, matrix = analyze(st, name, [col], agg, True,
                                    report=report, detail=detail, sel=sel)
    resp = allr[0][3]
    factors = list(matrix.get("factor_names") or [])
    code = coding(cfg, factors)
    numeric_f = [f for f in factors if code[f][2] is None]
    tables = detail.get("csv", {}).get(rname, {})
    ad = metrics(tables.get("model_adequacy"))
    spt = metrics(tables.get("stationary_point"))
    cv = dict((r[0], r[3]) for r in tables.get("cross_validation") or []
              if len(r) > 3)
    opt = optimize_text(detail.get("optimize", ""), rname)
    out = {"design": name, "response": rname, "column": col,
           "optimize": optimize, "agg": agg,
           "group": sel.meta() if sel is not None else None,
           "operation": (cfg.get("settings") or {}).get("operation") or
           matrix.get("operation"),
           "measured": sum(1 for _, v, _ in resp if v is not None),
           "total": len(resp), "factors": factors, "numeric": numeric_f,
           "levels": dict((f, [to_natural(code, f, -1.0),
                               to_natural(code, f, 1.0)])
                          for f in numeric_f)}
    out["fit"] = {
        "model": ad.get("model_type") or None,
        "observations": _num(ad.get("n_observations")),
        "parameters": _num(ad.get("n_parameters")),
        "r_squared": _num(ad.get("r_squared")),
        "adj_r_squared": _num(ad.get("adj_r_squared")),
        "predicted_r_squared": _num(ad.get("predicted_r_squared")),
        "rmse_cv": _num(cv.get("rmse_cv")),
        "lack_of_fit": lack_of_fit(detail.get("analyze", ""), rname)}
    sp = None
    if spt.get("nature"):
        sp = {"kind": spt["nature"],
              "predicted": _num(spt.get("predicted_value")),
              "inside": spt.get("inside_design_region") == "True",
              "coded": dict((f, _num(spt.get("coded[%s]" % f)))
                            for f in factors),
              "settings": dict((f, spt.get("natural[%s]" % f, ""))
                               for f in factors),
              "eigenvalues": [_num(v) for v in
                              (spt.get("eigenvalues") or "").split(";")
                              if _num(v) is not None]}
    out["stationary"] = sp
    model = None
    best = opt["optimum"]
    if best and best["model"] in opt["models"]:
        model = best["model"]
    elif opt["models"]:
        model = "quadratic" if "quadratic" in opt["models"] else \
            sorted(opt["models"])[0]
    terms = opt["models"][model]["terms"] if model else []
    out["model"] = {"kind": model, "terms": [[t, b] for t, b in terms],
                    "coding": dict((f, {"centre": code[f][0],
                                        "half_range": code[f][1]})
                                   for f in numeric_f)}
    if best:
        coded = dict((f, to_coded(code, f, best["settings"].get(f)))
                     for f in factors if f in best["settings"])
        edges = [[f, "high" if c > 0 else "low"] for f, c in
                 sorted(coded.items(), key=lambda kv: factors.index(kv[0]))
                 if c is not None and code[f][2] is None and abs(c) >= EDGE]
        out["optimum"] = {"settings": best["settings"], "coded": coded,
                          "predicted": best["predicted"], "edge": edges}
    else:
        out["optimum"] = None
    out["verdict"] = verdict(out)
    if report:
        out["report"] = report
    if grid and terms and len(numeric_f) >= 2:
        out["pairs"] = surface_grids(out, code, terms, matrix, resp)
    else:
        out["pairs"] = []
    return out


def verdict(s):
    """{"where": "inside" | "edge" | "none", "text": the words}: where the
    optimum is, and what to do next."""
    want = WANTED.get(s["optimize"], "maximum")
    sp, best = s["stationary"], s["optimum"]
    if s["fit"]["model"] != "quadratic" or sp is None:
        return {"where": "none", "text": (
            "doe fitted no quadratic surface here (%d points measured), so "
            "there is no stationary point: a central composite or "
            "Box-Behnken follow-up has the points a surface needs (qd doe "
            "next %s)" % (s["measured"], s["design"]))}
    if sp["kind"] == want and sp["inside"]:
        return {"where": "inside", "text": (
            "the %s is inside the design region: confirm it with a run at "
            "these settings" % want)}
    if best and best["edge"]:
        return {"where": "edge", "text": (
            "the best point inside the design region is on its edge (%s): "
            "the %s lies beyond it, so another round is needed, moved that "
            "way" % (", ".join("%s at its %s level" % (f, e)
                               for f, e in best["edge"]), want))}
    why = "outside the design region" if not sp["inside"] else \
        "a %s, not a %s" % (sp["kind"].replace("_", " "), want)
    return {"where": "edge" if not sp["inside"] else "none", "text": (
        "the stationary point is %s, and the best point inside the region "
        "is not on its edge: there is no clear %s here, and another round, "
        "nearer doe's optimum, is needed" % (why, want))}


def surface_grids(s, code, terms, matrix, resp):
    """Each pair of numeric factors: doe's model on a GRID x GRID grid of
    the pair (natural units), the other factors held at doe's optimum (or
    the centre), with round contour levels, their lines, the band each
    cell falls in, and where the design's points and the optimum are."""
    import itertools
    numeric_f = s["numeric"]
    held = dict((f, 0.0) for f in s["factors"])
    if s["optimum"]:
        for f, c in s["optimum"]["coded"].items():
            if c is not None:
                held[f] = c
    settings = s["optimum"]["settings"] if s["optimum"] else {}
    vals = dict((rid, v) for rid, v, _ in resp)
    pts = points(matrix)
    span = {}
    for f in numeric_f:
        cs = [to_coded(code, f, dict(lv)[f]) for _, _, lv in pts]
        cs = [c for c in cs if c is not None]
        span[f] = (min([-1.0] + cs), max([1.0] + cs))
    out = []
    for a, b in itertools.combinations(numeric_f, 2):
        ca = [span[a][0] + (span[a][1] - span[a][0]) * i / (GRID - 1.0)
              for i in range(GRID)]
        cb = [span[b][0] + (span[b][1] - span[b][0]) * j / (GRID - 1.0)
              for j in range(GRID)]
        z = []
        for yb in cb:
            rowz = []
            for xa in ca:
                x = dict(held)
                x[a], x[b] = xa, yb
                rowz.append(predict(terms, s["factors"], x))
            z.append(rowz)
        xs = [to_natural(code, a, c) for c in ca]
        ys = [to_natural(code, b, c) for c in cb]
        flat = [v for r in z for v in r]
        levels = nice_levels(min(flat), max(flat))
        lines = [{"level": lv, "segments": contour_segments(xs, ys, z, lv)}
                 for lv in levels]
        bands = [[sum(1 for lv in levels if v >= lv) for v in r] for r in z]
        here = {}
        for rid, _, lv in pts:
            d = dict(lv)
            k = (d[a], d[b])
            p = here.setdefault(k, {"a": _num(d[a]), "b": _num(d[b]),
                                    "points": [], "values": []})
            p["points"].append(rid)
            p["values"].append(vals.get(rid))
        mark = {}
        for key, src in (("stationary", s["stationary"]),
                         ("optimum", s["optimum"])):
            c = (src or {}).get("coded") or {}
            if c.get(a) is not None and c.get(b) is not None:
                mark[key] = {"a": to_natural(code, a, c[a]),
                             "b": to_natural(code, b, c[b]),
                             "inside": span[a][0] <= c[a] <= span[a][1] and
                             span[b][0] <= c[b] <= span[b][1]}
        out.append({"a": a, "b": b, "x": xs, "y": ys, "z": z,
                    "min": min(flat), "max": max(flat),
                    "levels": levels, "lines": lines, "bands": bands,
                    "held": [[f, settings.get(f) or
                              "%.6g" % to_natural(code, f, held[f])]
                             for f in s["factors"] if f not in (a, b)],
                    "design": sorted(here.values(),
                                     key=lambda p: (p["a"], p["b"])),
                    "marks": mark})
    return out


# ---------------------------------------------------------------------------
# Further rounds: doe's steepest path and next batch (QD-072)
# ---------------------------------------------------------------------------
#
# `qd doe optimize` (quarterdeck/optimize.py) decides the rounds and runs
# them; doe decides the points.  These hand one design's responses to doe
# the way analyze() does and read back the points doe proposes: the steps
# of `doe optimize --steepest` (its linear model's path, half a coded unit
# a step for the factor that moves most) and the runs `doe next-batch`
# appends to the design.

def one_response(st, name, column, agg, work, sel=None):
    """The design's points and one response, as doe reads them, in work:
    (config path, results directory, the response [(run_id, value or
    None, n)], (name, column, optimize), the run ids doe was given).  A
    point not measured is no run_<id>.json at all: blank, never 0."""
    _, cfg, matrix = load(st, name)
    rname, col, optimize = surface_spec(cfg, column)
    resp = responses(st, name, col, agg, sel)
    out_dir = os.path.join(work, "results")
    os.makedirs(out_dir)
    mx, per = doe_results(st, name, matrix, [(rname, col, optimize, resp)],
                          agg, sel)
    write_text(os.path.join(out_dir, "design_matrix.json"),
               json.dumps(mx, indent=2))
    for rid, vals in sorted(per.items()):
        write_text(os.path.join(out_dir, "run_%d.json" % rid),
                   json.dumps(vals))
    cfg = json.loads(json.dumps(cfg))
    cfg["responses"] = [{"name": rname, "optimize": optimize}]
    settings = cfg.setdefault("settings", {})
    settings["out_directory"] = out_dir
    settings.setdefault("test_script", "true")
    conf = os.path.join(work, "config.json")
    write_text(conf, json.dumps(cfg, indent=2))
    return conf, out_dir, resp, (rname, col, optimize), \
        set(int(r["run_id"]) for r in mx.get("runs") or [])


def steepest_table(text, rname, factors):
    """doe optimize --steepest's table for one response: [(step,
    {factor: setting}, predicted or None)], step 0 the design's centre;
    [] when doe printed none (no gradient: every main effect 0)."""
    m = re.search(r"=== Steepest (?:Ascent|Descent): %s ===\n" %
                  re.escape(rname), text)
    if not m:
        return []
    out = []
    for ln in text[m.end():].splitlines():
        if not ln.strip():
            if out:
                break
            continue
        if ln.startswith("==="):
            break
        cells = ln.split()
        if not cells[0].isdigit() or len(cells) != len(factors) + 2:
            continue
        out.append((int(cells[0]), dict(zip(factors, cells[1:-1])),
                    _num(cells[-1])))
    return out


def steepest(st, name, column=None, agg="median", sel=None):
    """doe's steepest ascent (or, for a response to minimise, descent) from
    a design's points: [(step, {factor: setting}, predicted)], and doe's
    text.  The path is doe's linear model's, so its predictions past the
    region are a straight line's: qd measures each step to see."""
    work = tempfile.mkdtemp(prefix="qd-doe-")
    try:
        conf, out_dir, _, (rname, _, _), _ = one_response(
            st, name, column, agg, work, sel)
        rc, text = run_doe(["optimize", "--config", conf, "--results-dir",
                            out_dir, "--partial", "--steepest"], cwd=work)
        if rc != 0:
            die("doe optimize --steepest failed (exit %d):\n%s"
                % (rc, text[-2000:]))
        _, _, matrix = load(st, name)
        return steepest_table(text, rname,
                              matrix.get("factor_names") or []), clean(text)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def next_batch(st, name, column=None, agg="median", strategy="refine",
               size=4, seed=None, sel=None):
    """doe next-batch on a design's points: the runs doe appends to its
    matrix, [{factor: setting}] in doe's order, and doe's text.  qd files
    them as more points of the same design, so a point measured already
    is not run again."""
    work = tempfile.mkdtemp(prefix="qd-doe-")
    try:
        # the runs doe was given (under --block, one a point and unit):
        # every other run of the matrix it writes back is new
        conf, out_dir, _, _, known = one_response(st, name, column, agg,
                                                  work, sel)
        args = ["next-batch", "--config", conf, "--results-dir", out_dir,
                "--strategy", strategy, "--batch-size", str(size),
                "--output", os.path.join(work, "next.sh"), "--partial"]
        if seed is not None:
            args += ["--seed", str(seed)]
        rc, text = run_doe(args, cwd=work)
        path = os.path.join(out_dir, "design_matrix.json")
        if rc != 0 or not os.path.isfile(path):
            die("doe next-batch failed (exit %d):\n%s"
                % (rc, text.strip()[-2000:]))
        grown = json.loads(read_text(path))
        new = [dict((k, str(v)) for k, v in
                    (r.get("factor_values") or {}).items())
               for r in grown.get("runs") or []
               if int(r["run_id"]) not in known]
        return new, clean(text)
    finally:
        shutil.rmtree(work, ignore_errors=True)
