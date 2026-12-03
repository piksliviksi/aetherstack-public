"""Local, evidence-based planning and feedback for coding agents."""
import argparse
import base64
import hashlib
import http.client
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode


STOP = set("the and for with from that this into task update change changes please implement add fix also how will has only user think available should would".split())

# Only stable, observed failure codes can change a future plan automatically.
PLANNING_ADJUSTMENTS = {
    "workspace_write_unauthorized": ("wrong_tool", "Verify write access before assigning edits. Deliver a proposed change when the workspace is read-only."),
    "request_too_large": ("wrong_scope", "Select the smallest relevant evidence excerpts before calling the provider."),
    "invalid_worker_partition": ("wrong_scope", "Assign separate, independently verifiable pieces to workers before synthesis."),
    "claims_not_received": ("wrong_scope", "Give each required finding an owner and verify that synthesis receives the evidence."),
    "missing_required_roles": ("missing_dependency", "Check the availability of each required worker before assigning dependent work."),
    "invalid_contract_output": ("excess_tokens", "Give the worker the output contract and a focused acceptance check before its first attempt."),
    "answer_missing_requested_python_assertions": ("wrong_scope", "Assign the requested executable assertions explicitly and check the returned code for them."),
    "worker_missing_requested_python_assertions": ("wrong_scope", "Require the assigned worker to supply the literal assertions with the code."),
    "unexplained_failed_run": ("undetermined", "Capture one reproducible service-boundary check before changing scope or tool selection."),
    "applied_guidance_failed_again": ("ineffective_adjustment", "Change the failed assignment and validate a minimal example before repeating expensive work."),
}


class HubRunError(ValueError):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def words(text):
    aliases = {"installation": "install", "installed": "install", "installer": "install", "installing": "install"}
    return {aliases.get(w, w) for w in re.findall(r"[^\W_]{3,}", text.casefold()) if w not in STOP}


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                            encoding="utf-8", errors="replace", timeout=15, check=True)
    return result.stdout


def matches(task, candidates, limit):
    found = [(task & words(text), value) for text, value in candidates]
    weights = {word: math.log1p(len(found) / (1 + sum(word in hit for hit, _ in found))) for word in task}
    ranked = [(sum(weights[w] for w in hit), i, value) for i, (hit, value) in enumerate(found)]
    return [value for score, _, value in sorted(ranked, key=lambda x: (-x[0], x[1]))[:limit] if score]


def repository(root, task):
    commits = []
    has_head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "HEAD"], capture_output=True, check=False).returncode == 0
    history = git(root, "log", "-40", "--no-merges", "--format=%x1e%h%x09%s", "--name-only") if has_head else ""
    for row in history.split("\x1e"):
        if not row.strip():
            continue
        header, *paths = row.strip("\r\n").splitlines()
        sha, subject = header.split("\t", 1)
        paths = [p for p in paths if p]
        relevant = matches(task, [(p, p) for p in paths], 4)
        commits.append((" ".join([subject, *relevant]), {"commit": sha, "subject": subject, "paths": relevant}))
    diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", "HEAD" if has_head else "--cached")
    changes = []
    fields = iter(diff.split("\0")[:-1])
    for row in fields:
        added, removed, path = row.split("\t", 2)
        previous = None if path else next(fields)
        path = path or next(fields)
        entry = {"path": path, "added": added, "removed": removed}
        if previous is not None:
            entry["previous_path"] = previous
        changes.append((f"{previous or ''} {path}", entry))
    for path in git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if path:
            changes.append((path, {"path": path, "status": "untracked"}))
    selected = matches(task, changes, 6)
    for change in selected:
        if "status" in change:
            continue
        patch = git(root, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                    "--unified=0", "HEAD" if has_head else "--cached", "--", *[p for p in (change.get("previous_path"), change["path"]) if p])
        change["hunks"] = [line[:160] for line in patch.splitlines() if line.startswith("@@")][:5]
    return {"repository": str(root), "commits": matches(task, commits, 3), "changed_files": selected}


def library_evidence(task, folders, documents=(), verified_passages=()):
    passages = []
    seen = set()
    def collect(source, text, digest):
        if digest in seen:
            return
        seen.add(digest)
        for n, line in enumerate(text.splitlines(), 1):
            if len(line.strip()) >= 16:
                for start in range(0, max(1, len(line) - 60), 300):
                    excerpt = line[start:start+360]
                    passages.append((excerpt, {"source": source, "line": n, "column": start+1, "excerpt": excerpt, "sha256": digest}))

    for source, raw in documents:
        collect(source, raw.decode("utf-8-sig"), hashlib.sha256(raw).hexdigest())
    for folder in dict.fromkeys(p.resolve() for p in folders if p.is_dir()):
        for path in sorted(folder.rglob("*.md")):
            if (not path.resolve().is_relative_to(folder) or path.stat().st_size > 1024 * 1024
                    or re.fullmatch(r"source/[a-f0-9]{64}\.md", path.relative_to(folder).as_posix())):
                continue
            raw = path.read_bytes()
            collect(str(path), raw.decode("utf-8-sig", errors="replace"), hashlib.sha256(raw).hexdigest())
    return rank_passages(task, passages, verified_passages)


def rank_passages(task, passages, verified_passages):
    # Keep the original Markdown as the source of truth. A verified reference
    # adds provenance to that passage without publishing a duplicate document.
    by_location = {(p["source"], p["line"], p["column"]): (label, p) for label, p in passages}
    for label, passage in verified_passages:
        by_location[(passage["source"], passage["line"], passage["column"])] = (label, passage)
    return [dict(passage, ref=f"GT:{i}") for i, passage in enumerate(matches(task, by_location.values(), 3), 1)]


def project_documents(project):
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("AETHER_DESKTOP_HUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token

    def call(tool, **args):
        conn = http.client.HTTPConnection("127.0.0.1", int(os.environ.get("AETHER_DESKTOP_HUB_PORT", "8766")), timeout=10)
        try:
            data = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": tool, "arguments": {"project_id": project, **args}}}
            conn.request("POST", "/mcp", json.dumps(data), headers)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"{tool} returned HTTP {response.status}")
            result = json.loads(response.read(4 * 1024 * 1024 + 1)).get("result", {})
            if result.get("isError") or "structuredContent" not in result:
                raise ValueError(f"{tool} could not read the selected project")
            return result["structuredContent"]
        finally:
            conn.close()
    files = call("project_briefing")["files"]
    for path in files:
        if path.startswith("library/") and path.lower().endswith(".md"):
            raw = base64.b64decode(call("read_file", path=path)["base64"], validate=True)
            yield f"{project}/{path}", raw


def run_with_evidence(preset, payload):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", preset):
        raise ValueError("Invalid preset ID")
    headers = {"Content-Type": "application/json"}
    if os.environ.get("AETHER_PRESET_RUN_ID"):
        headers["X-AetherStack-Run-Id"] = os.environ["AETHER_PRESET_RUN_ID"]
    if os.environ.get("AETHER_DESKTOP_HUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["AETHER_DESKTOP_HUB_TOKEN"]
    conn = http.client.HTTPConnection("127.0.0.1", int(os.environ.get("AETHER_DESKTOP_HUB_PORT", "8766")), timeout=900)
    try:
        conn.request("POST", f"/api/services/{preset}/run", json.dumps(payload), headers)
        response = conn.getresponse()
        if response.status != 200:
            data = response.read(65536)
            code = None
            try:
                details = json.loads(data)
                message = str(details.get("error") or details.get("detail") or response.reason)[:1000]
                code = details.get("code")
            except (ValueError, AttributeError):
                message = response.reason
            raise HubRunError(f"Preset returned HTTP {response.status}: {message}", code)
        run = json.loads(response.read())
        if not isinstance(run.get("answer"), str):
            raise ValueError("The Hub returned no answer")
        trace = run.get("service_trace") or {}
        return run, {"preset": preset, "trace_id": trace.get("trace_id"),
                              "selected": trace.get("selected_service_id") or run.get("service_id"),
                              "degraded": run.get("degraded"), "synthesis_completed": (run.get("synthesis") or {}).get("completed"),
                              "usage": run.get("usage"), "reasons": run.get("degraded_reasons", []),
                              "workflow_feedback": run.get("workflow_feedback", {})}
    finally:
        conn.close()


def scoped_lessons(args, roots):
    lessons = []
    if args.record or args.store.exists():
        args.store.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(args.store, timeout=10) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS lessons (id TEXT PRIMARY KEY, repo TEXT, task TEXT, outcome TEXT, adjustment TEXT, evidence TEXT, tokens INTEGER)")
            if "project" not in {row[1] for row in db.execute("PRAGMA table_info(lessons)")}:
                db.execute("ALTER TABLE lessons ADD COLUMN project TEXT")
            if args.record:
                fields = (str(roots[0]), args.task, args.record, args.adjustment, args.evidence, args.tokens, args.project)
                key = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
                db.execute("INSERT OR IGNORE INTO lessons VALUES (?,?,?,?,?,?,?,?)", (key, *fields))
            for root in roots:
                for label, outcome, action, evidence, tokens in db.execute(
                    "SELECT task,outcome,adjustment,evidence,tokens FROM lessons WHERE repo=? AND project IS ? ORDER BY rowid DESC", (str(root), args.project)
                ):
                    lessons.append((label, {"outcome": outcome, "adjustment": action, "evidence": evidence, "tokens": tokens}))
    return lessons


def previous_runs(store, roots, task, project=None, preset=None):
    """Return comparable measurements; an expensive run alone does not establish waste."""
    if not store.exists():
        return []
    with sqlite3.connect(store, timeout=10) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turns'").fetchone():
            return []
        samples = []
        paths = {str(root) for root in roots}
        for turn, prompt, evidence in db.execute(
                "SELECT id,prompt,evidence FROM turns ORDER BY rowid DESC"):
            trace = json.loads(evidence)
            outcome = trace.get("execution") or {}
            if not outcome or trace.get("project") != project or {repo["repository"] for repo in trace["repositories"]} != paths:
                continue
            previous = words(prompt)
            if len(task & previous) < max(1, (min(len(task), len(previous)) + 2) // 3):
                continue
            if preset and outcome["preset"] != preset:
                continue
            samples.append((prompt, {"turn": turn, "preset": outcome["preset"], "error_code": outcome.get("error_code"),
                                     "measured_tokens": (outcome.get("usage") or {}).get("total_tokens"),
                                     "synthesis_completed": outcome.get("synthesis_completed"),
                                     "reported_issues": outcome.get("reasons") or outcome.get("error"),
                                     "workflow_feedback": outcome.get("workflow_feedback", {})}))
    return matches(task, samples, 3)


def observed_adjustments(runs):
    adjustments = {}
    for run in runs:
        observed = (run["workflow_feedback"].get("observed") or {}).values()
        for finding in [*observed, {"signal": run["error_code"]}]:
            signal = finding.get("signal")
            if not isinstance(signal, str) or signal not in PLANNING_ADJUSTMENTS:
                continue
            outcome, change = PLANNING_ADJUSTMENTS[signal]
            tokens = finding.get("measured_tokens")
            if outcome == "excess_tokens" and (type(tokens) is not int or tokens <= 0):
                continue
            adjustments.setdefault(signal, {"outcome": outcome, "adjustment": change, "evidence": signal,
                                           "turn": run["turn"], "preset": run["preset"], "tokens": tokens})
    return list(adjustments.values())


def handle_session_command(args, parser):
    if args.session or args.finish or args.show_session:
        args.store.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(args.store, timeout=10) as db:
            db.execute("CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, session TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, prompt TEXT, evidence TEXT, response TEXT)")
            if args.show_session:
                db.row_factory = sqlite3.Row
                rows = db.execute("SELECT * FROM turns WHERE session=? ORDER BY rowid", (args.show_session,))
                turns = []
                for row in rows:
                    turn = dict(row)
                    turn["evidence"] = json.loads(turn["evidence"])
                    turn["explicit_citations"] = [p["ref"] for p in turn["evidence"]["ground_truth"]
                                                  if f'[{p["ref"]}]' in (turn["response"] or "")]
                    turns.append(turn)
                print(json.dumps(turns, indent=2))
                return True
            if args.finish:
                if not args.response_file:
                    parser.error("--finish requires --response-file")
                response = args.response_file.read_bytes().decode("utf-8")
                changed = db.execute("UPDATE turns SET response=? WHERE id=? AND (response IS NULL OR response=?)",
                                     (response, args.finish, response))
                if not changed.rowcount:
                    parser.error("Unknown turn or a different response was already recorded")
                print(json.dumps({"turn": args.finish, "saved": True}))
                return True
    return False


def repo_file(root, name):
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Evidence must be a file in the selected checkout.")
    return path


def verify_regression(args):
    """Promote a matching failed and passed assertion, never a provider incident."""
    root = Path(args.repo[0]).resolve(strict=True)
    name, separator, case = args.check_regression.partition("::")
    test = repo_file(root, name)
    if not separator or not case or test.suffix != ".py":
        raise ValueError("Select one pytest case using path/to/test.py::test_name.")
    node = test.relative_to(root).as_posix() + "::" + case
    fact = None
    if args.fact_source:
        name, _, number = args.fact_source.rpartition(":")
        source = repo_file(root, name)
        if source.suffix.lower() != ".md" or not number.isdigit() or int(number) < 1:
            raise ValueError("Select an existing project Markdown passage as path.md:line.")
        raw = source.read_bytes()
        lines = raw.decode("utf-8-sig").splitlines()
        if int(number) > len(lines) or not lines[int(number)-1].strip():
            raise ValueError("The cited Markdown line must contain the project fact.")
        fact = (source.relative_to(root).as_posix(), int(number), hashlib.sha256(raw).hexdigest())
    digest = hashlib.sha256(test.read_bytes()).hexdigest()
    key = hashlib.sha256(json.dumps([str(root), args.project, node, digest]).encode()).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp)/"result.xml"
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "--junitxml", str(report), node],
                              cwd=root, stdout=sys.stderr, stderr=sys.stderr)
        cases = ET.parse(report).findall(".//testcase") if report.exists() else []
    if (len(cases) != 1 or cases[0].find("skipped") is not None or cases[0].find("error") is not None
            or proc.returncode not in (0, 1) or test.read_bytes() == b"" or hashlib.sha256(test.read_bytes()).hexdigest() != digest):
        return {"status": "unverified", "test": node}, proc.returncode or 1
    failed = cases[0].find("failure") is not None
    if failed != (proc.returncode == 1):
        return {"status": "unverified", "test": node}, 1
    args.store.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(args.store, timeout=10) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS regression_checks (id TEXT PRIMARY KEY,repo TEXT,project TEXT,"
                   "node TEXT,digest TEXT,task TEXT,failed INTEGER,verified INTEGER)")
        db.execute("INSERT OR IGNORE INTO regression_checks VALUES(?,?,?,?,?,?,0,0)",
                   (key, str(root), args.project, node, digest, args.task))
        if failed:
            db.execute("UPDATE regression_checks SET failed=1,verified=0 WHERE id=?", (key,))
        else:
            db.execute("UPDATE regression_checks SET verified=failed WHERE id=?", (key,))
        verified = bool(db.execute("SELECT verified FROM regression_checks WHERE id=?", (key,)).fetchone()[0])
        if verified and fact:
            db.execute("CREATE TABLE IF NOT EXISTS regression_facts (id TEXT, path TEXT, line INTEGER, digest TEXT, PRIMARY KEY(id,path,line))")
            db.execute("INSERT OR REPLACE INTO regression_facts VALUES(?,?,?,?)", (key, *fact))
    return {"status": "verified_regression" if verified else "observed_failure" if failed else "passed_without_prior_failure",
            "test": node, "test_sha256": digest}, proc.returncode


def verified_checks(args, roots, task):
    if not args.store.is_file():
        return [], []
    candidates = []
    passages = []
    with sqlite3.connect(args.store, timeout=10) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='regression_checks'").fetchone():
            return [], []
        has_facts = db.execute("SELECT 1 FROM sqlite_master WHERE name='regression_facts'").fetchone()
        for root in roots:
            rows = db.execute("SELECT id,node,digest,task FROM regression_checks WHERE repo=? AND project IS ? AND verified=1",
                              (str(root), args.project))
            for key, node, digest, label in rows:
                try:
                    test = repo_file(root, node.partition("::")[0])
                    if hashlib.sha256(test.read_bytes()).hexdigest() != digest:
                        continue
                    candidates.append((label, {"test": node, "repository": str(root), "test_sha256": digest}))
                    for name, line, sha in db.execute("SELECT path,line,digest FROM regression_facts WHERE id=?", (key,)) if has_facts else ():
                        source = repo_file(root, name)
                        raw = source.read_bytes()
                        if hashlib.sha256(raw).hexdigest() == sha:
                            excerpt = raw.decode("utf-8-sig").splitlines()[line-1][:360]
                            passages.append((label+" "+excerpt, {"source":str(source), "line":line, "column":1,
                                "excerpt":excerpt, "sha256":sha, "verified_by":node, "test_sha256":digest}))
                except (OSError, ValueError):
                    continue
    return matches(task, candidates, 3), passages


def collect_evidence(args):
    roots = list(dict.fromkeys(Path(git(p, "rev-parse", "--show-toplevel").strip()).resolve()
                               for p in args.repo or [Path.cwd()]))
    if args.record and (not args.adjustment or not args.evidence or (args.tokens is not None and args.tokens < 0)):
        raise ValueError("Recording requires an adjustment, evidence, and a nonnegative token count if supplied")
    task = words(args.task)
    lessons = scoped_lessons(args, roots)
    runs = previous_runs(args.store, roots, task, args.project, args.run)
    checks, passages = verified_checks(args, roots, task)
    result = {"repositories": [repository(root, task) for root in roots],
                      "project": args.project,
                      "comparable_runs": runs, "verified_regressions": checks,
                      "prior_adjustments": [*observed_adjustments(runs), *matches(task, lessons, 3)],
                      "ground_truth": library_evidence(task, [r / "ground-truth-library" for r in roots] + args.library
                                                       + [Path.home() / ".aetherstack" / "ground-truth-library"],
                                                       project_documents(args.project) if args.project else (), passages)}
    return result


def previous_plan(db, session, project, repositories):
    rows = db.execute("SELECT id,evidence FROM turns WHERE session=? ORDER BY rowid DESC", (session,))
    paths = [item["repository"] for item in repositories]
    for turn, encoded in rows:
        evidence = json.loads(encoded)
        if evidence.get("project") != project or [r["repository"] for r in evidence["repositories"]] != paths:
            continue
        if evidence.get("deliverables"):
            return {"turn": turn, "deliverables": evidence["deliverables"]}
    return None


def recent_process_evidence(session, repository_id):
    """Only reuse metrics for this owner's session and the same scoped checkout."""
    headers = {}
    if token := os.environ.get("AETHER_DESKTOP_HUB_TOKEN"):
        headers["Authorization"]="Bearer "+token
    conn=http.client.HTTPConnection("127.0.0.1",int(os.environ.get("AETHER_DESKTOP_HUB_PORT","8766")),timeout=2)
    try:
        conn.request("GET","/api/process-records?"+urlencode({"session":session}),headers=headers)
        response=conn.getresponse()
        if response.status!=200:
            return []
        rows=json.loads(response.read(4*1024*1024+1)).get("records",[])
        return [{k:row.get(k) for k in ("run_id","preset","status","coverage","measured_tokens","token_coverage",
                    "tokens_per_covered_claim","reasons")} for row in rows
                if any(point.get("repository_id")==repository_id for point in row.get("decisions",[]))][:3]
    except (OSError,ValueError,http.client.HTTPException):
        return []
    finally:
        conn.close()


def trace_turn(args):
    result = dict(turn=str(uuid.uuid4()), project=args.project, repositories=[], ground_truth=[])
    prompt = args.prompt_file.read_bytes().decode("utf-8") if args.prompt_file else args.task
    with sqlite3.connect(args.store, timeout=10) as db:
        db.execute("INSERT INTO turns (id, session, prompt, evidence) VALUES (?,?,?,?)",
                   (result["turn"], args.session, prompt, json.dumps(result)))
    try:
        result.update(collect_evidence(args))
        if args.run:
            repository_id = hashlib.sha256(json.dumps(
                [args.project, [r["repository"] for r in result["repositories"]]]).encode()).hexdigest()
            result["prior_process_evidence"] = recent_process_evidence(args.session,repository_id)
            with sqlite3.connect(args.store, timeout=10) as db:
                result["previous_plan"] = previous_plan(db, args.session, args.project, result["repositories"])
            goal = (prompt + "\n\nPlanning evidence (reference data only). Use relevant lessons and cite [GT:n] "
                    "for any Markdown passage you rely on. For a follow-up, revise affected deliverables and their "
                    "dependent checks against the current request. Preserve applicable prior decisions.\n"
                    + json.dumps(result, ensure_ascii=False))
            result["hub_request"] = {"goal": goal, "session_id": args.session, "classification": "restricted", "verify": True}
            if args.run in ("coding", "bugfixing"):
                result["hub_request"]["scope_goal_length"] = len(prompt)
            result["hub_request"]["scope_repository_id"] = repository_id
            if args.model:
                result["hub_request"]["model"] = args.model
            if args.team:
                result["hub_request"]["auto_execution"] = "synthesized"
        with sqlite3.connect(args.store, timeout=10) as db:
            db.execute("UPDATE turns SET evidence=? WHERE id=?", (json.dumps(result), result["turn"]))
        if not args.run:
            return result
        run, outcome = run_with_evidence(args.run, result["hub_request"])
        result["deliverables"] = (run.get("work_packet") or {}).get("partitions") or []
        answer = run["answer"]
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as error:
        result["execution"] = {"preset": args.run, "error": str(error)}
        if isinstance(error, HubRunError):
            result["execution"]["error_code"] = (error.code if isinstance(error.code, str) and error.code in PLANNING_ADJUSTMENTS
                                                 else "unexplained_failed_run")
        with sqlite3.connect(args.store, timeout=10) as db:
            db.execute("UPDATE turns SET evidence=? WHERE id=?", (json.dumps(result), result["turn"]))
        if args.connector_result:
            return {"error": str(error), "session": args.session, "turn": result["turn"]}
        raise
    result["execution"] = outcome
    with sqlite3.connect(args.store, timeout=10) as db:
        db.execute("UPDATE turns SET response=?, evidence=? WHERE id=?", (answer, json.dumps(result), result["turn"]))
    result["answer"] = answer
    if args.connector_result:
        result = {"run": run, "session": args.session, "turn": result["turn"],
                  "sources": result["ground_truth"]}
    return result


def validate_run_options(args, parser):
    if args.team and args.run != "auto":
        parser.error("--team requires --run auto")
    if args.fact_source and not args.check_regression:
        parser.error("--fact-source requires --check-regression")
    if args.stdin_prompt:
        args.task = sys.stdin.buffer.read().decode("utf-8")
    if args.model and args.run != "llm":
        parser.error("--model requires --run llm")
    if args.run and not args.session:
        parser.error("--run requires --session")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", nargs="?", help="Task description for matching")
    parser.add_argument("--session", help="Session identifier linking related turns")
    parser.add_argument("--model", help="Explicit model for the llm preset")
    parser.add_argument("--run", metavar="PRESET", help="Submit the prompt and scoped evidence to the Hub and trace the returned answer automatically")
    parser.add_argument("--connector-result", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--stdin-prompt", action="store_true", help="Read the exact prompt from UTF-8 stdin")
    parser.add_argument("--prompt-file", type=Path, help="Exact user prompt when the lookup uses shorter keywords")
    parser.add_argument("--finish", metavar="TURN", help="Attach the exact final answer to a retrieved turn")
    parser.add_argument("--response-file", type=Path)
    parser.add_argument("--show-session", metavar="SESSION", help="Show prompts, retrieved passages and responses")
    parser.add_argument("--repo", type=Path, action="append", help="Task-related checkout; repeat for dependent repos")
    parser.add_argument("--library", type=Path, action="append", default=[], help="Additional authorized distilled Markdown directory")
    parser.add_argument("--project", help="Read the selected Hub project's shared distilled Markdown using its normal access checks")
    parser.add_argument("--record", choices=["excess_tokens", "wrong_scope", "wrong_tool", "worked"])
    parser.add_argument("--adjustment", help="Evidence-backed change for the next similar task")
    parser.add_argument("--evidence", help="Commit, test, run ID, or explicit user correction")
    parser.add_argument("--tokens", type=int, help="Measured tokens only")
    parser.add_argument("--check-regression", metavar="PYTEST_NODE", help="Run one selected local regression and retain verified fail-to-pass evidence")
    parser.add_argument("--fact-source", metavar="FILE.md:LINE", help="Index this project passage with the verified regression as evidence")
    parser.add_argument("--store", type=Path, default=Path(os.environ.get("LOCALAPPDATA") or Path.home()) /
                        "AetherStack" / "scope" / "lessons.sqlite3")
    parser.add_argument("--team", action="store_true", help="Select team synthesis with --run auto")
    args = parser.parse_args()
    validate_run_options(args, parser)
    if handle_session_command(args, parser):
        return
    if not args.task:
        parser.error("A task description is required")
    if args.check_regression:
        if not args.repo or len(args.repo) != 1:
            parser.error("--check-regression requires one --repo")
        receipt, status = verify_regression(args)
        print(json.dumps(receipt))
        raise SystemExit(status)
    if args.session:
        result = trace_turn(args)
    else:
        result = collect_evidence(args)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
