"""Software update checks (GitHub Releases) and one-click Docker image updates."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

from app.config import settings
from app.models import AuditLog
from app.services.docker_api import DockerAPIError, DockerClient

VERSION_TAG = re.compile(r"^v?[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
_release_cache: dict = {"timestamp": 0.0, "release": None, "error": None}


def version_key(value: str | None) -> tuple[int, int, int]:
    text = str(value or "").strip().lower()
    if text.startswith("v"):
        text = text[1:]
    match = re.match(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", text)
    if not match:
        return (0, 0, 0)
    return tuple(int(match.group(i) or 0) for i in (1, 2, 3))


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "HRMS-Updater",
    }
    if settings.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
    return headers


def fetch_latest_release() -> dict | None:
    url = f"https://api.github.com/repos/{settings.GITHUB_REPO}/releases/latest"
    request = urllib.request.Request(url, headers=_github_headers())
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"GitHub API returned {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Could not reach GitHub: {exc}") from exc

    tag = payload.get("tag_name") or ""
    return {
        "version": tag,
        "name": payload.get("name") or tag,
        "published_at": payload.get("published_at"),
        "html_url": payload.get("html_url"),
        "notes": payload.get("body") or "",
        "image": f"{settings.UPDATE_IMAGE_REPO}:{tag}" if tag else None,
        "assets": [
            {
                "name": asset.get("name"),
                "size": asset.get("size"),
                "url": asset.get("browser_download_url"),
            }
            for asset in payload.get("assets") or []
        ],
    }


def latest_release(force: bool = False) -> tuple[dict | None, str | None]:
    now = time.time()
    age = now - float(_release_cache.get("timestamp") or 0)
    if not force and age < max(1, settings.UPDATE_CHECK_TTL_SECONDS):
        return _release_cache.get("release"), _release_cache.get("error")
    try:
        release = fetch_latest_release()
        error = None
    except RuntimeError as exc:
        # Cache errors briefly as well so opening the page does not hammer GitHub.
        release = None
        error = str(exc)
    _release_cache.update(timestamp=now, release=release, error=error)
    return release, error


def find_current_container(client: DockerClient) -> dict | None:
    candidates = []
    if settings.UPDATE_CONTAINER_NAME:
        candidates.append(settings.UPDATE_CONTAINER_NAME)
    hostname = os.environ.get("HOSTNAME")
    if hostname and hostname not in candidates:
        candidates.append(hostname)
    for candidate in candidates:
        try:
            info = client.inspect_container(candidate)
        except DockerAPIError:
            continue
        if info:
            return info
    return None


def _docker_socket_source(container: dict) -> str:
    """Host-side path to bind into the helper container (handles Docker Desktop)."""
    for mount in container.get("Mounts") or []:
        if mount.get("Destination") == settings.DOCKER_SOCKET and mount.get("Source"):
            return mount["Source"]
    for bind in (container.get("HostConfig") or {}).get("Binds") or []:
        parts = str(bind).split(":")
        if len(parts) >= 2 and parts[1] == settings.DOCKER_SOCKET:
            return parts[0]
    return settings.DOCKER_HOST_SOCKET


def software_status(refresh: bool = False) -> dict:
    current = {
        "version": settings.APP_VERSION,
        "commit": settings.APP_COMMIT,
        "image": None,
        "container": None,
    }
    socket_ready = DockerClient.socket_ready(settings.DOCKER_SOCKET)
    docker = {
        "enabled": bool(settings.SELF_UPDATE_ENABLED),
        "socket": settings.DOCKER_SOCKET,
        "socket_ready": socket_ready,
        "apply_supported": False,
        "reason": "",
    }
    container = None
    if socket_ready:
        try:
            client = DockerClient(settings.DOCKER_SOCKET, timeout=5)
            container = find_current_container(client)
            if container:
                config = container.get("Config") or {}
                current["image"] = config.get("Image")
                current["container"] = (container.get("Name") or "").lstrip("/")
        except DockerAPIError as exc:
            docker["error"] = str(exc)

    if not docker["enabled"]:
        docker["reason"] = "Self-update is disabled (set SELF_UPDATE_ENABLED=true)."
    elif not socket_ready:
        docker["reason"] = "Docker socket is not mounted at /var/run/docker.sock."
    elif not container:
        docker["reason"] = "Could not locate the running HRMS container."
    else:
        docker["apply_supported"] = True

    release, error = latest_release(force=refresh)
    update_available = bool(
        release and version_key(release.get("version")) > version_key(settings.APP_VERSION)
    )
    if error:
        state = "check_error"
        message = error
    elif not release:
        state = "no_release"
        message = "No published GitHub releases found yet."
    elif update_available:
        state = "update_available"
        message = f"Update {release['version']} is available."
    else:
        state = "up_to_date"
        message = "You are running the latest release."

    return {
        "current": current,
        "latest": release,
        "update_available": update_available,
        "state": state,
        "message": message,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "docker": docker,
    }


def apply_update(db, admin, version: str) -> dict:
    tag = (version or "").strip()
    if not VERSION_TAG.match(tag) or ".." in tag:
        raise ValueError("Invalid release version")
    if not settings.SELF_UPDATE_ENABLED:
        raise RuntimeError("Self-update is disabled (set SELF_UPDATE_ENABLED=true)")
    if not DockerClient.socket_ready(settings.DOCKER_SOCKET):
        raise RuntimeError("Docker socket is not available; mount /var/run/docker.sock")
    if version_key(tag) <= version_key(settings.APP_VERSION):
        raise ValueError(
            f"Version {tag} is not newer than current version {settings.APP_VERSION}"
        )

    client = DockerClient(settings.DOCKER_SOCKET)
    old = find_current_container(client)
    if not old:
        raise RuntimeError("Could not locate the running HRMS container")
    old_id = old.get("Id")
    old_name = (old.get("Name") or settings.UPDATE_CONTAINER_NAME).lstrip("/")
    socket_source = _docker_socket_source(old)
    image = f"{settings.UPDATE_IMAGE_REPO}:{tag}"

    client.pull_image(settings.UPDATE_IMAGE_REPO, tag, timeout=900)
    if not client.inspect_image(image):
        raise DockerAPIError(f"Image {image} was not available after pull")

    helper_name = f"hrms-updater-{int(time.time())}"
    helper_body = {
        "Image": image,
        "Cmd": [
            "python", "-m", "app.self_update",
            "--container", old_id or old_name,
            "--image", image,
        ],
        "WorkingDir": "/app",
        "Env": ["PYTHONUNBUFFERED=1", f"DOCKER_SOCKET={settings.DOCKER_SOCKET}"],
        "Labels": {"hrms.updater": "true", "hrms.updater.target": tag},
        "HostConfig": {
            "AutoRemove": True,
            "Binds": [f"{socket_source}:{settings.DOCKER_SOCKET}"],
            "NetworkMode": "none",
            "RestartPolicy": {"Name": "no"},
        },
    }
    helper = client.create_container(helper_name, helper_body)
    client.start_container(helper["Id"])

    db.add(AuditLog(
        user_id=admin.id,
        action="system.software.update.scheduled",
        entity="system",
        details={
            "from_version": settings.APP_VERSION,
            "to_version": tag,
            "image": image,
            "container": old_name,
            "helper": helper_name,
        },
    ))
    db.commit()
    return {
        "status": "updating",
        "version": tag,
        "image": image,
        "container": old_name,
        "helper": helper_name,
        "message": f"Update to {tag} started; the backend will restart.",
    }
