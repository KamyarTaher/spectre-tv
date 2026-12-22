#!/usr/bin/env python3
"""Run regression tests in isolation. A missing suite or zero tests is a failure."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(*command, env, count=None):
    result = subprocess.run(command, env=env, cwd=ROOT, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    if count and not re.search(count, result.stdout, re.MULTILINE):
        raise SystemExit(f"No passing tests reported by {command[0]}")


def main():
    env = {k: v for k, v in os.environ.items() if not k.startswith("SPECTRE_") and k not in (
        "TMDB_API_KEY", "MOVIES_DIR", "SERIES_DIR", "ELEVENLABS_API_KEY")}
    with tempfile.TemporaryDirectory(prefix="spectre-check-") as work:
        env.update(TMPDIR=work, SPECTRE_STATE_DIR=str(Path(work) / "state"),
                   SPECTRE_MEDIA_DIR=str(Path(work) / "media"))
        modules = sorted((ROOT / "tests").glob("test_*.py"))
        web = sorted((ROOT / "tests").glob("*.test.cjs"))
        if not web or not modules:
            raise SystemExit("Both Python and JavaScript tests are required")
        run(sys.executable, "-m", "unittest", "discover", "-s", "tests", env=env,
            count=r"^Ran [1-9]\d* tests? in ")
        run("node", "--test", "--test-concurrency=1", *map(str, web), env=env,
            count=r"^(?:#|ℹ)\s*pass\s+[1-9]")
        for script in sorted((ROOT / "web/tv").rglob("*.js")):
            if "vendor" not in script.parts:
                run("node", "--check", str(script), env=env)
        run(sys.executable, "scripts/spotlight.py", "validate", "--published", env=env)
        run(sys.executable, "scripts/asset-versions.py", "--check", env=env)


if __name__ == "__main__":
    main()
