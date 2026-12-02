"""Render REPORT-cleanup.md: the hand-written text and judgements in
results/report_cleanup_text.txt, with {T0} {T1} {T2} replaced by the measured tables from
cleanup_tables.py (run score_cleanup.py table first).

    python3 -I scripts/swedish/build_cleanup_report.py"""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cleanup_tables  # noqa: E402
from common import OUT, RESULTS  # noqa: E402


def main() -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cleanup_tables.main()
    blocks = [b for b in buf.getvalue().split("\n\n") if b.startswith("|")]
    text = (RESULTS / "report_cleanup_text.txt").read_text(encoding="utf-8")
    for i, block in enumerate(blocks):
        text = text.replace(f"{{T{i}}}", block.strip())
    assert "{T" not in text, "a table is missing"
    assert "—" not in text and "–" not in text, "no em or en dashes in the report"
    (OUT / "REPORT-cleanup.md").write_text(text, encoding="utf-8")
    print(f"wrote {OUT / 'REPORT-cleanup.md'}")


if __name__ == "__main__":
    main()
