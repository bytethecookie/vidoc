"""The queue: one job at a time, because the apps and the model behind them share one computer.

The apps keep the results. A job here only remembers which run it started, so what an agent
sees is always what the app has now, and a restart simply carries on.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

import httpx

from . import config, sources

FINISHED = ("done", "failed")
USES_AI = ("search", "document")
KEEP_JOBS = 200


class AppError(ValueError):
    """An app refused or is not there; the text is for the agent."""


def request(app: str, method: str, path: str, **options) -> httpx.Response:
    base = config.get("VIDOC_CLIPS_URL" if app == "clips" else "VIDOC_DOCS_URL")
    timeout = httpx.Timeout(options.pop("timeout", 60), connect=5)
    try:
        answer = httpx.request(method, base + path, timeout=timeout, **options)
    except httpx.HTTPError as error:
        raise ConnectionError(f"vidoc {app} is not answering ({type(error).__name__}) - is it running?") from None
    if answer.status_code == 404:
        raise AppError("vidoc no longer has that run - it may have been deleted on the page")
    if answer.status_code >= 400:
        try:
            body = answer.json()
            text = str(body.get("error") or body.get("detail"))
        except (ValueError, AttributeError):
            text = f"error {answer.status_code}"
        raise AppError(f"vidoc {app}: {text[:300]}")
    return answer


def run_path(job: dict) -> str:
    if job["kind"] == "document":
        return f"/convert/{job['run']}"
    if job["kind"] == "export":
        return f"/clips/{job['run']}/export/{job['export']}"
    return f"/clips/{job['run']}"


def app_of(job: dict) -> str:
    return "docs" if job["kind"] == "document" else "clips"


class Jobs:
    poll_seconds = 1.0
    wait_seconds = 10.0

    def __init__(self):
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.jobs: list[dict] = []
        self._load()

    # --- the list on disk ---

    def _file(self) -> str:
        return os.path.join(config.get("VIDOC_MCP_DATA"), "jobs.json")

    def _load(self) -> None:
        try:
            with open(self._file()) as handle:
                self.jobs = json.load(handle)
        except (OSError, ValueError):
            self.jobs = []
        for job in self.jobs:
            if job["state"] == "running" and not self._started(job):
                job["state"] = "queued"

    def _save(self) -> None:
        with self.lock:
            finished = [job for job in self.jobs if job["state"] in FINISHED]
            for job in finished[:-KEEP_JOBS]:
                self.jobs.remove(job)
            os.makedirs(config.get("VIDOC_MCP_DATA"), exist_ok=True)
            partial = self._file() + ".partial"
            with open(partial, "w") as handle:
                json.dump(self.jobs, handle, indent=1)
            os.replace(partial, self._file())

    @staticmethod
    def _started(job: dict) -> bool:
        return bool(job["export"] if job["kind"] == "export" else job["run"])

    def update(self, job: dict, **changes) -> None:
        with self.lock:
            if any(job.get(key) != value for key, value in changes.items()):
                job.update(changes)
                self._save()

    def add(self, kind: str, params: dict, source: dict | None = None, run: str = "") -> dict:
        job = {"id": "job-" + uuid.uuid4().hex[:8], "kind": kind, "state": "queued", "stage": "queued",
               "percent": 0, "message": "", "created": time.strftime("%Y-%m-%d %H:%M"),
               "params": params, "source": source, "run": run, "export": ""}
        with self.lock:
            self.jobs.append(job)
            self._save()
        self.wake.set()
        return job

    def find(self, job_id: str) -> dict | None:
        with self.lock:
            return next((job for job in self.jobs if job["id"] == job_id), None)

    def files_in_use(self) -> set[str]:
        with self.lock:
            return {job["source"]["file"] for job in self.jobs
                    if job["state"] not in FINISHED and (job["source"] or {}).get("file")}

    # --- the worker ---

    def start(self) -> None:
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        while True:
            self.wake.clear()
            with self.lock:
                waiting = [job for job in self.jobs if job["state"] not in FINISHED]
            # after a restart, the one that was running goes first
            job = next((item for item in waiting if item["state"] == "running"), waiting[0] if waiting else None)
            if job is None:
                self.wake.wait()
                continue
            self.run_one(job)

    def run_one(self, job: dict) -> None:
        try:
            if not self._started(job):
                if job["kind"] in USES_AI:
                    self._wait_for_comfyui(job)
                self.update(job, state="running", message="")
                sources.purge(self.files_in_use())
                {"search": self._search, "export": self._export, "document": self._document}[job["kind"]](job)
            self._follow(job)
        except (ValueError, ConnectionError) as error:
            self.update(job, state="failed", stage="failed", message=str(error))
        except Exception as error:
            print(f"{job['id']} failed: {error!r}", flush=True)
            self.update(job, state="failed", stage="failed",
                        message=f"something went wrong inside vidoc-mcp ({type(error).__name__})")

    def _wait_for_comfyui(self, job: dict) -> None:
        base = config.get("VIDOC_WAIT_FOR_COMFYUI")
        while base:
            try:
                busy = bool(httpx.get(base + "/queue", timeout=5).json()["queue_running"])
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                busy = False
            if not busy:
                return
            self.update(job, message="waiting for ComfyUI to finish rendering")
            time.sleep(self.wait_seconds)

    def _fetch(self, job: dict) -> tuple[str, str]:
        self.update(job, stage="fetching the video", percent=0)
        return sources.fetch(job["source"], lambda percent: self.update(job, percent=percent))

    def _search(self, job: dict) -> None:
        path, name = self._fetch(job)
        with open(path, "rb") as handle:
            answer = request("clips", "POST", "/clips", data=job["params"], timeout=1800,
                             files={"file": (name, handle, "application/octet-stream")})
        self.update(job, run=answer.json()["job"])

    def _document(self, job: dict) -> None:
        path, name = self._fetch(job)
        with open(path, "rb") as handle:
            answer = request("docs", "POST", "/convert", data=job["params"], timeout=1800,
                             files={"video": (name, handle, "application/octet-stream")})
        self.update(job, run=answer.json()["job"])

    def _export(self, job: dict) -> None:
        answer = request("clips", "POST", f"/clips/{job['run']}/export", json=job["params"])
        self.update(job, export=answer.json()["export"])

    def _follow(self, job: dict) -> None:
        """Poll the app until the run ends, or until nothing has moved for too long."""
        minutes = float(config.get("VIDOC_STALL_MINUTES"))
        moved, seen = time.monotonic(), None
        while True:
            try:
                state = request(app_of(job), "GET", run_path(job)).json()
            except ConnectionError:
                state = None
            if state is not None:
                now = (state.get("state"), state.get("stage"), state.get("percent"))
                if now != seen:
                    seen, moved = now, time.monotonic()
                    self.update(job, stage=state.get("stage") or "exporting", percent=state.get("percent", 0))
                if state.get("state") != "running":
                    failed = state.get("state") == "failed"
                    self.update(job, state="failed" if failed else "done", stage="failed" if failed else "done",
                                message=failure(job, state) if failed else "")
                    return
            if time.monotonic() - moved > minutes * 60:
                raise AppError(f"nothing has happened for {minutes:g} minutes, so this was given up - try it again")
            time.sleep(self.poll_seconds)


def failure(job: dict, state: dict) -> str:
    page = config.get("VIDOC_PUBLIC_DOCS_URL" if app_of(job) == "docs" else "VIDOC_PUBLIC_CLIPS_URL")
    if state.get("kind") == "auth":
        return f"the AI sign-in has expired - ask the user to open {page} and sign in again in Settings"
    errors = [item["error"] for item in state.get("clips", []) if item.get("error")]
    return str(state.get("error") or "; ".join(errors) or "it failed without saying why")[:500]
