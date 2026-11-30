"""README 데모가 실제 sqlite 체크포인터로 끝까지 도는지 (재시작 후 재개 포함)."""

from __future__ import annotations

import pytest

from examples.cs_reply import demo


async def test_demo_runs_with_sqlite_restart(capsys: pytest.CaptureFixture[str]) -> None:
    await demo.main()
    out = capsys.readouterr().out
    assert "승인 대기" in out
    assert "발송함: 2건, 중복 차단 0건" in out
    assert "demo-ship:1" in out and "demo-claim:1" in out
    assert "fail=rejected:refund_policy  발송=False" in out
