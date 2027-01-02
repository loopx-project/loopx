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

    # Desktop capacity can be unavailable while an independent pin remains fresh.
    state["action"] = "quota_unknown"
    state["accounts"][0]["availability"] = "unknown"
    atomic(owner.path, state)
    assert owner.conversation_subscriptions(codex_home=home) == ["second"]
    assert secondary.read()["chatgptAccountId"] == "second"
    with pytest.raises(native_host.HostError):
        primary.read()
    state = json.loads(before)
    atomic(owner.path, state)
    assert primary.read()["chatgptAccountId"] == "first"

    active = "second"
    versions["second"] += 1
    assert secondary.read(refresh=True, previous_account_id="second")["accessToken"] == "synthetic-second-2"
    assert primary.read()["chatgptAccountId"] == "first"
    with pytest.raises(native_host.HostError):
        secondary.read(refresh=True, previous_account_id="first")
    with pytest.raises(native_host.HostError):
        owner.conversation_subscription(codex_home=tmp_path, slot="second")
    # Existing pins only. A broker already used for a turn cannot migrate on refresh.
    active = "first"
    state["accounts"][1].update(availability="exhausted", reset_at=150)
    state["accounts"][0]["primary_used"] = 10
    def resume():
        return owner.conversation_subscription(codex_home=home, slot="second", account_ref=secondary.account_ref)
    atomic(owner.path, state)
    with pytest.raises(native_host.HostError):
        resume()
    state["policy"]["managed_subscription_failover"] = True
    atomic(owner.path, state)
    with pytest.raises(native_host.HostError):
        owner.conversation_subscription(codex_home=home, slot="second")
    with pytest.raises(native_host.HostError):
        secondary.read()
    fallback = resume()
    assert fallback.slot == "second" and fallback.account_ref == secondary.account_ref
    assert fallback.epoch == primary.epoch
    assert fallback.read()["chatgptAccountId"] == "first"
    accounts["first"] = "replaced"
    with pytest.raises(native_host.HostError):
        fallback.read()
    accounts["first"] = "first"
    accounts["second"] = "replaced"
    with pytest.raises(native_host.HostError):
        resume()
    accounts["second"] = "second"
    state["accounts"][1]["availability"] = "available"
    atomic(owner.path, state)
    assert resume().read()["chatgptAccountId"] == "second"
    atomic(owner.path, json.loads(before))
    accounts["second"] = "replacement"
    with pytest.raises(native_host.HostError):
        secondary.read()
    with pytest.raises(native_host.HostError):
        owner.conversation_subscription(codex_home=home, slot="second", account_ref=secondary.account_ref)
    assert owner.path.read_bytes() == before
    atomic(owner.path, {**state, "policy": {"enabled": False, "slots": list(accounts)}})
    with pytest.raises(native_host.HostError):
        primary.read()


def test_failover_requires_explicit_owner_opt_in(tmp_path):
    owner = NativeAccounts(tmp_path)
    policy = {"enabled": False, "slots": ["first", "second"]}
    with pytest.raises(native_host.HostError, match="invalid_policy"):
        owner.configure(expected_revision=0, **policy, managed_subscription_failover="true")
    for revision, change, expected in [(0, {}, False), (1, {"managed_subscription_failover": True}, True),
                                       (2, {}, True), (3, {"managed_subscription_failover": False}, False)]:
        result = owner.configure(expected_revision=revision, **policy, **change)
        assert result["policy"].get("managed_subscription_failover", False) is expected
        assert owner._load()["policy"] == result["policy"]


@pytest.mark.parametrize("outcome", ["ready", "revoked", "idle", "stale", "next", "new"])
def test_saved_pin_waits_only_for_one_active_observation(tmp_path, monkeypatch, outcome):
    from loopx_codex_provider_routing import native

    owner = NativeAccounts(tmp_path / "state")
    elapsed = 0
    reads = []
    checking = {"state": "healthy", "checked_at": 100, "next_check_at": None}

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds
        if elapsed >= 17:
            holder.close()

    def health(enabled):
        assert enabled
        if outcome == "next" and elapsed >= 15:
            return dict(checking, checked_at=112)
        if outcome == "idle":
            return dict(checking, next_check_at=160)
        return dict(checking, state="overdue") if outcome == "stale" else checking

    def status(*, adopt_current):
        assert not adopt_current
        reads.append(elapsed)
        return {"active_slot": "first", "slots": ["first"], "current_login_matches": True,
                "selection_revision": "held", "recovery_required": False}

    home = tmp_path / "native"
    account = SimpleNamespace(read_private=lambda _: b"synthetic", identity=lambda _: "a" * 64,
                              auth_kind=lambda _: "subscription")
    manager = SimpleNamespace(lock=lambda **kw: contextlib.nullcontext(), auth="active", slot=lambda name: name)
    host = SimpleNamespace(manager=manager, status=status, accounts=account)
    monkeypatch.setattr(native_host, "NativeHost", lambda *args, **kwargs: host)
    monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    monkeypatch.setattr(owner, "observer_health", health)
    owner.clock = lambda: 100 + elapsed
    with contextlib.ExitStack() as holder:
        holder.enter_context(owner._lock())
        state = owner._load()
        state.update(policy={"enabled": outcome != "revoked", "slots": ["first"]},
                     adapter={"profile": {"home": str(home)}}, action="ready",
                     accounts=[{"slot": "first", "availability": "available", "observed_at": 90}])
        atomic(owner.path, state)
        def resume():
            return owner.conversation_subscription(codex_home=home, slot="first",
                                                   account_ref=None if outcome == "new" else "a" * 64)

        if outcome == "ready":
            assert resume().account_ref == "a" * 64
            assert len(reads) == 1 and reads[0] >= 17
        else:
            with pytest.raises(native_host.HostError if outcome == "revoked" else BlockingIOError):
                resume()
            assert not reads


@pytest.mark.parametrize("case", ["busy", "timeout", "persistent", "replaced", "revoked", "refresh"])
def test_pinned_login_rechecks_only_transient_reads(tmp_path, monkeypatch, case):
    import subprocess

    home = tmp_path / "native"
    owner = NativeAccounts(tmp_path / "state", clock=lambda: 100)
    owner.root.mkdir(parents=True, mode=0o700)
    state = owner._load()
    state.update(policy={"enabled": True, "slots": ["first"]}, adapter={"profile": {"home": str(home)}},
                 action="ready", accounts=[{"slot": "first", "availability": "available", "observed_at": 90}])
    atomic(owner.path, state)
    account = SimpleNamespace(read_private=lambda _: b"synthetic", identity=lambda _: "a" * 64,
                              auth_kind=lambda _: "subscription")
    manager = SimpleNamespace(lock=lambda **kw: contextlib.nullcontext(), auth="active", slot=lambda name: name)
    host = SimpleNamespace(manager=manager, accounts=account)
    monkeypatch.setattr(native_host, "NativeHost", lambda *args, **kwargs: host)
    monkeypatch.setattr(native_host, "model_login", lambda _: {"chatgptAccountId": "first"})
    calls = []

    def route(*args):
        calls.append(len(calls))
        if len(calls) == 2:
            if case == "revoked":
                raise native_host.HostError("subscription_unavailable")
            if case == "replaced":
                account.identity = lambda _: "b" * 64
            if case == "timeout":
                raise subprocess.TimeoutExpired("policy", 10)
            raise BlockingIOError()
        if case == "persistent" and len(calls) > 2:
            raise BlockingIOError()
        return {"slots": ["first"]}, "first"

    monkeypatch.setattr(owner, "_conversation_slots", route)
    pin = owner.conversation_subscription(codex_home=home, slot="first", account_ref="a" * 64)
    if case in ("busy", "timeout"):
        assert pin.read()["chatgptAccountId"] == "first"
    else:
        expected = native_host.HostError if case in ("replaced", "revoked") else BlockingIOError
        with pytest.raises(expected):
            pin.read(refresh=case == "refresh")
    assert len(calls) == (2 if case in ("revoked", "refresh") else 3)


@pytest.mark.parametrize("case", ["launch", "account", "persistent", "revoked", "replaced", "new", "provider_busy"])
def test_saved_pin_rechecks_brief_vault_contention(tmp_path, monkeypatch, case):
    from loopx_codex_provider_routing import native, native_account_store as vault

    home = tmp_path / "profile"
    manager = vault.Accounts(tmp_path, {"home": home, "frontend": home}, None, None, None)
    owner = NativeAccounts(tmp_path / "state", clock=lambda: 100)
    owner.root.mkdir(parents=True, mode=0o700)
    state = owner._load()
    state.update(policy={"enabled": True, "slots": ["first"]}, adapter={"profile": {"home": str(home)}},
                 action="ready", accounts=[{"slot": "first", "availability": "available", "observed_at": 90}])
    atomic(owner.path, state)
    monkeypatch.setattr(owner, "observer_health", lambda _: {"state": "healthy"})
    reads = []
    account = SimpleNamespace(read_private=lambda path: reads.append(path) or b"synthetic",
                              identity=lambda _: "a" * 64, auth_kind=lambda _: "subscription")
    host = SimpleNamespace(manager=manager, accounts=account, status=lambda **kw: {
        "active_slot": "first", "slots": ["first"], "current_login_matches": True, "recovery_required": False})
    monkeypatch.setattr(native_host, "NativeHost", lambda *args, **kw: host)
    waits = []

    with contextlib.ExitStack() as holder:
        holder.enter_context(vault.credential_lock(tmp_path) if case == "account" else manager.lock())

        def release(seconds):
            assert not waits and not reads
            waits.append(seconds)
            if case != "persistent":
                holder.close()
            with owner._lock():
                if case == "revoked":
                    state["policy"]["enabled"] = False
                    atomic(owner.path, state)
                if case == "replaced":
                    account.identity = lambda _: "b" * 64
            if case == "provider_busy":
                holder.enter_context(owner._lock())

        monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: 0, sleep=release))

        def resume():
            return owner.conversation_subscription(codex_home=home, slot="first",
                                                   account_ref=None if case == "new" else "a" * 64)

        if case in ("launch", "account"):
            assert resume().account_ref == "a" * 64
        else:
            error = native_host.HostError if case in ("revoked", "replaced") else BlockingIOError
            with pytest.raises(error):
                resume()
        assert waits == ([] if case == "new" else [0.05])
        assert reads == ([manager.slot("first"), manager.auth] if case in ("launch", "account", "replaced") else [])
