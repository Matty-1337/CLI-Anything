"""Port of AutomationHub scripts/local-ci runner harnessChangeList: prints HARNESS_CHANGES.

gzip+base64 JSON of the pull request's compare patches and its harness labels with who applied
them. A base-branch run gets an empty list with source "main". On a read error it prints nothing
and the harness tool reports the missing list, as local-ci does.
"""

import base64
import gzip
import json
import os
import sys
import urllib.request

HARNESS_LABELS = ["test-removal-approved", "threshold-change-approved", "baseline-update", "test-only"]
HARNESS_APPROVERS = ["Matty-1337"]
CHANGES_MAX_B64 = 96 * 1024


def gh(path):
    req = urllib.request.Request(
        "https://api.github.com/" + path,
        headers={
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def encode(body):
    return base64.b64encode(gzip.compress(json.dumps(body, separators=(",", ":")).encode())).decode()


def payload(files, labels, source, list_truncated=False, merge_base=None):
    items = []
    for f in files or []:
        item = {"filename": f["filename"], "status": f["status"]}
        if f.get("previous_filename"):
            item["previous_filename"] = f["previous_filename"]
        item["patch"] = f["patch"] if isinstance(f.get("patch"), str) else ""
        items.append(item)
    body = {
        "files": items,
        "labels": labels,
        "approvers": HARNESS_APPROVERS,
        "source": source,
        "truncated": bool(list_truncated),
    }
    if merge_base:
        body["mergeBase"] = merge_base
    b64 = encode(body)
    for item in sorted(items, key=lambda i: len(i["patch"]), reverse=True):
        if len(b64) <= CHANGES_MAX_B64:
            break
        if not item["patch"]:
            continue
        item["patch"] = ""
        item["patchDropped"] = True
        body["truncated"] = True
        b64 = encode(body)
    if len(b64) > CHANGES_MAX_B64:
        body["files"] = []
        body["truncated"] = True
        b64 = encode(body)
    return b64


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        print(payload([], [], "main"))
        return
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    pr = event["pull_request"]
    try:
        compare = gh(f"repos/{repo}/compare/{pr['base']['ref']}...{pr['head']['sha']}")
        current = {lbl["name"] for lbl in gh(f"repos/{repo}/pulls/{pr['number']}").get("labels", [])}
        names = sorted(n for n in current if n in HARNESS_LABELS)
        actor = {}
        for page in range(1, 31):
            batch = gh(f"repos/{repo}/issues/{pr['number']}/events?per_page=100&page={page}")
            for ev in batch:
                if ev.get("event") == "labeled" and (ev.get("label") or {}).get("name") in names:
                    actor[ev["label"]["name"]] = (ev.get("actor") or {}).get("login")
            if len(batch) < 100:
                break
        labels = [{"name": n, "actor": actor.get(n)} for n in names]
        files = compare.get("files") or []
        mb = (compare.get("merge_base_commit") or {}).get("sha")
        print(payload(files, labels, "pr", len(files) >= 300, mb))
        print(f"harness change list: {len(files)} file(s), {len(labels)} harness label(s)", file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - any read error leaves the list empty, as local-ci does
        print(f"harness change list unavailable ({error}); the tool reports it", file=sys.stderr)


main()
