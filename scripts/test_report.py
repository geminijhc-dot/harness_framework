"""report.py 집계 테스트."""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import report as rp

ROWS = [
    {"step": 0, "name": "setup", "attempt": 1, "outcome": "completed", "reported_status": "completed",
     "verify": "pass", "cost_usd": 0.5, "num_turns": 10, "elapsed_s": 60, "session_id": "a"},
    {"step": 1, "name": "api", "attempt": 1, "outcome": "retry", "reported_status": "completed",
     "verify": "ac_fail", "cost_usd": 1.0, "num_turns": 20, "elapsed_s": 100, "session_id": "b",
     "session_committed": True, "error": "하네스 AC 재검증 실패 (exit 1)\nTS2304"},
    {"step": 1, "name": "api", "attempt": 2, "outcome": "completed", "reported_status": "completed",
     "verify": "pass", "cost_usd": 0.75, "num_turns": 5, "elapsed_s": 40, "session_id": "c",
     "tests_modified": ["tests/test_api.py"]},
]


def test_summarize_per_step():
    s = rp.summarize(ROWS)
    assert s[0]["attempts"] == 1 and s[0]["false_completions"] == 0
    assert s[1]["attempts"] == 2 and s[1]["false_completions"] == 1
    assert s[1]["cost_usd"] == 1.75 and s[1]["turns"] == 25 and s[1]["outcome"] == "completed"
    assert s[1]["tests_modified"] == {"tests/test_api.py"}


def test_false_completion_requires_reported_completed():
    assert not rp.is_false_completion({"reported_status": "pending", "verify": None})
    assert rp.is_false_completion({"reported_status": "completed", "verify": "tests_deleted"})


def test_transcript_path_encoding():
    p = rp.transcript_path(Path(r"C:\Users\me\proj"), "sid")
    assert p.parent.name == "C--Users-me-proj"
    assert p.name == "sid.jsonl"


def test_render_lists_failures(tmp_path):
    (tmp_path / "metrics.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in ROWS), encoding="utf-8")
    text = rp.render(rp.load_rows(tmp_path), tmp_path)
    assert "잘못된 완료 보고: 1/3" in text
    assert "회수된 시도: 1회" in text
    assert "step 1 #1 retry" in text and "transcript:" in text


def test_render_flags_prompt_over_budget(tmp_path):
    rows = [dict(ROWS[0], prompt_chars=1200), dict(ROWS[1], prompt_chars=45000, over_budget=True,
                                                    guardrails_chars=40000, context_chars=3000)]
    text = rp.render(rows, tmp_path)
    assert "프롬프트 크기 기준 초과: 1회 (최대 45,000자" in text
    assert "규칙 문서 40,000" in text
    assert rp.summarize(rows)[1]["max_prompt"] == 45000


def test_render_no_budget_warning_when_within():
    assert "기준 초과" not in rp.render(ROWS, Path("."))


def test_render_empty():
    assert "기록이 없습니다" in rp.render([], Path("."))


# --- phase 이후 fix 커밋 ---

def _git(cwd, *args, date=None):
    env = dict(os.environ)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=cwd, check=True, capture_output=True, env=env)


def _commit(root, path, subject, date):
    (root / path).write_text(subject, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", subject, date=date)


def _phase(root, completed_at=None):
    d = root / "phases" / "0-mvp"
    d.mkdir(parents=True)
    idx = {"project": "T", "phase": "mvp", "steps": []}
    if completed_at:
        idx["completed_at"] = completed_at
    (d / "index.json").write_text(json.dumps(idx), encoding="utf-8")


def test_post_phase_fixes_lists_only_later_fixes_to_phase_files(tmp_path):
    _git(tmp_path, "init", "-q")
    _phase(tmp_path, completed_at="2026-01-02T00:00:00+0900")
    _commit(tmp_path, "app.py", "feat(mvp): step 0 — core", "2026-01-01T10:00:00+09:00")
    _commit(tmp_path, "other.py", "chore: unrelated", "2026-01-01T11:00:00+09:00")
    _commit(tmp_path, "app.py", "fix(core): before the phase completed", "2026-01-01T12:00:00+09:00")
    _commit(tmp_path, "app.py", "fix(core): handle empty input", "2026-01-03T10:00:00+09:00")
    _commit(tmp_path, "other.py", "fix: a file the phase did not touch", "2026-01-03T11:00:00+09:00")
    _commit(tmp_path, "app.py", "feat: a new feature, not a fix", "2026-01-03T12:00:00+09:00")
    _commit(tmp_path, "app.py", "fixup naming is not a fix commit", "2026-01-03T13:00:00+09:00")

    fixes = rp.post_phase_fixes(tmp_path, "0-mvp")
    assert [f["subject"] for f in fixes] == ["fix(core): handle empty input"]
    assert len(fixes[0]["sha"]) == 40


def test_post_phase_fixes_empty_until_phase_completes(tmp_path):
    _git(tmp_path, "init", "-q")
    _phase(tmp_path)
    _commit(tmp_path, "app.py", "feat(mvp): step 0 — core", "2026-01-01T10:00:00+09:00")
    _commit(tmp_path, "app.py", "fix(core): handle empty input", "2026-01-03T10:00:00+09:00")
    assert rp.post_phase_fixes(tmp_path, "0-mvp") == []


def test_render_fixes():
    assert "0건" in rp.render_fixes([])
    text = rp.render_fixes([{"sha": "a" * 40, "subject": "fix(core): handle empty input"}])
    assert "1건" in text
    assert "aaaaaaa fix(core): handle empty input" in text
