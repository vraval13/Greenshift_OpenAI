"""Thin GitHub REST wrapper (requests only).

Deliberately not a full SDK: we need six calls, and a small surface is easier
to mock in tests than a client library.
Token comes from GITHUB_TOKEN only -- never a file, never a CLI argument.
"""

from __future__ import annotations

import base64
import logging
import os
from typing import Any, Dict, List, Optional

import requests

log = logging.getLogger("greenshift.github")

API = "https://api.github.com"
TIMEOUT = 15


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    def __init__(self, token: Optional[str] = None, session: Any = None) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN", "")
        self._session = session or requests.Session()

    # ------------------------------------------------------------------ core
    @property
    def headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        if not self.token:
            raise GitHubError("GITHUB_TOKEN is not set")
        url = path if path.startswith("http") else f"{API}{path}"
        resp = self._session.request(
            method, url, headers=self.headers, timeout=TIMEOUT, **kwargs
        )
        if resp.status_code >= 400:
            # Never echo the token; the response body is enough to diagnose.
            raise GitHubError(f"{method} {path} -> {resp.status_code}: {resp.text[:400]}")
        return resp

    # ------------------------------------------------------------- workflows
    def dispatch_workflow(self, repo: str, workflow_file: str, ref: str = "main",
                          inputs: Optional[Dict[str, str]] = None) -> bool:
        """Start a workflow run now.  Expects HTTP 204."""
        body: Dict[str, Any] = {"ref": ref}
        if inputs:
            body["inputs"] = inputs
        resp = self._request(
            "POST",
            f"/repos/{repo}/actions/workflows/{workflow_file}/dispatches",
            json=body,
        )
        return resp.status_code == 204

    def list_runs(self, repo: str, workflow_file: str, per_page: int = 20) -> List[dict]:
        resp = self._request(
            "GET",
            f"/repos/{repo}/actions/workflows/{workflow_file}/runs",
            params={"per_page": per_page},
        )
        return resp.json().get("workflow_runs", [])

    # -------------------------------------------------------------- contents
    def get_file(self, repo: str, path: str, ref: str = "main") -> Dict[str, Any]:
        """Return {'content': decoded text, 'sha': blob sha}."""
        resp = self._request("GET", f"/repos/{repo}/contents/{path}", params={"ref": ref})
        payload = resp.json()
        content = base64.b64decode(payload.get("content", "")).decode("utf-8")
        return {"content": content, "sha": payload["sha"], "path": payload["path"]}

    def update_file(self, repo: str, path: str, content: str, sha: str,
                    branch: str, message: str) -> dict:
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        resp = self._request("PUT", f"/repos/{repo}/contents/{path}", json={
            "message": message,
            "content": encoded,
            "sha": sha,
            "branch": branch,
        })
        return resp.json()

    # ---------------------------------------------------------------- git/PR
    def get_ref_sha(self, repo: str, ref: str = "main") -> str:
        resp = self._request("GET", f"/repos/{repo}/git/ref/heads/{ref}")
        return resp.json()["object"]["sha"]

    def create_branch(self, repo: str, new_branch: str, from_ref: str = "main") -> dict:
        sha = self.get_ref_sha(repo, from_ref)
        resp = self._request("POST", f"/repos/{repo}/git/refs", json={
            "ref": f"refs/heads/{new_branch}",
            "sha": sha,
        })
        return resp.json()

    def open_pr(self, repo: str, head: str, base: str, title: str, body: str) -> dict:
        resp = self._request("POST", f"/repos/{repo}/pulls", json={
            "title": title, "head": head, "base": base, "body": body,
        })
        return resp.json()
