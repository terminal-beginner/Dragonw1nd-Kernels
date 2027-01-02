#!/usr/bin/env python3
"""Capture/replay exact repo project HEADs using a restored .repo object store."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

def run(args, cwd):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()

def projects(root, repo):
    lines = run([repo, "list", "-p"], root).splitlines()
    if not lines or len(set(lines)) != len(lines):
        raise ValueError("empty or duplicate manifest project list")
    result = {}
    for name in sorted(lines):
        p = Path(name)
        if p.is_absolute() or ".." in p.parts or name == ".repo":
            raise ValueError(f"invalid project path: {name}")
        actual = (root / p).resolve()
        if not actual.is_relative_to(root):
            raise ValueError(f"project escapes root: {name}")
        result[name] = actual
    return result

def capture(root, repo):
    return {name: run(["git", "rev-parse", "HEAD"], p)
            for name, p in projects(root, repo).items()}

def replay(root, repo, locked):
    actual = projects(root, repo)
    if actual.keys() != locked.keys():
        raise ValueError("manifest project set changed")
    for name, sha in locked.items():
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"invalid SHA for {name}")
        subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=actual[name], check=True)
    for name, sha in locked.items():
        subprocess.run(["git", "checkout", "--detach", "--force", sha], cwd=actual[name], check=True)
    if capture(root, repo) != locked:
        raise ValueError("source lock replay mismatch")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["capture", "replay"])
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--lock", type=Path, required=True)
    a = p.parse_args()
    root = a.root.resolve()
    if a.mode == "capture":
        lock = capture(root, a.repo)
        a.lock.write_text(json.dumps(lock, sort_keys=True, indent=2) + "\n")
    else:
        lock = json.loads(a.lock.read_text())
        replay(root, a.repo, lock)
    print(hashlib.sha256(a.lock.read_bytes()).hexdigest())

if __name__ == "__main__":
    main()
