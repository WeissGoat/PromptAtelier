"""CLI client for PromptAtelier Compare Studio v2 (run from repo root)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import requests

ACTIVE_JOB_STATUSES = {"queued", "running", "cancelling"}


def _read_dev_web_state() -> dict[str, Any]:
    try:
        data = json.loads(Path("runtime/dev_web.json").read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def resolve_urls(explicit_server: str | None = None) -> tuple[str, str]:
    """Return (api_root_url, frontend_base_url) e.g. ('http://127.0.0.1:53211/api', 'http://127.0.0.1:53173')."""
    dev_state = _read_dev_web_state()
    raw_server = explicit_server or os.environ.get("PROMPTATELIER_URL")
    if not raw_server:
        port = int(dev_state.get("backend_port") or 53211)
        raw_server = f"http://127.0.0.1:{port}"
    raw_server = raw_server.strip().rstrip("/")
    api_base = raw_server.removesuffix("/api") + "/api"

    parsed = urlsplit(api_base)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("--server must be an HTTP(S) backend URL without query or fragment")

    fe_port = int(dev_state.get("frontend_port") or 53173)
    host = parsed.hostname or "127.0.0.1"
    frontend_base = f"{parsed.scheme}://{host}:{fe_port}"
    return api_base, frontend_base


def _load_structured_file(path_or_dash: str) -> Any:
    if path_or_dash == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(path_or_dash).read_text(encoding="utf-8-sig")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise ValueError(f"Input is not valid JSON and PyYAML is not installed: {path_or_dash}") from exc
        data = yaml.safe_load(raw_text)
        if not isinstance(data, (dict, list)):
            raise ValueError(f"YAML/JSON input must decode to an object or list: {path_or_dash}")
        return data


def _split_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    parts = [p.strip() for p in value.split(",") if p.strip()]
    return parts or None


class ApiError(ValueError):
    def __init__(self, status: int, payload: Any):
        self.status = status
        self.payload = payload
        super().__init__(f"HTTP {status}: {json.dumps(payload, ensure_ascii=False)}")


class CompareClient:
    def __init__(self, server: str | None = None):
        self.api_base, self.frontend_base = resolve_urls(server)
        self.session = requests.Session()
        self.session.trust_env = False

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        timeout: float = 30,
    ) -> dict[str, Any]:
        parsed = urlsplit(path)
        if (
            not path.startswith("/")
            or path.startswith("//")
            or parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or ".." in parsed.path.split("/")
        ):
            raise ValueError("Use a path relative to /api, for example /compare/v2/index")
        try:
            resp = self.session.request(
                method,
                self.api_base + path,
                json=body,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise ValueError(
                f"Request to {self.api_base}{path} failed ({type(exc).__name__}); "
                "check backend status and avoid blindly retrying writes."
            ) from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise ValueError(
                f"HTTP {resp.status_code}: non-JSON response from {self.api_base}{path}"
            ) from exc

        if not resp.ok:
            raise ApiError(resp.status_code, payload)
        if not isinstance(payload, dict):
            raise TypeError(f"Expected JSON object from {path}")
        return payload

    def wait_job(self, job_id: str, *, timeout: float = 120.0, poll_interval: float = 1.5) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.5, timeout)
        path = f"/jobs/{quote(job_id, safe='')}"
        while True:
            remaining = deadline - time.monotonic()
            job = self.request("GET", path, timeout=max(0.5, min(30.0, remaining)))
            if job.get("status") not in ACTIVE_JOB_STATUSES:
                return job
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {**job, "wait_timed_out": True}
            time.sleep(min(poll_interval, remaining))
            if time.monotonic() >= deadline:
                latest = self.request("GET", path, timeout=10.0)
                return latest if latest.get("status") not in ACTIVE_JOB_STATUSES else {**latest, "wait_timed_out": True}

    def build_web_url(self, exp_id: str, *, view: str = "diff-group") -> dict[str, Any]:
        summary = self.request("GET", f"/compare/v2/experiments/{quote(exp_id, safe='')}/summary")
        artist_id = summary.get("artistId") or ""
        query = urlencode({"artist": artist_id, "exp": exp_id, "view": view})
        url = f"{self.frontend_base}/#/compare?{query}"
        return {
            "experimentId": exp_id,
            "experimentName": summary.get("name"),
            "artistId": artist_id,
            "artistName": summary.get("artistName"),
            "view": view,
            "url": url,
        }


def bounded_timeout(value: str) -> float:
    number = float(value)
    if not 0 < number <= 600:
        raise argparse.ArgumentTypeError("timeout must be > 0 and <= 600 seconds")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", help="Backend URL; defaults to runtime/dev_web.json")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("index", help="List artists and experiment summaries")

    p_summary = sub.add_parser("summary", help="Get compact experiment summary & scoreboard")
    p_summary.add_argument("exp_id")

    p_cases = sub.add_parser("cases", help="List experiment cases (compact paginated)")
    p_cases.add_argument("exp_id")
    p_cases.add_argument("--offset", type=int, default=0)
    p_cases.add_argument("--limit", type=int, default=20)
    p_cases.add_argument("--full", action="store_true", help="Return full untruncated prompts")

    p_diff = sub.add_parser("diff-groups", help="Fetch actual-diff grouped cells for an artist")
    p_diff.add_argument("artist_id")
    p_diff.add_argument("--exp", dest="experiment_id")
    p_diff.add_argument("--group-by", choices=["actual_diff", "variant"], default="actual_diff")

    p_fb = sub.add_parser("feedback", help="Read user ratings (★/✓/✗) and notes")
    p_fb.add_argument("exp_id")
    p_fb.add_argument("--ratings", help="Comma-separated filter: star,pass,fail")
    p_fb.add_argument("--no-notes", action="store_true", help="Exclude unrated cells that only have notes")

    p_insp = sub.add_parser("inspect-image", help="Inspect a local PNG's prompt, params, and Vibe")
    p_insp.add_argument("path")

    p_url = sub.add_parser("web-url", help="Print direct clickable Web UI URL for an experiment")
    p_url.add_argument("exp_id")
    p_url.add_argument("--view", choices=["matrix", "diff-group", "case-focus"], default="diff-group")

    p_plan = sub.add_parser("apply-plan", help="Declaratively build/update experiment & run dry-run preview")
    p_plan.add_argument("--file", required=True, help="JSON/YAML plan file path, or '-' for stdin")

    p_imp_c = sub.add_parser("import-cases", help="Import cases from paths, folder, history, or experiment")
    p_imp_c.add_argument("exp_id")
    p_imp_c.add_argument("--source", required=True, choices=["paths", "folder", "history", "experiment"])
    p_imp_c.add_argument("--file", help="Optional JSON/YAML file with full options")
    p_imp_c.add_argument("--paths", nargs="+", help="PNG paths for source=paths")
    p_imp_c.add_argument("--folder", help="Folder path for source=folder")
    p_imp_c.add_argument("--limit", type=int)
    p_imp_c.add_argument("--offset", type=int, default=0)
    p_imp_c.add_argument("--sample", choices=["first", "evenly", "random"], default="first")
    p_imp_c.add_argument("--seed", type=int)
    p_imp_c.add_argument("--artist", help="Artist filter (folder or history)")
    p_imp_c.add_argument("--run-id", help="History runId for source=history")
    p_imp_c.add_argument("--source-exp", help="Source experimentId for source=experiment")
    p_imp_c.add_argument("--ratings", help="Comma-separated ratings filter (e.g. star,pass)")
    p_imp_c.add_argument("--use-result-image", action="store_true", help="Use generated cell images as new cases")

    p_imp_f = sub.add_parser("import-folder", help="Scan or commit an external script compare directory")
    p_imp_f.add_argument("path")
    p_imp_f.add_argument("--scan-only", action="store_true")
    p_imp_f.add_argument("--target-exp", help="Append to existing experiment ID instead of creating new")
    p_imp_f.add_argument("--artist-mode", choices=["auto_split", "single_artist"], default="auto_split")
    p_imp_f.add_argument("--artist", help="Target artist name for single_artist mode")
    p_imp_f.add_argument("--exp-name", help="Custom experiment name")
    p_imp_f.add_argument("--limit", type=int, default=100)
    p_imp_f.add_argument("--offset", type=int, default=0)

    p_bv = sub.add_parser("build-variants", help="Build sweep/matrix/ablate/seed variants on an experiment")
    p_bv.add_argument("exp_id")
    p_bv.add_argument("--file", required=True, help="JSON/YAML file with builders list (or object with builders)")
    p_bv.add_argument("--replace-non-baseline", action="store_true")

    p_brief = sub.add_parser("set-brief", help="Update experiment goal/hypothesis/conclusion shown in Web UI")
    p_brief.add_argument("exp_id")
    p_brief.add_argument("--goal")
    p_brief.add_argument("--hypothesis")
    p_brief.add_argument("--plan-summary")
    p_brief.add_argument("--conclusion")
    p_brief.add_argument("--tags", help="Comma-separated tags")
    p_brief.add_argument("--updated-by", default="Agent")

    p_prev = sub.add_parser("preview-run", help="Dry-run preview showing exact runnable count & skipped cells")
    p_prev.add_argument("exp_id")
    p_prev.add_argument("--case-ids", help="Comma-separated case IDs")
    p_prev.add_argument("--variant-ids", help="Comma-separated variant IDs")
    p_prev.add_argument("--only-failed", action="store_true")
    p_prev.add_argument("--no-skip-completed", action="store_true")
    p_prev.add_argument("--sample-limit", type=int, default=6)

    p_run = sub.add_parser("run", help="Start background image generation batch")
    p_run.add_argument("exp_id")
    p_run.add_argument("--case-ids", help="Comma-separated case IDs (e.g. smoke test 2 cases)")
    p_run.add_argument("--variant-ids", help="Comma-separated variant IDs")
    p_run.add_argument("--only-failed", action="store_true")
    p_run.add_argument("--no-skip-completed", action="store_true")
    p_run.add_argument("--interval", type=float, default=0.0, help="Seconds between requests")
    p_run.add_argument("--jitter", type=float, default=0.0, help="Random jitter seconds added to interval")
    p_run.add_argument("--wait", action="store_true", help="Wait for job completion (bounded by --timeout)")
    p_run.add_argument("--timeout", type=bounded_timeout, default=180.0)

    p_wait = sub.add_parser("wait", help="Wait for an existing job without resubmitting")
    p_wait.add_argument("job_id")
    p_wait.add_argument("--timeout", type=bounded_timeout, default=180.0)
    p_wait.add_argument("--poll", type=float, default=1.5)

    p_js = sub.add_parser("job-status", help="Inspect current job status & counts")
    p_js.add_argument("job_id")

    p_cancel = sub.add_parser("cancel", help="Cancel a running compare job")
    p_cancel.add_argument("job_id")

    p_res = sub.add_parser("resume", help="Resume an interrupted/cancelled compare job")
    p_res.add_argument("job_id")
    p_res.add_argument("--wait", action="store_true")
    p_res.add_argument("--timeout", type=bounded_timeout, default=180.0)

    p_sim = sub.add_parser("compute-similarity", help="Compute/backfill grayscale + dHash similarity for experiment")
    p_sim.add_argument("exp_id")
    p_sim.add_argument("--force", action="store_true", help="Recompute even if similarity is already cached")

    p_api = sub.add_parser("api", help="Send raw API request relative to /api (or /compare/v2)")
    p_api.add_argument("method", choices=["GET", "POST", "PUT", "PATCH", "DELETE"])
    p_api.add_argument("path")
    p_api.add_argument("--data", help="Inline JSON string")
    p_api.add_argument("--file", help="Path to JSON/YAML body")

    for sp in sub.choices.values():
        sp.add_argument("--output", type=Path, help="Save JSON output to UTF-8 file")

    args = parser.parse_args(argv)
    try:
        client = CompareClient(args.server)
        with client.session:
            cmd = args.command
            if cmd == "index":
                result = client.request("GET", "/compare/v2/index")
            elif cmd == "summary":
                result = client.request("GET", f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/summary")
            elif cmd == "cases":
                q = urlencode({"offset": args.offset, "limit": args.limit, "compact": str(not args.full).lower()})
                result = client.request("GET", f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/cases?{q}")
            elif cmd == "diff-groups":
                params = {"group_by": args.group_by}
                if args.experiment_id:
                    params["experiment_id"] = args.experiment_id
                result = client.request(
                    "GET",
                    f"/compare/v2/artists/{quote(args.artist_id, safe='')}/diff-groups?{urlencode(params)}",
                )
            elif cmd == "feedback":
                params = {"include_notes": str(not args.no_notes).lower()}
                if args.ratings:
                    params["ratings"] = args.ratings
                result = client.request(
                    "GET",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/feedback?{urlencode(params)}",
                )
            elif cmd == "inspect-image":
                result = client.request("POST", "/compare/v2/inspect-path", body={"path": args.path})
            elif cmd == "web-url":
                result = client.build_web_url(args.exp_id, view=args.view)
            elif cmd == "apply-plan":
                plan_body = _load_structured_file(args.file)
                result = client.request("POST", "/compare/v2/plan/apply", body=plan_body, timeout=60)
            elif cmd == "import-cases":
                body: dict[str, Any] = _load_structured_file(args.file) if args.file else {}
                body["source"] = args.source
                if args.paths:
                    body["paths"] = args.paths
                if args.folder:
                    body["path"] = args.folder
                if args.limit is not None:
                    body["limit"] = args.limit
                if args.offset:
                    body["offset"] = args.offset
                if args.sample:
                    body.setdefault("sample", args.sample)
                if args.seed is not None:
                    body["seed"] = args.seed
                if args.artist:
                    body["artistFilter" if args.source == "folder" else "artist"] = args.artist
                if args.run_id:
                    body["runId"] = args.run_id
                if args.source_exp:
                    body["sourceExperimentId"] = args.source_exp
                if args.ratings:
                    body["ratings"] = _split_csv(args.ratings)
                if args.use_result_image:
                    body["useResultImage"] = True
                result = client.request(
                    "POST",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/cases/import",
                    body=body,
                    timeout=60,
                )
            elif cmd == "import-folder":
                if args.scan_only:
                    result = client.request(
                        "POST",
                        "/compare/v2/import-folder/scan",
                        body={"path": args.path, "limit": args.limit, "offset": args.offset},
                        timeout=60,
                    )
                else:
                    body = {
                        "path": args.path,
                        "artistMode": args.artist_mode,
                        "limit": args.limit,
                        "offset": args.offset,
                    }
                    if args.artist:
                        body["artistName"] = args.artist
                    if args.exp_name:
                        body["experimentName"] = args.exp_name
                    if args.target_exp:
                        body["targetExperimentId"] = args.target_exp
                    result = client.request("POST", "/compare/v2/import-folder/commit", body=body, timeout=120)
            elif cmd == "build-variants":
                loaded = _load_structured_file(args.file)
                if isinstance(loaded, list):
                    body = {"builders": loaded}
                elif isinstance(loaded, dict):
                    body = dict(loaded)
                else:
                    raise ValueError("build-variants input must be a JSON object or list")
                if args.replace_non_baseline:
                    body["replaceNonBaseline"] = True
                result = client.request(
                    "POST",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/variants/build",
                    body=body,
                )
            elif cmd == "set-brief":
                body = {"updatedBy": args.updated_by}
                if args.goal is not None:
                    body["goal"] = args.goal
                if args.hypothesis is not None:
                    body["hypothesis"] = args.hypothesis
                if args.plan_summary is not None:
                    body["planSummary"] = args.plan_summary
                if args.conclusion is not None:
                    body["conclusion"] = args.conclusion
                if args.tags is not None:
                    body["tags"] = _split_csv(args.tags) or []
                result = client.request(
                    "PATCH",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/brief",
                    body=body,
                )
            elif cmd == "preview-run":
                body = {
                    "caseIds": _split_csv(args.case_ids),
                    "variantIds": _split_csv(args.variant_ids),
                    "onlyFailed": bool(args.only_failed),
                    "skipCompleted": not args.no_skip_completed,
                    "sampleLimit": args.sample_limit,
                }
                result = client.request(
                    "POST",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/preview-run",
                    body=body,
                )
            elif cmd == "run":
                body = {
                    "caseIds": _split_csv(args.case_ids),
                    "variantIds": _split_csv(args.variant_ids),
                    "onlyFailed": bool(args.only_failed),
                    "skipCompleted": not args.no_skip_completed,
                    "frameInterval": args.interval,
                    "frameIntervalJitter": args.jitter,
                }
                job = client.request(
                    "POST",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/run",
                    body=body,
                )
                result = client.wait_job(job["id"], timeout=args.timeout) if args.wait else job
            elif cmd == "wait":
                result = client.wait_job(args.job_id, timeout=args.timeout, poll_interval=args.poll)
            elif cmd == "job-status":
                result = client.request("GET", f"/jobs/{quote(args.job_id, safe='')}")
            elif cmd == "cancel":
                result = client.request("POST", f"/compare/v2/jobs/{quote(args.job_id, safe='')}/cancel", body={})
            elif cmd == "resume":
                job = client.request("POST", f"/compare/v2/jobs/{quote(args.job_id, safe='')}/resume", body={})
                result = client.wait_job(job["id"], timeout=args.timeout) if args.wait else job
            elif cmd == "compute-similarity":
                result = client.request(
                    "POST",
                    f"/compare/v2/experiments/{quote(args.exp_id, safe='')}/compute-similarity",
                    body={"force": bool(args.force)},
                    timeout=120,
                )
            elif cmd == "api":
                req_path = args.path
                if not (
                    req_path.startswith("/compare/")
                    or req_path.startswith("/jobs/")
                    or req_path.startswith("/image-meta/")
                    or req_path.startswith("/history/")
                ):
                    req_path = "/compare/v2" + (req_path if req_path.startswith("/") else f"/{req_path}")
                body = None
                if args.file:
                    body = _load_structured_file(args.file)
                elif args.data:
                    body = json.loads(args.data)
                result = client.request(args.method, req_path, body=body)
            else:
                raise ValueError(f"Unknown command: {cmd}")

        encoded = json.dumps(result, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded + "\n", encoding="utf-8")
            print(json.dumps({"output": str(args.output.resolve())}, ensure_ascii=False))
        else:
            print(encoded)
        return 0
    except (TypeError, ValueError, OSError, KeyError) as exc:
        err = {"error": str(exc)}
        if isinstance(exc, ApiError):
            err = {"http_status": exc.status, "response": exc.payload}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
