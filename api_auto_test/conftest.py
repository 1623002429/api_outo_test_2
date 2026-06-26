import json
import os
import shutil
import subprocess
import time
from collections import defaultdict

import pytest

from api_auto_test.common.config_loader import load_config
from api_auto_test.common.config_loader import ROOT_DIR
from api_auto_test.common.context import context
from api_auto_test.common.log_util import get_logger
from api_auto_test.common.request_client import RequestClient

logger = get_logger()

# ── ANSI 颜色码 ──────────────────────────────────────────────────────────────
_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_GREEN = "\033[32m"
_RED = "\033[31m"
_YELLOW = "\033[33m"
_CYAN = "\033[36m"
_WHITE = "\033[37m"
_GRAY = "\033[90m"
_BG_RED = "\033[41m"
_BG_GREEN = "\033[42m"
_BG_YELLOW = "\033[43m"

# 状态图标（纯 ASCII，兼容 Windows GBK 终端）
_ICON_PASS = "+"
_ICON_FAIL = "X"
_ICON_SKIP = "-"
_ICON_UNKNOWN = "?"

# ── 平台宽度 ─────────────────────────────────────────────────────────────────
try:
    _COLUMNS = __import__("shutil").get_terminal_size().columns
except Exception:
    _COLUMNS = 120

# ── 全局统计 ─────────────────────────────────────────────────────────────────
_SESSION_STATS = []
_session_start: float = 0.0


@pytest.fixture(scope="session")
def config() -> dict:
    return load_config()


@pytest.fixture(scope="session")
def api_client(config) -> RequestClient:
    return RequestClient(config)


@pytest.fixture(scope="session", autouse=True)
def clean_runtime_context():
    # 每次执行前清空历史关联数据，避免上一次测试结果污染本次运行。
    context.clear()
    yield
    context.save()


# ═══════════════════════════════════════════════════════════════════════════════
#  辅助函数
# ═══════════════════════════════════════════════════════════════════════════════

def _extract_case_name(nodeid: str) -> str:
    """从 nodeid 中提取参数化用例名（中文已解码）。"""
    if "[" in nodeid and nodeid.endswith("]"):
        raw = nodeid[nodeid.index("[") + 1 : nodeid.rindex("]")]
        try:
            return raw.encode("latin-1").decode("unicode_escape")
        except (UnicodeDecodeError, UnicodeEncodeError):
            return raw
    return nodeid.split("::")[-1]


def _extract_suite_name(nodeid: str) -> str:
    """从 nodeid 提取测试类名。"""
    parts = nodeid.split("::")
    if len(parts) >= 2:
        return parts[1]
    return "DefaultSuite"


def _bar(percent: float, width: int = 30) -> str:
    """渲染进度条（纯 ASCII，兼容 Windows 终端）。"""
    filled = int(width * percent)
    empty = width - filled
    if percent >= 0.999:
        bar = _GREEN + "#" * filled + _RESET
    elif percent >= 0.5:
        bar = _YELLOW + "#" * filled + _GRAY + "-" * empty + _RESET
    else:
        bar = _RED + "#" * filled + _GRAY + "-" * empty + _RESET
    return bar


# ═══════════════════════════════════════════════════════════════════════════════
#  Pytest Hooks — 大厂风格终端输出
# ═══════════════════════════════════════════════════════════════════════════════

# ── 0. 配置阶段 — 拦截 pytest 原生终端输出 ─────────────────────────────────
def pytest_configure(config):
    """patch terminalreporter 的输出方法。"""

    def _noop(*a, **kw):
        pass

    tr = config.pluginmanager.get_plugin("terminalreporter")
    if tr is not None:
        for method in ("write", "write_line", "line", "write_sep",
                        "ensure_newline", "rewrite", "overwrite"):
            if hasattr(tr, method):
                setattr(tr, method, _noop)


# ── 0.5 拦截 pytest 原生的用例开始/结束日志 hook ─────────────────────────────
def pytest_runtest_logstart(nodeid, location):
    pass


def pytest_runtest_logfinish(nodeid, location):
    pass


def pytest_runtest_logreport(report):
    pass


# ── 1. 会话开始 ──────────────────────────────────────────────────────────────

def pytest_report_teststatus(report, config):
    """Hide pytest's native progress characters; custom report lines are printed in pytest_runtest_makereport."""
    if report.when != "call":
        return None
    if report.passed:
        return "passed", "", ""
    if report.failed:
        return "failed", "", ""
    if report.skipped:
        return "skipped", "", ""
    return None

def pytest_sessionstart(session):
    global _session_start
    _session_start = time.time()
    _SESSION_STATS.clear()

    print(f"\n{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}")
    print(f"{_BOLD}{_WHITE}  [API Auto Test Framework]  v2.0{_RESET}")
    print(f"{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}\n")


# ── 2. 每个用例结束 ──────────────────────────────────────────────────────────
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()

    if report.when == "call":
        nodeid = getattr(report, "nodeid", "")
        case_name = _extract_case_name(nodeid)
        suite_name = _extract_suite_name(nodeid)
        duration = getattr(report, "duration", 0.0)

        if report.passed:
            status = "PASS"
            icon = f"{_GREEN}[{_ICON_PASS}]{_RESET}"
        elif report.failed:
            status = "FAIL"
            icon = f"{_RED}[{_ICON_FAIL}]{_RESET}"
        elif report.skipped:
            status = "SKIP"
            icon = f"{_YELLOW}[{_ICON_SKIP}]{_RESET}"
        else:
            status = "????"
            icon = f"{_GRAY}[{_ICON_UNKNOWN}]{_RESET}"

        longrepr = str(report.longrepr) if report.failed else ""

        _SESSION_STATS.append({
            "suite": suite_name,
            "case_name": case_name,
            "status": status,
            "duration": duration,
            "longrepr": longrepr,
        })

        dur_str = f"{duration:.2f}s" if duration >= 0.01 else "<0.01s"
        print(f"  {icon} {case_name:<42} {_DIM}{dur_str:>8}{_RESET}")


# ── 3. 会话结束前 — 拦截 pytest 原生冗余输出 ──────────────────────────────────
def pytest_sessionfinish(session, exitstatus):
    """清空 pytest 原生 short test summary 中的失败/跳过条目，
    避免与自定义报告重复。保留 passed 以确保底部统计行正常显示。"""
    tr = getattr(session.config, "pluginmanager", None)
    if tr is not None:
        tr = tr.get_plugin("terminalreporter")
    if tr is not None:
        for key in ("failed", "error", "skipped", "xfailed", "xpassed"):
            if key in tr.stats:
                tr.stats[key] = []

    # ── 生成 Allure HTML 报告 ──
    if session.config.option.collectonly:
        return

    allure_cmd = shutil.which("allure")
    if not allure_cmd:
        logger.warning("Allure command not found, skip HTML report generation.")
        return

    env = os.environ.copy()
    java_home = env.get("JAVA_HOME", "")
    if not java_home or not os.path.exists(os.path.join(java_home, "bin", "java.exe")):
        for candidate in (
            r"C:\Program Files\Java\jdk-25",
            r"C:\Program Files\Java\jdk1.8.0_261",
            r"C:\Program Files\Java\jre1.8.0_261",
        ):
            if os.path.exists(os.path.join(candidate, "bin", "java.exe")):
                env["JAVA_HOME"] = candidate
                env["Path"] = os.path.join(candidate, "bin") + os.pathsep + env.get("Path", "")
                break

    results_dir = ROOT_DIR / "reports" / "allure-results"
    report_dir = ROOT_DIR / "reports" / "allure-report"

    if report_dir.exists():
        shutil.rmtree(str(report_dir), ignore_errors=True)

    for f in ROOT_DIR.glob("hs_err_pid*.log"):
        f.unlink(missing_ok=True)

    _clean_allure_parameters(results_dir)
    command = [
        allure_cmd, "generate", str(results_dir), "-o", str(report_dir), "--clean",
    ]

    logger.info("Generating Allure report: %s", " ".join(command))
    completed = subprocess.run(command, cwd=ROOT_DIR, env=env, capture_output=True, text=True)
    if completed.returncode == 0:
        logger.info("Allure report generated: %s", report_dir)
    else:
        logger.error("Allure report generation failed: %s", completed.stderr or completed.stdout)


# ── 4. 会话结束 — 自定义汇总报告 ──────────────────────────────────────────────
def pytest_terminal_summary(terminalreporter, exitstatus, config):
    total_duration = time.time() - _session_start

    statuses = [s["status"] for s in _SESSION_STATS]
    total = len(statuses)
    passed = statuses.count("PASS")
    failed = statuses.count("FAIL")
    skipped = statuses.count("SKIP")
    pass_rate = passed / total if total > 0 else 0.0

    suites = defaultdict(list)
    for s in _SESSION_STATS:
        suites[s["suite"]].append(s)

    # ═══════════ 汇总报告 ═══════════
    print(f"\n{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}")
    print(f"{_BOLD}{_WHITE}  >>  Test Summary Report{_RESET}")
    print(f"{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}\n")

    # ── 概览卡片 ──
    print(f"  {_BOLD}Overview{_RESET}")
    print(f"  {'-' * 56}")

    bar = _bar(pass_rate)
    print(f"  {'Total:':<10} {total:<6}  Pass Rate: {bar} {pass_rate*100:.1f}%")

    print(f"  {'':10}  "
          f"{_BG_GREEN} {_BOLD}PASS{_RESET}{_BG_GREEN} {passed} {_RESET}  "
          f"{_BG_RED} {_BOLD}FAIL{_RESET}{_BG_RED} {failed} {_RESET}  "
          f"{_BG_YELLOW} {_BOLD}SKIP{_RESET}{_BG_YELLOW} {skipped} {_RESET}")

    mins = int(total_duration // 60)
    secs = total_duration % 60
    dur_display = f"{mins}m {secs:.1f}s" if mins > 0 else f"{secs:.2f}s"
    print(f"  {'Duration:':<10} {_DIM}{dur_display}{_RESET}\n")

    # ── 按套件分组明细 ──
    print(f"  {_BOLD}Breakdown by Suite{_RESET}")
    print(f"  {'-' * 56}")

    for suite_name, cases in suites.items():
        _print_suite_detail(suite_name, cases)

    # ── 失败用例详情 ──
    failed_cases = [s for s in _SESSION_STATS if s["status"] == "FAIL"]
    if failed_cases:
        print(f"\n  {_BOLD}{_RED}Failed Cases Detail{_RESET}")
        print(f"  {'-' * 56}")
        for fc in failed_cases:
            print(f"\n  {_RED}{_BOLD}[{_ICON_FAIL}] {fc['case_name']}{_RESET}  "
                  f"{_DIM}[{fc['suite']} | {fc['duration']:.2f}s]{_RESET}")
            err_msg = fc.get("longrepr", "")
            if err_msg:
                lines = err_msg.strip().split("\n")
                for line in lines[:5]:
                    print(f"    {_GRAY}{line}{_RESET}")
                if len(lines) > 5:
                    print(f"    {_GRAY}... ({len(lines) - 5} more lines){_RESET}")

    # ── 跳过用例明细 ──
    skipped_cases = [s for s in _SESSION_STATS if s["status"] == "SKIP"]
    if skipped_cases:
        print(f"\n  {_BOLD}{_YELLOW}Skipped Cases{_RESET}")
        print(f"  {'-' * 56}")
        for sc in skipped_cases:
            print(f"  {_YELLOW}[{_ICON_SKIP}] {sc['case_name']}{_RESET}")

    # ── 底部结果 ──
    print(f"\n{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}")
    if failed == 0:
        result_line = f"{_BOLD}{_BG_GREEN} ALL PASSED {_RESET}"
    else:
        result_line = f"{_BOLD}{_BG_RED} {failed} FAILED {_RESET}"
    print(f"  {result_line}    "
          f"{_BOLD}{total}{_RESET} total | "
          f"{_GREEN}{passed} passed{_RESET} | "
          f"{_RED}{failed} failed{_RESET} | "
          f"{_YELLOW}{skipped} skipped{_RESET} | "
          f"{_DIM}{dur_display}{_RESET}")
    print(f"{_BOLD}{_CYAN}{'=' * min(_COLUMNS, 100)}{_RESET}\n")


def _print_suite_detail(suite_name: str, cases: list):
    """打印单个套件的明细表。"""
    total = len(cases)
    passed = sum(1 for c in cases if c["status"] == "PASS")
    failed = sum(1 for c in cases if c["status"] == "FAIL")
    skipped = sum(1 for c in cases if c["status"] == "SKIP")
    suite_pass_rate = passed / (total - skipped) if (total - skipped) > 0 else 1.0

    bar = _bar(suite_pass_rate, 20)
    print(f"\n  {_BOLD}{suite_name}{_RESET}  "
          f"{_DIM}{total} cases{_RESET}  {bar}  {suite_pass_rate*100:.0f}%")

    parts = []
    if passed:
        parts.append(f"{_GREEN}[{_ICON_PASS}] {passed}{_RESET}")
    if failed:
        parts.append(f"{_RED}[{_ICON_FAIL}] {failed}{_RESET}")
    if skipped:
        parts.append(f"{_YELLOW}[{_ICON_SKIP}] {skipped}{_RESET}")
    print(f"  {' ' * 4}{'  '.join(parts)}")

    for c in cases:
        icon_map = {
            "PASS": f"{_GREEN}[{_ICON_PASS}]{_RESET}",
            "FAIL": f"{_RED}[{_ICON_FAIL}]{_RESET}",
            "SKIP": f"{_YELLOW}[{_ICON_SKIP}]{_RESET}",
        }
        dur = f"{c['duration']:.2f}s" if c['duration'] >= 0.01 else "<0.01s"
        print(f"    {icon_map.get(c['status'], '?')} {c['case_name']:<40} {_DIM}{dur:>8}{_RESET}")


def _clean_allure_parameters(results_dir):
    """Remove long pytest parameters from Allure result files before report generation."""
    for result_file in results_dir.glob("*-result.json"):
        try:
            data = json.loads(result_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if data.pop("parameters", None) is not None:
            result_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    for container_file in results_dir.glob("*-container.json"):
        try:
            data = json.loads(container_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        original_befores = data.get("befores", [])
        data["befores"] = [
            item for item in original_befores
            if item.get("name") not in {"case", "case_index"}
        ]
        if data["befores"] != original_befores:
            container_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
