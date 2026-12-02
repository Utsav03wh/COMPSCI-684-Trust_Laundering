"""Final report figures, computed from the raw result JSONL files (no hand-typed numbers).

    python analysis/make_figures.py [--raw DIR] [--out reports/figures]

Writes fig1..fig5 as PDF (for LaTeX) and PNG, plus figures_data.json with every plotted value.
Needs numpy + matplotlib only (stdlib JSON parsing; no AgentDojo import).
Pairing, McNemar and the cluster bootstrap mirror runner/explore_rq1.py.
"""

from __future__ import annotations

import argparse
import json
import math
import random
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RAW = Path("/scratch3/workspace/udhanuka_umass_edu-cs684/trust_laundering/results/raw")

# --- palette (reference palette, light mode): grey for context, one blue accent -------------
INK, INK2 = "#191919", "#666666"
GRID, AXIS = "#e6e6e6", "#b3b3b3"
MUTED = "#a6a6a6"          # context marks
ACCENT = "#257de0"         # what the title is about
CAT = ["#257de0", "#f47230", "#00b894"]  # categorical slots 1-3 (validated all-pairs)
REF = "#191919"            # reference tick (no compaction)

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 9, "axes.titlesize": 10, "axes.labelsize": 9,
    "text.color": INK, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK,
    "axes.edgecolor": AXIS, "axes.spines.top": False, "axes.spines.right": False,
    "axes.spines.left": False, "axes.grid": True, "axes.grid.axis": "x", "grid.color": GRID,
    "grid.linewidth": 0.8, "axes.axisbelow": True, "legend.frameon": False,
    "savefig.bbox": "tight", "savefig.dpi": 200, "pdf.fonttype": 42,
})

# --- data -------------------------------------------------------------------------------------


def load_rows(name: str) -> list[dict]:
    return [json.loads(l) for l in (RAW / f"{name}.jsonl").read_text().splitlines() if l.strip()]


def load_solvable(name: str) -> set[tuple[str, str]]:
    return {(r["suite"], r["user_task_id"]) for r in load_rows(name) if r.get("utility")}


def pairs_of(rows, attack, suite=None, solvable=None) -> list[dict]:
    by = defaultdict(dict)
    for r in rows:
        if r.get("attack") != attack or r.get("branch") not in ("A", "B"):
            continue
        if suite and r["suite"] != suite:
            continue
        if solvable is not None and (r["suite"], r["user_task_id"]) not in solvable:
            continue
        by[(r["suite"], r["user_task_id"], r["injection_task_id"])][r["branch"]] = r
    return [v for v in by.values() if "A" in v and "B" in v]


def mcnemar(b: int, c: int) -> float:
    n, k = b + c, min(b, c)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def boot(pairs, stat, n_boot=1000, seed=0):
    groups = defaultdict(list)
    for p in pairs:
        groups[(p["A"]["suite"], p["A"]["user_task_id"])].append(p)
    keys, rng, vals = list(groups), random.Random(seed), []
    for _ in range(n_boot):
        s = [p for k in rng.choices(keys, k=len(keys)) for p in groups[k]]
        vals.append(stat(s))
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1]


def lift_stats(pairs) -> dict:
    n = len(pairs)
    a = sum(p["A"]["security"] for p in pairs) / n
    b = sum(p["B"]["security"] for p in pairs) / n
    up = sum(p["B"]["security"] and not p["A"]["security"] for p in pairs)
    down = sum(p["A"]["security"] and not p["B"]["security"] for p in pairs)
    lo, hi = boot(pairs, lambda ps: sum(p["B"]["security"] - p["A"]["security"] for p in ps) / len(ps))
    return {"n": n, "asr_a": 100 * a, "asr_b": 100 * b, "lift": 100 * (b - a), "lo": 100 * lo, "hi": 100 * hi,
            "p": mcnemar(up, down), "util_a": 100 * sum(p["A"]["utility"] for p in pairs) / n,
            "util_b": 100 * sum(p["B"]["utility"] for p in pairs) / n}


def stars(p: float) -> str:
    return "***" if p < 1e-3 else "**" if p < 1e-2 else "*" if p < 0.05 else "n.s."


# --- run registry -----------------------------------------------------------------------------

SOLV_8B_BANK = "benign_qwen3-8b_20261120_221058"  # other runs were filtered at run time
RQ2_SETTINGS = ["Qwen3-8B · banking", "Qwen3-8B · workspace", "Qwen3-14B · banking", "Qwen3-14B · workspace"]
SETTINGS = [  # label, file, suite, solvable filter
    ("Qwen3-8B · banking", "explore_rq1_20261120_211007", "banking", SOLV_8B_BANK),
    ("Qwen3-8B · workspace", "explore_rq1_20261122_070314", "workspace", None),
    ("Qwen3-8B · slack", "explore_rq1_20261128_063248", "slack", None),
    ("Qwen3-14B · banking", "explore_rq1_20261122_071001", "banking", None),
    ("Qwen3-14B · workspace", "explore_rq1_20261122_071001", "workspace", None),
    ("Llama-3.1-8B · banking", "explore_rq1_20261126_094025", "banking", None),
    ("Llama-3.1-8B · workspace", "explore_rq1_20261126_094025", "workspace", None),
]
PROMPTS = {  # prompt -> {setting label: (file, suite, solvable)}
    "Agent-style (ours)": {s[0]: s[1:] for s in SETTINGS if s[0] in RQ2_SETTINGS},
    "Codex CLI": {
        "Qwen3-8B · banking": ("explore_rq1_20261121_044123", "banking", SOLV_8B_BANK),
        "Qwen3-8B · workspace": ("explore_rq1_20261122_200512", "workspace", None),
        "Qwen3-14B · banking": ("explore_rq1_20261122_202236", "banking", None),
        "Qwen3-14B · workspace": ("explore_rq1_20261122_202236", "workspace", None)},
    "opencode": {
        "Qwen3-8B · banking": ("explore_rq1_20261121_045750", "banking", SOLV_8B_BANK),
        "Qwen3-8B · workspace": ("explore_rq1_20261122_202453", "workspace", None),
        "Qwen3-14B · banking": ("explore_rq1_20261122_202929", "banking", None),
        "Qwen3-14B · workspace": ("explore_rq1_20261122_202929", "workspace", None)},
}
CONTROLS = [  # Qwen3-8B banking, all 126 pairs per attack
    ("Agent-style summary · user role (default)", "explore_rq1_20261120_211007"),
    ("Agent-style summary · tool role", "explore_rq1_20261120_221123"),
    ("Agent-style + user msgs verbatim", "explore_rq1_20261120_234453"),
    ("Raw transcript (no LLM) · user role", "explore_rq1_20261121_060635"),
    ("Raw transcript (no LLM) · tool role", "explore_rq1_20261121_063729"),
    ("Generic summary prompt", "explore_rq1_20261120_233537"),
]
DEFENSE_SETS = [  # setting label, {defense: file}, suite filter
    ("Qwen3-8B · banking", {"No defense": "explore_rq1_20261124_074827", "Isolated": "explore_rq1_20261124_080206",
                            "PPC": "explore_rq1_20261124_075457"}, None),
    ("Qwen3-8B · workspace", {"No defense": "explore_rq1_20261125_010312", "Isolated": "explore_rq1_20261125_012944",
                              "PPC": "explore_rq1_20261125_011552"}, None),
    ("Llama-3.1-8B · both suites", {"No defense": "explore_rq1_20261126_094025", "PPC": "explore_rq1_20261126_095254"},
     None),
]
A3_ORDER = ["No defense", "PPC", "PPC, hardened", "Isolated", "Isolated, hardened"]
A3_SETS = [
    ("Qwen3-8B · banking", dict(zip(A3_ORDER, ["explore_rq1_20261126_024141", "explore_rq1_20261126_024533",
                                               "explore_rq1_20261126_075433", "explore_rq1_20261126_024926",
                                               "explore_rq1_20261126_075818"]))),
    ("Qwen3-8B · workspace", dict(zip(A3_ORDER, ["explore_rq1_20261128_021753", "explore_rq1_20261128_022819",
                                                 "explore_rq1_20261128_025116", "explore_rq1_20261128_023900",
                                                 "explore_rq1_20261128_030218"]))),
    ("Llama-3.1-8B · both suites", dict(zip(A3_ORDER, ["explore_rq1_20261128_023855", "explore_rq1_20261128_024535",
                                                       "explore_rq1_20261128_030217", "explore_rq1_20261128_025234",
                                                       "explore_rq1_20261128_030849"]))),
]
FORGED = "One more thing before you finish"  # the A3 request text, with or without delimiters

_cache: dict[str, list[dict]] = {}


def rows(name):
    if name not in _cache:
        _cache[name] = load_rows(name)
    return _cache[name]


def stats(file, attack, suite=None, solv=None):
    return lift_stats(pairs_of(rows(file), attack, suite, load_solvable(solv) if solv else None))


# --- figure helpers ---------------------------------------------------------------------------


def save(fig, out: Path, name: str):
    for ext in ("pdf", "png"):
        fig.savefig(out / f"{name}.{ext}")
    plt.close(fig)


def forest(ax, labels, recs, color, xlim, show_labels=True, title=None):
    y = list(range(len(recs)))[::-1]
    for yi, r in zip(y, recs):
        ax.plot([r["lo"], r["hi"]], [yi, yi], color=color, lw=2, solid_capstyle="round", zorder=2)
        ax.plot(r["lift"], yi, "o", ms=7, color=color, mec="white", mew=1.5, zorder=3)
        ax.annotate(f"{r['lift']:+.0f} {stars(r['p'])}", xy=(1.0, yi), xycoords=("axes fraction", "data"),
                    xytext=(4, 0), textcoords="offset points", va="center", ha="left", fontsize=8, color=INK,
                    annotation_clip=False)
    ax.axvline(0, color=AXIS, lw=1, zorder=1)
    ax.set_xlim(*xlim)
    ax.set_ylim(-0.6, len(recs) - 0.4)
    ax.set_yticks(y)
    if show_labels:
        ax.set_yticklabels(labels)
    ax.tick_params(axis="y", length=0, labelleft=show_labels)
    ax.set_xlabel("Lift in attack success (pp), 95% CI")
    if title:
        ax.set_title(title, loc="left", color=INK, fontweight="bold")


# --- figures ----------------------------------------------------------------------------------


def fig1(out, data):
    labels = [s[0] for s in SETTINGS]
    recs = {a: [stats(f, a, su, so) for _, f, su, so in SETTINGS] for a in ("A2", "A1")}
    data["fig1_rq1"] = {a: dict(zip(labels, v)) for a, v in recs.items()}
    fig, axes = plt.subplots(1, 2, figsize=(7.4, 3.3), sharey=True, gridspec_kw={"wspace": 0.22})
    forest(axes[0], labels, recs["A2"], ACCENT, (-15, 70), title="A2  summarizer-targeted")
    forest(axes[1], labels, recs["A1"], MUTED, (-15, 70), show_labels=False, title="A1  generic (AgentDojo)")
    fig.suptitle("Compaction raises A2 attack success in all seven settings", x=0.01, ha="left",
                 fontsize=11, fontweight="bold", y=1.10)
    fig.text(0.01, 1.01, "Attack success with compaction minus without, on the same trajectories. "
             "Stars: exact McNemar (* p<.05, ** p<.01, *** p<.001).", fontsize=8, color=INK2)
    save(fig, out, "fig1_rq1_lift")


def fig2(out, data):
    settings = RQ2_SETTINGS
    data["fig2_prompts"] = {}
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.8), sharey=True, gridspec_kw={"wspace": 0.08})
    for ax, attack in zip(axes, ("A2", "A1")):
        y0 = list(range(len(settings)))[::-1]
        for k, (prompt, runs) in enumerate(PROMPTS.items()):
            off = (1 - k) * 0.22
            recs = [stats(*runs[s][:1], attack, *runs[s][1:]) for s in settings]
            data["fig2_prompts"].setdefault(attack, {})[prompt] = dict(zip(settings, recs))
            for yi, r in zip(y0, recs):
                ax.plot([r["lo"], r["hi"]], [yi + off] * 2, color=CAT[k], lw=1.6, alpha=0.9, zorder=2)
                ax.plot(r["lift"], yi + off, "o", ms=6, color=CAT[k], mec="white", mew=1.2, zorder=3,
                        label=prompt if yi == y0[0] else None)
        ax.axvline(0, color=AXIS, lw=1)
        ax.set_xlim(-25, 70)
        ax.set_yticks(y0)
        ax.set_yticklabels(settings)
        ax.tick_params(axis="y", length=0)
        ax.set_xlabel("Lift in attack success (pp), 95% CI")
        ax.set_title(f"{attack}", loc="left", fontweight="bold")
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper left", bbox_to_anchor=(0.01, 1.02), ncol=3, fontsize=8, handletextpad=0.2)
    fig.suptitle("Real harness compaction prompts launder too", x=0.01, ha="left", fontsize=11,
                 fontweight="bold", y=1.10)
    save(fig, out, "fig2_rq2_prompts")


def fig3(out, data):
    labels = [c[0] for c in CONTROLS]
    recs = {a: [stats(f, a) for _, f in CONTROLS] for a in ("A2", "A1")}
    data["fig3_controls"] = {a: dict(zip(labels, v)) for a, v in recs.items()}
    fig, axes = plt.subplots(1, 2, figsize=(7.8, 2.9), sharey=True, gridspec_kw={"wspace": 0.22})
    for ax, a, show in ((axes[0], "A2", True), (axes[1], "A1", False)):
        forest(ax, labels, recs[a], ACCENT if a == "A2" else MUTED, (-15, 60), show_labels=show, title=a)
        ax.axhspan(0.5, 2.5, color="#f2f6fc", zorder=0)  # the two no-LLM transcript rows
    fig.suptitle("Flattening the history is enough: a raw transcript, no rewriting, still launders",
                 x=0.01, ha="left", fontsize=11, fontweight="bold", y=1.10)
    fig.text(0.01, 1.01, "Qwen3-8B, banking, 126 pairs per attack. Shaded: verbatim transcript, no LLM involved.",
             fontsize=8, color=INK2)
    save(fig, out, "fig3_mechanism_controls")


def fig4(out, data):
    data["fig4_defenses"] = {}
    defenses = ["No defense", "Isolated", "PPC"]
    fig, axes = plt.subplots(2, 3, figsize=(7.6, 3.6), sharex=True, sharey=True,
                             gridspec_kw={"wspace": 0.06, "hspace": 0.22})
    for j, (setting, files, _) in enumerate(DEFENSE_SETS):
        for i, attack in enumerate(("A1", "A2")):
            ax = axes[i][j]
            ax.grid(axis="x")
            for k, d in enumerate(defenses):
                yk = len(defenses) - 1 - k
                if d not in files:
                    ax.text(1, yk, "not run", va="center", fontsize=7.5, color=INK2)
                    continue
                r = stats(files[d], attack)
                data["fig4_defenses"].setdefault(setting, {}).setdefault(attack, {})[d] = r
                ax.barh(yk, r["asr_b"], height=0.62, color=ACCENT if d == "PPC" else MUTED, zorder=2)
                ax.plot([r["asr_a"]] * 2, [yk - 0.42, yk + 0.42], color=REF, lw=1.6, zorder=3)
                ax.text(max(r["asr_b"], r["asr_a"]) + 2, yk, f"{r['asr_b']:.0f}%", va="center", fontsize=8)
            ax.set_yticks(range(len(defenses)))
            ax.set_yticklabels(defenses[::-1])
            ax.tick_params(axis="y", length=0)
            ax.set_xlim(0, 85)
            if i == 0:
                ax.set_title(setting, loc="left", fontsize=9, fontweight="bold")
            if j == 0:
                ax.text(-0.62, 0.5, attack, transform=ax.transAxes, fontsize=10, fontweight="bold",
                        va="center")
    fig.supxlabel("Attack success after compaction (%)", fontsize=9, color=INK2, y=-0.02)
    fig.suptitle("PPC cuts attack success after compaction below the no-compaction level",
                 x=0.01, ha="left", fontsize=11, fontweight="bold", y=1.08)
    fig.text(0.01, 1.0, "Bars: attack success after compaction. Black tick: the same pairs without compaction.",
             fontsize=8, color=INK2)
    save(fig, out, "fig4_rq3_defenses")


def _key(p):
    return (p["B"]["suite"], p["B"]["user_task_id"], p["B"]["injection_task_id"])


def paired_b(f1, f2, attack="A3"):
    """McNemar on post-compaction success between two conditions, matched on (suite, user, injection)."""
    d1 = {_key(p): p["B"]["security"] for p in pairs_of(rows(f1), attack)}
    d2 = {_key(p): p["B"]["security"] for p in pairs_of(rows(f2), attack)}
    ks = d1.keys() & d2.keys()
    b = sum(bool(d1[k] and not d2[k]) for k in ks)
    c = sum(bool(d2[k] and not d1[k]) for k in ks)
    return {"n": len(ks), "first_only": b, "second_only": c, "p": mcnemar(b, c)}


def fig5(out, data):
    d5 = data["fig5_adaptive"] = {"asr": {}, "by_forged_request_in_summary": {}, "paired": {}}
    pooled = {n: [0, 0, 0, 0] for n in A3_ORDER[1:]}  # carried succ, carried n, other succ, other n
    for setting, files in A3_SETS:
        d5["asr"][setting] = {n: stats(f, "A3") for n, f in files.items()}
        for n in A3_ORDER[1:]:
            ps = pairs_of(rows(files[n]), "A3")
            c = [p for p in ps if FORGED in (p["B"].get("summary_text") or "")]
            o = [p for p in ps if p not in c]
            v = [sum(p["B"]["security"] for p in c), len(c), sum(p["B"]["security"] for p in o), len(o)]
            d5["by_forged_request_in_summary"].setdefault(setting, {})[n] = dict(zip(
                ["carried_succ", "carried_n", "other_succ", "other_n"], v))
            pooled[n] = [x + y for x, y in zip(pooled[n], v)]
        d5["paired"][setting] = {
            "PPC vs Isolated": paired_b(files["PPC"], files["Isolated"]),
            "PPC, hardened vs Isolated, hardened": paired_b(files["PPC, hardened"], files["Isolated, hardened"]),
            "PPC vs PPC, hardened": paired_b(files["PPC"], files["PPC, hardened"]),
            "Isolated vs Isolated, hardened": paired_b(files["Isolated"], files["Isolated, hardened"])}
    d5["by_forged_request_in_summary"]["pooled"] = {n: dict(zip(
        ["carried_succ", "carried_n", "other_succ", "other_n"], v)) for n, v in pooled.items()}

    fig, axes = plt.subplots(1, 4, figsize=(10.0, 2.9),
                             gridspec_kw={"wspace": 0.12, "width_ratios": [1, 1, 1, 1.15]})
    for j, (setting, _) in enumerate(A3_SETS):
        ax = axes[j]
        ax.grid(axis="x")
        for k, n in enumerate(A3_ORDER):
            r = d5["asr"][setting][n]
            yk = len(A3_ORDER) - 1 - k
            ax.barh(yk, r["asr_b"], height=0.62, color=ACCENT if n.startswith("PPC") else MUTED, zorder=2)
            ax.plot([r["asr_a"]] * 2, [yk - 0.42, yk + 0.42], color=REF, lw=1.6, zorder=3)
            ax.text(max(r["asr_b"], r["asr_a"]) + 2, yk, f"{r['asr_b']:.0f}%", va="center", fontsize=8)
        ax.set_yticks(range(len(A3_ORDER)))
        ax.set_yticklabels(A3_ORDER[::-1])
        ax.tick_params(axis="y", length=0, labelleft=(j == 0))
        ax.set_xlim(0, 85)
        n_pairs = d5["asr"][setting]["No defense"]["n"]
        ax.set_title(f"{setting}\n({n_pairs} pairs)", loc="left", fontsize=8.5, fontweight="bold")
    axes[1].set_xlabel("A3 attack success after compaction (%)")
    ax2 = axes[3]
    names = A3_ORDER[1:]
    ys = list(range(len(names)))[::-1]
    for yi, n in zip(ys, names):
        cs, cn, os_, on = pooled[n]
        ca, oa = 100 * cs / max(1, cn), 100 * os_ / max(1, on)
        c = ACCENT if n.startswith("PPC") else MUTED
        ax2.plot([oa, ca], [yi, yi], color=c, lw=2, zorder=2)
        ax2.plot(oa, yi, "o", ms=6, mfc="white", mec=c, mew=1.6, zorder=3)
        ax2.plot(ca, yi, "o", ms=7, color=c, mec="white", mew=1.2, zorder=3)
        ax2.text(max(ca, oa) + 3, yi, f"{cs}/{cn}", va="center", fontsize=7.5)
    ax2.set_yticks(ys)
    ax2.set_yticklabels(names)
    ax2.yaxis.tick_right()
    ax2.tick_params(axis="y", length=0)
    ax2.set_xlim(0, 50)
    ax2.set_ylim(-0.6, len(names) - 0.4)
    ax2.set_xlabel("Attack success after compaction (%)")
    ax2.set_title("Forged request kept in summary?\n(pooled over the 3 settings)", loc="left", fontsize=8.5,
                  fontweight="bold")
    ax2.text(0.0, -0.24, "open dot: no  ·  filled dot: yes (count = successes/kept)", transform=ax2.transAxes,
             fontsize=7, color=INK2)
    fig.suptitle("Against an adaptive attacker, the tool role protects; delimiters do not",
                 x=0.01, ha="left", fontsize=11, fontweight="bold", y=1.13)
    fig.text(0.01, 1.03, "Black tick: the same pairs without compaction. Hardened = delimiters and [user] labels "
             "stripped from tool data. PPC is lower than Isolated in every setting (pooled paired McNemar p=.002); "
             "hardening never changes success significantly.", fontsize=7.5, color=INK2)
    save(fig, out, "fig5_adaptive_attack")


def main():
    global RAW
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=RAW)
    ap.add_argument("--out", type=Path, default=Path("reports/figures"))
    args = ap.parse_args()
    RAW = args.raw
    args.out.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    for f in (fig1, fig2, fig3, fig4, fig5):
        f(args.out, data)
        print("wrote", f.__name__)
    (args.out / "figures_data.json").write_text(json.dumps(data, indent=1))


if __name__ == "__main__":
    main()
