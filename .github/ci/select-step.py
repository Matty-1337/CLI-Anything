"""Port of AutomationHub scripts/local-ci/step-selection: exit 0 to run the step, 1 to skip it.
Usage: select-step.py '<rules json>'  (changed files come from $LOCAL_CI_CHANGED_FILES_B64)."""

import base64
import json
import os
import re
import sys

AGENT = [".agents/", ".claude/", ".cursor/", ".codex/", ".design-skills/"]
rules = json.loads(sys.argv[1])
if os.environ.get("LOCAL_CI_CHANGED_KNOWN") != "1":
    sys.exit(0)
files = [
    f
    for f in base64.b64decode(os.environ.get("LOCAL_CI_CHANGED_FILES_B64", "")).decode().split("\n")
    if f
]
if not files or len(files) > 2000:
    sys.exit(0)
if rules.get("hasSecretScan") and all(any(f.startswith(p) for p in AGENT) for f in files):
    sys.exit(0 if rules.get("secretScan") or rules.get("checksAgentDocs") else 1)


def selected():
    if rules.get("pathsLock"):
        return any(f in rules["pathsLock"] for f in files)
    if rules.get("pathsMatch"):
        try:
            rx = re.compile(rules["pathsMatch"])
        except re.error:
            return True
        return any(rx.search(f) for f in files)
    if not rules.get("paths") and not rules.get("pathsIgnore"):
        return True
    if rules.get("paths"):
        return any(f == p or f.startswith(p) for f in files for p in rules["paths"])
    suffixes = rules.get("pathsIgnoreSuffix") or []
    counted = [f for f in files if not ("/" not in f and any(f.endswith(s) for s in suffixes))]
    if not counted:
        return False
    return any(not any(f.startswith(p) for p in rules["pathsIgnore"]) for f in counted)


sys.exit(0 if selected() else 1)
