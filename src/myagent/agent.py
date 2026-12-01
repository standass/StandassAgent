from __future__ import annotations

import json
import time
from enum import Enum

from .config import Config
from .environment import detect_environment
from .events import NullLogger
from .prompts import build_instance_prompt, build_system_prompt
from .tools.base import ToolContext
from .tools.registry import ToolRegistry


class StopReason(str, Enum):
    SUBMIT = "Submitted"
    FINAL_ANSWER = "FinalAnswer"
    MAX_STEPS = "MaxSteps"
    MAX_COST = "MaxCost"
    MAX_SECONDS = "MaxSeconds"


class Agent:
    def __init__(
        self,
        model,
        tools: ToolRegistry,
        config: Config,
        logger=None,
    ):
        self.model = model
        self.tools = tools
        self.config = config
        self.logger = logger or NullLogger()
        self.messages: list[dict] = []
        self.ctx = ToolContext(
            workspace=config.workspace,
            timeout_s=config.timeout_s,
            max_output_chars=config.max_output_chars,
            python_exe=config.python_exe,
            shell_backend=config.shell_backend,
        )
        self.steps = 0
        self.cost = 0.0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.stop_reason: StopReason | None = None
        self.final_text = ""
        self._started = time.time()

    def run(self, task: str) -> dict:
        """Bootstrap the messages, loop until should_stop(), return a result dict.

        Contract:
        1. messages start with system + user (use build_system_prompt /
           build_instance_prompt and detect_environment).
        2. Log run_start / every message / run_end through self.logger.
        3. Loop: call should_stop(); if None, call step().
        4. Return {"exit_status", "submission", "steps", "cost", "usage"}.

        Hint: `exit_status` is `self.stop_reason.value`; the loop must set
        `self.stop_reason` to the reason returned by should_stop().
        """
        
        env = detect_environment()
        env["workspace"] = str(self.config.workspace.resolve())
        env["python"] = self.config.python_exe

        tool_names = [schema["function"]["name"] for schema in self.tools.schemas()]
        self.messages = [
            {"role": "system", "content": build_system_prompt(env, tool_names)},
            {"role": "user", "content": build_instance_prompt(task, env)},
        ]

        self._started = time.time()
        self.logger.run_start(task=task, environment=env)
        for message in self.messages:
            self.logger.message(message)

        while True:
            reason = self.should_stop()
            if reason is not None:
                self.stop_reason = reason
                break
            self.step()

        result = {
            "exit_status": self.stop_reason.value,
            "submission": self.final_text,
            "steps": self.steps,
            "cost": self.cost,
            "usage": self.usage.copy(),
        }
        self.logger.run_end(**result)   #**result 的意思是，把字典里的键值展开成函数的命名参数。随后记录结束事件，并把结果返回给调用 run() 的地方。
        return result

    def step(self) -> None:
        """One model call, then execute every tool call in the response.

        Contract:
        1. Increment self.steps.
        2. response = self.model.chat(self.messages, self.tools.schemas()).
        3. Add response["cost"] and response["usage"] to self.cost / self.usage.
        4. Append response["message"] (assistant) and log it.
        5. If there are no tool_calls: set stop_reason=FINAL_ANSWER and
           final_text to the assistant content; return.
        6. For each tool call: log tool_call, execute through self.tools,
           append a {"role": "tool", "tool_call_id": ..., "content": <JSON>}
           message, log tool_result and the message.
        7. If self.ctx.submitted: set stop_reason=SUBMIT, final_text=
           self.ctx.submission, return.
        """
        self.steps += 1
        response = self.model.chat(self.messages, self.tools.schemas())

        self.cost += response["cost"]
        for name in self.usage:
            self.usage[name] += response["usage"].get(name, 0)

        message = response["message"]
        self.messages.append(message)
        self.logger.message(message)

        if not response["tool_calls"]:
            self.stop_reason = StopReason.FINAL_ANSWER
            self.final_text = message.get("content") or ""
            return

        for call in response["tool_calls"]:
            call_id = call["id"]
            name = call["name"]
            arguments = call["arguments"]

            self.logger.log(
                "tool_call", name=name, args=arguments, call_id=call_id
            )
            tool_result = self.tools.execute(name, arguments, self.ctx) #self.ctx 是当前任务的工具执行上下文，包含工作目录、Python 路径、超时设置等信息。self.ctx：工具应当在什么环境和设置下执行。
            result_dict = tool_result.as_dict()

            tool_message = {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(result_dict, ensure_ascii=False),
            }
            self.messages.append(tool_message)
            self.logger.tool_result(call_id, result_dict)
            self.logger.message(tool_message)

        if self.ctx.submitted:
            self.stop_reason = StopReason.SUBMIT
            self.final_text = self.ctx.submission
            return

    def should_stop(self) -> StopReason | None:
        if self.stop_reason is not None:
            return self.stop_reason
        if self.ctx.submitted:
            return StopReason.SUBMIT
        if self.config.max_steps and self.steps >= self.config.max_steps:
            return StopReason.MAX_STEPS
        if self.config.max_cost and self.cost >= self.config.max_cost:
            return StopReason.MAX_COST
        if self.config.max_seconds and time.time() - self._started >= self.config.max_seconds:
            return StopReason.MAX_SECONDS
        return None
