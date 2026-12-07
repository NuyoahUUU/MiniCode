from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from minicode.evolve.archive import EvolutionArchive
from minicode.evolve.models import ArchiveEntry
from minicode.evolve.selector import ParentSelector
from minicode.memory.store import SQLiteStore


class ComparisonRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    candidate_id: str
    generation: int
    train_score: float
    holdout_score: float | None = None
    primary_metric_label: str
    primary_metric_value: str
    latency_ms: float
    total_tokens: int
    token_cost: str
    harness_spec_hash: str


class GenerationPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    generation: int
    candidate_id: str
    train_score: float
    holdout_score: float | None = None
    best_so_far: float
    latency_ms: float
    total_tokens: int


class ParetoPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_id: str
    generation: int
    cost_x: float
    quality_y: float
    is_pareto: bool
    label: str


class TreeNode(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_id: str
    parent_id: str | None = None
    generation: int
    verdict: str
    train_score: float
    holdout_score: float | None = None
    delta_score: float
    summary: str


class EvolutionReportData(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    benchmark_id: str
    mode: Literal["code", "meta-harness"]
    generated_at: str
    total_candidates: int
    generations_completed: int
    total_tokens: int
    total_token_cost: str
    best_candidate_id: str
    best_harness_spec_hash: str
    best_harness_path: str | None = None
    comparison: tuple[ComparisonRow, ...] = ()
    generation_series: tuple[GenerationPoint, ...] = ()
    pareto_points: tuple[ParetoPoint, ...] = ()
    tree_nodes: tuple[TreeNode, ...] = ()
    x_axis_label: str
    y_axis_label: str


def _parse_json_dict(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _entry_summary(entry: ArchiveEntry) -> str:
    metrics = _parse_json_dict(entry.metrics_json)
    if metrics.get("mutation_summary"):
        return str(metrics["mutation_summary"])
    hyp = _parse_json_dict(entry.hypothesis_json)
    if hyp.get("target_strategy"):
        return str(hyp["target_strategy"])
    if entry.generation == 0:
        return "baseline"
    return f"gen-{entry.generation}"


def _primary_metric_for_entry(
    entry: ArchiveEntry,
    mode: Literal["code", "meta-harness"],
) -> tuple[str, str]:
    metrics = _parse_json_dict(entry.metrics_json)
    if mode == "meta-harness":
        pass_rate = metrics.get("pass_rate")
        if pass_rate is not None:
            return "Pass Rate", f"{float(pass_rate) * 100.0:.1f}%"
        return "Pass Rate", "N/A"
    gain = metrics.get("train_gain_pct")
    if gain is not None:
        return "Makespan Gain", f"{float(gain):+.2f}%"
    return "Score", f"{entry.train_score:.4f}"


def build_evolution_report_data(
    archive: EvolutionArchive,
    run_id: str,
) -> EvolutionReportData:
    entries = archive.list_entries(run_id=run_id)
    if not entries:
        raise ValueError(f"No evolution archive entries found for run_id={run_id!r}")

    entries_sorted = sorted(
        entries,
        key=lambda item: (item.generation, item.created_at, item.candidate_id),
    )
    mode: Literal["code", "meta-harness"] = entries_sorted[0].mode
    benchmark_id = entries_sorted[0].benchmark_id
    cost_metric: Literal["latency_ms", "total_tokens"] = (
        "total_tokens" if mode == "meta-harness" else "latency_ms"
    )

    selector = ParentSelector()
    frontier = selector.pareto_frontier(entries_sorted, cost_metric=cost_metric)
    frontier_ids = {item.candidate_id for item in frontier}

    entry_by_id = {item.candidate_id: item for item in entries_sorted}
    gen0 = next((item for item in entries_sorted if item.generation == 0), entries_sorted[0])
    gen1 = next((item for item in entries_sorted if item.generation == 1), None)
    best = archive.best_entry(run_id) or gen0

    comparison_items: list[tuple[str, ArchiveEntry]] = [("Baseline (Gen 0)", gen0)]
    if gen1 is not None:
        comparison_items.append(("Single-Round (Gen 1)", gen1))
    comparison_items.append(("Best Multi-Gen", best))

    comparison_rows: list[ComparisonRow] = []
    for label, item in comparison_items:
        metric_label, metric_val = _primary_metric_for_entry(item, mode)
        comparison_rows.append(
            ComparisonRow(
                label=label,
                candidate_id=item.candidate_id,
                generation=item.generation,
                train_score=item.train_score,
                holdout_score=item.holdout_score,
                primary_metric_label=metric_label,
                primary_metric_value=metric_val,
                latency_ms=item.latency_ms,
                total_tokens=item.total_tokens,
                token_cost=item.token_cost,
                harness_spec_hash=item.harness_spec_hash,
            )
        )

    best_so_far = 0.0
    gen_series: list[GenerationPoint] = []
    for item in entries_sorted:
        if item.verdict == "VALID":
            best_so_far = max(best_so_far, item.train_score)
        gen_series.append(
            GenerationPoint(
                generation=item.generation,
                candidate_id=item.candidate_id,
                train_score=item.train_score,
                holdout_score=item.holdout_score,
                best_so_far=best_so_far,
                latency_ms=item.latency_ms,
                total_tokens=item.total_tokens,
            )
        )

    pareto_points: list[ParetoPoint] = []
    for item in entries_sorted:
        if item.verdict != "VALID":
            continue
        metrics = _parse_json_dict(item.metrics_json)
        if mode == "meta-harness":
            cost_x = float(item.total_tokens)
            quality_y = float(metrics.get("pass_rate", item.train_score))
        else:
            cost_x = float(item.latency_ms)
            quality_y = float(item.train_score)
        pareto_points.append(
            ParetoPoint(
                candidate_id=item.candidate_id,
                generation=item.generation,
                cost_x=cost_x,
                quality_y=quality_y,
                is_pareto=item.candidate_id in frontier_ids,
                label=f"g{item.generation}",
            )
        )

    tree_nodes: list[TreeNode] = []
    for item in entries_sorted:
        parent = entry_by_id.get(item.parent_id) if item.parent_id else None
        delta = (
            round(item.train_score - parent.train_score, 4)
            if parent is not None
            else 0.0
        )
        tree_nodes.append(
            TreeNode(
                candidate_id=item.candidate_id,
                parent_id=item.parent_id,
                generation=item.generation,
                verdict=item.verdict,
                train_score=item.train_score,
                holdout_score=item.holdout_score,
                delta_score=delta,
                summary=_entry_summary(item),
            )
        )

    best_metrics = _parse_json_dict(best.metrics_json)
    best_harness_path = (
        str(best_metrics["harness_path"])
        if best_metrics.get("harness_path")
        else (best.trace_ref if mode == "meta-harness" and best.trace_ref else None)
    )

    from decimal import Decimal

    total_cost = sum(
        (Decimal(item.token_cost or "0") for item in entries_sorted),
        Decimal("0"),
    )

    return EvolutionReportData(
        run_id=run_id,
        benchmark_id=benchmark_id,
        mode=mode,
        generated_at=datetime.now(timezone.utc).isoformat(),
        total_candidates=len(entries_sorted),
        generations_completed=max(item.generation for item in entries_sorted),
        total_tokens=sum(item.total_tokens for item in entries_sorted),
        total_token_cost=str(total_cost),
        best_candidate_id=best.candidate_id,
        best_harness_spec_hash=best.harness_spec_hash,
        best_harness_path=best_harness_path,
        comparison=tuple(comparison_rows),
        generation_series=tuple(gen_series),
        pareto_points=tuple(pareto_points),
        tree_nodes=tuple(tree_nodes),
        x_axis_label="Total Tokens" if mode == "meta-harness" else "Latency (ms)",
        y_axis_label="Pass Rate" if mode == "meta-harness" else "Train Score",
    )


def render_markdown_report(data: EvolutionReportData) -> str:
    lines: list[str] = [
        f"# MiniCode 进化优化报告 (`{data.run_id}`)",
        "",
        "## 1. 运行概览",
        "",
        f"- **Run ID**: `{data.run_id}`",
        f"- **Benchmark**: `{data.benchmark_id}` (`mode={data.mode}`)",
        f"- **完成代数 / 候选总数**: `{data.generations_completed}` 代 / `{data.total_candidates}` 个候选",
        f"- **累计 Token / 费用**: `{data.total_tokens}` tokens / `${data.total_token_cost}`",
        f"- **最优候选**: `{data.best_candidate_id}` (`harness_spec_hash={data.best_harness_spec_hash[:12]}`)",
    ]
    if data.best_harness_path:
        lines.extend(
            [
                f"- **最优 Harness 快照**: `{data.best_harness_path}`",
                f"- **一键复现命令**: `minicode run \"<task>\" --harness \"{data.best_harness_path}\"`",
            ]
        )

    lines.extend(
        [
            "",
            "## 2. 量化对比总表（Baseline vs 单轮 vs 多代最优）",
            "",
            "| 对比阶段 | 候选 ID | 代数 | Train Score | Holdout Score | 核心指标 | 耗时 (ms) | Tokens | 费用 (USD) |",
            "| --- | --- | --- | ---: | ---: | --- | ---: | ---: | ---: |",
        ]
    )
    for row in data.comparison:
        holdout_str = f"{row.holdout_score:.4f}" if row.holdout_score is not None else "N/A"
        lines.append(
            f"| {row.label} | `{row.candidate_id}` | {row.generation} | "
            f"{row.train_score:.4f} | {holdout_str} | {row.primary_metric_label}: {row.primary_metric_value} | "
            f"{row.latency_ms:.2f} | {row.total_tokens} | ${row.token_cost} |"
        )

    lines.extend(
        [
            "",
            f"## 3. 帕累托前沿（{data.y_axis_label} vs {data.x_axis_label}）",
            "",
            f"| 候选 ID | 代数 | {data.x_axis_label} | {data.y_axis_label} | 非支配前沿 |",
            "| --- | ---: | ---: | ---: | --- |",
        ]
    )
    for pt in data.pareto_points:
        mark = "YES" if pt.is_pareto else "no"
        lines.append(
            f"| `{pt.candidate_id}` | {pt.generation} | {pt.cost_x:.2f} | {pt.quality_y:.4f} | {mark} |"
        )

    lines.extend(
        [
            "",
            "## 4. 进化树（谱系与得分跃迁）",
            "",
        ]
    )
    for node in data.tree_nodes:
        indent = "  " * node.generation
        parent_label = f"`{node.parent_id}` -> " if node.parent_id else ""
        delta_str = f"{node.delta_score:+.4f}" if node.parent_id else "baseline"
        lines.append(
            f"{indent}- [Gen {node.generation}] {parent_label}`{node.candidate_id}` "
            f"(`{node.verdict}`, score={node.train_score:.4f}, Δ={delta_str}): {node.summary}"
        )

    return "\n".join(lines) + "\n"


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _svg_generation_chart(data: EvolutionReportData) -> str:
    width, height = 680, 260
    pad_l, pad_r, pad_t, pad_b = 58, 24, 24, 40
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    pts = data.generation_series
    if not pts:
        return '<svg width="680" height="260" xmlns="http://www.w3.org/2000/svg"></svg>'

    max_gen = max(1, max(p.generation for p in pts))
    scores = [p.train_score for p in pts] + [p.best_so_far for p in pts] + [
        p.holdout_score for p in pts if p.holdout_score is not None
    ]
    y_min = min(scores)
    y_max = max(scores)
    if abs(y_max - y_min) < 1e-6:
        y_min = max(0.0, y_min - 0.1)
        y_max = y_max + 0.1
    else:
        span = y_max - y_min
        y_min = max(0.0, y_min - span * 0.12)
        y_max = y_max + span * 0.12

    def sx(gen: int) -> float:
        return pad_l + (gen / max_gen) * plot_w

    def sy(val: float) -> float:
        return pad_t + (1.0 - (val - y_min) / max(1e-9, y_max - y_min)) * plot_h

    grid_lines: list[str] = []
    for tick_idx in range(5):
        frac = tick_idx / 4.0
        val = y_min + (y_max - y_min) * (1.0 - frac)
        yy = pad_t + frac * plot_h
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{width - pad_r}" y2="{yy:.1f}" '
            f'stroke="#e2e8f0" stroke-dasharray="3,3" />'
            f'<text x="{pad_l - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#64748b">{val:.3f}</text>'
        )

    for p in pts:
        xx = sx(p.generation)
        grid_lines.append(
            f'<text x="{xx:.1f}" y="{height - 14}" text-anchor="middle" '
            f'font-size="11" fill="#64748b">G{p.generation}</text>'
        )

    train_poly = " ".join(f"{sx(p.generation):.1f},{sy(p.train_score):.1f}" for p in pts)
    best_poly = " ".join(f"{sx(p.generation):.1f},{sy(p.best_so_far):.1f}" for p in pts)
    holdout_pts = [p for p in pts if p.holdout_score is not None]
    holdout_poly = " ".join(
        f"{sx(p.generation):.1f},{sy(float(p.holdout_score)):.1f}" for p in holdout_pts
    )

    circles: list[str] = []
    for p in pts:
        circles.append(
            f'<circle cx="{sx(p.generation):.1f}" cy="{sy(p.train_score):.1f}" r="4" fill="#2563eb">'
            f'<title>{_esc(p.candidate_id)} train={p.train_score:.4f}</title></circle>'
        )
    for p in holdout_pts:
        circles.append(
            f'<circle cx="{sx(p.generation):.1f}" cy="{sy(float(p.holdout_score)):.1f}" r="4" fill="#10b981">'
            f'<title>{_esc(p.candidate_id)} holdout={float(p.holdout_score):.4f}</title></circle>'
        )

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">',
        *grid_lines,
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{height - pad_b}" stroke="#94a3b8" />',
        f'<line x1="{pad_l}" y1="{height - pad_b}" x2="{width - pad_r}" y2="{height - pad_b}" stroke="#94a3b8" />',
        f'<polyline fill="none" stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="5,3" points="{best_poly}" />',
        f'<polyline fill="none" stroke="#2563eb" stroke-width="2.5" points="{train_poly}" />',
    ]
    if holdout_poly:
        parts.append(
            f'<polyline fill="none" stroke="#10b981" stroke-width="2.2" points="{holdout_poly}" />'
        )
    parts.extend(circles)
    parts.append(
        '<text x="70" y="16" font-size="11" fill="#2563eb">● Train Score</text>'
        '<text x="165" y="16" font-size="11" fill="#10b981">● Holdout Score</text>'
        '<text x="275" y="16" font-size="11" fill="#64748b">--- Best Envelope</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def _svg_pareto_chart(data: EvolutionReportData) -> str:
    width, height = 680, 260
    pad_l, pad_r, pad_t, pad_b = 64, 28, 24, 42
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    pts = data.pareto_points
    if not pts:
        return (
            f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
            'xmlns="http://www.w3.org/2000/svg">'
            '<text x="340" y="130" text-anchor="middle" fill="#64748b" font-size="13">'
            'No valid candidates for Pareto chart</text></svg>'
        )

    xs = [p.cost_x for p in pts]
    ys = [p.quality_y for p in pts]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    if abs(x_max - x_min) < 1e-6:
        x_min = max(0.0, x_min - 1.0)
        x_max = x_max + 1.0
    else:
        span_x = x_max - x_min
        x_min = max(0.0, x_min - span_x * 0.12)
        x_max = x_max + span_x * 0.12

    if abs(y_max - y_min) < 1e-6:
        y_min = max(0.0, y_min - 0.1)
        y_max = y_max + 0.1
    else:
        span_y = y_max - y_min
        y_min = max(0.0, y_min - span_y * 0.15)
        y_max = y_max + span_y * 0.15

    def sx(val: float) -> float:
        return pad_l + ((val - x_min) / max(1e-9, x_max - x_min)) * plot_w

    def sy(val: float) -> float:
        return pad_t + (1.0 - (val - y_min) / max(1e-9, y_max - y_min)) * plot_h

    pareto_pts = sorted((p for p in pts if p.is_pareto), key=lambda p: (p.cost_x, p.quality_y))
    frontier_poly = " ".join(f"{sx(p.cost_x):.1f},{sy(p.quality_y):.1f}" for p in pareto_pts)

    elements = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{height - pad_b}" stroke="#94a3b8" />',
        f'<line x1="{pad_l}" y1="{height - pad_b}" x2="{width - pad_r}" y2="{height - pad_b}" stroke="#94a3b8" />',
        f'<text x="{width / 2:.1f}" y="{height - 10}" text-anchor="middle" font-size="11" fill="#475569">{_esc(data.x_axis_label)} (lower better)</text>',
        f'<text x="16" y="{height / 2:.1f}" text-anchor="middle" transform="rotate(-90 16 {height / 2:.1f})" font-size="11" fill="#475569">{_esc(data.y_axis_label)} (higher better)</text>',
    ]
    if len(pareto_pts) >= 2:
        elements.append(
            f'<polyline fill="none" stroke="#f97316" stroke-width="2" stroke-dasharray="4,2" points="{frontier_poly}" />'
        )
    for p in pts:
        cx, cy = sx(p.cost_x), sy(p.quality_y)
        color = "#ea580c" if p.is_pareto else "#94a3b8"
        radius = 6 if p.is_pareto else 4.5
        elements.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius}" fill="{color}">'
            f'<title>{_esc(p.candidate_id)} ({_esc(data.x_axis_label)}={p.cost_x:.2f}, {_esc(data.y_axis_label)}={p.quality_y:.4f})</title></circle>'
        )
        if p.is_pareto:
            elements.append(
                f'<text x="{cx + 7:.1f}" y="{cy - 5:.1f}" font-size="10" font-weight="600" fill="#9a3412">{_esc(p.label)}</text>'
            )
    elements.append(
        '<text x="72" y="16" font-size="11" fill="#ea580c">● Pareto Frontier</text>'
        '<text x="195" y="16" font-size="11" fill="#94a3b8">● Dominated Candidate</text>'
    )
    elements.append("</svg>")
    return "\n".join(elements)


def _svg_evolution_tree(data: EvolutionReportData) -> str:
    nodes = data.tree_nodes
    if not nodes:
        return '<svg width="720" height="120" xmlns="http://www.w3.org/2000/svg"></svg>'

    row_h = 56
    width = 760
    height = max(120, len(nodes) * row_h + 30)
    coords: dict[str, tuple[float, float]] = {}
    for idx, node in enumerate(nodes):
        x = 36.0 + min(node.generation, 8) * 34.0
        y = 32.0 + idx * row_h
        coords[node.candidate_id] = (x, y)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">'
    ]
    for node in nodes:
        if node.parent_id and node.parent_id in coords:
            px, py = coords[node.parent_id]
            cx, cy = coords[node.candidate_id]
            parts.append(
                f'<path d="M {px:.1f} {py:.1f} L {px:.1f} {cy:.1f} L {cx:.1f} {cy:.1f}" '
                f'fill="none" stroke="#cbd5e1" stroke-width="1.8" />'
            )

    for node in nodes:
        cx, cy = coords[node.candidate_id]
        is_best = node.candidate_id == data.best_candidate_id
        fill = "#16a34a" if is_best else ("#2563eb" if node.verdict == "VALID" else "#dc2626")
        delta_color = "#15803d" if node.delta_score > 0 else ("#b91c1c" if node.delta_score < 0 else "#475569")
        delta_text = f"Δ{node.delta_score:+.4f}" if node.parent_id else "baseline"
        short_summary = node.summary if len(node.summary) <= 68 else node.summary[:65] + "..."
        parts.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{fill}" />'
            f'<text x="{cx + 14:.1f}" y="{cy - 3:.1f}" font-size="12" font-weight="600" fill="#0f172a">'
            f'G{node.generation} · {_esc(node.candidate_id)} (score={node.train_score:.4f}) '
            f'<tspan fill="{delta_color}">{_esc(delta_text)}</tspan></text>'
            f'<text x="{cx + 14:.1f}" y="{cy + 14:.1f}" font-size="11" fill="#475569">{_esc(short_summary)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def render_html_report(data: EvolutionReportData) -> str:
    comparison_rows_html: list[str] = []
    for row in data.comparison:
        holdout_str = f"{row.holdout_score:.4f}" if row.holdout_score is not None else "N/A"
        comparison_rows_html.append(
            "<tr>"
            f"<td><strong>{_esc(row.label)}</strong></td>"
            f"<td><code>{_esc(row.candidate_id)}</code></td>"
            f"<td>{row.generation}</td>"
            f"<td>{row.train_score:.4f}</td>"
            f"<td>{_esc(holdout_str)}</td>"
            f"<td>{_esc(row.primary_metric_label)}: <strong>{_esc(row.primary_metric_value)}</strong></td>"
            f"<td>{row.latency_ms:.2f} ms</td>"
            f"<td>{row.total_tokens}</td>"
            f"<td>${_esc(row.token_cost)}</td>"
            "</tr>"
        )

    reuse_block = ""
    if data.best_harness_path:
        reuse_block = (
            '<div class="reuse-box">'
            f'<div><strong>最优 Harness 快照路径：</strong><code>{_esc(data.best_harness_path)}</code></div>'
            f'<div><strong>一键复现命令：</strong><code>minicode run "&lt;task&gt;" --harness "{_esc(data.best_harness_path)}"</code></div>'
            "</div>"
        )

    best_row = data.comparison[-1] if data.comparison else None
    best_metric_text = best_row.primary_metric_value if best_row else "N/A"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MiniCode Evolution Report - {_esc(data.run_id)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 24px; background: #f8fafc; color: #0f172a; line-height: 1.5; }}
    .container {{ max-width: 1080px; margin: 0 auto; }}
    h1 {{ margin: 0 0 8px 0; font-size: 24px; }}
    h2 {{ margin: 28px 0 12px 0; font-size: 18px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; }}
    .meta {{ color: #475569; font-size: 14px; margin-bottom: 18px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }}
    .kpi {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
    .kpi-label {{ font-size: 12px; color: #64748b; }}
    .kpi-val {{ font-size: 20px; font-weight: 700; margin-top: 4px; color: #0f172a; }}
    .card {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 18px; overflow-x: auto; }}
    .reuse-box {{ background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 12px 16px; margin-bottom: 20px; font-size: 13px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }}
    th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
    code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
  </style>
</head>
<body>
  <div class="container">
    <h1>MiniCode 进化优化报告</h1>
    <div class="meta">
      Run ID: <code>{_esc(data.run_id)}</code> · Benchmark: <code>{_esc(data.benchmark_id)}</code> · Mode: <code>{_esc(data.mode)}</code> · Generated: {_esc(data.generated_at)}
    </div>

    <div class="kpi-grid">
      <div class="kpi"><div class="kpi-label">完成代数 / 候选数</div><div class="kpi-val">{data.generations_completed} / {data.total_candidates}</div></div>
      <div class="kpi"><div class="kpi-label">最优核心指标</div><div class="kpi-val">{_esc(best_metric_text)}</div></div>
      <div class="kpi"><div class="kpi-label">累计 Tokens</div><div class="kpi-val">{data.total_tokens}</div></div>
      <div class="kpi"><div class="kpi-label">累计费用 (USD)</div><div class="kpi-val">${_esc(data.total_token_cost)}</div></div>
    </div>

    {reuse_block}

    <h2>1. 量化对比总表（Baseline vs 单轮 vs 多代最优）</h2>
    <div class="card">
      <table>
        <thead>
          <tr><th>阶段</th><th>候选 ID</th><th>代数</th><th>Train Score</th><th>Holdout Score</th><th>核心指标</th><th>平均耗时</th><th>Tokens</th><th>费用</th></tr>
        </thead>
        <tbody>
          {"".join(comparison_rows_html)}
        </tbody>
      </table>
    </div>

    <h2>2. 代际指标趋势图</h2>
    <div class="card">{_svg_generation_chart(data)}</div>

    <h2>3. 帕累托前沿散点图（{_esc(data.y_axis_label)} vs {_esc(data.x_axis_label)}）</h2>
    <div class="card">{_svg_pareto_chart(data)}</div>

    <h2>4. 进化树（谱系与变异摘要）</h2>
    <div class="card">{_svg_evolution_tree(data)}</div>
  </div>
</body>
</html>
"""


def export_evolution_report(
    workspace: Path,
    run_id: str,
    output_dir: Path,
) -> tuple[Path, Path]:
    resolved_ws = workspace.expanduser().resolve()
    store = SQLiteStore(resolved_ws)
    store.initialize()
    archive = EvolutionArchive(store.evolution_archive_persistence)
    data = build_evolution_report_data(archive, run_id)

    resolved_out = output_dir.expanduser().resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)
    md_path = resolved_out / "evolution_report.md"
    html_path = resolved_out / "evolution_report.html"
    md_path.write_text(render_markdown_report(data), encoding="utf-8")
    html_path.write_text(render_html_report(data), encoding="utf-8")
    return md_path, html_path
