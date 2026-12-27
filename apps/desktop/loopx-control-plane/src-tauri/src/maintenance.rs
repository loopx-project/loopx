//! App-owned update transaction. No browser-supplied commands, paths or URLs.
use crate::bundled_runtime;
use serde_json::{json, Value};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_updater::{Update, UpdaterExt};

#[cfg(test)]
#[path = "maintenance_transfer_tests.rs"]
mod transfer_tests;

#[cfg(test)]
#[path = "maintenance_check_tests.rs"]
mod check_tests;

#[derive(Default)]
pub struct Maintenance {
    busy: AtomicBool,
    supervision: tauri::async_runtime::Mutex<()>,
    snapshot: Mutex<Value>,
    pending: Mutex<Option<(String, Update)>>,
    last_failure: Mutex<Value>,
    runtime_retry: Mutex<RuntimeRetry>,
    service_retry: Mutex<ServiceRetry>,
    install_journal_discarded: AtomicBool,
    environment_cache: Mutex<Option<(Instant, Value)>>,
    startup_started: std::sync::OnceLock<Instant>,
    phase_started: Mutex<Option<Instant>>,
    separately_managed_runtime: AtomicBool,
    automatic_update_checked: AtomicBool,
    background_update: Mutex<BackgroundUpdate>,
    incomplete_app_installation: AtomicBool,
    manual_failure_pending: AtomicBool,
    upgrade_request: std::sync::OnceLock<Option<crate::upgrade_request::UpgradeRequest>>,
}

#[derive(Default)]
struct BackgroundUpdate {
    generation: u64,
    snapshot: Value,
    task: Option<tauri::async_runtime::JoinHandle<()>>,
}

#[derive(Default)]
struct RuntimeRetry {
    attempts: u8,
    last_attempt: Option<Instant>,
}

#[derive(Default)]
struct ServiceRetry {
    failures: u32,
    consecutive_same_code_failures: u32,
    last_code: Option<&'static str>,
    next_attempt: Option<Instant>,
}

impl ServiceRetry {
    fn failed(&mut self, now: Instant, code: &'static str) {
        if self.last_code == Some(code) {
            self.consecutive_same_code_failures =
                self.consecutive_same_code_failures.saturating_add(1);
        } else {
            self.consecutive_same_code_failures = 1;
            self.last_code = Some(code);
        }
        let delay = Duration::from_secs((2_u64 << self.failures.min(5)).min(60));
        self.failures = self.failures.saturating_add(1);
        self.next_attempt = Some(now + delay);
    }

    fn remaining(&self, now: Instant) -> Duration {
        self.next_attempt
            .map(|next| next.saturating_duration_since(now))
            .unwrap_or_default()
    }
}

impl RuntimeRetry {
    fn admit(&mut self, now: Instant) -> bool {
        if self.attempts >= 3
            || self
                .last_attempt
                .is_some_and(|last| now.duration_since(last) < Duration::from_secs(30))
        {
            return false;
        }
        self.attempts += 1;
        self.last_attempt = Some(now);
        true
    }
}
impl Maintenance {
    fn startup_snapshot(&self) -> Value {
        if self.incomplete_app_installation.load(Ordering::Acquire) {
            json!({"phase":"error", "details":{"code":"app_install_incomplete"}})
        } else {
            let mut snapshot = self.snapshot.lock().unwrap().clone();
            if snapshot["phase"] == "service_error"
                && crate::services::retry_backoff_service_error(
                    snapshot["details"]["code"].as_str().unwrap_or(""),
                )
            {
                let retry = self.service_retry.lock().unwrap();
                snapshot["details"]["retry_after_ms"] =
                    json!(retry.remaining(Instant::now()).as_millis() as u64);
            }
            snapshot
        }
    }

    fn status_snapshot(&self) -> Value {
        let snapshot = self.startup_snapshot();
        if !self.incomplete_app_installation.load(Ordering::Acquire)
            && !self.busy.load(Ordering::Acquire)
            && !self.manual_failure_pending.load(Ordering::Acquire)
            && snapshot["phase"] != "restart_required"
        {
            let background = self.background_update.lock().unwrap();
            if !background.snapshot.is_null() {
                return background.snapshot.clone();
            }
        }
        snapshot
    }

    fn admit_background_update(&self) -> Option<u64> {
        // Admission and its generation must share the cancellation lock. A
        // starter paused before admission cannot adopt a manual action's new
        // generation after that action has already completed.
        let background = self.background_update.lock().unwrap();
        if self.busy.load(Ordering::Acquire)
            || self.automatic_update_checked.swap(true, Ordering::AcqRel)
        {
            return None;
        }
        Some(background.generation)
    }

    fn cancel_background_update(&self) {
        self.automatic_update_checked.store(true, Ordering::Release);
        self.supersede_update_observation();
    }

    fn supersede_update_observation(&self) {
        let mut background = self.background_update.lock().unwrap();
        background.generation += 1;
        background.snapshot = Value::Null;
        if let Some(task) = background.task.take() {
            task.abort();
        }
    }

    fn publish_background(&self, generation: u64, phase: &str, mut details: Value) -> bool {
        let mut background = self.background_update.lock().unwrap();
        if background.generation != generation || self.busy.load(Ordering::Acquire) {
            return false;
        }
        details["background"] = true.into();
        let value = json!({"phase":phase, "details":details});
        if phase == "error" {
            *self.last_failure.lock().unwrap() = value.clone();
        }
        background.snapshot = value;
        true
    }

    async fn run_background_update<T, Check, Prepare, PrepareFuture>(
        &self,
        generation: u64,
        channel: &str,
        check: Check,
        prepare: Prepare,
    ) -> Result<(), String>
    where
        Check: std::future::Future<Output = Result<Option<T>, String>>,
        Prepare: FnOnce(T) -> PrepareFuture,
        PrepareFuture: std::future::Future<Output = Result<Value, String>>,
    {
        // Network IO never owns `busy` or `supervision`. Its separate snapshot
        // cannot block startup, child recovery or the next explicit action.
        if !self.publish_background(generation, "checking", json!({"channel":channel})) {
            return Ok(());
        }
        let result: Result<(), String> = async {
            if let Some(update) = check.await? {
                if !self.publish_background(generation, "downloading", json!({"channel":channel})) {
                    return Ok(());
                }
                let details = prepare(update).await?;
                self.publish_background(generation, "available", details);
            } else {
                self.publish_background(generation, "up_to_date", json!({"channel":channel}));
            }
            Ok(())
        }
        .await;
        if let Err(error) = &result {
            self.publish_background(generation, "error", json!({"code":error,"channel":channel}));
        }
        result
    }

    async fn run_manual_check<T>(
        &self,
        channel: &str,
        check: impl std::future::Future<Output = Result<Option<T>, String>>,
        accept: impl FnOnce(Option<T>) -> Value,
    ) -> Result<Value, String> {
        let generation = {
            // Reserve only admission. A read of the feed must not own service
            // supervision or keep a qualified local workspace from starting.
            // Wait for an existing install/start without reserving busy; the
            // cancellation fence is changed only after that owner releases.
            let _supervision = self.supervision.lock().await;
            let _reservation = self.acquire()?;
            allow_action(
                self.snapshot.lock().unwrap()["phase"]
                    .as_str()
                    .unwrap_or("idle"),
                "check",
            )?;
            self.cancel_background_update();
            self.manual_failure_pending.store(false, Ordering::Release);
            *self.pending.lock().unwrap() = None;
            let mut background = self.background_update.lock().unwrap();
            background.snapshot = json!({"phase":"checking","details":{
                "channel":channel,"background":true
            }});
            background.generation
        };
        let result = check.await;
        let mut background = self.background_update.lock().unwrap();
        if background.generation != generation {
            // A newer check or mutation owns the result. In particular a late
            // feed must not replace the candidate selected by a newer action.
            drop(background);
            return Ok(self.status_snapshot());
        }
        match result {
            Ok(update) => {
                let phase = if update.is_some() {
                    "available"
                } else {
                    "up_to_date"
                };
                // Candidate admission and its visible result share the same
                // cancellation fence. This callback does no IO.
                let mut details = accept(update);
                details["background"] = true.into();
                let value = json!({"phase":phase,"details":details});
                background.snapshot = value.clone();
                Ok(value)
            }
            Err(error) => {
                let value = json!({"phase":"error","details":{
                    "code":error,"channel":channel,"background":true
                }});
                *self.last_failure.lock().unwrap() = value.clone();
                background.snapshot = value;
                Err(error)
            }
        }
    }

    fn accept_checked_update(
        &self,
        channel: &str,
        current_version: &str,
        update: Option<Update>,
    ) -> Value {
        let details = json!({"channel":channel,"version":update.as_ref().map(|v| &v.version),"current_version":current_version});
        *self.pending.lock().unwrap() = update.map(|update| (channel.to_owned(), update));
        details
    }

    // Only a completed native replacement/verified restore can retire this
    // failure latch. Keep the restart readback coherent with the supervisor.
    fn complete_app_replacement(&self, details: Value) -> Value {
        self.incomplete_app_installation
            .store(false, Ordering::Release);
        self.publish("restart_required", details)
    }

    fn acquire(&self) -> Result<BusyGuard<'_>, String> {
        self.busy
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .map_err(|_| "update_busy")?;
        Ok(BusyGuard(&self.busy))
    }

    async fn run_automatic_update<T, Check, Apply, ApplyFuture, Restart>(
        &self,
        channel: &str,
        check: Check,
        apply: Apply,
        restart: Restart,
    ) -> Result<Option<()>, String>
    where
        Check: std::future::Future<Output = Result<Option<T>, String>>,
        Apply: FnOnce(T) -> ApplyFuture,
        ApplyFuture: std::future::Future<Output = Result<(), String>>,
        Restart: FnOnce(),
    {
        if self.busy.load(Ordering::Acquire) {
            return Ok(None);
        }
        // Automatic startup work owns supervision, while an explicit action
        // reserves `busy` and waits here instead of failing with update_busy.
        let Ok(_supervision) = self.supervision.try_lock() else {
            return Ok(None);
        };
        if self.busy.load(Ordering::Acquire) {
            return Ok(None);
        }
        let result: Result<(), String> = async {
            if let Some(update) = check.await? {
                if self.busy.load(Ordering::Acquire) {
                    return Ok(());
                }
                apply(update).await?;
                // Installation cannot be interrupted. Once it finishes, either
                // an admitted manual request reads restart_required or this
                // transaction reserves the non-returning restart atomically.
                let Ok(_restart_reservation) = self.acquire() else {
                    return Ok(());
                };
                restart();
            }
            Ok(())
        }
        .await;
        // A queued explicit action must become the final snapshot writer.
        if let Err(error) = &result {
            let details = self.failure_details(error, channel);
            self.publish("error", details);
        }
        result.map(Some)
    }

    fn publish(&self, phase: &str, details: Value) -> Value {
        let value = json!({"phase": phase, "details": details});
        // The pairing decision belongs with the other blocked states: the
        // recovery panel keeps it for diagnostics even after the operator
        // resolves it in the same App process.
        if matches!(
            phase,
            "error" | "runtime_required" | "runtime_pairing_required" | "service_error"
        ) {
            *self.last_failure.lock().unwrap() = value.clone();
        }
        let mut snapshot = self.snapshot.lock().unwrap();
        if snapshot["phase"] != phase || snapshot["details"] != value["details"] {
            *self.phase_started.lock().unwrap() = Some(Instant::now());
            if let Some(started) = self.startup_started.get() {
                eprintln!(
                    "LoopX startup phase={phase} elapsed_ms={}",
                    started.elapsed().as_millis()
                );
            }
        }
        *snapshot = value.clone();
        drop(snapshot);
        if let Some(Some(request)) = self.upgrade_request.get() {
            // Workspace navigation can precede Chat adoption. Only
            // UpgradeRequest::services_ready publishes a ready receipt.
            if phase != "ready" {
                request.publish(phase, &value["details"]);
            }
        }
        value
    }

    fn startup_timing(&self) -> Value {
        let elapsed = self
            .startup_started
            .get()
            .map(|at| at.elapsed().as_millis());
        let phase_elapsed = self
            .phase_started
            .lock()
            .unwrap()
            .map(|at| at.elapsed().as_millis());
        json!({"elapsed_ms": elapsed, "phase_elapsed_ms": phase_elapsed})
    }

    fn prepare_runtime(
        &self,
        now: Instant,
        install: impl FnOnce() -> Result<(), String>,
    ) -> Result<(), String> {
        if !self.runtime_retry.lock().unwrap().admit(now) {
            // Keep the last actionable install error while the live supervisor
            // observes external correction and permits an explicit repair.
            return Err("runtime_setup_required".into());
        }
        self.publish("installing_runtime", json!({}));
        match install() {
            Ok(()) => {
                *self.runtime_retry.lock().unwrap() = RuntimeRetry::default();
                self.publish("connecting", json!({}));
                Ok(())
            }
            Err(error) => {
                self.publish("error", json!({"code":error}));
                Err(error)
            }
        }
    }

    // Service supervision and maintenance must never replace/start different
    // runtime versions concurrently. A failed connection is not an install.
    #[cfg(test)]
    fn reconcile_services<T>(
        &self,
        start: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        self.reconcile_services_with_clock_and_port(Instant::now, None, start)
    }

    fn reconcile_services_for_port<T>(
        &self,
        service_port: Option<u16>,
        start: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        self.reconcile_services_with_clock_and_port(Instant::now, service_port, start)
    }

    #[cfg(test)]
    fn reconcile_services_with_clock<T>(
        &self,
        now: impl Fn() -> Instant,
        start: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        self.reconcile_services_with_clock_and_port(now, None, start)
    }

    fn reconcile_services_with_clock_and_port<T>(
        &self,
        now: impl Fn() -> Instant,
        service_port: Option<u16>,
        start: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        if self.busy.load(Ordering::Acquire)
            || self.incomplete_app_installation.load(Ordering::Acquire)
            || self.manual_failure_pending.load(Ordering::Acquire)
        {
            return Ok(None);
        }
        let Ok(_guard) = self.supervision.try_lock() else {
            return Ok(None);
        };
        if self.busy.load(Ordering::Acquire) || self.manual_failure_pending.load(Ordering::Acquire)
        {
            return Ok(None);
        }
        let phase = self.snapshot.lock().unwrap()["phase"]
            .as_str()
            .unwrap_or("idle")
            .to_string();
        // A completed Check owns the available update until an explicit
        // Apply/Repair/Forget action changes the phase. Another failed runtime
        // probe must not erase its Install button while the user is acting.
        if matches!(phase.as_str(), "available" | "restart_required") {
            return Ok(None);
        }
        // A failed alignment owes automatic recovery, not a user click. Bound
        // repeated attempts without removing the Core's route/Chat fences.
        if phase == "service_error" {
            let retry = self.service_retry.lock().unwrap();
            if !retry.remaining(now()).is_zero() {
                return Ok(None);
            }
            if retry.next_attempt.is_some() {
                drop(retry);
                self.publish("connecting", json!({}));
            }
        }
        match start() {
            Ok(services) => {
                *self.service_retry.lock().unwrap() = ServiceRetry::default();
                self.publish("ready", json!({}));
                Ok(Some(services))
            }
            Err(error) => {
                let runtime_error = matches!(
                    self.snapshot.lock().unwrap()["phase"].as_str(),
                    Some("error" | "runtime_required" | "runtime_pairing_required")
                );
                if !runtime_error {
                    // These exact codes come from Core's activation receipt;
                    // arbitrary service diagnostics remain private.
                    let code = crate::services::activation_error_code(&error)
                        .unwrap_or("service_start_failed");
                    let mut details = json!({"code":code});
                    if code == "service_port_occupied" {
                        if let Some(port) = service_port {
                            details["port"] = json!(port);
                        }
                    }
                    if crate::services::terminal_service_error(code) {
                        *self.service_retry.lock().unwrap() = ServiceRetry::default();
                        self.publish("error", details);
                    } else {
                        if crate::services::retry_backoff_service_error(code) {
                            let failed_at = now();
                            let mut retry = self.service_retry.lock().unwrap();
                            retry.failed(failed_at, code);
                            if retry.consecutive_same_code_failures >= 2
                                && matches!(
                                    code,
                                    "service_runtime_alignment_unavailable"
                                        | "service_runtime_route_unverified"
                                )
                            {
                                details["show_runtime_recovery"] = true.into();
                            }
                            details["retry_after_ms"] =
                                json!(retry.remaining(failed_at).as_millis() as u64);
                        } else {
                            *self.service_retry.lock().unwrap() = ServiceRetry::default();
                        }
                        self.publish("service_error", details);
                    }
                }
                Err(error)
            }
        }
    }

    // Recovering an already-qualified private child does not select/install a
    // runtime or change the update transaction. In particular a failed Check
    // or a pending available update must remain visible while services heal.
    fn recover_connected<T>(&self, recover: impl FnOnce() -> T) -> Option<T> {
        if self.busy.load(Ordering::Acquire)
            || self.incomplete_app_installation.load(Ordering::Acquire)
        {
            return None;
        }
        let _guard = self.supervision.try_lock().ok()?;
        if self.busy.load(Ordering::Acquire)
            || self.incomplete_app_installation.load(Ordering::Acquire)
            || self.snapshot.lock().unwrap()["phase"] == "restart_required"
        {
            return None;
        }
        Some(recover())
    }

    // The App-update handoff reclaimed this window's services before the
    // pinned Windows installer could be launched, but the launch failed and
    // this process survived. The failure snapshot the operator is retrying
    // from is the state this restore has to preserve, so the transaction
    // fences that guard ordinary reconciliation do not apply; an admitted
    // explicit action still owns the next attempt and defers this one.
    fn restore_services<T>(
        &self,
        start: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        if self.busy.load(Ordering::Acquire) {
            return Ok(None);
        }
        let Ok(_guard) = self.supervision.try_lock() else {
            return Ok(None);
        };
        if self.busy.load(Ordering::Acquire) {
            return Ok(None);
        }
        Ok(Some(start()?))
    }
}
struct BusyGuard<'a>(&'a AtomicBool);
impl Drop for BusyGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

fn allow_action(phase: &str, action: &str) -> Result<(), String> {
    if phase == "restart_required" && action != "restart" {
        return Err("restart_required".into());
    }
    Ok(())
}
fn endpoint(channel: &str) -> Result<tauri::Url, String> {
    Ok(match channel {
        "stable" => "https://github.com/loopx-project/loopx/releases/download/desktop-stable/desktop-updater.json",
        "main" => "https://github.com/loopx-project/loopx/releases/download/desktop-main/desktop-updater.json",
        _ => return Err("invalid_update_channel".into()),
    }.parse().unwrap())
}

fn check_error(error: tauri_plugin_updater::Error) -> &'static str {
    use tauri_plugin_updater::Error;
    match error {
        // The plugin discards non-success HTTP status codes, so this cannot
        // distinguish an unpublished feed (404) from an unavailable server.
        Error::ReleaseNotFound => "update_feed_unavailable",
        Error::Serialization(_) => "update_feed_invalid",
        Error::TargetNotFound(_) | Error::TargetsNotFound(_) => "update_platform_unavailable",
        Error::Reqwest(error) if error.is_timeout() => "update_check_timeout",
        Error::Reqwest(error) if error.is_decode() => "update_feed_invalid",
        Error::Reqwest(_) => "update_network_failed",
        _ => "update_check_failed",
    }
}

fn download_error(error: tauri_plugin_updater::Error) -> &'static str {
    use tauri_plugin_updater::Error;
    match error {
        Error::Reqwest(error) if error.is_timeout() => "update_download_timeout",
        Error::Reqwest(_) => "update_network_failed",
        // The pinned updater uses Network for a non-success archive response.
        // Do not expose its URL/status message or mislabel it as a bad signature.
        Error::Network(_) => "update_download_failed",
        Error::Minisign(_) | Error::Base64(_) | Error::SignatureUtf8(_) => {
            "update_signature_invalid"
        }
        _ => "update_download_or_signature_failed",
    }
}
// Environment telemetry for the recovery diagnostics: coarse, non-PII facts
// that separate "fresh Mac without a usable Python" from OS-specific defects.
// No paths, environment variables or process output beyond the probed version.
const ENVIRONMENT_TTL: Duration = Duration::from_secs(30);

fn compose_environment(
    os_version: Option<String>,
    arch: &str,
    runtime_executable_found: bool,
    python3: (bool, Option<String>),
    node: (bool, Option<String>),
) -> Value {
    json!({
        "os_version": os_version,
        "arch": arch,
        "runtime_executable_found": runtime_executable_found,
        "python3_found": python3.0,
        "python3_version": python3.1,
        "node_found": node.0,
        "node_version": node.1,
    })
}

fn environment_is_fresh(cached: &Option<(Instant, Value)>, now: Instant) -> bool {
    cached
        .as_ref()
        .is_some_and(|(probed_at, _)| now.duration_since(*probed_at) < ENVIRONMENT_TTL)
}

fn detect_environment() -> Value {
    let os_version = (cfg!(target_os = "macos"))
        .then(|| {
            let mut probe = std::process::Command::new("sw_vers");
            probe.arg("-productVersion");
            crate::services::timed_output(probe)
                .filter(|output| output.status.success())
                .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
                .filter(|version| !version.is_empty())
        })
        .flatten();
    let runtime_executable_found =
        std::path::Path::new(&crate::services::loopx_executable()).is_file();
    compose_environment(
        os_version,
        std::env::consts::ARCH,
        runtime_executable_found,
        crate::services::python3_environment(),
        crate::services::node_environment(),
    )
}

#[tauri::command]
pub fn desktop_update_status(app: AppHandle, state: State<'_, Maintenance>) -> Value {
    // Probing spawns bounded sub-processes; the boot page polls every second,
    // so serve the cached block and refresh at most every ENVIRONMENT_TTL.
    let environment = {
        let now = Instant::now();
        let mut cache = state.environment_cache.lock().unwrap();
        if !environment_is_fresh(&cache, now) {
            *cache = Some((now, detect_environment()));
        }
        cache.as_ref().expect("refreshed above").1.clone()
    };
    let selection = crate::runtime_selection::selected(&app).ok();
    let runtime = bundled_runtime::identity(&app).ok();
    let runtime_selection = json!({
        "explicit": selection.as_ref().is_some_and(|selected| selected.environment_override),
        "remembered": selection.as_ref().is_some_and(|selected| selected.explicit),
        // The App-owned bundled runtime repair is declared unavailable on
        // Windows in this release by product decision, not because the
        // platform lacks the mechanism; the Windows desktop keeps using the
        // separately installed CLI.
        "bundled_repair_available": cfg!(target_os = "macos")
            && selection.is_some()
            && bundled_runtime::repair_resources_available(&app)
            && !state.separately_managed_runtime.load(Ordering::Acquire),
    });
    let rollback_available = crate::update_backup::available(&app);
    let app_version = app.package_info().version.to_string();
    // The panel keeps its channel copy truthful from this projection: Windows
    // NSIS updates ship on the main preview channel, while the stable channel
    // and MSI installs keep the manual installer path.
    let platform = std::env::consts::OS;
    let startup = state.startup_timing();
    // Read mutable transaction state after the potentially blocking
    // diagnostics so this response cannot revive a superseded phase.
    let snapshot = state.status_snapshot();
    let startup_state = state.startup_snapshot();
    let last_failure = state.last_failure.lock().unwrap().clone();
    json!({"state": snapshot, "startup_state": startup_state, "startup": startup, "last_failure": last_failure, "app_version": app_version, "platform": platform, "runtime": runtime, "runtime_selection": runtime_selection, "rollback_available": rollback_available, "environment": environment})
}
// The signed App-update journey ships on macOS and Windows; other platforms
// keep the explicit unsupported error.
fn app_update_platform_supported() -> bool {
    cfg!(target_os = "macos") || cfg!(target_os = "windows")
}

// Action availability on a supported platform: Windows ships the signed
// App-update journey (check/install/restart and its recovery), while the
// macOS bundled-runtime repair and verified-backup rollback stay macOS-only.
// Windows rollback and repair report an explicit unavailable state instead
// of a half-built install path. The rule is a pure platform/action table so
// every column stays testable from any host OS.
fn app_update_action_supported_on(platform: &str, action: &str) -> bool {
    platform != "windows"
        || matches!(
            action,
            "check" | "apply" | "forget_runtime_selection" | "restart"
        )
}

fn app_update_action_supported(action: &str) -> bool {
    app_update_action_supported_on(std::env::consts::OS, action)
}

#[tauri::command]
pub async fn desktop_update(
    app: AppHandle,
    action: String,
    channel: String,
) -> Result<Value, String> {
    if action == "reconnect" {
        let state = app.state::<Maintenance>();
        let _guard = state.acquire()?;
        let _supervision = state.supervision.lock().await;
        allow_action(
            state.snapshot.lock().unwrap()["phase"]
                .as_str()
                .unwrap_or(""),
            &action,
        )?;
        *state.service_retry.lock().unwrap() = ServiceRetry::default();
        return Ok(state.publish("connecting", json!({})));
    }
    if cfg!(dev) || !app_update_platform_supported() {
        return Err("platform_update_not_supported".into());
    }
    let url = endpoint(&channel)?;
    if !matches!(
        action.as_str(),
        "check"
            | "apply"
            | "repair"
            | "align_runtime"
            | "forget_runtime_selection"
            | "restart"
            | "rollback"
    ) {
        return Err("invalid_update_action".into());
    }
    if !app_update_action_supported(&action) {
        return Err("update_action_platform_unavailable".into());
    }
    let state = app.state::<Maintenance>();
    if action == "check" {
        // Keep the manual feed's existing deadline, independently of local
        // service startup and the background archive transfer policy.
        return state
            .run_manual_check(
                &channel,
                find_update(&app, &channel, url, Duration::from_secs(45)),
                |update| {
                    state.accept_checked_update(
                        &channel,
                        &app.package_info().version.to_string(),
                        update,
                    )
                },
            )
            .await;
    }
    let _guard = state.acquire()?;
    state.cancel_background_update();
    // An explicit action takes priority over the next retry, while awaiting
    // the current bounded service attempt instead of failing with update_busy.
    let _supervision = state.supervision.lock().await;
    allow_action(
        state.snapshot.lock().unwrap()["phase"]
            .as_str()
            .unwrap_or("idle"),
        &action,
    )?;
    if action == "restart" {
        if state.snapshot.lock().unwrap()["phase"] != "restart_required" {
            return Err("restart_not_ready".into());
        }
        app.restart();
    }
    state.manual_failure_pending.store(false, Ordering::Release);
    let outcome = perform(&app, &action, &channel, url, Duration::from_secs(45)).await;
    if let Err(error) = &outcome {
        state.publish_manual_failure(error, &channel);
    }
    outcome
}
impl Maintenance {
    // Keep a failed install/recovery operation until the next explicit action.
    // Feed reads use the independent nonblocking observation instead.
    fn publish_manual_failure(&self, code: &str, channel: &str) -> Value {
        self.manual_failure_pending.store(true, Ordering::Release);
        self.publish_failure(code, channel)
    }

    // App-install failures discard the stale continuation journal (see
    // perform); surface that in the failure diagnostics exactly once.
    fn publish_failure(&self, code: &str, channel: &str) -> Value {
        self.publish("error", self.failure_details(code, channel))
    }

    fn failure_details(&self, code: &str, channel: &str) -> Value {
        let mut details = json!({"code": code, "channel": channel});
        if code == "app_install_failed" {
            details["journal_discarded"] = self
                .install_journal_discarded
                .swap(false, Ordering::AcqRel)
                .into();
        }
        details
    }
}
// Bounded reinstall of this App's bundled snapshot. Persist the qualified
// promotion before reconnecting; the old discovery cache must not undo it.
async fn reinstall_bundled_runtime(app: &AppHandle) -> Result<Value, String> {
    // A separate CLI selection belongs to its installation owner. Never
    // promote a snapshot that this same window cannot select afterwards.
    let selection = crate::runtime_selection::selected(app)?;
    let state = app.state::<Maintenance>();
    if selection.environment_override || state.separately_managed_runtime.load(Ordering::Acquire) {
        return Err("runtime_selection_explicit".into());
    }
    state.publish("installing_runtime", json!({}));
    let handle = app.clone();
    let executable = tauri::async_runtime::spawn_blocking(move || {
        bundled_runtime::install_private(&handle, &selection.executable)
    })
    .await
    .map_err(|_| "runtime_install_failed".to_string())??;
    crate::runtime_selection::remember(
        app,
        &crate::runtime_selection::Selection {
            executable,
            explicit: false,
            environment_override: false,
        },
    )?;
    *state.runtime_retry.lock().unwrap() = RuntimeRetry::default();
    Ok(state.publish("connecting", json!({})))
}

async fn perform(
    app: &AppHandle,
    action: &str,
    channel: &str,
    url: tauri::Url,
    check_timeout: Duration,
) -> Result<Value, String> {
    let state = app.state::<Maintenance>();
    if action == "forget_runtime_selection" {
        crate::runtime_selection::forget(app)?;
        return Ok(state.publish("connecting", json!({})));
    }
    if action == "check" {
        // The explicit CLI upgrade still checks and replaces the App in its
        // existing exclusive transaction, before any service can be started.
        state.publish("checking", json!({"channel":channel}));
        *state.pending.lock().unwrap() = None;
        let update = find_update(app, channel, url, check_timeout).await?;
        // This is the exclusive CLI-upgrade path. Freeze its candidate before
        // an older nonblocking manual read can overwrite the pending Update.
        state.supersede_update_observation();
        let phase = if update.is_some() {
            "available"
        } else {
            "up_to_date"
        };
        let details =
            state.accept_checked_update(channel, &app.package_info().version.to_string(), update);
        return Ok(state.publish(phase, details));
    }
    if action == "rollback" {
        // A requested rollback must not silently reapply the prepared newer
        // App on its next open. Optional cache failure never gates a runtime
        // repair or an update check; only this conflicting replacement needs it.
        crate::prepared_update::clear(&prepared_directory(app)?)?;
        state.publish("installing_app", json!({}));
        let handle = app.clone();
        tauri::async_runtime::spawn_blocking(move || crate::update_backup::restore(&handle))
            .await
            .map_err(|_| "rollback_failed")??;
        return Ok(state.complete_app_replacement(json!({})));
    }
    if action == "repair" || action == "align_runtime" {
        // `repair` reinstalls this App's snapshot for recovery and
        // `align_runtime` is the operator's explicit pairing choice; both mean
        // "install what this App carries", and both must install even when a
        // manifest matches: missing or corrupt runtime files are not an
        // identity mismatch. Only replacing the App binary needs a process
        // restart, so the live supervisor connects this same window.
        return reinstall_bundled_runtime(app).await;
    }
    let update = state
        .pending
        .lock()
        .unwrap()
        .as_ref()
        .filter(|(c, _)| c == channel)
        .map(|(_, u)| u.clone())
        .ok_or("update_check_required")?;
    state.publish("downloading", json!({"version":update.version}));
    let mut received = 0u64;
    let cached = crate::prepared_update::load(
        &prepared_directory(app)?,
        &app.package_info().version.to_string(),
        channel,
        updater_public_key(app)?,
    )
    .ok()
    .flatten()
    .filter(|cached| cached.version == update.version && cached.signature == update.signature);
    let bytes = if let Some(cached) = cached {
        cached.bytes
    } else {
        let bytes = download_update(&update, |chunk, total| {
            received += chunk as u64;
            state.publish(
                "downloading",
                json!({"received":received,"total":total,"version":update.version}),
            );
        })
        .await?;
        #[cfg(target_os = "macos")]
        {
            tauri::async_runtime::spawn_blocking(move || {
                crate::macos_update::qualify_candidate(&bytes)?;
                Ok::<_, String>(bytes)
            })
            .await
            .map_err(|_| "runtime_bundle_invalid".to_string())??
        }
        #[cfg(not(target_os = "macos"))]
        bytes
    };
    let target = update.version.clone();
    install_verified_app(app, target, move || {
        #[cfg(target_os = "macos")]
        return crate::macos_update::install(&update, &bytes);
        #[cfg(not(target_os = "macos"))]
        update
            .install(bytes)
            .map_err(|_| "app_install_failed".into())
    })
    .await
}

fn prepared_directory(app: &AppHandle) -> Result<std::path::PathBuf, String> {
    app.path()
        .app_local_data_dir()
        .map(|root| root.join("prepared-app-update"))
        .map_err(|_| "update_unavailable".into())
}

fn updater_public_key(app: &AppHandle) -> Result<&str, String> {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|v| v["pubkey"].as_str())
        .ok_or_else(|| "update_unavailable".into())
}

async fn download_update(
    update: &Update,
    on_chunk: impl FnMut(usize, Option<u64>),
) -> Result<Vec<u8>, String> {
    let mut update = update.clone();
    // A release archive can take minutes while making steady progress. Keep
    // a finite overall bound, separate from the feed's short request deadline
    // and the client's per-read idle deadline. Both manual and background
    // callers still use the native updater's signature verification.
    update.timeout = Some(Duration::from_secs(30 * 60));
    update
        .download(on_chunk, || {})
        .await
        .map_err(|error| download_error(error).into())
}

async fn find_update<R: tauri::Runtime>(
    app: &AppHandle<R>,
    channel: &str,
    url: tauri::Url,
    timeout: Duration,
) -> Result<Option<Update>, String> {
    let channel = channel.to_owned();
    // The native updater retains this callback for both check and download.
    // Enable the archive-only policy after check completes, so its connection
    // and idle limits cannot shorten the feed's own request deadline. Each
    // returned Update (and its clones) retains only this request's marker.
    let archive_client = std::sync::Arc::new(AtomicBool::new(false));
    let configure_archive = archive_client.clone();
    let update = app
        .updater_builder()
        // The pinned Windows installer launches the replacement right after
        // the pre-exit hook and exits the process when that launch succeeds,
        // so this is the only chance to reclaim this App's own services; its
        // owner documents why Tauri's `cleanup_before_exit` deliberately
        // stays out of the hook.
        .on_before_exit(crate::service_lifecycle::app_update_pre_exit_hook(app))
        .version_comparator(move |current, remote| {
            crate::prepared_update::is_newer(
                &current.to_string(),
                &remote.version.to_string(),
                &channel,
            )
        })
        .endpoints(vec![url])
        .map_err(|_| "update_unavailable")?
        .timeout(timeout)
        .configure_client(move |client| {
            if configure_archive.load(Ordering::Acquire) {
                client
                    .connect_timeout(Duration::from_secs(10))
                    .read_timeout(Duration::from_secs(30))
            } else {
                client
            }
        })
        .build()
        .map_err(|_| "update_unavailable")?
        .check()
        .await
        .map_err(|error| check_error(error).to_string())?;
    archive_client.store(true, Ordering::Release);
    Ok(update)
}

async fn install_verified_app(
    app: &AppHandle,
    target: String,
    install: impl FnOnce() -> Result<(), String> + Send + 'static,
) -> Result<Value, String> {
    let state = app.state::<Maintenance>();
    // Archive signature is now verified. Persist continuation before replacement.
    state.publish("installing_app", json!({"version":target}));
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || crate::update_backup::prepare(&handle))
        .await
        .map_err(|_| "backup_failed")??;
    // After restart, freshness coordination prepares the App-owned runtime
    // only when it is newer; it cannot reassign the system CLI's owner.
    // A JoinError (task panic/cancellation) is an unknown-state failure just
    // like an install error: both must clear the same verification below, so
    // neither returns ahead of the recovery decision.
    let installed: Result<(), String> = tauri::async_runtime::spawn_blocking(install)
        .await
        .map_err(|_| "app_install_failed".to_string())
        .and_then(|result| result);
    if installed.is_err() {
        // A failed install does not by itself prove the previously installed
        // App is still in place: the App-owned macOS installer swaps bundles
        // atomically, but its administrator-owned fallback follows the plugin
        // installer, which renames the old App away before moving the new one
        // in. Only a verified previous App (bundle intact, a qualified
        // runtime available) may discard the journal and promise a safe
        // restart; anything else keeps the journal and surfaces the distinct
        // recovery state so the verified backup remains the rollback path.
        // Windows verifies the running executable instead -- see
        // failed_install_left_previous_app_usable.
        // The pinned plugin's Windows hook already reclaimed this window's own
        // services before it tried to launch the installer; an error here
        // means the launch failed and this process continues, so the handoff
        // is released. A reclaimed runtime is then owed back to the live
        // window by the supervisor, and the failure below stays on screen.
        crate::service_lifecycle::release_app_update_handoff(app);
        return Err(finalize_install_failure(
            &state,
            failed_install_left_previous_app_usable(app),
            platform_uses_install_journal(),
            || bundled_runtime::discard_journal(app),
        )
        .into());
    }
    // Replacement already committed. A disposable-cache cleanup failure must
    // not turn the installed result into a failed operation or strand restart.
    if let Ok(root) = prepared_directory(app) {
        let _ = crate::prepared_update::clear(&root);
    }
    *state.pending.lock().unwrap() = None;
    Ok(state.complete_app_replacement(json!({"version":target})))
}
#[cfg(not(target_os = "windows"))]
// A safe-restart promise after a failed app replacement requires the running
// App's bundle to still be present -- the pinned macOS updater's install_inner
// performs rename(old App -> temporary) before rename(new App -> original), so
// the second rename failing leaves the original location empty -- its actual
// installed target to pass the same signature/integrity verification the
// backup boundary uses (a surviving Info.plist and executable do not prove
// sealed resources are intact), and a qualified runtime must be available.
// A newer runtime need not share this App's source revision. A verified backup copy can never substitute for
// verifying the current installation.
fn failed_install_left_previous_app_usable(app: &AppHandle) -> bool {
    let Ok(executable) = std::env::current_exe() else {
        return false;
    };
    let selected = crate::runtime_selection::selected(app)
        .ok()
        .and_then(|selected| crate::services::runtime_identity_for_executable(&selected.executable))
        .or_else(|| {
            bundled_runtime::private_executable(app)
                .ok()
                .and_then(|path| {
                    crate::services::runtime_identity_for_executable(&path.to_string_lossy())
                })
        });
    previous_installation_is_usable(
        &executable,
        bundled_runtime::identity(app).ok().as_ref(),
        selected.as_ref(),
    )
}

#[cfg(target_os = "windows")]
// The Windows installer only runs after the plugin's ShellExecuteW launch
// succeeds, and the plugin exits the process at that point; an install error
// therefore means the installer never launched and the previously installed
// App was never touched. The running executable still being present is the
// layout-level guard for the safe-restart promise.
fn failed_install_left_previous_app_usable(_app: &AppHandle) -> bool {
    std::env::current_exe().is_ok_and(|executable| executable.is_file())
}

// Path-level safe-restart predicate shared by the release failure path and
// tests: the actual installed target (located from the executable, never a
// caller path) must verify layout AND codesign integrity, and the installed
// runtime must have a qualified identity. Unverified keeps the
// journal and the `app_install_incomplete` recovery state.
#[cfg(not(target_os = "windows"))]
fn previous_installation_is_usable(
    executable: &std::path::Path,
    bundled: Option<&Value>,
    installed: Option<&Value>,
) -> bool {
    crate::update_backup::installed_bundle_verifies(executable)
        && bundled.is_some()
        && installed.is_some()
}

// Recovery classification for a failed app replacement: only a verified
// previous App may discard the journal and carry the safe-restart promise;
// an unverified failure keeps the journal under the distinct incomplete code
// so the recovery panel keeps offering the verified backup rollback.
fn install_failure_recovery(previous_app_usable: bool) -> (&'static str, bool) {
    if previous_app_usable {
        ("app_install_failed", true)
    } else {
        ("app_install_incomplete", false)
    }
}

// The final install-failure state must fold in the journal effect: a usable
// previous App earns the safe-restart `app_install_failed` state only when the
// stale continuation journal is absent after the effect (removed or already
// absent). A failed discard keeps the journal, so the journal-preserving
// recovery state applies instead.
fn install_failure_state(
    previous_app_usable: bool,
    journal_applies: bool,
    journal_discarded: Result<bool, String>,
) -> &'static str {
    let (code, may_discard_journal) = install_failure_recovery(previous_app_usable);
    if !may_discard_journal || !journal_applies {
        return code;
    }
    match journal_discarded {
        Ok(_) => code,
        Err(_) => "app_install_incomplete",
    }
}

// The continuation journal exists only where a staged App replacement can
// leave one behind (macOS). The Windows installer never starts unless the
// pinned plugin's launch succeeded, so a journal filesystem error there
// cannot describe the installed App and must not reclassify a verified safe
// restart.
fn platform_uses_install_journal() -> bool {
    cfg!(target_os = "macos")
}

// Own the complete install-failure decision at one testable boundary. The
// public diagnostic reports whether this call removed a file; safe restart is
// a separate invariant and also accepts an already-absent journal.
fn finalize_install_failure(
    state: &Maintenance,
    previous_app_usable: bool,
    journal_applies: bool,
    discard_journal: impl FnOnce() -> Result<bool, String>,
) -> &'static str {
    let (code, may_discard_journal) = install_failure_recovery(previous_app_usable);
    if !may_discard_journal {
        state
            .incomplete_app_installation
            .store(true, Ordering::Release);
        return code;
    }
    // A platform without the staged-replacement journal must not attempt the
    // effect at all; the classification below already ignores it.
    let journal_result = if journal_applies {
        discard_journal()
    } else {
        Ok(false)
    };
    let journal_removed = journal_result.as_ref().is_ok_and(|removed| *removed);
    state
        .install_journal_discarded
        .store(journal_removed, Ordering::Release);
    let code = install_failure_state(previous_app_usable, journal_applies, journal_result);
    state
        .incomplete_app_installation
        .store(code == "app_install_incomplete", Ordering::Release);
    code
}

// A runtime state that already published its own phase must not be relabelled
// by the supervisor's generic error publication: the boot surface renders the
// repair guidance and the operator decision by their own rules.
fn runtime_state_publishes_own_phase(error: &str) -> bool {
    matches!(
        error,
        "runtime_setup_required" | "runtime_pairing_required" | "runtime_identity_unavailable"
    )
}

// Reopening a workspace can use a verified same-version service without an
// install, provider restart or network ancestry lookup.
fn ready_installer_default(
    cached: &crate::services::SelectedRuntime,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
) -> Option<crate::services::SelectedRuntime> {
    use crate::services::{
        discovered_loopx_executables, runtime_identity_for_executable, runtime_ready,
        SelectedRuntime,
    };
    let old = cached.identity.as_ref()?;
    let executable = discovered_loopx_executables().into_iter().next()?;
    if executable == cached.executable {
        return None;
    }
    let identity = runtime_identity_for_executable(&executable)?;
    if old["package_version"].as_str()? != identity["package_version"].as_str()?
        || !crate::runtime_selection::same_release_installation(
            &cached.executable,
            old,
            &executable,
            &identity,
        )
    {
        return None;
    }
    let candidate = SelectedRuntime {
        executable,
        identity: Some(identity),
    };
    runtime_ready(&candidate, endpoints).then_some(candidate)
}

fn resume_runtime(
    app: &AppHandle,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
) -> Result<crate::services::SelectedRuntime, String> {
    use crate::runtime_ancestry::compare_official_commits;
    use crate::runtime_selection::{
        is_private_runtime, prefer_current_bundle, prefer_discovered_runtime,
        same_release_installation, should_adopt_default_cli, Selection,
    };
    let mut selection = crate::runtime_selection::selected(app)?;
    let mut installed = crate::services::runtime_identity_for_executable(&selection.executable);
    if cfg!(dev) || !cfg!(target_os = "macos") {
        return Ok(crate::services::SelectedRuntime {
            executable: selection.executable,
            identity: installed,
        });
    }
    let state = app.state::<Maintenance>();
    let _guard = state.acquire()?;
    let private_executable = bundled_runtime::private_executable(app)?;
    let current = crate::services::SelectedRuntime {
        executable: selection.executable.clone(),
        identity: installed.clone(),
    };
    // Opening an existing workspace must not require a different CLI's
    // provider/account environment to replace healthy managed services. A
    // terminal upgrade still owes its frozen target; private QA and explicit
    // developer pins retain their existing route. Probe before ancestry/network
    // discovery, and let ServiceSet recheck before handing over the window.
    if !selection.environment_override
        && !endpoints.isolated
        && !state.upgrade_request.get().is_some_and(Option::is_some)
    {
        let ready = if crate::services::runtime_ready(&current, endpoints) {
            Some(current.clone())
        } else if selection.explicit {
            ready_installer_default(&current, endpoints)
        } else {
            None
        };
        if let Some(ready) = ready {
            state.separately_managed_runtime.store(
                !is_private_runtime(&ready.executable, &private_executable),
                Ordering::Release,
            );
            return Ok(ready);
        }
    }
    let bundled = match bundled_runtime::identity(app) {
        Ok(identity) => identity,
        Err(ref error) if error == "runtime_bundle_missing" && installed.is_some() => {
            // Thin local macOS installations built by scripts/install-local.sh
            // ship without an embedded 95MB runtime tarball and intentionally
            // reuse the machine's verified installed `loopx` CLI.
            state.separately_managed_runtime.store(
                !is_private_runtime(&selection.executable, &private_executable),
                Ordering::Release,
            );
            return Ok(current);
        }
        Err(error) => return Err(error),
    };
    let candidate =
        crate::runtime_selection::bundled_runtime_candidate(app.package_info(), &bundled)?;
    // Only a launch-time developer override pins a runtime. Ordinary launches
    // reconcile discovery, a previous choice, and the App-owned installation.
    if !selection.environment_override {
        let mut candidates = crate::services::discovered_loopx_executables();
        let default_executable = candidates.first().cloned();
        let cli_upgrade_in_progress = state.upgrade_request.get().is_some_and(Option::is_some);
        candidates.push(private_executable.to_string_lossy().into_owned());
        for executable in candidates {
            if executable == selection.executable {
                continue;
            }
            if let Some(identity) = crate::services::runtime_identity_for_executable(&executable) {
                let replace = installed.as_ref().is_none_or(|current| {
                    let current_is_private =
                        is_private_runtime(&selection.executable, &private_executable);
                    if is_private_runtime(&executable, &private_executable)
                        && identity["source_revision"] == bundled["source_revision"]
                    {
                        prefer_current_bundle(
                            app.package_info(),
                            current,
                            &identity,
                            current_is_private,
                            compare_official_commits,
                        )
                    } else {
                        let is_default = default_executable.as_ref() == Some(&executable);
                        let same_install = is_default
                            && same_release_installation(
                                &selection.executable,
                                current,
                                &executable,
                                &identity,
                            );
                        let default_serves_managed = is_default
                            && current_is_private
                            && !endpoints.isolated
                            && crate::services::runtime_ready(
                                &crate::services::SelectedRuntime {
                                    executable: executable.clone(),
                                    identity: Some(identity.clone()),
                                },
                                endpoints,
                            );
                        prefer_discovered_runtime(
                            app.package_info(),
                            current,
                            &identity,
                            should_adopt_default_cli(
                                current_is_private,
                                same_install,
                                default_serves_managed,
                                is_default && cli_upgrade_in_progress,
                            ),
                            compare_official_commits,
                        )
                    }
                });
                if replace {
                    selection = Selection {
                        executable,
                        explicit: false,
                        environment_override: false,
                    };
                    installed = Some(identity);
                }
            }
        }
    }
    if selection.environment_override && installed.is_none() {
        state.publish(
            "runtime_required",
            json!({"code":"runtime_identity_unavailable", "bundled_repair_available":false}),
        );
        return Err("runtime_identity_unavailable".into());
    }
    let newer_bundle = installed.as_ref().is_none_or(|current| {
        prefer_current_bundle(
            app.package_info(),
            current,
            &candidate,
            is_private_runtime(&selection.executable, &private_executable),
            compare_official_commits,
        )
    });
    if newer_bundle && !selection.environment_override {
        let mut prepared = None;
        let result = state.prepare_runtime(Instant::now(), || {
            prepared = Some(bundled_runtime::install_private(
                app,
                &selection.executable,
            )?);
            Ok(())
        });
        match result {
            Ok(()) => {
                selection = Selection {
                    executable: prepared.ok_or("runtime_install_failed")?,
                    explicit: false,
                    environment_override: false,
                };
                installed = crate::services::runtime_identity_for_executable(&selection.executable);
                if installed.is_none() {
                    return Err("runtime_identity_unavailable".into());
                }
            }
            Err(error) if installed.is_none() => return Err(error),
            // An optional upgrade must not strand an already usable runtime.
            Err(_) => {}
        }
    }
    if installed.is_none() {
        return Err("runtime_identity_unavailable".into());
    }
    // A previous bundled-install approval cannot silently downgrade a runtime
    // chosen by the automatic freshness rule. Private preparation promotes
    // only after qualification; interruption is retried normally.
    bundled_runtime::finish_legacy_journal(app)?;
    state.separately_managed_runtime.store(
        selection.environment_override
            || !is_private_runtime(&selection.executable, &private_executable),
        Ordering::Release,
    );
    Ok(crate::services::SelectedRuntime {
        executable: selection.executable,
        identity: installed,
    })
}

fn automatic_app_update(app: &AppHandle) {
    let state = app.state::<Maintenance>();
    if cfg!(dev)
        || !app_update_platform_supported()
        || app.config().identifier != "io.loopx.control-plane"
    {
        return;
    }
    let request = state.upgrade_request.get().and_then(Option::as_ref);
    let channel = if let Some(request) = request {
        request.channel.as_str()
    } else if app.package_info().version.pre.as_str().starts_with("main.") {
        "main"
    } else {
        "stable"
    };
    // A normal macOS open is not an update transaction. Even a cached
    // archive requires verification, replacement and restart; keep all of
    // that off the route to an already usable workspace. The existing panel
    // and terminal upgrade remain the explicit installation entrypoints.
    if request.is_none() && !cfg!(target_os = "windows") {
        return;
    }
    if state.automatic_update_checked.swap(true, Ordering::AcqRel) {
        return;
    }
    #[cfg(target_os = "macos")]
    if let Some(request) = request.filter(|request| request.target.is_some()) {
        let result = tauri::async_runtime::block_on(state.run_automatic_update(
            channel,
            async {
                // Both no-update and replacement processes use this frozen
                // candidate. A cache miss never falls back to network at boot.
                let prepared = request.prepared_target(
                    &app.package_info().version.to_string(),
                    updater_public_key(app)?,
                )?;
                if prepared.is_none() {
                    state.publish("up_to_date", json!({"channel":channel}));
                }
                Ok(prepared)
            },
            |prepared| async move {
                let target = prepared.version;
                let version = target.clone();
                install_verified_app(app, target, move || {
                    crate::macos_update::install_prepared(&version, &prepared.bytes)
                })
                .await?;
                Ok(())
            },
            || app.restart(),
        ));
        if let Err(error) = result {
            eprintln!("LoopX prepared terminal upgrade failed: {error}");
        }
        return;
    }
    // A CLI-requested upgrade is an explicit operation, not an ordinary open.
    // Preserve its requested channel and exact service-ready return contract.
    let result: Result<Option<()>, String> =
        tauri::async_runtime::block_on(state.run_automatic_update(
            channel,
            async {
                let url = endpoint(channel)?;
                // Keep the optional feed lookup on the startup path bounded.
                let checked = perform(
                    app,
                    "check",
                    channel,
                    url.clone(),
                    Duration::from_secs(if request.is_some() { 30 } else { 3 }),
                )
                .await?;
                Ok((checked["phase"] == "available").then_some(url))
            },
            |url| async move {
                perform(app, "apply", channel, url, Duration::from_secs(3)).await?;
                Ok(())
            },
            || app.restart(),
        ));
    if let Err(error) = result {
        eprintln!("LoopX automatic App update deferred: {error}");
    }
    // An unavailable feed/signature never certifies freshness or prevents use
    // of the installed App. Diagnostics retain the failed check.
}

#[cfg(target_os = "macos")]
async fn prepare_terminal_candidate(
    update: Option<Update>,
    current: &str,
    channel: &str,
    key: &str,
    automatic_root: &std::path::Path,
    request_root: &std::path::Path,
) -> Result<String, String> {
    let Some(update) = update else {
        return Ok(current.into());
    };
    let cached = crate::prepared_update::peek(automatic_root, current, channel, key)
        .ok()
        .flatten()
        .filter(|cached| cached.version == update.version && cached.signature == update.signature);
    let bytes = if let Some(cached) = cached {
        cached.bytes
    } else {
        download_update(&update, |_, _| {}).await?
    };
    crate::prepared_update::save(
        request_root,
        channel,
        &update.version,
        &update.signature,
        &bytes,
    )?;
    Ok(update.version)
}

// The installed App remains the signature/channel owner. This bounded helper
// has no window, single-instance callback or service lifecycle: the CLI waits
// for preparation before asking the existing window to quit.
#[cfg(target_os = "macos")]
pub fn prepare_terminal_upgrade(context: tauri::Context<tauri::Wry>) {
    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .setup(|app| {
            app.set_activation_policy(tauri::ActivationPolicy::Prohibited);
            let outcome = tauri::async_runtime::block_on(async {
                let handle = app.handle();
                let request = crate::upgrade_request::UpgradeRequest::from_args(
                    &std::env::args().collect::<Vec<_>>(),
                    handle
                        .path()
                        .app_local_data_dir()
                        .map_err(|_| "update_unavailable")?,
                    handle.package_info().version.to_string(),
                    Value::Null,
                )
                .ok_or("invalid_update_action")?;
                let channel = &request.channel;
                let update =
                    find_update(handle, channel, endpoint(channel)?, Duration::from_secs(30))
                        .await?;
                let target = prepare_terminal_candidate(
                    update,
                    &handle.package_info().version.to_string(),
                    channel,
                    updater_public_key(handle)?,
                    &prepared_directory(handle)?,
                    &request.preparation_directory(),
                )
                .await?;
                Ok::<_, String>(json!({"ok":true,"channel":channel,"target":target}))
            });
            let code = if outcome.is_ok() { 0 } else { 1 };
            println!(
                "{}",
                outcome.unwrap_or_else(|code| json!({"ok":false,"code":code}))
            );
            app.handle().exit(code);
            Ok(())
        })
        .run(context)
        .expect("native upgrade preparation");
}

pub fn start_background_update(app: &AppHandle) {
    let state = app.state::<Maintenance>();
    if cfg!(dev)
        || !cfg!(target_os = "macos")
        || app.config().identifier != "io.loopx.control-plane"
        || state.upgrade_request.get().is_some_and(Option::is_some)
    {
        return;
    }
    let Some(generation) = state.admit_background_update() else {
        return;
    };
    let handle = app.clone();
    let task = tauri::async_runtime::spawn(async move {
        let state = handle.state::<Maintenance>();
        let channel = if handle
            .package_info()
            .version
            .pre
            .as_str()
            .starts_with("main.")
        {
            "main"
        } else {
            "stable"
        };
        let result = state.run_background_update(generation, channel,
            async {
                find_update(&handle, channel, endpoint(channel)?, Duration::from_secs(30)).await
            },
            |update| async {
                let mut received = 0u64;
                let bytes = download_update(&update, |chunk, total| {
                    received += chunk as u64;
                    state.publish_background(generation, "downloading",
                        json!({"channel":channel,"version":update.version,"received":received,"total":total}));
                }).await?;
                let root = prepared_directory(&handle)?;
                let app = handle.clone();
                tauri::async_runtime::spawn_blocking(move || {
                    let state = app.state::<Maintenance>();
                    let background = state.background_update.lock().unwrap();
                    if background.generation != generation || state.busy.load(Ordering::Acquire) {
                        return Err("update_busy".into());
                    }
                    crate::prepared_update::save(&root, channel, &update.version, &update.signature, &bytes)?;
                    let details = json!({"channel":channel,"version":update.version,"prepared":true});
                    *state.pending.lock().unwrap() = Some((channel.into(), update));
                    Ok(details)
                }).await.map_err(|_| "update_download_or_signature_failed".to_string())?
            }
        ).await;
        if let Err(error) = result {
            eprintln!("LoopX background App update deferred: {error}");
        }
    });
    let mut background = state.background_update.lock().unwrap();
    if background.generation == generation {
        background.task = Some(task);
    } else {
        task.abort();
    }
}

pub fn start_services(
    app: &AppHandle,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
) -> Result<Option<crate::services::ServiceSet>, String> {
    app.state::<Maintenance>().upgrade_request.get_or_init(|| {
        let args = std::env::args().collect::<Vec<_>>();
        if !args
            .iter()
            .any(|arg| arg.starts_with("--loopx-upgrade-request="))
        {
            return None;
        }
        crate::upgrade_request::UpgradeRequest::from_args(
            &args,
            app.path().app_local_data_dir().ok()?,
            app.package_info().version.to_string(),
            bundled_runtime::identity(app).ok()?["source_revision"].clone(),
        )
    });
    app.state::<Maintenance>()
        .startup_started
        .get_or_init(Instant::now);
    automatic_app_update(app);
    let result = app.state::<Maintenance>().reconcile_services_for_port(
        Some(endpoints.port(crate::services::ServiceKind::Chat)),
        || {
        let runtime = match resume_runtime(app, endpoints) {
            Ok(runtime) => runtime,
            Err(error) => {
                // Runtime states publish the phase that explains them before they
                // return: a missing runtime is the repair guidance, and a different
                // installed runtime is the operator decision. Relabelling either as
                // a generic error would replace the surface that offers the next
                // step with a failure notice.
                if !runtime_state_publishes_own_phase(&error) {
                    app.state::<Maintenance>()
                        .publish("error", json!({"code":error}));
                }
                return Err(error);
            }
        };
        let connect_progress = |pending: &[crate::services::ServiceKind]| {
            let service = crate::services::ServiceKind::pending_label(pending);
            app.state::<Maintenance>()
                .publish("connecting", json!({"service":service}));
        };
        match crate::services::ServiceSet::start(&runtime, endpoints, connect_progress) {
            Ok(services) => Ok(services),
            Err(error)
                if crate::services::terminal_service_error(&error.to_string())
                    && endpoints.surface
                        == crate::service_endpoints::WorkspaceSurface::Workbench =>
            {
                let prepared = if let Some(existing) = bundled_runtime::prepared_workbench_dir(app)
                {
                    Some(existing)
                } else if bundled_runtime::repair_resources_available(app) {
                    app.state::<Maintenance>()
                        .publish("installing_runtime", json!({"component":"workbench"}));
                    match bundled_runtime::prepare_bundled_workbench(app, &runtime.executable) {
                        Ok(dir) => Some(dir),
                        Err(prepare_error) => return Err(prepare_error),
                    }
                } else {
                    None
                };
                if let Some(workbench_dir) = prepared {
                    crate::services::ServiceSet::start_with_workbench(
                        &runtime,
                        endpoints,
                        Some(&workbench_dir),
                        connect_progress,
                    )
                    .map_err(|e| e.to_string())
                } else {
                    Err(error.to_string())
                }
            }
            Err(error) => Err(error.to_string()),
        }
    });
    if let Ok(Some(services)) = &result {
        if services.chat_deferred() {
            app.state::<Maintenance>()
                .service_retry
                .lock()
                .unwrap()
                .failed(Instant::now(), "chat_work_pending");
        } else {
            record_connected_runtime(app, services);
        }
    }
    result
}

fn record_connected_runtime(app: &AppHandle, services: &crate::services::ServiceSet) {
    // Discovery is not adoption. Failed starts must preserve the previous
    // usable choice; an ephemeral developer pin must not become a default.
    if !std::env::var("LOOPX_BIN").is_ok_and(|value| !value.trim().is_empty()) {
        let selection = crate::runtime_selection::Selection {
            executable: services.runtime().executable.clone(),
            explicit: false,
            environment_override: false,
        };
        if let Err(error) = crate::runtime_selection::remember(app, &selection) {
            eprintln!("LoopX runtime preference was not saved: {error}");
        }
    }
    if let Some(Some(request)) = app.state::<Maintenance>().upgrade_request.get() {
        request.services_ready(services.runtime_identity());
    }
}

// The workspace has its own validated launch URL. Retry only Chat on the
// supervisor thread, outside the lifecycle lock, without replaying navigation.
pub fn retry_deferred_chat(
    app: &AppHandle,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
    runtime: &crate::services::SelectedRuntime,
    lifecycle: &crate::service_lifecycle::ServiceLifecycle,
) {
    let state = app.state::<Maintenance>();
    state.recover_connected(|| {
        if lifecycle.should_stop() || lifecycle.handoff_active() || reconnect_requested(app) {
            return;
        }
        if let Some(services) = state.retry_chat(Instant::now, || {
            crate::services::ServiceSet::start_chat(runtime, endpoints, |_| {})
                .map_err(|e| e.to_string())
        }) {
            if lifecycle.adopt(services).is_ok() {
                if let Some(connected) = lifecycle.services().as_ref() {
                    record_connected_runtime(app, connected);
                }
            }
        }
    });
}

impl Maintenance {
    fn retry_chat<T>(
        &self,
        now: impl Fn() -> Instant,
        connect: impl FnOnce() -> Result<T, String>,
    ) -> Option<T> {
        if !self
            .service_retry
            .lock()
            .unwrap()
            .remaining(now())
            .is_zero()
        {
            return None;
        }
        match connect() {
            Ok(services) => {
                *self.service_retry.lock().unwrap() = ServiceRetry::default();
                Some(services)
            }
            Err(error) => {
                let code = crate::services::activation_error_code(&error)
                    .unwrap_or("service_start_failed");
                self.service_retry.lock().unwrap().failed(now(), code);
                if code != "chat_work_pending" {
                    eprintln!("LoopX background Chat connection deferred: {code}");
                }
                None
            }
        }
    }
}

// Restore the runtime a released App-update handoff owes back. The pinned
// Windows installer returns an error only when its launch never happened, so
// the same runtime is started again in place: no phase is re-announced, and
// the failure snapshot keeps its place on screen.
pub fn restore_services_after_update_failure(
    app: &AppHandle,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
) -> Result<Option<crate::services::ServiceSet>, String> {
    let state = app.state::<Maintenance>();
    state.restore_services(|| {
        // Progress would replace the failure snapshot with "connecting"; this
        // start exists only to hand the live window its runtime back.
        let runtime = resume_runtime(app, endpoints)?;
        crate::services::ServiceSet::start(&runtime, endpoints, |_pending| {})
            .map_err(|error| error.to_string())
    })
}

pub fn reconnect_requested(app: &AppHandle) -> bool {
    app.state::<Maintenance>().snapshot.lock().unwrap()["phase"] == "connecting"
}

pub fn recover_services(
    app: &AppHandle,
    services: &mut crate::services::ServiceSet,
    endpoints: &crate::service_endpoints::ServiceEndpoints,
) {
    let result = app
        .state::<Maintenance>()
        .recover_connected(|| services.recover_exited(endpoints, Instant::now()));
    if let Some(Err(error)) = result {
        eprintln!("LoopX owned service recovery deferred: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn completed_manual_choice_prevents_a_delayed_background_start() {
        let state = std::sync::Arc::new(Maintenance::default());
        let (started_tx, started_rx) = std::sync::mpsc::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_state = state.clone();
        let worker = std::thread::spawn(move || {
            started_tx.send(()).unwrap();
            release_rx.recv_timeout(Duration::from_secs(5)).unwrap();
            worker_state.admit_background_update()
        });
        started_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        {
            let _manual = state.acquire().unwrap();
            state.cancel_background_update();
            state.publish("available", json!({"channel":"main","version":"1.1.0"}));
        }
        release_tx.send(()).unwrap();
        assert_eq!(worker.join().unwrap(), None);
        assert_eq!(state.status_snapshot()["details"]["channel"], "main");
    }

    #[test]
    fn manual_choice_invalidates_admitted_but_not_yet_started_background_io() {
        let state = Maintenance::default();
        let generation = state.admit_background_update().unwrap();
        assert_eq!(state.admit_background_update(), None);
        {
            let _manual = state.acquire().unwrap();
            state.cancel_background_update();
            state.publish("available", json!({"channel":"main","version":"1.1.0"}));
        }
        tauri::async_runtime::block_on(state.run_background_update(
            generation,
            "stable",
            async { panic!("cancelled startup must not query the feed") },
            |_: ()| async { panic!("cancelled startup must not prepare an update") },
        ))
        .unwrap();
        assert_eq!(state.status_snapshot()["details"]["channel"], "main");
        assert!(state.background_update.lock().unwrap().snapshot.is_null());
    }

    #[test]
    fn busy_background_admission_preserves_the_later_startup_attempt() {
        let state = Maintenance::default();
        {
            let _busy = state.acquire().unwrap();
            assert_eq!(state.admit_background_update(), None);
        }
        assert!(state.admit_background_update().is_some());
        assert_eq!(state.admit_background_update(), None);
    }

    #[test]
    fn blocked_background_io_cannot_hold_service_recovery_or_manual_admission() {
        for block_check in [true, false] {
            let state = std::sync::Arc::new(Maintenance::default());
            assert_eq!(state.reconcile_services(|| Ok(1)).unwrap(), Some(1));
            let (started_tx, started_rx) = std::sync::mpsc::channel();
            let (release_tx, release_rx) = std::sync::mpsc::channel();
            let worker_state = state.clone();
            let worker = std::thread::spawn(move || {
                let (check_release, prepare_release) = if block_check {
                    (Some(release_rx), None)
                } else {
                    (None, Some(release_rx))
                };
                let prepare_started = started_tx.clone();
                tauri::async_runtime::block_on(worker_state.run_background_update(
                    0,
                    "stable",
                    async move {
                        if let Some(release) = check_release {
                            started_tx.send(()).unwrap();
                            release.recv_timeout(Duration::from_secs(5)).unwrap();
                        }
                        Ok(Some(()))
                    },
                    |_| async move {
                        if let Some(release) = prepare_release {
                            prepare_started.send(()).unwrap();
                            release.recv_timeout(Duration::from_secs(5)).unwrap();
                        }
                        Ok(json!({"channel":"stable","prepared":true}))
                    },
                ))
                .unwrap();
            });
            started_rx.recv_timeout(Duration::from_secs(5)).unwrap();
            // These operations must complete while the network future is
            // still held, rather than relying on a wall-clock speed threshold.
            assert_eq!(state.recover_connected(|| 2), Some(2));
            assert_eq!(state.reconcile_services(|| Ok(3)).unwrap(), Some(3));
            {
                let _manual = state.acquire().unwrap();
                let _supervision = state
                    .supervision
                    .try_lock()
                    .expect("background owns no supervisor lock");
                state.cancel_background_update();
                state.publish(
                    "available",
                    json!({"channel":"main","version":"new manual choice"}),
                );
            }
            release_tx.send(()).unwrap();
            worker.join().unwrap();
            assert_eq!(state.status_snapshot()["details"]["channel"], "main");
            assert!(!state.status_snapshot()["details"]["prepared"]
                .as_bool()
                .unwrap_or(false));
        }
    }

    #[test]
    fn prepared_background_update_is_visible_without_becoming_a_service_gate() {
        let state = Maintenance::default();
        state.reconcile_services(|| Ok(())).unwrap();
        tauri::async_runtime::block_on(state.run_background_update(
            0,
            "stable",
            async { Ok(Some(())) },
            |_| async { Ok(json!({"channel":"stable","version":"1.1.0","prepared":true})) },
        ))
        .unwrap();
        assert_eq!(state.status_snapshot()["phase"], "available");
        assert_eq!(state.status_snapshot()["details"]["background"], true);
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
        assert_eq!(state.reconcile_services(|| Ok(4)).unwrap(), Some(4));
        assert_eq!(state.recover_connected(|| 5), Some(5));
    }

    #[test]
    fn background_failure_retains_evidence_but_not_a_runtime_failure_latch() {
        let state = Maintenance::default();
        state.reconcile_services(|| Ok(())).unwrap();
        let result = tauri::async_runtime::block_on(state.run_background_update(
            0,
            "stable",
            async { Err::<Option<()>, String>("update_download_or_signature_failed".into()) },
            |_| async { panic!("failed check cannot prepare an update") },
        ));
        assert!(result.is_err());
        assert_eq!(
            state.last_failure.lock().unwrap()["details"]["code"],
            "update_download_or_signature_failed"
        );
        assert!(!state.manual_failure_pending.load(Ordering::Acquire));
        assert_eq!(state.reconcile_services(|| Ok(6)).unwrap(), Some(6));
        assert_eq!(state.recover_connected(|| 7), Some(7));
    }

    fn finish_queued_manual_after_automatic_failure(
        manual: impl FnOnce(&Maintenance) + Send + 'static,
    ) -> std::sync::Arc<Maintenance> {
        let state = std::sync::Arc::new(Maintenance::default());
        let (automatic_started_tx, automatic_started_rx) = std::sync::mpsc::channel();
        let (manual_admitted_tx, manual_admitted_rx) = std::sync::mpsc::channel();
        let (release_automatic_tx, release_automatic_rx) = std::sync::mpsc::channel();
        let automatic_state = std::sync::Arc::clone(&state);
        let automatic = std::thread::spawn(move || {
            tauri::async_runtime::block_on(automatic_state.run_automatic_update(
                "stable",
                async move {
                    automatic_started_tx.send(()).unwrap();
                    release_automatic_rx
                        .recv_timeout(Duration::from_secs(3))
                        .unwrap();
                    Err::<Option<()>, String>("update_check_failed".into())
                },
                |_| async { Ok(()) },
                || {},
            ))
            .unwrap_err()
        });
        automatic_started_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();

        let manual_state = std::sync::Arc::clone(&state);
        let explicit = std::thread::spawn(move || {
            let _manual = manual_state.acquire().unwrap();
            manual_admitted_tx.send(()).unwrap();
            tauri::async_runtime::block_on(async {
                let _supervision = manual_state.supervision.lock().await;
                manual(&manual_state);
            });
        });
        manual_admitted_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();
        release_automatic_tx.send(()).unwrap();

        assert_eq!(automatic.join().unwrap(), "update_check_failed");
        explicit.join().unwrap();
        state
    }

    #[test]
    fn automatic_preparation_is_bounded_and_recovery_reuses_the_supervisor() {
        let state = Maintenance::default();
        let now = Instant::now();
        assert!(state
            .reconcile_services(
                || state.prepare_runtime(now, || Err("runtime_install_exit_1".into()))
            )
            .is_err());
        assert!(state.acquire().is_ok());
        assert!(state
            .prepare_runtime(now + Duration::from_secs(2), || panic!("backoff"))
            .is_err());
        assert_eq!(
            state.snapshot.lock().unwrap()["details"]["code"],
            "runtime_install_exit_1"
        );
        assert_eq!(
            state
                .reconcile_services(
                    || state.prepare_runtime(now + Duration::from_secs(31), || Ok(()))
                )
                .unwrap(),
            Some(())
        );
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
        for seconds in [62, 93, 124] {
            assert!(state
                .prepare_runtime(now + Duration::from_secs(seconds), || Err(
                    "runtime_install_exit_1".into()
                ))
                .is_err());
        }
        assert!(state
            .prepare_runtime(now + Duration::from_secs(1000), || panic!(
                "budget exhausted"
            ))
            .is_err());
        assert_eq!(
            state.reconcile_services(|| Ok(())).unwrap(),
            Some(()),
            "an externally repaired usable runtime needs no new install"
        );
    }
    #[test]
    fn startup_clock_survives_status_reads_and_repeated_phase_publication() {
        let state = Maintenance::default();
        assert!(state.startup_timing()["elapsed_ms"].is_null());
        state
            .startup_started
            .set(Instant::now() - Duration::from_secs(35))
            .unwrap();
        state.publish("installing_runtime", json!({}));
        let first = *state.phase_started.lock().unwrap();
        state.publish("installing_runtime", json!({}));
        assert_eq!(*state.phase_started.lock().unwrap(), first);
        assert!(state.startup_timing()["elapsed_ms"].as_u64().unwrap() >= 35000);
        state.publish("connecting", json!({"service":"chat"}));
        assert!(state.phase_started.lock().unwrap().unwrap() >= first.unwrap());
        assert!(state.startup_timing()["elapsed_ms"].as_u64().unwrap() >= 35000);
    }
    #[test]
    fn diagnostics_retain_failure_after_successful_update_check() {
        let state = Maintenance::default();
        let failure = state.publish("error", json!({"code":"runtime_install_exit_23"}));
        state.publish("checking", json!({}));
        state.publish("up_to_date", json!({}));
        assert_eq!(*state.last_failure.lock().unwrap(), failure);
        let next = state.publish("runtime_required", json!({"code":"runtime_setup_required"}));
        assert_eq!(*state.last_failure.lock().unwrap(), next);
    }
    #[test]
    fn check_failures_preserve_actionable_categories_without_diagnostics() {
        use tauri_plugin_updater::Error;
        assert_eq!(
            check_error(Error::ReleaseNotFound),
            "update_feed_unavailable"
        );
        assert_eq!(
            check_error(Error::TargetNotFound("private-target".into())),
            "update_platform_unavailable"
        );
        assert_eq!(
            check_error(Error::Network("private-diagnostic".into())),
            "update_check_failed"
        );
        let invalid = serde_json::from_str::<Value>("invalid").unwrap_err();
        assert_eq!(
            check_error(Error::Serialization(invalid)),
            "update_feed_invalid"
        );
    }
    #[test]
    fn transaction_is_singleflight_and_released_on_unwind() {
        let state = Maintenance::default();
        let guard = state.acquire().unwrap();
        assert!(state.acquire().is_err());
        drop(guard);
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = state.acquire().unwrap();
            panic!("simulated task failure");
        }));
        assert!(state.acquire().is_ok());
    }

    #[test]
    fn queued_manual_success_supersedes_automatic_failure() {
        let state = finish_queued_manual_after_automatic_failure(|state| {
            state.manual_failure_pending.store(false, Ordering::Release);
            state.publish("available", json!({"version":"1.3.1"}));
        });

        assert_eq!(state.snapshot.lock().unwrap()["phase"], "available");
        assert_eq!(
            state.last_failure.lock().unwrap()["details"]["code"],
            "update_check_failed"
        );
        assert!(!state.manual_failure_pending.load(Ordering::Acquire));
    }

    #[test]
    fn queued_manual_failure_supersedes_automatic_failure() {
        let state = finish_queued_manual_after_automatic_failure(|state| {
            state.manual_failure_pending.store(false, Ordering::Release);
            state.publish_manual_failure("runtime_install_exit_23", "stable");
        });

        assert_eq!(
            state.snapshot.lock().unwrap()["details"]["code"],
            "runtime_install_exit_23"
        );
        assert_eq!(
            state.last_failure.lock().unwrap()["details"]["code"],
            "runtime_install_exit_23"
        );
        assert!(state.manual_failure_pending.load(Ordering::Acquire));
    }

    #[test]
    fn automatic_failure_is_published_before_supervision_is_released() {
        let state = Maintenance::default();
        let error = tauri::async_runtime::block_on(state.run_automatic_update(
            "stable",
            async { Err::<Option<()>, String>("update_check_failed".into()) },
            |_| async { Ok(()) },
            || {},
        ))
        .unwrap_err();

        assert_eq!(error, "update_check_failed");
        assert_eq!(
            state.snapshot.lock().unwrap()["details"]["code"],
            "update_check_failed"
        );
    }

    #[test]
    fn requested_update_failure_keeps_its_recovery_boundary() {
        for (usable, discard_ok) in [(true, true), (false, true), (true, false)] {
            let state = Maintenance::default();
            let code =
                finalize_install_failure(&state, usable, platform_uses_install_journal(), || {
                    if discard_ok {
                        Ok(true)
                    } else {
                        Err("update_state_unavailable".into())
                    }
                });
            let result = tauri::async_runtime::block_on(state.run_automatic_update(
                "stable",
                async { Err::<Option<()>, String>(code.into()) },
                |_| async { panic!("rejected update cannot apply") },
                || panic!("rejected update cannot restart"),
            ));
            assert_eq!(result.unwrap_err(), code);
            assert_eq!(state.last_failure.lock().unwrap()["details"]["code"], code);
            assert_eq!(state.status_snapshot()["phase"], "error");
            if usable && (discard_ok || !platform_uses_install_journal()) {
                assert_eq!(
                    state.last_failure.lock().unwrap()["details"]["journal_discarded"],
                    platform_uses_install_journal()
                );
            }
        }
    }

    #[test]
    fn requested_update_signature_and_unknown_failures_remain_visible() {
        for (code, phase) in [
            ("update_download_or_signature_failed", "error"),
            ("backup_failed", "error"),
        ] {
            let state = Maintenance::default();
            let error = tauri::async_runtime::block_on(state.run_automatic_update(
                "stable",
                async { Err::<Option<()>, String>(code.into()) },
                |_| async { panic!("rejected cache cannot install") },
                || panic!("rejected cache cannot restart"),
            ))
            .unwrap_err();
            assert_eq!(error, code);
            assert_eq!(state.status_snapshot()["phase"], phase);
            assert_eq!(state.last_failure.lock().unwrap()["details"]["code"], code);
        }
    }

    #[test]
    fn automatic_update_yields_to_an_admitted_manual_action() {
        let state = Maintenance::default();
        let _manual = state.acquire().unwrap();
        let ran = std::cell::Cell::new(false);
        let result = tauri::async_runtime::block_on(state.run_automatic_update(
            "stable",
            async {
                ran.set(true);
                Ok(None::<()>)
            },
            |_| async { Ok(()) },
            || {},
        ))
        .unwrap();
        assert!(result.is_none());
        assert!(!ran.get(), "automatic update must yield to explicit work");
    }

    #[test]
    fn queued_manual_before_available_update_preempts_automatic_install() {
        let state = std::sync::Arc::new(Maintenance::default());
        let applied = std::sync::Arc::new(AtomicBool::new(false));
        let restarted = std::sync::Arc::new(AtomicBool::new(false));
        let (check_started_tx, check_started_rx) = std::sync::mpsc::channel();
        let (release_check_tx, release_check_rx) = std::sync::mpsc::channel();
        let automatic_state = std::sync::Arc::clone(&state);
        let automatic_applied = std::sync::Arc::clone(&applied);
        let automatic_restarted = std::sync::Arc::clone(&restarted);
        let automatic = std::thread::spawn(move || {
            tauri::async_runtime::block_on(automatic_state.run_automatic_update(
                "stable",
                async move {
                    check_started_tx.send(()).unwrap();
                    release_check_rx
                        .recv_timeout(Duration::from_secs(3))
                        .unwrap();
                    Ok(Some(()))
                },
                move |_| async move {
                    automatic_applied.store(true, Ordering::Release);
                    Ok(())
                },
                move || automatic_restarted.store(true, Ordering::Release),
            ))
            .unwrap()
        });
        check_started_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();

        let _manual = state.acquire().expect("manual request admitted");
        release_check_tx.send(()).unwrap();
        assert_eq!(automatic.join().unwrap(), Some(()));
        assert!(
            !applied.load(Ordering::Acquire),
            "an admitted manual request must run before automatic installation"
        );
        assert!(!restarted.load(Ordering::Acquire));
    }

    #[test]
    fn queued_manual_during_install_reads_restart_required_before_restart() {
        let state = std::sync::Arc::new(Maintenance::default());
        let restarted = std::sync::Arc::new(AtomicBool::new(false));
        let (install_started_tx, install_started_rx) = std::sync::mpsc::channel();
        let (release_install_tx, release_install_rx) = std::sync::mpsc::channel();
        let automatic_state = std::sync::Arc::clone(&state);
        let install_state = std::sync::Arc::clone(&state);
        let automatic_restarted = std::sync::Arc::clone(&restarted);
        let automatic = std::thread::spawn(move || {
            tauri::async_runtime::block_on(automatic_state.run_automatic_update(
                "stable",
                async { Ok(Some(())) },
                move |_| async move {
                    install_started_tx.send(()).unwrap();
                    release_install_rx
                        .recv_timeout(Duration::from_secs(3))
                        .unwrap();
                    install_state.complete_app_replacement(json!({"version":"1.3.1"}));
                    Ok(())
                },
                move || automatic_restarted.store(true, Ordering::Release),
            ))
            .unwrap()
        });
        install_started_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();

        let _manual = state.acquire().expect("manual request admitted");
        release_install_tx.send(()).unwrap();
        assert_eq!(automatic.join().unwrap(), Some(()));
        assert_eq!(state.status_snapshot()["phase"], "restart_required");
        tauri::async_runtime::block_on(async {
            let _supervision = state.supervision.lock().await;
            assert_eq!(
                allow_action(
                    state.snapshot.lock().unwrap()["phase"]
                        .as_str()
                        .unwrap_or("idle"),
                    "repair",
                ),
                Err("restart_required".into())
            );
        });
        assert!(
            !restarted.load(Ordering::Acquire),
            "automatic restart must not discard an admitted manual response"
        );
    }

    #[test]
    fn queued_manual_runs_after_automatic_check_finds_no_update() {
        let state = std::sync::Arc::new(Maintenance::default());
        let (check_started_tx, check_started_rx) = std::sync::mpsc::channel();
        let (release_check_tx, release_check_rx) = std::sync::mpsc::channel();
        let automatic_state = std::sync::Arc::clone(&state);
        let check_state = std::sync::Arc::clone(&state);
        let automatic = std::thread::spawn(move || {
            tauri::async_runtime::block_on(automatic_state.run_automatic_update(
                "stable",
                async move {
                    check_started_tx.send(()).unwrap();
                    release_check_rx
                        .recv_timeout(Duration::from_secs(3))
                        .unwrap();
                    check_state.publish("up_to_date", json!({"channel":"stable"}));
                    Ok(None::<()>)
                },
                |_| async { panic!("no update must not install") },
                || panic!("no update must not restart"),
            ))
            .unwrap()
        });
        check_started_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();

        let _manual = state.acquire().expect("manual request admitted");
        release_check_tx.send(()).unwrap();
        assert_eq!(automatic.join().unwrap(), Some(()));
        let manual_result = tauri::async_runtime::block_on(async {
            let _supervision = state.supervision.lock().await;
            allow_action(
                state.snapshot.lock().unwrap()["phase"]
                    .as_str()
                    .unwrap_or("idle"),
                "check",
            )?;
            Ok::<Value, String>(state.publish("available", json!({"version":"1.3.1"})))
        })
        .unwrap();
        assert_eq!(manual_result["phase"], "available");
        assert_eq!(state.status_snapshot(), manual_result);
    }

    #[test]
    fn queued_manual_result_supersedes_automatic_install_failure() {
        let state = std::sync::Arc::new(Maintenance::default());
        let (install_started_tx, install_started_rx) = std::sync::mpsc::channel();
        let (release_install_tx, release_install_rx) = std::sync::mpsc::channel();
        let automatic_state = std::sync::Arc::clone(&state);
        let automatic = std::thread::spawn(move || {
            tauri::async_runtime::block_on(automatic_state.run_automatic_update(
                "stable",
                async { Ok(Some(())) },
                move |_| async move {
                    install_started_tx.send(()).unwrap();
                    release_install_rx
                        .recv_timeout(Duration::from_secs(3))
                        .unwrap();
                    Err("app_install_failed".into())
                },
                || panic!("a failed install must not restart"),
            ))
            .unwrap_err()
        });
        install_started_rx
            .recv_timeout(Duration::from_secs(3))
            .unwrap();

        let _manual = state.acquire().expect("manual request admitted");
        release_install_tx.send(()).unwrap();
        assert_eq!(automatic.join().unwrap(), "app_install_failed");
        assert_eq!(
            state.last_failure.lock().unwrap()["details"]["code"],
            "app_install_failed"
        );
        let manual_result = tauri::async_runtime::block_on(async {
            let _supervision = state.supervision.lock().await;
            state.manual_failure_pending.store(false, Ordering::Release);
            state.publish("connecting", json!({}))
        });
        assert_eq!(manual_result["phase"], "connecting");
        assert_eq!(state.status_snapshot(), manual_result);
    }

    #[test]
    fn automatic_install_restarts_when_no_manual_request_is_pending() {
        let state = Maintenance::default();
        let restarted = AtomicBool::new(false);
        let result = tauri::async_runtime::block_on(state.run_automatic_update(
            "stable",
            async { Ok(Some(())) },
            |_| async {
                state.complete_app_replacement(json!({"version":"1.3.1"}));
                Ok(())
            },
            || {
                assert_eq!(
                    state.acquire().err().as_deref(),
                    Some("update_busy"),
                    "automatic restart reservation rejects a late manual request"
                );
                restarted.store(true, Ordering::Release);
            },
        ))
        .unwrap();

        assert_eq!(result, Some(()));
        assert!(restarted.load(Ordering::Acquire));
        assert_eq!(state.status_snapshot()["phase"], "restart_required");
        assert!(
            state.acquire().is_ok(),
            "test restart returned and released"
        );
    }

    #[test]
    fn replaced_app_requires_restart_before_another_transaction() {
        for action in ["check", "apply", "repair", "align_runtime", "rollback"] {
            assert!(allow_action("restart_required", action).is_err());
        }
        assert!(allow_action("restart_required", "restart").is_ok());
    }

    #[test]
    fn windows_keeps_the_signed_app_update_journey_without_macos_recovery_actions() {
        for platform in ["macos", "windows"] {
            for action in ["check", "apply", "forget_runtime_selection", "restart"] {
                assert!(
                    app_update_action_supported_on(platform, action),
                    "{platform} {action}"
                );
            }
        }
        for action in ["repair", "align_runtime", "rollback"] {
            assert!(
                app_update_action_supported_on("macos", action),
                "macos keeps {action}"
            );
            assert!(
                !app_update_action_supported_on("windows", action),
                "windows reports {action} as explicitly unavailable"
            );
        }
        assert!(app_update_action_supported("check"));
    }
    #[test]
    fn endpoints_are_closed_and_https() {
        assert_eq!(endpoint("main").unwrap().scheme(), "https");
        assert_eq!(endpoint("stable").unwrap().host_str(), Some("github.com"));
        assert!(endpoint("https://example.com").is_err());
        assert!(endpoint("main;whoami").is_err());
    }
    #[test]
    fn status_survives_webview_reload() {
        let state = Maintenance::default();
        state.publish("downloading", json!({"received":12,"total":24}));
        assert_eq!(state.snapshot.lock().unwrap()["details"]["received"], 12);
    }

    #[test]
    fn environment_telemetry_is_coarse_and_non_identifying() {
        let environment = compose_environment(
            Some("26.5".to_string()),
            "aarch64",
            false,
            (true, Some("3.9.6".to_string())),
            (false, None),
        );
        assert_eq!(environment["os_version"], "26.5");
        assert_eq!(environment["arch"], "aarch64");
        assert_eq!(environment["runtime_executable_found"], false);
        assert_eq!(environment["python3_found"], true);
        assert_eq!(environment["python3_version"], "3.9.6");
        assert_eq!(environment["node_found"], false);
        assert_eq!(environment["node_version"], Value::Null);
        // The fresh-Mac signature: no Homebrew/CLT python3 answers a version
        // probe, and the runtime executable has never been installed.
        let fresh = compose_environment(None, "aarch64", false, (false, None), (false, None));
        assert_eq!(fresh["os_version"], Value::Null);
        assert_eq!(fresh["python3_found"], false);
        assert_eq!(fresh["python3_version"], Value::Null);
        // The block carries only coarse diagnostic keys — no paths,
        // environment variables or free-form output can join it.
        let keys: Vec<&str> = environment
            .as_object()
            .expect("environment object")
            .keys()
            .map(String::as_str)
            .collect();
        assert_eq!(
            keys,
            [
                "arch",
                "node_found",
                "node_version",
                "os_version",
                "python3_found",
                "python3_version",
                "runtime_executable_found"
            ]
        );
    }

    #[test]
    fn environment_cache_serves_within_ttl_and_refreshes_after_it() {
        let now = Instant::now();
        let cached = Some((now, json!({"os_version":"26.5"})));
        assert!(environment_is_fresh(&cached, now + Duration::from_secs(29)));
        assert!(!environment_is_fresh(
            &cached,
            now + Duration::from_secs(30)
        ));
        assert!(!environment_is_fresh(&None, now));
    }

    #[test]
    fn service_failure_releases_recovery_and_later_success_is_ready() {
        let state = Maintenance::default();
        state.publish("connecting", json!({}));
        assert!(state
            .reconcile_services::<()>(|| Err("occupied port".into()))
            .is_err());
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "service_error");
        assert!(
            state.acquire().is_ok(),
            "recovery transaction must be available"
        );
        assert_eq!(state.reconcile_services(|| Ok(())).unwrap(), Some(()));
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
    }

    #[test]
    fn workspace_ready_does_not_finish_an_upgrade_or_replay_startup_on_chat_retry() {
        let state = Maintenance::default();
        let root = tempfile::tempdir().unwrap();
        let id = "a".repeat(32);
        let request = state
            .upgrade_request
            .get_or_init(|| {
                crate::upgrade_request::UpgradeRequest::from_args(
                    &[
                        format!("--loopx-upgrade-request={id}"),
                        "--loopx-upgrade-channel=main".into(),
                    ],
                    root.path().into(),
                    "1.0.0".into(),
                    json!("b".repeat(40)),
                )
            })
            .as_ref()
            .unwrap();
        state.publish("connecting", json!({}));
        state.reconcile_services(|| Ok(())).unwrap();
        let receipt = || -> Value {
            serde_json::from_slice(
                &std::fs::read(root.path().join("upgrades").join(format!("{id}.json"))).unwrap(),
            )
            .unwrap()
        };
        assert_eq!(receipt()["phase"], "connecting");
        let now = Instant::now();
        assert_eq!(
            state.retry_chat::<u8>(|| now, || Err("chat_work_pending".into())),
            None
        );
        assert_eq!(
            state.retry_chat::<u8>(
                || now + Duration::from_secs(1),
                || panic!("retry during cooldown")
            ),
            None
        );
        assert_eq!(
            state.retry_chat(|| now + Duration::from_secs(2), || Ok(1)),
            Some(1)
        );
        assert!(state.service_retry.lock().unwrap().next_attempt.is_none());
        assert_eq!(state.startup_snapshot()["phase"], "ready");
        assert_eq!(receipt()["phase"], "connecting");
        request.services_ready(Some(&json!({"release_id":"new"})));
        assert_eq!(receipt()["runtime_identity"]["release_id"], "new");
    }

    #[test]
    fn service_wait_keeps_only_the_coarse_activation_cause() {
        for code in [
            "chat_work_pending",
            "chat_state_unverified",
            "chat_service_unverified",
        ] {
            let state = Maintenance::default();
            assert!(state.reconcile_services::<()>(|| Err(code.into())).is_err());
            assert_eq!(state.snapshot.lock().unwrap()["details"]["code"], code);
            assert_eq!(state.reconcile_services(|| Ok(())).unwrap(), Some(()));
            assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
        }
        let state = Maintenance::default();
        assert!(state
            .reconcile_services::<()>(|| Err("private manager command".into()))
            .is_err());
        assert_eq!(
            state.snapshot.lock().unwrap()["details"]["code"],
            "service_start_failed"
        );
    }

    #[test]
    fn service_retry_cannot_race_maintenance_or_restart() {
        let state = Maintenance::default();
        let guard = state.acquire().unwrap();
        assert_eq!(
            state
                .reconcile_services::<()>(|| panic!("must not start"))
                .unwrap(),
            None
        );
        drop(guard);
        state.publish("restart_required", json!({}));
        assert_eq!(
            state
                .reconcile_services::<()>(|| panic!("must not start"))
                .unwrap(),
            None
        );
    }

    #[test]
    fn an_available_update_stays_actionable_until_explicit_recovery() {
        let state = Maintenance::default();
        let available = state.publish("available", json!({"version":"1.2.4"}));
        // A failed runtime must not erase the update the user just checked.
        // Repeated supervisor ticks are observations, not a new user action.
        for _ in 0..3 {
            assert_eq!(
                state
                    .reconcile_services::<()>(|| panic!("update choice is pending"))
                    .unwrap(),
                None
            );
            assert_eq!(*state.snapshot.lock().unwrap(), available);
        }
        assert!(
            state.acquire().is_ok(),
            "the Apply action remains available"
        );

        // Forget/Repair publishes connecting, so a deliberate recovery can
        // still resume the owning service supervisor in this same process.
        state.publish("connecting", json!({}));
        assert_eq!(state.reconcile_services(|| Ok(())).unwrap(), Some(()));
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
    }

    #[test]
    fn manual_recovery_failure_retains_its_diagnostics_until_retry() {
        let state = Maintenance::default();
        let failure = state.publish_manual_failure("backup_failed", "stable");
        for _ in 0..3 {
            assert_eq!(
                state
                    .reconcile_services::<()>(|| panic!("a failed manual action owns recovery"))
                    .unwrap(),
                None
            );
            assert_eq!(*state.snapshot.lock().unwrap(), failure);
            assert_eq!(*state.last_failure.lock().unwrap(), failure);
        }
        assert!(state.acquire().is_ok(), "same-window retry is available");

        // The accepted next user action releases the failure; a completed
        // rollback must keep Restart instead of resuming service probes.
        state.manual_failure_pending.store(false, Ordering::Release);
        state.publish("restart_required", json!({}));
        assert_eq!(
            state
                .reconcile_services::<()>(|| panic!("rollback awaits restart"))
                .unwrap(),
            None
        );
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "restart_required");
    }

    #[test]
    fn connected_child_recovery_preserves_update_failure_and_available_choice() {
        let state = Maintenance::default();
        let failure = state.publish_manual_failure("update_network_failed", "stable");
        assert_eq!(state.recover_connected(|| "recovered"), Some("recovered"));
        assert_eq!(state.status_snapshot(), failure);
        assert_eq!(*state.last_failure.lock().unwrap(), failure);
        assert!(state.manual_failure_pending.load(Ordering::Acquire));
        let available = state.publish("available", json!({"version":"1.4.2"}));
        assert_eq!(state.recover_connected(|| true), Some(true));
        assert_eq!(state.status_snapshot(), available);
    }

    #[test]
    fn connected_child_recovery_cannot_race_maintenance_or_restart_damaged_app() {
        let state = Maintenance::default();
        let manual = state.acquire().unwrap();
        assert_eq!(
            state.recover_connected(|| panic!("manual action owns supervision")),
            None::<()>
        );
        drop(manual);
        let automatic = state.supervision.try_lock().unwrap();
        assert_eq!(
            state.recover_connected(|| panic!("automatic action owns supervision")),
            None::<()>
        );
        drop(automatic);
        state.publish("restart_required", json!({}));
        assert_eq!(
            state.recover_connected(|| panic!("replacement requires restart")),
            None::<()>
        );
        state.publish("ready", json!({}));
        state
            .incomplete_app_installation
            .store(true, Ordering::Release);
        assert_eq!(
            state.recover_connected(|| panic!("damaged App must not restart services")),
            None::<()>
        );
    }

    #[test]
    fn completed_restore_retires_incomplete_installation_and_exposes_restart() {
        let state = Maintenance::default();
        finalize_install_failure(&state, false, platform_uses_install_journal(), || {
            panic!("unverified journal retained")
        });
        assert_eq!(
            state.status_snapshot()["details"]["code"],
            "app_install_incomplete"
        );
        // The successful verified restore uses this same transition. A stale
        // failure latch must not hide its Restart action from status polling.
        let restored = state.complete_app_replacement(json!({}));
        assert_eq!(restored["phase"], "restart_required");
        assert_eq!(state.status_snapshot(), restored);
        assert_eq!(
            state
                .reconcile_services::<()>(|| panic!("restart owns next action"))
                .unwrap(),
            None
        );
    }

    #[test]
    fn automatic_update_failure_does_not_prevent_installed_app_startup() {
        let state = Maintenance::default();
        state.publish_failure("update_feed_unavailable", "stable");
        assert_eq!(state.reconcile_services(|| Ok(())).unwrap(), Some(()));
        assert_eq!(state.snapshot.lock().unwrap()["phase"], "ready");
        assert_eq!(
            state.last_failure.lock().unwrap()["details"]["code"],
            "update_feed_unavailable"
        );
    }

    #[test]
    fn install_failures_report_journal_discard_exactly_once() {
        let state = Maintenance::default();
        state
            .install_journal_discarded
            .store(true, Ordering::Release);
        let failure = state.publish_failure("app_install_failed", "stable");
        assert_eq!(failure["details"]["journal_discarded"], true);
        // The diagnostics flag is consumed with the failure it describes.
        let repeat = state.publish_failure("app_install_failed", "stable");
        assert_eq!(repeat["details"]["journal_discarded"], false);
    }

    #[test]
    fn unrelated_failures_do_not_report_journal_discard() {
        let state = Maintenance::default();
        state
            .install_journal_discarded
            .store(true, Ordering::Release);
        let failure = state.publish_failure("update_network_failed", "stable");
        assert!(failure["details"].get("journal_discarded").is_none());
        // Unrelated failures leave the flag for the install failure that owns it.
        let install = state.publish_failure("app_install_failed", "stable");
        assert_eq!(install["details"]["journal_discarded"], true);
    }

    #[test]
    fn supervisor_keeps_the_phase_that_explains_a_runtime_state() {
        // Both runtime states publish their own phase before resume_runtime
        // returns. A generic error publication here would replace the repair
        // guidance or the operator decision with a failure notice -- the
        // decision would stop rendering its two choices entirely.
        for owned in ["runtime_setup_required", "runtime_pairing_required"] {
            assert!(runtime_state_publishes_own_phase(owned), "{owned}");
        }
        for relabelled in [
            "runtime_identity_mismatch",
            "runtime_install_exit_1",
            "runtime_install_timeout",
            "update_state_invalid",
            "service_start_failed",
        ] {
            assert!(
                !runtime_state_publishes_own_phase(relabelled),
                "{relabelled}"
            );
        }
    }

    #[test]
    fn port_occupied_error_preserves_port_and_recovers_after_backoff() {
        let state = Maintenance::default();
        let clock = std::cell::Cell::new(Instant::now());
        for delay in [2, 4, 8, 16, 32, 60, 60] {
            assert_eq!(
                state.reconcile_services_with_clock_and_port::<()>(
                    || clock.get(),
                    Some(8767),
                    || Err("service_port_occupied".into()),
                ),
                Err("service_port_occupied".into())
            );
            let snapshot = state.snapshot.lock().unwrap();
            assert_eq!(snapshot["phase"], "service_error");
            assert_eq!(snapshot["details"]["code"], "service_port_occupied");
            assert_eq!(snapshot["details"]["port"], 8767);
            assert_eq!(snapshot["details"]["retry_after_ms"], delay * 1000);
            assert!(!snapshot["details"]["show_runtime_recovery"]
                .as_bool()
                .unwrap_or(false));
            drop(snapshot);
            clock.set(clock.get() + Duration::from_secs(delay) - Duration::from_millis(1));
            assert!(state
                .reconcile_services_with_clock_and_port::<()>(
                    || clock.get(),
                    Some(8767),
                    || panic!("cooldown must not probe occupied port early"),
                )
                .unwrap()
                .is_none());
            clock.set(clock.get() + Duration::from_millis(1));
        }
        assert_eq!(
            state
                .reconcile_services_with_clock_and_port(|| clock.get(), Some(8767), || Ok(7))
                .unwrap(),
            Some(7)
        );
        assert_eq!(state.startup_snapshot()["phase"], "ready");
        assert!(state.service_retry.lock().unwrap().next_attempt.is_none());
    }

    #[test]
    fn failed_alignment_recovers_automatically_after_backoff() {
        for code in [
            "native_account_work_pending",
            "native_observer_provider_binding_required",
            "native_observer_provider_upgrade_required",
            "native_observer_requires_target_runtime",
            "service_runtime_alignment_unavailable",
            "service_runtime_route_unverified",
            "service_runtime_alignment_failed",
            "service_runtime_rollback_failed",
        ] {
            let state = Maintenance::default();
            let clock = std::cell::Cell::new(Instant::now());
            for delay in [2, 4, 8, 16, 32, 60, 60] {
                assert_eq!(
                    state.reconcile_services_with_clock::<()>(|| clock.get(), || Err(code.into())),
                    Err(code.into())
                );
                assert_eq!(state.snapshot.lock().unwrap()["details"]["code"], code);
                assert_eq!(
                    state.snapshot.lock().unwrap()["details"]["retry_after_ms"],
                    delay * 1000
                );
                assert_eq!(
                    state.snapshot.lock().unwrap()["details"]["show_runtime_recovery"]
                        .as_bool()
                        .unwrap_or(false),
                    delay > 2
                        && matches!(
                            code,
                            "service_runtime_alignment_unavailable"
                                | "service_runtime_route_unverified"
                        )
                );
                clock.set(clock.get() + Duration::from_secs(delay) - Duration::from_millis(1));
                assert!(state
                    .reconcile_services_with_clock::<()>(
                        || clock.get(),
                        || panic!("cooldown must not touch services")
                    )
                    .unwrap()
                    .is_none());
                clock.set(clock.get() + Duration::from_millis(1));
            }
            // No reconnect, reload or user action between failure and success.
            assert_eq!(
                state
                    .reconcile_services_with_clock(|| clock.get(), || Ok(42))
                    .unwrap(),
                Some(42)
            );
            assert_eq!(state.startup_snapshot()["phase"], "ready");
            assert!(state.service_retry.lock().unwrap().next_attempt.is_none());
        }
    }

    #[test]
    fn alternating_alignment_errors_preserve_backoff() {
        let state = Maintenance::default();
        let clock = std::cell::Cell::new(Instant::now());
        let unavailable = "service_runtime_alignment_unavailable";
        let unverified = "service_runtime_route_unverified";

        for (code, delay, show_recovery) in [
            (unavailable, 2, false),
            (unverified, 4, false),
            (unavailable, 8, false),
            (unverified, 16, false),
            (unverified, 32, true),
            (unavailable, 60, false),
            (unavailable, 60, true),
        ] {
            assert_eq!(
                state.reconcile_services_with_clock::<()>(|| clock.get(), || Err(code.into())),
                Err(code.into())
            );
            let snapshot = state.snapshot.lock().unwrap();
            assert_eq!(snapshot["details"]["retry_after_ms"], delay * 1000);
            assert_eq!(
                snapshot["details"]["show_runtime_recovery"]
                    .as_bool()
                    .unwrap_or(false),
                show_recovery
            );
            clock.set(clock.get() + Duration::from_secs(delay));
        }
    }

    #[test]
    fn recovery_cooldown_starts_after_attempt_and_keeps_update_gates() {
        let state = Maintenance::default();
        let clock = std::cell::Cell::new(Instant::now());
        assert!(state
            .reconcile_services_with_clock::<()>(
                || clock.get(),
                || {
                    clock.set(clock.get() + Duration::from_secs(70));
                    Err("service_runtime_alignment_failed".into())
                }
            )
            .is_err());
        assert!(state
            .reconcile_services_with_clock::<()>(
                || clock.get(),
                || panic!("no immediate retry after slow IO")
            )
            .unwrap()
            .is_none());
        clock.set(clock.get() + Duration::from_secs(2));
        for phase in ["available", "restart_required"] {
            state.publish(phase, json!({}));
            assert!(state
                .reconcile_services_with_clock::<()>(
                    || clock.get(),
                    || panic!("automatic recovery must preserve update admission")
                )
                .unwrap()
                .is_none());
        }
    }

    #[test]
    fn only_verified_previous_apps_keep_the_safe_restart_promise() {
        // Verified App bundle + pairing runtime: safe-restart class, journal
        // may be discarded.
        assert_eq!(install_failure_recovery(true), ("app_install_failed", true));
        // Unknown state (second rename failed, original location emptied, or
        // identity unavailable): keep the journal under the recovery code.
        assert_eq!(
            install_failure_recovery(false),
            ("app_install_incomplete", false)
        );
    }

    #[test]
    fn a_released_handoff_restores_the_runtime_without_overwriting_the_failure() {
        // The pinned Windows installer only exits this process after a
        // successful launch, so an install error returns in-process with the
        // handoff already released. The reclaimed runtime comes back while the
        // failure the operator is acting on stays the visible state.
        let state = Maintenance::default();
        state.publish_failure("app_install_failed", "main");
        let started = std::cell::Cell::new(false);
        let restored = state.restore_services(|| {
            started.set(true);
            Ok("owned services")
        });
        assert_eq!(restored.unwrap(), Some("owned services"));
        assert!(started.get());
        assert_eq!(
            state.status_snapshot()["phase"],
            "error",
            "the restore must not replace the failure snapshot"
        );
        assert_eq!(
            state.status_snapshot()["details"]["code"],
            "app_install_failed"
        );
    }

    #[test]
    fn a_restore_yields_to_an_admitted_explicit_action() {
        let state = Maintenance::default();
        let guard = state.acquire().unwrap();
        let started = std::cell::Cell::new(false);
        let deferred = state.restore_services(|| {
            started.set(true);
            Ok(())
        });
        assert_eq!(deferred.unwrap(), None);
        assert!(!started.get(), "a running transaction owns the runtime");
        drop(guard);
        assert_eq!(state.restore_services(|| Ok(())).unwrap(), Some(()));
    }

    #[test]
    fn partially_removed_app_keeps_the_journal_as_incomplete() {
        // Review round 3 counterexample, through the same boundary the
        // safe-restart predicate uses: the pinned macOS updater's failed
        // replacement leaves Info.plist (and the runtime identity) behind
        // while the executable is gone. The layout verification
        // failed_install_left_previous_app_usable reuses must reject this
        // bundle, so the failure classifies as app_install_incomplete and
        // the journal is retained for the verified-backup rollback.
        let dir = tempfile::tempdir().unwrap();
        let contents = dir.path().join("Partial.app/Contents");
        std::fs::create_dir_all(contents.join("MacOS")).unwrap();
        std::fs::write(contents.join("Info.plist"), "plist").unwrap();
        let executable = contents.join("MacOS/loopx-control-plane");
        std::fs::write(&executable, "binary").unwrap();
        assert!(crate::update_backup::app_bundle_at(&executable).is_ok());
        // The partial removal: executable deleted, Info.plist survives.
        std::fs::remove_file(&executable).unwrap();
        // The predicate's bundle term fails exactly as it would for the
        // running App's deleted binary, and the recovery classification
        // keeps the journal instead of promising a safe restart.
        let usable = crate::update_backup::app_bundle_at(&executable).is_ok();
        assert!(!usable);
        assert_eq!(
            install_failure_recovery(usable),
            ("app_install_incomplete", false)
        );
    }

    #[test]
    #[cfg(target_os = "macos")]
    fn safe_restart_requires_an_intact_app_and_a_qualified_runtime() {
        // Review round 4: drive the production safe-restart predicate
        // (previous_installation_is_usable — the same function the failed
        // install path calls) over a real ad-hoc signed synthetic
        // installation. Layout-only evidence accepted a bundle whose sealed
        // resource was deleted; the shared codesign gate must reject it, and
        // only a signature-intact installation with a qualified runtime may discard
        // the journal and carry the "可直接重启" (safe restart) promise.
        use crate::update_backup::signed_app_test_support as support;

        let dir = tempfile::tempdir().unwrap();
        let bundled = |revision: &str| json!({"source_revision": revision});

        // Complete signed installation + pairing runtime: safe restart, the
        // journal may be discarded.
        let intact = support::ad_hoc_signed_synthetic_app(dir.path(), "Intact.app");
        let usable = previous_installation_is_usable(
            &support::synthetic_executable(&intact),
            Some(&bundled("a")),
            Some(&bundled("a")),
        );
        assert!(usable);
        assert_eq!(
            install_failure_recovery(usable),
            ("app_install_failed", true)
        );

        // Missing sealed resource (executable + Info.plist intact): layout
        // passes, only the signature gate rejects. The journal is retained:
        // may_discard_journal stays false, so `perform` never reaches
        // discard_journal and the recovery panel keeps the rollback path.
        let sealed_missing = support::ad_hoc_signed_synthetic_app(dir.path(), "SealedMissing.app");
        std::fs::remove_file(sealed_missing.join("Contents/Resources/sealed-resource.txt"))
            .unwrap();
        let damaged = previous_installation_is_usable(
            &support::synthetic_executable(&sealed_missing),
            Some(&bundled("a")),
            Some(&bundled("a")),
        );
        assert!(!damaged);
        assert_eq!(
            install_failure_recovery(damaged),
            ("app_install_incomplete", false)
        );

        // A different qualified runtime is usable: automatic selection may
        // legitimately have selected a newer CLI than this App's snapshot.
        let different = previous_installation_is_usable(
            &support::synthetic_executable(&intact),
            Some(&bundled("a")),
            Some(&bundled("b")),
        );
        assert!(different);
        assert_eq!(
            install_failure_recovery(different),
            ("app_install_failed", true)
        );
        assert!(!previous_installation_is_usable(
            &support::synthetic_executable(&intact),
            Some(&bundled("a")),
            None,
        ));
    }
}

#[cfg(test)]
mod install_failure_state_tests {
    use super::{
        finalize_install_failure, install_failure_state, platform_uses_install_journal, Maintenance,
    };

    #[test]
    fn a_journal_error_only_reclassifies_where_the_journal_exists() {
        assert_eq!(
            install_failure_state(true, true, Err("journal_unavailable".into())),
            "app_install_incomplete"
        );
        assert_eq!(
            install_failure_state(true, false, Err("journal_unavailable".into())),
            "app_install_failed"
        );
        assert_eq!(
            install_failure_state(true, true, Ok(true)),
            "app_install_failed"
        );
        assert_eq!(
            install_failure_state(false, true, Ok(true)),
            "app_install_incomplete"
        );
    }

    #[test]
    fn a_journal_that_does_not_apply_is_neither_touched_nor_reclassified() {
        let state = Maintenance::default();
        let code = finalize_install_failure(&state, true, false, || {
            panic!("a platform without the staged-replacement journal must not touch it")
        });
        assert_eq!(code, "app_install_failed");
        assert!(!state
            .incomplete_app_installation
            .load(std::sync::atomic::Ordering::Acquire));
    }

    #[test]
    fn existing_journal_is_removed_before_safe_restart_is_reported() {
        let state = Maintenance::default();
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");
        std::fs::write(&journal, "{\"version\":\"1.2.3\"}").unwrap();

        let code = finalize_install_failure(&state, true, true, || {
            crate::bundled_runtime::discard_journal_at(&journal)
        });

        assert_eq!(code, "app_install_failed");
        assert!(!journal.exists(), "the journal must be absent on readback");
        let failure = state.publish_failure(code, "stable");
        assert_eq!(failure["details"]["journal_discarded"], true);
    }

    #[test]
    fn already_absent_journal_is_safe_but_not_reported_as_discarded() {
        let state = Maintenance::default();
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");

        let code = finalize_install_failure(&state, true, true, || {
            crate::bundled_runtime::discard_journal_at(&journal)
        });

        assert_eq!(code, "app_install_failed");
        assert!(!journal.exists(), "absence must remain durable");
        let failure = state.publish_failure(code, "stable");
        assert_eq!(failure["details"]["journal_discarded"], false);
    }

    #[test]
    fn failed_discard_keeps_the_journal_and_incomplete_state() {
        let state = Maintenance::default();
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");
        std::fs::create_dir(&journal).unwrap();

        let code = finalize_install_failure(&state, true, true, || {
            crate::bundled_runtime::discard_journal_at(&journal)
        });

        assert_eq!(code, "app_install_incomplete");
        state.publish("checking", serde_json::json!({}));
        assert_eq!(
            state
                .reconcile_services::<()>(|| panic!("an incomplete App cannot resume"))
                .unwrap(),
            None
        );
        assert!(
            journal.exists(),
            "the failed effect must preserve the journal"
        );
        let failure = state.publish_failure(code, "stable");
        assert!(
            failure["details"].get("journal_discarded").is_none(),
            "incomplete recovery must not claim a completed discard"
        );
    }

    #[test]
    fn unusable_app_keeps_recovery_state_without_touching_the_journal() {
        let state = Maintenance::default();
        let code = finalize_install_failure(&state, false, platform_uses_install_journal(), || {
            panic!("an unusable App must not discard recovery state")
        });
        assert_eq!(code, "app_install_incomplete");
    }
}
