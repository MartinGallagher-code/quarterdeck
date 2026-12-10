# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""qd doe new: a designed experiment by answering questions (QD-083).

`qd doe init NAME --from COMMAND --vary ...` (QD-080) writes a designed
experiment for any command from one line, but someone has to learn its
flags first.  `qd doe new` asks for them instead, one question at a time,
as `qd setup` does:

  1. what to measure: a starting experiment (qd doe init --list), a saved
     probe (qd probe save), or a command with {name} where each setting
     goes;
  2. what to vary: each {name}'s range (or the value to hold it at), each
     with a suggested default, and any of the host's sysctls;
  3. what to learn: which settings matter (a screen), or the best settings
     (a response surface);
  4. where: the hosts as `qd run` finds them, or this machine;
  5. the pilot: the command once, then which of its numbers should get
     better, and which way (doe init --from's own pilot and question);
  6. the result: the config written, its plan, its run count and time, and
     the commands to run it and analyse it.

The answers become the very argument list `qd doe init NAME --from` takes,
and that command writes the config: there is one way a config is built,
so the two cannot drift.  The line is printed at the end, to type next
time.  A starting experiment goes to `qd doe init KIND --set ...` the same
way.

Every question checks that stdin is a terminal first.  Off one, nothing is
asked, run or written: it prints the equivalent `qd doe init` line (from
--from, --vary, --fix and --maximize given to it, or with what is still
to give marked) and exits 1.  A wrong answer is asked again with the
reason; Ctrl-C, or the input ending, writes nothing.  It never writes over
a file, and runs nothing but the pilot.
"""

import os
import re
import shlex
import sys

from .common import PROG, QdError
from . import firstrun
from . import hosts as hostmod

# a suggested range for a {name}, by what it is usually called; anything
# else is offered GENERIC, said to be a guess
SUGGEST = (
    (("streams", "parallel", "threads", "numjobs", "jobs", "procs",
      "workers", "connections", "clients", "conns", "p"), "1..16"),
    (("iodepth", "depth", "qd", "queue_depth", "queue"), "1..64"),
    (("window", "wsize", "len", "length", "msg_size", "msgsize", "buffer",
      "buflen"), "64..4096"),
    (("bs", "blocksize", "block_size", "block"), "4k,1m"),
    (("rw", "mode", "pattern", "op"), "read,randread"),
)
GENERIC = "1..16"
# the flags of `qd doe init --from` that answers become; what plain() must
# take from the answers and not from the `qd doe new` line
INIT_DESTS = ("target", "from_cmd", "vary", "fix", "goal", "directions",
              "no_pilot", "budget", "output", "force", "sets")


class Ended(Exception):
    """The input ended (or nothing could be asked) part way."""


def out(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def ask(question, default=None):
    """One answer, the default taken on Enter; Ended when the input ends."""
    a = firstrun.ask("%s%s: " % (question, (" [%s]" % default)
                                 if default not in (None, "") else ""))
    if a is None:
        raise Ended()
    a = a.strip()
    return a if a else (default or "")


def yes(question, default=True):
    while True:
        a = ask(question + (" [Y/n]" if default else " [y/N]")).lower()
        if not a:
            return default
        if a in ("y", "yes", "n", "no"):
            return a in ("y", "yes")
        out("  %s: y or n (Enter for %s)" % (a, "y" if default else "n"))


def suggested(name):
    """A range to offer {name}, and whether it is only a guess."""
    low = name.lower()
    for names, rng in SUGGEST:
        if low in names:
            return rng, False
    return GENERIC, True


def init_argv(name, template, varies, fixes, goal, directions, no_pilot,
              budget, output):
    """The argument list of `qd doe init NAME --from ...` for the answers:
    what the wizard runs, and what it prints to type next time."""
    argv = ["doe", "init", name, "--from", template]
    for v in varies:
        argv += ["--vary", v]
    for f in fixes:
        argv += ["--fix", f]
    if goal and goal != "screen":
        argv += ["--goal", goal]
    for optimize, col in directions:
        argv += ["--" + optimize, col]
    if no_pilot:
        argv.append("--no-pilot")
    if budget is not None:
        argv += ["--budget", str(budget)]
    if output:
        argv += ["-o", output]
    return argv


def line_of(argv, extra=""):
    return "%s %s%s" % (PROG, " ".join(shlex.quote(a) for a in argv), extra)


def host_words(args, local):
    """The host options as typed on `qd doe new`, for the printed line;
    this machine named when it was chosen over a host list."""
    if local:
        return " -S localhost --via local"
    return firstrun.host_flags(args) + (
        " --via %s" % shlex.quote(args.via) if getattr(args, "via", None)
        else "")


def given_answers(args):
    """What `qd doe new` was given on its own line: --from, --vary, --fix,
    --goal, --maximize/--minimize, --no-pilot, --budget, -o."""
    return {"template": (args.from_cmd or "").strip() or None,
            "varies": list(args.vary or []), "fixes": list(args.fix or []),
            "goal": args.goal, "directions": list(args.directions or []),
            "no_pilot": bool(args.no_pilot), "budget": args.budget,
            "output": args.output}


# ---------------------------------------------------------------------------
# off a terminal: the line, and nothing else
# ---------------------------------------------------------------------------

def off_terminal(args, doemod):
    g = given_answers(args)
    name = args.target or "NAME"
    template = g["template"] or "COMMAND {name}"
    varies, fixes = list(g["varies"]), list(g["fixes"])
    given = set(re.split(r"[=]", v, 1)[0].strip() for v in varies + fixes)
    missing = []
    if not args.target:
        missing.append("the design's name (NAME)")
    if not g["template"]:
        missing.append("the command (--from 'COMMAND {name}')")
    for n in doemod.placeholders(template):
        if n not in given and g["template"]:
            varies.append("%s=%s" % (n, suggested(n)[0]))
            missing.append("{%s}'s range (--vary %s=LOW..HIGH, a guess "
                           "put in)" % (n, n))
    if not g["template"] and not varies:
        varies.append("name=LOW..HIGH")
    directions = list(g["directions"])
    if not directions:
        directions.append(("maximize", "COL"))
        missing.append("the response (--maximize COL or --minimize COL, a "
                       "column of what the command prints)")
    argv = init_argv(name, template, varies, fixes, g["goal"],
                     directions, g["no_pilot"], g["budget"], g["output"])
    sys.stderr.write(
        "%s: qd doe new asks its questions at a terminal, and stdin is not "
        "one: nothing was asked, run or written. %s\n" % (
            PROG, "This line writes the same experiment:" if not missing
            else "This line writes it, with what is still to give in it: "
            "%s:" % "; ".join(missing)))
    out(line_of(argv, host_words(args, False)))
    return 1


# ---------------------------------------------------------------------------
# the questions
# ---------------------------------------------------------------------------

def heading(n, text):
    out("")
    out("%d. %s" % (n, text))


def ask_measure(doemod, probemod):
    """Question 1 -> ("starter", kind) or ("command", template)."""
    starters = [(k, what) for k, _, _, what, _ in doemod.STARTERS]
    try:
        saved = sorted(probemod.load_saved().items())
    except QdError as exc:
        out("  (your saved probes are left out: %s)" % exc)
        saved = []
    choices = []
    out("  A starting experiment, ready made (qd doe init --list):")
    for k, what in starters:
        choices.append(("starter", k, None))
        out("    %2d  %-12s %s" % (len(choices), k, what))
    if saved:
        out("  One of your saved probes (qd probe save):")
        for k, d in saved:
            choices.append(("probe", k, d["command"]))
            out("    %2d  %-12s %s" % (len(choices), k, d["command"]))
    out("  Or type the command a point runs, with {name} where each setting "
        "goes:")
    out("        iperf3 -c peer01 -J -P {streams} -w {window}")
    while True:
        a = ask("  a # or a name from the list, or the command")
        if not a:
            out("  nothing given: a # from 1 to %d, a name, or a command"
                % len(choices))
            continue
        pick = None
        if a.isdigit():
            if 1 <= int(a) <= len(choices):
                pick = choices[int(a) - 1]
            else:
                out("  %s: a # from 1 to %d, a name, or a command" % (
                    a, len(choices)))
                continue
        else:
            for c in choices:
                if c[1] == a:
                    pick = c
                    break
        if pick and pick[0] == "starter":
            return "starter", pick[1]
        if pick and pick[0] == "probe":
            cmd = pick[2]
            out("  %s runs: %s" % (pick[1], cmd))
            if doemod.placeholders(cmd):
                return "command", cmd
            out("  It has no {name} for a setting.  Type it again with "
                "{name} where each setting goes, or Enter to keep it as it "
                "is and vary only the host's sysctls.")
            b = ask("  the command", "as it is")
            return "command", cmd if b == "as it is" else b
        if " " not in a and "{" not in a:
            out("  %s: no starting experiment or saved probe is called that "
                "(the list above); a command puts {name} where each setting "
                "goes" % a)
            continue
        return "command", a


def ask_starter(doemod, kind):
    """A starting experiment: its fixed factors still to give, as --set."""
    path, cfg = doemod.EXAMPLES[kind]
    if os.path.exists(path):
        out("  %s is there already, and qd doe new never writes over a "
            "file: nothing was written" % path)
        return None
    sets = []
    left = doemod.unset_fixed(cfg)
    if left:
        heading(2, "What it needs from you")
    for k, v in left:
        while True:
            a = ask("  %s, %s" % (k, v.strip().strip("<>")))
            if not a or doemod.UNSET_RE.match(a):
                out("  %s: give the value itself" % k)
                continue
            if any(ord(c) < 32 for c in a):
                out("  %s: one line of text" % k)
                continue
            sets.append("%s=%s" % (k, a))
            break
    argv = ["doe", "init", kind]
    for s in sets:
        argv += ["--set", s]
    return argv


def check_vary(doemod, item):
    """None when --vary ITEM is good, else the reason."""
    try:
        key, rest = doemod.setting_item("--vary", item)
        doemod.vary_factor(rest)
    except QdError as exc:
        return str(exc)
    return None


def check_fix(doemod, item):
    try:
        key, rest = doemod.setting_item("--fix", item)
        doemod._pair("--fix", rest, "VALUE")
    except QdError as exc:
        return str(exc)
    return None


def ask_vary(doemod, template):
    """Question 2 -> (varies, fixes), as --vary and --fix take them."""
    varies, fixes = [], []
    names = doemod.placeholders(template)
    if names:
        out("  For each setting: a range LOW..HIGH, choices A,B,C, or =VALUE "
            "to hold it there.")
    for n in names:
        rng, guess = suggested(n)
        while True:
            a = ask("  {%s}%s" % (n, " (a guess: give the range you mean)"
                                  if guess else ""), rng)
            if a.startswith("="):
                item = "%s=%s" % (n, a[1:].strip())
                why = check_fix(doemod, item)
                if why is None:
                    fixes.append(item)
                    break
            else:
                item = "%s=%s" % (n, a)
                why = check_vary(doemod, item)
                if why is None:
                    varies.append(item)
                    break
            out("  %s" % why)
    while True:
        a = ask("  a sysctl of the host to vary too, KEY=LOW..HIGH "
                "(net.core.rmem_max=212992..16777216), or Enter for "
                "none" if varies or not names else
                "  nothing varies yet: a sysctl of the host to vary, "
                "KEY=LOW..HIGH")
        if not a:
            if varies:
                break
            out("  nothing varies: give a range to at least one setting")
            if names:
                return ask_vary(doemod, template)
            continue
        item = a if a.startswith(doemod.SYSCTL) else doemod.SYSCTL + a
        why = check_vary(doemod, item)
        if why is None:
            varies.append(item)
        else:
            out("  %s" % why)
    return varies, fixes


def ask_goal(doemod, template, varies, fixes):
    """Question 3 -> "screen" or "optimum", checked against the factors."""
    out("    1  which settings matter: a screen, the fewest runs "
        "(then qd doe next for the best)")
    out("    2  the best settings: a response surface over 2 to 4 numbers")
    while True:
        a = ask("  1 or 2", "1")
        goal = {"1": "screen", "2": "optimum", "screen": "screen",
                "optimum": "optimum"}.get(a.lower())
        if goal is None:
            out("  %s: 1 (which settings matter) or 2 (the best settings)"
                % a)
            continue
        try:
            factors, _, _ = doemod.from_factors(template, varies, fixes)
            doemod.check_goal(factors, goal)
        except QdError as exc:
            out("  %s" % exc)
            continue
        return goal


def ask_where(cli, args):
    """Question 4 -> (the hosts, whether this machine was chosen over a
    host list that was found)."""
    found = None
    try:
        found = cli.collect(args, local=False)
    except QdError:
        found = None
    if found:
        out("  %s, as qd run finds them%s; the pilot runs on the first, %s." % (
            "1 host" if len(found) == 1 else "%d hosts" % len(found),
            " (%s)" % ", ".join(h.name for h in found[:4]) +
            (", ..." if len(found) > 4 else ""), found[0].name))
        if yes("  on these?"):
            return found, False
        out("  then on this machine, %s" % hostmod.local_name())
        return [hostmod.local_host()], True
    out("  No host list (-s, -S, QD_SERVERS, hosts.txt): on this machine, "
        "%s.  qd doe run -s hosts.txt runs it on a fleet later." %
        hostmod.local_name())
    return None, False


def ask_name(doemod, template, goal, output):
    word = os.path.basename((template.split() or ["design"])[0])
    base = doemod.design_name({"metadata": {"name": "%s-%s" % (
        re.sub(r"[^a-z0-9._-]+", "-", word.lower()).strip("-.") or "design",
        goal)}}, "")
    default, i = base, 2
    while os.path.exists(output or default + ".json"):
        default, i = "%s-%d" % (base, i), i + 1
    while True:
        a = ask("  a name for it (its file is NAME.json)", default)
        if doemod.design_name({"metadata": {"name": a}}, "") != a:
            out("  %s: lower-case letters, digits, '.', '_' and '-'" % a)
            continue
        if os.path.exists(output or a + ".json"):
            out("  %s is there already, and qd doe new never writes over a "
                "file: another name" % (output or a + ".json"))
            continue
        return a


def ask_no_pilot():
    out("  Then name the number to improve: a column of what the command "
        "prints, as qd show gives it.")
    col = ""
    while not col:
        col = ask("  the column")
    return [("maximize" if yes("  %s: is higher better (maximize it)?" % col)
             else "minimize", col)]


def wizard(cli, args, doemod):
    from . import probes as probemod
    g = given_answers(args)
    out("%s doe new -- a designed experiment, a question at a time "
        "(Enter takes the [default]; Ctrl-C stops, writing nothing)" % PROG)
    if g["template"]:
        what, template = "command", g["template"]
    else:
        heading(1, "What do you want to measure?")
        what, template = ask_measure(doemod, probemod)
    if what == "starter":
        argv = ask_starter(doemod, template)
        if argv is None:
            return 1
        out("")
        ns = firstrun.plain(cli, args, argv, **parsed(cli, argv))
        rc = cli.cmd_doe(ns) or 0
        out("  The same in one line, next time:  %s" % line_of(argv))
        return rc
    if g["varies"] or g["fixes"]:
        varies, fixes = g["varies"], g["fixes"]
    else:
        heading(2, "What do you want to vary?")
        varies, fixes = ask_vary(doemod, template)
    try:
        doemod.from_factors(template, varies, fixes)
    except QdError as exc:
        # what was given on the line does not hold together: as init says
        out("  %s" % exc)
        heading(2, "What do you want to vary?")
        varies, fixes = ask_vary(doemod, template)
    goal = g["goal"]
    if goal is None:
        heading(3, "What do you want to learn?")
        goal = ask_goal(doemod, template, varies, fixes)
    budget = g["budget"]
    heading(4, "Where?")
    hosts, local = ask_where(cli, args)
    name = args.target
    if not name or os.path.exists(g["output"] or name + ".json"):
        if name:
            out("  %s is there already, and qd doe new never writes over a "
                "file" % (g["output"] or name + ".json"))
        name = ask_name(doemod, template, goal, g["output"])
    if budget is None and yes("  more options (the budget of runs doe "
                              "plans for, %d)?" % doemod.BUDGET, False):
        while True:
            a = ask("  the budget of runs", str(doemod.BUDGET))
            if a.isdigit() and int(a) > 0:
                budget = int(a) if int(a) != doemod.BUDGET else None
                break
            out("  %s: a number of runs above 0" % a)
    directions, no_pilot = g["directions"], g["no_pilot"]
    heading(5, "A pilot run")
    if no_pilot:
        out("  none (--no-pilot)")
    elif yes("  run the command once now, at the middle of each range, "
             "on %s, to see the numbers it gives?" % (
                 hosts[0].name if hosts else hostmod.local_name())):
        out("  Then: which of its numbers should get better, and which way.")
    else:
        no_pilot = True
    if no_pilot and not directions:
        directions = ask_no_pilot()
    argv = init_argv(name, template, varies, fixes, goal, directions,
                     no_pilot, budget, g["output"])
    over = parsed(cli, argv)
    if local:
        over["_hosts_given"] = hosts
        over["via"] = "local"
    ns = firstrun.plain(cli, args, argv, **over)
    rc = cli.doe_init_from(ns, doemod) or 0
    if not directions:
        # the response was chosen at the pilot: the line names it
        directions = chosen(g["output"] or name + ".json")
        argv = init_argv(name, template, varies, fixes, goal, directions,
                         no_pilot, budget, g["output"])
    out("  The same in one line, next time:")
    out("    %s" % line_of(argv, host_words(args, local)))
    return rc


def chosen(path):
    """[(maximize|minimize, column)] of the config init just wrote."""
    import json
    try:
        with open(path) as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return []
    return [(r.get("optimize"), r.get("column"))
            for r in cfg.get("responses") or []
            if r.get("optimize") in ("maximize", "minimize")
            and r.get("column")]


def parsed(cli, argv):
    """The init flags as argv alone gives them, so plain() takes nothing of
    those from the `qd doe new` line."""
    parser, _ = cli.build_parser()
    ns = parser.parse_args(argv)
    return dict((d, getattr(ns, d, None)) for d in INIT_DESTS)


def cmd_new(cli, args, doemod):
    if getattr(args, "sets", None):
        from .common import die
        die("--set holds a fixed factor of a ready-made config: qd doe new "
            "asks for each, or qd doe init KIND --set NAME=VALUE")
    if not firstrun.at_terminal():
        return off_terminal(args, doemod)
    try:
        return wizard(cli, args, doemod)
    except KeyboardInterrupt:
        out("")
        out("%s doe new -- stopped: nothing was written" % PROG)
        return 130
    except Ended:
        out("")
        out("%s doe new -- the input ended: nothing was written" % PROG)
        return 1
