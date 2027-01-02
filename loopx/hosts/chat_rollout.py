"""One launchd listener for compatible immutable Chat releases on the same host."""
from __future__ import annotations

import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from ..file_lock import write_json_atomic
from ..runtime_activation import RuntimeActivationDeferred
from ..release_manifest import release_runtime_identity
from .chat_generation import WORKER_FD, Message, receive, send

BINDING = "LOOPX_CHAT_ROLLING_BINDING"


def directory(binding: str) -> Path:
    if not re.fullmatch("[a-f0-9]{32}", binding):
        raise ValueError("invalid Chat rolling binding")
    path = Path.home() / ".loopx" / "chat-hosts" / binding
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("invalid Chat rolling directory")
    return path


def _launcher(releases: Path, identity: Message) -> Path:
    name = identity.get("release_id")
    if (releases.name != "releases" or not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)):
        raise ValueError("invalid Chat release")
    root = releases / name
    launcher = root / "scripts/loopx"
    if (launcher.resolve(strict=True) != launcher or not (root / "loopx/hosts/chat_rollout.py").is_file()
            or not identity.get("source_revision") or release_runtime_identity(root) != identity):
        raise ValueError("unverified Chat release")
    return launcher


class RollResponseLost(RuntimeError):
    """Selection was sent, but the listener's decision is unknown."""


def _control(binding: str, request: Message) -> Message:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(45)
        client.connect(str(directory(binding) / "control"))
        send(client, request)
        try:
            response = receive(client)
        except (TimeoutError, EOFError, ConnectionError) as exc:
            if "identity" in request:
                raise RollResponseLost("Chat generation response lost") from exc
            if isinstance(exc, TimeoutError):
                raise RuntimeActivationDeferred("chat_work_pending", ["com.loopx.chat"]) from exc
            raise RuntimeError("Chat generation unavailable") from exc
        if response.get("deferred"):
            raise RuntimeActivationDeferred("chat_work_pending", ["com.loopx.chat"])
        return response


def check_roll(binding: str, pid: int, identity: Message) -> None:
    # Advisory only. Never send the activation key to an older listener.
    # Its unknown-request response still requires the full verified switch.
    response = _control(binding, {"pid": pid, "check_identity": identity})
    if response not in ({"checked": identity}, {"ready": None}):
        raise RuntimeError("Chat generation check unavailable")


def request_roll(binding: str, pid: int, identity: Message) -> None:
    if _control(binding, {"pid": pid, "identity": identity}) != {"ready": identity}:
        raise RuntimeError("Chat generation not activated")


class _Generation:
    def __init__(self, releases: Path, identity: Message, args: list[str]):
        launcher = _launcher(releases, identity)
        self.identity = identity
        self.channel, child = socket.socketpair()
        self.channel.settimeout(45)
        with child:
            env = {k: v for k, v in os.environ.items()
                   if k not in {BINDING, "LOOPX_RELEASE_ROOT", "PYTHONPATH", "LOOPX_CHAT_ROLLING"}}
            env[WORKER_FD] = str(child.fileno())
            env["LOOPX_PYTHON"] = sys.executable
            self.process = subprocess.Popen([str(launcher), *args], env=env, pass_fds=(child.fileno(),))
        try:
            if receive(self.channel) != {"protocol": 1, "identity": identity}:
                raise ValueError("Chat worker identity mismatch")
        except BaseException:
            self.close()
            raise

    def dispatch(self, conn: socket.socket) -> None:
        socket.send_fds(self.channel, [b"H"], [conn.fileno()])
        if self.channel.recv(1) != b"H":
            raise ConnectionError("Chat worker did not acknowledge the connection")

    def command(self, op: bytes, sessions: list[str] | None = None) -> Message:
        self.channel.sendall(op)
        if sessions is not None:
            send(self.channel, {"sessions": sessions})
        return receive(self.channel)

    def close(self) -> None:
        self.channel.close()
        # Reap separately. An old handler can still be closing its transport.
        threading.Thread(target=self.process.wait, daemon=True).start()


def _session_route(conn: socket.socket) -> str | None:
    # A routing hint only. Authentication, authorization and parsing stay in
    # the original HTTP handler. Never consume, log or reconstruct requests.
    deadline = time.monotonic() + 3
    try:
        conn.settimeout(3)
        while True:
            line = conn.recv(4096, socket.MSG_PEEK)
            if not line or len(line) >= 4096 or b"\n" in line or time.monotonic() >= deadline:
                break
            time.sleep(.005)
        method, target, _ = line.split(b"\n", 1)[0].decode("ascii").split()
        parts = urlsplit(target).path.strip("/").split("/")
        if (len(parts) >= 4 and parts[:3] == ["api", "chat", "sessions"]
                and (method == "GET" or parts[-1] in {"interrupt", "steer"})):
            return parts[3]
    except (ValueError, OSError):
        pass
    finally:
        conn.settimeout(None)
    return None


class _Listener:
    def __init__(self, releases: Path, args: list[str], pin: Path, initial: Message):
        self.releases, self.args, self.pin = releases, args, pin
        self.lock = threading.Condition()
        self.restarting = False
        self.active = _Generation(releases, initial, args)
        # Routing hints only. The queue claim gate still owns each Session.
        self.draining: dict[_Generation, set[str]] = {}
        self.pending: set[str] = set()
        self.active.command(b"I")

    def _live_active(self) -> _Generation:
        # The control loop and each route hold the same lock. Replace an
        # exited worker only before transferring a new connection. A lost
        # acknowledgement after transfer must never trigger a second dispatch.
        self.lock.wait_for(lambda: not self.restarting)
        if self.active in self.draining or self.active.process.poll() is not None:
            self._replace_active()
        return self.active

    def _replace_active(self) -> None:
        # Only fresh admissions need the replacement. Keep the ordered control
        # channels of surviving owners available while the new worker starts.
        old = self.active
        rollback = old in self.draining
        if not rollback:
            old.close()
        op = b"A" if rollback else (b"F" if self.draining else b"I")
        self.restarting = True
        self.lock.release()
        try:
            replacement = _Generation(self.releases, old.identity, self.args)
            try:
                replacement.command(op)
            except BaseException:
                replacement.close()
                raise
        finally:
            self.lock.acquire()
            self.restarting = False
            self.lock.notify_all()
        self.active = replacement

    def route(self, conn: socket.socket) -> None:
        with conn:
            with self.lock:
                if not self.draining:
                    self._live_active().dispatch(conn)
                    return
            sid = _session_route(conn)
            with self.lock:
                # A younger reader can be waiting on the same Session fence.
                # Prefer the oldest live owner until its worker releases it.
                for worker, owned in list(self.draining.items()):
                    if sid in owned and sid in self._drain(worker):
                        worker.dispatch(conn)
                        return
                self._live_active().dispatch(conn)

    def accept(self, listener: socket.socket) -> None:
        while True:
            conn, _ = listener.accept()
            threading.Thread(target=self.route, args=(conn,), daemon=True).start()

    def _census(self, worker: _Generation, state: Message) -> set[str]:
        owned = set(state["owned"])
        self.pending.update(self.draining.get(worker, set()) - owned)
        self.pending.update(state["wake"])
        self.draining[worker] = owned
        return owned

    def _drain(self, worker: _Generation) -> set[str]:
        try:
            state = worker.command(b"S")
        except (EOFError, ConnectionError):
            # Reconcile only this worker's Sessions through the current owner.
            self.pending.update(self.draining[worker])
        else:
            owned = self._census(worker, state)
            if owned or state["busy"]:
                return owned
        # Keep retirement visible until a replacement acknowledges startup,
        # even if the last Session finishes while the lock is released.
        if worker is not self.active:
            del self.draining[worker]
            worker.close()
        return set()

    def advance(self) -> None:
        with self.lock:
            for worker in list(self.draining):
                self._drain(worker)
            worker = self._live_active()
            if self.pending:
                batch = sorted(self.pending)[:128]
                try:
                    retry = worker.command(b"W", batch)["retry"]
                except (EOFError, ConnectionError):
                    self._replace_active()
                    return
                self.pending.difference_update(batch)
                self.pending.update(retry)

    def switch(self, identity: Message) -> None:
        if identity == self.active.identity:
            return
        candidate = _Generation(self.releases, identity, self.args)
        try:
            # Continue serving on the old worker while scheduled callbacks
            # finish. Only the claim barrier and commit serialize with ingress.
            with self.lock:
                old = self._live_active()
                state = old.command(b"D")
            while not state["background_stopped"]:
                time.sleep(.1)
                with self.lock:
                    state = old.command(b"S")
            with self.lock:
                self._census(old, old.command(b"R"))
                try:
                    write_json_atomic(self.pin, identity, mode=0o600, fsync_directory=True)
                    candidate.command(b"A")
                except (OSError, EOFError, ValueError):
                    # A restart must not select the rejected release even
                    # if starting the fallback also fails.
                    write_json_atomic(self.pin, old.identity, mode=0o600, fsync_directory=True)
                    self._replace_active()
                    raise
                self.active = candidate
        finally:
            if self.active is not candidate:
                candidate.close()


def serve_supervised(host: str, port: int, *, root: Path = Path(__file__).resolve().parents[2]) -> None:
    from ..status_server import is_loopback_host
    if not is_loopback_host(host) or "--no-open" not in sys.argv:
        raise ValueError("rolling Chat requires a headless loopback service")
    path = directory(os.environ.pop(BINDING))
    from .hosts_regular_file_io import read_regular_json

    pin = path / "active.json"
    try:
        initial = read_regular_json(pin)
    except FileNotFoundError:
        initial = release_runtime_identity(root)
    args = [arg for arg in sys.argv[1:] if arg != "--replace-existing-loopx-chat"]
    address = path / "control"
    with socket.create_server((host, port), backlog=128) as listener, socket.socket(socket.AF_UNIX) as control:
        address.unlink(missing_ok=True)
        control.bind(str(address))
        control.listen(1)
        control.settimeout(.3)
        router = _Listener(root.parent, args, pin, initial)
        pump = threading.Thread(target=router.accept, args=(listener,), daemon=True)
        pump.start()
        try:
            while pump.is_alive():
                router.advance()
                try:
                    client, _ = control.accept()
                except TimeoutError:
                    continue
                with client:
                    client.settimeout(3)
                    try:
                        request = receive(client)
                        probe = "check_identity" in request
                        key = "check_identity" if probe else "identity"
                        identity = request.get(key)
                        if (request.get("pid") != os.getpid() or set(request) != {"pid", key}
                                or not isinstance(identity, dict)):
                            raise ValueError("unexpected Chat owner")
                        if probe:
                            try:
                                _launcher(root.parent, identity)
                            except (OSError, ValueError):
                                # A legacy ready:null response means "probe unsupported".
                                send(client, {"checked": None})
                            else:
                                send(client, {"checked": identity})
                        else:
                            router.switch(identity)
                            send(client, {"ready": router.active.identity})
                    except (OSError, EOFError, ValueError):
                        try:
                            send(client, {"ready": None})
                        except OSError:
                            pass
                        continue
            raise RuntimeError("Chat listener or generation exited")
        finally:
            router.active.close()
            for worker in router.draining:
                worker.close()
