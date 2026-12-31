"""Detached helper that swaps the HRMS container to a new image safely.

Run inside a short-lived helper container from the *new* image:

    python -m app.self_update --container hrms --image spymazter/hmrs:v1.2.3

It stops the old container, creates a replacement with the same environment,
ports, network and volume bindings but the new image, verifies /api/health
inside the replacement, and removes the old container (retaining named data
volumes). If the replacement fails, it restores the old container.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.parse

from app.services.docker_api import DockerAPIError, DockerClient

HOST_CONFIG_KEYS = (
    "Binds", "PortBindings", "RestartPolicy", "NetworkMode", "Privileged",
    "CapAdd", "CapDrop", "Devices", "Dns", "DnsOptions", "DnsSearch",
    "ExtraHosts", "LogConfig", "ReadonlyRootfs", "SecurityOpt", "ShmSize",
    "Tmpfs", "Ulimits", "Runtime", "PidMode", "IpcMode", "UTSMode",
    "UsernsMode", "CgroupParent", "OomKillDisable", "PidsLimit", "Memory",
    "MemorySwap", "NanoCpus", "CpuShares", "CpuPeriod", "CpuQuota",
    "CpuRealtimePeriod", "CpuRealtimeRuntime", "CpusetCpus", "CpusetMems",
    "GroupAdd", "Sysctls", "Mounts",
)


def _quote(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def _image_env_map(image_info: dict | None) -> dict[str, str]:
    values = {}
    for item in ((image_info or {}).get("Config") or {}).get("Env") or []:
        if "=" in str(item):
            key, value = str(item).split("=", 1)
            values[key] = value
    return values


def build_create_body(old: dict, image: str, old_image: dict | None = None) -> dict:
    """Build a create-container payload from an existing container's inspect data."""
    config = old.get("Config") or {}
    host = old.get("HostConfig") or {}
    labels = {
        key: value for key, value in (config.get("Labels") or {}).items()
        if key != "com.docker.compose.image"
    }
    # Keep deployment-specific environment values (compose/.env) but drop
    # values inherited from the old image so the new image provides its own
    # APP_VERSION, APP_COMMIT, PYTHON_* and other image defaults.
    old_image_env = _image_env_map(old_image)
    env = []
    for item in config.get("Env") or []:
        key, _, value = str(item).partition("=")
        if key in old_image_env and old_image_env[key] == value:
            continue
        env.append(item)
    body = {
        "Image": image,
        "Env": env,
        "Cmd": config.get("Cmd"),
        "Entrypoint": config.get("Entrypoint"),
        "WorkingDir": config.get("WorkingDir") or "/app",
        "User": config.get("User") or "",
        "ExposedPorts": config.get("ExposedPorts") or {},
        "Labels": labels,
        "StopSignal": config.get("StopSignal") or "SIGTERM",
        "StopTimeout": config.get("StopTimeout") or 30,
    }
    if config.get("Healthcheck"):
        body["Healthcheck"] = config["Healthcheck"]
    body = {key: value for key, value in body.items() if value is not None}

    host_config: dict = {}
    for key in HOST_CONFIG_KEYS:
        if key not in host:
            continue
        value = host[key]
        if value in (None, "", [], {}):
            continue
        if isinstance(value, (int, float)) and value == 0:
            continue
        if value is False:
            continue
        host_config[key] = value
    if "RestartPolicy" in host:
        host_config["RestartPolicy"] = host["RestartPolicy"]
    host_config["AutoRemove"] = False
    if host_config.get("Binds") and "Mounts" in host_config:
        host_config.pop("Mounts", None)
    body["HostConfig"] = host_config
    return body


def _health_check(client: DockerClient, container_id: str) -> tuple[bool, str]:
    exec_path = f"/containers/{_quote(container_id)}/exec"
    try:
        created = client.request_json("POST", exec_path, body={
            "AttachStdout": False,
            "AttachStderr": False,
            "Tty": False,
            "Cmd": [
                "python", "-c",
                "import ssl, urllib.request; "
                "ctx = ssl._create_unverified_context(); "
                "urllib.request.urlopen("
                "'http://127.0.0.1/api/health', timeout=3, context=ctx"
                ")",
            ],
        })
        exec_id = created["Id"]
        client.request("POST", f"/exec/{_quote(exec_id)}/start", body={"Detach": True, "Tty": False})
        for _ in range(10):
            info = client.request_json("GET", f"/exec/{_quote(exec_id)}/json")
            if info.get("Running"):
                time.sleep(0.3)
                continue
            if info.get("ExitCode") == 0:
                return True, ""
            return False, f"health command exited {info.get('ExitCode')}"
        return False, "health command timed out"
    except DockerAPIError as exc:
        return False, str(exc)


def wait_healthy(client: DockerClient, container_id: str, timeout: int = 60) -> tuple[bool, str]:
    deadline = time.time() + timeout
    last_error = "container is not running"
    time.sleep(2)
    while time.time() < deadline:
        info = client.inspect_container(container_id)
        if not info:
            return False, "container disappeared during startup"
        state = info.get("State") or {}
        if state.get("Restarting") or state.get("Dead") or state.get("OOMKilled"):
            return False, f"container state: {state.get('Status')}"
        if state.get("Running"):
            ok, detail = _health_check(client, container_id)
            if ok:
                return True, ""
            last_error = detail
        time.sleep(1.5)
    return False, last_error


def apply_update(client: DockerClient, container_ref: str, image: str) -> str:
    old = client.inspect_container(container_ref)
    if not old:
        raise RuntimeError(f"Container '{container_ref}' not found")
    if not client.inspect_image(image):
        raise RuntimeError(f"Target image '{image}' is not available locally")
    old_id = old.get("Id")
    old_name = (old.get("Name") or "").lstrip("/")
    if not old_name:
        raise RuntimeError("Could not determine the existing container name")
    old_image_ref = (old.get("Config") or {}).get("Image") or ""
    old_image = client.inspect_image(old_image_ref) if old_image_ref else None
    body = build_create_body(old, image, old_image)
    backup_name = f"{old_name}-previous-{int(time.time())}"
    new_id = None
    stopped = False
    renamed = False
    try:
        # Avoid dropping the active request's DB writes: give the old backend time to stop.
        client.stop_container(old_id, timeout=15)
        stopped = True
        client.rename_container(old_id, backup_name)
        renamed = True
        created = client.create_container(old_name, body)
        new_id = created["Id"]
        client.start_container(new_id)
        healthy, detail = wait_healthy(client, new_id)
        if not healthy:
            raise RuntimeError(f"New container failed health check: {detail}")
        client.remove_container(old_id, force=True)
        return new_id
    except Exception:
        if new_id:
            try:
                client.remove_container(new_id, force=True)
            except DockerAPIError:
                pass
        if renamed:
            try:
                client.rename_container(old_id, old_name)
            except DockerAPIError:
                pass
        if stopped:
            try:
                client.start_container(old_id)
            except DockerAPIError:
                pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HRMS self-update helper")
    parser.add_argument("--container", required=True, help="Existing HRMS container name or ID")
    parser.add_argument("--image", required=True, help="Already-pulled target image reference")
    args = parser.parse_args(argv)
    socket_path = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
    try:
        new_id = apply_update(DockerClient(socket_path), args.container, args.image)
        print(f"Updated {args.container} to {args.image} ({new_id})")
        return 0
    except Exception as exc:  # pragma: no cover - exercised via container/integration tests
        print(f"Update failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
