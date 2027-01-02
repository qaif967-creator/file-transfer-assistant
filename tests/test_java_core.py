#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-002: pure Java node data core tests (runs real Java on desktop JDK 17 + Android API compile check)."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import REPO, ANDROID_JAR, ZXING_JAR, compile_java, run_cases, run_java_main

JAVA_NAMES = [
    "T002_ldjson_roundtrip_unicode_escape",
    "T002_ldjson_reject_truncated",
    "T002_peerstore_dedup_idempotent",
    "T002_tombstone_blocks_late_msg",
    "T002_star_lww_by_star_ts",
    "T002_lamport_order_deterministic_under_skew",
    "T002_lamport_advances_after_remote_50",
    "T002_bak_fallback_and_double_corrupt_refuse",
    "T002_legacy_migration_fields_filled",
]

_CACHE = {}


def _ensure_java_ran():
    if "report" in _CACHE:
        return _CACHE
    tmp = Path(tempfile.mkdtemp(prefix="ld_java_core_"))
    classes = tmp / "classes"
    src_dir = REPO / "android" / "src" / "com" / "filetransfer" / "node"
    sources = sorted(src_dir.glob("*.java"))
    rc, out = compile_java(sources, classes, classpath=ZXING_JAR, source_level="8")
    assert rc == 0, f"javac failed for node core:\n{out}"
    test_classes = tmp / "test-classes"
    rc2, out2 = compile_java([REPO / "tests" / "java" / "NodeCoreTestMain.java"], test_classes, classpath=classes, source_level="8")
    assert rc2 == 0, f"javac failed for NodeCoreTestMain:\n{out2}"
    work = tmp / "work"
    jrep = tmp / "java_report.json"
    rc3, so, se = run_java_main("NodeCoreTestMain", f"{classes};{test_classes}", [str(work), str(jrep)], timeout=120)
    assert jrep.is_file(), f"Java report missing (rc={rc3}):\nstdout={so}\nstderr={se}"
    data = json.loads(jrep.read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in data.get("tests", [])}
    _CACHE["tmp"] = tmp
    _CACHE["by_name"] = by_name
    _CACHE["raw_log"] = so + "\n" + se
    return _CACHE


def _make_java_assert(name):
    def _check():
        info = _ensure_java_ran()
        entry = info["by_name"].get(name)
        assert entry is not None, f"Java harness did not execute {name}; log:\n{info['raw_log']}"
        assert entry.get("status") == "passed", f"Java test {name} failed: {entry.get('error')}\n{info['raw_log']}"
    return _check


def T002_android_bootclasspath_compile_clean():
    tmp = Path(tempfile.mkdtemp(prefix="ld_java_android_cp_"))
    try:
        src_dir = REPO / "android" / "src" / "com" / "filetransfer" / "node"
        sources = sorted(src_dir.glob("*.java"))
        rc, out = compile_java(sources, tmp, bootclasspath=ANDROID_JAR, classpath=ZXING_JAR, source_level="8")
        assert rc == 0, f"node core must compile against android.jar (API 24 safe):\n{out}"
        # Also ensure zero android.* imports inside pure Java core sources
        for s in sources:
            txt = s.read_text(encoding="utf-8")
            assert "import android." not in txt and "import androidx." not in txt, f"{s.name} imports Android framework!"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


CASES = {name: _make_java_assert(name) for name in JAVA_NAMES}
CASES["T002_android_bootclasspath_compile_clean"] = T002_android_bootclasspath_compile_clean

if __name__ == "__main__":
    run_cases(CASES)
