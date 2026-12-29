"""Turn measured results into the chart the site embeds.

Hand-rolled SVG on purpose: the numbers come from results/*.json, the layout is
deterministic, and there is no matplotlib install to drift. Re-running this after
a new ladder run regenerates the same picture from the new numbers.

Usage:
  python scripts/plot.py --summary results/ladder-summary.json --out ../site/loop-budget-measured.svg
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

W, H = 1000, 430
BG, INK, MUTED, CYAN, AMBER, GREEN = "#0b1020", "#f8fafc", "#94a3b8", "#22d3ee", "#fbbf24", "#34d399"


def panel(x: int, y: int, w: int, h: int) -> str:
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#0f172a" stroke="#1e293b"/>'


def axis(x: int, y: int, w: int, h: int) -> str:
    return (
        f'<line x1="{x}" y1="{y + h}" x2="{x + w}" y2="{y + h}" stroke="#334155"/>'
        f'<line x1="{x}" y1="{y}" x2="{x}" y2="{y + h}" stroke="#334155"/>'
    )


def gridlines(x: int, y: int, w: int, h: int, steps: int = 4) -> str:
    out = []
    for i in range(1, steps + 1):
        gy = y + h - h * i / steps
        out.append(f'<line x1="{x}" y1="{gy:.1f}" x2="{x + w}" y2="{gy:.1f}" stroke="#1e293b" stroke-dasharray="3 5"/>')
    return "".join(out)


def chart(
    rows: list[dict],
    *,
    key: str,
    title: str,
    subtitle: str,
    x: int,
    y: int,
    w: int,
    h: int,
    lo: float,
    hi: float,
    fmt: str,
    color: str,
    log_scale: bool = False,
) -> str:
    import math

    def scale(v: float) -> float:
        v = max(lo, min(hi, v))
        if log_scale:
            return h * (math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
        return h * (v - lo) / (hi - lo)

    parts = [panel(x - 16, y - 30, w + 40, h + 74)]
    parts.append(f'<text x="{x - 4}" y="{y - 10}" font-size="11.5" font-weight="700" fill="{INK}">{title}</text>')
    parts.append(f'<text x="{x - 4}" y="{y + 4}" font-size="8.6" fill="{MUTED}">{subtitle}</text>')
    parts.append(axis(x, y + 14, w, h))
    parts.append(gridlines(x, y + 14, w, h))

    pts = []
    for i, row in enumerate(rows):
        px = x + (w * (i + 0.5) / len(rows)) if len(rows) > 1 else x + w / 2
        value = float(row[key])
        py = y + 14 + h - scale(value)
        pts.append((px, py, value, row["loops"]))

    if len(pts) > 1:
        path = " ".join(f"{p[0]:.1f},{p[1]:.1f}" for p in pts)
        parts.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2"/>')

    for px, py, value, k in pts:
        parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{color}"/>')
        parts.append(
            f'<text x="{px:.1f}" y="{py - 10:.1f}" font-size="9.6" font-weight="700" fill="{INK}" text-anchor="middle">{fmt.format(value)}</text>'
        )
        parts.append(
            f'<text x="{px:.1f}" y="{y + 14 + h + 16:.1f}" font-size="9" fill="{MUTED}" text-anchor="middle">k={k}</text>'
        )
    return "".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", default=str(ROOT / "results/ladder-summary.json"))
    ap.add_argument("--out", default=str(ROOT / "results/ladder-chart.svg"))
    args = ap.parse_args()

    rows = json.loads(Path(args.summary).read_text())
    rows = sorted(rows, key=lambda r: r["loops"])
    if not rows:
        raise SystemExit("no rows in summary")

    acc_hi = max(1.0, max(r["accuracy"] for r in rows) * 1.15)
    tps_hi = max(r["mean_decode_tps"] for r in rows) * 1.3
    cost_hi = max(r["cost_vs_loop1"] for r in rows) * 1.25

    pieces = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" aria-labelledby="lbChartTitle lbChartDesc">',
        '<title id="lbChartTitle">loop-budget — the ladder, measured on a two-core CPU</title>',
        '<desc id="lbChartDesc">Three charts from the same run: accuracy over the eval set by loop count, mean decode throughput by loop count, and cost per solved task relative to one loop. Generated from results/ladder-summary.json.</desc>',
        f'<rect x="0" y="0" width="{W}" height="{H}" rx="16" fill="{BG}" stroke="#1e293b"/>',
        f'<text x="28" y="34" font-size="19" font-weight="700" fill="{INK}">the ladder, measured</text>',
        f'<text x="28" y="54" font-size="11" fill="{MUTED}">same 24 items · same checkpoint · same two cores · only the loop count changes</text>',
        chart(rows, key="accuracy", title="accuracy on the eval set", subtitle="deterministic graders, no judge model",
              x=56, y=110, w=248, h=190, lo=0.0, hi=acc_hi, fmt="{:.3f}", color=GREEN),
        chart(rows, key="mean_decode_tps", title="decode throughput", subtitle="tokens per second, mean over items",
              x=392, y=110, w=248, h=190, lo=0.0, hi=tps_hi, fmt="{:.2f}", color=CYAN),
        chart(rows, key="cost_vs_loop1", title="cost per solved task", subtitle="relative to one loop; lower is better",
              x=728, y=110, w=210, h=190, lo=0.0, hi=cost_hi, fmt="{:.2f}×", color=AMBER),
        f'<line x1="28" y1="{H - 52}" x2="{W - 28}" y2="{H - 52}" stroke="#1e293b"/>',
        f'<text x="28" y="{H - 32}" font-size="8.8" fill="{MUTED}">cost per solved task = total wall-clock seconds for all attempts / items solved. The CPU analogue of dollars per solved task.</text>',
        f'<text x="{W - 28}" y="{H - 32}" font-size="8.8" fill="{CYAN}" text-anchor="end">generated from measured results</text>',
        "</svg>",
    ]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text("\n".join(pieces) + "\n")
    print(f"wrote {args.out} from {len(rows)} loop settings")


if __name__ == "__main__":
    main()
