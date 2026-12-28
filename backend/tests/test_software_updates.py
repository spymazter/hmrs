"""Software update checks and one-click Docker update orchestration."""

import pytest

from app.auth import hash_password
from app.models import AuditLog, Role, User
from app.services import software_update
from app.self_update import build_create_body
from conftest import sample_db

RELEASE = {
    "version": "v1.0.1",
    "name": "v1.0.1",
    "published_at": "2026-12-28T12:00:00Z",
    "html_url": "https://github.com/spymazter/hmrs/releases/tag/v1.0.1",
    "notes": "Bug fixes",
    "image": "spymazter/hmrs:v1.0.1",
    "assets": [],
}


def _admin(db):
    role = Role(name="Admin", permissions=["access.manage"], is_system=True)
    db.add(role)
    db.flush()
    user = User(
        username="software-admin", full_name="Software Admin",
        password_hash=hash_password("pass"),
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    return user


def test_version_key_comparison():
    assert software_update.version_key("v1.2.3") == (1, 2, 3)
    assert software_update.version_key("1.10.0") > software_update.version_key("1.2.9")
    assert software_update.version_key("1.0.0+uat") == (1, 0, 0)
    assert software_update.version_key("dev") == (0, 0, 0)


def test_docker_socket_source_uses_container_mount_path(monkeypatch):
    monkeypatch.setattr(software_update.settings, "DOCKER_SOCKET", "/var/run/docker.sock")
    monkeypatch.setattr(software_update.settings, "DOCKER_HOST_SOCKET", "/var/run/docker.sock")
    container = {
        "Mounts": [{
            "Destination": "/var/run/docker.sock",
            "Source": "/run/host-services/docker.proxy.sock",
        }],
        "HostConfig": {"Binds": ["/run/host-services/docker.proxy.sock:/var/run/docker.sock:rw"]},
    }
    assert software_update._docker_socket_source(container) == "/run/host-services/docker.proxy.sock"
    assert software_update._docker_socket_source({"HostConfig": {"Binds": []}}) == "/var/run/docker.sock"


def test_software_status_reports_update_up_to_date_and_no_release(monkeypatch):
    monkeypatch.setattr(software_update.settings, "APP_VERSION", "1.0.0")
    monkeypatch.setattr(software_update.settings, "SELF_UPDATE_ENABLED", False)
    monkeypatch.setattr(software_update.settings, "DOCKER_SOCKET", "/nonexistent.sock")
    monkeypatch.setattr(
        software_update, "latest_release", lambda force=False: (RELEASE, None),
    )

    status = software_update.software_status(refresh=True)
    assert status["current"]["version"] == "1.0.0"
    assert status["latest"]["version"] == "v1.0.1"
    assert status["update_available"] is True
    assert status["state"] == "update_available"
    assert status["docker"]["apply_supported"] is False

    monkeypatch.setattr(software_update.settings, "APP_VERSION", "1.0.1")
    assert software_update.software_status(refresh=True)["state"] == "up_to_date"

    monkeypatch.setattr(
        software_update, "latest_release", lambda force=False: (None, None),
    )
    assert software_update.software_status(refresh=True)["state"] == "no_release"

    monkeypatch.setattr(
        software_update, "latest_release",
        lambda force=False: (None, "Could not reach GitHub"),
    )
    error_status = software_update.software_status(refresh=True)
    assert error_status["state"] == "check_error"
    assert "GitHub" in error_status["message"]


def test_apply_update_pulls_image_and_launches_helper(monkeypatch):
    calls = {}

    class FakeDockerClient:
        def __init__(self, socket_path, timeout=60):
            calls["socket"] = socket_path

        @staticmethod
        def socket_ready(path):
            return True

        def inspect_container(self, name):
            if name == "hrms":
                return {"Id": "old-container-id", "Name": "/hrms", "Config": {}}
            return None

        def pull_image(self, repository, tag, timeout=900):
            calls["pull"] = (repository, tag, timeout)

        def inspect_image(self, image_ref):
            return {"Id": "sha256:new-image"}

        def create_container(self, name, body):
            calls["helper_name"] = name
            calls["helper_body"] = body
            return {"Id": "helper-container-id"}

        def start_container(self, container_id):
            calls["started"] = container_id

    monkeypatch.setattr(software_update, "DockerClient", FakeDockerClient)
    monkeypatch.setattr(software_update.settings, "SELF_UPDATE_ENABLED", True)
    monkeypatch.setattr(software_update.settings, "APP_VERSION", "1.0.0")
    monkeypatch.setattr(software_update.settings, "DOCKER_SOCKET", "/var/run/docker.sock")
    monkeypatch.setattr(software_update.settings, "DOCKER_HOST_SOCKET", "/var/run/docker.sock")
    monkeypatch.setattr(software_update.settings, "UPDATE_IMAGE_REPO", "spymazter/hmrs")
    monkeypatch.setattr(software_update.settings, "UPDATE_CONTAINER_NAME", "hrms")

    _, Session = sample_db()
    db = Session()
    try:
        admin = _admin(db)
        with pytest.raises(ValueError):
            software_update.apply_update(db, admin, "../bad")
        with pytest.raises(ValueError):
            software_update.apply_update(db, admin, "v1.0.0")
        with pytest.raises(ValueError):
            software_update.apply_update(db, admin, "v0.9.0")

        result = software_update.apply_update(db, admin, "v1.0.1")
        assert result["status"] == "updating"
        assert result["version"] == "v1.0.1"
        assert result["image"] == "spymazter/hmrs:v1.0.1"
        assert calls["pull"] == ("spymazter/hmrs", "v1.0.1", 900)
        assert calls["started"] == "helper-container-id"
        body = calls["helper_body"]
        assert body["Image"] == "spymazter/hmrs:v1.0.1"
        assert "app.self_update" in " ".join(body["Cmd"])
        assert body["HostConfig"]["NetworkMode"] == "none"
        assert body["HostConfig"]["Binds"] == [
            "/var/run/docker.sock:/var/run/docker.sock"
        ]
        assert db.query(AuditLog).filter(
            AuditLog.action == "system.software.update.scheduled"
        ).count() == 1
    finally:
        db.close()


def test_helper_create_body_preserves_runtime_configuration():
    old = {
        "Config": {
            "Hostname": "abc123",
            "Image": "spymazter/hmrs:v1.0.0",
            "Env": [
                "SECRET_KEY=test", "DATABASE_URL=sqlite:///./data/hrms.db",
                "APP_VERSION=v1.0.0", "APP_COMMIT=oldsha", "PYTHON_VERSION=3.11.18",
            ],
            "Cmd": ["supervisord", "-c", "/etc/supervisor/conf.d/hrms.conf"],
            "WorkingDir": "/app",
            "ExposedPorts": {"80/tcp": {}},
            "Labels": {
                "com.docker.compose.project": "hrms",
                "com.docker.compose.image": "sha256:old",
            },
        },
        "HostConfig": {
            "Binds": ["hrms_hrms-data:/app/data:rw"],
            "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "7090"}]},
            "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
            "NetworkMode": "hrms_default",
            "AutoRemove": False,
        },
    }
    old_image = {
        "Config": {
            "Env": [
                "APP_VERSION=v1.0.0", "APP_COMMIT=oldsha",
                "PYTHON_VERSION=3.11.18", "PATH=/usr/local/bin:/usr/bin",
            ],
        },
    }
    body = build_create_body(old, "spymazter/hmrs:v1.0.1", old_image)
    assert body["Image"] == "spymazter/hmrs:v1.0.1"
    assert "Hostname" not in body
    assert body["Env"] == [
        "SECRET_KEY=test", "DATABASE_URL=sqlite:///./data/hrms.db",
    ]
    assert "APP_VERSION=v1.0.0" not in body["Env"]
    assert "APP_COMMIT=oldsha" not in body["Env"]
    assert body["HostConfig"]["Binds"] == ["hrms_hrms-data:/app/data:rw"]
    assert body["HostConfig"]["PortBindings"] == old["HostConfig"]["PortBindings"]
    assert body["HostConfig"]["NetworkMode"] == "hrms_default"
    assert body["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"
    assert "com.docker.compose.image" not in body["Labels"]
    assert body["Labels"]["com.docker.compose.project"] == "hrms"
