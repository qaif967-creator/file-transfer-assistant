# -*- coding: utf-8 -*-
"""全量回归执行器：一个测试文件一份真实报告，再拼汇总（账本只认单文件报告）。

用法：
    python -X utf8 tools/run_full_regression.py --out docs/tasks/reports/T-016
    python -X utf8 tools/run_full_regression.py --out ... --only test_icon_assets.py test_web_assets.py

约定（别再踩）：
  · 单条 test_run 必须指向 reg_<suite>.json 这种「一个文件一份报告」，
    full_regression.json 只是汇总，不能当单条登记；
  · 报告 JSON 顶层是 {"tests":[{name,status,duration_s}], "passed","failed","total"}，
    没有 exit_code —— 退出码由「failed==0 且 passed==total 且 total>0」推出。
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALL_SUITES = sorted(p.name for p in (ROOT / "tests").glob("test_*.py"))
PY = sys.executable


def run_one(suite: str, report: Path, timeout: int) -> dict:
    t0 = time.time()
    p = subprocess.run([PY, "-X", "utf8", str(ROOT / "tests" / suite), "--report", str(report)],
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    dur = round(time.time() - t0, 1)
    if not report.is_file():
        return {"suite": suite, "total": 0, "passed": 0, "failed": 0, "ok": False,
                "error": f"没写出报告文件（退出码 {p.returncode}）", "detail": (p.stderr or p.stdout)[-400:]}
    rep = json.loads(report.read_text(encoding="utf-8"))
    total, passed, failed = rep.get("total", 0), rep.get("passed", 0), rep.get("failed", 0)
    names = [t.get("name") for t in rep.get("tests", [])]
    bad = [t for t in rep.get("tests", []) if t.get("status") != "pass"]
    ok = p.returncode == 0 and failed == 0 and total > 0 and passed == total
    return {"suite": suite, "report": report.name, "total": total, "passed": passed,
            "failed": failed, "exit_code": 0 if ok else (p.returncode or 1),
            "seconds": dur, "ok": ok, "cases": names,
            "detail": "\n".join(f"{t.get('name')}: {str(t.get('detail') or t.get('message'))[:300]}"
                               for t in bad)[:2000]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="报告输出目录（每个测试文件一份 reg_*.json）")
    ap.add_argument("--only", nargs="*", default=None, help="只跑指定测试文件名")
    ap.add_argument("--timeout", type=int, default=1800, help="单个测试文件超时秒数")
    args = ap.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.mkdir(parents=True, exist_ok=True)

    suites = args.only or ALL_SUITES
    for s in suites:
        if s not in ALL_SUITES:
            print(f"未知测试文件: {s}", file=sys.stderr)
            return 2

    results, t0 = [], time.time()
    for s in suites:
        tag = s.replace("test_", "").replace(".py", "")
        print(f"[reg] {s} ...", flush=True)
        try:
            r = run_one(s, out / f"reg_{tag}.json", args.timeout)
        except subprocess.TimeoutExpired:
            r = {"suite": s, "total": 0, "passed": 0, "failed": 0, "ok": False,
                 "error": f"超时 {args.timeout}s", "detail": ""}
        results.append(r)
        flag = "OK " if r["ok"] else "BAD"
        print(f"  {flag} {s:<30} 用例 {r['total']:>3} 通过 {r['passed']:>3} 失败 {r['failed']:>2} "
              f"{r.get('seconds', 0)}s" + (f" ← {r.get('error')}" if r.get("error") else ""), flush=True)
        if not r["ok"] and r.get("detail"):
            for line in r["detail"].splitlines():
                print("      " + line, flush=True)

    total = sum(r["total"] for r in results)
    passed = sum(r["passed"] for r in results)
    failed = sum(r["failed"] for r in results)
    bad_suites = [r["suite"] for r in results if not r["ok"]]
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": round(time.time() - t0, 1),
        "suites": [{"suite": r["suite"], "report": r.get("report", ""), "total": r["total"],
                    "passed": r["passed"], "failed": r["failed"], "exit_code": r.get("exit_code", 0 if r["ok"] else 1),
                    "seconds": r.get("seconds", 0)} for r in results],
        "total": total, "passed": passed, "failed": failed,
        "ok": not bad_suites and failed == 0 and total > 0,
        "bad_suites": bad_suites,
    }
    (out / "full_regression.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n汇总：{len(results)} 个测试文件 · 用例 {total} · 通过 {passed} · 失败 {failed} · "
          f"{summary['seconds']}s")
    if bad_suites:
        print("失败文件：" + ", ".join(bad_suites))
    print(f"汇总已写 {out / 'full_regression.json'}（汇总不能当单条 test_run 登记）")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
