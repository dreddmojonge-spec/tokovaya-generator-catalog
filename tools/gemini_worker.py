"""Delegate one frontend task to Gemini and return a reviewable Git patch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
JOBS = ROOT / ".codex-gemini"
CONTRACT = "docs/lead-contract.md"
FRONTEND = ("web/index.html", "web/app.css", "web/app.js")
STRING = {"type": "string"}


def source(path):
    item = ROOT / path
    if item.resolve() != item:
        raise ValueError(f"Expected a local project file: {path}")
    if not item.exists():
        return None
    return item.read_text(encoding="utf-8-sig")


def digest(value):
    return None if value is None else hashlib.sha256(value.encode("utf-8")).hexdigest()


def schema(mode):
    props = {"summary": STRING, "checks": {"type": "array", "items": STRING}}
    if mode == "ui":
        props.update({name: STRING for name in FRONTEND})
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd,
                          check=True, stdout=subprocess.PIPE).stdout


def write_sources(directory, texts):
    for name in FRONTEND:
        content = texts[name]
        if content is not None:
            dest = directory / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content.replace("\r\n", "\n").encode("utf-8"))


def make_patch(before, after):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        git(path, "init", "-q")
        write_sources(path, before)
        git(path, "add", "-A", "-f", "--", ".")
        write_sources(path, after)
        git(path, "add", "-N", "-f", "--", "web/")
        return git(path, "diff", "--no-color", "--no-ext-diff", "--no-textconv",
                   "--src-prefix=a/", "--dst-prefix=b/", "--", "web/")


def validate(result, mode):
    if not isinstance(result, dict) or set(result) != set(schema(mode)["required"]):
        raise ValueError("Incomplete or unexpected fields in structured_output.")
    if not isinstance(result["summary"], str) or not isinstance(result["checks"], list):
        raise ValueError("Invalid report.")
    if not all(isinstance(item, str) for item in result["checks"]):
        raise ValueError("Invalid checks.")
    for name in FRONTEND if mode == "ui" else ():
        if not isinstance(result[name], str) or not result[name].strip():
            raise ValueError(f"Empty or invalid output: {name}")


def run(mode, model, task):
    if not model or not re.fullmatch(r"gemini-[A-Za-z0-9._-]+", model):
        raise ValueError("Choose a Gemini model slug from 'agy models' via --model or GEMINI_MODEL.")
    executable = shutil.which("agy")
    if not executable:
        raise ValueError("Antigravity CLI (agy) is missing on PATH.")
    if mode == "ui" and not shutil.which("git"):
        raise ValueError("Git is missing on PATH.")
    before = {name: source(name) for name in (CONTRACT, *FRONTEND)}
    if not before[CONTRACT]:
        raise ValueError(f"Missing API contract: {CONTRACT}")
    if mode == "review" and not any(before[name] for name in FRONTEND):
        raise ValueError("Integrate the frontend before requesting a review.")
    JOBS.mkdir(exist_ok=True)
    (JOBS / ".gitignore").write_text("*\n", encoding="utf-8")
    job = Path(tempfile.mkdtemp(prefix=mode + "-", dir=JOBS))
    print("JOB=" + job.name, flush=True)
    save_json(job / "baseline.json", {key: digest(value) for key, value in before.items()})
    default_ui = (
        "Build the Russian mobile equipment catalogue and contact form specified in the contract. "
        "Use accessible semantic HTML, responsive CSS and vanilla JavaScript. Serve from /. "
        "Return the entire content of each requested file. Implement the happy path, validation, "
        "loading, empty catalogue, failure, and retry. Use same-origin APIs, system fonts and local assets only."
    )
    default_review = (
        "Review the supplied frontend against the contract. For each finding give the file, the "
        "user action, expected and actual behaviour, and a way to reproduce it. Return findings "
        "in checks; if none, return an empty array. Review by inspection only."
    )
    with tempfile.TemporaryDirectory(prefix="gemini-brief-") as temp:
        cwd = Path(temp)
        save_json(cwd / "brief.json", {"assignment": default_ui if mode == "ui" else default_review,
                                      "additional_request": task, "files": before})
        save_json(cwd / "schema.json", schema(mode))
        prompt = ("Read brief.json in this directory. Complete its assignment using the supplied files. "
                  "Return the result via the specified JSON schema, in Russian for user-facing text and the report. "
                  "Put proposed verification steps in checks. Do not edit files or run commands.")
        reply = subprocess.run(
            [executable, "-p", prompt, "--model", model, "--json-schema", "schema.json",
             "--output-format", "json", "--print-timeout", "6m"],
            cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=390, check=True)
    envelope = json.loads(reply.stdout)
    if not isinstance(envelope, dict) or envelope.get("status") != "SUCCESS":
        raise ValueError("Gemini did not complete successfully. See the CLI diagnostic.")
    result = envelope.get("structured_output")
    validate(result, mode)
    if mode == "ui":
        patch = make_patch(before, result)
        if patch:
            (job / "web.patch").write_bytes(patch)
    save_json(job / "report.json", {"model": model, "summary": result["summary"],
                                    "checks": result["checks"]})
    print(f"Result: {job.relative_to(ROOT)}/report.json", flush=True)


def check(name):
    if not re.fullmatch(r"ui-[a-zA-Z0-9_-]+", name):
        raise ValueError("Pass the UI job identifier printed at launch.")
    job = JOBS / name
    if not (job / "report.json").is_file():
        raise ValueError("This job has no completed report.")
    baseline = json.loads((job / "baseline.json").read_text(encoding="utf-8"))
    for path in (CONTRACT, *FRONTEND):
        if baseline[path] != digest(source(path)):
            raise ValueError(f"Snapshot is out of date: {path}. Review the diff against the current files.")
    patch = job / "web.patch"
    if not patch.exists():
        print("Completed without changes.")
        return
    git(ROOT, "apply", "--check", str(patch))
    print(f"Patch applies cleanly: {patch.relative_to(ROOT)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for mode in ("ui", "review"):
        command = commands.add_parser(mode)
        command.add_argument("--model", default=os.environ.get("GEMINI_MODEL"))
        command.add_argument("--task", default="", help="Optional specific change or review focus")
    commands.add_parser("check").add_argument("job")
    args = parser.parse_args()
    if args.action == "check":
        check(args.job)
    else:
        run(args.action, args.model, args.task)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Gemini worker: {error}", file=sys.stderr)
        sys.exit(1)
