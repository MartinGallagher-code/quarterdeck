# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""Tab completion (QD-097): `qd completion bash|zsh` prints a script that
asks `qd __complete CWORD WORD...` for the words, one a line.  Every word
comes from qd's own argument parser, so completion cannot fall out of step
with the verbs: verbs, subcommands, each verb's options and their choices,
store names, run references where a verb takes a RUN, and that run's
columns where it takes a COL.

A completion never writes to stderr and never reaches the network (a
remote store's copy is read as it is); what it cannot complete it leaves
to the shell's file names, by printing nothing."""

import os
import sys

# The script hands qd the shell's words after `qd` and the index of the
# one being completed; it keeps the candidates that begin with that word.
BASH = r'''# qd's tab completion for bash: eval "$(qd completion bash)" in ~/.bashrc
_qd() {
    local cur cword prog line
    local -a words
    if type _get_comp_words_by_ref > /dev/null 2>&1; then
        # REF:TABLE, REF@STORE and --opt=value stay one word
        _get_comp_words_by_ref -n ':@=' cur words cword
    else
        # ${a[@]:N:1}: the Nth word, counted from 0 in bash and zsh alike
        words=("${COMP_WORDS[@]}"); cword=$COMP_CWORD; cur="${COMP_WORDS[@]:$COMP_CWORD:1}"
    fi
    prog="${words[@]:0:1}"
    COMPREPLY=()
    while IFS= read -r line; do
        [[ "$line" == "$cur"* ]] && COMPREPLY+=("$line")
    done < <(command "$prog" __complete "$((cword - 1))" "${words[@]:1}" 2> /dev/null)
    if type __ltrim_colon_completions > /dev/null 2>&1; then
        __ltrim_colon_completions "$cur"
    fi
}
complete -o default -F _qd qd
'''

# zsh runs the same function through its bash compatibility
ZSH = r'''# qd's tab completion for zsh: eval "$(qd completion zsh)" in ~/.zshrc
autoload -U +X compinit && compinit -C
autoload -U +X bashcompinit && bashcompinit
''' + BASH.split("\n", 1)[1]

SCRIPTS = {"bash": BASH, "zsh": ZSH}

HIDDEN = ("__complete",)


def script(shell):
    return SCRIPTS[shell]


def main(argv, parser, sub):
    """`qd __complete CWORD WORD...`: the candidates, one a line, and
    exit 0 whatever happens."""
    os.environ["QD_NO_FETCH"] = "1"
    try:
        cword = int(argv[0])
        words = list(argv[1:])
    except (IndexError, ValueError):
        return 0
    while len(words) <= cword:
        words.append("")
    err = sys.stderr
    try:
        sys.stderr = open(os.devnull, "w")
        found = candidates(parser, sub, words[:cword], words[cword])
    except BaseException:       # SystemExit from die() among them
        found = []
    finally:
        if sys.stderr is not err:
            sys.stderr.close()
        sys.stderr = err
    cur = words[cword]
    seen = set()
    for c in found:
        if c.startswith(cur) and c not in seen:
            seen.add(c)
            sys.stdout.write(c + "\n")
    return 0


def candidates(parser, sub, before, cur):
    """Every word that may stand at CUR, after the words BEFORE (the
    shell filters them by what is typed)."""
    if "--" in before:
        return []               # the command qd runs: the shell's files
    if not before:
        if cur.startswith("-"):
            return ["--help", "--version"]
        return sorted(n for n in sub.choices if n not in HIDDEN)
    sp = sub.choices.get(before[0])
    if sp is None:
        return []
    verb = before[0]
    opts = sp._option_string_actions
    given, opt_vals = positionals(sp, before[1:])
    # --opt=value
    if cur.startswith("--") and "=" in cur:
        name, _, val = cur.partition("=")
        a = opts.get(name)
        if a is None or a.nargs == 0:
            return []
        return [name + "=" + v for v in values(a, val, given, opt_vals)]
    prev = before[-1] if len(before) > 1 else None
    a = opts.get(prev) if prev else None
    if a is not None and a.nargs != 0:
        return values(a, cur, given, opt_vals)
    if cur.startswith("-"):
        return sorted(s for s in opts if s.startswith("--")) or sorted(opts)
    # the positional this word fills
    acts = sp._positionals._group_actions
    i = slot(acts, len(given))
    if i is None:
        return []
    act = acts[i]
    if act.choices:
        return sorted(act.choices)
    if verb == "help":
        return sorted(n for n in sub.choices if n not in HIDDEN)
    return positional_values(verb, act, cur, given, opt_vals)


def positionals(sp, words):
    """(the positional words, {option dest: value}) of WORDS, skipping
    options and the values they take."""
    opts = sp._option_string_actions
    pos, vals = [], {}
    i = 0
    while i < len(words):
        w = words[i]
        if w.startswith("-") and w != "-":
            name = w.partition("=")[0]
            a = opts.get(name)
            if a is not None and a.nargs != 0:
                if "=" in w:
                    vals[a.dest] = w.partition("=")[2]
                elif i + 1 < len(words):
                    vals[a.dest] = words[i + 1]
                    i += 1
            i += 1
            continue
        pos.append(w)
        i += 1
    return pos, vals


def slot(acts, n):
    """Which positional the (n+1)th positional word fills, or None."""
    for i, a in enumerate(acts):
        if a.nargs in ("*", "+", "...", "A..."):
            return i
        if n == 0:
            return i
        n -= 1
    return None


def kind(action):
    """What an argument names: 'run', 'col', 'store', 'verb' or None."""
    meta = action.metavar or ""
    if action.dest == "store" or meta == "NAME|DIR":
        return "store"
    if "COL" in meta or meta in ("A,B",):
        return "col"
    if meta.startswith("RUN") or meta.endswith("|RUN"):
        return "run"
    if meta == "VERB":
        return "verb"
    return None


def values(action, cur, given, opt_vals):
    """The values an option takes."""
    if action.choices:
        return sorted(str(c) for c in action.choices)
    k = kind(action)
    if k == "store":
        return store_names()
    if k == "run":
        return run_refs(cur, opt_vals)
    if k == "col":
        ref = given[0] if given else opt_vals.get("rerun")
        return listed(cur, columns(ref, opt_vals))
    return []


def positional_values(verb, action, cur, given, opt_vals):
    k = kind(action)
    if k == "run":
        return run_refs(cur, opt_vals)
    if k == "col":
        return listed(cur, columns(given[0] if given else None, opt_vals))
    if verb == "store" and given and given[0] in (
            "use", "rm", "rename", "export", "clear") and len(given) == 1:
        return store_names()
    return []


def listed(cur, words):
    """A comma list: the last item completed, the ones before kept."""
    head = cur.rpartition(",")[0]
    if not head:
        return list(words)
    return [head + "," + w for w in words]


def store_names():
    from . import stores
    return sorted(stores.load()["stores"])


class _Args(object):
    """What store_of reads of a command's arguments."""

    def __init__(self, store):
        self.store = store
        self.verb = None


def open_store(opt_vals):
    from .cli import home_store
    return home_store(_Args(opt_vals.get("store")))


def run_refs(cur, opt_vals):
    """latest, latest~1, the dataset names and the run ids; after REF@,
    the store names."""
    if "@" in cur:
        head = cur.rpartition("@")[0]
        return [head + "@" + n for n in store_names()]
    out = ["latest", "latest~1"]
    st = open_store(opt_vals)
    # qd.runs, qd.hosts ...: qd's own records, not runs
    out += sorted(n for n in st.dataset_names() if not n.startswith("qd."))
    out += [e.id for e in st.entries()]
    return out


def columns(ref, opt_vals):
    """The columns of REF's first table (latest when none is named)."""
    from .cli import load_ref, ref_store
    a = _Args(opt_vals.get("store"))
    st, r = ref_store(a, ref or "latest")
    t = load_ref(st, r, None)
    return list(t.columns)
