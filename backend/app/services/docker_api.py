"""Minimal Docker Engine API client over the local Unix socket (stdlib only)."""

from __future__ import annotations

import http.client
import json
import os
import socket
import stat
import urllib.parse


class DockerAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 60):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def _quote(value: str, safe: str = "") -> str:
    return urllib.parse.quote(str(value), safe=safe)


class DockerClient:
    def __init__(self, socket_path: str = "/var/run/docker.sock", timeout: float = 60):
        self.socket_path = socket_path
        self.timeout = timeout

    @staticmethod
    def socket_ready(socket_path: str) -> bool:
        try:
            return stat.S_ISSOCK(os.stat(socket_path).st_mode)
        except OSError:
            return False

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        connection = _UnixHTTPConnection(self.socket_path, timeout or self.timeout)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            status = response.status
        except (OSError, http.client.HTTPException) as exc:
            raise DockerAPIError(f"Docker daemon request failed: {exc}") from exc
        finally:
            connection.close()
        if status >= 400:
            detail = raw.decode("utf-8", "replace")
            try:
                parsed = json.loads(detail)
                detail = parsed.get("message", detail)
            except (TypeError, ValueError):
                pass
            raise DockerAPIError(
                f"Docker API returned {status}: {detail[:400]}", status=status,
            )
        return status, raw

    def request_json(self, method: str, path: str, body: dict | None = None, timeout: float | None = None):
        _status, raw = self.request(method, path, body=body, timeout=timeout)
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise DockerAPIError("Docker API returned invalid JSON") from exc

    def inspect_container(self, name_or_id: str) -> dict | None:
        try:
            return self.request_json("GET", f"/containers/{_quote(name_or_id)}/json")
        except DockerAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def inspect_image(self, image_ref: str) -> dict | None:
        try:
            return self.request_json("GET", f"/images/{_quote(image_ref, safe='/')}/json")
        except DockerAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def pull_image(self, repository: str, tag: str, timeout: float = 900) -> None:
        path = (
            f"/images/create?fromImage={_quote(repository, safe='/')}"
            f"&tag={_quote(tag)}"
        )
        _status, raw = self.request("POST", path, timeout=timeout)
        errors = []
        for line in raw.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if payload.get("error") or payload.get("errorDetail"):
                detail = payload.get("error") or payload.get("errorDetail")
                errors.append(str(detail))
        if errors:
            raise DockerAPIError(f"Docker image pull failed: {'; '.join(errors)[:400]}")

    def create_container(self, name: str, body: dict) -> dict:
        return self.request_json(
            "POST", f"/containers/create?name={_quote(name)}", body=body,
        )

    def start_container(self, container_id: str) -> None:
        self.request("POST", f"/containers/{_quote(container_id)}/start")

    def stop_container(self, container_id: str, timeout: int = 15) -> None:
        try:
            self.request("POST", f"/containers/{_quote(container_id)}/stop?t={int(timeout)}", timeout=timeout + 10)
        except DockerAPIError as exc:
            if exc.status not in (304, 404):
                raise

    def rename_container(self, container_id: str, name: str) -> None:
        self.request("POST", f"/containers/{_quote(container_id)}/rename?name={_quote(name)}")

    def remove_container(self, container_id: str, force: bool = True) -> None:
        self.request(
            "DELETE",
            f"/containers/{_quote(container_id)}?force={'1' if force else '0'}&v=0",
        )
