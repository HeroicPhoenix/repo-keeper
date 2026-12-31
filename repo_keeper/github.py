"""Restrict API credentials to GitHub and fail closed on incomplete discovery."""
import http.client
import json
import re
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, token, retries):
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "User-Agent": "repo-keeper/1.0",
    })
    for attempt in range(retries + 1):
        delay = 2 ** attempt
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=45) as response:
                return json.load(response), response.headers.get("Link", "")
        except urllib.error.HTTPError as exc:
            if attempt == retries or exc.code not in (403, 429, 500, 502, 503, 504):
                raise
            if exc.headers.get("Retry-After"):
                delay = int(exc.headers["Retry-After"])
            elif exc.headers.get("X-RateLimit-Remaining") == "0":
                delay = max(1, int(exc.headers.get("X-RateLimit-Reset", 0)) - int(time.time()) + 1)
            elif exc.code in (403, 429):
                delay = 60
        except (OSError, http.client.IncompleteRead):
            if attempt == retries:
                raise
        time.sleep(min(3600, delay))


def check_name(name):
    if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", name) or name.split("/")[1] in (".", ".."):
        raise ValueError("Invalid GitHub repository name")


def project(item):
    name = item["full_name"]
    check_name(name)
    if type(item["id"]) is not int or item["id"] <= 0:
        raise ValueError("Invalid GitHub repository ID")
    return dict(id=item["id"], full_name=name, default_branch=item["default_branch"],
                url=f"https://github.com/{name}.git")


def discover(cfg):
    token = cfg.token.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_]+", token):
        raise ValueError("Invalid GitHub token file")
    projects = {}
    page = 1
    while True:
        path = f"/user/repos?affiliation=owner&per_page=100&sort=full_name&page={page}"
        items, links = request(path, token, cfg.retries)
        for item in items:
            projects[item["id"]] = project(item)
        if 'rel="next"' not in links:
            break
        page += 1
    for name in cfg.extra_repos:
        check_name(name)
        item, _ = request("/repos/" + name, token, cfg.retries)
        projects[item["id"]] = project(item)
    return list(projects.values())
