#!/usr/bin/env python3
"""Claude Code PreToolUse hook: protect production n8n workflows from the agent.

- full_lock: the agent may read these workflows but never modify, execute or publish them
- no_publish: the agent may edit (with approval), but publishing/unpublishing/archiving is human-only

Workflow IDs live in protected.json next to this file. Exit code 2 blocks the tool call
and shows the message to the agent; exit 0 lets it through.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# tools that change or run a workflow (name after the last "__" of the MCP tool)
WRITE = {"update_workflow", "restore_workflow_version", "move_workflows_to_folder",
         "archive_workflow", "publish_workflow", "unpublish_workflow",
         "execute_workflow", "test_workflow"}
PUBLISH = {"publish_workflow", "unpublish_workflow", "archive_workflow"}


def block(msg: str) -> None:
    print("BLOCKED (guard-workflows): " + msg, file=sys.stderr)
    sys.exit(2)


try:
    data = json.load(sys.stdin)
    with open(os.path.join(HERE, "protected.json"), encoding="utf-8") as f:
        cfg = json.load(f)
except Exception as e:  # a broken hook must never break the session
    print(f"guard-workflows: could not read input ({e}), skipped", file=sys.stderr)
    sys.exit(0)

name = data.get("tool_name", "")
if "n8n" not in name:
    sys.exit(0)
tool = name.split("__")[-1]
# match the ID anywhere in the input: tools name the parameter differently
payload = json.dumps(data.get("tool_input", {}), ensure_ascii=False)

for wid, label in cfg.get("full_lock", {}).items():
    if wid in payload and tool in WRITE:
        block(f"{label} ({wid}) is locked. {tool} is not allowed on it; reading is.")

for wid, label in cfg.get("no_publish", {}).items():
    if wid in payload and tool in PUBLISH:
        block(f"{label} ({wid}): publishing, unpublishing and archiving are done by a human.")

sys.exit(0)
