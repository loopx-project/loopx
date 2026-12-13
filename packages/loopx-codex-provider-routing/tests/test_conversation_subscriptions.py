"""Two simultaneous model-only subscriptions share an owner, never a login switch."""
import contextlib
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from loopx_codex_provider_routing import native_host
from loopx_codex_provider_routing.native import NativeAccounts, atomic


def test_conversation_pins_keep_identity_and_refresh_under_the_owner(tmp_path, monkeypatch):
    home = tmp_path / "native"
    accounts = {"first": "first", "second": "second"}
    versions = {"first": 1, "second": 1}
    active = "first"
    manager = SimpleNamespace(auth="active", slot=lambda name: name)
    reads = []

    @contextlib.contextmanager
    def hold(*, enrollment):
        assert enrollment
        reads.append("start")
        yield
        reads.append("end")

    manager.lock = hold

    def read_private(name):
        assert reads[-1] == "start"
        if name == "active":
            name = active
        return json.dumps({"tokens": {"access_token": f"synthetic-{name}-{versions[name]}",
                                      "account_id": accounts[name]}}).encode()

    def status(*, adopt_current):
        assert not adopt_current and reads[-1] == "start"
        return {"active_slot": active, "slots": list(accounts), "current_login_matches": True,
                "selection_revision": "held", "recovery_required": False}

    host = SimpleNamespace(manager=manager, status=status, accounts=SimpleNamespace(
        identity=lambda raw: hashlib.sha256(json.loads(raw)["tokens"]["account_id"].encode()).hexdigest(),
        read_private=read_private, auth_kind=lambda _: "subscription"))
    monkeypatch.setattr(native_host, "NativeHost", lambda _adapter, *, reconcile_services: None if reconcile_services else host)
    owner = NativeAccounts(tmp_path / "state", clock=lambda: 100)
    owner.root.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(owner, "observer_health", lambda _: {"state": "healthy"})
    assert owner.conversation_subscriptions(codex_home=home) == []
    state = owner._load()
    state.update(policy={"enabled": True, "slots": list(accounts)}, adapter={"profile": {"home": str(home)}},
                 action="ready", accounts=[{"slot": s, "availability": "available", "observed_at": 90} for s in accounts])
    atomic(owner.path, state)
    before = owner.path.read_bytes()
    assert owner.conversation_subscriptions(codex_home=home) == ["first", "second"]
    primary, secondary = (owner.conversation_subscription(codex_home=home, slot=s) for s in accounts)
    assert primary.read()["chatgptAccountId"] == "first"
    assert secondary.read()["chatgptAccountId"] == "second"
    assert "synthetic-" not in repr(secondary)
    active = "second"
    versions["second"] += 1
    assert secondary.read(refresh=True, previous_account_id="second")["accessToken"] == "synthetic-second-2"
    assert primary.read()["chatgptAccountId"] == "first"
    with pytest.raises(native_host.HostError):
        secondary.read(refresh=True, previous_account_id="first")
    with pytest.raises(native_host.HostError):
        owner.conversation_subscription(codex_home=tmp_path, slot="second")
    accounts["second"] = "replacement"
    with pytest.raises(native_host.HostError):
        secondary.read()
    with pytest.raises(native_host.HostError):
        owner.conversation_subscription(codex_home=home, slot="second", account_ref=secondary.account_ref)
    assert owner.path.read_bytes() == before
    atomic(owner.path, {**state, "policy": {"enabled": False, "slots": list(accounts)}})
    with pytest.raises(native_host.HostError):
        primary.read()
