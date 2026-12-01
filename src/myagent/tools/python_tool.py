from __future__ import annotations

import os
import subprocess
import uuid

from .base import (
    ToolContext,
    ToolResult,
    decode_utf8,
    kill_process_tree,
    resolve_workspace_path,
    # truncate_output,
    retain_process_output, #更改
)


class PythonTool:
    name = "run_python"
    description = (
        "Run Python code or a Python file with the same interpreter as the agent. "
        "Use this for file/text processing, tests, and small scripts."
    )
    parameters = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "Python source to run. Use either code or path."},
            "path": {"type": "string", "description": "Path to a .py file inside the workspace."},
            "timeout_s": {"type": "integer", "description": "Timeout in seconds."},
        },
    }

    def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        """Run Python with the same interpreter as the agent.

        Contract:
        - exactly one of code/path; both or neither -> error observation
        - code: write to <workspace>/.myagent/tmp/run_<id>.py
        - path: resolve inside workspace; reject ../ and absolute escapes
        - command: [ctx.python_exe, "-X", "utf8", <file>], cwd=workspace
        - env: PYTHONUTF8=1, PYTHONIOENCODING=utf-8
        - timeout: kill the whole process tree, return code -1, error contains
          "timeout"
        - return stdout+stderr, decoded UTF-8 with errors="replace"
        """
        
        
        # 1. 检查参数，再创建文件或启动进程。
        has_code = "code" in args
        has_path = "path" in args
        if has_code == has_path:
            return ToolResult(-1, error="provide exactly one of 'code' or 'path'")

        if has_code and not isinstance(args["code"], str):
            return ToolResult(-1, error="'code' must be a string")
        if has_path and (
            not isinstance(args["path"], str) or not args["path"].strip()
        ):
            return ToolResult(-1, error="'path' must be a non-empty string")

        timeout = args.get("timeout_s", ctx.timeout_s)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            return ToolResult(-1, error="'timeout_s' must be a positive integer")

        # 2. 准备脚本，启动独立的 Python 进程。
        try:
            workspace = ctx.workspace.resolve()
            if has_code:
                script = resolve_workspace_path(
                    workspace, f".myagent/tmp/run_{uuid.uuid4().hex}.py"
                )
                script.parent.mkdir(parents=True, exist_ok=True)
                script.write_text(args["code"], encoding="utf-8")
            else:
                script = resolve_workspace_path(workspace, args["path"])
                if not script.is_file():
                    return ToolResult(-1, error=f"Python file not found: {script}")

            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"

            if os.name == "nt":
                process_options = {
                    "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                }
            else:
                process_options = {"start_new_session": True}

            proc = subprocess.Popen(
                [ctx.python_exe, "-X", "utf8", str(script)],
                cwd=str(workspace),
                env=env,
                stdin=subprocess.DEVNULL,   #当前工具不提供交互输入
                stdout=subprocess.PIPE,     #把标准输出接到管道，供 Agent 收集
                stderr=subprocess.STDOUT,   #把标准错误合并到同一条输出管道
                **process_options,
            )
        except (OSError, ValueError) as exc:
            return ToolResult(-1, error=f"{type(exc).__name__}: {exc}")

        # 3. 等待结果；超时则终止进程树，再完成输出收集。
        error = ""
        try:
            out, _ = proc.communicate(timeout=timeout)
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            kill_process_tree(proc.pid)
            out, _ = proc.communicate()
            returncode = -1
            error = f"timeout after {timeout}s"

        # 4. 解码、截断，返回统一的工具结果。
        # output, truncated = truncate_output(
        #     decode_utf8(out), ctx.max_output_chars
        # )
        #更正如下
        output, truncated = retain_process_output(
            decode_utf8(out), ctx
        )

        return ToolResult(
            returncode=returncode,
            output=output,
            error=error,
            truncated=truncated,
        )
