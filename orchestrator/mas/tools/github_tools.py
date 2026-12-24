from __future__ import annotations

import os

import httpx


def _github_headers() -> tuple[str, dict[str, str]]:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPO", "").strip()
    if not token or not repo:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPO must be set when publishing a PR.")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    return repo, headers


def create_pull_request(title: str, body: str, head: str, base: str) -> tuple[str, int]:
    """Open a pull request and return (html_url, pr_number)."""
    repo, headers = _github_headers()
    url = f"https://api.github.com/repos/{repo}/pulls"
    with httpx.Client(timeout=30.0) as client:
        res = client.post(url, headers=headers, json={"title": title, "body": body, "head": head, "base": base})
        res.raise_for_status()
        data = res.json()
    return data["html_url"], int(data["number"])


def post_pr_comment(pr_number: int, body: str) -> str:
    """Post a structured review comment on a PR (v1 avoids formal self-approval errors)."""
    repo, headers = _github_headers()
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    with httpx.Client(timeout=30.0) as client:
        res = client.post(url, headers=headers, json={"body": body})
        res.raise_for_status()
        return res.json()["html_url"]
