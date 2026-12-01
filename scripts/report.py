#!/usr/bin/env python3
"""
Harness 실행 측정 리포트 — phases/<phase-dir>/metrics.jsonl 을 step별로 집계한다.

Usage:
    python scripts/report.py <phase-dir>
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_rows(phase_dir: Path) -> list:
    p = phase_dir / "metrics.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_false_completion(row: dict) -> bool:
    """세션은 completed라고 보고했지만 하네스 검증에서 떨어진 시도."""
    return row.get("reported_status") == "completed" and row.get("verify") not in (None, "pass")


def summarize(rows: list) -> dict:
    """step 번호 → 집계 dict."""
    steps = {}
    for r in rows:
        s = steps.setdefault(r["step"], {
            "name": r.get("name"), "attempts": 0, "false_completions": 0, "cost_usd": 0.0,
            "turns": 0, "elapsed_s": 0, "tests_modified": set(), "outcome": None, "max_prompt": 0,
        })
        s["max_prompt"] = max(s["max_prompt"], r.get("prompt_chars") or 0)
        s["attempts"] += 1
        s["false_completions"] += is_false_completion(r)
        s["cost_usd"] += r.get("cost_usd") or 0
        s["turns"] += r.get("num_turns") or 0
        s["elapsed_s"] += r.get("elapsed_s") or 0
        s["tests_modified"].update(r.get("tests_modified") or [])
        s["outcome"] = r.get("outcome")
    return steps


def _git(root: Path, *args) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


def _commits(root: Path) -> list:
    """merge를 뺀 커밋 목록: sha, 커밋 시각(unix), 제목, 바뀐 파일."""
    out = _git(root, "log", "--no-merges", "--name-only", "--format=%x1e%H%x09%ct%x09%s")
    commits = []
    for chunk in out.split("\x1e")[1:]:
        head, *files = chunk.strip("\n").split("\n")
        sha, ct, subject = head.split("\t", 2)
        commits.append({"sha": sha, "time": int(ct), "subject": subject, "files": {f for f in files if f}})
    return commits


def post_phase_fixes(root: Path, phase_dir_name: str) -> list:
    """phase 완료 뒤 들어온 fix 커밋 중, 그 phase의 step 커밋이 만든·고친 파일을 건드린 것(오래된 순).
    AC를 통과한 뒤에 드러난 결함이므로 회고의 출발점이다. 한 커밋이 여러 phase에 잡힐 수 있다."""
    idx = json.loads((root / "phases" / phase_dir_name / "index.json").read_text(encoding="utf-8"))
    if not idx.get("completed_at"):
        return []
    done = datetime.strptime(idx["completed_at"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
    commits = _commits(root)
    prefix = f"feat({idx.get('phase', phase_dir_name)}): step "
    phase_files = set().union(*(c["files"] for c in commits if c["subject"].startswith(prefix)))
    return [c for c in reversed(commits)
            if c["time"] > done and re.match(r"fix[(:!]", c["subject"]) and c["files"] & phase_files]


def render_fixes(fixes: list) -> str:
    if not fixes:
        return "phase 이후 fix 커밋: 0건"
    out = [f"phase 이후 fix 커밋: {len(fixes)}건 — AC를 통과한 뒤 드러난 결함이다. 각각 원인을 분류하라(/harness F. 회고)"]
    out += [f"- {c['sha'][:7]} {c['subject']}" for c in fixes]
    return "\n".join(out)


def transcript_path(root: Path, session_id: str) -> Path:
    """Claude Code가 세션 기록을 저장하는 위치 (~/.claude/projects/<인코딩된 경로>/<session>.jsonl)."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root)) / f"{session_id}.jsonl"


def render(rows: list, root: Path) -> str:
    if not rows:
        return "metrics.jsonl 에 기록이 없습니다."
    steps = summarize(rows)
    out = []
    total_cost = sum(s["cost_usd"] for s in steps.values())
    total_time = sum(s["elapsed_s"] for s in steps.values())
    false_total = sum(s["false_completions"] for s in steps.values())
    reported = sum(1 for r in rows if r.get("reported_status") == "completed")
    out.append(f"시도 {len(rows)}회 · step {len(steps)}개 · 비용 ${total_cost:.2f} · 시간 {total_time}s")
    out.append(f"잘못된 완료 보고: {false_total}/{reported} "
               f"(세션이 completed라 했지만 하네스 검증 실패)")
    out.append(f"세션이 직접 커밋해 회수된 시도: {sum(1 for r in rows if r.get('session_committed'))}회")
    over = [r for r in rows if r.get("over_budget")]
    if over:
        worst = max(over, key=lambda r: r.get("prompt_chars") or 0)
        out.append(f"⚠ 프롬프트 크기 기준 초과: {len(over)}회 (최대 {worst.get('prompt_chars'):,}자 — "
                   f"규칙 문서 {worst.get('guardrails_chars') or 0:,} / 이전 step 요약 {worst.get('context_chars') or 0:,}). "
                   f"문서를 지도(목차) 방식으로 바꿀 시점")
    out.append("")
    out.append(f"{'step':<5}{'name':<20}{'시도':>4}{'잘못된완료':>8}{'비용$':>8}{'턴':>5}{'시간s':>7}{'프롬프트':>9}"
               f"  결과 / 수정된 테스트")
    for num in sorted(steps):
        s = steps[num]
        tests = f" / tests: {', '.join(sorted(s['tests_modified']))}" if s["tests_modified"] else ""
        out.append(f"{num:<5}{(s['name'] or '')[:19]:<20}{s['attempts']:>4}{s['false_completions']:>8}"
                   f"{s['cost_usd']:>8.2f}{s['turns']:>5}{s['elapsed_s']:>7}{s['max_prompt']:>9,}"
                   f"  {s['outcome']}{tests}")

    failed = [r for r in rows if r.get("outcome") != "completed"]
    if failed:
        out.append("")
        out.append("실패/중단 시도 — 아래 세션 기록을 직접 읽고 원인을 확인하라:")
        for r in failed:
            err = (r.get("error") or "").strip().splitlines()
            out.append(f"- step {r['step']} #{r['attempt']} {r.get('outcome')}"
                       f" (verify={r.get('verify')}): {err[0][:120] if err else ''}")
            if r.get("session_id"):
                p = transcript_path(root, r["session_id"])
                out.append(f"  transcript: {p}{'' if p.exists() else ' (없음)'}")
    return "\n".join(out)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Harness metrics report")
    parser.add_argument("phase_dir", help="Phase directory name (e.g. 0-mvp)")
    args = parser.parse_args()
    phase_dir = ROOT / "phases" / args.phase_dir
    if not phase_dir.is_dir():
        print(f"ERROR: {phase_dir} not found")
        sys.exit(1)
    print(render(load_rows(phase_dir), ROOT))
    print()
    print(render_fixes(post_phase_fixes(ROOT, args.phase_dir)))


if __name__ == "__main__":
    main()
