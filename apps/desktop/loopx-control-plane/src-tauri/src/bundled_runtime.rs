//! Install only the runtime snapshot carried by the signature-verified App.
use command_group::CommandGroup;
use flate2::read::GzDecoder;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager};

pub fn identity(app: &AppHandle) -> Result<Value, String> {
    identity_at(
        &app.path()
            .resource_dir()
            .map_err(|_| "runtime_bundle_missing")?,
    )
}

fn identity_at(resources: &Path) -> Result<Value, String> {
    let path = resources.join("runtime/identity.json");
    parse_identity(&fs::read(path).map_err(|_| "runtime_bundle_missing")?)
}

pub(crate) fn parse_identity(bytes: &[u8]) -> Result<Value, String> {
    let value: Value = serde_json::from_slice(bytes).map_err(|_| "runtime_bundle_invalid")?;
    if value["schema_version"] != "desktop_runtime_bundle_v1"
        || !value["source_revision"]
            .as_str()
            .is_some_and(|v| v.len() == 40 && v.bytes().all(|c| c.is_ascii_hexdigit()))
    {
        return Err("runtime_bundle_invalid".into());
    }
    Ok(value)
}

// Availability describes inputs present now, not an integrity attestation.
// install_snapshot still verifies archive contents before running the installer.
// A failed App replacement can remove these resources while its process lives.
pub(crate) fn repair_resources_available(app: &AppHandle) -> bool {
    app.path()
        .resource_dir()
        .is_ok_and(|resources| repair_resources_available_at(&resources))
}

fn repair_resources_available_at(resources: &Path) -> bool {
    identity_at(resources).is_ok() && resources.join("runtime/runtime-source.tar.gz").is_file()
}

pub fn journal(app: &AppHandle) -> Result<std::path::PathBuf, String> {
    let dir = app
        .path()
        .app_local_data_dir()
        .map_err(|_| "update_state_unavailable")?;
    fs::create_dir_all(&dir).map_err(|_| "update_state_unavailable")?;
    Ok(dir.join("desktop-update.json"))
}

pub fn record_pending(app: &AppHandle, version: &str, channel: &str) -> Result<(), String> {
    let path = journal(app)?;
    let mut file = tempfile::NamedTempFile::new_in(path.parent().unwrap())
        .map_err(|_| "update_state_unavailable")?;
    use std::io::Write;
    file.write_all(
        json!({"version": version, "channel": channel})
            .to_string()
            .as_bytes(),
    )
    .map_err(|_| "update_state_unavailable")?;
    file.as_file()
        .sync_all()
        .map_err(|_| "update_state_unavailable")?;
    file.persist(path).map_err(|_| "update_state_unavailable")?;
    Ok(())
}

// Resolve old App-owned global-runtime journals without reviving their
// exact-revision downgrade policy. An incomplete App retains recovery.
pub(crate) fn finish_legacy_journal(app: &AppHandle) -> Result<(), String> {
    let path = journal(app)?;
    match resolve_journal(&path, &app.package_info().version.to_string())? {
        JournalResolution::Absent | JournalResolution::StaleDiscarded => Ok(()),
        JournalResolution::Approved => {
            let executable = std::env::current_exe().map_err(|_| "app_install_incomplete")?;
            if !crate::update_backup::installed_bundle_verifies(&executable) {
                return Err("app_install_incomplete".into());
            }
            discard_journal_at(&path).map(|_| ())
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum JournalResolution {
    Absent,
    Approved,
    StaleDiscarded,
}

// Path-level journal decision shared by the release startup entrance and the
// repair action, and directly testable without an AppHandle. Never install
// runtime code from an App other than the approved target.
fn resolve_journal(path: &Path, running_version: &str) -> Result<JournalResolution, String> {
    if !path.exists() {
        return Ok(JournalResolution::Absent);
    }
    let state: Value = serde_json::from_slice(&fs::read(path).map_err(|_| "update_state_invalid")?)
        .map_err(|_| "update_state_invalid")?;
    if state["version"] != running_version {
        // A journal naming a different version means the approved installation
        // never completed: the app update failed before replacing the app, or
        // the app was rolled back. Discard the stale journal instead of
        // locking the next start into the recovery panel -- and report it as
        // discarded so this start itself must clear the pairing gate the
        // no-journal entrance enforces; a deleted file alone proves nothing
        // about the runtime that is still on disk.
        discard_journal_at(path)?;
        return Ok(JournalResolution::StaleDiscarded);
    }
    Ok(JournalResolution::Approved)
}

/// Remove a journal that names a runtime the on-disk app never became. Used
/// when an app update fails after the journal was recorded: keeping it would
/// wedge the next start into the recovery panel for an update that never
/// shipped. Returns whether a journal file existed.
pub fn discard_journal(app: &AppHandle) -> Result<bool, String> {
    discard_journal_at(&journal(app)?)
}

pub(crate) fn discard_journal_at(path: &Path) -> Result<bool, String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err("update_state_unavailable".into()),
    }
}

pub(crate) fn private_executable(app: &AppHandle) -> Result<std::path::PathBuf, String> {
    Ok(app
        .path()
        .app_local_data_dir()
        .map_err(|_| "runtime_selection_unavailable")?
        .join("runtime")
        .join("bin")
        .join("loopx"))
}

pub(crate) fn install_private(
    app: &AppHandle,
    selected_executable: &str,
) -> Result<String, String> {
    let metadata = identity(app)?;
    let archive = app
        .path()
        .resource_dir()
        .map_err(|_| "runtime_bundle_missing")?
        .join("runtime/runtime-source.tar.gz");
    let bytes = fs::read(archive).map_err(|_| "runtime_bundle_missing")?;
    let executable = private_executable(app)?;
    let root = executable
        .parent()
        .and_then(Path::parent)
        .ok_or("runtime_selection_unavailable")?;
    install_snapshot(&bytes, &metadata, root, selected_executable)?;
    Ok(executable.to_string_lossy().into_owned())
}

fn workbench_built_ready(app_dir: &Path) -> bool {
    app_dir.join("packages/daemon/package.json").is_file()
        && app_dir.join("packages/daemon/dist/index.js").is_file()
        && app_dir
            .join("packages/daemon/dist/workbench-lifecycle.js")
            .is_file()
        && app_dir.join("packages/web/dist/index.html").is_file()
        && app_dir.join("node_modules").is_dir()
}

pub(crate) fn prepared_workbench_dir(app: &AppHandle) -> Option<std::path::PathBuf> {
    let metadata = identity(app).ok()?;
    let revision = metadata["source_revision"].as_str()?;
    let root = app.path().app_local_data_dir().ok()?.join("workbench");
    prepared_workbench_dir_at(&root, revision)
}

fn prepared_workbench_dir_at(root: &Path, revision: &str) -> Option<std::path::PathBuf> {
    let candidate = root.join("releases").join(revision).join("apps/workbench");
    workbench_built_ready(&candidate).then_some(candidate)
}

pub(crate) fn prepare_bundled_workbench(
    app: &AppHandle,
    selected_executable: &str,
) -> Result<std::path::PathBuf, String> {
    let metadata = identity(app)?;
    let archive = app
        .path()
        .resource_dir()
        .map_err(|_| "workbench_not_installed")?
        .join("runtime/runtime-source.tar.gz");
    let bytes = fs::read(archive).map_err(|_| "workbench_not_installed")?;
    let root = app
        .path()
        .app_local_data_dir()
        .map_err(|_| "runtime_selection_unavailable")?
        .join("workbench");
    let private_exec = private_executable(app)
        .ok()
        .map(|path| path.to_string_lossy().into_owned());
    prepare_bundled_workbench_at(
        &bytes,
        &metadata,
        &root,
        selected_executable,
        private_exec.as_deref(),
    )
}

fn prepare_bundled_workbench_at(
    bytes: &[u8],
    metadata: &Value,
    workbench_root: &Path,
    selected_executable: &str,
    private_executable: Option<&str>,
) -> Result<std::path::PathBuf, String> {
    let revision = metadata["source_revision"]
        .as_str()
        .ok_or("runtime_bundle_invalid")?;
    if let Some(existing) = prepared_workbench_dir_at(workbench_root, revision) {
        return Ok(existing);
    }
    let digest: String = Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    if digest != metadata["sha256"].as_str().unwrap_or("") {
        return Err("runtime_bundle_invalid".into());
    }
    let releases = workbench_root.join("releases");
    fs::create_dir_all(&releases).map_err(|_| "runtime_staging_failed")?;
    let staging = tempfile::Builder::new()
        .prefix(".workbench-candidate-")
        .tempdir_in(&releases)
        .map_err(|_| "runtime_staging_failed")?;
    extract(bytes, staging.path())?;
    let staged_app = staging.path().join("apps/workbench");
    let builder_script = staging.path().join("scripts/workbench_bundle.py");
    if !staged_app.join("package-lock.json").is_file() || !builder_script.is_file() {
        return Err("workbench_not_installed".into());
    }
    let previous = fs::read_dir(&releases).ok().and_then(|entries| {
        entries
            .flatten()
            .filter_map(|entry| {
                let name = entry.file_name();
                let name_str = name.to_str()?;
                if name_str.starts_with('.') || name_str == revision {
                    return None;
                }
                let candidate = entry.path().join("apps/workbench");
                workbench_built_ready(&candidate).then_some(candidate)
            })
            .next()
    });
    let managed_python = |executable: &str| {
        let executable = fs::canonicalize(executable).ok()?;
        let release = executable.parent()?.parent()?;
        let path = fs::read_to_string(release.join(".loopx-python")).ok()?;
        let trimmed = path.trim().to_string();
        (!trimmed.is_empty()).then_some(trimmed)
    };
    let python = managed_python(selected_executable)
        .or_else(|| private_executable.and_then(managed_python))
        .unwrap_or_else(|| {
            if cfg!(windows) {
                "python".to_string()
            } else {
                "python3".to_string()
            }
        });
    let mut command = Command::new(python);
    crate::services::configure_runtime_environment(&mut command);
    command.arg(&builder_script).arg(&staged_app);
    if let Some(prev) = previous {
        command.arg("--previous").arg(prev);
    }
    command
        .current_dir(staging.path())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(test)]
    command.stderr(Stdio::inherit());
    let mut child = command
        .group_spawn()
        .map_err(|_| "workbench_build_required")?;
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() || !workbench_built_ready(&staged_app) {
                    return Err("workbench_build_required".into());
                }
                break;
            }
            Ok(None) if started.elapsed() < Duration::from_secs(600) => {
                std::thread::sleep(Duration::from_millis(100));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("workbench_build_required".into());
            }
        }
    }
    let destination = releases.join(revision);
    if destination.exists() {
        let _ = fs::remove_dir_all(&destination);
    }
    let staged_root = staging.keep();
    if fs::rename(&staged_root, &destination).is_err() {
        let _ = fs::remove_dir_all(&staged_root);
        return Err("runtime_staging_failed".into());
    }
    let final_app = destination.join("apps/workbench");
    if workbench_built_ready(&final_app) {
        Ok(final_app)
    } else {
        Err("workbench_build_required".into())
    }
}

fn install_snapshot(
    bytes: &[u8],
    metadata: &Value,
    private_root: &Path,
    selected_executable: &str,
) -> Result<(), String> {
    let digest: String = Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    if digest != metadata["sha256"].as_str().unwrap_or("") {
        return Err("runtime_bundle_invalid".into());
    }
    let source = tempfile::tempdir().map_err(|_| "runtime_staging_failed")?;
    extract(bytes, source.path())?;
    #[cfg(not(windows))]
    let mut command = {
        let mut c = Command::new("bash");
        c.arg(source.path().join("scripts/install-local.sh"));
        c
    };
    #[cfg(windows)]
    let mut command = {
        let mut c = Command::new("pwsh");
        c.args(["-NoProfile", "-File"])
            .arg(source.path().join("scripts/install-windows.ps1"));
        c
    };
    crate::services::configure_runtime_environment(&mut command);
    let root = private_root;
    fs::create_dir_all(root).map_err(|_| "runtime_selection_unavailable")?;
    command
        .env("LOOPX_BIN_DIR", root.join("bin"))
        .env("LOOPX_RELEASES_DIR", root.join("releases"))
        .env("LOOPX_SHELL_PROFILE", root.join("shell-profile"))
        .env("LOOPX_MAN_ROOT", root.join("man"))
        .env("LOOPX_MAN_DIR", root.join("man/man1"));
    let private_executable = root.join("bin/loopx").to_string_lossy().into_owned();
    // Finder may see only the system Python even when the selected managed CLI
    // already has a working interpreter. Reuse its installer's record for a
    // first private install; an existing App-owned snapshot keeps precedence.
    let managed_python = |executable: &str| {
        let executable = fs::canonicalize(executable).ok()?;
        let release = executable.parent()?.parent()?;
        fs::read_to_string(release.join(".loopx-python")).ok()
    };
    if let Some(python) =
        managed_python(&private_executable).or_else(|| managed_python(selected_executable))
    {
        command.env("LOOPX_PYTHON", python.trim());
    }
    command
        .current_dir(source.path())
        // This directory is a verified export, not the developer's checkout.
        // Git must not label it using shell overrides or a repository above TMPDIR.
        .env(
            "GIT_CEILING_DIRECTORIES",
            source.path().parent().ok_or("runtime_staging_failed")?,
        )
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env_remove("GIT_COMMON_DIR")
        .env_remove("GIT_INDEX_FILE")
        .env("LOOPX_PROMOTE_DEFAULT", "1")
        // The archive staging directory is temporary, never a canary checkout.
        .env("LOOPX_INSTALL_CANARY", "0")
        // Preparing the App runtime must not inspect/modify host integrations
        // or invoke provider doctors that can request user-folder access.
        .env("LOOPX_INSTALL_SKILL", "0")
        .env("LOOPX_INSTALL_SLASH_COMMANDS", "0")
        .env("LOOPX_INSTALL_CLAUDE", "0")
        .env("LOOPX_INSTALL_OPENCODE", "0")
        .env("LOOPX_INSTALL_REVALIDATE_EXTENSIONS", "0")
        .env_remove("LOOPX_ARCHIVE_URL")
        .env_remove("LOOPX_ARCHIVE_SHA256")
        .env("LOOPX_REPO", "loopx-project/loopx")
        .env("LOOPX_REF", metadata["source_revision"].as_str().unwrap())
        .env(
            "LOOPX_RESOLVED_SOURCE_GIT_COMMIT",
            metadata["source_revision"].as_str().unwrap(),
        )
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(test)]
    command.stderr(Stdio::inherit());
    let mut child = command
        .group_spawn()
        .map_err(|_| "runtime_installer_unavailable")?;
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                return if status.success() {
                    let installed =
                        crate::services::runtime_identity_for_executable(&private_executable);
                    if installed.as_ref().map(|v| &v["source_revision"])
                        == Some(&metadata["source_revision"])
                        && metadata.get("package_version").is_none_or(|version| {
                            installed.as_ref().map(|v| &v["package_version"]) == Some(version)
                        })
                    {
                        Ok(())
                    } else {
                        Err("runtime_identity_mismatch".into())
                    }
                } else {
                    Err(format!(
                        "runtime_install_exit_{}",
                        status
                            .code()
                            .map(|code| code.to_string())
                            .unwrap_or_else(|| "signal".into())
                    ))
                }
            }
            Ok(None) if started.elapsed() < Duration::from_secs(600) => {
                std::thread::sleep(Duration::from_millis(100))
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("runtime_install_timeout".into());
            }
        }
    }
}

fn extract(bytes: &[u8], destination: &Path) -> Result<(), String> {
    let mut archive = tar::Archive::new(GzDecoder::new(bytes));
    for item in archive.entries().map_err(|_| "runtime_bundle_invalid")? {
        let mut entry = item.map_err(|_| "runtime_bundle_invalid")?;
        // Git archive includes a global PAX header with the commit comment.
        // It carries metadata only; never unpack it as a filesystem entry.
        if entry.header().entry_type().is_pax_global_extensions() {
            continue;
        }
        // Git snapshots need files and directories only. Never materialize links,
        // devices or a path escaping the dedicated staging directory.
        if !entry.header().entry_type().is_file() && !entry.header().entry_type().is_dir() {
            return Err("runtime_bundle_invalid".into());
        }
        if !entry
            .unpack_in(destination)
            .map_err(|_| "runtime_bundle_invalid")?
        {
            return Err("runtime_bundle_invalid".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn repair_resources_follow_the_installed_bundle_on_disk() {
        let dir = tempfile::tempdir().unwrap();
        let resources = dir.path().join("Contents/Resources");
        let runtime = resources.join("runtime");
        fs::create_dir_all(&runtime).unwrap();
        let manifest =
            json!({"schema_version":"desktop_runtime_bundle_v1", "source_revision":"a".repeat(40)});
        fs::write(runtime.join("identity.json"), manifest.to_string()).unwrap();
        assert!(
            !repair_resources_available_at(&resources),
            "manifest alone cannot reinstall"
        );
        fs::write(
            runtime.join("runtime-source.tar.gz"),
            b"qualification input",
        )
        .unwrap();
        assert!(repair_resources_available_at(&resources));
        fs::remove_file(runtime.join("runtime-source.tar.gz")).unwrap();
        fs::create_dir(runtime.join("runtime-source.tar.gz")).unwrap();
        assert!(
            !repair_resources_available_at(&resources),
            "an archive path must be a file"
        );
        fs::remove_dir(runtime.join("runtime-source.tar.gz")).unwrap();
        fs::write(
            runtime.join("runtime-source.tar.gz"),
            b"qualification input",
        )
        .unwrap();
        fs::write(runtime.join("identity.json"), "{}").unwrap();
        assert!(
            !repair_resources_available_at(&resources),
            "invalid identity stays unavailable"
        );
        fs::write(runtime.join("identity.json"), manifest.to_string()).unwrap();
        fs::rename(&resources, dir.path().join("moved-resources")).unwrap();
        assert!(
            !repair_resources_available_at(&resources),
            "a moved-away App has no repair inputs"
        );
    }
    #[test]
    #[ignore = "requires an isolated private installer root and built App bundle"]
    fn real_private_installer_keeps_the_default_cli_owner() {
        assert_eq!(
            std::env::var("LOOPX_USAGE_PING").as_deref(),
            Ok("0"),
            "synthetic Core qualification requires LOOPX_USAGE_PING=0"
        );
        let bundle = std::path::PathBuf::from(std::env::var("LOOPX_TEST_BUNDLE").unwrap());
        let root = std::path::PathBuf::from(std::env::var("LOOPX_TEST_PRIVATE_RUNTIME").unwrap());
        for key in ["LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT"] {
            assert!(std::env::var(key).is_ok());
        }
        let default = crate::services::loopx_executable();
        let original = fs::read(&default).unwrap();
        let metadata: Value =
            serde_json::from_slice(&fs::read(bundle.join("identity.json")).unwrap()).unwrap();
        install_snapshot(
            &fs::read(bundle.join("runtime-source.tar.gz")).unwrap(),
            &metadata,
            &root,
            &default,
        )
        .unwrap();
        let observed = crate::services::runtime_identity_for_executable(
            root.join("bin/loopx").to_str().unwrap(),
        )
        .unwrap();
        assert_eq!(observed["source_revision"], metadata["source_revision"]);
        if let Some(version) = metadata.get("package_version") {
            assert_eq!(&observed["package_version"], version);
        }
        let manifest: Value = serde_json::from_slice(
            &fs::read(
                fs::canonicalize(root.join("bin/loopx"))
                    .unwrap()
                    .parent()
                    .unwrap()
                    .parent()
                    .unwrap()
                    .join("release.json"),
            )
            .unwrap(),
        )
        .unwrap();
        assert!(
            manifest["source"]["git_ref"].is_null() && manifest["source"]["git_dirty"].is_null(),
            "a bundled archive has no Git checkout; host repository facts are not its provenance"
        );
        let mut wrong_version = metadata.clone();
        wrong_version["package_version"] = json!("0.0.0-mismatch");
        assert_eq!(
            install_snapshot(
                &fs::read(bundle.join("runtime-source.tar.gz")).unwrap(),
                &wrong_version,
                &root,
                &default,
            )
            .unwrap_err(),
            "runtime_identity_mismatch"
        );
        assert_eq!(
            fs::read(default).unwrap(),
            original,
            "separate package manager remains untouched"
        );
        assert!(root.join("shell-profile").exists());
    }
    #[test]
    fn corrupt_archive_cannot_reach_installer() {
        let dir = tempfile::tempdir().unwrap();
        assert!(extract(b"not a tar", dir.path()).is_err());
    }
    #[test]
    fn symlinks_cannot_escape_runtime_staging() {
        use flate2::{write::GzEncoder, Compression};
        let compressed = GzEncoder::new(Vec::new(), Compression::default());
        let mut archive = tar::Builder::new(compressed);
        let mut header = tar::Header::new_gnu();
        header.set_entry_type(tar::EntryType::Symlink);
        header.set_size(0);
        archive
            .append_link(&mut header, "escape", "../../outside")
            .unwrap();
        let bytes = archive.into_inner().unwrap().finish().unwrap();
        let dir = tempfile::tempdir().unwrap();
        assert!(extract(&bytes, dir.path()).is_err());
        assert!(!dir.path().join("escape").exists());
    }
    #[test]
    fn long_path_metadata_headers_install_as_plain_files() {
        // `git archive` emits a PAX local header ('x') for paths beyond ustar
        // capacity; GNU writers emit longname records ('L') instead. This
        // non-raw iterator folds both into the entry that follows, so such
        // snapshots are exactly what the App installs: this test is the
        // extractor half of the acceptance matrix the build-side gate in
        // scripts/desktop_runtime_bundle.py mirrors. An ustar header makes
        // the builder fall back to a PAX record; a GNU header to longname.
        use flate2::{write::GzEncoder, Compression};
        for new_header in [tar::Header::new_ustar, tar::Header::new_gnu] {
            let deep = format!("docs/{}long-path.md", "very/deep/".repeat(16));
            let compressed = GzEncoder::new(Vec::new(), Compression::default());
            let mut archive = tar::Builder::new(compressed);
            let mut header = new_header();
            header.set_size(6);
            header.set_mode(0o644);
            archive
                .append_data(&mut header, &deep, &b"hello!"[..])
                .unwrap();
            let bytes = archive.into_inner().unwrap().finish().unwrap();
            let dir = tempfile::tempdir().unwrap();
            assert!(extract(&bytes, dir.path()).is_ok(), "{deep}");
            assert_eq!(fs::read(dir.path().join(&deep)).unwrap(), b"hello!");
        }
    }
    #[test]
    fn discarding_journal_reports_existence_and_is_idempotent() {
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");
        fs::write(&journal, "{\"version\":\"1.2.3\"}").unwrap();
        assert_eq!(discard_journal_at(&journal), Ok(true));
        assert!(!journal.exists());
        assert_eq!(discard_journal_at(&journal), Ok(false));
    }
    #[test]
    fn undiscardable_journal_surfaces_state_error() {
        let dir = tempfile::tempdir().unwrap();
        // A directory cannot be removed as a file, standing in for any
        // filesystem-level failure to clear the journal.
        let path = dir.path().join("occupied");
        fs::create_dir(&path).unwrap();
        assert_eq!(
            discard_journal_at(&path),
            Err("update_state_unavailable".into())
        );
    }
    #[test]
    fn stale_journal_is_discarded_durably_and_reports_the_gate() {
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");
        fs::write(&journal, "{\"version\":\"9.9.9\",\"channel\":\"stable\"}").unwrap();
        assert_eq!(
            resolve_journal(&journal, "1.2.3"),
            Ok(JournalResolution::StaleDiscarded)
        );
        // Independent read-back: the discard is durable before the caller
        // gates pairing, so no later start can resume the stale journal.
        assert!(!journal.exists());
    }
    #[test]
    fn journal_naming_the_running_app_is_approved_for_install() {
        let dir = tempfile::tempdir().unwrap();
        let journal = dir.path().join("desktop-update.json");
        fs::write(&journal, "{\"version\":\"1.2.3\",\"channel\":\"stable\"}").unwrap();
        assert_eq!(
            resolve_journal(&journal, "1.2.3"),
            Ok(JournalResolution::Approved)
        );
        assert!(journal.exists(), "approved journals resume, not vanish");
    }
    #[test]
    fn absent_journal_resumes_without_installing() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(
            resolve_journal(&dir.path().join("desktop-update.json"), "1.2.3"),
            Ok(JournalResolution::Absent)
        );
    }
    #[test]
    fn prepare_bundled_workbench_fails_closed_when_archive_omits_workbench_and_reuses_ready_build()
    {
        let dir = tempfile::tempdir().unwrap();
        let revision = "b".repeat(40);
        let mut tar = tar::Builder::new(flate2::write::GzEncoder::new(
            Vec::new(),
            flate2::Compression::default(),
        ));
        let mut header = tar::Header::new_gnu();
        header.set_size(4);
        header.set_mode(0o644);
        header.set_cksum();
        tar.append_data(&mut header, "loopx/cli.py", &b"pass"[..])
            .unwrap();
        let bytes = tar.into_inner().unwrap().finish().unwrap();
        let digest: String = Sha256::digest(&bytes)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        let metadata = json!({
            "schema_version": "desktop_runtime_bundle_v1",
            "source_revision": revision,
            "sha256": digest,
        });
        assert_eq!(
            prepare_bundled_workbench_at(&bytes, &metadata, dir.path(), "/nonexistent/loopx", None),
            Err("workbench_not_installed".into())
        );
        let app = dir
            .path()
            .join("releases")
            .join(&revision)
            .join("apps/workbench");
        fs::create_dir_all(app.join("packages/daemon/dist")).unwrap();
        fs::create_dir_all(app.join("packages/web/dist")).unwrap();
        fs::create_dir_all(app.join("node_modules")).unwrap();
        fs::write(app.join("packages/daemon/package.json"), "{}").unwrap();
        fs::write(app.join("packages/daemon/dist/index.js"), "").unwrap();
        fs::write(app.join("packages/daemon/dist/workbench-lifecycle.js"), "").unwrap();
        fs::write(app.join("packages/web/dist/index.html"), "").unwrap();
        assert_eq!(
            prepared_workbench_dir_at(dir.path(), &revision),
            Some(app.clone())
        );
        assert_eq!(
            prepare_bundled_workbench_at(&bytes, &metadata, dir.path(), "/nonexistent/loopx", None),
            Ok(app)
        );
    }
}
