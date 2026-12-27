"""Write each task's outcome to $TARGET_RESULTS, for tests/target to judge.

One tab-separated line per task and host: outcome (ok, changed, skipped, failed
or unreachable), host, the variable the task registers, the task's name.
"""

import os
from pathlib import Path

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
name: results
type: notification
short_description: Write each task's outcome to a file
description: Writes one line per task and host to the file named by E(TARGET_RESULTS).
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "results"
    CALLBACK_NEEDS_ENABLED = True

    def v2_playbook_on_start(self, playbook):
        self.file = Path(os.environ["TARGET_RESULTS"])
        self.file.write_text("")
        self.names = {}

    def v2_playbook_on_task_start(self, task, is_conditional):
        # Only here are the variables in the name filled in.
        self.names[task._uuid] = task.name or task.action

    def v2_playbook_on_handler_task_start(self, task):
        self.v2_playbook_on_task_start(task, False)

    def write(self, outcome, result):
        task = result.task
        name = self.names.get(task._uuid, task.name or task.action)
        register = next(iter(task.register or {}), "")
        with self.file.open("a") as file:
            print(outcome, result.host.get_name(), register, name, sep="\t", file=file)

    def v2_runner_on_ok(self, result):
        self.write("changed" if result.is_changed() else "ok", result)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self.write("failed", result)

    def v2_runner_on_skipped(self, result):
        self.write("skipped", result)

    def v2_runner_on_unreachable(self, result):
        self.write("unreachable", result)
