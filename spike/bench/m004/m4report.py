#!/usr/bin/env python3
"""Tables from m4measure.py's output, one section per candidate.

  m4report.py DIR [DIR ...]       (each DIR: result.json and launcher.jsonl)
  m4report.py --json DIR ...      the same numbers as JSON

Smoothness comes from each slice's own "frames" records (app-side frame
times, not presentation), taken from the phase they were logged in:
focus moves from the animating CPU window and the browsing run, the dim
fade from the Home check, the attract loop from the untouched library. The
records are 3 s summaries, so p95 and p99 here are the median and worst of
the records' own percentiles, not percentiles of the pooled frames.
"""

import json
import os
import statistics
import sys


def load(d):
    with open(os.path.join(d, "result.json")) as f:
        res = json.load(f)
    recs = []
    path = os.path.join(d, "launcher.jsonl")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
    return res, recs


def in_window(recs, w, slack=4.0):
    return [r for r in recs if r.get("kind") == "frames" and w[0] <= r.get("t", 0) <= w[1] + slack]


def norm(cand, r, want):
    """The part of a frames record that covers animation `want` (focus,
    dim, attract), as {n, p50, p95, p99, max, dropped}, or None."""
    if cand in ("a", "a2"):
        tag = {"dim": "fade"}.get(want, want)
        s = (r.get("by") or {}).get(tag)
        if not s:
            return None
        return {"n": s["n"], "p50": s["p50_ms"], "p95": s["p95_ms"], "p99": s["p99_ms"], "max": s["max_ms"],
                "dropped": s["dropped"]}
    if cand in ("b", "q"):  # Q, the Qt launcher, logs as B did
        anims = r.get("anims") or []
        if want == "attract":
            if anims != ["attract"]:
                return None
            return {"n": r["n"], "p50": r["p50_ms"], "p95": r["p95_ms"], "p99": r["p99_ms"], "max": r["max_ms"],
                    "dropped": r["dropped"]}
        if want not in anims or not r.get("ui_n"):
            return None
        # ui_*: only the stretches where something besides attract moved.
        return {"n": r["ui_n"], "p50": None, "p95": r["ui_p95_ms"], "p99": None, "max": r["ui_max_ms"],
                "dropped": r["ui_dropped"]}
    if cand == "c":
        if r.get("tag") != want:
            return None
        return {"n": r["n"], "p50": r["p50"], "p95": r["p95"], "p99": r["p99"], "max": r["max"],
                "dropped": r["dropped"]}
    return None


def smooth(cand, recs, windows, want):
    rows = []
    for w in windows:
        if not w:
            continue
        for r in in_window(recs, w):
            x = norm(cand, r, want)
            if x and x["n"]:
                rows.append(x)
    if not rows:
        return None
    p95 = [x["p95"] for x in rows if x["p95"] is not None]
    p99 = [x["p99"] for x in rows if x["p99"] is not None]
    mx = [x["max"] for x in rows if x["max"] is not None]
    n = sum(x["n"] for x in rows)
    dropped = sum(x["dropped"] for x in rows)
    return {"records": len(rows), "frames": n, "dropped": dropped,
            "dropped_per_100": round(100 * dropped / n, 1) if n else None,
            "records_with_drops": sum(1 for x in rows if x["dropped"]),
            "p95_median": round(statistics.median(p95), 2) if p95 else None,
            "p95_worst": max(p95) if p95 else None,
            "p99_worst": max(p99) if p99 else None,
            "max_worst": max(mx) if mx else None}


def summarize(d):
    res, recs = load(d)
    cand = res["candidate"]
    ph = res.get("phases", {})
    cpu = res.get("cpu", {})
    out = {"candidate": cand, "dir": d, "errors": res.get("errors", [])}
    out["start"] = {k: v for k, v in (res.get("start") or {}).items() if k not in ("kill", "cold")}
    for label in ("mem_rest", "mem_after_browse"):
        m = res.get(label)
        if m:
            out[label] = {k: v for k, v in m.items() if k != "snapshots"}
    out["cpu"] = {k: {kk: vv for kk, vv in v.items() if kk not in ("t",)} for k, v in cpu.items()}
    out["home"] = {"bench": (res.get("home") or {}).get("metrics"),
                   "passed": (res.get("home") or {}).get("passed"),
                   "from_logs": {k: v for k, v in ((res.get("home") or {}).get("from_logs") or {}).items()
                                 if k != "cycles"}}
    out["games"] = (res.get("games") or {}).get("summary")
    out["smooth"] = {
        "focus (library, 0.5 s apart)": smooth(cand, recs, [ph.get("cpu_animating")], "focus"),
        "focus (5 min browsing)": smooth(cand, recs, [ph.get("browse")], "focus"),
        "dim": smooth(cand, recs, [ph.get("home")], "dim"),
        "attract": smooth(cand, recs, [(cpu.get("library_rest") or {}).get("t")], "attract"),
    }
    out["browse"] = res.get("browse")
    out["env"] = res.get("env")
    return out


def f(v, scale=1.0, nd=1):
    if v is None:
        return "-"
    if isinstance(v, list):
        return "[" + ", ".join(f(x, scale, nd) for x in v) + "]"
    return f"{v * scale:.{nd}f}"


def markdown(s):
    L = [f"## {s['candidate']}", ""]
    st = s["start"]
    if st:
        L += ["| Start | median | range |", "|---|---|---|",
              f"| kill -9 to {st.get('first_kind')} (s) | {f(st.get('kill_to_first_s_median'), nd=3)} | "
              f"{f(st.get('kill_to_first_s_range'), nd=3)} |",
              f"| of which exec to {st.get('first_kind')} (s) | {f(st.get('kill_exec_to_first_s_median'), nd=3)} | "
              f"{f(st.get('kill_exec_to_first_s_range'), nd=3)} |",
              f"| cold-ish start to {st.get('first_kind')} (s) | {f(st.get('cold_to_first_s_median'), nd=3)} | "
              f"{f(st.get('cold_to_first_s_range'), nd=3)} |", ""]
    rows = []
    for label in ("mem_rest", "mem_after_browse"):
        m = s.get(label)
        if not m:
            continue
        k = 1 / 1024
        rows.append(f"| {label} | {m['processes']} | {f(m['rss_kb'], k)} | {f(m['pss_kb'], k)} {f(m['pss_kb_range'], k)} | "
                    f"{f(m['pss_anon_kb'], k)} | {f(m['pss_file_kb'], k)} | {f(m.get('gpu_total_memory_kb'), k)} | "
                    f"{f(m.get('gpu_resident_memory_kb'), k)} | {f(m.get('gpu_shared_memory_kb'), k)} |")
    if rows:
        L += ["| Memory (MB) | procs | RSS | PSS [range] | PSS anon | PSS file | GPU total | GPU resident | GPU shared |",
              "|---|---|---|---|---|---|---|---|---|"] + rows + [""]
    if s["cpu"]:
        L += ["| CPU, 30 s | % of a core [10 s splits] | wakeups/s [splits] | nonvol/s | GPU busy % | labwc % core | labwc GPU % | system % all cores |",
              "|---|---|---|---|---|---|---|---|"]
        for k in ("library_rest", "animating", "static_page", "hidden_probe"):
            c = s["cpu"].get(k)
            if not c:
                continue
            lw = c.get("labwc") or {}
            L.append(f"| {k} | {f(c['cpu_pct_of_core'], nd=2)} {f(c.get('cpu_pct_of_core_splits'), nd=2)} | "
                     f"{f(c['wakeups_per_s'])} {f(c.get('wakeups_per_s_splits'))} | {f(c['nonvoluntary_per_s'])} | "
                     f"{f(c['gpu_busy_pct'], nd=2)} | {f(lw.get('cpu_pct_of_core'), nd=2)} | {f(lw.get('gpu_busy_pct'), nd=2)} | "
                     f"{f(c.get('system_busy_pct_of_all_cores'), nd=2)} |")
        if s["cpu"].get("hidden_probe", {}).get("probe_fps") is not None:
            L.append(f"\nprobe at vsync while hidden: {s['cpu']['hidden_probe']['probe_fps']} fps")
        L.append("")
    if s["games"]:
        L += ["| Uncapped game | hidden fps median [range] | stopped fps median [range] | cost % | launcher % core while hidden | wakeups/s |",
              "|---|---|---|---|---|---|"]
        for cart, g in s["games"].items():
            L.append(f"| {cart} | {f(g.get('hidden_fps_median'))} {f(g.get('hidden_fps_range'))} | "
                     f"{f(g.get('stopped_fps_median'))} {f(g.get('stopped_fps_range'))} | {f(g.get('cost_pct'), nd=2)} | "
                     f"{f(g.get('launcher_cpu_pct_of_core_hidden_median'), nd=3)} | {f(g.get('launcher_wakeups_per_s_hidden_median'))} |")
        L.append("")
    L += ["| Smoothness (ms) | records | frames | dropped (per 100) | records w/ drops | p95 median | p95 worst | p99 worst | max |",
          "|---|---|---|---|---|---|---|---|---|"]
    for k, v in s["smooth"].items():
        if v:
            L.append(f"| {k} | {v['records']} | {v['frames']} | {v['dropped']} ({v['dropped_per_100']}) | {v['records_with_drops']} | "
                     f"{f(v['p95_median'], nd=2)} | {f(v['p95_worst'], nd=2)} | {f(v['p99_worst'], nd=2)} | {f(v['max_worst'], nd=2)} |")
        else:
            L.append(f"| {k} | no records | | | | | | | |")
    L.append("")
    h = s["home"]
    b = h.get("bench") or {}
    fl = h.get("from_logs") or {}
    L += ["| Home | value |", "|---|---|",
          f"| bench home_to_menu_painted p95 (ms) | {b.get('home_to_menu_painted_ms_p95')} |",
          f"| bench resume_to_game_frame p50 / p95 (ms) | {b.get('resume_to_game_frame_ms_p50')} / {b.get('resume_to_game_frame_ms_p95')} |",
          f"| bench frames while paused, focus followed, passed | {b.get('frames_rendered_while_paused')}, {b.get('focus_followed')}, {h.get('passed')} |",
          f"| logs: input Home -> painted, median [range] p95 (ms) | {f(fl.get('home_to_painted_s_median'), 1000)} "
          f"{f(fl.get('home_to_painted_s_range'), 1000)} {f(fl.get('home_to_painted_s_p95'), 1000)} |",
          f"| logs: input confirm -> game frame, median [range] p95 (ms) | {f(fl.get('resume_to_frame_s_median'), 1000)} "
          f"{f(fl.get('resume_to_frame_s_range'), 1000)} {f(fl.get('resume_to_frame_s_p95'), 1000)} |", ""]
    if s["browse"]:
        L.append(f"browsing: {json.dumps(s['browse'])}")
    if s["errors"]:
        L.append("errors: " + "; ".join(f"{e['phase']}: {e['error']}" for e in s["errors"]))
    L.append(f"env: {json.dumps(s['env'])}")
    return "\n".join(L) + "\n"


def main():
    args = sys.argv[1:]
    as_json = "--json" in args
    dirs = [a for a in args if a != "--json"]
    sums = [summarize(d) for d in dirs]
    if as_json:
        print(json.dumps(sums, indent=1))
    else:
        print("\n".join(markdown(s) for s in sums))


if __name__ == "__main__":
    main()
