use crate::service_endpoints::{ServiceEndpoints, WorkspaceSurface};
use command_group::{CommandGroup, GroupChild};
use std::{
    env,
    ffi::{OsStr, OsString},
    fmt, fs,
    io::{ErrorKind, Read, Write},
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::OnceLock,
    thread,
    time::{Duration, Instant},
};

/// Loopback services required for full runtime adoption.
pub const SERVICE_KINDS: [ServiceKind; 1] = [ServiceKind::Chat];

const STARTUP_TIMEOUT: Duration = Duration::from_secs(15);
const PROBE_TIMEOUT: Duration = Duration::from_millis(500);
const MAX_PROBE_RESPONSE_BYTES: u64 = 1024 * 1024;

// Core owns activation admission. Keep its bounded reason codes intact across
// the native supervisor and recovery view; a deferred provider prerequisite is
// not a failed service transaction or proof that rollback happened.
pub(crate) fn activation_error_code(code: &str) -> Option<&'static str> {
    match code {
        "chat_work_pending" => Some("chat_work_pending"),
        "chat_state_unverified" => Some("chat_state_unverified"),
        "chat_service_unverified" => Some("chat_service_unverified"),
        "native_account_work_pending" => Some("native_account_work_pending"),
        "native_observer_provider_binding_required" => {
            Some("native_observer_provider_binding_required")
        }
        "native_observer_provider_upgrade_required" => {
            Some("native_observer_provider_upgrade_required")
        }
        "native_observer_requires_target_runtime" => {
            Some("native_observer_requires_target_runtime")
        }
        "service_runtime_alignment_unavailable" => Some("service_runtime_alignment_unavailable"),
        "service_runtime_alignment_failed" => Some("service_runtime_alignment_failed"),
        "service_runtime_route_unverified" => Some("service_runtime_route_unverified"),
        "service_runtime_rollback_failed" => Some("service_runtime_rollback_failed"),
        "service_port_occupied" => Some("service_port_occupied"),
        "workbench_not_installed" => Some("workbench_not_installed"),
        "workbench_build_required" => Some("workbench_build_required"),
        _ => None,
    }
}

pub(crate) fn terminal_service_error(code: &str) -> bool {
    matches!(code, "workbench_not_installed" | "workbench_build_required")
}

pub(crate) fn runtime_alignment_error(code: &str) -> bool {
    matches!(
        code,
        "native_account_work_pending"
            | "native_observer_provider_binding_required"
            | "native_observer_provider_upgrade_required"
            | "native_observer_requires_target_runtime"
            | "service_runtime_alignment_unavailable"
            | "service_runtime_route_unverified"
            | "service_runtime_alignment_failed"
            | "service_runtime_rollback_failed"
    )
}

pub(crate) fn retry_backoff_service_error(code: &str) -> bool {
    runtime_alignment_error(code) || code == "service_port_occupied"
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ServiceKind {
    Chat,
}

impl ServiceKind {
    pub(crate) fn label(self) -> &'static str {
        match self {
            Self::Chat => "chat",
        }
    }

    /// Name the service a `connecting` phase is waiting for.
    pub fn pending_label(pending: &[Self]) -> &'static str {
        match pending {
            [kind] => kind.label(),
            _ => "local",
        }
    }

    fn port(self) -> u16 {
        match self {
            Self::Chat => 8767,
        }
    }

    fn probe_path(self) -> &'static str {
        match self {
            Self::Chat => "/api/chat/readiness",
        }
    }

    fn expected_fingerprint(self) -> (&'static str, &'static str) {
        match self {
            Self::Chat => ("schema_version", "loopx_chat_capabilities_v1"),
        }
    }

    #[cfg(test)]
    fn command_args(self) -> Vec<String> {
        self.command_args_on_port(self.port())
    }

    fn command_args_on_port(self, port: u16) -> Vec<String> {
        let port = port.to_string();
        match self {
            Self::Chat => vec![
                "chat",
                "--global-registry",
                "--host",
                "127.0.0.1",
                "--port",
                &port,
                "--no-open",
            ],
        }
        .into_iter()
        .map(str::to_string)
        .collect()
    }

    fn command_args_for_launch(self, port: u16, scan_roots_file: Option<&Path>) -> Vec<OsString> {
        let mut args: Vec<OsString> = self
            .command_args_on_port(port)
            .into_iter()
            .map(OsString::from)
            .collect();
        if matches!(self, Self::Chat) {
            if let Some(path) = scan_roots_file {
                args.push(OsString::from("--scan-roots-file"));
                args.push(path.as_os_str().to_os_string());
            }
        }
        args
    }
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) struct WorkbenchLaunch {
    pub url: tauri::Url,
    pub data_dir: Option<PathBuf>,
}

fn workbench_scan_roots_file_from_launch(
    launch: &WorkbenchLaunch,
    isolated_state: Option<&Path>,
) -> Option<PathBuf> {
    launch
        .data_dir
        .clone()
        .or_else(|| isolated_state.map(|dir| dir.join("data")))
        .map(|dir| dir.join("workdirs.json"))
}

#[derive(Debug, Eq, PartialEq)]
enum Probe {
    Matching,
    Unavailable,
    Unresponsive,
    Foreign,
    Stale,
    ScanRootsMismatch(Option<String>),
}

#[derive(Debug)]
pub struct ServiceError(String);

impl fmt::Display for ServiceError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

impl std::error::Error for ServiceError {}

struct OwnedService {
    child: GroupChild,
    kind: ServiceKind,
}

impl OwnedService {
    fn stop(&mut self) {
        #[cfg(target_os = "macos")]
        let group = self.child.id();
        let _ = self.child.kill();
        let _ = self.child.wait();
        #[cfg(target_os = "macos")]
        if let Err(error) = crate::service_lifetime::wait_for_group_exit(group) {
            eprintln!(
                "LoopX owned {} stop not confirmed: {error}",
                self.kind.label()
            );
        }
    }
}

pub struct ServiceSet {
    owned: Vec<OwnedService>,
    runtime: SelectedRuntime,
    last_recovery_attempt: Option<Instant>,
    /// True when a stale LoopX service was restarted so the running frontend
    /// was transparently moved onto the current installed release.
    pub healed: bool,
    chat_deferred: bool,
    workspace_launch_url: Option<tauri::Url>,
    isolated_workbench_state: Option<tempfile::TempDir>,
    workbench_scan_roots_file: Option<PathBuf>,
    scan_roots_notice: Option<String>,
}

/// Freeze one selected artifact for both concurrently started services.
#[derive(Clone)]
pub(crate) struct SelectedRuntime {
    pub executable: String,
    pub identity: Option<serde_json::Value>,
}

/// A qualified installation is reusable only when its required listeners
/// answer with its exact identity. Observation starts/stops no service.
pub(crate) fn runtime_ready(runtime: &SelectedRuntime, endpoints: &ServiceEndpoints) -> bool {
    runtime.identity.is_some()
        && endpoints.required_services().iter().all(|kind| {
            probe_on_port(*kind, endpoints.port(*kind), runtime.identity.as_ref())
                == Probe::Matching
        })
}

impl ServiceSet {
    pub(crate) fn runtime(&self) -> &SelectedRuntime {
        &self.runtime
    }

    pub(crate) fn chat_deferred(&self) -> bool {
        self.chat_deferred
    }

    pub(crate) fn runtime_identity(&self) -> Option<&serde_json::Value> {
        if self.chat_deferred {
            return None;
        }
        self.runtime.identity.as_ref()
    }

    pub(crate) fn workspace_launch_url(&self) -> Option<&tauri::Url> {
        self.workspace_launch_url.as_ref()
    }

    pub(crate) fn scan_roots_notice(&self) -> Option<&str> {
        self.scan_roots_notice.as_deref()
    }

    pub(crate) fn start(
        runtime: &SelectedRuntime,
        endpoints: &ServiceEndpoints,
        progress: impl Fn(&[ServiceKind]) + Sync,
    ) -> Result<Self, ServiceError> {
        Self::start_with_workbench(runtime, endpoints, None, progress)
    }

    pub(crate) fn start_with_workbench(
        runtime: &SelectedRuntime,
        endpoints: &ServiceEndpoints,
        workbench_dir: Option<&Path>,
        progress: impl Fn(&[ServiceKind]) + Sync,
    ) -> Result<Self, ServiceError> {
        Self::prepare_runtime(runtime, endpoints)?;
        if endpoints.surface == WorkspaceSurface::Workbench {
            let isolated_state = if endpoints.isolated {
                Some(tempfile::tempdir().map_err(|error| {
                    ServiceError(format!(
                        "could not create isolated Workbench state directory: {error}"
                    ))
                })?)
            } else {
                None
            };
            let (launch, mut isolated_state) =
                start_workbench(runtime, endpoints, workbench_dir, isolated_state)?;
            let scan_roots_file = workbench_scan_roots_file_from_launch(
                &launch,
                isolated_state.as_ref().map(|dir| dir.path()),
            );
            progress(&SERVICE_KINDS);
            let mut services = match Self::collect(
                [connect(
                    ServiceKind::Chat,
                    runtime,
                    endpoints,
                    scan_roots_file.as_deref(),
                )],
                runtime.clone(),
            ) {
                Ok(services) => services,
                Err(error)
                    if error.0 == "chat_work_pending"
                        && !endpoints.isolated
                        && probe_on_port(
                            ServiceKind::Chat,
                            endpoints.port(ServiceKind::Chat),
                            None,
                        ) == Probe::Matching =>
                {
                    let mut pending = Self::empty(runtime.clone());
                    pending.chat_deferred = true;
                    pending
                }
                Err(error) => {
                    if let Some(state_dir) = isolated_state.take() {
                        stop_isolated_workbench(runtime, state_dir.path());
                    }
                    return Err(error);
                }
            };
            services.workspace_launch_url = Some(launch.url);
            services.isolated_workbench_state = isolated_state;
            services.workbench_scan_roots_file = scan_roots_file;
            Ok(services)
        } else {
            progress(&SERVICE_KINDS);
            Self::collect(
                [connect(ServiceKind::Chat, runtime, endpoints, None)],
                runtime.clone(),
            )
        }
    }

    pub(crate) fn start_chat(
        runtime: &SelectedRuntime,
        endpoints: &ServiceEndpoints,
        progress: impl FnOnce(&[ServiceKind]),
    ) -> Result<Self, ServiceError> {
        Self::prepare_runtime(runtime, endpoints)?;
        progress(&SERVICE_KINDS);
        Self::collect(
            [connect(ServiceKind::Chat, runtime, endpoints, None)],
            runtime.clone(),
        )
    }

    fn prepare_runtime(
        #[cfg_attr(not(target_os = "macos"), allow(unused_variables))] runtime: &SelectedRuntime,
        #[cfg_attr(not(target_os = "macos"), allow(unused_variables))] endpoints: &ServiceEndpoints,
    ) -> Result<(), ServiceError> {
        #[cfg(target_os = "macos")]
        if !endpoints.isolated {
            align_managed_runtime(runtime, endpoints)?;
        }
        Ok(())
    }

    #[cfg(test)]
    fn open_workspace(
        runtime: &SelectedRuntime,
        endpoints: &ServiceEndpoints,
        chat: Result<Self, ServiceError>,
        launch: impl FnOnce() -> Result<(tauri::Url, Option<tempfile::TempDir>), ServiceError>,
    ) -> Result<Self, ServiceError> {
        let mut services = match chat {
            Ok(services) => services,
            Err(error)
                if error.0 == "chat_work_pending"
                    && endpoints.surface == WorkspaceSurface::Workbench
                    && !endpoints.isolated
                    && probe_on_port(
                        ServiceKind::Chat,
                        endpoints.port(ServiceKind::Chat),
                        None,
                    ) == Probe::Matching =>
            {
                let mut pending = Self::empty(runtime.clone());
                pending.chat_deferred = true;
                pending
            }
            Err(error) => return Err(error),
        };
        if endpoints.surface == WorkspaceSurface::Workbench {
            let (launch_url, isolated_state) = launch()?;
            services.workspace_launch_url = Some(launch_url);
            services.isolated_workbench_state = isolated_state;
        }
        Ok(services)
    }

    fn empty(runtime: SelectedRuntime) -> Self {
        Self {
            owned: Vec::new(),
            runtime,
            last_recovery_attempt: None,
            healed: false,
            chat_deferred: false,
            workspace_launch_url: None,
            isolated_workbench_state: None,
            workbench_scan_roots_file: None,
            scan_roots_notice: None,
        }
    }

    /// Fold finished connection attempts into one owned set. Every outcome
    /// surrenders its child here, so a set that fails still stops the
    /// processes its successful peers started.
    fn collect<const N: usize>(
        outcomes: [ServiceOutcome; N],
        runtime: SelectedRuntime,
    ) -> Result<Self, ServiceError> {
        let mut services = Self::empty(runtime);
        let mut failure = None;
        for outcome in outcomes {
            services.owned.extend(outcome.owned);
            services.healed |= outcome.healed;
            if services.scan_roots_notice.is_none() {
                services.scan_roots_notice = outcome.scan_roots_notice;
            }
            if let Err(error) = outcome.result {
                failure.get_or_insert(error);
            }
        }
        match failure {
            Some(error) => {
                services.stop();
                Err(error)
            }
            None => Ok(services),
        }
    }

    /// Recover only this window's exited owned children. Keep its qualified
    /// artifact, ports and healthy peer; never infer ownership from a listener.
    pub(crate) fn recover_exited(
        &mut self,
        endpoints: &ServiceEndpoints,
        now: Instant,
    ) -> Result<bool, ServiceError> {
        if self
            .last_recovery_attempt
            .is_some_and(|at| now.duration_since(at) < Duration::from_secs(2))
        {
            return Ok(false);
        }
        let mut recovered = false;
        for service in &mut self.owned {
            // Observe the direct child, not arbitrary worker descendants in
            // its process group. An unknown wait result grants no restart.
            let exited = match service.child.inner().try_wait() {
                Ok(status) => status.is_some(),
                Err(error) => {
                    self.last_recovery_attempt = Some(now);
                    return Err(ServiceError(error.to_string()));
                }
            };
            if !exited {
                continue;
            }
            self.last_recovery_attempt = Some(now);
            service.stop();
            let mut replacement = None;
            let result = connect_owned_service(
                service.kind,
                endpoints.port(service.kind),
                &self.runtime,
                self.workbench_scan_roots_file.as_deref(),
                &mut replacement,
            );
            if let Err(error) = result {
                if let Some(mut failed) = replacement {
                    failed.stop();
                }
                return Err(error);
            }
            *service = replacement.expect("successful private start owns its child");
            recovered = true;
        }
        Ok(recovered)
    }

    pub fn stop(&mut self) {
        if let Some(state_dir) = self.isolated_workbench_state.take() {
            stop_isolated_workbench(&self.runtime, state_dir.path());
        }
        for service in self.owned.iter_mut().rev() {
            service.stop();
        }
        self.owned.clear();
    }
}

fn stop_isolated_workbench(runtime: &SelectedRuntime, state_dir: &Path) {
    let mut command = Command::new(&runtime.executable);
    configure_runtime_environment(&mut command);
    command
        .args(["workbench", "stop", "--force", "--state-dir"])
        .arg(state_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let _ = timed_output_with_timeout(command, Duration::from_secs(10));
}

fn generate_isolated_workbench_token() -> String {
    use sha2::{Digest, Sha256};

    let mut hasher = Sha256::new();
    #[cfg(unix)]
    {
        let mut buf = [0u8; 32];
        if let Ok(mut urandom) = fs::File::open("/dev/urandom") {
            if std::io::Read::read_exact(&mut urandom, &mut buf).is_ok() {
                hasher.update(buf);
            }
        }
    }
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    hasher.update(nanos.to_le_bytes());
    hasher.update(std::process::id().to_le_bytes());
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(48);
    for byte in &digest[..24] {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{byte:02x}");
    }
    hex
}

fn ensure_isolated_workbench_env(state_dir: &Path, chat_port: u16) -> Result<(), ServiceError> {
    let env_path = state_dir.join(".env");
    if env_path.exists() {
        return Ok(());
    }
    let token = generate_isolated_workbench_token();
    let content = format!(
        "LOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:{chat_port}\n"
    );
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    match options.open(&env_path) {
        Ok(mut file) => {
            use std::io::Write;
            file.write_all(content.as_bytes()).map_err(|error| {
                ServiceError(format!(
                    "could not write isolated Workbench env file {}: {error}",
                    env_path.display()
                ))
            })
        }
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(()),
        Err(error) => Err(ServiceError(format!(
            "could not create isolated Workbench env file {}: {error}",
            env_path.display()
        ))),
    }
}

fn start_workbench(
    runtime: &SelectedRuntime,
    endpoints: &ServiceEndpoints,
    workbench_dir: Option<&Path>,
    isolated_state: Option<tempfile::TempDir>,
) -> Result<(WorkbenchLaunch, Option<tempfile::TempDir>), ServiceError> {
    let mut command = Command::new(&runtime.executable);
    configure_runtime_environment(&mut command);
    // Let the selected CLI resolve its defaults and reuse saved preferences.
    // A guessed --runtime-root is an explicit reconfiguration request.
    command.args(["--format", "json", "workbench", "start"]);
    // Request a scoped working session via the private lifecycle socket.
    command.env("LOOPX_WORKBENCH_DESKTOP_SESSION", "1");
    if let Some(dir) = workbench_dir {
        // The App's recovery bundle is a candidate, not an operator pin.
        command.env("LOOPX_WORKBENCH_BUNDLED_DIR", dir);
    }
    let isolated_state = if endpoints.isolated {
        let state_dir = match isolated_state {
            Some(existing) => existing,
            None => tempfile::tempdir().map_err(|error| {
                ServiceError(format!(
                    "could not create isolated Workbench state directory: {error}"
                ))
            })?,
        };
        ensure_isolated_workbench_env(state_dir.path(), endpoints.port(ServiceKind::Chat))?;
        command
            .arg("--state-dir")
            .arg(state_dir.path())
            .arg("--port")
            .arg(
                endpoints
                    .workbench_port()
                    .expect("isolated port")
                    .to_string(),
            );
        Some(state_dir)
    } else {
        None
    };
    let output = timed_output_with_timeout(command, Duration::from_secs(60)).ok_or_else(|| {
        ServiceError("LoopX Workbench did not answer start within 60 seconds".to_string())
    })?;
    let launch = parse_workbench_launch(
        &String::from_utf8_lossy(&output.stdout),
        endpoints.workbench_port(),
    )?;
    Ok((launch, isolated_state))
}

fn absolute_payload_dir(value: Option<&str>) -> Option<PathBuf> {
    let trimmed = value?.trim();
    if trimmed.is_empty() {
        return None;
    }
    let path = PathBuf::from(trimmed);
    path.is_absolute().then_some(path)
}

pub(crate) fn parse_workbench_launch(
    stdout: &str,
    expected_port: Option<u16>,
) -> Result<WorkbenchLaunch, ServiceError> {
    let payload: serde_json::Value = serde_json::from_str(stdout.trim()).map_err(|_| {
        ServiceError("LoopX Workbench returned an unreadable start response".to_string())
    })?;
    if payload["ok"] != serde_json::Value::Bool(true) {
        if let Some(code) = payload["error_code"]
            .as_str()
            .and_then(activation_error_code)
        {
            return Err(ServiceError(code.to_string()));
        }
        let reason = payload["error"]
            .as_str()
            .filter(|value| !value.trim().is_empty())
            .unwrap_or("LoopX Workbench failed to start");
        return Err(ServiceError(reason.to_string()));
    }
    let invalid = || ServiceError("Workbench did not return a matching loopback address".into());
    let address = |value: &serde_json::Value| {
        value.as_str()?.parse::<tauri::Url>().ok().filter(|url| {
            url.scheme() == "http"
                && url.host_str() == Some("127.0.0.1")
                && url.username().is_empty()
                && url.password().is_none()
                && matches!(url.port_or_known_default(), Some(1..=65534))
        })
    };
    // Only the private lifecycle response selects a shared port. Never derive
    // the privileged origin from a login link, a port scan or the WebView.
    let reported = payload
        .get("url")
        .map(|v| address(v).ok_or_else(invalid))
        .transpose()?;
    let parsed = match payload.get("access_url") {
        Some(value) => address(value).ok_or_else(invalid)?,
        None => reported.clone().ok_or_else(invalid)?,
    };
    if reported
        .as_ref()
        .is_some_and(|url| url.origin() != parsed.origin())
    {
        return Err(invalid());
    }
    match expected_port {
        Some(port) if parsed.port_or_known_default() == Some(port) => {}
        None if reported.is_some()
            && payload["service"] == "loopx-workbench"
            && payload["state"] == "running"
            && payload["instance_id"]
                .as_str()
                .is_some_and(|id| !id.is_empty()) => {}
        _ => return Err(invalid()),
    }
    let data_dir = absolute_payload_dir(payload["data_dir"].as_str()).or_else(|| {
        absolute_payload_dir(payload["state_dir"].as_str()).map(|dir| dir.join("data"))
    });
    Ok(WorkbenchLaunch {
        url: parsed,
        data_dir,
    })
}

#[cfg(test)]
pub(crate) fn parse_workbench_launch_url(
    stdout: &str,
    expected_port: u16,
) -> Result<tauri::Url, ServiceError> {
    parse_workbench_launch(stdout, Some(expected_port)).map(|launch| launch.url)
}

#[cfg(any(target_os = "macos", test))]
fn managed_runtime_alignment_args(executable: &str) -> [&str; 8] {
    [
        "--format",
        "json",
        "update",
        "activate",
        "--service",
        "chat",
        "--runtime-executable",
        executable,
    ]
}

#[cfg(target_os = "macos")]
fn align_managed_runtime(
    runtime: &SelectedRuntime,
    endpoints: &ServiceEndpoints,
) -> Result<(), ServiceError> {
    let required = endpoints.required_services();
    let managed = required
        .iter()
        .any(|kind| platform_managed_service_declared(env::var_os("HOME").as_deref(), *kind));
    if !managed
        || required
            .iter()
            .all(|kind| probe(*kind, runtime.identity.as_ref()) == Probe::Matching)
    {
        return Ok(());
    }
    let mut command = Command::new(&runtime.executable);
    configure_runtime_environment(&mut command);
    command.args(managed_runtime_alignment_args(&runtime.executable));
    managed_runtime_alignment_result(
        timed_output_with_timeout(command, Duration::from_secs(60)),
        runtime.identity.as_ref(),
    )
}

#[cfg(any(target_os = "macos", test))]
fn managed_runtime_alignment_result(
    output: Option<std::process::Output>,
    expected: Option<&serde_json::Value>,
) -> Result<(), ServiceError> {
    let payload = output
        .as_ref()
        .and_then(|result| serde_json::from_slice::<serde_json::Value>(&result.stdout).ok());
    let Some(payload) = payload.filter(|value| {
        value["schema_version"] == "loopx_runtime_service_activation_v1"
            && value["service"] == "chat"
    }) else {
        return Err(ServiceError("service_runtime_alignment_unavailable".into()));
    };
    if payload["ok"] == true
        && payload["status"] == "aligned"
        && payload["readiness_verified"] == true
        && expected.is_some_and(|identity| payload.get("runtime_identity") == Some(identity))
        && output
            .as_ref()
            .is_some_and(|result| result.status.success())
    {
        return Ok(());
    }
    let code = payload["reason"]
        .as_str()
        .and_then(activation_error_code)
        .unwrap_or("service_runtime_alignment_failed");
    if code == "chat_work_pending" && !(payload["ok"] == false && payload["status"] == "deferred") {
        return Err(ServiceError("service_runtime_alignment_failed".into()));
    }
    Err(ServiceError(code.into()))
}

// Ownership transfer (adopt, update handoff, stop) is exercisable without a
// real runtime: the set owns exactly the groups a test hands it, so a reclaim
// is observable on the same job objects production uses.
#[cfg(test)]
pub(crate) fn owned_set_for_test(children: Vec<GroupChild>) -> ServiceSet {
    ServiceSet {
        owned: children
            .into_iter()
            .map(|child| OwnedService {
                child,
                kind: ServiceKind::Chat,
            })
            .collect(),
        runtime: SelectedRuntime {
            executable: String::new(),
            identity: None,
        },
        last_recovery_attempt: None,
        healed: false,
        chat_deferred: false,
        workspace_launch_url: None,
        isolated_workbench_state: None,
        workbench_scan_roots_file: None,
        scan_roots_notice: None,
    }
}

/// One service's connection attempt. The child this App spawned travels with
/// the outcome even when the attempt failed, so `ServiceSet` can stop it
/// instead of leaking a process that no longer has an owner.
struct ServiceOutcome {
    owned: Option<OwnedService>,
    healed: bool,
    scan_roots_notice: Option<String>,
    result: Result<(), ServiceError>,
}

fn connect(
    kind: ServiceKind,
    runtime: &SelectedRuntime,
    endpoints: &ServiceEndpoints,
    scan_roots_file: Option<&Path>,
) -> ServiceOutcome {
    let mut owned = None;
    let mut healed = false;
    let mut scan_roots_notice = None;
    let result = if endpoints.isolated {
        connect_owned_service(
            kind,
            endpoints.port(kind),
            runtime,
            scan_roots_file,
            &mut owned,
        )
    } else {
        connect_service(
            kind,
            runtime,
            scan_roots_file,
            &mut owned,
            &mut healed,
            &mut scan_roots_notice,
        )
    };
    ServiceOutcome {
        owned,
        healed,
        scan_roots_notice,
        result,
    }
}

// Explicit private endpoints never borrow a listener or restart a LaunchAgent. A matching
// revision alone cannot establish the listener's registry/process ownership.
fn connect_owned_service(
    kind: ServiceKind,
    port: u16,
    runtime: &SelectedRuntime,
    scan_roots_file: Option<&Path>,
    owned: &mut Option<OwnedService>,
) -> Result<(), ServiceError> {
    if std::net::TcpStream::connect(("127.0.0.1", port)).is_ok() {
        return Err(ServiceError(format!(
            "LoopX {} private endpoint on port {port} is already occupied; retry startup",
            kind.label()
        )));
    }
    let mut command = Command::new(&runtime.executable);
    configure_runtime_environment(&mut command);
    if matches!(kind, ServiceKind::Chat) {
        configure_codex_chat_home(
            &mut command,
            env::var_os("HOME"),
            env::var_os("LOOPX_CHAT_CODEX_HOME"),
        );
    }
    command
        .args(kind.command_args_for_launch(port, scan_roots_file))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(target_os = "macos")]
    let child = crate::service_lifetime::spawn(&command);
    #[cfg(not(target_os = "macos"))]
    let child = command.group_spawn();
    let child = child.map_err(|error| {
        ServiceError(format!(
            "could not start private LoopX {}: {error}",
            kind.label()
        ))
    })?;
    *owned = Some(OwnedService { child, kind });
    let deadline = Instant::now() + STARTUP_TIMEOUT;
    while Instant::now() < deadline {
        let child = &mut owned.as_mut().expect("owned service").child;
        if child
            .try_wait()
            .map_err(|error| ServiceError(error.to_string()))?
            .is_some()
        {
            return Err(ServiceError(format!(
                "private LoopX {} exited before readiness on port {port}",
                kind.label()
            )));
        }
        match probe_on_port_with_scan_roots(kind, port, runtime.identity.as_ref(), scan_roots_file)
        {
            Probe::Matching => return Ok(()),
            Probe::ScanRootsMismatch(observed) => {
                return Err(scan_roots_mismatch_error(
                    port,
                    scan_roots_file,
                    observed.as_deref(),
                ));
            }
            Probe::Foreign | Probe::Stale => {
                return Err(ServiceError(format!(
                    "private LoopX {} reached an unexpected listener on port {port}; retry startup",
                    kind.label()
                )))
            }
            Probe::Unavailable | Probe::Unresponsive => thread::sleep(Duration::from_millis(100)),
        }
    }
    Err(ServiceError(format!(
        "private LoopX {} did not become ready on port {port}",
        kind.label()
    )))
}

fn connect_service(
    kind: ServiceKind,
    runtime: &SelectedRuntime,
    scan_roots_file: Option<&Path>,
    owned: &mut Option<OwnedService>,
    healed: &mut bool,
    scan_roots_notice: &mut Option<String>,
) -> Result<(), ServiceError> {
    connect_service_on_port(
        kind,
        kind.port(),
        runtime,
        scan_roots_file,
        owned,
        healed,
        scan_roots_notice,
    )
}

fn connect_service_on_port(
    kind: ServiceKind,
    port: u16,
    runtime: &SelectedRuntime,
    scan_roots_file: Option<&Path>,
    owned: &mut Option<OwnedService>,
    healed: &mut bool,
    scan_roots_notice: &mut Option<String>,
) -> Result<(), ServiceError> {
    let executable = &runtime.executable;
    let expected_runtime_identity = &runtime.identity;
    let stale_deadline = Instant::now() + STARTUP_TIMEOUT;
    loop {
        match probe_on_port_with_scan_roots(
            kind,
            port,
            expected_runtime_identity.as_ref(),
            scan_roots_file,
        ) {
            Probe::Matching => return Ok(()),
            Probe::ScanRootsMismatch(observed) => {
                // Keep borrowing the matching same-version shared Chat so existing
                // sessions and statically configured projects remain available;
                // surface an actionable notice for dynamic Workbench directories
                // instead of blocking Desktop startup or terminating the listener.
                *scan_roots_notice = Some(scan_roots_mismatch_notice(
                    port,
                    scan_roots_file,
                    observed.as_deref(),
                ));
                return Ok(());
            }
            Probe::Foreign => {
                eprintln!(
                    "LoopX {} port {port} is occupied by a service that is not LoopX {}",
                    kind.label(),
                    kind.label()
                );
                return Err(ServiceError("service_port_occupied".into()));
            }
            Probe::Stale => {
                // Self-heal: the port is owned by a LoopX service from a
                // different installed release (for example after a
                // `loopx update`). Terminate that stale listener and keep
                // waiting up to the startup timeout so a LaunchAgent-managed
                // service (KeepAlive + throttle) has time to restart on the
                // current release; unknown (Foreign) processes keep the
                // hard error.
                terminate_verified_listener(kind, executable, port)?;
                *healed = true;
                if Instant::now() >= stale_deadline {
                    return Err(ServiceError(format!(
                            "port {port} is serving LoopX {} from a different installed runtime and could not be restarted",
                            kind.label()
                        )));
                }
                thread::sleep(Duration::from_millis(200));
            }
            Probe::Unresponsive => {
                // A bound socket is not HTTP readiness. Give slow startup
                // a full grace period, then replace only a verified LoopX
                // listener; unknown processes still fail closed.
                if Instant::now() < stale_deadline {
                    thread::sleep(Duration::from_millis(100));
                    continue;
                }
                terminate_verified_listener(kind, executable, port)?;
                *healed = true;
                break;
            }
            Probe::Unavailable => break,
        }
    }

    if port == kind.port() && request_platform_managed_start(kind) {
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        while Instant::now() < deadline {
            match probe_on_port_with_scan_roots(
                kind,
                port,
                expected_runtime_identity.as_ref(),
                scan_roots_file,
            ) {
                Probe::Matching => return Ok(()),
                Probe::ScanRootsMismatch(observed) => {
                    *scan_roots_notice = Some(scan_roots_mismatch_notice(
                        port,
                        scan_roots_file,
                        observed.as_deref(),
                    ));
                    return Ok(());
                }
                Probe::Foreign => {
                    eprintln!(
                        "LoopX {} startup reached an unexpected service on port {port}",
                        kind.label()
                    );
                    return Err(ServiceError("service_port_occupied".into()));
                }
                Probe::Stale => {
                    terminate_verified_listener(kind, executable, port)?;
                    *healed = true;
                    request_platform_managed_start(kind);
                }
                Probe::Unavailable | Probe::Unresponsive => {}
            }
            thread::sleep(Duration::from_millis(100));
        }
        return Err(ServiceError(format!(
            "system-managed LoopX {} did not become ready on port {port}",
            kind.label()
        )));
    }

    // A declared machine service owns its registry and Chat store even while
    // launchd has it unloaded. Do not replace that source with an empty default.
    #[cfg(target_os = "macos")]
    if port == kind.port()
        && platform_managed_service_declared(env::var_os("HOME").as_deref(), kind)
    {
        return Err(ServiceError(format!(
            "system-managed LoopX {} is configured but not loaded; restore its service and retry",
            kind.label()
        )));
    }

    let mut command = Command::new(executable);
    configure_runtime_environment(&mut command);
    if matches!(kind, ServiceKind::Chat) {
        configure_codex_chat_home(
            &mut command,
            env::var_os("HOME"),
            env::var_os("LOOPX_CHAT_CODEX_HOME"),
        );
    }
    command
        .args(kind.command_args_for_launch(port, scan_roots_file))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let child = command.group_spawn().map_err(|error| {
        ServiceError(format!(
            "could not start LoopX {} with `{executable}`: {error}",
            kind.label()
        ))
    })?;
    *owned = Some(OwnedService { child, kind });

    let deadline = Instant::now() + STARTUP_TIMEOUT;
    while Instant::now() < deadline {
        match probe_on_port_with_scan_roots(
            kind,
            port,
            expected_runtime_identity.as_ref(),
            scan_roots_file,
        ) {
            Probe::Matching => return Ok(()),
            Probe::ScanRootsMismatch(observed) => {
                return Err(scan_roots_mismatch_error(
                    port,
                    scan_roots_file,
                    observed.as_deref(),
                ));
            }
            Probe::Foreign => {
                eprintln!(
                    "LoopX {} startup reached an unexpected service on port {port}",
                    kind.label()
                );
                return Err(ServiceError("service_port_occupied".into()));
            }
            Probe::Stale => {
                terminate_verified_listener(kind, executable, port)?;
                *healed = true;
                thread::sleep(Duration::from_millis(200));
            }
            Probe::Unavailable | Probe::Unresponsive => thread::sleep(Duration::from_millis(100)),
        }
    }
    Err(ServiceError(format!(
        "LoopX {} did not become ready on port {port}",
        kind.label()
    )))
}

#[cfg(target_os = "macos")]
fn request_platform_managed_start(kind: ServiceKind) -> bool {
    let label = platform_managed_service_label(kind);
    let uid = match Command::new("id").arg("-u").output() {
        Ok(output) if output.status.success() => {
            String::from_utf8_lossy(&output.stdout).trim().to_string()
        }
        _ => return false,
    };
    if uid.is_empty() {
        return false;
    }
    let target = format!("gui/{uid}/{label}");
    let loaded = Command::new("launchctl")
        .args(["print", target.as_str()])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|status| status.success());
    if !loaded {
        return false;
    }
    // Keep one service owner. A loaded KeepAlive LaunchAgent may be inside its
    // throttle interval after stale-runtime replacement; ask launchd to wake
    // it and wait instead of racing it with a Desktop-owned child process.
    let _ = Command::new("launchctl")
        .args(["kickstart", target.as_str()])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    true
}

#[cfg(target_os = "macos")]
fn platform_managed_service_declared(home: Option<&OsStr>, kind: ServiceKind) -> bool {
    let Some(home) = home else {
        return false;
    };
    let path = PathBuf::from(home)
        .join("Library/LaunchAgents")
        .join(format!("{}.plist", platform_managed_service_label(kind)));
    match std::fs::symlink_metadata(path) {
        Ok(_) => true,
        Err(error) => error.kind() != std::io::ErrorKind::NotFound,
    }
}

fn platform_managed_service_label(kind: ServiceKind) -> &'static str {
    match kind {
        ServiceKind::Chat => "com.loopx.chat",
    }
}

#[cfg(not(target_os = "macos"))]
fn request_platform_managed_start(_kind: ServiceKind) -> bool {
    false
}

impl Drop for ServiceSet {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
#[derive(Debug, Eq, PartialEq)]
struct ListenerProcess {
    pid: i32,
    command_line: String,
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
#[derive(Debug, Eq, PartialEq)]
enum LoopxProcessInvocation {
    DirectExecutable,
    PythonModule,
    ManagedReleaseLauncher,
}

/// Stable process fingerprint emitted by release launchers. The Desktop must
/// not couple stale-service recovery to the launcher's current Python module:
/// changing `loopx.cli` to `loopx.entrypoint` must not strand an older daemon.
#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
const MANAGED_RELEASE_LAUNCHER_MARKER: &str = "LOOPX_MANAGED_RELEASE_LAUNCHER_V1";
#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
const LEGACY_CLI_LAUNCHER_MARKER: &str = r#"runpy.run_module("loopx.cli", run_name="__main__")"#;
#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
const ENTRYPOINT_LAUNCHER_MODULE_MARKER: &str = r#""loopx.entrypoint""#;
#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
const DYNAMIC_MODULE_LAUNCH_MARKER: &str = r#"runpy.run_module(module, run_name="__main__")"#;
#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
const RELEASE_ARGV_ZERO_MARKER: &str =
    r#"sys.argv[0] = os.path.join(release_root, "scripts", "loopx")"#;

fn terminate_verified_listener(
    kind: ServiceKind,
    loopx_executable: &str,
    port: u16,
) -> Result<(), ServiceError> {
    #[cfg(target_os = "macos")]
    {
        let _ = kind;
        // Core owns the loaded manager's route, accepted-work fence and exact
        // listener PID. A desktop Python-template match cannot authorize
        // stopping a Chat worker, including one using a private bootstrap.
        let mut command = Command::new(loopx_executable);
        configure_runtime_environment(&mut command);
        command.args([
            "--format",
            "json",
            "update",
            "activate",
            "--service",
            "chat",
            "--port",
            &port.to_string(),
        ]);
        managed_chat_activation_result(timed_output_with_timeout(command, STARTUP_TIMEOUT))
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let processes = listener_processes(port)?;
        let pids = verified_loopx_listener_pids(kind, loopx_executable, port, &processes)?;
        for pid in pids {
            let current = inspect_process(pid, port)?;
            verified_loopx_listener_pids(kind, loopx_executable, port, &[current])?;
            let status = Command::new("kill")
                .arg(pid.to_string())
                .status()
                .map_err(|error| {
                    ServiceError(format!(
                        "could not stop stale LoopX {} listener on port {port}: {error}",
                        kind.label()
                    ))
                })?;
            if !status.success() {
                return Err(ServiceError(format!(
                    "could not stop stale LoopX {} listener on port {port}",
                    kind.label()
                )));
            }
        }
        Ok(())
    }
    #[cfg(windows)]
    {
        let _ = (kind, loopx_executable, port);
        Err(ServiceError(format!(
            "port {port} is serving stale LoopX {}; automatic replacement is unavailable on Windows",
            kind.label()
        )))
    }
}

#[cfg(any(target_os = "macos", test))]
fn managed_chat_activation_result(
    output: Option<std::process::Output>,
) -> Result<(), ServiceError> {
    let payload = output
        .as_ref()
        .and_then(|result| serde_json::from_slice::<serde_json::Value>(&result.stdout).ok());
    let Some(payload) = payload.filter(|value| {
        value["schema_version"] == "loopx_runtime_service_activation_v1"
            && value["service"] == "chat"
    }) else {
        // An older Core or lost result grants no fallback raw kill. The next
        // HTTP read observes whether the original manager actually recovered.
        return Err(ServiceError("chat_service_unverified".into()));
    };
    match (payload["ok"].as_bool(), payload["status"].as_str()) {
        (Some(true), Some("restart_requested" | "not_running"))
            if output
                .as_ref()
                .is_some_and(|result| result.status.success()) =>
        {
            Ok(())
        }
        (Some(false), Some("deferred")) => match payload["reason"].as_str() {
            Some("chat_work_pending") => Err(ServiceError("chat_work_pending".into())),
            _ => Err(ServiceError("chat_state_unverified".into())),
        },
        _ => Err(ServiceError("chat_service_unverified".into())),
    }
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn listener_processes(port: u16) -> Result<Vec<ListenerProcess>, ServiceError> {
    let selector = format!("-iTCP:{port}");
    let output = Command::new("lsof")
        .args(["-nP", "-t", "-a", selector.as_str(), "-sTCP:LISTEN"])
        .output()
        .map_err(|error| {
            ServiceError(format!(
                "could not inspect the listener on port {port}: {error}"
            ))
        })?;
    if !output.status.success() {
        return Err(ServiceError(format!(
            "could not identify the stale LoopX listener on port {port}"
        )));
    }

    let mut pids = Vec::new();
    for line in String::from_utf8_lossy(&output.stdout).lines() {
        let pid = line.trim().parse::<i32>().map_err(|_| {
            ServiceError(format!(
                "could not parse the listener process on port {port}"
            ))
        })?;
        if !pids.contains(&pid) {
            pids.push(pid);
        }
    }
    if pids.is_empty() {
        return Err(ServiceError(format!(
            "could not identify the stale LoopX listener on port {port}"
        )));
    }

    pids.into_iter()
        .map(|pid| inspect_process(pid, port))
        .collect()
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn inspect_process(pid: i32, port: u16) -> Result<ListenerProcess, ServiceError> {
    let output = Command::new("ps")
        .args(["-ww", "-p", &pid.to_string(), "-o", "args="])
        .output()
        .map_err(|error| {
            ServiceError(format!(
                "could not inspect the stale listener process on port {port}: {error}"
            ))
        })?;
    let command_line = String::from_utf8_lossy(&output.stdout).trim().to_string();
    if !output.status.success() || command_line.is_empty() {
        return Err(ServiceError(format!(
            "could not inspect the stale listener process on port {port}"
        )));
    }
    Ok(ListenerProcess { pid, command_line })
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn verified_loopx_listener_pids(
    kind: ServiceKind,
    loopx_executable: &str,
    port: u16,
    processes: &[ListenerProcess],
) -> Result<Vec<i32>, ServiceError> {
    if processes.is_empty()
        || processes.iter().any(|process| {
            !is_expected_loopx_listener_command(kind, loopx_executable, port, &process.command_line)
        })
    {
        return Err(ServiceError(format!(
            "refusing to stop the listener on port {port} because its process is not a confirmed LoopX {} command",
            kind.label()
        )));
    }
    Ok(processes.iter().map(|process| process.pid).collect())
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn is_expected_loopx_listener_command(
    kind: ServiceKind,
    loopx_executable: &str,
    port: u16,
    command_line: &str,
) -> bool {
    let arguments = command_line.split_ascii_whitespace().collect::<Vec<_>>();
    let is_loopx =
        classify_loopx_process_invocation(loopx_executable, command_line, &arguments).is_some();
    let expected_command = match kind {
        ServiceKind::Chat => "chat",
    };
    let has_command = arguments.contains(&expected_command);
    let expected_port = port.to_string();
    let has_port = arguments
        .windows(2)
        .any(|pair| pair[0] == "--port" && pair[1] == expected_port)
        || arguments
            .iter()
            .any(|argument| *argument == format!("--port={port}"));
    is_loopx && has_command && has_port
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn classify_loopx_process_invocation(
    loopx_executable: &str,
    command_line: &str,
    arguments: &[&str],
) -> Option<LoopxProcessInvocation> {
    let interpreter_is_python = arguments
        .first()
        .and_then(|argument| Path::new(argument).file_name())
        .and_then(OsStr::to_str)
        .is_some_and(|name| name.to_ascii_lowercase().starts_with("python"));
    let executable_is_direct = arguments
        .first()
        .is_some_and(|argument| paths_refer_to_same_file(argument, loopx_executable))
        || (interpreter_is_python
            && arguments
                .get(1)
                .is_some_and(|argument| paths_refer_to_same_file(argument, loopx_executable)));
    if executable_is_direct {
        return Some(LoopxProcessInvocation::DirectExecutable);
    }
    if interpreter_is_python
        && arguments
            .windows(2)
            .any(|pair| pair == ["-m", "loopx.cli"] || pair == ["-m", "loopx.entrypoint"])
    {
        return Some(LoopxProcessInvocation::PythonModule);
    }

    if interpreter_is_python
        && arguments.contains(&"-c")
        && is_managed_release_launcher(command_line)
    {
        return Some(LoopxProcessInvocation::ManagedReleaseLauncher);
    }
    None
}

#[cfg(any(all(not(windows), not(target_os = "macos")), test))]
fn is_managed_release_launcher(command_line: &str) -> bool {
    if !command_line.contains("LOOPX_RELEASE_ROOT") {
        return false;
    }

    // New release launchers carry an entrypoint-independent marker. Preserve
    // both historical templates so an App installed after this fix can still
    // replace daemons started before the marker existed.
    command_line.contains(MANAGED_RELEASE_LAUNCHER_MARKER)
        || command_line.contains(LEGACY_CLI_LAUNCHER_MARKER)
        || (command_line.contains(ENTRYPOINT_LAUNCHER_MODULE_MARKER)
            && command_line.contains(DYNAMIC_MODULE_LAUNCH_MARKER)
            && command_line.contains(RELEASE_ARGV_ZERO_MARKER))
}

fn paths_refer_to_same_file(candidate: &str, expected: &str) -> bool {
    candidate == expected
        || fs::canonicalize(candidate)
            .ok()
            .zip(fs::canonicalize(expected).ok())
            .is_some_and(|(candidate, expected)| candidate == expected)
}

pub(crate) fn loopx_executable() -> String {
    if let Ok(configured) = env::var("LOOPX_BIN") {
        if !configured.trim().is_empty() {
            return resolve_executable_path(&configured, env::var_os("PATH").as_deref())
                .unwrap_or_else(|| PathBuf::from(configured))
                .to_string_lossy()
                .into_owned();
        }
    }
    discovered_loopx_executables()
        .into_iter()
        .next()
        .unwrap_or_else(|| "loopx".to_string())
}

pub(crate) fn discovered_loopx_executables() -> Vec<String> {
    let mut candidates = vec![
        PathBuf::from("/usr/local/bin/loopx"),
        PathBuf::from("/opt/homebrew/bin/loopx"),
    ];
    if let Some(home) = env::var_os("HOME") {
        candidates.insert(0, PathBuf::from(home).join(".local/bin/loopx"));
    }
    if let Some(path) = resolve_executable_path("loopx", env::var_os("PATH").as_deref()) {
        candidates.push(path);
    }
    let mut discovered = Vec::new();
    for path in candidates.into_iter().filter(|path| path.is_file()) {
        let executable = fs::canonicalize(&path)
            .unwrap_or(path)
            .to_string_lossy()
            .into_owned();
        if !discovered.contains(&executable) {
            discovered.push(executable);
        }
    }
    discovered
}

// Finder/launchd do not load a user's interactive shell profile. Use the same
// bounded tool search for installation and owned services, without sourcing
// arbitrary shell startup files or changing the parent process environment.
pub(crate) fn configure_runtime_environment(command: &mut Command) {
    runtime_environment(env::var_os("HOME"), env::var_os("PATH")).apply(command);
}

// A desktop Chat service has its own account binding. An unrelated terminal's
// CODEX_HOME must not pair the selected GPT model with another provider. CLI
// launches retain their environment semantics; explicit Chat overrides win.
fn configure_codex_chat_home(
    command: &mut Command,
    home: Option<std::ffi::OsString>,
    chat_home: Option<std::ffi::OsString>,
) {
    if let Some(selected) = chat_home.filter(|value| !value.is_empty()) {
        command.env("LOOPX_CHAT_CODEX_HOME", selected);
    } else if let Some(home) = home.filter(|value| !value.is_empty()) {
        command.env("LOOPX_CHAT_CODEX_HOME", PathBuf::from(home).join(".codex"));
    }
}

// Alias files chain (`default` -> `lts/*` -> `lts/krypton` -> `v24.22.1`).
// Read a bounded chain instead of running nvm, so a missing, cyclic or
// malformed chain just falls through to installed-version discovery.
#[cfg(unix)]
const NVM_ALIAS_DEPTH_LIMIT: usize = 8;

// `v24.22.1`, `24.22.1` and the alias targets that name them are the only
// accepted forms; anything else is a non-version alias name to follow.
#[cfg(unix)]
fn nvm_version(name: &str) -> Option<(u64, u64, u64)> {
    let trimmed = name.trim_matches([' ', '\t', '\r', '\n']);
    let trimmed = trimmed.strip_prefix('v').unwrap_or(trimmed);
    let mut fields = trimmed.split('.');
    let major = parse_ascii_u64(fields.next()?)?;
    let minor = parse_ascii_u64(fields.next()?)?;
    let patch = parse_ascii_u64(fields.next()?)?;
    fields.next().is_none().then_some((major, minor, patch))
}

// Alias names are file names under `$NVM_DIR/alias`; keep the read inside that
// directory instead of letting a crafted alias escape it.
#[cfg(unix)]
fn is_bounded_nvm_alias(name: &str) -> bool {
    !name.is_empty()
        && !name.contains('\0')
        && Path::new(name)
            .components()
            .all(|component| matches!(component, std::path::Component::Normal(_)))
}

#[cfg(unix)]
fn resolve_nvm_alias(root: &Path, alias: &str, depth: usize) -> Option<String> {
    if depth >= NVM_ALIAS_DEPTH_LIMIT {
        return None;
    }
    let name = alias.trim();
    if !is_bounded_nvm_alias(name) {
        return None;
    }
    if let Some((major, minor, patch)) = nvm_version(name) {
        // nvm names its version directories with the `v` prefix, whatever
        // form the alias chain used to reach them.
        return Some(format!("v{major}.{minor}.{patch}"));
    }
    let target = fs::read_to_string(root.join("alias").join(name)).ok()?;
    resolve_nvm_alias(root, &target, depth + 1)
}

#[cfg(unix)]
fn installed_nvm_versions(root: &Path) -> Vec<String> {
    let Ok(entries) = fs::read_dir(root.join("versions/node")) else {
        return Vec::new();
    };
    let mut versions: Vec<_> = entries
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            nvm_version(&name).map(|version| (version, name))
        })
        .collect();
    versions.sort_by_key(|(version, _)| std::cmp::Reverse(*version));
    versions.into_iter().map(|(_, name)| name).collect()
}

// nvm activates a Node by prepending `$NVM_BIN` to the interactive shell
// PATH. Finder/launchd never load that activation, so a host whose only Node
// is nvm-managed looks Node-less to the private installer and the owned
// services. Resolve the same bounded locations the Lark CLI resolver uses,
// without executing nvm or sourcing any startup file.
//
// An activation inherited from the launching shell (`nvm use`, or a
// terminal-launched App) is explicit intent, but only while it still matches
// the Node that PATH selects. A shell can keep a stale `NVM_BIN` after putting
// another Node first, and preferring the stale directory there would replace a
// working Node with an unsupported one. A PATH that resolves no Node at all is
// not evidence either: the variable may be residue from a launchd plist or an
// earlier shell, and the standard Homebrew entries below may still hold a
// supported Node. Without that agreement the directory is only a fallback,
// ranked behind every discovered nvm location.
#[cfg(unix)]
fn explicit_nvm_directories(
    nvm_bin: Option<&std::ffi::OsStr>,
    inherited: Option<&std::ffi::OsStr>,
) -> Vec<PathBuf> {
    let Some(active) = nvm_bin.filter(|value| !value.is_empty()) else {
        return Vec::new();
    };
    let directory = PathBuf::from(active);
    if !nvm_bin_agrees_with_inherited_node(&directory, inherited) {
        return Vec::new();
    }
    let mut directories = Vec::new();
    push_tool_directory(&mut directories, directory);
    directories
}

// `NVM_BIN` agrees only when the inherited PATH resolves a Node and that Node
// is the same executable nvm activated. Both other shapes mean the variable is
// not the shell's current choice: PATH selected a different Node, or PATH has no
// Node at all and the value may simply be residue, which must not outrank a
// supported Homebrew Node the same launch would otherwise find.
#[cfg(unix)]
fn nvm_bin_agrees_with_inherited_node(nvm_bin: &Path, inherited: Option<&std::ffi::OsStr>) -> bool {
    match resolve_executable_path("node", inherited) {
        Some(inherited_node) => paths_refer_to_same_file(
            &inherited_node.to_string_lossy(),
            &nvm_bin.join("node").to_string_lossy(),
        ),
        None => false,
    }
}

// Desktop targets LoopX's unified Node 24 baseline matching Python's
// `MINIMUM_NODE_VERSION` (loopx/control_plane/runtime/node_probe.py).
// Packaged builds resolve the bundled `loopx-node` sidecar alongside the
// canonical app binary and pass it directly via `LOOPX_NODE_BIN`, leaving host
// `PATH` intact and falling back to host Node qualification only when
// unpackaged or when `loopx-node` is absent.
const MINIMUM_SUPPORTED_NODE: (u64, u64, u64) = (24, 21, 0);
const BUNDLED_NODE_ENV_VAR: &str = "LOOPX_NODE_BIN";
const BUNDLED_NODE_UNIX_FILENAME: &str = "loopx-node";
const BUNDLED_NODE_WINDOWS_FILENAME: &str = "loopx-node.exe";

fn bundled_node_filename(is_windows: bool) -> &'static str {
    if is_windows {
        BUNDLED_NODE_WINDOWS_FILENAME
    } else {
        BUNDLED_NODE_UNIX_FILENAME
    }
}

fn bundled_node_candidate_for_app(app_executable: &Path, is_windows: bool) -> Option<PathBuf> {
    let filename = bundled_node_filename(is_windows);
    let resolved =
        fs::canonicalize(app_executable).unwrap_or_else(|_| app_executable.to_path_buf());
    resolved.parent().map(|dir| dir.join(filename))
}

fn parse_ascii_u64(raw: &str) -> Option<u64> {
    if raw.is_empty() || raw.len() > 15 || !raw.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    raw.parse::<u64>().ok()
}

fn is_valid_semver_identifiers(raw: &str) -> bool {
    !raw.is_empty()
        && raw.split('.').all(|segment| {
            !segment.is_empty()
                && segment
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
        })
}

type NodeVersionNumbers = (u64, u64, u64);

fn parse_node_version_parts(raw: &str) -> Option<(NodeVersionNumbers, Option<&str>)> {
    let trimmed = raw.trim_matches([' ', '\t', '\r', '\n']);
    let without_v = trimmed.strip_prefix('v').unwrap_or(trimmed);
    let without_build = match without_v.split_once('+') {
        Some((before_build, build)) => {
            if !is_valid_semver_identifiers(build) {
                return None;
            }
            before_build
        }
        None => without_v,
    };
    let (core, prerelease) = match without_build.split_once('-') {
        Some((base, prerelease)) => {
            if !is_valid_semver_identifiers(prerelease) {
                return None;
            }
            (base, Some(prerelease))
        }
        None => (without_build, None),
    };
    let mut fields = core.split('.');
    let major = parse_ascii_u64(fields.next()?)?;
    let minor = parse_ascii_u64(fields.next()?)?;
    let patch = parse_ascii_u64(fields.next()?)?;
    if fields.next().is_some() {
        return None;
    }
    Some(((major, minor, patch), prerelease))
}

fn parse_node_version(raw: &str) -> Option<(NodeVersionNumbers, bool)> {
    parse_node_version_parts(raw).map(|(triple, prerelease)| (triple, prerelease.is_some()))
}

fn is_supported_node_version(triple: (u64, u64, u64), is_prerelease: bool) -> bool {
    triple > MINIMUM_SUPPORTED_NODE || (triple == MINIMUM_SUPPORTED_NODE && !is_prerelease)
}

#[cfg(unix)]
fn is_executable_file(candidate: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(candidate)
        .is_ok_and(|metadata| metadata.is_file() && (metadata.permissions().mode() & 0o111 != 0))
}

fn is_regular_executable_file(candidate: &Path) -> bool {
    let Ok(metadata) = fs::symlink_metadata(candidate) else {
        return false;
    };
    if !metadata.file_type().is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        metadata.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn node_executable_in_dir(directory: &Path) -> Option<PathBuf> {
    #[cfg(unix)]
    {
        let candidate = directory.join("node");
        is_executable_file(&candidate).then_some(candidate)
    }
    #[cfg(not(unix))]
    {
        for name in ["node.exe", "node.cmd", "node.bat", "node.com", "node"] {
            let candidate = directory.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        None
    }
}

fn configure_node_options(command: &mut Command, bundled: bool) {
    if bundled {
        // Host flags and preloaders belong to the host installation, not our sidecar.
        command.env_remove("NODE_OPTIONS");
    }
}

fn probe_node_executable_banner(executable: &Path, bundled: bool) -> Option<String> {
    let mut probe = Command::new(executable);
    probe.arg("--version");
    configure_node_options(&mut probe, bundled);
    let output = timed_output(probe)?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8(output.stdout).ok()
}

fn probe_node_executable_version(executable: &Path) -> Option<((u64, u64, u64), bool)> {
    let banner = probe_node_executable_banner(executable, false)?;
    parse_node_version(&banner)
}

fn probe_node_version_in_dir(directory: &Path) -> Option<((u64, u64, u64), bool)> {
    let candidate = node_executable_in_dir(directory)?;
    probe_node_executable_version(&candidate)
}

// Resolve the bundled `loopx-node` sidecar strictly alongside the canonical
// app binary (preventing symlink-parent hijacking) without spawning a child
// process; Core's `probe_node()` owns full version verification under its
// bounded startup budget.
fn resolve_bundled_node_executable(app_executable: &Path) -> Option<PathBuf> {
    let canonical_app = fs::canonicalize(app_executable).ok()?;
    let candidate = bundled_node_candidate_for_app(&canonical_app, cfg!(windows))?;
    if !is_regular_executable_file(&candidate) {
        return None;
    }
    fs::canonicalize(&candidate).ok()
}

fn cached_bundled_node_executable() -> Option<PathBuf> {
    static BUNDLED_NODE: OnceLock<Option<PathBuf>> = OnceLock::new();
    BUNDLED_NODE
        .get_or_init(|| {
            let current_exe = env::current_exe().ok()?;
            resolve_bundled_node_executable(&current_exe)
        })
        .clone()
}

// Scan candidate directories that actually contain a `node` executable. If the
// first resolved `node` already meets `MINIMUM_SUPPORTED_NODE`, keep the
// caller/system search order intact. Otherwise, probe all remaining candidates
// and prepend the highest qualifying `>= MINIMUM_SUPPORTED_NODE` directory
// (breaking ties by earliest search-path order) strictly ahead of the first
// older `node` directory so an older system/Homebrew binary (e.g. 20.x/22.x)
// never shadows an installed `node@24` or version-manager Node `>= 24.21.0`.
fn promote_qualified_node_directory(paths: &mut Vec<PathBuf>) {
    let Some(first_node_index) = paths
        .iter()
        .position(|directory| node_executable_in_dir(directory).is_some())
    else {
        return;
    };
    if probe_node_version_in_dir(&paths[first_node_index])
        .is_some_and(|(version, is_prerelease)| is_supported_node_version(version, is_prerelease))
    {
        return;
    }

    let mut best: Option<(usize, (u64, u64, u64), bool)> = None;
    for (index, directory) in paths.iter().enumerate().skip(first_node_index + 1) {
        let Some((version, is_prerelease)) = probe_node_version_in_dir(directory) else {
            continue;
        };
        if !is_supported_node_version(version, is_prerelease) {
            continue;
        }
        let is_stable = !is_prerelease;
        let is_better = match best {
            None => true,
            Some((_, best_version, best_stable)) => {
                (version, is_stable) > (best_version, best_stable)
            }
        };
        if is_better {
            best = Some((index, version, is_stable));
        }
    }

    if let Some((best_index, _, _)) = best {
        let promoted = paths.remove(best_index);
        paths.insert(first_node_index, promoted);
    }
}

#[cfg(unix)]
fn sorted_versioned_bin_dirs(versions_root: &Path, bin_subpath: &Path) -> Vec<PathBuf> {
    let Ok(entries) = fs::read_dir(versions_root) else {
        return Vec::new();
    };
    let mut versioned: Vec<((u64, u64, u64), PathBuf)> = entries
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            let version = nvm_version(&name)?;
            let bin_dir = entry.path().join(bin_subpath);
            bin_dir.is_dir().then_some((version, bin_dir))
        })
        .collect();
    versioned.sort_by_key(|(version, _)| std::cmp::Reverse(*version));
    versioned.into_iter().map(|(_, dir)| dir).collect()
}

#[cfg(unix)]
fn discovered_fnm_directories(root: &Path) -> Vec<PathBuf> {
    let mut directories = Vec::new();
    for dir in sorted_versioned_bin_dirs(&root.join("node-versions"), Path::new("installation/bin"))
    {
        push_tool_directory(&mut directories, dir);
    }
    push_tool_directory(&mut directories, root.join("aliases/default/bin"));
    directories
}

#[cfg(unix)]
fn discovered_volta_directories(root: &Path) -> Vec<PathBuf> {
    let mut directories = Vec::new();
    for dir in sorted_versioned_bin_dirs(&root.join("tools/image/node"), Path::new("bin")) {
        push_tool_directory(&mut directories, dir);
    }
    push_tool_directory(&mut directories, root.join("bin"));
    directories
}

#[cfg(unix)]
fn discovered_mise_directories(root: &Path) -> Vec<PathBuf> {
    let mut directories = Vec::new();
    for dir in sorted_versioned_bin_dirs(&root.join("installs/node"), Path::new("bin")) {
        push_tool_directory(&mut directories, dir);
    }
    push_tool_directory(&mut directories, root.join("shims"));
    directories
}

#[cfg(unix)]
fn discovered_asdf_directories(root: &Path) -> Vec<PathBuf> {
    let mut directories = Vec::new();
    for dir in sorted_versioned_bin_dirs(&root.join("installs/nodejs"), Path::new("bin")) {
        push_tool_directory(&mut directories, dir);
    }
    push_tool_directory(&mut directories, root.join("shims"));
    directories
}

#[cfg(unix)]
fn discovered_version_manager_directories(home: Option<&Path>) -> Vec<PathBuf> {
    let Some(home) = home else {
        return Vec::new();
    };
    let mut directories = Vec::new();
    for fnm_root in [
        home.join("Library/Application Support/fnm"),
        home.join(".local/share/fnm"),
        home.join(".fnm"),
    ] {
        extend_unique(&mut directories, discovered_fnm_directories(&fnm_root));
    }
    extend_unique(
        &mut directories,
        discovered_volta_directories(&home.join(".volta")),
    );
    extend_unique(
        &mut directories,
        discovered_mise_directories(&home.join(".local/share/mise")),
    );
    extend_unique(
        &mut directories,
        discovered_asdf_directories(&home.join(".asdf")),
    );
    directories
}

#[cfg(unix)]
fn env_version_manager_directories() -> Vec<PathBuf> {
    let mut directories = Vec::new();
    if let Some(fnm_dir) = env::var_os("FNM_DIR").filter(|value| !value.is_empty()) {
        extend_unique(
            &mut directories,
            discovered_fnm_directories(&PathBuf::from(fnm_dir)),
        );
    }
    if let Some(xdg) = env::var_os("XDG_DATA_HOME").filter(|value| !value.is_empty()) {
        let xdg_root = PathBuf::from(xdg);
        extend_unique(
            &mut directories,
            discovered_fnm_directories(&xdg_root.join("fnm")),
        );
        extend_unique(
            &mut directories,
            discovered_mise_directories(&xdg_root.join("mise")),
        );
    }
    if let Some(volta_home) = env::var_os("VOLTA_HOME").filter(|value| !value.is_empty()) {
        extend_unique(
            &mut directories,
            discovered_volta_directories(&PathBuf::from(volta_home)),
        );
    }
    if let Some(mise_dir) = env::var_os("MISE_DATA_DIR").filter(|value| !value.is_empty()) {
        extend_unique(
            &mut directories,
            discovered_mise_directories(&PathBuf::from(mise_dir)),
        );
    }
    if let Some(asdf_dir) = env::var_os("ASDF_DATA_DIR").filter(|value| !value.is_empty()) {
        extend_unique(
            &mut directories,
            discovered_asdf_directories(&PathBuf::from(asdf_dir)),
        );
    }
    directories
}

// `.../versions/node/<version>/bin` -> `<version>` as a comparable tuple.
#[cfg(unix)]
fn nvm_directory_version(directory: &Path) -> Option<(u64, u64, u64)> {
    let version_dir = directory.parent()?.file_name()?;
    nvm_version(&version_dir.to_string_lossy())
}

// nvm candidates for a host whose only Node is nvm-managed. Ordered so a
// qualified Node is never hidden behind an old recorded `default`: the default
// alias leads only while it meets the supported floor, otherwise the newest
// installed version that does is promoted ahead of it (and ahead of any newer
// aliases that still would not qualify). Everything stays behind the known
// runtimes and the inherited PATH, so an inferred candidate never displaces a
// qualified Node the host already provides. A demoted `NVM_BIN` ranks last: it
// is an explicit location the host no longer selects, so a discovered version
// must win before it.
#[cfg(unix)]
fn discovered_nvm_directories(nvm_root: &Path, demoted_nvm_bin: Option<&Path>) -> Vec<PathBuf> {
    // Installed versions newest-first; the recorded default is normally one of
    // these, so it keeps its version position rather than being forced ahead.
    let mut directories = Vec::new();
    for version in installed_nvm_versions(nvm_root) {
        push_tool_directory(
            &mut directories,
            nvm_root.join("versions/node").join(version).join("bin"),
        );
    }
    let default_dir = resolve_nvm_alias(nvm_root, "default", 0)
        .map(|version| nvm_root.join("versions/node").join(version).join("bin"));
    if let Some(directory) = &default_dir {
        push_tool_directory(&mut directories, directory.clone());
    }
    // Prefer the recorded default while it meets the floor; otherwise lead with
    // the newest version that does, so an old default never hides a supported
    // one from Core's qualification.
    let qualifies = |directory: &Path| {
        nvm_directory_version(directory).is_some_and(|version| version >= MINIMUM_SUPPORTED_NODE)
    };
    let lead = default_dir
        .as_ref()
        .filter(|directory| qualifies(directory))
        .or_else(|| directories.iter().find(|directory| qualifies(directory)))
        .cloned();
    if let Some(lead) = lead {
        if let Some(index) = directories.iter().position(|directory| directory == &lead) {
            let lead = directories.remove(index);
            directories.insert(0, lead);
        }
    }
    if let Some(demoted) = demoted_nvm_bin {
        push_tool_directory(&mut directories, demoted.to_path_buf());
    }
    directories
}

#[cfg(unix)]
fn push_tool_directory(directories: &mut Vec<PathBuf>, candidate: PathBuf) {
    if candidate.is_dir() && !directories.contains(&candidate) {
        directories.push(candidate);
    }
}

// One tool search, one copy of each directory: a candidate discovered twice
// (an activated version that is also the recorded default, or an inherited
// entry this App also adds) must not appear twice in the search path.
fn extend_unique(paths: &mut Vec<PathBuf>, candidates: impl IntoIterator<Item = PathBuf>) {
    for candidate in candidates {
        if !paths.contains(&candidate) {
            paths.push(candidate);
        }
    }
}

#[cfg(unix)]
fn nvm_root(home: Option<&std::ffi::OsStr>) -> Option<PathBuf> {
    if let Some(configured) = env::var_os("NVM_DIR").filter(|value| !value.is_empty()) {
        return Some(PathBuf::from(configured));
    }
    home.map(|home| PathBuf::from(home).join(".nvm"))
}

struct RuntimeEnvironment {
    path: std::ffi::OsString,
    bundled_node: Option<PathBuf>,
}

impl RuntimeEnvironment {
    fn apply(&self, command: &mut Command) {
        command.env("PATH", &self.path);
        if let Some(bundled_node) = &self.bundled_node {
            command.env(BUNDLED_NODE_ENV_VAR, bundled_node);
            configure_node_options(command, true);
        } else {
            // Keep child selection consistent with Desktop's qualified host PATH.
            command.env_remove(BUNDLED_NODE_ENV_VAR);
        }
    }
}

fn runtime_environment(
    home: Option<std::ffi::OsString>,
    inherited: Option<std::ffi::OsString>,
) -> RuntimeEnvironment {
    let bundled_node = cached_bundled_node_executable();
    #[cfg(unix)]
    let nvm_root = nvm_root(home.as_deref());
    runtime_environment_with_bundled(
        home,
        inherited,
        bundled_node,
        #[cfg(unix)]
        nvm_root.as_deref(),
        #[cfg(unix)]
        env::var_os("NVM_BIN")
            .filter(|value| !value.is_empty())
            .as_deref(),
        #[cfg(unix)]
        &env_version_manager_directories(),
    )
}

// The nvm inputs are parameters so a test can pin them without mutating the
// process environment that parallel tests read.
#[cfg(all(test, unix))]
fn runtime_search_path_from(
    home: Option<std::ffi::OsString>,
    inherited: Option<std::ffi::OsString>,
    nvm_root: Option<&Path>,
    nvm_bin: Option<&std::ffi::OsStr>,
) -> std::ffi::OsString {
    runtime_environment_with_bundled(home, inherited, None, nvm_root, nvm_bin, &[]).path
}

#[cfg(all(test, unix))]
fn runtime_environment_for_bundled_app(
    app_executable: &Path,
    home: Option<std::ffi::OsString>,
    inherited: Option<std::ffi::OsString>,
    nvm_root: Option<&Path>,
    nvm_bin: Option<&std::ffi::OsStr>,
) -> RuntimeEnvironment {
    let bundled_node = resolve_bundled_node_executable(app_executable);
    runtime_environment_with_bundled(home, inherited, bundled_node, nvm_root, nvm_bin, &[])
}

fn runtime_environment_with_bundled(
    home: Option<std::ffi::OsString>,
    inherited: Option<std::ffi::OsString>,
    bundled_node: Option<PathBuf>,
    #[cfg(unix)] nvm_root: Option<&Path>,
    #[cfg(unix)] nvm_bin: Option<&std::ffi::OsStr>,
    #[cfg(unix)] extra_manager_dirs: &[PathBuf],
) -> RuntimeEnvironment {
    let mut paths = Vec::new();
    let has_bundled_node = bundled_node.is_some();
    if let Some(ref home) = home {
        extend_unique(&mut paths, [PathBuf::from(home).join(".local/bin")]);
    }
    // An activation the launching shell exported keeps the precedence the
    // inherited PATH already gave it, but only while it still agrees with the
    // Node that PATH selects.
    #[cfg(unix)]
    let explicit_nvm_bin = nvm_bin.filter(|_| !has_bundled_node).and_then(|nvm_bin| {
        explicit_nvm_directories(Some(nvm_bin), inherited.as_deref())
            .into_iter()
            .next()
    });
    #[cfg(unix)]
    if let Some(nvm_bin) = explicit_nvm_bin.as_deref() {
        extend_unique(&mut paths, [nvm_bin.to_path_buf()]);
    }
    if cfg!(target_os = "macos") {
        extend_unique(
            &mut paths,
            [
                PathBuf::from("/opt/homebrew/bin"),
                PathBuf::from("/usr/local/bin"),
                // Homebrew's supported LTS Node formulae are keg-only. Finder
                // does not inherit the shell PATH that activates those runtimes.
                // Use the same bounded search for the private installer and the
                // services it starts; Core still qualifies the actual version.
                PathBuf::from("/opt/homebrew/opt/node@24/bin"),
                PathBuf::from("/usr/local/opt/node@24/bin"),
            ],
        );
    }
    // A `NVM_BIN` the host no longer selects is demoted to the last resort,
    // behind the discovered versions so a newer install still wins over it.
    #[cfg(unix)]
    let demoted_nvm_bin = nvm_bin
        .filter(|nvm_bin| explicit_nvm_bin.as_deref() != Some(Path::new(nvm_bin)))
        .map(PathBuf::from);
    #[cfg(unix)]
    let discovered = match nvm_root {
        Some(nvm_root) => discovered_nvm_directories(nvm_root, demoted_nvm_bin.as_deref()),
        // Without an nvm root to enumerate, the demoted directory is still the
        // last-resort candidate rather than being dropped from the search.
        None => demoted_nvm_bin.iter().cloned().collect(),
    };
    extend_unique(
        &mut paths,
        inherited
            .as_deref()
            .map(env::split_paths)
            .into_iter()
            .flatten(),
    );
    // Inferred version-manager locations extend the search without displacing
    // an already-qualifying host Node, while still allowing version promotion
    // below when the first host Node is older than MINIMUM_SUPPORTED_NODE.
    #[cfg(unix)]
    {
        extend_unique(&mut paths, discovered);
        extend_unique(&mut paths, extra_manager_dirs.iter().cloned());
        let home_path = home.as_deref().map(Path::new);
        extend_unique(
            &mut paths,
            discovered_version_manager_directories(home_path),
        );
    }
    // Version managers also own user-installed CLIs. Keep their directories on
    // PATH in packaged runs; when a bundled sidecar is passed via LOOPX_NODE_BIN,
    // skip host Node promotion so we never hijack PATH or probe host Node binaries.
    if !has_bundled_node {
        promote_qualified_node_directory(&mut paths);
    }
    let path = env::join_paths(paths).unwrap_or_else(|_| inherited.unwrap_or_default());
    RuntimeEnvironment { path, bundled_node }
}

/// Resolve `python3` inside the same bounded tool search the installer and
/// owned services use, and ask it for its version. Returns
/// (found, version): `found` is filesystem-level resolution only, so a
/// Command Line Tools stub that never finishes still reports found with no
/// version — exactly the state `install-local.sh` rejects. The version probe
/// is bounded so the status polling path cannot hang on it.
pub(crate) fn python3_environment() -> (bool, Option<String>) {
    let search_path = runtime_environment(env::var_os("HOME"), env::var_os("PATH")).path;
    let resolved = resolve_executable_path("python3", Some(search_path.as_os_str()));
    let found = resolved.is_some();
    let version = resolved.and_then(|python| {
        let mut probe = Command::new(python);
        probe.arg("--version");
        timed_output(probe)
            .filter(|output| output.status.success())
            .and_then(|output| parse_python_version(&output))
    });
    (found, version)
}

pub(crate) fn node_environment() -> (bool, Option<String>) {
    let environment = runtime_environment(env::var_os("HOME"), env::var_os("PATH"));
    node_environment_for(&environment)
}

fn node_environment_for(environment: &RuntimeEnvironment) -> (bool, Option<String>) {
    if let Some(bundled_node) = &environment.bundled_node {
        return probe_node_environment_executable(bundled_node, true);
    }
    node_environment_in_path(Some(&environment.path))
}

fn probe_node_environment_executable(executable: &Path, bundled: bool) -> (bool, Option<String>) {
    let version = probe_node_executable_banner(executable, bundled).and_then(|banner| {
        let ((major, minor, patch), prerelease) = parse_node_version_parts(&banner)?;
        Some(match prerelease {
            Some(tag) => format!("{major}.{minor}.{patch}-{tag}"),
            None => format!("{major}.{minor}.{patch}"),
        })
    });
    (true, version)
}

fn node_environment_in_path(search_path: Option<&OsStr>) -> (bool, Option<String>) {
    let Some(executable) = search_path.and_then(|path| {
        env::split_paths(path).find_map(|directory| node_executable_in_dir(&directory))
    }) else {
        return (false, None);
    };
    probe_node_environment_executable(&executable, false)
}

const VERSION_PROBE_TIMEOUT: Duration = Duration::from_secs(1);
// Installation qualification boots Core, checks the TypeScript runtime and
// hashes the installed package. It is not a version-banner query: a valid cold
// wheel can exceed one second. Keep that work bounded without weakening Core's
// qualification or extending the lightweight environment probes.
const INSTALLATION_PROBE_TIMEOUT: Duration = Duration::from_secs(10);

pub(crate) fn timed_output(command: Command) -> Option<std::process::Output> {
    timed_output_with_timeout(command, VERSION_PROBE_TIMEOUT)
}

pub(crate) fn timed_output_with_timeout(
    mut command: Command,
    timeout: Duration,
) -> Option<std::process::Output> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command.group_spawn().ok()?;
    let mut stdout_pipe = child.inner().stdout.take();
    let mut stderr_pipe = child.inner().stderr.take();

    let stdout_reader = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(ref mut stream) = stdout_pipe {
            let _ = stream.read_to_end(&mut buf);
        }
        buf
    });

    let stderr_reader = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(ref mut stream) = stderr_pipe {
            let _ = stream.read_to_end(&mut buf);
        }
        buf
    });

    let started = Instant::now();
    let poll_interval = Duration::from_millis(20);

    let mut child_status: Option<std::process::ExitStatus> = None;

    loop {
        if child_status.is_none() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    child_status = Some(status);
                }
                Ok(None) => {}
                Err(_) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = stdout_reader.join();
                    let _ = stderr_reader.join();
                    return None;
                }
            }
        }

        if let Some(status) = child_status {
            if stdout_reader.is_finished() && stderr_reader.is_finished() {
                let stdout = stdout_reader.join().unwrap_or_default();
                let stderr = stderr_reader.join().unwrap_or_default();
                return Some(std::process::Output {
                    status,
                    stdout,
                    stderr,
                });
            }
        }

        if started.elapsed() >= timeout {
            let _ = child.kill();
            let _ = child.wait();
            let _ = stdout_reader.join();
            let _ = stderr_reader.join();
            return None;
        }

        let remaining = timeout.saturating_sub(started.elapsed());
        thread::sleep(poll_interval.min(remaining));
    }
}

// `python3 --version` prints `Python 3.11.9`; accept the version on either
// stream (some wrappers print to stderr) and keep only a strict
// major.minor.patch prefix so odd output never enters diagnostics.
fn parse_python_version(output: &std::process::Output) -> Option<String> {
    let text = format!(
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    parse_python_banner(&text)
}

fn parse_python_banner(text: &str) -> Option<String> {
    let version = text.trim().strip_prefix("Python ")?;
    let mut digits_or_dots = String::new();
    for character in version.chars() {
        if character.is_ascii_digit() || character == '.' {
            digits_or_dots.push(character);
        } else {
            break;
        }
    }
    let parts: Vec<&str> = digits_or_dots.split('.').collect();
    if parts.len() != 3 || parts.iter().any(|part| part.is_empty()) {
        return None;
    }
    Some(digits_or_dots)
}

fn resolve_executable_path(executable: &str, search_path: Option<&OsStr>) -> Option<PathBuf> {
    let requested = PathBuf::from(executable);
    if requested.components().count() > 1 {
        return requested.is_file().then_some(requested);
    }
    let search_path = search_path?;
    for directory in env::split_paths(search_path) {
        let candidate = directory.join(&requested);
        if candidate.is_file() {
            return Some(candidate);
        }
        #[cfg(windows)]
        if requested.extension().is_none() {
            for extension in ["COM", "EXE", "BAT", "CMD"] {
                let candidate = directory.join(format!("{executable}.{extension}"));
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    None
}

pub(crate) fn runtime_identity_for_executable(executable: &str) -> Option<serde_json::Value> {
    runtime_identity_for_executable_with_path(executable, env::var_os("PATH").as_deref())
}

fn runtime_identity_for_executable_with_path(
    executable: &str,
    search_path: Option<&OsStr>,
) -> Option<serde_json::Value> {
    let resolved = resolve_executable_path(executable, search_path)?;
    let canonical = fs::canonicalize(resolved).ok()?;
    // Core owns package qualification and hashing. Do not recreate RECORD,
    // editable-install or byte-fingerprint rules inside the native shell.
    // A surviving release manifest cannot prove its executable still works.
    let mut command = Command::new(canonical);
    configure_runtime_environment(&mut command);
    command.args(["--format", "json", "doctor", "--installation-only"]);
    let output = timed_output_with_timeout(command, INSTALLATION_PROBE_TIMEOUT)?;
    if !output.status.success() {
        return None;
    }
    let payload = serde_json::from_slice(&output.stdout).ok()?;
    identity_from_installation_doctor(&payload)
}

fn identity_from_installation_doctor(payload: &serde_json::Value) -> Option<serde_json::Value> {
    if payload["ok"] != true || payload["scope"] != "installation_only" {
        return None;
    }
    let identity = payload.get("service_runtime_identity")?;
    let release = identity["release_id"]
        .as_str()
        .is_some_and(|value| !value.is_empty());
    if identity["schema_version"] != "loopx_runtime_identity_v1"
        || !identity["package_version"].is_string()
        || !(release || is_owned_package_identity(identity))
    {
        return None;
    }
    // This shape is shared with the HTTP startup fence, not source attestation.
    let mut observed = serde_json::json!({
        "schema_version": identity["schema_version"],
        "package_version": identity["package_version"],
        "release_id": identity["release_id"],
        "source_revision": identity["source_revision"],
    });
    if !release {
        observed["package_fingerprint"] = identity["package_fingerprint"].clone();
    }
    Some(observed)
}

pub(crate) fn is_owned_package_identity(identity: &serde_json::Value) -> bool {
    identity["release_id"].is_null()
        && identity["package_fingerprint"]
            .as_str()
            .and_then(|value| value.strip_prefix("sha256:"))
            .is_some_and(|digest| {
                digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit())
            })
}

fn canonicalize_best_effort(path: &Path) -> PathBuf {
    if let Ok(resolved) = fs::canonicalize(path) {
        return resolved;
    }
    let mut suffix: Vec<std::ffi::OsString> = Vec::new();
    let mut cursor = path;
    while let Some(name) = cursor.file_name() {
        suffix.push(name.to_os_string());
        let Some(parent) = cursor.parent() else {
            break;
        };
        if let Ok(resolved_parent) = fs::canonicalize(parent) {
            let mut joined = resolved_parent;
            for part in suffix.into_iter().rev() {
                joined.push(part);
            }
            return joined;
        }
        cursor = parent;
    }
    path.to_path_buf()
}

fn shell_quote_hint(value: &str) -> String {
    if !value.is_empty()
        && value.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || matches!(byte, b'/' | b'.' | b'_' | b'-' | b':')
        })
    {
        return value.to_string();
    }
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn scan_roots_mismatch_notice(
    port: u16,
    expected: Option<&Path>,
    observed: Option<&str>,
) -> String {
    let expected_display = expected
        .map(|path| path.display().to_string())
        .unwrap_or_default();
    let expected_shell_arg = shell_quote_hint(&expected_display);
    let bound_detail = match observed {
        Some(current) => format!("currently bound to `{current}`"),
        None => "currently running without `--scan-roots-file`".to_string(),
    };
    format!(
        "LoopX Chat on port {port} ({bound_detail}) was reused so existing sessions and configured projects remain available, but newly added Workbench directories from `{expected_display}` will not be discovered until Chat is restarted with `--scan-roots-file {expected_shell_arg}` (for the standard macOS LaunchAgent, preserve the existing registry and store via `LOOPX_CHAT_SCAN_ROOTS_FILE={expected_shell_arg} scripts/macos-dashboard-launchagent.sh restart`)"
    )
}

fn scan_roots_mismatch_error(
    port: u16,
    expected: Option<&Path>,
    observed: Option<&str>,
) -> ServiceError {
    let expected_display = expected
        .map(|path| path.display().to_string())
        .unwrap_or_default();
    let bound_detail = match observed {
        Some(current) => format!("currently bound to `{current}`"),
        None => "currently running without `--scan-roots-file`".to_string(),
    };
    ServiceError(format!(
        "LoopX Chat on port {port} is already running ({bound_detail}) and will not discover Workbench directories from `{expected_display}`; restart that Chat service with `--scan-roots-file {expected_display}` or stop it so Desktop can start Chat with Workbench directory discovery"
    ))
}

fn probe(kind: ServiceKind, expected_runtime_identity: Option<&serde_json::Value>) -> Probe {
    probe_on_port_with_scan_roots(kind, kind.port(), expected_runtime_identity, None)
}

fn probe_on_port(
    kind: ServiceKind,
    port: u16,
    expected_runtime_identity: Option<&serde_json::Value>,
) -> Probe {
    probe_on_port_with_scan_roots(kind, port, expected_runtime_identity, None)
}

fn probe_on_port_with_scan_roots(
    kind: ServiceKind,
    port: u16,
    expected_runtime_identity: Option<&serde_json::Value>,
    expected_scan_roots_file: Option<&Path>,
) -> Probe {
    // This budget covers the whole observation, including any legacy request.
    let deadline = Instant::now() + PROBE_TIMEOUT;
    let mut response = match read_probe_response(port, kind.probe_path(), deadline) {
        Ok(response) => response,
        Err(probe) => return probe,
    };
    if kind == ServiceKind::Chat
        && response
            .lines()
            .next()
            .and_then(|line| line.split_ascii_whitespace().nth(1))
            == Some("404")
    {
        // A legacy Core has no lightweight endpoint. Keep its original
        // fingerprint/identity checks; new services never enumerate metadata.
        response = match read_probe_response(port, "/api/chat/capabilities", deadline) {
            Ok(response) => response,
            Err(probe) => return probe,
        };
    }
    classify_response_with_scan_roots(
        kind,
        &response,
        expected_runtime_identity,
        expected_scan_roots_file,
    )
}

fn probe_time_left(deadline: Instant) -> Result<Duration, Probe> {
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return Err(Probe::Unresponsive);
    }
    Ok(remaining)
}

fn read_probe_response(port: u16, path: &str, deadline: Instant) -> Result<String, Probe> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, probe_time_left(deadline)?)
        .map_err(|_| Probe::Unavailable)?;
    let request = format!(
        "GET {} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
        path, port
    );
    let mut unsent = request.as_bytes();
    while !unsent.is_empty() {
        stream
            .set_write_timeout(Some(probe_time_left(deadline)?))
            .map_err(|_| Probe::Unresponsive)?;
        match stream.write(unsent) {
            Ok(0) => return Err(Probe::Unresponsive),
            Ok(written) => unsent = &unsent[written..],
            Err(error) if error.kind() == ErrorKind::Interrupted => continue,
            Err(_) => return Err(Probe::Unresponsive),
        }
    }
    let mut reader = stream.take(MAX_PROBE_RESPONSE_BYTES + 1);
    let mut response = Vec::new();
    let mut buffer = [0; 8192];
    loop {
        reader
            .get_ref()
            .set_read_timeout(Some(probe_time_left(deadline)?))
            .map_err(|_| Probe::Unresponsive)?;
        match reader.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => response.extend_from_slice(&buffer[..read]),
            Err(error) if error.kind() == ErrorKind::Interrupted => continue,
            Err(_) => return Err(Probe::Unresponsive),
        }
        if response.len() as u64 > MAX_PROBE_RESPONSE_BYTES {
            return Err(Probe::Foreign);
        }
    }
    probe_time_left(deadline)?;
    String::from_utf8(response).map_err(|_| Probe::Unresponsive)
}

#[cfg(test)]
fn classify_response(
    kind: ServiceKind,
    response: &str,
    expected_runtime_identity: Option<&serde_json::Value>,
) -> Probe {
    classify_response_with_scan_roots(kind, response, expected_runtime_identity, None)
}

fn classify_response_with_scan_roots(
    kind: ServiceKind,
    response: &str,
    expected_runtime_identity: Option<&serde_json::Value>,
    expected_scan_roots_file: Option<&Path>,
) -> Probe {
    let Some((headers, body)) = response.split_once("\r\n\r\n") else {
        return Probe::Foreign;
    };
    let Some(status_line) = headers.lines().next() else {
        return Probe::Foreign;
    };
    let mut status_parts = status_line.split_ascii_whitespace();
    let version = status_parts.next();
    let status = status_parts.next();
    if !matches!(version, Some("HTTP/1.0" | "HTTP/1.1")) || status != Some("200") {
        return Probe::Foreign;
    }

    let Ok(payload) = serde_json::from_str::<serde_json::Value>(body) else {
        return Probe::Foreign;
    };
    if kind == ServiceKind::Chat && payload["schema_version"] == "loopx_chat_readiness_v1" {
        if payload["ok"] != true || payload["state"] != "ready" {
            return Probe::Foreign;
        }
        if expected_runtime_identity
            .is_some_and(|expected| payload.get("runtime_identity") != Some(expected))
        {
            return Probe::Stale;
        }
        if let Some(expected_roots) = expected_scan_roots_file {
            let observed = payload
                .get("scan_roots_file")
                .and_then(serde_json::Value::as_str);
            let matches = observed.is_some_and(|current| {
                canonicalize_best_effort(Path::new(current))
                    == canonicalize_best_effort(expected_roots)
            });
            if !matches {
                return Probe::ScanRootsMismatch(observed.map(str::to_string));
            }
        }
        return Probe::Matching;
    }
    let (field, expected) = kind.expected_fingerprint();
    if payload
        .as_object()
        .and_then(|object| object.get(field))
        .and_then(serde_json::Value::as_str)
        == Some(expected)
    {
        if let Some(expected) = expected_runtime_identity {
            if payload.get("runtime_identity") != Some(expected) {
                return Probe::Stale;
            }
        }
        if kind == ServiceKind::Chat {
            if let Some(expected_roots) = expected_scan_roots_file {
                let observed = payload
                    .get("scan_roots_file")
                    .and_then(serde_json::Value::as_str);
                let matches = observed.is_some_and(|current| {
                    canonicalize_best_effort(Path::new(current))
                        == canonicalize_best_effort(expected_roots)
                });
                if !matches {
                    return Probe::ScanRootsMismatch(observed.map(str::to_string));
                }
            }
        }
        return Probe::Matching;
    }
    Probe::Foreign
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_chat_account_default_and_explicit_override_are_independent_of_caller_home() {
        let user_home = PathBuf::from("synthetic-user-home");
        for chat_home in [None, Some(std::ffi::OsString::new())] {
            let mut command = Command::new("synthetic-loopx");
            command.env("CODEX_HOME", "different-provider-home");
            configure_codex_chat_home(&mut command, Some(user_home.clone().into()), chat_home);
            assert!(command
                .get_envs()
                .any(|(key, value)| key == "LOOPX_CHAT_CODEX_HOME"
                    && value == Some(user_home.join(".codex").as_os_str())));
            assert!(command.get_envs().any(|(key, value)| key == "CODEX_HOME"
                && value == Some(std::ffi::OsStr::new("different-provider-home"))));
        }
        let mut command = Command::new("synthetic-loopx");
        configure_codex_chat_home(
            &mut command,
            Some(user_home.into()),
            Some("selected-chat-home".into()),
        );
        assert!(command
            .get_envs()
            .any(|(key, value)| key == "LOOPX_CHAT_CODEX_HOME"
                && value == Some(std::ffi::OsStr::new("selected-chat-home"))));
        let mut command = Command::new("synthetic-loopx");
        configure_codex_chat_home(&mut command, None, None);
        assert_eq!(command.get_envs().count(), 0);
    }
    #[test]
    fn package_identity_requires_core_installation_qualification() {
        let identity = serde_json::json!({"schema_version":"loopx_runtime_identity_v1",
            "package_version":"1.2.4", "release_id":null, "source_revision":null,
            "package_fingerprint":format!("sha256:{}", "a".repeat(64)), "path":"PRIVATE"});
        let qualified = serde_json::json!({"ok":true,"scope":"installation_only","service_runtime_identity":identity});
        let observed = identity_from_installation_doctor(&qualified).unwrap();
        assert!(is_owned_package_identity(&observed));
        assert!(observed.get("path").is_none());
        let mut rejected = qualified.clone();
        rejected["ok"] = serde_json::json!(false);
        assert!(identity_from_installation_doctor(&rejected).is_none());
        rejected = qualified.clone();
        rejected["scope"] = serde_json::json!("global");
        assert!(identity_from_installation_doctor(&rejected).is_none());
        for value in [
            serde_json::Value::Null,
            serde_json::json!("sha256:not-a-digest"),
        ] {
            rejected = qualified.clone();
            rejected["service_runtime_identity"]["package_fingerprint"] = value;
            assert!(identity_from_installation_doctor(&rejected).is_none());
        }
    }

    #[test]
    fn same_version_package_replacement_cannot_reuse_old_http_services() {
        let installed = serde_json::json!({"schema_version":"loopx_runtime_identity_v1",
            "package_version":"1.2.4", "release_id":null, "source_revision":null,
            "package_fingerprint":format!("sha256:{}", "a".repeat(64))});
        let mut running = installed.clone();
        running["package_fingerprint"] = serde_json::json!(format!("sha256:{}", "b".repeat(64)));
        let response = format!(
            "HTTP/1.1 200 OK\r\n\r\n{}",
            serde_json::json!({
            "schema_version":"loopx_chat_capabilities_v1", "runtime_identity":running})
        );
        assert_eq!(
            classify_response(ServiceKind::Chat, &response, Some(&installed)),
            Probe::Stale
        );
    }

    #[test]
    fn private_endpoint_never_adopts_or_stops_an_existing_listener() {
        let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut owned = None;
        let runtime = SelectedRuntime {
            executable: "not-used-for-an-occupied-endpoint".into(),
            identity: None,
        };
        let error =
            connect_owned_service(ServiceKind::Chat, port, &runtime, None, &mut owned).unwrap_err();
        assert!(error.to_string().contains("already occupied"));
        assert!(owned.is_none());
        assert!(TcpStream::connect(("127.0.0.1", port)).is_ok());
    }

    #[test]
    fn private_commands_use_the_window_endpoint_and_keep_loopback_scope() {
        for kind in SERVICE_KINDS {
            let args = kind.command_args_on_port(49123);
            assert!(args.windows(2).any(|pair| pair == ["--port", "49123"]));
            assert!(args.windows(2).any(|pair| pair == ["--host", "127.0.0.1"]));
            assert!(args.iter().any(|arg| arg == "--global-registry"));
        }
    }

    #[test]
    fn service_commands_stay_loopback_and_global() {
        let chat = ServiceKind::Chat.command_args();

        assert!(chat.windows(2).any(|pair| pair == ["--host", "127.0.0.1"]));
        assert!(chat.iter().any(|argument| argument == "--global-registry"));
        assert!(chat.iter().any(|argument| argument == "--no-open"));
    }

    #[test]
    fn workbench_chat_launch_passes_scan_roots_file_from_effective_workbench_data_dir() {
        let dir = tempfile::tempdir().unwrap();
        let effective_data = dir.path().join("packages/daemon/archive-data");
        let state_dir = dir.path().join("state");

        // Explicit data_dir reported by Workbench wins over state_dir/data.
        let launch = parse_workbench_launch(
            &serde_json::json!({
                "ok": true,
                "access_url": "http://127.0.0.1:8796/?session=fixture",
                "state_dir": state_dir.to_string_lossy(),
                "data_dir": effective_data.to_string_lossy(),
            })
            .to_string(),
            Some(8796),
        )
        .unwrap();
        assert_eq!(launch.data_dir.as_deref(), Some(effective_data.as_path()));
        let scan_roots = workbench_scan_roots_file_from_launch(&launch, None).unwrap();
        assert_eq!(scan_roots, effective_data.join("workdirs.json"));
        let args = ServiceKind::Chat.command_args_for_launch(8767, Some(&scan_roots));
        assert!(args
            .windows(2)
            .any(|pair| pair == [OsStr::new("--scan-roots-file"), scan_roots.as_os_str()]));

        // Falls back to state_dir/data only when data_dir is omitted or non-absolute.
        let fallback_launch = parse_workbench_launch(
            &serde_json::json!({
                "ok": true,
                "access_url": "http://127.0.0.1:8796/?session=fixture",
                "state_dir": state_dir.to_string_lossy(),
                "data_dir": "./relative-ignored",
            })
            .to_string(),
            Some(8796),
        )
        .unwrap();
        assert_eq!(
            workbench_scan_roots_file_from_launch(&fallback_launch, None),
            Some(state_dir.join("data/workdirs.json"))
        );

        // Isolated fallback when both data_dir and state_dir are absent.
        let minimal_launch = parse_workbench_launch(
            &serde_json::json!({
                "ok": true,
                "access_url": "http://127.0.0.1:8796/?session=fixture",
            })
            .to_string(),
            Some(8796),
        )
        .unwrap();
        assert_eq!(
            workbench_scan_roots_file_from_launch(&minimal_launch, Some(state_dir.as_path())),
            Some(state_dir.join("data/workdirs.json"))
        );

        // LegacyDashboard omits --scan-roots-file.
        let legacy_args = ServiceKind::Chat.command_args_for_launch(8767, None);
        assert!(!legacy_args
            .iter()
            .any(|arg| arg == OsStr::new("--scan-roots-file")));
    }

    #[cfg(unix)]
    #[test]
    fn workbench_surface_passes_effective_data_dir_workdirs_on_start_and_recovery() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempfile::tempdir().unwrap();
        let effective_data = dir.path().join("daemon/archive-data");
        fs::create_dir_all(&effective_data).unwrap();
        let endpoints =
            ServiceEndpoints::allocate_for_surface(true, WorkspaceSurface::Workbench).unwrap();
        let chat_port = endpoints.port(ServiceKind::Chat);
        let workbench_port = endpoints.workbench_port().unwrap();
        let identity = serde_json::json!({
            "package_version": "2.4.3",
            "source_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        });
        let args_log = dir.path().join("chat-args.log");
        let pid_file = dir.path().join("chat.pid");
        let stub = dir.path().join("loopx");
        let script = format!(
            r#"#!/usr/bin/env python3
import http.server, json, os, pathlib, sys

args = sys.argv[1:]
if "workbench" in args and "start" in args:
    assert os.environ.get("LOOPX_WORKBENCH_DESKTOP_SESSION") == "1"
    if "--core-port" in args and "--with-core" not in args:
        print(json.dumps({{"ok": False, "error": "--core-port requires --with-core."}}))
        raise SystemExit(1)
    if "--with-core" in args:
        print(json.dumps({{"ok": False, "error": "Desktop must remain the single Chat/Core owner"}}))
        raise SystemExit(1)
    state_dir = pathlib.Path(args[args.index("--state-dir") + 1])
    env_file = state_dir / ".env"
    if not env_file.is_file():
        print(json.dumps({{"ok": False, "error": "missing isolated .env"}}))
        raise SystemExit(1)
    env_values = {{}}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith(chr(35)):
            k, v = line.split("=", 1)
            env_values[k.strip()] = v.strip()
    expected_core_url = f"http://127.0.0.1:{chat_port}"
    if env_values.get("LOOPX_WORKBENCH_LOOPX_CORE_URL") != expected_core_url:
        print(json.dumps({{"ok": False, "error": f"unexpected core url: {{env_values}}"}}))
        raise SystemExit(1)
    if len(env_values.get("LOOPX_WORKBENCH_TOKEN", "")) < 16:
        print(json.dumps({{"ok": False, "error": "missing or short LOOPX_WORKBENCH_TOKEN"}}))
        raise SystemExit(1)
    print(json.dumps({{
        "ok": True,
        "access_url": "http://127.0.0.1:{workbench_port}/#" + "token" + "=" + env_values["LOOPX_WORKBENCH_TOKEN"],
        "data_dir": {effective_data:?},
        "core": {{"url": expected_core_url, "reachable": False, "managed": False}},
    }}))
    raise SystemExit(0)
if "workbench" in args and "stop" in args:
    print(json.dumps({{"ok": True, "state": "stopped"}}))
    raise SystemExit(0)
if "chat" in args:
    with open({args_log:?}, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\n")
    pathlib.Path({pid_file:?}).write_text(str(os.getpid()), encoding="utf-8")
    readiness = {{
        "schema_version": "loopx_chat_readiness_v1",
        "ok": True,
        "state": "ready",
        "runtime_identity": {identity_str},
    }}
    if "--scan-roots-file" in args:
        readiness["scan_roots_file"] = str(pathlib.Path(args[args.index("--scan-roots-file") + 1]).resolve())
    body = json.dumps(readiness).encode("utf-8")
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_args):
            pass
    http.server.HTTPServer(("127.0.0.1", {chat_port}), Handler).serve_forever()
raise SystemExit(1)
"#,
            workbench_port = workbench_port,
            effective_data = effective_data.to_string_lossy(),
            args_log = args_log.to_string_lossy(),
            pid_file = pid_file.to_string_lossy(),
            identity_str = identity,
            chat_port = chat_port,
        );
        fs::write(&stub, script).unwrap();
        let mut perms = fs::metadata(&stub).unwrap().permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&stub, perms).unwrap();

        let runtime = SelectedRuntime {
            executable: stub.to_string_lossy().into_owned(),
            identity: Some(identity),
        };
        let mut services = ServiceSet::start_with_workbench(&runtime, &endpoints, None, |_| {})
            .expect("start_with_workbench should succeed");

        let expected = effective_data
            .join("workdirs.json")
            .to_string_lossy()
            .into_owned();
        let read_logged = || -> Vec<Vec<String>> {
            fs::read_to_string(&args_log)
                .unwrap()
                .lines()
                .map(|line| serde_json::from_str(line).unwrap())
                .collect()
        };
        let initial = read_logged();
        assert_eq!(initial.len(), 1);
        assert!(initial[0]
            .windows(2)
            .any(|pair| pair == ["--scan-roots-file", expected.as_str()]));

        // Simulate Chat process exiting and verify recovery retains the exact same workdirs.json.
        let chat_service = services
            .owned
            .iter_mut()
            .find(|service| service.kind == ServiceKind::Chat)
            .unwrap();
        chat_service.child.inner().kill().unwrap();
        chat_service.child.inner().wait().unwrap();
        assert!(services.recover_exited(&endpoints, Instant::now()).unwrap());
        let after_recovery = read_logged();
        assert_eq!(after_recovery.len(), 2);
        assert!(after_recovery[1]
            .windows(2)
            .any(|pair| pair == ["--scan-roots-file", expected.as_str()]));
        services.stop();
    }

    #[test]
    fn shared_chat_reuse_verifies_scan_roots_file_binding_without_terminating_existing_listener() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let dir = tempfile::tempdir().unwrap();
        let expected_workdirs = dir.path().join("workbench-data").join("workdirs.json");
        let other_workdirs = dir.path().join("other-data").join("workdirs.json");
        let expected_shell_arg = shell_quote_hint(&expected_workdirs.display().to_string());
        fs::create_dir_all(expected_workdirs.parent().unwrap()).unwrap();
        fs::create_dir_all(other_workdirs.parent().unwrap()).unwrap();

        let identity = serde_json::json!({
            "package_version": "2.4.3",
            "source_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        });
        let runtime = SelectedRuntime {
            executable: "/nonexistent/loopx".to_string(),
            identity: Some(identity.clone()),
        };

        let run_case = |bound_roots: Option<&Path>| -> (Result<(), ServiceError>, Option<String>) {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = listener.local_addr().unwrap().port();
            let mut payload = serde_json::json!({
                "ok": true,
                "schema_version": "loopx_chat_readiness_v1",
                "state": "ready",
                "runtime_identity": identity,
            });
            if let Some(roots) = bound_roots {
                payload["scan_roots_file"] = serde_json::Value::String(
                    canonicalize_best_effort(roots)
                        .to_string_lossy()
                        .into_owned(),
                );
            }
            let body = payload.to_string();
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let server = thread::spawn(move || {
                if let Ok((mut stream, _)) = listener.accept() {
                    let mut req = [0u8; 512];
                    let _ = stream.read(&mut req);
                    let _ = stream.write_all(response.as_bytes());
                }
            });

            let mut owned = None;
            let mut healed = false;
            let mut notice = None;
            let result = connect_service_on_port(
                ServiceKind::Chat,
                port,
                &runtime,
                Some(&expected_workdirs),
                &mut owned,
                &mut healed,
                &mut notice,
            );
            server.join().unwrap();
            assert!(
                owned.is_none(),
                "shared reuse path must not spawn a second Chat"
            );
            assert!(
                !healed,
                "scan_roots_file mismatch must not terminate an external Chat"
            );
            (result, notice)
        };

        // 1. Existing same-version Chat without --scan-roots-file -> reuse to keep existing
        // sessions available and surface a non-blocking managed recovery notice.
        let (missing_result, missing_notice) = run_case(None);
        missing_result
            .expect("matching shared Chat without scan_roots_file must not block Desktop startup");
        let missing_notice =
            missing_notice.expect("missing scan_roots_file must emit a recovery notice");
        assert!(
            missing_notice.contains("without `--scan-roots-file`"),
            "{missing_notice}"
        );
        assert!(
            missing_notice.contains(&format!("--scan-roots-file {expected_shell_arg}")),
            "{missing_notice}"
        );
        assert!(
            missing_notice.contains(&format!(
                "LOOPX_CHAT_SCAN_ROOTS_FILE={expected_shell_arg} scripts/macos-dashboard-launchagent.sh restart"
            )),
            "{missing_notice}"
        );

        // 2. Existing same-version Chat bound to a different workdirs.json -> reuse with notice.
        let (different_result, different_notice) = run_case(Some(&other_workdirs));
        different_result.expect(
            "matching shared Chat with different scan_roots_file must not block Desktop startup",
        );
        let different_notice =
            different_notice.expect("different scan_roots_file must emit a recovery notice");
        assert!(
            different_notice.contains("currently bound to"),
            "{different_notice}"
        );
        assert!(
            different_notice.contains(
                canonicalize_best_effort(&other_workdirs)
                    .to_string_lossy()
                    .as_ref()
            ),
            "{different_notice}"
        );
        assert!(
            different_notice.contains(&format!("--scan-roots-file {expected_shell_arg}")),
            "{different_notice}"
        );
        assert!(
            different_notice.contains(&format!(
                "LOOPX_CHAT_SCAN_ROOTS_FILE={expected_shell_arg} scripts/macos-dashboard-launchagent.sh restart"
            )),
            "{different_notice}"
        );

        // 3. Existing same-version Chat bound to the matching workdirs.json -> reused cleanly with no notice.
        let (matching_result, matching_notice) = run_case(Some(&expected_workdirs));
        matching_result.expect("matching scan_roots_file should reuse cleanly");
        assert!(
            matching_notice.is_none(),
            "matching scan_roots_file should emit no notice: {matching_notice:?}"
        );

        // 4. Plain POSIX paths stay unquoted; paths with spaces or backslashes/tildes are single-quoted.
        assert_eq!(
            shell_quote_hint("/var/tmp/workbench-data/workdirs.json"),
            "/var/tmp/workbench-data/workdirs.json"
        );
        assert_eq!(
            shell_quote_hint(r"C:\Users\RUNNER~1\AppData\Local\Temp\workdirs.json"),
            r"'C:\Users\RUNNER~1\AppData\Local\Temp\workdirs.json'"
        );
        let spaced = expected_workdirs
            .parent()
            .unwrap()
            .join("Application Support")
            .join("workdirs.json");
        let spaced_notice = scan_roots_mismatch_notice(8767, Some(&spaced), None);
        assert!(
            spaced_notice.contains(&format!(
                "LOOPX_CHAT_SCAN_ROOTS_FILE='{}' scripts/macos-dashboard-launchagent.sh restart",
                spaced.display()
            )),
            "{spaced_notice}"
        );
    }

    #[test]
    fn configured_loopx_binary_takes_precedence() {
        std::env::set_var("LOOPX_BIN", "/fixture/loopx");
        assert_eq!(loopx_executable(), "/fixture/loopx");
        std::env::remove_var("LOOPX_BIN");
    }

    #[test]
    fn service_fingerprints_reject_unknown_responses() {
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\n\r\n{\"schema_version\":\"other\"}",
                None,
            ),
            Probe::Foreign
        );
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\nX-LoopX: {\"schema_version\":\"loopx_chat_capabilities_v1\"}\r\n\r\n{\"schema_version\":\"other\"}",
                None,
            ),
            Probe::Foreign
        );
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\n\r\n{\"nested\":{\"schema_version\":\"loopx_chat_capabilities_v1\"}}",
                None,
            ),
            Probe::Foreign
        );
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 201 Created\r\n\r\n{\"schema_version\":\"loopx_chat_capabilities_v1\"}",
                None,
            ),
            Probe::Foreign
        );
    }

    #[test]
    fn service_fingerprints_accept_only_expected_loopx_payloads() {
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\n\r\n{\"schema_version\":\"loopx_chat_capabilities_v1\"}",
                None,
            ),
            Probe::Matching
        );
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.0 200 OK\r\n\r\n{\n  \"schema_version\": \"loopx_chat_capabilities_v1\"\n}",
                None,
            ),
            Probe::Matching
        );
    }

    #[test]
    fn service_fingerprints_reject_stale_loopx_runtime() {
        let expected = serde_json::json!({
            "schema_version": "loopx_runtime_identity_v1",
            "package_version": "0.5.1",
            "release_id": "new-release",
            "source_revision": "new-revision",
        });
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\n\r\n{\"schema_version\":\"loopx_chat_capabilities_v1\",\"runtime_identity\":{\"schema_version\":\"loopx_runtime_identity_v1\",\"package_version\":\"0.5.0\",\"release_id\":\"old-release\",\"source_revision\":\"old-revision\"}}",
                Some(&expected),
            ),
            Probe::Stale
        );
        assert_eq!(
            classify_response(
                ServiceKind::Chat,
                "HTTP/1.1 200 OK\r\n\r\n{\"schema_version\":\"loopx_chat_capabilities_v1\"}",
                Some(&expected),
            ),
            Probe::Stale
        );
    }

    #[test]
    fn python_version_parsing_accepts_strict_triplets_only() {
        assert_eq!(
            parse_python_banner("Python 3.13.5\n"),
            Some("3.13.5".to_string())
        );
        // Some wrappers and old interpreters print the banner to stderr; the
        // Output-level wrapper reads both streams through this parser.
        assert_eq!(
            parse_python_banner("Python 3.9.6\n"),
            Some("3.9.6".to_string())
        );
        // A trailing pre-release tag is truncated to its release triplet.
        assert_eq!(
            parse_python_banner("Python 3.11.0b4\n"),
            Some("3.11.0".to_string())
        );
        // Stub chatter, missing prefixes and partial triplets never enter
        // diagnostics as a version.
        assert_eq!(
            parse_python_banner("xcode-select: note: install requested"),
            None
        );
        assert_eq!(parse_python_banner("Python 3"), None);
        assert_eq!(parse_python_banner("Python 3.11"), None);
        assert_eq!(parse_python_banner(""), None);
    }

    #[test]
    fn qualified_release_identity_is_public_and_exact() {
        let identity = serde_json::json!({
                "schema_version": "loopx_runtime_identity_v1",
                "package_version": "0.5.1",
                "release_id": "20260821T164921Z",
                "source_revision": "62647e2e299d",
                "path": "PRIVATE",
        });
        let qualified = serde_json::json!({"ok":true,"scope":"installation_only",
            "service_runtime_identity":identity});
        let observed = identity_from_installation_doctor(&qualified).unwrap();
        assert_eq!(observed["release_id"], identity["release_id"]);
        assert_eq!(observed["source_revision"], identity["source_revision"]);
        assert_eq!(observed.as_object().unwrap().len(), 4);
        assert!(observed.get("path").is_none());
        let mut rejected = qualified.clone();
        rejected["ok"] = serde_json::json!(false);
        assert!(identity_from_installation_doctor(&rejected).is_none());
        rejected = qualified.clone();
        rejected["service_runtime_identity"]["release_id"] = serde_json::json!("");
        assert!(identity_from_installation_doctor(&rejected).is_none());
    }

    #[test]
    #[cfg(unix)]
    fn release_metadata_cannot_qualify_a_broken_or_unready_executable() {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir().unwrap();
        let scripts = root.path().join("scripts");
        fs::create_dir(&scripts).unwrap();
        let executable = scripts.join("loopx");
        fs::write(
            root.path().join("release.json"),
            r#"{"release_id":"cached-release","package":{"version":"99.0.0"},"source":{"git_commit":"cached-revision"}}"#,
        )
        .unwrap();
        for response in [
            "exit 1",
            "printf 'not JSON'",
            "printf '%s' '{\"ok\":false,\"scope\":\"installation_only\"}'",
        ] {
            fs::write(&executable, format!("#!/bin/sh\n{response}\n")).unwrap();
            fs::set_permissions(&executable, fs::Permissions::from_mode(0o755)).unwrap();
            assert!(
                runtime_identity_for_executable_with_path("loopx", Some(scripts.as_os_str()))
                    .is_none(),
                "a cached manifest must not override failed executable qualification: {response}"
            );
        }
    }

    #[test]
    fn path_resolved_loopx_binary_keeps_runtime_fence_enabled() {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .expect("clock must follow the Unix epoch")
            .as_nanos();
        let release_root = env::temp_dir().join(format!(
            "loopx-runtime-identity-{}-{unique}",
            std::process::id()
        ));
        let scripts_dir = release_root.join("scripts");
        fs::create_dir_all(&scripts_dir).expect("fixture scripts directory");
        let executable_name = if cfg!(windows) { "loopx.EXE" } else { "loopx" };
        fs::write(scripts_dir.join(executable_name), b"fixture").expect("fixture loopx executable");
        fs::write(
            release_root.join("release.json"),
            r#"{"release_id":"path-release","package":{"version":"0.5.1"},"source":{"git_commit":"path-revision"}}"#,
        )
        .expect("fixture release manifest");

        assert_eq!(
            resolve_executable_path("loopx", Some(scripts_dir.as_os_str())),
            Some(scripts_dir.join(executable_name))
        );
        // A path and manifest still do not make this non-executable fixture usable.
        let identity =
            runtime_identity_for_executable_with_path("loopx", Some(scripts_dir.as_os_str()));
        fs::remove_dir_all(&release_root).expect("remove runtime identity fixture");

        assert!(identity.is_none());
    }

    #[test]
    #[cfg(unix)]
    fn timed_output_terminates_and_reaps_child_process_on_timeout() {
        let temp_dir = tempfile::tempdir().expect("tempdir");
        let pid_path = temp_dir.path().join("helper.pid");
        let mut cmd = Command::new("sh");
        cmd.args([
            "-c",
            &format!("echo $$ > \"{}\" && exec sleep 30", pid_path.display()),
        ]);

        let start = Instant::now();
        let output = timed_output_with_timeout(cmd, Duration::from_millis(500));
        let elapsed = start.elapsed();

        assert!(output.is_none(), "timed_output must return None on timeout");
        assert!(
            elapsed >= Duration::from_millis(450) && elapsed < Duration::from_secs(5),
            "timed_output must bound execution to around timeout (took {elapsed:?})"
        );

        let pid_str = fs::read_to_string(&pid_path).expect("read pidfile");
        let pid: u32 = pid_str.trim().parse().expect("parse pid");

        let check_status = Command::new("kill")
            .args(["-0", &pid.to_string()])
            .stderr(Stdio::null())
            .status()
            .expect("kill -0");
        assert!(
            !check_status.success(),
            "child process {pid} must be terminated and reaped, but kill -0 succeeded"
        );
    }

    #[test]
    #[cfg(unix)]
    fn timed_output_consecutive_refreshes_do_not_accumulate_workers() {
        let temp_dir = tempfile::tempdir().expect("tempdir");
        let mut pids = Vec::new();

        for i in 0..3 {
            let pid_path = temp_dir.path().join(format!("helper_{i}.pid"));
            let mut cmd = Command::new("sh");
            cmd.args([
                "-c",
                &format!("echo $$ > \"{}\" && exec sleep 30", pid_path.display()),
            ]);

            let start = Instant::now();
            let output = timed_output_with_timeout(cmd, Duration::from_millis(300));
            let elapsed = start.elapsed();

            assert!(
                output.is_none(),
                "probe iteration {i} must return None on timeout"
            );
            assert!(
                elapsed >= Duration::from_millis(250) && elapsed < Duration::from_secs(3),
                "probe iteration {i} must finish near timeout (took {elapsed:?})"
            );

            let pid_str = fs::read_to_string(&pid_path).expect("read pidfile");
            let pid: u32 = pid_str.trim().parse().expect("parse pid");
            pids.push(pid);
        }

        for pid in pids {
            let check_status = Command::new("kill")
                .args(["-0", &pid.to_string()])
                .stderr(Stdio::null())
                .status()
                .expect("kill -0");
            assert!(
                !check_status.success(),
                "accumulated worker candidate {pid} was not terminated/reaped"
            );
        }
    }

    #[test]
    fn timed_output_large_output_does_not_deadlock() {
        let mut cmd = Command::new(if cfg!(windows) { "python" } else { "python3" });
        cmd.args(["-c", "import sys; sys.stdout.write('X' * 262144)"]);

        let start = Instant::now();
        let output = timed_output_with_timeout(cmd, Duration::from_secs(5));
        let elapsed = start.elapsed();

        assert!(
            output.is_some(),
            "timed_output must not deadlock on large output buffer"
        );
        let out = output.unwrap();
        assert!(out.status.success(), "command must succeed");
        assert_eq!(out.stdout.len(), 262144);
        assert!(
            elapsed < Duration::from_secs(4),
            "command completed in reasonable time without blocking (took {elapsed:?})"
        );
    }

    #[test]
    #[cfg(unix)]
    fn timed_output_descendant_inheriting_pipes_terminates_near_deadline() {
        let temp_dir = tempfile::tempdir().expect("tempdir");
        let pid_path = temp_dir.path().join("descendant.pid");
        let mut cmd = Command::new("sh");
        // Direct child `sh` exits immediately after launching background descendant `sleep 30`.
        // The background descendant inherits the stdout/stderr pipe handles without exec.
        cmd.args([
            "-c",
            &format!("(sleep 30 & echo $! > \"{}\")", pid_path.display()),
        ]);

        let start = Instant::now();
        let output = timed_output_with_timeout(cmd, Duration::from_millis(300));
        let elapsed = start.elapsed();

        assert!(output.is_none(), "timed_output must return None on timeout");
        assert!(
            elapsed >= Duration::from_millis(250) && elapsed < Duration::from_secs(2),
            "timed_output must bound execution to around timeout (took {elapsed:?})"
        );

        let pid_str = fs::read_to_string(&pid_path).expect("read pidfile");
        let pid: u32 = pid_str.trim().parse().expect("parse pid");

        let mut descendant_alive = true;
        for _ in 0..20 {
            let check_status = Command::new("kill")
                .args(["-0", &pid.to_string()])
                .stderr(Stdio::null())
                .status()
                .expect("kill -0");
            if !check_status.success() {
                descendant_alive = false;
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }

        assert!(
            !descendant_alive,
            "descendant process {pid} inheriting pipes must be terminated, but kill -0 succeeded"
        );
    }
}

#[cfg(test)]
#[path = "services_tests.rs"]
mod supervisor_tests;

#[cfg(all(test, unix))]
#[path = "services_real_runtime_tests.rs"]
mod real_runtime_tests;
