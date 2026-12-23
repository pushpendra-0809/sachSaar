"""One-command reproducible runner for all SachSaar Impact & Benefits benchmarks and visualizations.

Usage:
    python artifacts/impact_metrics/run_all.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]


def _run(cmd: list[str], allow_fail: bool = False) -> None:
    print(f"\n>>> {' '.join(cmd)}")
    rc = subprocess.call(cmd, cwd=REPO_ROOT)
    if rc != 0 and not allow_fail:
        raise SystemExit(f"Command failed with exit code {rc}: {' '.join(cmd)}")


def main() -> None:
    py = sys.executable
    _run([py, "-m", "pytest", "-q", f"--junitxml={HERE / 'pytest_results.xml'}"], allow_fail=True)
    _run([py, str(HERE / "benchmark_performance.py")])
    _run([py, str(HERE / "evaluate_accuracy.py")])
    _run([py, str(HERE / "generate_charts.py")])
    print("\nAll SachSaar impact metrics and visualizations regenerated successfully.")


if __name__ == "__main__":
    main()
