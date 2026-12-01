"""Regression tests for process-output retention (no model/API requests)."""
from __future__ import annotations

import os

import pytest

from myagent.tools.base import (
    ToolContext,
    retain_process_output,
    truncate_output,
)
from myagent.tools.files import ReadFileTool
from myagent.tools.python_tool import PythonTool
from myagent.tools.registry import ToolRegistry
from myagent.tools.shell import ShellTool

pytestmark = pytest.mark.bronze


def saved_log(ctx, preview):
    logs = list((ctx.workspace / ".myagent" / "outputs").glob("*.log"))
    assert len(logs) == 1
    log = logs[0]
    assert log.relative_to(ctx.workspace).as_posix() in preview
    return log


def test_short_output_unchanged(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=300)
    result = PythonTool().run({"code": "print('你好')"}, ctx)
    assert result.returncode == 0
    assert result.output.strip() == "你好"
    assert result.truncated is False
    assert not (tmp_path / ".myagent" / "outputs").exists()


def test_full_text_and_readback(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=100)
    original = "A" * 300 + "\r\n中间校验码\r\n" + "Z" * 300 + "\r\n"
    preview, truncated = retain_process_output(original, ctx)
    old_preview, _ = truncate_output(original, ctx.max_output_chars)
    assert truncated is True
    assert preview.startswith(old_preview)
    assert "中间校验码" not in preview
    log = saved_log(ctx, preview)
    assert log.read_bytes() == original.encode("utf-8")
    result = ReadFileTool().run(
        {"path": log.relative_to(tmp_path).as_posix(), "start_line": 2, "end_line": 2}, ctx
    )
    assert result.returncode == 0
    assert "中间校验码" in result.output


def test_save_failure_keeps_preview(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=100)
    (tmp_path / ".myagent").mkdir()
    (tmp_path / ".myagent" / "outputs").write_text("not a directory")
    text = "A" * 100 + "hidden" + "Z" * 100
    old_preview, _ = truncate_output(text, ctx.max_output_chars)
    preview, truncated = retain_process_output(text, ctx)
    assert truncated is True
    assert preview.startswith(old_preview)
    assert "Full output could not be saved" in preview
    assert "Full output saved to:" not in preview


def test_python_failure_retained_through_registry(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=400)
    tools = ToolRegistry()
    tools.register(PythonTool())
    code = (
        "print('A' * 1000, flush=True)\n"
        "print('MIDDLE', flush=True)\n"
        "print('Z' * 1000, flush=True)\n"
        "raise ValueError('probe')"
    )
    result = tools.execute("run_python", {"code": code}, ctx)
    assert result.returncode == 1
    assert result.truncated is True
    assert "ValueError: probe" in result.output
    assert "MIDDLE" not in result.output
    full = saved_log(ctx, result.output).read_text(encoding="utf-8")
    assert "MIDDLE" in full
    assert "ValueError: probe" in full


def shell_output_command():
    if os.name == "nt":
        return "Write-Output ('A' * 1000); Write-Output 'MIDDLE'; Write-Output ('Z' * 1000); "
    return "printf '%1000s\\n' A; printf 'MIDDLE\\n'; printf '%1000s\\n' Z; "


def test_shell_nonzero_exit_retained(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=300)
    result = ShellTool().run({"command": shell_output_command() + "exit 7"}, ctx)
    assert result.returncode == 7
    assert result.truncated is True
    assert "MIDDLE" not in result.output
    assert "MIDDLE" in saved_log(ctx, result.output).read_text(encoding="utf-8")


def test_shell_timeout_retained(tmp_path):
    ctx = ToolContext(workspace=tmp_path, max_output_chars=300)
    pause = "Start-Sleep -Seconds 30" if os.name == "nt" else "sleep 30"
    result = ShellTool().run(
        {"command": shell_output_command() + pause, "timeout_s": 5}, ctx
    )
    assert result.returncode == -1
    assert "timeout" in result.error
    assert result.truncated is True
    assert "MIDDLE" in saved_log(ctx, result.output).read_text(encoding="utf-8")
