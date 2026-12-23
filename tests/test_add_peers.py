import importlib
import os
import sys
from pathlib import Path

import pytest


VALID_PUBLIC_KEY = "QEFCQ0RFRkdISUpLTE1OT1BRUlNUVVZXWFlaW1xdXl8="
VALID_PRIVATE_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
CONFIG_NAME = "wg0"


class OverridePeerSettings:
    EndpointAllowedIPs = ""
    DNS = ""
    MTU = ""
    PersistentKeepalive = ""


class ConfigurationInfo:
    OverridePeerSettings = OverridePeerSettings()


class FakeWireguardConfiguration:
    def __init__(self):
        self.configurationInfo = ConfigurationInfo()
        self.added_peers = []

    def getStatus(self):
        return True

    def toggleConfiguration(self):
        pass

    def getAvailableIP(self, _count):
        return True, {"10.0.0.0/24": ["10.0.0.2/32"]}

    def getNumberOfAvailableIP(self):
        return True, {"10.0.0.0/24": 1}

    def searchPeer(self, _public_key):
        return False, None

    def addPeers(self, peers):
        self.added_peers = peers
        return True, peers, ""


@pytest.fixture(scope="module")
def dashboard_module(tmp_path_factory):
    repo_root = Path(__file__).resolve().parents[1]
    temp_path = tmp_path_factory.mktemp("wgdashboard-config")
    wireguard_path = temp_path / "wireguard"
    wireguard_path.mkdir()
    (temp_path / "static").symlink_to(repo_root / "src" / "static", target_is_directory=True)
    (temp_path / "wg-dashboard.ini").write_text(
        f"[Server]\nwg_conf_path = {wireguard_path}\n",
        encoding="utf-8"
    )

    old_cwd = os.getcwd()
    old_configuration_path = os.environ.get("CONFIGURATION_PATH")
    os.environ["CONFIGURATION_PATH"] = str(temp_path)
    sys.path.insert(0, str(repo_root / "src"))
    sys.modules.pop("dashboard", None)
    try:
        os.chdir(temp_path)
        module = importlib.import_module("dashboard")
    finally:
        os.chdir(old_cwd)

    yield module

    sys.path.remove(str(repo_root / "src"))
    if old_configuration_path is None:
        os.environ.pop("CONFIGURATION_PATH", None)
    else:
        os.environ["CONFIGURATION_PATH"] = old_configuration_path


@pytest.fixture
def client_and_config(dashboard_module, monkeypatch):
    config = FakeWireguardConfiguration()
    monkeypatch.setitem(dashboard_module.WireguardConfigurations, CONFIG_NAME, config)
    client = dashboard_module.app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["username"] = "admin"
        flask_session["role"] = "admin"
    return client, config


def peer_payload(**overrides):
    payload = {
        "bulkAdd": False,
        "name": "peer",
        "public_key": VALID_PUBLIC_KEY,
        "private_key": "",
        "allowed_ips": ["10.0.0.2/32"],
        "allowed_ips_validation": True,
        "endpoint_allowed_ip": "0.0.0.0/0",
        "DNS": "1.1.1.1",
        "mtu": 1420,
        "keepalive": 21,
        "notes": "",
        "preshared_key": "",
    }
    payload.update(overrides)
    return payload


def add_peer(client, payload):
    return client.post(f"/api/addPeers/{CONFIG_NAME}", json=payload)


def test_add_peer_accepts_public_key_without_private_key(client_and_config):
    client, config = client_and_config

    response = add_peer(client, peer_payload())

    assert response.status_code == 200
    assert response.get_json()["status"] is True
    assert config.added_peers[0]["id"] == VALID_PUBLIC_KEY
    assert config.added_peers[0]["private_key"] == ""


def test_add_peer_rejects_malformed_public_key_before_creating_peer(client_and_config):
    client, config = client_and_config

    response = add_peer(client, peer_payload(public_key="not-a-wireguard-key"))

    assert response.status_code == 200
    assert response.get_json()["status"] is False
    assert config.added_peers == []


def test_add_peer_rejects_public_key_with_trailing_newline(client_and_config):
    client, config = client_and_config

    response = add_peer(client, peer_payload(public_key=VALID_PUBLIC_KEY + "\n"))

    assert response.status_code == 200
    assert response.get_json()["status"] is False
    assert config.added_peers == []


def test_add_peer_rejects_malformed_private_key_before_generating_public_key(client_and_config):
    client, config = client_and_config

    response = add_peer(client, peer_payload(public_key="", private_key="not-a-wireguard-key"))

    assert response.status_code == 200
    assert response.get_json()["status"] is False
    assert config.added_peers == []


def test_add_peer_rejects_mismatched_private_and_public_keys(client_and_config, dashboard_module, monkeypatch):
    client, config = client_and_config
    different_public_key = "AQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    monkeypatch.setattr(
        dashboard_module,
        "GenerateWireguardPublicKey",
        lambda _private_key: (True, different_public_key)
    )

    response = add_peer(client, peer_payload(private_key=VALID_PRIVATE_KEY))

    assert response.status_code == 200
    assert response.get_json()["status"] is False
    assert config.added_peers == []


def test_add_peer_generates_key_pair_when_no_keys_are_provided(client_and_config, dashboard_module, monkeypatch):
    client, config = client_and_config
    generated_private_key = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    generated_public_key = "AQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    monkeypatch.setattr(dashboard_module, "GenerateWireguardPrivateKey", lambda: (True, generated_private_key))
    monkeypatch.setattr(dashboard_module, "GenerateWireguardPublicKey", lambda _private_key: (True, generated_public_key))

    response = add_peer(client, peer_payload(public_key="", private_key=""))

    assert response.status_code == 200
    assert response.get_json()["status"] is True
    assert config.added_peers[0]["id"] == generated_public_key
    assert config.added_peers[0]["private_key"] == generated_private_key
