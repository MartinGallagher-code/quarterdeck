# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher
"""qd web: the store in a browser.

A small server, standard library only, on 127.0.0.1 unless told otherwise:
one static page (quarterdeck/web/) and a JSON API over provost's store.  The
page does no arithmetic of its own -- every figure, filter, group, diff,
comparison and outlier comes back from the same functions `qd stats`,
`qd diff`, `qd compare` and the rest print, so the browser and the terminal
cannot disagree about a number.  Campaigns and designs are listed as
`qd campaign status` and `qd doe status` list them, a design with its
main-effect, interaction and Pareto figures (doe.effects) and a link to
doe's own report where `qd doe analyze --report` kept one, served from
qd's cache at /doe/, doe's response surface (doe.surface: its model,
stationary point and optimum, and contours of each factor pair), and a
study's runs (a screen and its follow-ups) as `qd compare --study` lines
them up -- each of one group of its drives or hosts where the page's
picker names one (per, group: `--per` and `--group` in the terminal,
QD-085).

When datacenter_visualization is installed its viewer is served beside it at
/floor/, with qd's overlays at /floor/files/, so "Floor plan" on any dataset
paints it on the layout without a second server.

Read-only, apart from one thing: a floor-plan overlay is written into qd's
cache (never the store, which provost commits whole), as `qd floor` does.
Requests are answered one at a time, and the store is re-read whenever
provost has filed something since the last one.

Beyond this machine (any host but a loopback one) every request needs a
token -- QD_WEB_TOKEN, --token-file, or one made at start and printed once
in the link -- and the overlay is refused unless --allow-writes.  The token
can also be required on loopback by giving one, for a login node whose
127.0.0.1 is every user's.  --tls-cert/--tls-key serve https.
"""

import hmac
import json
import os
import posixpath
import re
import socket
import socketserver
import ssl
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, parse_qsl, quote, unquote, \
    urlencode, urlparse

from . import VERSION
from . import baseline as blmod, campaign as camp, compare as comparemod, \
    diff as diffmod, doe as doemod, peers as peersmod, query, stats, \
    study as studymod, table as tablemod, tools
from .common import PROG, QdError, die, env_float, write_text
from . import store as storemod
from .store import cache_root, describe_entry, operator_shown, \
    shown_attrs, shown_id, split_ref, split_store

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

TYPES = {".html": "text/html; charset=utf-8",
         ".js": "text/javascript; charset=utf-8",
         ".mjs": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/json",
         ".svg": "image/svg+xml", ".dc": "text/plain; charset=utf-8",
         ".tsv": "text/plain; charset=utf-8",
         ".csv": "text/plain; charset=utf-8",
         ".ndjson": "application/x-ndjson", ".md": "text/plain",
         ".txt": "text/plain; charset=utf-8", ".png": "image/png",
         ".ico": "image/x-icon"}

PAGE_ROWS = 200


class ThreadingServer(socketserver.ThreadingMixIn, HTTPServer):
    """http.server's ThreadingHTTPServer, which 3.6 does not have yet."""
    daemon_threads = True


class Cache(object):
    """The last few tables read, keyed by file and mtime: a page asks for
    the same table once per click, and a 100k-row CSV takes a moment."""

    def __init__(self, size=8):
        self.size = size
        self.items = []
        self.lock = threading.Lock()

    def get(self, key, make):
        with self.lock:
            for k, v in self.items:
                if k == key:
                    return v
        v = make()
        with self.lock:
            self.items = [(key, v)] + [kv for kv in self.items
                                       if kv[0] != key][:self.size - 1]
        return v


class Api(object):
    def __init__(self, book, layout=None):
        self.book = book
        self.layout = layout
        self.cache = Cache()
        self.lock = threading.Lock()
        # the other stores a REF@STORE on a request named, opened by this
        # Api and read under its lock only: no request waits on two locks
        self.others = {}

    # -- loading -------------------------------------------------------------

    def other(self, name):
        """The registered store NAME, for a REF@STORE -- this one when it
        is this one, so a run here is never shown with an @."""
        path = registered_path(name)
        if path == self.book.root:
            return self.book
        st = self.others.get(name)
        if st is None or st.root != path:
            st = self.others[name] = storemod.Store(path)
            st.via = name
        else:
            st.refresh()
        return st

    def store_for(self, ref):
        """(store, REF): `REF@STORE` is read in that store, REF here."""
        r, name = split_store(ref)
        if name is None:
            return self.book, ref
        return self.other(name), r

    def entry(self, ref):
        """The entry REF names; a :TABLE after it is the table's, and
        names the same entry (the Diff tab sends both sides so, QD-092)."""
        st, ref = self.store_for(ref or "latest")
        return st.resolve(split_ref(ref)[0])

    def table(self, ref, tname=None):
        st, ref = self.store_for(ref or "latest")
        ref, inline = split_ref(ref)
        e = st.resolve(ref)
        tname = tname or inline
        info = None
        for t in e.tables:
            if tname is None or t["name"] == tname:
                info = t
                break
        if info is None:
            die("%s has no table %r" % (e.id, tname))
        return self.cache.get((st.root, e.id, info["name"], st.stamp()),
                              lambda: e.load(info["name"]))

    def subset(self, q, t=None):
        t = t or self.table(one(q, "e"), one(q, "t"))
        wh = [w for w in q.get("where", []) if w.strip()]
        rows = query.where(t, wh)
        sort = one(q, "sort")
        if sort:
            rows = query.sort_rows(t, rows, sort)
        return t, t.derive(rows=rows)

    # -- endpoints -----------------------------------------------------------

    def entries(self, q):
        out = []
        for e in reversed(self.book.entries()):
            m = e.meta
            out.append({"id": e.id, "name": m.get("name", ""),
                        "kind": m.get("kind", ""),
                        "created": m.get("created", ""),
                        "command": m.get("command", ""),
                        "summary": e.summary(), "hosts": m.get("hosts"),
                        "rc": m.get("rc"), "group": m.get("group", ""),
                        "operator": operator_shown(m),
                        "part": m.get("part", ""),
                        "factors": shown_attrs(m.get("factors")),
                        "tables": [{"name": t["name"],
                                    "rows": t.get("rows", 0),
                                    "from": t.get("from", "")}
                                   for t in e.tables]})
        return {"root": self.book.shown(), "entries": out,
                "version": VERSION, "floor": self.floor_available(),
                "layout": os.path.basename(self.layout) if self.layout
                else None}

    def entry_info(self, q):
        e = self.entry(one(q, "e"))
        prev = e.store.previous_like(e)
        return {"id": e.id, "meta": e.meta, "describe": describe_entry(e),
                "previous": prev.id if prev else None}

    def rows(self, q):
        t, s = self.subset(q)
        off = int(one(q, "offset") or 0)
        lim = int(one(q, "limit") or PAGE_ROWS)
        kinds = dict((c, t.kind(c)) for c in t.columns)
        e = getattr(t, "entry", None)
        return {"name": t.name, "entry": e.id if e else None,
                "columns": t.columns, "kinds": kinds,
                "total": len(t.rows), "matched": len(s.rows),
                "offset": off, "rows": s.rows[off:off + lim],
                "results": t.is_results(),
                "tests": dict((k, dict(v)) for k, v in t.tests.items()),
                "notes": t.notes, "raw": self.has_raw(t)}

    def has_raw(self, t):
        e = getattr(t, "entry", None)
        return bool(e is not None and ("capture" in t.columns or (
            e.meta.get("kind") == "run" and "host" in t.columns)))

    def column(self, q):
        t, s = self.subset(q)
        c = s.colname(need(q, "c", "column"))
        kind = s.kind(c)
        vals = s.values(c)
        filled = [v for v in vals if v.strip()]
        out = {"name": c, "kind": kind, "n": len(filled),
               "blank": len(vals) - len(filled),
               "distinct": len(set(filled)),
               "unit": tools.column_unit(t, s, c)}
        if kind in ("num", "mixed"):
            sm = stats.summary(s.numbers(c))
            out["summary"] = dict((k, v) for k, v in sm.items())
            out["hist"] = [[lo, hi, n] for lo, hi, n in
                           stats.histogram(s.numbers(c))]
            per = None
            if not (s.is_results() and c == "value" and
                    len(set(s.values("test"))) > 1):
                per = stats.default_per(s, c)
                rows, info = stats.outliers(s, c, per)
                out["outliers"] = {
                    "per": per or ("host" if s.has("host") else "row"),
                    "median": info.get("median"), "mad": info.get("mad"),
                    "n": info["n"], "z": info["z"],
                    "rows": [[k, v, rel, None if abs(z) == float("inf")
                              else z, side] for k, v, _, rel, z, side
                             in rows[:50]]}
        fr = stats.freq(s, c)
        rows = max(1, len(vals))
        # [value, rows, labels, how many labels, % of the rows]
        out["top"] = [[v, n, labels[:12], len(labels), 100.0 * n / rows]
                      for v, n, labels in fr[:30]]
        out["agree"] = fr[0][1] if fr else 0
        out["disagree"] = len(vals) - out["agree"]
        out["more_values"] = max(0, len(fr) - 30)
        out["over"] = stats.default_over(s)
        return out

    def group(self, q):
        t, s = self.subset(q)
        by = [b.strip() for b in (one(q, "by") or "").split(",")
              if b.strip()]
        if not by:
            die("group by what? pick a column")
        cols = [c.strip() for c in (one(q, "cols") or "").split(",")
                if c.strip()] or None
        aggs = [a.strip() for a in (one(q, "agg") or "").split(",")
                if a.strip()] or None
        g = stats.group_by(s, by, cols, aggs)
        return table_json(g)

    def pivot(self, q):
        t, s = self.subset(q)
        r, c = one(q, "rows"), one(q, "cols")
        v = one(q, "values") or None
        if s.is_results():
            r, c, v = r or "target", c or "test", v or "value"
        if not r or not c:
            die("pivot wants rows and cols")
        p = stats.pivot(s, r, c, v, one(q, "agg") or "auto")
        return table_json(p)

    def trend(self, q):
        t, s = self.subset(q)
        c = s.colname(need(q, "c", "column"))
        by = one(q, "by")
        if by is None:
            if s.has("host") and s.colname("host") != c:
                by = "host"
            elif s.is_results():
                by = "target"
        by = by or None
        # An empty `over` is a choice -- row order -- not a missing one.
        over = q.get("over")
        over = stats.default_over(s) if over is None else (over[0] or None)
        s = tablemod.normalize_units([s], [c])[0]
        vi = s.index(c)
        oi = s.index(over) if over else None
        bi = s.index(by) if by else None
        numeric = oi is None or all(
            tablemod.to_num(r[oi]) is not None for r in s.rows
            if r[oi].strip())
        labels = None
        if not numeric:
            # Stamps that are not numbers (ISO dates, pass labels) are
            # placed by their order; ISO sorts as text in time order.
            labels = stats.natural_sorted(sorted(set(
                r[oi] for r in s.rows if r[oi].strip())))
            pos = dict((v, i) for i, v in enumerate(labels))
        groups, order = {}, []
        for n, r in enumerate(s.rows):
            y = tablemod.to_num(r[vi])
            if oi is None:
                x, xs = float(n), str(n + 1)
            elif numeric:
                x, xs = tablemod.to_num(r[oi]), r[oi]
            else:
                x, xs = (float(pos[r[oi]]) if r[oi] in pos else None), r[oi]
            if x is None:
                continue
            g = r[bi] if bi is not None else "(all)"
            if g not in groups:
                groups[g] = []
                order.append(g)
            groups[g].append([x, xs, y])
        series = []
        for g in stats.natural_sorted(order):
            pts = sorted(groups[g], key=lambda p: p[0])
            ys = [p[2] for p in pts if p[2] is not None]
            # the series table's figures, worked out here, not in the page
            series.append({"group": g, "points": pts, "summary": {
                "n": len(ys), "first": ys[0] if ys else None,
                "last": ys[-1] if ys else None,
                "min": min(ys) if ys else None,
                "max": max(ys) if ys else None}})
        return {"column": c, "by": by, "over": over, "series": series,
                "numeric_x": numeric and oi is not None,
                "x_labels": labels}

    def diff(self, q):
        """Two tables, either side from any registered store: a=REF@STORE
        or a_store=NAME (and the same for b) read a side elsewhere."""
        b_ref = with_store(one(q, "b") or "latest", one(q, "b_store"))
        a_ref = with_store(one(q, "a"), one(q, "a_store"))
        b_st, b_r = self.store_for(b_ref)
        b_t = split_ref(b_r)[1]
        be = self.entry(b_ref)
        if not a_ref:
            # the run before it in its own store, whichever that is
            prev = be.store.previous_like(be)
            if prev is None:
                die("nothing earlier ran what %s ran; pick an entry to "
                    "compare against" % shown_id(be))
            a_ref = shown_id(prev, b_t)
        a = self.table(a_ref)
        b = self.table(b_ref)
        wh = [w for w in q.get("where", []) if w.strip()]
        if wh:
            a = a.derive(rows=query.where(a, wh))
            b = b.derive(rows=query.where(b, wh))
        key = [k.strip() for k in (one(q, "key") or "").split(",")
               if k.strip()] or None
        cols = [c.strip() for c in (one(q, "cols") or "").split(",")
                if c.strip()] or None
        tol = float(one(q, "tolerance") or 0)
        res = diffmod.diff_tables(a, b, key, cols, tol)
        changed = []
        for k, chs in res.changed[:500]:
            items = []
            for ch in chs:
                d = {"col": ch.col, "a": ch.a, "b": ch.b, "kind": ch.kind,
                     "delta": ch.delta, "pct": ch.pct}
                if "\n" in ch.a or "\n" in ch.b:
                    d["text_diff"] = diffmod.text_diff(ch.a, ch.b, 60)
                items.append(d)
            changed.append({"key": list(k), "changes": items})
        return {"a": a_ref, "b": b_ref,
                "a_store": getattr(a.entry.store, "via", None) or ""
                if getattr(a, "entry", None) is not None else "",
                "b_store": getattr(b.entry.store, "via", None) or ""
                if getattr(b, "entry", None) is not None else "",
                "a_rows": len(a.rows),
                "b_rows": len(b.rows), "key": res.key, "cols": res.cols,
                "ignored": res.ignored, "notes": res.notes,
                "only_a": [list(k) for k in res.only_a],
                "only_b": [list(k) for k in res.only_b],
                "same": res.same, "changed": changed,
                "changed_total": len(res.changed),
                "both": len(res.changed) + res.same,
                "col_summary": res.col_summary}

    def compare(self, q):
        """N runs side by side: `qd compare`'s engine, its run picking
        and baseline rule included.  baseline=NAME of a qualified baseline
        holds the runs against it instead, as `qd compare --baseline NAME`
        does; peers=NAME adds each peer group's median per run."""
        bname = one(q, "baseline")
        if bname and split_store(bname)[1] is None and \
                blmod.exists(self.book, bname):
            return self.compare_qualified(q, bname)
        out = self.compare_runs(q)
        out.update(self.choices())
        return out

    def choices(self):
        """What the page offers to compare by: the store's peer groups
        and qualified baselines."""
        return {"peer_groups": peersmod.names(self.book),
                "baselines": blmod.names(self.book)}

    def compare_qualified(self, q, bname):
        bl = blmod.load(self.book, bname)
        group = one(q, "group") or None
        last = int(one(q, "last") or 0) or None
        e_ref = one(q, "e") or bl.like or "latest"
        picked = comparemod.pick(self.book, [e_ref], group, last,
                                 self.store_for, least=1)
        mine = set((self.book.root, rid) for rid in bl.runs)
        keep = [e for e in picked if comparemod.ident(e) not in mine]
        if not keep:
            die("every run picked is one the baseline %s was set from: "
                "pick later runs" % bl.name)
        tables = [blmod.table_of(e, bl, one(q, "t")) for e in keep]
        wh = [w for w in q.get("where", []) if w.strip()]
        if wh:
            tables = [t.derive(rows=query.where(t, wh)) for t in tables]
        drift = float(one(q, "drift") or env_float("DRIFT", 5.0))
        alpha = float(one(q, "alpha") or env_float("ALPHA", 0.05))
        floor = float(one(q, "min_drift") or env_float("MIN_DRIFT", 1.0))
        now = peersmod.load(self.book, bl.peers) if bl.peers and \
            peersmod.exists(self.book, bl.peers) else None
        res = blmod.against(bl, keep, tables, one(q, "c") or None, drift,
                            alpha, now, floor)
        if len(keep) < len(picked):
            res.notes.insert(0, "%d run%s the baseline was set from: left "
                             "out" % (len(picked) - len(keep),
                                      "" if len(picked) - len(keep) == 1
                                      else "s"))
        runs = []
        for r in res.runs:
            m = r["entry"].meta if r["entry"] is not None else {}
            h = r["hosts"]
            runs.append({"label": r["label"], "id": r["id"],
                         "created": r["created"], "rows": r["rows"],
                         "command": m.get("command", ""),
                         "hosts_ok": ("%d/%d" % (h.get("ok", 0),
                                                 h.get("total", 0)))
                         if h else ""})
        only = one(q, "changed") != "0"
        keys = [{"column": k["column"], "peer": k["peer"],
                 "key": list(k["key"]), "baseline": k["base_median"],
                 "base_n": k["base_n"], "values": k["values"],
                 "median": k["median"], "drift_pct": k["drift_pct"],
                 "flags": k["flags"]}
                for k in res.keys if k["flags"] or not only][:500]
        out = {"qualified": {
            "name": bl.name, "created": bl.created, "operator": bl.operator,
            "note": bl.note, "runs": bl.runs, "peers": bl.peers,
            "by": bl.by, "agg": bl.agg, "columns": bl.columns,
            "units": bl.units, "summary": bl.summary(),
            "min_runs": blmod.MIN_RUNS},
            "runs": runs, "key": bl.key, "column": one(q, "c") or None,
            "columns_compared": res.columns, "drift": res.drift,
            "alpha": res.alpha, "min_drift": res.min_drift,
            "notes": res.notes,
            "groups": [{"column": g["column"], "peer": g["peer"],
                        "peer_shown": blmod.shown_peer(g["peer"]),
                        "base_n": g["base_n"],
                        "base_median": g["base_median"],
                        "base_mad": g["base_mad"], "n": g["n"],
                        "values": g["values"], "median": g["median"],
                        "drift_pct": g["drift_pct"], "effect": g["effect"],
                        "p": g["p"], "p_holm": g["p_holm"],
                        # as the terminal prints them, so the two agree
                        "effect_text": "" if g["effect"] is None
                        else "%+.2f" % g["effect"],
                        "p_text": blmod.p_text(g["p"]),
                        "p_holm_text": blmod.p_text(g["p_holm"]),
                        "test": g["test"], "verdict": g["verdict"],
                        "flags": g["flags"]} for g in res.groups],
            "groups_changed": sum(1 for g in res.groups if g["flags"]),
            "keys": keys, "keys_total": len(res.keys),
            "changed": sum(1 for k in res.keys if k["flags"]),
            "only_changed": only}
        out.update(self.choices())
        return out

    def compare_runs(self, q):
        group = one(q, "group") or None
        last = int(one(q, "last") or 0) or None
        # also=REF@STORE (any number): runs from other stores, set beside
        # the ones picked here -- beside the run itself, when neither a
        # group nor a count asked for more of this store's
        also = [r.strip() for r in q.get("also", []) if r.strip()]
        e_ref = one(q, "e") or "latest"
        if also and not group and not last:
            picked = [self.entry(e_ref)]
        else:
            picked = comparemod.pick(self.book, [e_ref], group, last,
                                     self.store_for)
        have = [comparemod.ident(e) for e in picked]
        for ref in also:
            e = self.entry(ref)
            if comparemod.ident(e) not in have:
                picked.append(e)
                have.append(comparemod.ident(e))
        es, base = comparemod.with_baseline(self.book, picked,
                                            one(q, "baseline"),
                                            self.store_for)
        tables = [self.table(shown_id(e), one(q, "t")) for e in es]
        wh = [w for w in q.get("where", []) if w.strip()]
        if wh:
            tables = [t.derive(rows=query.where(t, wh)) for t in tables]
        key = [k.strip() for k in (one(q, "key") or "").split(",")
               if k.strip()] or None
        drift = float(one(q, "drift") or env_float("DRIFT", 5.0))
        agg = one(q, "agg") or "median"
        pname = one(q, "peers")
        peers = peersmod.load(self.book, pname) if pname else None
        res = comparemod.compare(tables, one(q, "c") or None, key, drift,
                                 agg, base, peers)
        runs = []
        for r in res.runs:
            m = r["entry"].meta if r["entry"] is not None else {}
            h = r["hosts"]
            runs.append({"label": r["label"], "id": r["id"],
                         "store": r["store"],
                         "created": r["created"], "rows": r["rows"],
                         "part": m.get("part", ""),
                         "factors": shown_attrs(m.get("factors")),
                         "command": m.get("command", ""),
                         "hosts_ok": ("%d/%d" % (h.get("ok", 0),
                                                 h.get("total", 0)))
                         if h else "",
                         "stats": r.get("stats"),
                         "change_pct": r.get("delta_pct")})
        only = one(q, "changed") != "0"
        keys, changed = [], 0
        for k, vals, flags in res.keys:
            changed += bool(flags)
            if (flags or not only) and len(keys) < 500:
                keys.append({"key": list(k), "values": vals,
                             "change_pct": comparemod.last_change(res, vals),
                             "flags": flags,
                             "status": res.status.get(k)})
        return {"runs": runs, "baseline": base, "column": res.column,
                "unit": res.unit, "key": res.key, "drift": res.drift,
                "agg": agg, "group": group, "notes": res.notes,
                "numeric": comparemod.common_numeric(tables),
                "columns": [{"column": c, "medians": meds, "change_pct": d}
                            for c, meds, d in
                            comparemod.column_changes(res)],
                "keys": keys, "keys_total": len(res.keys),
                "changed": changed, "only_changed": only,
                "peers": {"name": peers.name, "how": peers.how(),
                          "rows": [{"peer": p, "medians": meds,
                                    "change_pct":
                                    comparemod.last_change(res, meds),
                                    "flags": flags}
                                   for p, meds, flags in res.peer_rows]}
                if peers is not None else None}

    def join(self, q):
        """A run's rows beside telemetry the store keeps, as `qd join`
        lines them up: tel=REF[:TABLE][@STORE] names the telemetry (a
        run's `telemetry` table, as `qd import --telemetry` files it) --
        never a file, which this server does not read.  where= applies to
        the joined rows, so it can name the telemetry's columns."""
        from . import importers, join as joinmod
        tel = one(q, "tel")
        if not tel:
            die("tel=REF names the telemetry to join (qd import --telemetry "
                "files one)")
        t = self.table(one(q, "e"), one(q, "t"))
        entry = getattr(t, "entry", None)
        st, r = self.store_for(tel)
        r, tname = split_ref(r)
        te = st.resolve(r)
        if tname is None and "telemetry" in te.table_names():
            tname = "telemetry"
        tt = self.cache.get((st.root, te.id, tname, st.stamp()),
                            lambda: te.load(tname))
        source = importers.table_source(
            tt, shown_id(te, tt.name if len(te.tables) > 1 else None))
        margin = joinmod.parse_window(one(q, "window"))
        aggs = joinmod.parse_aggs(one(q, "agg"))
        j = joinmod.join(t, entry, source, None, None, margin, aggs,
                         joinmod.split_list(one(q, "metrics")),
                         joinmod.split_list(one(q, "time")), None,
                         joinmod.skew_offsets(self.book), shown_id)
        jt = j.table
        wh = [w for w in q.get("where", []) if w.strip()]
        rows = query.where(jt, wh)
        sort = one(q, "sort")
        if sort:
            rows = query.sort_rows(jt, rows, sort)
        lim = int(one(q, "limit") or PAGE_ROWS)
        return {"columns": jt.columns,
                "kinds": dict((c, jt.kind(c)) for c in jt.columns),
                "rows": rows[:lim], "total": len(jt.rows),
                "matched": len(rows), "with": j.rows_with,
                "without": len(j.rows_without), "metrics": j.metrics,
                "aggs": aggs, "window": joinmod.window_text(margin),
                "telemetry": source.origin, "notes": j.notes,
                "figures": jt.columns[len(t.columns):],
                "lead": len(t.columns)}

    def groups(self, q):
        """The campaigns and designs in the store, how far each has got,
        and its parts or points: what `qd campaign status` and `qd doe
        status` print."""
        out = []
        for name, c in sorted(camp.load_all(self.book).items()):
            summ, rows = camp.describe(self.book, c, quiet=True)
            out.append({"kind": "campaign", "name": name,
                        "command": c.command, "split": c.split,
                        "progress": camp.progress(c, summ),
                        "done": summ.get("done"),
                        "total": summ.get("total", str(len(c.parts))),
                        "columns": camp.STATUS_COLUMNS, "rows": rows})
        for name in doemod.names(self.book):
            row, rows, done = doemod.status_rows(self.book, name)
            out.append({"kind": "design", "name": name,
                        "command": row.get("command", ""),
                        "progress": "%d of %d points measured"
                        % (done, len(rows)),
                        "done": str(done), "total": str(len(rows)),
                        "columns": doemod.STATUS_COLUMNS, "rows": rows})
        # a study of two designs or more (QD-070): its runs side by side
        studies = []
        for name, names in studymod.studies(self.book):
            if len(names) < 2:
                continue
            ds = [studymod.Design(self.book, n) for n in names]
            studies.append({
                "name": name, "designs": names,
                "progress": "%d designs, %d of %d points measured" % (
                    len(ds), sum(d.measured for d in ds),
                    sum(len(d.points) for d in ds))})
        return {"groups": out, "studies": studies}

    def study(self, q):
        """Every run of every design of a study, as `qd compare --study`
        lines them up -- filtered (where) and sorted (sort) here -- and a
        response against a factor across the designs (factor, response),
        each design a series with its median at each level."""
        cols = [c.strip() for c in (one(q, "c") or "").split(",")
                if c.strip()]
        # configs that name no response's column: the runs still, and the
        # page asks which column
        # per and group: one group's rows, as `qd compare --study --per
        # --group` gives them (QD-085); a per with no group, its first
        s = studymod.build(self.book, one(q, "study") or "", cols,
                           one(q, "agg") or "median", required=False,
                           per=one(q, "per") or None,
                           group=one(q, "group") or None, first=True)
        t, sub = self.subset(q, s.table)
        out = s.json()
        out.update({"columns": t.columns,
                    "kinds": dict((c, t.kind(c)) for c in t.columns),
                    "total": len(t.rows), "matched": len(sub.rows),
                    "rows": sub.rows})
        # by default the factor the latest design varied first: what the
        # study narrowed down to
        last = [f for f in s.designs[-1].varied if f in s.factors]
        factor = one(q, "factor") or (last or s.factors or [None])[0]
        response = one(q, "response") or \
            (s.responses[0][0] if s.responses else None)
        out["chart"] = studymod.chart(s, sub, factor, response) \
            if factor and response else None
        return out

    def view_of(self, q, name):
        """The group of a design a request asks for (per, group), as
        doemod.view chooses it: (what the picker shows, the Selection)."""
        _, cfg, _ = doemod.load(self.book, name)
        return doemod.view(self.book, name, cfg, one(q, "per") or None,
                           one(q, "group") or None)

    def design(self, q):
        """A design's figures for one response column, as charts want
        them: level means (main effects), cell means (interactions), a
        Pareto of effect sizes -- doemod.effects, every number the page
        draws -- and where doe's own report is, when `qd doe analyze
        --report` has kept one.  Of one group of its drives or hosts (per,
        group: `qd doe analyze --per --group`, QD-085), its points table
        too; per defaults as the terminal's does, group to the first."""
        name = one(q, "name")
        if not name or name not in doemod.names(self.book):
            die("no design %r in this store" % (name or ""))
        _, cfg, _ = doemod.load(self.book, name)
        picked, sel = self.view_of(q, name)
        _, rows, done = doemod.status_rows(self.book, name, sel)
        columns = doemod.response_columns(self.book, name)
        column = one(q, "c")
        if not column:
            # a response is matched by the column it reads (read_iops
            # reads jobs.0.read.iops), else by its name
            wanted = [r.get("column") or r.get("name")
                      for r in cfg.get("responses") or []
                      if isinstance(r, dict)]
            column = next((c for c in wanted if c in columns),
                          columns[0] if columns else None)
        agg = one(q, "agg") or "median"
        out = {"design": name, "columns": columns, "column": column,
               "agg": agg, "report": None,
               "status": {"columns": doemod.STATUS_COLUMNS, "rows": rows,
                          "done": done}}
        out.update(picked)
        if not column:
            return out
        out.update(doemod.effects(self.book, name, column, agg, sel))
        op = (cfg.get("settings") or {}).get("operation") or ""
        code = doemod.coding(cfg, out["factors"])
        out["surface"] = {
            "operation": op, "fit": op in doemod.SURFACES,
            "numeric": [f for f in out["factors"] if code[f][2] is None]}
        # the report `qd doe analyze --per --group --report` keeps for
        # this group
        key = doemod.sel_key(column, sel)
        path = doemod.report_path(self.book, name, key)
        html, plots = doemod.report_files(path)
        if html or plots:
            base = "/doe/" + quote(doemod.report_rel(self.book, name, key))
            out["report"] = {
                "path": storemod.tilde(path),
                "url": base + "/" + html if html else None,
                "plots": [{"name": p, "url": base + "/" + quote(p)}
                          for p in plots]}
        return out

    def surface(self, q):
        """doe's response surface for one response of a design: its model
        and fit, the stationary point and its kind, the best point inside
        the design region and whether it is on the edge, and each factor
        pair's contours of doe's model -- doemod.surface, every number the
        page draws (QD-071).  Of one group (per, group), as /api/design."""
        name = one(q, "name")
        if not name or name not in doemod.names(self.book):
            die("no design %r in this store" % (name or ""))
        picked, sel = self.view_of(q, name)
        out = doemod.surface(self.book, name, one(q, "c") or None,
                             one(q, "agg") or "median", sel=sel)
        out.update(picked)
        return out

    def raw(self, q):
        t = self.table(one(q, "e"), one(q, "t"))
        e = getattr(t, "entry", None)
        host = one(q, "host") or None
        cap = one(q, "capture") or None
        if e is None or not (host or cap):
            die("no raw answers for this")
        if cap and not re.match(r"^c\d+$", cap):
            die("no capture %r" % cap)
        out = {}
        for label, text in e.raw(host=host, pas=one(q, "pass"), capture=cap):
            if label == "stderr":
                out["err"] = text[:1 << 20]
            elif label == "preamble":
                out["pre"] = text[:1 << 20]
            elif "out" not in out:
                out["out"], out["label"] = text[:1 << 20], label
        return out

    def export(self, q):
        t, s = self.subset(q)
        fmt = one(q, "format") or "csv"
        if fmt == "overlay":
            e = getattr(t, "entry", None)
            o = tools.to_overlay(s, e.id if e else None)
            return "%s-%s.tsv" % (e.id if e else "qd", t.name), \
                tablemod.to_results(o)
        if fmt not in tablemod.WRITERS:
            die("unknown format %r" % fmt)
        e = getattr(t, "entry", None)
        ext = {"md": "md", "ndjson": "ndjson", "json": "json",
               "tsv": "tsv"}.get(fmt, "csv")
        return "%s-%s.%s" % (e.id if e else "qd", t.name, ext), \
            tablemod.WRITERS[fmt](s)

    def overlay(self, q):
        t, s = self.subset(q)
        e = getattr(t, "entry", None)
        if e is None:
            die("only a run in the store can be put on the floor plan")
        o = tools.to_overlay(s, e.id)
        name = "overlay.tsv" if t.name == "data" else \
            "overlay-%s.tsv" % re.sub(r"[^\w@-]+", "_", t.name)
        sub = re.sub(r"[^\w@-]+", "_", e.id)
        path = os.path.join(floor_root(), sub, name)
        write_text(path, tablemod.to_results(o))
        url = None
        if self.floor_available():
            url = "/floor/?results=%s" % quote("files/%s/%s" % (sub, name))
            if self.layout:
                url += "&layout=%s" % quote(
                    "files/_layout/" + os.path.basename(self.layout))
            else:
                url += "&build=1"
        return {"file": path, "url": url,
                "samples": len(o.rows),
                "overlays": sorted(set(o.values("test")))}

    # -- the floor-plan viewer ------------------------------------------------

    def floor_root(self):
        try:
            from dcviz.serve import static_root
        except ImportError:
            return None
        try:
            return str(static_root())
        except SystemExit:
            return None

    def floor_available(self):
        return self.floor_root() is not None


def floor_root():
    """qd's overlays, one directory per run: what /floor/files/ serves."""
    return os.path.join(cache_root(), "floor")


def one(q, k):
    v = q.get(k)
    return v[0] if v else None


def need(q, k, what):
    """one(q, K), which this request cannot do without: said so (a 400)
    when it is missing, not a fault of qd's own (QD-095)."""
    v = one(q, k)
    if not v:
        raise QdError("the request names no %s (%s=)" % (what, k))
    return v


def table_json(t):
    return {"columns": t.columns, "rows": t.rows,
            "kinds": dict((c, t.kind(c)) for c in t.columns)}


def safe_join(root, rel):
    """http.server's rule: normalise, then drop every . and .. outright, so
    a path can never climb out of the directory it is served from."""
    rest = posixpath.normpath(unquote(rel))
    words = [w for w in rest.split("/") if w and w not in (".", "..")]
    return os.path.join(root, *words)


def with_store(ref, store):
    """A reference with `@STORE` put on, when a request named the store
    apart (a_store=NAME) and the reference names none of its own."""
    if ref and store and not split_store(ref)[1]:
        return "%s@%s" % (ref, store)
    return ref


def registered_path(name, cfg=None):
    """Where the registered store NAME is, its remote copy fetched when
    due.  Only a registered name -- never a path: no file on the machine
    is read because a request named it."""
    from . import stores
    if not stores.NAME_RE.match(name) or ".." in name:
        die("no store named %r" % name)
    cfg = cfg if cfg is not None else stores.load()
    if name not in cfg["stores"]:
        die("no store named %r: the stores are %s (qd store ls)"
            % (name, ", ".join(sorted(cfg["stores"])) or "none"))
    path = os.path.abspath(os.path.expanduser(cfg["stores"][name]))
    stores.ready(path, name, cfg)
    return path


class StoreApis(object):
    """An Api per named store, made the first time the page picks it: what
    `store=NAME` on a request selects.  Only a registered name -- never a
    path: no file on the machine is read because a request named it."""

    def __init__(self, default):
        self.default = default
        self.apis = {}
        self.lock = threading.Lock()

    def get(self, q):
        from . import stores
        name = one(q, "store")
        if not name:
            # the store this server was started on, a remote's copy
            # fetched when it is due (stores.ready says when)
            stores.ready(self.default.book.root,
                         stores.name_of(self.default.book.root))
            return self.default
        path = registered_path(name)
        if path == self.default.book.root:
            return self.default
        with self.lock:
            api = self.apis.get(name)
            if api is None or api.book.root != path:
                api = self.apis[name] = Api(storemod.Store(path),
                                            self.default.layout)
            return api

    def listing(self):
        """The named stores, which is active, and which this server was
        started on: what the page's store picker offers."""
        from . import stores
        cfg = stores.load()
        here = self.default.book.root
        out = []
        for name in sorted(cfg["stores"]):
            path = os.path.abspath(cfg["stores"][name])
            spec = stores.remote_spec(name, cfg)
            out.append({"name": name, "path": spec or storemod.tilde(path),
                        "remote": stores.remote_host(spec) if spec else None,
                        "fetched": stores.ago(stores.copy_age(path))
                        if spec else None,
                        "runs": stores.run_count(path),
                        "active": name == cfg.get("active"),
                        "here": path == here})
        return {"stores": out, "active": cfg.get("active"),
                "here": stores.name_of(here, cfg),
                "here_path": storemod.tilde(here)}


ROUTES = {"/api/entries": "entries", "/api/entry": "entry_info",
          "/api/rows": "rows", "/api/column": "column",
          "/api/group": "group", "/api/pivot": "pivot",
          "/api/trend": "trend", "/api/diff": "diff", "/api/raw": "raw",
          "/api/overlay": "overlay", "/api/compare": "compare",
          "/api/groups": "groups", "/api/join": "join",
          "/api/design": "design", "/api/surface": "surface",
          "/api/study": "study"}


LOOPBACK = ("127.0.0.1", "localhost", "::1")

# the endpoints that change anything on this machine: refused beyond it
# unless the server was started with --allow-writes
WRITES = ("/api/overlay",)

COOKIE = "qd_web_token"
MIN_TOKEN = 16
TOKEN_IN_URL = re.compile(r"([?&]token=)[^&\s\"]*")


def redact(text):
    """A request line with any ?token= value taken out: the token is never
    logged."""
    return TOKEN_IN_URL.sub(r"\1-", text)


def new_token():
    import secrets
    return secrets.token_urlsafe(24)


def read_token(token=None, token_file=None):
    """The token asked for -- a file's first line, or QD_WEB_TOKEN's value --
    or None.  Too short to resist guessing is refused."""
    if token_file:
        try:
            with open(token_file) as fh:
                token = fh.readline()
        except (IOError, OSError) as exc:
            die("cannot read the token file %s: %s"
                % (token_file, exc.strerror or exc))
        token = token.strip()
        if not token:
            die("the token file %s is empty" % token_file)
    if token is None:
        return None
    token = token.strip()
    if len(token) < MIN_TOKEN or re.search(r"[\s;,\"\\]", token) \
            or any(ord(c) < 33 or ord(c) > 126 for c in token):
        die("a qd web token needs at least %d characters, printable ASCII "
            "with no spaces, quotes, commas, semicolons or backslashes "
            "(leave it unset and one is made)" % MIN_TOKEN)
    return token


def tls_context(cert, key=None):
    if key and not cert:
        die("--tls-key needs --tls-cert")
    if not cert:
        return None
    for f in (cert, key):
        if f and not os.path.isfile(f):
            die("no such file: %s" % f)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.options |= getattr(ssl, "OP_NO_TLSv1", 0) | \
        getattr(ssl, "OP_NO_TLSv1_1", 0)
    try:
        ctx.load_cert_chain(cert, key or None)
    except (ssl.SSLError, OSError, ValueError) as exc:
        die("cannot use %s%s for TLS: %s"
            % (cert, " and %s" % key if key else "", exc))
    return ctx


class Handler(BaseHTTPRequestHandler):
    api = None
    apis = None
    quiet = False
    loopback = True
    token = None
    writes = True
    tls = False
    timeout = 60
    server_version = "quarterdeck/" + VERSION

    def host_ok(self):
        """Bound to this machine, the server answers only requests made to
        a loopback name: a page elsewhere that points its own name at
        127.0.0.1 (DNS rebinding) is turned away."""
        if not self.loopback:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        else:
            host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return host in LOOPBACK

    def authorised(self, q):
        """Whether the request carries the token, when there is one: as
        Authorization: Bearer, the cookie, or ?token= on the link printed
        at start.  Compared in constant time."""
        if self.token is None:
            return True
        offered = []
        auth = self.headers.get("Authorization") or ""
        if auth[:7].lower() == "bearer ":
            offered.append(auth[7:].strip())
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                offered.append(v.strip())
        offered.extend(q.get("token", []))
        want = self.token.encode("utf-8")
        ok = False
        for t in offered:
            # every offer is compared, so the time taken says nothing
            ok = hmac.compare_digest(t.encode("utf-8", "replace"), want) or ok
        return ok

    def cookie(self):
        return "%s=%s; Path=/; HttpOnly; SameSite=Strict%s" % (
            COOKIE, self.token, "; Secure" if self.tls else "")

    def log_message(self, fmt, *args):
        if not self.quiet:
            sys.stderr.write("%s web: %s\n"
                             % (PROG, redact(fmt % args)))

    def send(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, code, obj):
        self.send(code, json.dumps(_clean(obj), default=str,
                                   allow_nan=False), "application/json")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.host_ok():
            self.send_json(403, {"error": "this server answers requests "
                                 "to 127.0.0.1 or localhost only"})
            return
        # "//name/..." is a path, never a host: 3.12's http.server collapses
        # the slashes itself, and older ones let urlparse take the name for
        # a host; collapsed here, every Python routes it alike
        raw = self.path
        if raw.startswith("//"):
            raw = "/" + raw.lstrip("/")
        url = urlparse(raw)
        path = url.path
        q = parse_qs(url.query, keep_blank_values=True)
        if not self.authorised(q):
            if path.startswith("/api/"):
                self.send_json(401, {"error": "this server needs its token: "
                                     "open the link qd web printed"})
            else:
                self.send(401, "This qd web needs its token: open the link "
                          "qd web printed when it started (it ends in "
                          "?token=...).\n", "text/plain; charset=utf-8")
            return
        if self.token is not None and "token" in q:
            # the link printed at start: keep the token in a cookie and
            # take it out of the address bar and the history
            rest = [(k, v) for k, v in parse_qsl(url.query, True)
                    if k != "token"]
            if not path.startswith("/api/"):
                # one leading slash: "//host" would send the browser away
                where = "/" + path.lstrip("/") + \
                    ("?" + urlencode(rest) if rest else "")
                self.send(303, "", "text/plain", {
                    "Location": where, "Set-Cookie": self.cookie()})
                return
            del q["token"]
        if path in WRITES and not self.writes:
            self.send_json(403, {"error": "this server is read-only beyond "
                                 "this machine: start qd web with "
                                 "--allow-writes to let %s write" % path})
            return
        try:
            if path == "/api/stores":
                self.send_json(200, self.apis.listing())
            elif path in ROUTES:
                api = self.apis.get(q)
                with api.lock:
                    api.book.refresh()
                    obj = getattr(api, ROUTES[path])(q)
                self.send_json(200, obj)
            elif path == "/api/export":
                api = self.apis.get(q)
                with api.lock:
                    api.book.refresh()
                    name, text = api.export(q)
                self.send(200, text, "text/plain; charset=utf-8", {
                    "Content-Disposition": 'attachment; filename="%s"'
                    % re.sub(r'[^\w.@-]', "_", name)})
            elif path.startswith("/doe/"):
                self.doe_report(path[len("/doe"):])
            elif path == "/floor" or path.startswith("/floor/"):
                self.floor(path[len("/floor"):] or "/")
            elif path.startswith("/api/"):
                self.send_json(404, {"error": "no such endpoint: %s" % path})
            else:
                self.static(STATIC, path)
        except QdError as exc:
            self.send_json(400, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.send_json(400, {"error": "bad request: %s" % exc})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # pylint: disable=broad-except
            # a fault of qd's own: the page is told so (it had no answer
            # at all, QD-095), and the traceback is kept where the person
            # running qd web sees it, to report
            sys.stderr.write("%s web: %s failed:\n%s" % (
                PROG, path, traceback.format_exc()))
            try:
                self.send_json(500, {"error": "qd web failed on this "
                                     "request (%s: %s); the traceback is "
                                     "where qd web is running"
                                     % (type(exc).__name__, exc)})
            except (BrokenPipeError, ConnectionResetError):
                pass

    def static(self, root, path):
        if path.endswith("/"):
            path += "index.html"
        f = safe_join(root, path)
        if not os.path.isfile(f):
            self.send(404, "not found\n", "text/plain")
            return
        ext = os.path.splitext(f)[1].lower()
        with open(f, "rb") as fh:
            body = fh.read()
        self.send(200, body, TYPES.get(ext, "application/octet-stream"))

    def doe_report(self, rest):
        """doe's reports and plots, from qd's cache only (what `qd doe
        analyze --report` keeps there).  Its own page, in a sandbox: what
        a report holds can neither run as this page nor read its API."""
        f = safe_join(doemod.report_root(), rest)
        ext = os.path.splitext(f)[1].lower()
        if ext not in (".html", ".png") or not os.path.isfile(f):
            self.send(404, "not found\n", "text/plain")
            return
        with open(f, "rb") as fh:
            body = fh.read()
        self.send(200, body, TYPES[ext], {
            "Content-Security-Policy": "sandbox allow-scripts"})

    def floor(self, rest):
        root = self.api.floor_root()
        if rest == "/files" or rest.startswith("/files/"):
            sub = rest[len("/files"):]
            lay = self.api.layout
            if lay and sub.startswith("/_layout/"):
                if os.path.basename(sub) == os.path.basename(lay):
                    self.static(os.path.dirname(os.path.abspath(lay)),
                                "/" + os.path.basename(lay))
                    return
                self.send(404, "not found\n", "text/plain")
                return
            self.static(floor_root(), sub)
            return
        if root is None:
            self.send(404, "the floor-plan viewer is not installed here: "
                      "pip install datacenter-layout-viewer\n", "text/plain")
            return
        if rest == "/":
            rest = "/index.html"
        self.static(root, rest)


def _clean(obj):
    """inf and nan are not JSON; a robust z of infinity goes out as null."""
    if isinstance(obj, float) and (obj != obj or obj in (float("inf"),
                                                         float("-inf"))):
        return None
    if isinstance(obj, dict):
        return dict((k, _clean(v)) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def free_port(host, port):
    """The port asked for, or the next one free above it -- dcviz's rule."""
    for candidate in range(port, port + 20):
        s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        try:
            s.bind((host, candidate))
        except OSError:
            continue
        finally:
            s.close()
        return candidate
    die("no free port in %d..%d" % (port, port + 19))


def serve(book, host="127.0.0.1", port=8100, layout=None, open_browser=True,
          quiet=False, ready=None, token=None, token_file=None,
          tls_cert=None, tls_key=None, allow_writes=False):
    if not os.path.isfile(os.path.join(STATIC, "index.html")):
        die("this install is missing its web page (%s)" % STATIC)
    if layout and not os.path.isfile(layout):
        die("no such layout: %s" % layout)
    loopback = host in LOOPBACK
    token = read_token(token, token_file)
    made = False
    if token is None and not loopback:
        # beyond this machine a token is not optional: one is made
        token, made = new_token(), True
    ctx = tls_context(tls_cert, tls_key)
    api = Api(book, layout)

    class Bound(Handler):
        pass

    Bound.api = api
    Bound.apis = StoreApis(api)
    Bound.quiet = quiet
    Bound.loopback = loopback
    Bound.token = token
    Bound.writes = loopback or allow_writes
    Bound.tls = ctx is not None
    port = free_port(host, port)
    httpd = ThreadingServer((host, port), Bound)
    if ctx is not None:
        # the handshake happens on the first read, in the request's own
        # thread, so one slow client cannot hold up the rest
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True,
                                       do_handshake_on_connect=False)
    shown = "[%s]" % host if ":" in host else host
    url = "%s://%s:%d/" % ("https" if ctx else "http", shown, port)
    # the link that carries the token: printed once, only when it was made
    # here (a token given is the giver's to hand out, and never printed)
    link = url + "?token=" + token if made else url
    sys.stderr.write("%s web: the store in %s\n" % (PROG, book.shown()))
    if api.floor_available():
        sys.stderr.write("%s web: the floor-plan viewer is at %sfloor/\n"
                         % (PROG, url))
    sys.stderr.write("%s web: %s   (Ctrl+C to stop)\n" % (PROG, link))
    if not loopback:
        sys.stderr.write("%s web: listening beyond this machine: anyone who "
                         "can reach %s:%d and has the token can read the "
                         "store\n" % (PROG, host, port))
        if ctx is None:
            sys.stderr.write("%s web: WARNING: no TLS -- the token and every "
                             "figure cross the network in the clear; give "
                             "--tls-cert and --tls-key, or use ssh -L\n"
                             % PROG)
        sys.stderr.write("%s web: %s\n" % (PROG, "writes allowed "
                         "(--allow-writes): the Floor plan button writes "
                         "into qd's cache" if allow_writes else "read-only: "
                         "the Floor plan button is refused (--allow-writes "
                         "lets it write into qd's cache)"))
    elif token is not None:
        sys.stderr.write("%s web: the token is required: open %s?token=... "
                         "with the one you gave\n" % (PROG, url))
    if ready is not None:
        ready(link)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, (link,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\n")
    finally:
        httpd.server_close()
    return 0
