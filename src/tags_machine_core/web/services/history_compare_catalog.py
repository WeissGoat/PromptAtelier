"""Incremental discovery of Custom Compare groups for the Studio import dialog."""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock, Thread
import time
import uuid

from .compare_history_diff import analyse, digest, job_records, node_words
from .compare_history_support import prompts_at, embedded_refs_match, studio_support


def file_stamp(path):
    stat = Path(path).stat()
    return [stat.st_size, stat.st_mtime_ns]


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def case_id(pair):
    return "hc_" + digest([pair["run"], pair["group"], sorted(Path(pair[k]).name for k in ("left", "right"))])


def group_title(group):
    parts = []
    for channel, edits in group["prompts"].items():
        words = []
        for position in ("删除位置", "插入位置"):
            for word, where in edits.get(position, []):
                words.append(f"{word}（位置 {where}）")
        parts.append(channel + " " + " / ".join(dict.fromkeys(words))[:90])
    params = group["params"]
    if "reference_strength_multiple" in params:
        parts.append("Vibe " + " ↔ ".join(str(x) for x in params["reference_strength_multiple"]))
    if "reference_image_multiple" in params:
        parts.append("Vibe 素材")
    if "reference_information_extracted_multiple" in params:
        parts.append("Vibe 提取度")
    parts.extend(k + " " + " ↔ ".join(map(str, v)) for k, v in params.items() if not k.startswith(("reference_", "director_")))
    return " · ".join(parts)[:140] or "历史对比"


class HistoryCompareCatalog:
    def __init__(self, output, cache):
        self.output = Path(output).resolve()
        self.cache = Path(cache)
        self.lock = Lock()
        self.groups = {}
        self.running = False
        self.ready = False
        self.error = ""
        self.next_scan = 0.0
        self.job_version = None
        self.jobs = {}
        self.versions = {}

    def refresh(self):
        with self.lock:
            if self.running or time.monotonic() < self.next_scan:
                return
            self.running = True
        Thread(target=self._worker, daemon=True, name="custom-compare-history").start()

    def _worker(self):
        try:
            self.scan()
        except Exception as exc:
            with self.lock:
                self.error = str(exc)
        finally:
            with self.lock:
                self.running = False
                self.next_scan = time.monotonic() + 45

    def scan(self):
        merged = {}
        job_dir = self.output / ".web" / "jobs"
        job_version = sorted((p.name, file_stamp(p)) for p in job_dir.glob("*.json") if not p.name.endswith(".request.json"))
        if self.job_version != job_version:
            self.jobs = job_records(self.output)
            self.job_version = job_version
        jobs = self.jobs
        dirs = sorted(p for root in (self.output, self.output / "compares")
                      for p in root.glob("compare_*") if p.is_dir())
        changed = False
        batches = []
        versions = {}
        for run in dirs:
            run_id = run.relative_to(self.output).as_posix()
            files = sorted(run.rglob("*.png"))
            if not files:
                continue
            job = jobs.get(run_id, {})
            # Finished items affect baseline ordering when a job is resumed.
            version = digest([3, str(self.output), [[str(p.relative_to(run)), file_stamp(p)] for p in files],
                              job.get("counts"), [(i["index"], [x.get("path") for x in i.get("images", [])])
                                                   for i in job.get("items", [])]])
            versions[run_id] = version
            batches.append((run, run_id, files, version))
        if self.ready and versions == self.versions:
            with self.lock:
                self.error = ""
            return
        for run, run_id, files, version in batches:
            cache_file = self.cache / (digest(run_id) + ".json")
            try:
                saved = json.loads(cache_file.read_bytes())
            except (FileNotFoundError, ValueError):
                saved = {}
            if saved.get("version") != version:
                if not changed:
                    node_words.cache_clear()
                    changed = True
                report = analyse(self.output, jobs=jobs, run_dirs=[run])
                stamps = {str(p): file_stamp(p) for p in files}
                for exp in report["experiments"].values():
                    for pair in exp["pairs"]:
                        pair["stamps"] = [stamps[pair["left"]], stamps[pair["right"]]]
                saved = {"version": version, "groups": report["experiments"]}
                atomic_write(cache_file, json.dumps(saved, ensure_ascii=False).encode())
            for key, group in saved["groups"].items():
                entry = merged.setdefault(key, {**group, "pairs": []})
                entry["pairs"].extend(group["pairs"])

        if changed or not self.ready:
            prompts_at.cache_clear()
            embedded_refs_match.cache_clear()
        supported = {}
        for key, group in merged.items():
            status, label, _ = studio_support(group)
            if status == "supported":
                group["label"] = label
                group["title"] = group_title(group)
                supported[key] = group
        with self.lock:
            self.groups = supported
            self.versions = versions
            self.ready = True
            self.error = ""

    def group(self, key):
        with self.lock:
            if key not in self.groups:
                raise ValueError("未找到可导入的分组，请刷新列表")
            return self.groups[key]
