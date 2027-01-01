use super::*;

#[cfg(unix)]
fn installation_probe_fixture(body: &str) -> (tempfile::TempDir, PathBuf) {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().expect("fixture directory");
    let bin = root.path().join("bin");
    fs::create_dir(&bin).expect("fixture bin");
    let executable = bin.join("loopx");
    fs::write(
        &executable,
        format!("#!/bin/sh\n[ \"$*\" = \"--format json doctor --installation-only\" ] || exit 2\n{body}\n"),
    )
    .expect("fixture executable");
    fs::set_permissions(&executable, fs::Permissions::from_mode(0o755)).unwrap();
    (root, executable)
}

#[test]
#[cfg(unix)]
fn installation_probe_allows_cold_qualification_beyond_version_budget() {
    let expected = serde_json::json!({
        "schema_version": "loopx_runtime_identity_v1",
        "package_version": "1.4.1", "release_id": null, "source_revision": null,
        "package_fingerprint": format!("sha256:{}", "a".repeat(64)),
    });
    let payload = serde_json::json!({
        "ok": true, "scope": "installation_only", "service_runtime_identity": expected,
    });
    let (_root, executable) =
        installation_probe_fixture(&format!("sleep 1.2\nprintf '%s\\n' '{payload}'"));
    assert_eq!(
        runtime_identity_for_executable(executable.to_str().unwrap()),
        Some(expected),
        "slow, fully qualified wheels must not be treated as missing runtimes"
    );
    let mut banner = Command::new("sh");
    banner.args(["-c", "sleep 2; printf 'Python 3.12.0\\n'"]);
    assert!(
        timed_output(banner).is_none(),
        "version probes keep their short bound"
    );
}

#[test]
#[cfg(unix)]
fn installation_probe_still_bounds_and_reaps_hung_qualification() {
    let (root, executable) = installation_probe_fixture("echo $$ > \"$0.pid\"\nexec sleep 30");
    let started = Instant::now();
    assert!(runtime_identity_for_executable(executable.to_str().unwrap()).is_none());
    assert!(
        started.elapsed() < Duration::from_secs(13),
        "qualification must remain bounded"
    );
    let pid = fs::read_to_string(root.path().join("bin/loopx.pid")).unwrap();
    assert!(
        !Command::new("kill")
            .args(["-0", pid.trim()])
            .stderr(Stdio::null())
            .status()
            .unwrap()
            .success(),
        "timed out probe must be reaped"
    );
}

#[test]
#[cfg(target_os = "macos")]
fn finder_runtime_path_includes_tools_without_loading_shell_profiles() {
    // An nvm-activated test shell would prepend its own NVM_BIN to this
    // fixture home's search path, so the fixed-position assertions below only
    // hold for a process started without that activation.
    if ambient_nvm_activation() {
        return;
    }
    let path = runtime_environment(
        Some("/fixture/user".into()),
        Some("/usr/bin:/bin:/usr/sbin:/sbin".into()),
    )
    .path;
    let paths: Vec<_> = env::split_paths(&path).collect();
    assert_eq!(paths[0], PathBuf::from("/fixture/user/.local/bin"));
    assert!(
        paths
            .iter()
            .position(|p| p == Path::new("/opt/homebrew/bin"))
            .unwrap()
            < paths
                .iter()
                .position(|p| p == Path::new("/usr/bin"))
                .unwrap()
    );
    assert!(paths.contains(&PathBuf::from("/usr/local/bin")));
    for prefix in ["/opt/homebrew", "/usr/local"] {
        assert!(paths.contains(&PathBuf::from(format!("{prefix}/opt/node@24/bin"))));
    }
    assert!(paths.contains(&PathBuf::from("/sbin")));
    let again = runtime_environment(Some("/fixture/user".into()), Some(path.clone())).path;
    assert_eq!(again, path, "tool search must be idempotent");
}

#[cfg(unix)]
fn nvm_fixture(root: &Path, default: &str) -> PathBuf {
    let versions = root.join("versions/node");
    for version in ["v24.22.1", "v22.14.0", "v20.18.0"] {
        fs::create_dir_all(versions.join(version).join("bin")).expect("nvm version bin");
    }
    let alias = root.join("alias");
    fs::create_dir_all(alias.join("lts")).expect("nvm alias directory");
    fs::write(alias.join("default"), format!("{default}\n")).expect("default alias");
    fs::write(alias.join("lts/*"), "lts/krypton\n").expect("lts alias");
    fs::write(alias.join("lts/krypton"), "v24.22.1\n").expect("lts codename alias");
    root.to_path_buf()
}

// A real Node stand-in so a resolution assertion doubles as a version
// qualification: the search order decides which executable Core would probe.
#[cfg(unix)]
fn node_fixture(bin: &Path, version: &str) -> PathBuf {
    use std::os::unix::fs::PermissionsExt;
    fs::create_dir_all(bin).expect("node fixture bin");
    let executable = bin.join("node");
    fs::write(&executable, format!("#!/bin/sh\nprintf 'v{version}\\n'\n"))
        .expect("node fixture executable");
    fs::set_permissions(&executable, fs::Permissions::from_mode(0o755)).expect("node fixture mode");
    executable
}

// An nvm-activated test shell would resolve this fixture home against the
// developer's own NVM_DIR/NVM_BIN, so the fixed-position assertions below only
// hold for a process started without that activation.
#[cfg(unix)]
fn ambient_nvm_activation() -> bool {
    env::var_os("NVM_DIR").is_some() || env::var_os("NVM_BIN").is_some()
}

#[test]
#[cfg(unix)]
fn finder_runtime_path_finds_nvm_managed_node() {
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = nvm_fixture(&home.path().join(".nvm"), "v24.22.1");
    let path = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some("/usr/bin:/bin:/usr/sbin:/sbin".into()),
        Some(&nvm_root),
        None,
    );
    let paths: Vec<_> = env::split_paths(&path).collect();
    let default_bin = nvm_root.join("versions/node/v24.22.1/bin");
    let position = |candidate: &Path| {
        paths
            .iter()
            .position(|p| p == candidate)
            .unwrap_or_else(|| panic!("{} missing from tool search", candidate.display()))
    };
    assert_eq!(paths[0], home.path().join(".local/bin"));
    // A host whose only Node is nvm-managed must still be found from Finder.
    assert!(paths.contains(&default_bin));
    // Inferred nvm is the last resort: behind every candidate the host already
    // provides, and behind the inherited PATH a terminal launch contributes.
    // The Homebrew entries are only added on macOS, so they are asserted there.
    let mut existing: Vec<&Path> = vec![Path::new("/usr/bin"), Path::new("/bin")];
    #[cfg(target_os = "macos")]
    existing.extend([
        Path::new("/opt/homebrew/bin"),
        Path::new("/usr/local/bin"),
        Path::new("/opt/homebrew/opt/node@24/bin"),
        Path::new("/usr/local/opt/node@24/bin"),
    ]);
    for existing in existing {
        assert!(
            position(existing) < position(&default_bin),
            "inferred nvm must stay behind the existing candidate {}",
            existing.display()
        );
    }
    assert!(
        position(&nvm_root.join("versions/node/v22.14.0/bin")) > position(&default_bin),
        "the recorded default alias leads the discovered versions"
    );
    assert!(
        position(&nvm_root.join("versions/node/v20.18.0/bin"))
            > position(&nvm_root.join("versions/node/v22.14.0/bin")),
        "installed nvm versions are discovered newest-first"
    );
    let mut unique = paths.clone();
    unique.sort();
    unique.dedup();
    assert_eq!(
        unique.len(),
        paths.len(),
        "one tool search must not repeat a directory: {paths:?}"
    );
    assert_eq!(
        paths.iter().filter(|p| *p == &default_bin).count(),
        1,
        "the recorded default alias is also an installed version and must appear once"
    );
    let again = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(path.clone()),
        Some(&nvm_root),
        None,
    );
    assert_eq!(again, path, "tool search must be idempotent");
}

// A recorded `default` alias that predates the supported floor must not hide a
// newer installed version: with no other Node on the host, the qualified newer
// version leads so Core's qualification succeeds instead of reporting the old
// default as unsupported.
#[test]
#[cfg(unix)]
fn old_default_alias_does_not_hide_a_newer_supported_version() {
    let root = tempfile::tempdir().expect("nvm fixture");
    let nvm_root = nvm_fixture(root.path(), "v20.18.0");
    let v24 = nvm_root.join("versions/node/v24.22.1/bin");
    let v22 = nvm_root.join("versions/node/v22.14.0/bin");
    let v20 = nvm_root.join("versions/node/v20.18.0/bin");

    let discovered = discovered_nvm_directories(&nvm_root, None);
    assert_eq!(
        discovered.first(),
        Some(&v24),
        "a supported newer version leads over an old recorded default"
    );
    let position = |directory: &Path| {
        discovered
            .iter()
            .position(|candidate| candidate == directory)
            .unwrap_or_else(|| panic!("{} missing", directory.display()))
    };
    assert!(position(&v24) < position(&v22));
    assert!(
        position(&v22) < position(&v20),
        "the old default is not promoted"
    );

    // The full search path reflects the same lead: the qualified newer version
    // precedes the old default, so resolving `node` cannot pick the old one.
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = nvm_fixture(&home.path().join(".nvm"), "v20.18.0");
    node_fixture(&nvm_root.join("versions/node/v24.22.1/bin"), "24.22.1");
    node_fixture(&nvm_root.join("versions/node/v20.18.0/bin"), "20.18.0");
    let path = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some("/usr/bin:/bin".into()),
        Some(&nvm_root),
        None,
    );
    let paths: Vec<_> = env::split_paths(&path).collect();
    let nvm_lead = paths
        .iter()
        .find(|candidate| candidate.starts_with(&nvm_root))
        .expect("the nvm tree appears in the search");
    assert_eq!(
        nvm_lead,
        &nvm_root.join("versions/node/v24.22.1/bin"),
        "the first nvm entry is the qualified newer version, not the old default"
    );
}

#[test]
#[cfg(unix)]
fn nvm_default_22_22_3_does_not_hide_installed_24_21_0() {
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = home.path().join(".nvm");
    let v24 = nvm_root.join("versions/node/v24.21.0/bin");
    let v22 = nvm_root.join("versions/node/v22.22.3/bin");
    fs::create_dir_all(&v24).expect("v24 bin");
    fs::create_dir_all(&v22).expect("v22 bin");
    fs::create_dir_all(nvm_root.join("alias")).expect("alias dir");
    fs::write(nvm_root.join("alias/default"), "v22.22.3\n").expect("default alias");
    node_fixture(&v24, "24.21.0");
    node_fixture(&v22, "22.22.3");

    let discovered = discovered_nvm_directories(&nvm_root, None);
    assert_eq!(
        discovered.first(),
        Some(&v24),
        "installed Node 24.21.0 must lead over a legacy 22.22.3 default alias"
    );
    let path = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some("/usr/bin:/bin".into()),
        Some(&nvm_root),
        None,
    );
    let paths: Vec<_> = env::split_paths(&path).collect();
    let nvm_lead = paths
        .iter()
        .find(|candidate| candidate.starts_with(&nvm_root))
        .expect("nvm entries present");
    assert_eq!(
        nvm_lead, &v24,
        "Finder-equivalent search path must surface 24.21.0 ahead of 22.22.3 default"
    );
}

// A terminal activation is authoritative only while it still matches the Node
// the inherited PATH selects. A shell that put another Node first after `nvm
// use` leaves a stale `NVM_BIN` behind, and preferring it would replace a
// working Node with an unsupported one.
#[test]
#[cfg(unix)]
fn stale_nvm_bin_yields_to_the_node_the_shell_selected() {
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = nvm_fixture(&home.path().join(".nvm"), "v24.22.1");
    let stale = nvm_root.join("versions/node/v20.18.0/bin");
    node_fixture(&stale, "20.18.0");
    let selected = node_fixture(&home.path().join("selected/node/bin"), "24.22.1");
    let selected_bin = selected.parent().expect("selected bin").to_path_buf();

    // Still the selected Node: the activation keeps terminal-launch precedence.
    let agreed = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(selected_bin.to_string_lossy().into_owned().into()),
        Some(&nvm_root),
        Some(selected_bin.as_os_str()),
    );
    let agreed_paths: Vec<_> = env::split_paths(&agreed).collect();
    let position = |candidate: &Path| {
        agreed_paths
            .iter()
            .position(|p| p == candidate)
            .unwrap_or_else(|| panic!("{} missing from tool search", candidate.display()))
    };
    assert_eq!(
        position(selected_bin.as_path()),
        1,
        "an activation that still matches the selected Node keeps its precedence"
    );
    assert_demoted_nvm_bin_is_last_resort(&nvm_root, &selected, agreed.as_os_str());

    // No longer the selected Node: the stale directory becomes a last resort.
    let stale_nvm_bin = stale.as_os_str();
    let demoted = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(selected_bin.to_string_lossy().into_owned().into()),
        Some(&nvm_root),
        Some(stale_nvm_bin),
    );
    let demoted_paths: Vec<_> = env::split_paths(&demoted).collect();
    let demoted_position = |candidate: &Path| {
        demoted_paths
            .iter()
            .position(|p| p == candidate)
            .unwrap_or_else(|| panic!("{} missing from tool search", candidate.display()))
    };
    assert!(
        demoted_position(selected_bin.as_path()) < demoted_position(&stale),
        "a stale NVM_BIN must not precede the Node the shell selected"
    );
    assert!(
        demoted_position(&nvm_root.join("versions/node/v24.22.1/bin")) < demoted_position(&stale),
        "a newer installed version outranks a demoted NVM_BIN"
    );
    assert_demoted_nvm_bin_is_last_resort(&nvm_root, &selected, demoted.as_os_str());

    // A PATH that resolves no Node at all: `NVM_BIN` is not evidence the shell
    // still selects that version, so it is demoted — yet still discovered, so
    // an nvm-only host keeps working.
    let no_node_on_path = home.path().join("empty-bin");
    fs::create_dir_all(&no_node_on_path).expect("empty bin fixture");
    let only_nvm = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(no_node_on_path.to_string_lossy().into_owned().into()),
        Some(&nvm_root),
        Some(stale_nvm_bin),
    );
    let only_nvm_paths: Vec<_> = env::split_paths(&only_nvm).collect();
    assert!(
        only_nvm_paths.contains(&stale),
        "an activation with no competing Node stays in the search"
    );
    assert_ne!(
        only_nvm_paths.first(),
        Some(&stale),
        "a stale NVM_BIN must not take the promoted activation position"
    );
    assert!(
        only_nvm_paths
            .iter()
            .position(|directory| directory == &stale)
            > only_nvm_paths
                .iter()
                .position(|directory| directory == &nvm_root.join("versions/node/v24.22.1/bin")),
        "a stale NVM_BIN ranks behind a discovered qualified version"
    );
    let mut unique = only_nvm_paths.clone();
    unique.sort();
    unique.dedup();
    assert_eq!(
        unique.len(),
        only_nvm_paths.len(),
        "no duplicate directories"
    );
}

// The reviewer's regression: a launch with a minimal PATH that resolves no
// Node and a residual `NVM_BIN` pointing at an unsupported version. Promoting
// the residual variable would place it ahead of the standard Homebrew entries
// and break a host whose Homebrew Node qualified before.
#[test]
#[cfg(unix)]
fn residual_nvm_bin_does_not_outrank_the_standard_host_node() {
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = nvm_fixture(&home.path().join(".nvm"), "v24.22.1");
    let stale = nvm_root.join("versions/node/v20.18.0/bin");
    node_fixture(&stale, "20.18.0");
    let qualified_node = node_fixture(&nvm_root.join("versions/node/v24.22.1/bin"), "24.22.1");
    let empty_bin = home.path().join("empty-bin");
    fs::create_dir_all(&empty_bin).expect("empty bin fixture");
    let inherited: std::ffi::OsString = empty_bin.clone().into_os_string();
    assert!(
        resolve_executable_path("node", Some(inherited.as_os_str())).is_none(),
        "the inherited PATH must resolve no Node for this scenario"
    );

    let search = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(inherited),
        Some(&nvm_root),
        Some(stale.as_os_str()),
    );
    let paths: Vec<_> = env::split_paths(&search).collect();
    let position = |candidate: &Path| {
        paths
            .iter()
            .position(|p| p == candidate)
            .unwrap_or_else(|| panic!("{} missing from tool search", candidate.display()))
    };
    // The promoted activation position belongs to `~/.local/bin` only; the
    // residual variable must rank behind every standard host entry.
    assert_eq!(paths[0], home.path().join(".local/bin"));
    #[cfg(target_os = "macos")]
    {
        assert!(
            position(Path::new("/opt/homebrew/bin")) < position(&stale),
            "a residual NVM_BIN must not precede the standard Homebrew Node"
        );
        assert!(
            position(Path::new("/usr/local/bin")) < position(&stale),
            "a residual NVM_BIN must not precede /usr/local/bin"
        );
    }
    assert!(
        position(&nvm_root.join("versions/node/v24.22.1/bin")) < position(&stale),
        "a residual NVM_BIN must rank behind a discovered qualified version"
    );
    assert!(
        paths
            .iter()
            .filter(|directory| *directory == &stale)
            .count()
            == 1,
        "the demoted NVM_BIN appears once: {paths:?}"
    );

    // Core qualifies the Node the search resolves first: the residual directory
    // must not win while the host provides a Node, and when it does not the
    // discovered qualified version must win. The oracle checks the host so it
    // holds on a machine with a real Homebrew Node too.
    assert_demoted_nvm_bin_is_last_resort(&nvm_root, &qualified_node, search.as_os_str());

    // An nvm-only host with nothing else still finds the residual directory, so
    // the demotion never makes nvm invisible.
    let isolated_root = tempfile::tempdir().expect("isolated nvm fixture");
    let isolated_nvm = isolated_root.path().join(".nvm");
    let isolated = isolated_nvm.join("versions/node/v20.18.0/bin");
    fs::create_dir_all(&isolated).expect("isolated nvm version bin");
    fs::create_dir_all(isolated_nvm.join("alias")).expect("isolated alias directory");
    fs::write(isolated_nvm.join("alias/default"), "v20.18.0\n").expect("isolated default");
    node_fixture(&isolated, "20.18.0");
    let isolated_search = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(empty_bin.clone().into_os_string()),
        Some(&isolated_nvm),
        Some(isolated.as_os_str()),
    );
    assert!(
        env::split_paths(&isolated_search).any(|directory| directory == isolated),
        "a residual NVM_BIN is still discovered when nothing else provides Node"
    );
    let isolated_node = isolated.join("node");
    match env::split_paths(&isolated_search)
        .find(|directory| !directory.starts_with(&isolated_nvm) && directory.join("node").is_file())
    {
        Some(directory) => assert_eq!(
            resolve_executable_path("node", Some(isolated_search.as_os_str())),
            Some(directory.join("node")),
            "a residual NVM_BIN must yield to a Node the host provides"
        ),
        None => assert_eq!(
            resolve_executable_path("node", Some(isolated_search.as_os_str())),
            Some(isolated_node),
            "an nvm-only host resolves its only Node"
        ),
    }
}

// An inferred nvm candidate may only be selected when no other candidate
// exists on the host. That rule must hold on any machine, with or without a
// Homebrew Node, so the oracle checks the host instead of assuming one.
#[cfg(unix)]
fn assert_inferred_nvm_never_displaces_existing(
    nvm_root: &Path,
    stale_default_bin: &Path,
    search: &std::ffi::OsStr,
) {
    let resolved =
        resolve_executable_path("node", Some(search)).expect("the search must resolve a Node");
    let host_has_other_node = env::split_paths(search)
        .any(|directory| !directory.starts_with(nvm_root) && directory.join("node").is_file());
    if host_has_other_node {
        assert_ne!(
            resolved,
            stale_default_bin.join("node"),
            "an inferred stale nvm default must not displace a candidate the host already provides"
        );
        assert!(
            !resolved.starts_with(nvm_root),
            "resolution must come from an existing candidate, not the inferred default: {}",
            resolved.display()
        );
    } else {
        assert_eq!(
            resolved,
            stale_default_bin.join("node"),
            "nvm-managed Node stays discoverable when nothing else provides one"
        );
    }
}

// A demoted `NVM_BIN` may only be selected when nothing else can be: a Node
// the host provides, or a newer nvm install, must win first. The oracle reads
// the host instead of assuming which candidate that is, so it holds on a
// machine with a real Homebrew Node as well as on a bare one. `fallback` is the
// executable the search must resolve to when the host provides no Node.
#[cfg(unix)]
fn assert_demoted_nvm_bin_is_last_resort(
    nvm_root: &Path,
    fallback: &Path,
    search: &std::ffi::OsStr,
) {
    let resolved =
        resolve_executable_path("node", Some(search)).expect("the search must resolve a Node");
    let fallback_version = fallback
        .parent()
        .and_then(probe_node_version_in_dir)
        .filter(|&(version, is_prerelease)| is_supported_node_version(version, is_prerelease))
        .map(|(version, _)| version);
    let qualifying_hosts: Vec<(PathBuf, (u64, u64, u64))> = env::split_paths(search)
        .filter(|directory| !directory.starts_with(nvm_root))
        .filter_map(|directory| {
            let (version, is_prerelease) = probe_node_version_in_dir(&directory)?;
            is_supported_node_version(version, is_prerelease).then_some((directory, version))
        })
        .collect();
    if let Some(fallback_ver) = fallback_version {
        if qualifying_hosts
            .iter()
            .any(|(directory, _)| resolved == directory.join("node"))
        {
            return;
        }
        let best_host_ver = qualifying_hosts.iter().map(|(_, version)| *version).max();
        assert_eq!(
            resolved,
            fallback,
            "a demoted NVM_BIN must yield to a qualifying host Node or fallback {}",
            fallback.display()
        );
        assert!(
            best_host_ver.is_none_or(|host_ver| fallback_ver > host_ver),
            "fallback {} ({fallback_ver:?}) must not beat a higher-or-equal qualifying host Node ({best_host_ver:?})",
            fallback.display()
        );
        return;
    }
    let host_candidate = env::split_paths(search)
        .find(|directory| !directory.starts_with(nvm_root) && directory.join("node").is_file());
    match host_candidate {
        Some(directory) => assert_eq!(
            resolved,
            directory.join("node"),
            "a demoted NVM_BIN must yield to the Node the host provides"
        ),
        None => assert_eq!(
            resolved, fallback,
            "a demoted NVM_BIN may only be selected when nothing else can be"
        ),
    }
}

// The reviewer's regression: a Finder launch with no NVM_BIN, an nvm `default`
// that predates the supported minimum, and a Node the host already provides.
// The inferred default must be discovered, never preferred.
#[test]
#[cfg(unix)]
fn inferred_nvm_default_cannot_shadow_an_existing_qualified_node() {
    let home = tempfile::tempdir().expect("home fixture");
    let nvm_root = nvm_fixture(&home.path().join(".nvm"), "v20.18.0");
    let stale_default = nvm_root.join("versions/node/v20.18.0/bin");
    node_fixture(&stale_default, "20.18.0");
    // A supported Node the host already provides, the way Homebrew or an
    // inherited terminal PATH would.
    let qualified = node_fixture(&home.path().join("qualified/node/bin"), "24.22.1");
    let qualified_bin = qualified.parent().expect("qualified bin").to_path_buf();
    let with_candidate = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(qualified_bin.to_string_lossy().into_owned().into()),
        Some(&nvm_root),
        None,
    );
    assert_inferred_nvm_never_displaces_existing(
        &nvm_root,
        &stale_default,
        with_candidate.as_os_str(),
    );

    // The ordering guarantee behind that resolution: every non-nvm candidate,
    // including the Homebrew entries this App adds, precedes the inferred one.
    let paths: Vec<_> = env::split_paths(&with_candidate).collect();
    let position = |candidate: &Path| {
        paths
            .iter()
            .position(|p| p == candidate)
            .unwrap_or_else(|| panic!("{} missing from tool search", candidate.display()))
    };
    // The Homebrew entries only exist on macOS, so they are asserted there.
    let local_bin = home.path().join(".local/bin");
    let mut existing: Vec<&Path> = vec![local_bin.as_path(), qualified_bin.as_path()];
    #[cfg(target_os = "macos")]
    existing.extend([
        Path::new("/opt/homebrew/bin"),
        Path::new("/usr/local/bin"),
        Path::new("/opt/homebrew/opt/node@24/bin"),
        Path::new("/usr/local/opt/node@24/bin"),
    ]);
    for existing in existing {
        assert!(
            position(existing) < position(&stale_default),
            "inferred nvm must stay behind the existing candidate {}",
            existing.display()
        );
    }

    // Without any other Node on the host, the same stale default is still the
    // only candidate, so nvm remains discoverable rather than invisible.
    let isolated = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some("/usr/bin:/bin".into()),
        Some(&nvm_root),
        None,
    );
    assert!(env::split_paths(&isolated).any(|directory| directory == stale_default));
    assert_inferred_nvm_never_displaces_existing(&nvm_root, &stale_default, isolated.as_os_str());
}

#[test]
#[cfg(unix)]
fn nvm_alias_chain_resolves_versions_and_rejects_escapes() {
    let root = tempfile::tempdir().expect("nvm fixture");
    let nvm_root = nvm_fixture(root.path(), "lts/*");
    assert_eq!(
        resolve_nvm_alias(&nvm_root, "default", 0).as_deref(),
        Some("v24.22.1"),
        "the default alias chain resolves to the recorded version"
    );
    assert_eq!(
        resolve_nvm_alias(&nvm_root, "22.14.0", 0).as_deref(),
        Some("v22.14.0"),
        "a version without the v prefix still names nvm's directory"
    );
    for alias in ["", "missing", "../outside", "/etc/passwd", "lts/../default"] {
        assert_eq!(
            resolve_nvm_alias(&nvm_root, alias, 0),
            None,
            "alias {alias:?} must not resolve"
        );
    }
    fs::write(nvm_root.join("alias/cycle"), "cycle").expect("cyclic alias");
    assert_eq!(resolve_nvm_alias(&nvm_root, "cycle", 0), None);
    assert!(installed_nvm_versions(&nvm_root)
        .iter()
        .zip(["v24.22.1", "v22.14.0", "v20.18.0"])
        .all(|(found, expected)| found == expected));
    assert_eq!(nvm_version("v24.22.1"), Some((24, 22, 1)));
    assert_eq!(nvm_version("not-a-version"), None);
    assert_eq!(nvm_version("v24.22"), None);
}

#[test]
fn node_version_parser_enforces_24_21_0_semver_prerelease_and_build_rules() {
    for (raw, expected_parse, expected_supported) in [
        ("v22.22.3\n", Some(((22, 22, 3), false)), false),
        ("v24.20.9\n", Some(((24, 20, 9), false)), false),
        ("v24.21.0-rc.1\n", Some(((24, 21, 0), true)), false),
        ("v24.21.0-0+build.1\n", Some(((24, 21, 0), true)), false),
        ("v24.21.0\n", Some(((24, 21, 0), false)), true),
        (" 24.21.0 \n", Some(((24, 21, 0), false)), true),
        ("v24.21.0+build-5\n", Some(((24, 21, 0), false)), true),
        ("v24.21.0+build.5.0\n", Some(((24, 21, 0), false)), true),
        ("v24.21.1-rc.1\n", Some(((24, 21, 1), true)), true),
        ("v24.21.1-rc.1+build.2\n", Some(((24, 21, 1), true)), true),
        ("v25.0.0-alpha.1\n", Some(((25, 0, 0), true)), true),
    ] {
        let parsed = parse_node_version(raw);
        assert_eq!(parsed, expected_parse, "unexpected parse for {raw:?}");
        let (triple, is_prerelease) = parsed.expect("valid version fixture");
        assert_eq!(
            is_supported_node_version(triple, is_prerelease),
            expected_supported,
            "unexpected floor result for {raw:?}"
        );
    }
    for malformed in [
        "",
        "   ",
        "invalid",
        "v24.21",
        "v24.21.0.1",
        "V24.21.0",
        "vv24.21.0",
        "v+24.21.0",
        "v24.21.0-",
        "v24.22.0-",
        "v24.21.0+",
        "v24.21.0+bad space!",
        "v24.21.0+a+b",
        "v24.21.0+..",
        "v24.21.0+.a",
        "v24.21.0+a.",
        "v24.22.0-rc 1",
        "v24.22.0-rc..1",
        "v24.22.0-.rc",
        "v24.22.0-rc.",
        "v24.21.0\nextra",
        "\u{feff}v24.21.0",
        "\u{0085}v24.21.0",
        "\u{00a0}v24.21.0",
        "v1000000000000000.0.0",
        "v18446744073709551616.0.0",
    ] {
        assert_eq!(
            parse_node_version(malformed),
            None,
            "malformed version must be rejected: {malformed:?}"
        );
    }
}

#[test]
#[cfg(unix)]
fn promote_prefers_stable_over_same_version_prerelease_and_env_reports_semver_banners() {
    assert_eq!(nvm_version("v+24.22.1"), None);
    let root = tempfile::tempdir().expect("semver promotion fixture");
    let stale_v22 = root.path().join("v22/bin");
    let prerelease_v24 = root.path().join("v24-rc/bin");
    let stable_v24 = root.path().join("v24-stable/bin");
    let build_v24 = root.path().join("v24-build/bin");
    node_fixture(&stale_v22, "22.22.3");
    node_fixture(&prerelease_v24, "24.22.0-rc.1");
    node_fixture(&stable_v24, "24.22.0");
    node_fixture(&build_v24, "24.21.0+build.1");

    let mut paths = vec![stale_v22, prerelease_v24.clone(), stable_v24.clone()];
    promote_qualified_node_directory(&mut paths);
    assert_eq!(
        paths[0], stable_v24,
        "stable 24.22.0 must outrank prerelease 24.22.0-rc.1 during promotion"
    );
    assert_eq!(
        node_environment_in_path(Some(build_v24.as_os_str())),
        (true, Some("24.21.0".to_string())),
        "diagnostics must accept valid +build metadata"
    );
    assert_eq!(
        node_environment_in_path(Some(prerelease_v24.as_os_str())),
        (true, Some("24.22.0-rc.1".to_string())),
        "diagnostics must preserve valid prerelease tags"
    );
}

#[test]
#[cfg(unix)]
fn node_diagnostics_follow_the_first_executable_on_path() {
    let root = tempfile::tempdir().expect("diagnostics fixture");
    let shadow = root.path().join("shadow");
    fs::create_dir(&shadow).expect("shadow directory");
    fs::write(shadow.join("node"), "not executable").expect("non-executable file");
    assert_eq!(
        node_environment_in_path(Some(shadow.as_os_str())),
        (false, None)
    );

    let qualified = root.path().join("qualified");
    node_fixture(&qualified, "24.21.0");
    let path = env::join_paths([shadow, qualified]).expect("fixture PATH");
    let launched = Command::new("node")
        .env("PATH", &path)
        .arg("--version")
        .output()
        .expect("launch Node from PATH");
    assert!(launched.status.success());
    assert_eq!(launched.stdout, b"v24.21.0\n");
    assert_eq!(
        node_environment_in_path(Some(&path)),
        (true, Some("24.21.0".into()))
    );
}

#[test]
#[cfg(unix)]
fn older_system_node_does_not_shadow_qualifying_node24_or_nvm() {
    let home = tempfile::tempdir().expect("home fixture");
    let local_bin = home.path().join(".local/bin");
    fs::create_dir_all(&local_bin).expect("local bin");
    let old_homebrew_bin = home.path().join("fake-homebrew/bin");
    let node24_bin = home.path().join("fake-homebrew/opt/node@24/bin");
    let nvm_v24_higher = home.path().join(".nvm/versions/node/v24.22.0/bin");
    let prerelease_bin = home.path().join("prerelease/bin");
    node_fixture(&old_homebrew_bin, "22.22.3");
    node_fixture(&node24_bin, "24.21.0");
    node_fixture(&nvm_v24_higher, "24.22.0");
    node_fixture(&prerelease_bin, "24.21.0-rc.1");

    // Direct promotion test (isolated from any real /opt/homebrew/bin on the host):
    // 1. Older 22.22.3 ahead of node@24 24.21.0 -> node@24 promoted right before 22.22.3.
    let mut paths = vec![
        local_bin.clone(),
        old_homebrew_bin.clone(),
        node24_bin.clone(),
    ];
    promote_qualified_node_directory(&mut paths);
    assert_eq!(
        paths,
        vec![
            local_bin.clone(),
            node24_bin.clone(),
            old_homebrew_bin.clone()
        ],
        "qualifying node@24 must be prepended ahead of older 22.22.3 binary"
    );

    // 2. Multiple qualifying candidates -> highest version (24.22.0) wins over 24.21.0.
    let mut multi = vec![
        local_bin.clone(),
        old_homebrew_bin.clone(),
        node24_bin.clone(),
        nvm_v24_higher.clone(),
    ];
    promote_qualified_node_directory(&mut multi);
    assert_eq!(
        multi[1], nvm_v24_higher,
        "highest qualifying Node 24.22.0 must lead ahead of older 22.22.3 binary"
    );

    // 3. Prerelease at exact floor (24.21.0-rc.1) does not qualify -> 24.21.0 promoted ahead.
    let mut prerelease = vec![
        local_bin.clone(),
        prerelease_bin.clone(),
        node24_bin.clone(),
    ];
    promote_qualified_node_directory(&mut prerelease);
    assert_eq!(
        prerelease[1], node24_bin,
        "24.21.0 release must be promoted ahead of 24.21.0-rc.1 prerelease"
    );

    // 4. First node already qualifies -> order is preserved untouched.
    let mut already_ok = vec![
        local_bin.clone(),
        node24_bin.clone(),
        nvm_v24_higher.clone(),
    ];
    promote_qualified_node_directory(&mut already_ok);
    assert_eq!(
        already_ok,
        vec![
            local_bin.clone(),
            node24_bin.clone(),
            nvm_v24_higher.clone()
        ],
        "an already-qualifying leading Node must not be displaced"
    );

    // End-to-end search path with older 20.19.0 inherited PATH and nvm 24.22.0:
    // the resolved `node` must qualify (>= 24.21.0) and never be the older 20.19.0 binary.
    let old_20_bin = home.path().join("old-20/bin");
    node_fixture(&old_20_bin, "20.19.0");
    let nvm_root = home.path().join(".nvm");
    let nvm_search = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(old_20_bin.clone().into_os_string()),
        Some(&nvm_root),
        None,
    );
    let resolved = resolve_executable_path("node", Some(nvm_search.as_os_str()))
        .expect("search path must resolve a Node");
    assert_ne!(
        resolved,
        old_20_bin.join("node"),
        "older 20.19.0 system Node must never shadow installed nvm 24.22.0"
    );
    let (version, is_prerelease) = resolved
        .parent()
        .and_then(probe_node_version_in_dir)
        .expect("resolved node must report a parseable version");
    assert!(
        is_supported_node_version(version, is_prerelease),
        "resolved Node {version:?} must satisfy MINIMUM_SUPPORTED_NODE"
    );
    let again = runtime_search_path_from(
        Some(home.path().to_path_buf().into()),
        Some(nvm_search.clone()),
        Some(&nvm_root),
        None,
    );
    assert_eq!(
        again, nvm_search,
        "promoted search path must remain idempotent"
    );
}

#[test]
#[cfg(unix)]
fn discovers_and_promotes_fnm_volta_mise_and_asdf_node24_over_older_system_node() {
    for (label, relative_bin, version) in [
        (
            "fnm",
            ".local/share/fnm/node-versions/v24.22.0/installation/bin",
            "24.22.0",
        ),
        ("volta", ".volta/tools/image/node/24.21.0/bin", "24.21.0"),
        (
            "mise",
            ".local/share/mise/installs/node/24.23.0/bin",
            "24.23.0",
        ),
        ("asdf", ".asdf/installs/nodejs/24.21.0/bin", "24.21.0"),
    ] {
        let home = tempfile::tempdir().expect("home fixture");
        let old_bin = home.path().join("old-system/bin");
        node_fixture(&old_bin, "22.22.3");
        let manager_bin = home.path().join(relative_bin);
        node_fixture(&manager_bin, version);

        let search = runtime_search_path_from(
            Some(home.path().to_path_buf().into()),
            Some(old_bin.clone().into_os_string()),
            None,
            None,
        );
        let paths: Vec<_> = env::split_paths(&search).collect();
        assert!(
            paths.contains(&manager_bin),
            "{label}: manager bin {} must be discovered in {paths:?}",
            manager_bin.display()
        );
        let resolved = resolve_executable_path("node", Some(search.as_os_str()))
            .unwrap_or_else(|| panic!("{label}: search path must resolve a Node"));
        assert_ne!(
            resolved,
            old_bin.join("node"),
            "{label}: older 22.22.3 binary must never shadow qualifying {version}"
        );
        let (resolved_version, is_prerelease) = resolved
            .parent()
            .and_then(probe_node_version_in_dir)
            .unwrap_or_else(|| panic!("{label}: resolved node must report a parseable version"));
        assert!(
            is_supported_node_version(resolved_version, is_prerelease),
            "{label}: resolved Node {resolved_version:?} must satisfy MINIMUM_SUPPORTED_NODE"
        );
    }
}

#[test]
fn bundled_node_sidecar_candidates_follow_unix_and_windows_bundle_layouts() {
    assert_eq!(bundled_node_filename(false), "loopx-node");
    assert_eq!(bundled_node_filename(true), "loopx-node.exe");

    let macos_app_exe = Path::new("/Applications/LoopX.app/Contents/MacOS/loopx-control-plane");
    assert_eq!(
        bundled_node_candidate_for_app(macos_app_exe, false),
        Some(Path::new("/Applications/LoopX.app/Contents/MacOS").join("loopx-node"))
    );

    let linux_app_exe = Path::new("/usr/bin/loopx-control-plane");
    assert_eq!(
        bundled_node_candidate_for_app(linux_app_exe, false),
        Some(Path::new("/usr/bin").join("loopx-node"))
    );

    let windows_app_exe = Path::new("LoopX").join("loopx-control-plane.exe");
    assert_eq!(
        bundled_node_candidate_for_app(&windows_app_exe, true),
        Some(Path::new("LoopX").join("loopx-node.exe"))
    );
}

#[cfg(unix)]
fn bundled_node_fixture(bundle_dir: &Path, body: &str, mode: u32) -> (PathBuf, PathBuf) {
    use std::os::unix::fs::PermissionsExt;
    fs::create_dir_all(bundle_dir).expect("bundle dir");
    let app_exe = bundle_dir.join("loopx-control-plane");
    fs::write(&app_exe, "#!/bin/sh\nexit 0\n").expect("app exe fixture");
    fs::set_permissions(&app_exe, fs::Permissions::from_mode(0o755)).expect("app exe mode");
    let sidecar = bundle_dir.join("loopx-node");
    fs::write(&sidecar, body).expect("bundled node fixture");
    fs::set_permissions(&sidecar, fs::Permissions::from_mode(mode)).expect("bundled node mode");
    (app_exe, sidecar)
}

// Homebrew tools can precede inferred manager directories on macOS. Use
// distinct names to test discovery without assuming manager precedence.
#[cfg(unix)]
const CODEX_FIXTURE: &str = "loopx-test-codex";
#[cfg(unix)]
const CLAUDE_FIXTURE: &str = "loopx-test-claude";

#[test]
#[cfg(unix)]
fn bundled_node_sidecar_uses_direct_env_passthrough_without_shims_or_probing() {
    let root = tempfile::tempdir().expect("bundled passthrough fixture");
    let home = root.path().join("home");
    let local_bin = home.join(".local/bin");
    let host_v22 = root.path().join("host-v22/bin");
    let host_v24 = root.path().join("host-v24/bin");
    let nvm_root = nvm_fixture(&home.join(".nvm"), "v24.22.1");
    node_fixture(&local_bin, "22.22.3");
    node_fixture(&host_v22, "22.22.3");
    node_fixture(&host_v24, "24.22.0");
    let nvm_bin = nvm_root.join("versions/node/v24.22.1/bin");
    node_fixture(&nvm_bin, "24.22.1");
    let volta_bin = home.join(".volta/bin");
    fs::create_dir_all(&volta_bin).expect("Volta tool directory");
    let codex = volta_bin.join(CODEX_FIXTURE);
    let claude = nvm_bin.join(CLAUDE_FIXTURE);
    for tool in [&codex, &claude] {
        std::os::unix::fs::symlink("/bin/sh", tool).expect("executable CLI fixture");
    }

    let bundle_dir = root.path().join("LoopX.app/Contents/MacOS");
    let probe_marker = root.path().join("sidecar-invoked");
    let (app_exe, sidecar) = bundled_node_fixture(
        &bundle_dir,
        &format!(
            "#!/bin/sh\ntouch '{}'\nprintf 'v24.23.0\\n'\n",
            probe_marker.display()
        ),
        0o755,
    );
    let canonical_sidecar = fs::canonicalize(&sidecar).expect("canonical bundled sidecar");
    let inherited = env::join_paths([&host_v22, &host_v24]).expect("inherited PATH");

    let environment = runtime_environment_for_bundled_app(
        &app_exe,
        Some(home.clone().into_os_string()),
        Some(inherited),
        Some(&nvm_root),
        Some(host_v24.as_os_str()),
    );
    assert!(
        !probe_marker.exists(),
        "resolving bundled sidecar must not spawn loopx-node --version"
    );
    assert_eq!(environment.bundled_node.as_ref(), Some(&canonical_sidecar));

    let paths: Vec<_> = env::split_paths(&environment.path).collect();
    assert_eq!(
        paths[0], local_bin,
        "direct LOOPX_NODE_BIN pass-through must not hijack PATH[0] with a shim dir: {paths:?}"
    );
    assert!(
        !paths.contains(&bundle_dir),
        "bundle executable directory must not be added to PATH: {paths:?}"
    );
    assert!(
        paths.contains(&host_v24),
        "inherited PATH entries must remain reachable for non-Node tools"
    );
    assert_eq!(
        resolve_executable_path(CODEX_FIXTURE, Some(&environment.path)),
        Some(codex)
    );
    assert_eq!(
        resolve_executable_path(CLAUDE_FIXTURE, Some(&environment.path)),
        Some(claude)
    );
    assert!(
        !home.join(".cache").exists() && !home.join("Library/Caches").exists(),
        "direct LOOPX_NODE_BIN pass-through must not materialize shim cache directories"
    );

    let mut command = Command::new("synthetic-loopx");
    environment.apply(&mut command);
    assert!(
        !probe_marker.exists(),
        "applying RuntimeEnvironment must not spawn loopx-node --version"
    );
    assert!(command.get_envs().any(|(key, value)| {
        key == BUNDLED_NODE_ENV_VAR && value == Some(canonical_sidecar.as_os_str())
    }));
    assert!(command
        .get_envs()
        .any(|(key, value)| key == "NODE_OPTIONS" && value.is_none()));
    assert!(command
        .get_envs()
        .any(|(key, value)| key == "PATH" && value == Some(environment.path.as_os_str())));

    assert_eq!(
        node_environment_for(&environment),
        (true, Some("24.23.0".to_string())),
        "diagnostics must observe the bundled Node 24 sidecar version"
    );
    assert!(
        probe_marker.exists(),
        "diagnostics should probe the bundled sidecar directly"
    );

    let again = runtime_environment_for_bundled_app(
        &app_exe,
        Some(home.into_os_string()),
        Some(environment.path.clone()),
        Some(&nvm_root),
        Some(host_v24.as_os_str()),
    );
    assert_eq!(
        again.path, environment.path,
        "bundled runtime PATH must be idempotent"
    );
    assert_eq!(
        again.bundled_node, environment.bundled_node,
        "bundled LOOPX_NODE_BIN resolution must be idempotent"
    );
}

#[test]
#[cfg(unix)]
fn owned_children_ignore_host_node_options_only_with_the_bundled_sidecar() {
    use std::os::unix::fs::PermissionsExt;
    const CASE: &str = "LOOPX_TEST_DESKTOP_NODE_ENV_CASE";
    const HOST_OPTIONS: &str = "--experimental-default-type=module";
    if let Some(case) = env::var_os(CASE) {
        let host = env::var_os("PATH").unwrap();
        assert_eq!(node_environment_in_path(Some(&host)), (true, None));
        let mut child = Command::new("/bin/sh");
        child.args([
            "-c",
            "printf '%s\\n%s' \"${NODE_OPTIONS-unset}\" \"${LOOPX_NODE_BIN-unset}\"",
        ]);
        configure_runtime_environment(&mut child);
        let output = child.output().unwrap();
        assert!(output.status.success());
        let text = String::from_utf8(output.stdout).unwrap();
        let (observed_options, observed_node_bin) = text.split_once('\n').unwrap();
        if case == "bundled" {
            assert_eq!(node_environment(), (true, Some("24.23.0".into())));
            assert_eq!(observed_options, "unset");
            let expected_sidecar = fs::canonicalize(env::current_exe().unwrap())
                .unwrap()
                .parent()
                .unwrap()
                .join("loopx-node");
            assert_eq!(PathBuf::from(observed_node_bin), expected_sidecar);
        } else {
            assert_eq!(observed_options, HOST_OPTIONS);
            assert_eq!(observed_node_bin, "unset");
        }
        return;
    }

    // Run the production entry points in a separate process: current_exe() is
    // now the fixture app, and NODE_OPTIONS is inherited without affecting parallel tests.
    let root = tempfile::tempdir().unwrap();
    let app = root.path().join("LoopX");
    let current = env::current_exe().unwrap();
    fs::hard_link(&current, &app)
        .or_else(|_| fs::copy(&current, &app).map(|_| ()))
        .unwrap();
    let host = root.path().join("host");
    let host_node = node_fixture(&host, "24.21.0");
    let sidecar = root.path().join("loopx-node");
    let banner = "#!/bin/sh\n[ -z \"${NODE_OPTIONS-}\" ] || exit 9\nprintf 'v24.23.0\\n'\n";
    fs::write(host_node, banner).unwrap();
    fs::write(&sidecar, banner).unwrap();
    fs::set_permissions(&sidecar, fs::Permissions::from_mode(0o755)).unwrap();

    for case in ["bundled", "host"] {
        if case == "host" {
            fs::remove_file(&sidecar).unwrap();
        }
        let result = Command::new(&app)
            .args([
                "--exact",
                std::thread::current().name().unwrap(),
                "--nocapture",
            ])
            .env(CASE, case)
            .env("NODE_OPTIONS", HOST_OPTIONS)
            .env(
                BUNDLED_NODE_ENV_VAR,
                root.path().join("stale-node-override"),
            )
            .env("HOME", root.path())
            .env("XDG_CACHE_HOME", root.path().join("cache"))
            .env("PATH", &host)
            .output()
            .unwrap();
        assert!(
            result.status.success(),
            "{case}: {}",
            String::from_utf8_lossy(&result.stderr)
        );
        assert!(String::from_utf8_lossy(&result.stdout).contains("1 passed"));
    }
    assert!(
        !root.path().join("cache").exists(),
        "direct LOOPX_NODE_BIN pass-through must never create cache shim directories"
    );
}

#[test]
#[cfg(unix)]
fn missing_or_invalid_bundled_node_sidecar_falls_back_to_host_discovery() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    let root = tempfile::tempdir().expect("fallback fixture");
    let home = root.path().join("home");
    let host_v22 = root.path().join("host-v22/bin");
    let nvm_root = home.join(".nvm");
    let nvm_v24 = nvm_root.join("versions/node/v24.21.0/bin");
    node_fixture(&host_v22, "22.22.3");
    node_fixture(&nvm_v24, "24.21.0");

    // 1. Missing sidecar (unpackaged dev/test binary layout).
    let dev_dir = root.path().join("target/debug");
    fs::create_dir_all(&dev_dir).expect("dev dir");
    let dev_exe = dev_dir.join("loopx-control-plane");
    fs::write(&dev_exe, "#!/bin/sh\nexit 0\n").expect("dev exe");
    assert_eq!(resolve_bundled_node_executable(&dev_exe), None);

    // 2. Non-executable file, directory, and symlink sidecars are rejected cleanly.
    let (non_exec_app, _) = bundled_node_fixture(
        &root.path().join("invalid-non-exec"),
        "#!/bin/sh\nprintf 'v24.23.0\\n'\n",
        0o644,
    );

    let dir_bundle = root.path().join("invalid-dir");
    fs::create_dir_all(dir_bundle.join("loopx-node")).expect("dir sidecar");
    let dir_app = dir_bundle.join("loopx-control-plane");
    fs::write(&dir_app, "#!/bin/sh\nexit 0\n").expect("dir app exe");
    fs::set_permissions(&dir_app, fs::Permissions::from_mode(0o755)).expect("dir app mode");

    let symlink_bundle = root.path().join("invalid-symlink");
    fs::create_dir_all(&symlink_bundle).expect("symlink bundle dir");
    let symlink_app = symlink_bundle.join("loopx-control-plane");
    fs::write(&symlink_app, "#!/bin/sh\nexit 0\n").expect("symlink app exe");
    fs::set_permissions(&symlink_app, fs::Permissions::from_mode(0o755)).expect("symlink app mode");
    let external_node = node_fixture(&root.path().join("external-bin"), "24.23.0");
    symlink(&external_node, symlink_bundle.join("loopx-node")).expect("symlink sidecar");

    for (label, app_exe) in [
        ("missing", dev_exe.as_path()),
        ("non_executable", non_exec_app.as_path()),
        ("directory", dir_app.as_path()),
        ("symlink", symlink_app.as_path()),
    ] {
        assert_eq!(
            resolve_bundled_node_executable(app_exe),
            None,
            "{label}: invalid or missing bundled sidecar must be rejected"
        );
        let fallback_env = runtime_environment_for_bundled_app(
            app_exe,
            Some(home.clone().into_os_string()),
            Some(host_v22.clone().into_os_string()),
            Some(&nvm_root),
            None,
        );
        assert_eq!(
            fallback_env.bundled_node, None,
            "{label}: fallback must not inject LOOPX_NODE_BIN"
        );
        let mut command = Command::new("synthetic-loopx");
        fallback_env.apply(&mut command);
        assert!(
            command
                .get_envs()
                .any(|(key, value)| key == BUNDLED_NODE_ENV_VAR && value.is_none()),
            "{label}: fallback command must not set LOOPX_NODE_BIN"
        );
        assert!(
            !command.get_envs().any(|(key, _)| key == "NODE_OPTIONS"),
            "{label}: fallback command must not remove host NODE_OPTIONS"
        );
        let fallback_paths: Vec<_> = env::split_paths(&fallback_env.path).collect();
        assert!(
            fallback_paths.contains(&nvm_v24),
            "{label}: rejected bundled sidecar must fall back to host nvm discovery"
        );
        let resolved = resolve_executable_path("node", Some(fallback_env.path.as_os_str()))
            .unwrap_or_else(|| panic!("{label}: fallback must resolve a qualifying host Node"));
        assert_ne!(
            resolved,
            host_v22.join("node"),
            "{label}: rejected bundled sidecar must never leave older 22.22.3 winning"
        );
        let (ver, pre) = probe_node_executable_version(&resolved)
            .unwrap_or_else(|| panic!("{label}: fallback node must report a parseable version"));
        assert!(
            is_supported_node_version(ver, pre),
            "{label}: fallback Node {ver:?} must satisfy MINIMUM_SUPPORTED_NODE"
        );
    }
}

#[test]
#[cfg(unix)]
fn symlinked_app_executable_resolves_bundled_node_beside_canonical_binary() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    let root = tempfile::tempdir().expect("symlink app fixture");
    let real_dir = root.path().join("real-bundle/Contents/MacOS");
    let (real_exe, sidecar) =
        bundled_node_fixture(&real_dir, "#!/bin/sh\nprintf 'v24.23.0\\n'\n", 0o755);
    let link_dir = root.path().join("launcher-bin");
    fs::create_dir_all(&link_dir).expect("launcher dir");
    let link_exe = link_dir.join("loopx-control-plane");
    symlink(&real_exe, &link_exe).expect("symlink app exe");
    // Place an untrusted decoy `loopx-node` right next to the symlink launcher:
    // canonicalize-first ordering must resolve the real bundle sidecar, never the decoy.
    let decoy_sidecar = link_dir.join("loopx-node");
    fs::write(&decoy_sidecar, "#!/bin/sh\nprintf 'v24.23.0\\n'\n").expect("decoy sidecar");
    fs::set_permissions(&decoy_sidecar, fs::Permissions::from_mode(0o755)).expect("decoy mode");

    let canonical_sidecar = fs::canonicalize(&sidecar).expect("canonical sidecar");
    assert_eq!(
        bundled_node_candidate_for_app(&link_exe, false),
        Some(canonical_sidecar.clone()),
        "canonicalize-first candidate must ignore a decoy beside the symlink"
    );
    assert_eq!(
        resolve_bundled_node_executable(&link_exe),
        Some(canonical_sidecar),
        "symlinked launcher must resolve bundled loopx-node alongside the canonical binary"
    );

    // Even when the real target has no bundled sidecar (unpackaged build), a
    // decoy beside the symlink must never be adopted.
    let unpackaged_dir = root.path().join("unpackaged/target/debug");
    fs::create_dir_all(&unpackaged_dir).expect("unpackaged dir");
    let unpackaged_exe = unpackaged_dir.join("loopx-control-plane");
    fs::write(&unpackaged_exe, "#!/bin/sh\nexit 0\n").expect("unpackaged exe");
    fs::set_permissions(&unpackaged_exe, fs::Permissions::from_mode(0o755))
        .expect("unpackaged mode");
    let unpackaged_link_dir = root.path().join("unpackaged-launcher");
    fs::create_dir_all(&unpackaged_link_dir).expect("unpackaged launcher dir");
    let unpackaged_link = unpackaged_link_dir.join("loopx-control-plane");
    symlink(&unpackaged_exe, &unpackaged_link).expect("symlink unpackaged exe");
    let unpackaged_decoy = unpackaged_link_dir.join("loopx-node");
    fs::write(&unpackaged_decoy, "#!/bin/sh\nprintf 'v24.23.0\\n'\n").expect("unpackaged decoy");
    fs::set_permissions(&unpackaged_decoy, fs::Permissions::from_mode(0o755))
        .expect("unpackaged decoy mode");
    assert_eq!(
        resolve_bundled_node_executable(&unpackaged_link),
        None,
        "unpackaged symlinked launcher must never adopt a decoy next to the symlink"
    );

    // A dangling symlink launcher must fail closed even if a decoy sits beside it.
    let dangling_link = unpackaged_link_dir.join("dangling-control-plane");
    symlink(root.path().join("does-not-exist/app"), &dangling_link).expect("dangling symlink");
    assert_eq!(
        resolve_bundled_node_executable(&dangling_link),
        None,
        "dangling symlink launcher must never resolve a decoy sidecar"
    );
}

#[test]
#[cfg(unix)]
fn bundled_sidecar_host_path_and_version_manager_cartesian_matrix() {
    use std::os::unix::fs::{symlink, PermissionsExt};

    struct ManagerFixture {
        label: &'static str,
        home: PathBuf,
        nvm_root: Option<PathBuf>,
        node_bin: PathBuf,
        cli_bin: PathBuf,
        codex: PathBuf,
        claude: PathBuf,
    }

    let root = tempfile::tempdir().expect("cartesian matrix root");

    // 1. Prepare all 5 bundled sidecar states once.
    let missing_dir = root.path().join("bundle-missing");
    fs::create_dir_all(&missing_dir).expect("missing bundle dir");
    let missing_app = missing_dir.join("loopx-control-plane");
    fs::write(&missing_app, "#!/bin/sh\nexit 0\n").expect("missing app exe");

    let (non_exec_app, _) = bundled_node_fixture(
        &root.path().join("bundle-nonexec"),
        "#!/bin/sh\nprintf 'v24.23.0\\n'\n",
        0o644,
    );

    let dir_bundle = root.path().join("bundle-dir");
    fs::create_dir_all(dir_bundle.join("loopx-node")).expect("dir sidecar");
    let dir_app = dir_bundle.join("loopx-control-plane");
    fs::write(&dir_app, "#!/bin/sh\nexit 0\n").expect("dir app exe");
    fs::set_permissions(&dir_app, fs::Permissions::from_mode(0o755)).expect("dir app mode");

    let symlink_bundle = root.path().join("bundle-symlink");
    fs::create_dir_all(&symlink_bundle).expect("symlink bundle");
    let symlink_app = symlink_bundle.join("loopx-control-plane");
    fs::write(&symlink_app, "#!/bin/sh\nexit 0\n").expect("symlink app exe");
    fs::set_permissions(&symlink_app, fs::Permissions::from_mode(0o755)).expect("symlink app mode");
    let external_target = node_fixture(&root.path().join("external-node"), "24.23.0");
    symlink(&external_target, symlink_bundle.join("loopx-node")).expect("symlink sidecar");

    let valid_bundle = root.path().join("bundle-valid");
    let (valid_app, valid_sidecar) =
        bundled_node_fixture(&valid_bundle, "#!/bin/sh\nprintf 'v24.23.0\\n'\n", 0o755);
    let canonical_valid_sidecar = fs::canonicalize(&valid_sidecar).expect("canonical sidecar");

    let sidecar_states: [(&str, &Path, bool); 5] = [
        ("missing", &missing_app, false),
        ("non_exec", &non_exec_app, false),
        ("directory", &dir_app, false),
        ("symlink", &symlink_app, false),
        ("valid_24_23", &valid_app, true),
    ];

    // 2. Prepare all 3 host PATH node states once.
    let empty_host_bin = root.path().join("host-empty/bin");
    fs::create_dir_all(&empty_host_bin).expect("empty host bin");
    let stale_host_bin = root.path().join("host-stale-22/bin");
    node_fixture(&stale_host_bin, "22.22.3");
    let valid_host_bin = root.path().join("host-valid-24-22/bin");
    node_fixture(&valid_host_bin, "24.22.0");

    let host_states: [(&str, &Path, bool); 3] = [
        ("host_none", &empty_host_bin, false),
        ("host_stale_22", &stale_host_bin, true),
        ("host_valid_24_22", &valid_host_bin, false),
    ];

    // 3. Prepare all 5 version-manager homes (each with Node 24.21.0 + codex + claude).
    let manager_specs: [(&str, &str, &str, bool); 5] = [
        (
            "volta",
            ".volta/tools/image/node/24.21.0/bin",
            ".volta/bin",
            false,
        ),
        (
            "fnm",
            ".local/share/fnm/node-versions/v24.21.0/installation/bin",
            ".local/share/fnm/aliases/default/bin",
            false,
        ),
        (
            "mise",
            ".local/share/mise/installs/node/24.21.0/bin",
            ".local/share/mise/shims",
            false,
        ),
        (
            "asdf",
            ".asdf/installs/nodejs/24.21.0/bin",
            ".asdf/shims",
            false,
        ),
        (
            "nvm",
            ".nvm/versions/node/v24.21.0/bin",
            ".nvm/versions/node/v24.21.0/bin",
            true,
        ),
    ];

    let mut managers = Vec::new();
    for (label, node_rel, cli_rel, has_nvm) in manager_specs {
        let home = root.path().join(format!("home-{label}"));
        let node_bin = home.join(node_rel);
        node_fixture(&node_bin, "24.21.0");
        let cli_bin = home.join(cli_rel);
        fs::create_dir_all(&cli_bin).expect("manager cli bin");
        let codex = cli_bin.join(CODEX_FIXTURE);
        let claude = cli_bin.join(CLAUDE_FIXTURE);
        symlink("/bin/sh", &codex).expect("codex cli fixture");
        symlink("/bin/sh", &claude).expect("claude cli fixture");
        let nvm_root = if has_nvm {
            let nvm = home.join(".nvm");
            let v22 = nvm.join("versions/node/v22.22.3/bin");
            node_fixture(&v22, "22.22.3");
            fs::create_dir_all(nvm.join("alias")).expect("nvm alias dir");
            fs::write(nvm.join("alias/default"), "v22.22.3\n").expect("nvm default alias");
            Some(nvm)
        } else {
            None
        };
        managers.push(ManagerFixture {
            label,
            home,
            nvm_root,
            node_bin,
            cli_bin,
            codex,
            claude,
        });
    }

    // 4. Exhaustive 5 x 3 x 5 = 75 Cartesian state-matrix assertions.
    for (sidecar_label, app_exe, sidecar_valid) in sidecar_states {
        for (host_label, host_bin, host_is_stale) in host_states {
            for mgr in &managers {
                let case = format!("{sidecar_label} x {host_label} x {}", mgr.label);
                let environment = runtime_environment_for_bundled_app(
                    app_exe,
                    Some(mgr.home.clone().into_os_string()),
                    Some(host_bin.as_os_str().to_os_string()),
                    mgr.nvm_root.as_deref(),
                    None,
                );
                let paths: Vec<PathBuf> = env::split_paths(&environment.path).collect();

                // Invariant 1: No duplicate PATH entries, and bundle dir never hijacks PATH.
                let mut unique = paths.clone();
                unique.sort();
                unique.dedup();
                assert_eq!(unique.len(), paths.len(), "{case}: duplicate PATH entries");
                assert_eq!(
                    paths[0],
                    mgr.home.join(".local/bin"),
                    "{case}: PATH[0] must remain ~/.local/bin without shim hijacking"
                );
                assert!(
                    !paths.contains(&valid_bundle),
                    "{case}: bundle directory must not be added to PATH"
                );

                // Invariant 2: Manager non-Node CLIs remain discoverable in every cell.
                assert!(
                    paths.contains(&mgr.cli_bin),
                    "{case}: manager CLI dir missing from PATH"
                );
                assert!(
                    paths.contains(&mgr.node_bin),
                    "{case}: manager Node dir missing from PATH"
                );
                assert_eq!(
                    resolve_executable_path(CODEX_FIXTURE, Some(environment.path.as_os_str())),
                    Some(mgr.codex.clone()),
                    "{case}: codex CLI must remain discoverable"
                );
                assert_eq!(
                    resolve_executable_path(CLAUDE_FIXTURE, Some(environment.path.as_os_str())),
                    Some(mgr.claude.clone()),
                    "{case}: claude CLI must remain discoverable"
                );

                // Invariant 3: Valid bundled sidecar injects LOOPX_NODE_BIN & removes NODE_OPTIONS;
                // invalid/missing sidecars fall back to qualifying host/manager Node >= 24.21.0.
                let mut command = Command::new("synthetic-loopx");
                environment.apply(&mut command);
                if sidecar_valid {
                    assert_eq!(
                        environment.bundled_node.as_ref(),
                        Some(&canonical_valid_sidecar),
                        "{case}: valid bundled sidecar must populate bundled_node"
                    );
                    assert!(
                        command.get_envs().any(|(key, value)| {
                            key == BUNDLED_NODE_ENV_VAR
                                && value == Some(canonical_valid_sidecar.as_os_str())
                        }),
                        "{case}: LOOPX_NODE_BIN must be injected directly"
                    );
                    assert!(
                        command
                            .get_envs()
                            .any(|(key, value)| key == "NODE_OPTIONS" && value.is_none()),
                        "{case}: NODE_OPTIONS must be stripped with bundled sidecar"
                    );
                    assert_eq!(
                        node_environment_for(&environment),
                        (true, Some("24.23.0".to_string())),
                        "{case}: diagnostics must report bundled sidecar 24.23.0"
                    );
                } else {
                    assert_eq!(
                        environment.bundled_node, None,
                        "{case}: invalid/missing sidecar must never populate bundled_node"
                    );
                    assert!(
                        command
                            .get_envs()
                            .any(|(key, value)| key == BUNDLED_NODE_ENV_VAR && value.is_none()),
                        "{case}: invalid/missing sidecar must not inject LOOPX_NODE_BIN"
                    );
                    assert!(
                        !command.get_envs().any(|(key, _)| key == "NODE_OPTIONS"),
                        "{case}: invalid/missing sidecar must not strip host NODE_OPTIONS"
                    );
                    let resolved_node =
                        resolve_executable_path("node", Some(environment.path.as_os_str()))
                            .unwrap_or_else(|| panic!("{case}: fallback PATH must resolve node"));
                    if host_is_stale {
                        assert_ne!(
                            resolved_node,
                            stale_host_bin.join("node"),
                            "{case}: stale host 22.22.3 must never shadow qualifying Node 24"
                        );
                    }
                    let (ver, pre) = probe_node_executable_version(&resolved_node)
                        .unwrap_or_else(|| panic!("{case}: resolved node version must parse"));
                    assert!(
                        is_supported_node_version(ver, pre),
                        "{case}: fallback node {ver:?} must satisfy >= 24.21.0"
                    );
                }

                // Invariant 4: Runtime environment computation is strictly idempotent.
                let again = runtime_environment_for_bundled_app(
                    app_exe,
                    Some(mgr.home.clone().into_os_string()),
                    Some(environment.path.clone()),
                    mgr.nvm_root.as_deref(),
                    None,
                );
                assert_eq!(
                    again.path, environment.path,
                    "{case}: PATH must be idempotent"
                );
                assert_eq!(
                    again.bundled_node, environment.bundled_node,
                    "{case}: bundled_node must be idempotent"
                );
            }
        }
    }
}

#[test]
#[cfg(windows)]
fn windows_bundled_node_uses_direct_env_passthrough_without_shims() {
    let root = tempfile::tempdir().expect("windows passthrough fixture");
    let bundle_dir = root.path().join("LoopX");
    fs::create_dir_all(&bundle_dir).expect("bundle dir");
    let app_exe = bundle_dir.join("loopx-control-plane.exe");
    fs::write(&app_exe, b"synthetic-windows-app-exe").expect("write app exe");
    let sidecar = bundle_dir.join("loopx-node.exe");
    fs::write(&sidecar, b"synthetic-windows-node-exe").expect("write sidecar");

    let canonical_sidecar = fs::canonicalize(&sidecar).expect("canonical windows sidecar");
    assert_eq!(
        resolve_bundled_node_executable(&app_exe),
        Some(canonical_sidecar.clone()),
        "Windows bundled sidecar must resolve alongside the canonical app executable"
    );

    let home = root.path().join("home");
    let host_bin = root.path().join("host-node");
    fs::create_dir_all(&host_bin).expect("host bin");
    fs::write(host_bin.join("node.exe"), b"older-host-node").expect("host node");

    let environment = runtime_environment_with_bundled(
        Some(home.clone().into_os_string()),
        Some(host_bin.clone().into_os_string()),
        Some(canonical_sidecar.clone()),
    );
    let paths: Vec<_> = env::split_paths(&environment.path).collect();
    assert_eq!(
        paths[0],
        home.join(".local/bin"),
        "Windows direct pass-through must not hijack PATH[0] with a shim dir"
    );
    assert!(
        !paths.contains(&bundle_dir),
        "Windows bundle directory must not be added to PATH"
    );
    assert!(
        !bundle_dir.join("node.exe").exists() && !home.exists(),
        "Windows direct pass-through must not copy or hardlink node.exe shims"
    );

    let mut command = Command::new("synthetic-loopx");
    environment.apply(&mut command);
    assert!(command.get_envs().any(|(key, value)| {
        key == BUNDLED_NODE_ENV_VAR && value == Some(canonical_sidecar.as_os_str())
    }));
    assert!(command
        .get_envs()
        .any(|(key, value)| key == "NODE_OPTIONS" && value.is_none()));

    // Missing or directory sidecars fall back without setting LOOPX_NODE_BIN.
    fs::remove_file(&sidecar).expect("remove sidecar");
    assert_eq!(resolve_bundled_node_executable(&app_exe), None);
    fs::create_dir(&sidecar).expect("directory sidecar");
    assert_eq!(resolve_bundled_node_executable(&app_exe), None);

    let fallback = runtime_environment_with_bundled(
        Some(home.into_os_string()),
        Some(host_bin.into_os_string()),
        None,
    );
    let mut fallback_command = Command::new("synthetic-loopx");
    fallback.apply(&mut fallback_command);
    assert!(fallback_command
        .get_envs()
        .any(|(key, value)| key == BUNDLED_NODE_ENV_VAR && value.is_none()));
    assert!(!fallback_command
        .get_envs()
        .any(|(key, _)| key == "NODE_OPTIONS"));
}

#[test]
#[cfg(unix)]
fn nvm_root_follows_configured_directory_and_conventional_home() {
    match env::var_os("NVM_DIR").filter(|value| !value.is_empty()) {
        Some(configured) => assert_eq!(nvm_root(None), Some(PathBuf::from(configured))),
        None => assert_eq!(
            nvm_root(Some(std::ffi::OsStr::new("/fixture/user"))),
            Some(PathBuf::from("/fixture/user/.nvm")),
            "an unset NVM_DIR keeps the conventional location"
        ),
    }
}

#[cfg(not(windows))]
fn spawn_listener_fixture(
    executable: &Path,
    command: &str,
    payload: &str,
) -> (std::process::Child, u16) {
    use std::os::fd::OwnedFd;
    use std::os::unix::fs::PermissionsExt;

    // Keep the OS reservation through exec; releasing a port number before
    // Python binds it lets unrelated concurrent tests steal the fixture port.
    let listener =
        std::net::TcpListener::bind(("127.0.0.1", 0)).expect("reserve loopback listener");
    let port = listener
        .local_addr()
        .expect("reserved loopback address")
        .port();
    let source = format!(
        r#"#!/usr/bin/env python3
import socket
import time

payload = {payload:?}.encode("utf-8")
server = socket.socket(fileno=0)
server.listen(8)
while True:
    connection, _ = server.accept()
    connection.recv(65536)
    if not payload:
        time.sleep(60)
        continue
    response = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/json\r\n"
        + f"Content-Length: {{len(payload)}}\r\n".encode("ascii")
        + b"Connection: close\r\n\r\n"
        + payload
    )
    connection.sendall(response)
    connection.close()
"#
    );
    fs::write(executable, source).expect("write listener fixture");
    let mut permissions = fs::metadata(executable)
        .expect("listener fixture metadata")
        .permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(executable, permissions).expect("make listener fixture executable");
    let child = Command::new(executable)
        .args([command, "--host", "127.0.0.1", "--port", &port.to_string()])
        .stdin(Stdio::from(OwnedFd::from(listener)))
        .stdout(Stdio::null())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("spawn listener fixture");
    (child, port)
}

#[cfg(not(windows))]
fn wait_for_probe(
    kind: ServiceKind,
    port: u16,
    expected_runtime_identity: Option<&serde_json::Value>,
    expected_probe: Probe,
) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if probe_on_port(kind, port, expected_runtime_identity) == expected_probe {
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    panic!("fixture on port {port} did not reach {expected_probe:?}");
}

#[test]
fn stale_listener_process_must_match_loopx_command_and_port() {
    let executable = "/fixture/bin/loopx";
    assert!(is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/usr/bin/python3 /fixture/bin/loopx chat --global-registry --host 127.0.0.1 --port 8767 --no-open",
    ));
    assert!(is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/usr/bin/python3 -m loopx.cli chat --global-registry --host 127.0.0.1 --port=8767 --no-open",
    ));
    assert!(is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        r#"/opt/loopx/bin/python -c import os\012import runpy\012release_root = os.environ["LOOPX_RELEASE_ROOT"]\012runpy.run_module("loopx.cli", run_name="__main__")\012 --registry /tmp/registry.json chat --global-registry --host 127.0.0.1 --port 8767 --no-open"#,
    ));
    assert!(is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        r#"/opt/loopx/bin/python -c import os\012import runpy\012release_root = os.environ["LOOPX_RELEASE_ROOT"]\012sys.argv[0] = os.path.join(release_root, "scripts", "loopx")\012module = (\012    "loopx.entrypoint"\012    if os.path.isfile(os.path.join(release_root, "loopx", "entrypoint.py"))\012    else "loopx.cli"\012)\012runpy.run_module(module, run_name="__main__")\012 --registry /tmp/registry.json chat --global-registry --host 127.0.0.1 --port 8767 --no-open"#,
    ));
    assert!(is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        r#"/opt/loopx/bin/python -c LOOPX_MANAGED_RELEASE_LAUNCHER_V1 = True\012release_root = os.environ["LOOPX_RELEASE_ROOT"]\012runpy.run_module(next_module, run_name="__main__")\012 --registry /tmp/registry.json chat --global-registry --host 127.0.0.1 --port 8767 --no-open"#,
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/tmp/not-loopx chat --port 8767",
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/tmp/not-loopx --config /fixture/bin/loopx chat --port 8767",
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/bin/sh -m loopx.cli chat --port 8767",
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/usr/bin/python3 /fixture/bin/loopx serve-status --port 8767",
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        "/usr/bin/python3 /fixture/bin/loopx chat --port 8768",
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        r#"/opt/loopx/bin/python -c runpy.run_module("other.cli", run_name="__main__") chat --port 8767"#,
    ));
    assert!(!is_expected_loopx_listener_command(
        ServiceKind::Chat,
        executable,
        8767,
        r#"/opt/loopx/bin/python -c release_root = os.environ["LOOPX_RELEASE_ROOT"]\012print("loopx.entrypoint")\012runpy.run_module(module, run_name="__main__") chat --port 8767"#,
    ));
}

#[test]
fn release_launchers_publish_the_stable_process_fingerprint() {
    let posix_launcher = include_str!("../../../../../scripts/loopx");
    let portable_entry = include_str!("../../../../../scripts/loopx_entry.py");

    assert!(posix_launcher.contains(MANAGED_RELEASE_LAUNCHER_MARKER));
    assert!(portable_entry.contains(MANAGED_RELEASE_LAUNCHER_MARKER));
}

#[test]
fn platform_managed_services_have_stable_launchd_labels() {
    assert_eq!(
        platform_managed_service_label(ServiceKind::Chat),
        "com.loopx.chat"
    );
}

#[test]
fn stale_listener_verification_rejects_the_entire_pid_set_on_mismatch() {
    let executable = "/fixture/bin/loopx";
    let confirmed = ListenerProcess {
        pid: 11,
        command_line: format!("{executable} chat --port 8767"),
    };
    assert_eq!(
        verified_loopx_listener_pids(ServiceKind::Chat, executable, 8767, &[confirmed])
            .expect("confirmed LoopX listener"),
        vec![11]
    );

    let mixed = [
        ListenerProcess {
            pid: 11,
            command_line: format!("{executable} chat --port 8767"),
        },
        ListenerProcess {
            pid: 12,
            command_line: "foreign-server --port 8767".to_string(),
        },
    ];
    let error = verified_loopx_listener_pids(ServiceKind::Chat, executable, 8767, &mixed)
        .expect_err("mixed ownership must fail closed");
    assert!(error.to_string().contains("refusing to stop"));
}

#[cfg(not(windows))]
#[test]
fn service_supervisor_reuses_matching_replaces_stale_and_rejects_foreign() {
    let unique = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("clock must follow the Unix epoch")
        .as_nanos();
    let fixture_root = env::temp_dir().join(format!(
        "loopx-service-supervisor-{}-{unique}",
        std::process::id()
    ));
    fs::create_dir_all(&fixture_root).expect("create service supervisor fixture");
    let current_identity = serde_json::json!({
        "schema_version": "loopx_runtime_identity_v1",
        "package_version": "0.5.1",
        "release_id": "current-release",
        "source_revision": "current-revision",
    });

    let matching_executable = fixture_root.join("matching-loopx");
    let matching_payload = serde_json::json!({
        "schema_version": "loopx_chat_capabilities_v1",
        "runtime_identity": current_identity,
    })
    .to_string();
    let (mut matching, matching_port) =
        spawn_listener_fixture(&matching_executable, "chat", &matching_payload);
    wait_for_probe(
        ServiceKind::Chat,
        matching_port,
        Some(&current_identity),
        Probe::Matching,
    );
    assert!(matching
        .try_wait()
        .expect("matching fixture status")
        .is_none());
    matching.kill().expect("stop matching fixture");
    matching.wait().expect("reap matching fixture");

    let stale_executable = fixture_root.join("loopx");
    let stale_payload = serde_json::json!({
        "schema_version": "loopx_chat_capabilities_v1",
        "runtime_identity": {
            "schema_version": "loopx_runtime_identity_v1",
            "package_version": "0.5.0",
            "release_id": "stale-release",
            "source_revision": "stale-revision",
        },
    })
    .to_string();
    let (mut stale, stale_port) = spawn_listener_fixture(&stale_executable, "chat", &stale_payload);
    wait_for_probe(
        ServiceKind::Chat,
        stale_port,
        Some(&current_identity),
        Probe::Stale,
    );
    let stale_processes = listener_processes(stale_port).expect("inspect stale listener fixture");
    assert!(
        stale_processes
            .iter()
            .all(|process| is_expected_loopx_listener_command(
                ServiceKind::Chat,
                stale_executable.to_string_lossy().as_ref(),
                stale_port,
                &process.command_line,
            )),
        "fixture process must classify as LoopX: {stale_processes:?}"
    );
    let stale_result = terminate_verified_listener(
        ServiceKind::Chat,
        stale_executable.to_string_lossy().as_ref(),
        stale_port,
    );
    if cfg!(target_os = "macos") {
        // On macOS Chat replacement requires Core's manager activation receipt;
        // a fixture listener grants no fallback raw kill.
        assert!(stale_result.is_err());
        assert!(stale.try_wait().expect("stale fixture status").is_none());
        stale.kill().expect("stop stale fixture");
    } else {
        stale_result.expect("replace confirmed stale LoopX listener");
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline && stale.try_wait().expect("stale fixture status").is_none()
        {
            thread::sleep(Duration::from_millis(50));
        }
        assert!(stale
            .try_wait()
            .expect("stale fixture final status")
            .is_some());
    }
    stale.wait().expect("reap stale fixture");

    let foreign_executable = fixture_root.join("foreign-server");
    let (mut foreign, foreign_port) =
        spawn_listener_fixture(&foreign_executable, "chat", r#"{"schema_version":"other"}"#);
    wait_for_probe(
        ServiceKind::Chat,
        foreign_port,
        Some(&current_identity),
        Probe::Foreign,
    );
    let error = terminate_verified_listener(
        ServiceKind::Chat,
        stale_executable.to_string_lossy().as_ref(),
        foreign_port,
    )
    .expect_err("foreign listener must be rejected");
    if !cfg!(target_os = "macos") {
        assert!(error.to_string().contains("refusing to stop"));
    }
    assert!(foreign
        .try_wait()
        .expect("foreign fixture status")
        .is_none());
    foreign.kill().expect("stop foreign fixture");
    foreign.wait().expect("reap foreign fixture");

    // A silent listener must be distinct from a foreign HTTP response. Only
    // the expected LoopX process may be terminated after the startup grace.
    for confirmed in [true, false] {
        let executable = fixture_root.join(if confirmed { "loopx" } else { "silent-foreign" });
        let (mut silent, port) = spawn_listener_fixture(&executable, "chat", "");
        wait_for_probe(
            ServiceKind::Chat,
            port,
            Some(&current_identity),
            Probe::Unresponsive,
        );
        let result = terminate_verified_listener(
            ServiceKind::Chat,
            stale_executable.to_string_lossy().as_ref(),
            port,
        );
        if confirmed && !cfg!(target_os = "macos") {
            result.expect("replace a confirmed but unresponsive LoopX service");
        } else {
            // On macOS even a matching Chat command needs Core's original
            // manager and accepted-work proof. A fixture socket grants none.
            assert!(result.is_err());
            assert!(silent
                .try_wait()
                .expect("foreign listener status")
                .is_none());
            silent.kill().expect("clean up foreign fixture");
        }
        silent.wait().expect("reap silent fixture");
    }

    fs::remove_dir_all(&fixture_root).expect("remove service supervisor fixture");
}

#[test]
fn pending_service_label_names_one_service_and_empty_fallback() {
    assert_eq!(ServiceKind::pending_label(&[ServiceKind::Chat]), "chat");
    assert_eq!(ServiceKind::pending_label(&SERVICE_KINDS), "chat");
    assert_eq!(ServiceKind::pending_label(&[]), "local");
}

#[test]
fn chat_activation_receipts_preserve_busy_unknown_and_exit_status() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;
    let output = |payload: serde_json::Value, succeeded| {
        Some(std::process::Output {
            status: std::process::ExitStatus::from_raw(if succeeded { 0 } else { 256 }),
            stdout: serde_json::to_vec(&payload).unwrap(),
            stderr: Vec::new(),
        })
    };
    let good = serde_json::json!({"schema_version":"loopx_runtime_service_activation_v1",
        "service":"chat","ok":true,"status":"restart_requested","readiness_verified":false});
    assert!(managed_chat_activation_result(output(good.clone(), true)).is_ok());
    assert!(managed_chat_activation_result(output(good.clone(), false)).is_err());
    for (reason, expected) in [
        ("chat_work_pending", "chat_work_pending"),
        ("chat_state_unverified", "chat_state_unverified"),
        ("private diagnostic", "chat_state_unverified"),
    ] {
        let receipt = serde_json::json!({"schema_version":"loopx_runtime_service_activation_v1",
            "service":"chat","ok":false,"status":"deferred","reason":reason});
        assert_eq!(
            managed_chat_activation_result(output(receipt, false))
                .unwrap_err()
                .to_string(),
            expected
        );
    }
    for (key, value) in [
        ("schema_version", "unknown"),
        ("service", "status"),
        ("status", "unknown"),
    ] {
        let mut receipt = good.clone();
        receipt[key] = value.into();
        assert_eq!(
            managed_chat_activation_result(output(receipt, true))
                .unwrap_err()
                .to_string(),
            "chat_service_unverified"
        );
    }
    assert!(managed_chat_activation_result(None).is_err());
}

#[test]
fn chat_readiness_retains_identity_and_state_checks() {
    let identity = serde_json::json!({"source_revision":"current"});
    let ready = serde_json::json!({"ok":true,"schema_version":"loopx_chat_readiness_v1",
        "state":"ready","runtime_identity":identity});
    let response = |body: &serde_json::Value| format!("HTTP/1.1 200 OK\r\n\r\n{body}");
    assert_eq!(
        classify_response(ServiceKind::Chat, &response(&ready), Some(&identity)),
        Probe::Matching
    );
    assert_eq!(
        classify_response(
            ServiceKind::Chat,
            &response(&ready),
            Some(&serde_json::json!({"source_revision":"other"}))
        ),
        Probe::Stale
    );
    for state in [serde_json::Value::Null, "unknown".into(), false.into()] {
        let mut invalid = ready.clone();
        invalid["state"] = state;
        assert_eq!(
            classify_response(ServiceKind::Chat, &response(&invalid), Some(&identity)),
            Probe::Foreign
        );
    }
}

fn read_probe_request(stream: &mut TcpStream, path: &str) -> bool {
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let mut bytes = Vec::new();
    while !bytes.ends_with(b"\r\n\r\n") {
        let mut buffer = [0; 512];
        let Ok(read) = stream.read(&mut buffer) else {
            return false;
        };
        if read == 0 {
            return false;
        }
        bytes.extend_from_slice(&buffer[..read]);
    }
    String::from_utf8(bytes)
        .unwrap()
        .starts_with(&format!("GET {path} HTTP/1.1"))
}

#[test]
fn a_trickling_readiness_response_cannot_extend_the_deadline() {
    let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    let responder = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        assert!(read_probe_request(&mut stream, "/api/chat/readiness"));
        let fragments: &[&[u8]] = &[
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n",
            b"{\"ok\":true,",
            b"\"schema_version\":",
            b"\"loopx_chat_readiness_v1\",",
            b"\"state\":",
            b"\"ready\"}",
        ];
        for (index, fragment) in fragments.iter().enumerate() {
            if index > 0 {
                thread::sleep(Duration::from_millis(150));
            }
            if stream.write_all(fragment).is_err() {
                break;
            }
        }
    });
    let actual = probe_on_port(ServiceKind::Chat, port, None);
    responder.join().unwrap();
    assert_eq!(actual, Probe::Unresponsive);
}

#[test]
fn legacy_chat_fallback_shares_the_original_readiness_deadline() {
    let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    let responder = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        assert!(read_probe_request(&mut stream, "/api/chat/readiness"));
        thread::sleep(Duration::from_millis(300));
        if stream
            .write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            .is_err()
        {
            return;
        }
        drop(stream);
        // Do not block the test if the first attempt has already timed out.
        listener.set_nonblocking(true).unwrap();
        let deadline = Instant::now() + Duration::from_secs(1);
        let mut stream = loop {
            match listener.accept() {
                Ok((stream, _)) => break stream,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    if Instant::now() >= deadline {
                        return;
                    }
                    thread::sleep(Duration::from_millis(10));
                }
                Err(error) => panic!("fallback accept: {error}"),
            }
        };
        if !read_probe_request(&mut stream, "/api/chat/capabilities") {
            return;
        }
        thread::sleep(Duration::from_millis(300));
        let body = r#"{"ok":true,"schema_version":"loopx_chat_capabilities_v1"}"#;
        let _ = write!(stream, "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{body}");
    });
    let actual = probe_on_port(ServiceKind::Chat, port, None);
    responder.join().unwrap();
    assert_eq!(actual, Probe::Unresponsive);
}

#[test]
fn legacy_chat_readiness_uses_the_original_capabilities_fallback() {
    let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    let identity = serde_json::json!({"source_revision":"current"});
    let expected = identity.clone();
    let responder = thread::spawn(move || {
        for path in ["/api/chat/readiness", "/api/chat/capabilities"] {
            let (mut stream, _) = listener.accept().unwrap();
            assert!(read_probe_request(&mut stream, path));
            let response = if path.ends_with("readiness") {
                "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into()
            } else {
                let body = serde_json::json!({"ok":true,"schema_version":"loopx_chat_capabilities_v1","runtime_identity":identity}).to_string();
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
            };
            stream.write_all(response.as_bytes()).unwrap();
        }
    });
    assert_eq!(
        probe_on_port(ServiceKind::Chat, port, Some(&expected)),
        Probe::Matching
    );
    responder.join().unwrap();
}

#[cfg(unix)]
#[test]
fn a_failed_service_set_stops_owned_children() {
    let mut command = Command::new("sh");
    command
        .args(["-c", "exec sleep 30"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let child = command.group_spawn().expect("spawn owned service fixture");
    let pid = child.id();

    let Err(error) = ServiceSet::collect(
        [ServiceOutcome {
            owned: Some(OwnedService {
                child,
                kind: ServiceKind::Chat,
            }),
            healed: false,
            scan_roots_notice: None,
            result: Err(ServiceError("LoopX chat did not become ready".into())),
        }],
        SelectedRuntime {
            executable: "unused".into(),
            identity: None,
        },
    ) else {
        panic!("a failed outcome must fail the set");
    };
    assert!(error.to_string().contains("did not become ready"));

    let mut alive = true;
    for _ in 0..50 {
        if !Command::new("kill")
            .args(["-0", &pid.to_string()])
            .stderr(Stdio::null())
            .status()
            .expect("kill -0")
            .success()
        {
            alive = false;
            break;
        }
        thread::sleep(Duration::from_millis(20));
    }
    assert!(!alive, "owned service {pid} outlived the failed set");
}

#[cfg(unix)]
static PRIVATE_RECOVERY_FIXTURE: std::sync::Mutex<()> = std::sync::Mutex::new(());

#[cfg(unix)]
fn private_recovery_fixture() -> (tempfile::TempDir, SelectedRuntime, ServiceEndpoints) {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    let executable = root.path().join("loopx");
    let identity = serde_json::json!({"schema_version":"loopx_runtime_identity_v1",
        "package_version":"1.4.1","release_id":"fixture","source_revision":"1".repeat(40)});
    fs::write(&executable, format!(r#"#!/usr/bin/env python3
import json, os, socket, sys
port = int(sys.argv[sys.argv.index('--port') + 1])
payload = {{'runtime_identity': json.loads({identity:?}), 'schema_version': 'loopx_chat_capabilities_v1'}}
body = json.dumps(payload).encode()
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(('127.0.0.1', port))
server.listen(8)
with open(__file__ + '.chat.pid', 'w') as output:
    output.write(str(os.getpid()))
while True:
    connection, _ = server.accept()
    connection.recv(65536)
    connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(body)).encode() + b'\r\nConnection: close\r\n\r\n' + body)
    connection.close()
"#, identity=identity.to_string())).unwrap();
    fs::set_permissions(&executable, fs::Permissions::from_mode(0o755)).unwrap();
    (
        root,
        SelectedRuntime {
            executable: executable.to_string_lossy().into_owned(),
            identity: Some(identity),
        },
        ServiceEndpoints::allocate_recovery_fixture().unwrap(),
    )
}

#[cfg(unix)]
fn exit_private_service(root: &Path, kind: ServiceKind, services: &mut ServiceSet) {
    // Kill the actual listener rather than assuming the supervised leader is
    // the Core process. macOS's native lifetime helper is a separate parent.
    let pid = fs::read_to_string(root.join(format!("loopx.{}.pid", kind.label()))).unwrap();
    assert!(Command::new("kill")
        .args(["-KILL", pid.trim()])
        .status()
        .unwrap()
        .success());
    let deadline = Instant::now() + Duration::from_secs(5);
    let failed = services.owned.iter_mut().find(|s| s.kind == kind).unwrap();
    while failed.child.inner().try_wait().unwrap().is_none() {
        assert!(
            Instant::now() < deadline,
            "service exit did not reach its supervisor"
        );
        thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(unix)]
#[test]
fn exited_owned_children_recover_with_the_frozen_identity() {
    let _fixture = PRIVATE_RECOVERY_FIXTURE.lock().unwrap();
    let (root, runtime, endpoints) = private_recovery_fixture();
    let mut services = ServiceSet::start(&runtime, &endpoints, |_| {}).unwrap();
    assert!(!services.recover_exited(&endpoints, Instant::now()).unwrap());
    let old = services.owned[0].child.id();
    exit_private_service(root.path(), ServiceKind::Chat, &mut services);
    services.last_recovery_attempt = None;
    let mut development = endpoints;
    development.isolated = false;
    // Ownership, rather than private/shared mode, authorizes recovery.
    // Keep ephemeral fixture ports so this cannot touch machine services.
    assert!(services
        .recover_exited(&development, Instant::now())
        .unwrap());
    assert!(!services.recover_exited(&endpoints, Instant::now()).unwrap());
    assert_ne!(services.owned[0].child.id(), old);
    assert_eq!(
        probe_on_port(
            ServiceKind::Chat,
            endpoints.port(ServiceKind::Chat),
            runtime.identity.as_ref()
        ),
        Probe::Matching
    );
    assert_eq!(services.runtime.executable, runtime.executable);
    assert_eq!(services.runtime.identity, runtime.identity);
}

#[cfg(unix)]
#[test]
fn private_recovery_keeps_foreign_listeners_and_bounds_retry() {
    let _fixture = PRIVATE_RECOVERY_FIXTURE.lock().unwrap();
    let (root, runtime, endpoints) = private_recovery_fixture();
    let mut services = ServiceSet::start(&runtime, &endpoints, |_| {}).unwrap();
    exit_private_service(root.path(), ServiceKind::Chat, &mut services);
    let listener =
        std::net::TcpListener::bind(("127.0.0.1", endpoints.port(ServiceKind::Chat))).unwrap();
    let now = Instant::now();
    let error = services.recover_exited(&endpoints, now).unwrap_err();
    assert!(error.to_string().contains("already occupied"));
    assert!(TcpStream::connect(listener.local_addr().unwrap()).is_ok());
    drop(listener);
    assert!(!services
        .recover_exited(&endpoints, now + Duration::from_secs(1))
        .unwrap());
    assert!(services
        .recover_exited(&endpoints, now + Duration::from_secs(3))
        .unwrap());
    assert_eq!(
        probe_on_port(
            ServiceKind::Chat,
            endpoints.port(ServiceKind::Chat),
            runtime.identity.as_ref()
        ),
        Probe::Matching
    );
}

#[cfg(target_os = "macos")]
#[test]
fn exited_native_lifetime_helper_drains_old_listener_before_recovery() {
    let _fixture = PRIVATE_RECOVERY_FIXTURE.lock().unwrap();
    let (root, runtime, endpoints) = private_recovery_fixture();
    let mut services = ServiceSet::start(&runtime, &endpoints, |_| {}).unwrap();
    let old_listener = fs::read_to_string(root.path().join("loopx.chat.pid")).unwrap();
    let helper = services
        .owned
        .iter_mut()
        .find(|service| service.kind == ServiceKind::Chat)
        .unwrap();
    helper.child.inner().kill().unwrap();
    helper.child.inner().wait().unwrap();

    assert!(services.recover_exited(&endpoints, Instant::now()).unwrap());
    assert_ne!(
        fs::read_to_string(root.path().join("loopx.chat.pid")).unwrap(),
        old_listener
    );
    assert_eq!(
        probe_on_port(
            ServiceKind::Chat,
            endpoints.port(ServiceKind::Chat),
            runtime.identity.as_ref()
        ),
        Probe::Matching
    );
}

#[test]
fn private_recovery_cannot_start_an_unowned_or_development_service() {
    let mut services = ServiceSet::collect(
        SERVICE_KINDS.map(|_| ServiceOutcome {
            owned: None,
            healed: false,
            scan_roots_notice: None,
            result: Ok(()),
        }),
        SelectedRuntime {
            executable: "must-not-run".into(),
            identity: None,
        },
    )
    .unwrap();
    assert!(!services
        .recover_exited(&ServiceEndpoints::allocate(true).unwrap(), Instant::now())
        .unwrap());
    assert!(!services
        .recover_exited(&ServiceEndpoints::allocate(false).unwrap(), Instant::now())
        .unwrap());
}

#[cfg(target_os = "macos")]
#[test]
fn declared_machine_source_remains_authoritative_while_unloaded() {
    let root = tempfile::tempdir().unwrap();
    assert!(!platform_managed_service_declared(
        Some(root.path().as_os_str()),
        ServiceKind::Chat
    ));
    let launch_agents = root.path().join("Library/LaunchAgents");
    fs::create_dir_all(&launch_agents).unwrap();
    // Even a damaged declaration must not admit a different empty Chat store.
    fs::write(
        launch_agents.join("com.loopx.chat.plist"),
        b"damaged declaration",
    )
    .unwrap();
    assert!(platform_managed_service_declared(
        Some(root.path().as_os_str()),
        ServiceKind::Chat
    ));
}
#[test]
#[cfg(unix)]
fn runtime_alignment_requires_exact_identity_and_keeps_recovery_codes() {
    use std::os::unix::process::ExitStatusExt;
    assert_eq!(
        managed_runtime_alignment_args("/abs/loopx"),
        [
            "--format",
            "json",
            "update",
            "activate",
            "--service",
            "chat",
            "--runtime-executable",
            "/abs/loopx",
        ]
    );
    let identity = serde_json::json!({"release_id":"selected"});
    let output = |payload: serde_json::Value, exit| {
        Some(std::process::Output {
            status: std::process::ExitStatus::from_raw(exit),
            stdout: serde_json::to_vec(&payload).unwrap(),
            stderr: vec![],
        })
    };
    let mut payload = serde_json::json!({"schema_version":"loopx_runtime_service_activation_v1",
        "service":"chat", "ok":true, "status":"aligned", "readiness_verified":true, "runtime_identity":identity});
    assert!(managed_runtime_alignment_result(output(payload.clone(), 0), Some(&identity)).is_ok());
    assert!(managed_runtime_alignment_result(output(payload.clone(), 1), Some(&identity)).is_err());
    let mut wrong_service = payload.clone();
    wrong_service["service"] = "all".into();
    assert_eq!(
        managed_runtime_alignment_result(output(wrong_service, 0), Some(&identity))
            .unwrap_err()
            .to_string(),
        "service_runtime_alignment_unavailable"
    );
    payload["readiness_verified"] = false.into();
    assert!(managed_runtime_alignment_result(output(payload.clone(), 0), Some(&identity)).is_err());
    payload["readiness_verified"] = true.into();
    payload["runtime_identity"] = serde_json::json!({"release_id":"old"});
    assert!(managed_runtime_alignment_result(output(payload.clone(), 0), Some(&identity)).is_err());
    for reason in [
        "native_account_work_pending",
        "native_observer_provider_binding_required",
        "native_observer_provider_upgrade_required",
        "native_observer_requires_target_runtime",
        "chat_work_pending",
        "chat_state_unverified",
        "service_runtime_route_unverified",
        "service_runtime_alignment_failed",
        "service_runtime_rollback_failed",
    ] {
        payload["ok"] = false.into();
        payload["status"] = "deferred".into();
        payload["reason"] = reason.into();
        assert_eq!(
            managed_runtime_alignment_result(output(payload.clone(), 1), Some(&identity))
                .unwrap_err()
                .to_string(),
            reason
        );
    }
    payload["reason"] = "chat_work_pending".into();
    for (ok, status) in [(true, "deferred"), (false, "failed")] {
        payload["ok"] = ok.into();
        payload["status"] = status.into();
        assert_ne!(
            managed_runtime_alignment_result(output(payload.clone(), 1), Some(&identity))
                .unwrap_err()
                .to_string(),
            "chat_work_pending"
        );
    }
    assert_eq!(
        managed_runtime_alignment_result(None, Some(&identity))
            .unwrap_err()
            .to_string(),
        "service_runtime_alignment_unavailable"
    );
}

fn serve_chat_probe(
    endpoints: &ServiceEndpoints,
    responses: impl IntoIterator<Item = serde_json::Value> + Send + 'static,
) -> thread::JoinHandle<()> {
    let listener =
        std::net::TcpListener::bind(("127.0.0.1", endpoints.port(ServiceKind::Chat))).unwrap();
    listener.set_nonblocking(true).unwrap();
    thread::spawn(move || {
        for payload in responses {
            let deadline = Instant::now() + Duration::from_secs(2);
            loop {
                if let Ok((mut stream, _)) = listener.accept() {
                    stream
                        .set_read_timeout(Some(Duration::from_secs(1)))
                        .unwrap();
                    let mut request = [0; 1024];
                    let _ = stream.read(&mut request);
                    let _ = write!(
                        stream,
                        "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{payload}"
                    );
                    break;
                }
                if Instant::now() >= deadline {
                    return;
                }
                thread::sleep(Duration::from_millis(5));
            }
        }
    })
}

#[test]
fn busy_chat_opens_only_the_shared_workbench_without_claiming_the_target_runtime() {
    let runtime = SelectedRuntime {
        executable: "unused".into(),
        identity: Some(serde_json::json!({"release_id":"new"})),
    };
    let mut endpoints = ServiceEndpoints::allocate(true).unwrap();
    endpoints.isolated = false;
    let busy = || Err(ServiceError("chat_work_pending".into()));
    let ready = serde_json::json!({"ok":true,"schema_version":"loopx_chat_readiness_v1",
        "state":"ready","runtime_identity":{"release_id":"old"}});
    let server = serve_chat_probe(
        &endpoints,
        [ready.clone(), ready, serde_json::json!({"ok":true})],
    );
    let no_launch = || panic!("cannot admit the workspace");
    for code in [
        "chat_state_unverified",
        "chat_service_unverified",
        "service_runtime_route_unverified",
        "native_account_work_pending",
    ] {
        assert!(ServiceSet::open_workspace(
            &runtime,
            &endpoints,
            Err(ServiceError(code.into())),
            no_launch
        )
        .is_err());
    }
    endpoints.isolated = true;
    assert!(ServiceSet::open_workspace(&runtime, &endpoints, busy(), no_launch).is_err());
    endpoints.isolated = false;
    endpoints.surface = WorkspaceSurface::LegacyDashboard;
    assert!(ServiceSet::open_workspace(&runtime, &endpoints, busy(), no_launch).is_err());
    endpoints.surface = WorkspaceSurface::Workbench;
    let url: tauri::Url = endpoints.workspace_origin().unwrap().parse().unwrap();
    let pending =
        ServiceSet::open_workspace(&runtime, &endpoints, busy(), || Ok((url.clone(), None)))
            .unwrap();
    assert_eq!(pending.workspace_launch_url(), Some(&url));
    assert!(pending.chat_deferred());
    assert!(pending.runtime_identity().is_none());
    assert!(pending.owned.is_empty() && !pending.healed);

    let failed = ServiceSet::open_workspace(&runtime, &endpoints, busy(), || {
        Err(ServiceError("workbench_build_required".into()))
    });
    assert_eq!(
        failed.err().unwrap().to_string(),
        "workbench_build_required"
    );

    assert!(ServiceSet::open_workspace(&runtime, &endpoints, busy(), no_launch).is_err());
    server.join().unwrap();
}

#[test]
fn connected_runtime_requires_healthy_exact_identity_listener() {
    let identity = serde_json::json!({"schema_version":"loopx_runtime_identity_v1",
        "release_id":"qualified", "source_revision":"a".repeat(40), "package_version":"2.3.0"});
    let runtime = SelectedRuntime {
        executable: "unused-discovery-candidate".into(),
        identity: Some(identity.clone()),
    };
    for (chat_identity, expected) in [
        (identity.clone(), true),
        (serde_json::json!({"release_id":"other"}), false),
    ] {
        let endpoints =
            ServiceEndpoints::allocate_for_surface(true, WorkspaceSurface::LegacyDashboard)
                .unwrap();
        let server = serve_chat_probe(
            &endpoints,
            [
                serde_json::json!({"ok":true,"schema_version":"loopx_chat_readiness_v1",
            "state":"ready","runtime_identity":chat_identity}),
            ],
        );
        assert_eq!(runtime_ready(&runtime, &endpoints), expected);
        server.join().unwrap();
    }
    let endpoints = ServiceEndpoints::allocate(true).unwrap();
    assert!(
        !runtime_ready(&runtime, &endpoints),
        "a qualified install alone is not readiness"
    );
    assert!(!runtime_ready(
        &SelectedRuntime {
            executable: "unused".into(),
            identity: None
        },
        &endpoints
    ));
}

#[test]
fn workbench_launch_url_parser_validates_loopback_origin_and_errors() {
    let frag = format!("#{}={}", "token", "fixture");
    let ok_url = format!("http://127.0.0.1:8796/{frag}");
    let ok = parse_workbench_launch_url(
        &serde_json::json!({
            "ok": true,
            "url": "http://127.0.0.1:8796",
            "access_url": ok_url,
        })
        .to_string(),
        8796,
    )
    .unwrap();
    assert_eq!(ok.as_str(), ok_url);

    for bad in [
        r#"{"ok":false,"error":"port busy"}"#.to_string(),
        serde_json::json!({"ok": true, "access_url": format!("https://127.0.0.1:8796/{frag}")}).to_string(),
        serde_json::json!({"ok": true, "access_url": format!("http://127.0.0.1:9999/{frag}")}).to_string(),
        serde_json::json!({"ok": true, "access_url": format!("http://example.invalid:8796/{frag}")}).to_string(),
        "not-json".to_string(),
    ] {
        assert!(parse_workbench_launch_url(&bad, 8796).is_err(), "{bad}");
    }

    for code in ["workbench_not_installed", "workbench_build_required"] {
        let error = parse_workbench_launch_url(
            &serde_json::json!({"ok": false, "error_code": code, "error": "human detail"})
                .to_string(),
            8796,
        )
        .unwrap_err();
        assert_eq!(error.to_string(), code);
        assert_eq!(activation_error_code(&error.to_string()), Some(code));
        assert!(terminal_service_error(code));
        assert!(!runtime_alignment_error(code));
    }
}

#[cfg(not(windows))]
#[test]
fn foreign_listener_on_shared_port_returns_service_port_occupied_without_stopping_it() {
    let fixture_root = std::env::temp_dir().join(format!(
        "loopx-foreign-port-occupied-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir_all(&fixture_root).expect("create foreign fixture dir");
    let foreign_executable = fixture_root.join("foreign-server");
    let (mut foreign, port) =
        spawn_listener_fixture(&foreign_executable, "chat", r#"{"detail":"Not Found"}"#);
    wait_for_probe(ServiceKind::Chat, port, None, Probe::Foreign);

    let runtime = SelectedRuntime {
        executable: fixture_root.join("loopx").to_string_lossy().into_owned(),
        identity: None,
    };
    let mut owned = None;
    let mut healed = false;
    let mut notice = None;
    let error = connect_service_on_port(
        ServiceKind::Chat,
        port,
        &runtime,
        None,
        &mut owned,
        &mut healed,
        &mut notice,
    )
    .expect_err("foreign listener must return service_port_occupied");
    assert_eq!(error.to_string(), "service_port_occupied");
    assert_eq!(
        activation_error_code(&error.to_string()),
        Some("service_port_occupied")
    );
    assert!(!terminal_service_error("service_port_occupied"));
    assert!(!runtime_alignment_error("service_port_occupied"));
    assert!(retry_backoff_service_error("service_port_occupied"));
    assert!(owned.is_none());
    assert!(!healed);
    assert!(notice.is_none());
    assert!(
        foreign
            .try_wait()
            .expect("foreign listener status")
            .is_none(),
        "LoopX must never stop a non-LoopX listener"
    );

    foreign.kill().expect("stop foreign fixture");
    foreign.wait().expect("reap foreign fixture");
    fs::remove_dir_all(&fixture_root).expect("remove foreign fixture dir");
}

#[cfg(unix)]
#[test]
fn shared_workbench_uses_cli_launch_preferences_and_reported_port() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap();
    let cli = dir.path().join("loopx");
    fs::write(
        &cli,
        r#"#!/bin/sh
[ "$*" = "--format json workbench start" ] || exit 2
echo '{"ok":true,"state":"running","service":"loopx-workbench","instance_id":"fixture","url":"http://127.0.0.1:8787","access_url":"http://127.0.0.1:8787/?session=fixture"}'
"#,
    ).unwrap();
    fs::set_permissions(&cli, fs::Permissions::from_mode(0o700)).unwrap();
    let runtime = SelectedRuntime {
        executable: cli.to_string_lossy().into_owned(),
        identity: None,
    };
    let shared = ServiceEndpoints::allocate(false).unwrap();
    let (launch, state) = start_workbench(&runtime, &shared, None, None).unwrap();
    assert!(state.is_none());
    assert_eq!(
        launch.url.as_str(),
        "http://127.0.0.1:8787/?session=fixture"
    );
}

#[test]
fn shared_workbench_requires_one_running_loopback_origin() {
    let receipt = serde_json::json!({
        "ok": true, "service": "loopx-workbench", "state": "running", "instance_id": "fixture",
        "url": "http://127.0.0.1:8796", "access_url": "http://127.0.0.1:8796/?session=fixture"
    });
    assert!(parse_workbench_launch(&receipt.to_string(), None).is_ok());
    assert!(parse_workbench_launch(&receipt.to_string(), Some(8787)).is_err());
    for (field, value) in [
        ("service", "other"),
        ("state", "stopping"),
        ("instance_id", ""),
        ("url", "http://127.0.0.1:8787"),
        ("access_url", "http://127.0.0.1:8787"),
        ("access_url", "http://user@127.0.0.1:8796/"),
    ] {
        let mut invalid = receipt.clone();
        invalid[field] = value.into();
        assert!(
            parse_workbench_launch(&invalid.to_string(), None).is_err(),
            "{field}"
        );
    }
    for url in [
        "https://127.0.0.1:8787",
        "http://example.invalid:8787",
        "http://127.0.0.1:0",
    ] {
        let mut invalid = receipt.clone();
        invalid["url"] = url.into();
        invalid["access_url"] = url.into();
        assert!(parse_workbench_launch(&invalid.to_string(), None).is_err());
    }
    let mut missing = receipt;
    missing.as_object_mut().unwrap().remove("url");
    assert!(parse_workbench_launch(&missing.to_string(), None).is_err());
}
