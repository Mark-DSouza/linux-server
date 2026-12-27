"""Ends a dry run (ansible-playbook --check) with what its recap leaves out.

Ansible doesn't run commands, scripts and web requests in a dry run, and shows
them as skipped, exactly like tasks that aren't needed. So `changed=0` alone
doesn't mean that a real run would change nothing: this lists the others.

Not listed: tasks with `changed_when: false`, which only check or wait for what a
real run did, and handlers that a listed task would notify, such as a restart.
"""

from ansible import context
from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
name: dry_run
type: notification
short_description: List what a dry run left out
description: Lists the tasks that a dry run skipped and a real run would run.
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "dry_run"

    def __init__(self):
        super().__init__()
        self.names = {}
        self.left_out = []

    def v2_playbook_on_task_start(self, task, is_conditional):
        # Only here are the variables in the name filled in.
        self.names[task._uuid] = task.get_name()

    def v2_playbook_on_handler_task_start(self, task):
        self.v2_playbook_on_task_start(task, False)

    def v2_runner_on_skipped(self, result):
        # Each item of a loop has had its own call.
        if "results" not in result.result:
            self.note(result)

    def v2_runner_item_on_skipped(self, result):
        self.note(result)

    def note(self, result):
        # The reason why a real run would skip the task too. For no_log tasks Ansible
        # hides it from callbacks, so this reads the result behind it. If an update of
        # Ansible moves that, tests/unit/test_dry_run.py fails.
        if result._CallbackTaskResult__utr.skip_reason or result.task.changed_when == [False]:
            return
        host = result.host.get_name()
        if result.task.delegate_to:
            host += f" -> {result.task.delegate_to}"
        label = result.result.get("_ansible_item_label")
        name = self.names.get(result.task._uuid, result.task.get_name())
        self.left_out.append(f"  {host}: {name}" + (f" ({label})" if label is not None else ""))

    def v2_playbook_on_stats(self, stats):
        if not context.CLIARGS.get("check"):
            return
        if self.left_out:
            self._display.display("DRY RUN: a real run would also run these, which Ansible shows as skipped:")
            for line in self.left_out:
                self._display.display(line)
        else:
            self._display.display("DRY RUN: a real run would run nothing else.")
