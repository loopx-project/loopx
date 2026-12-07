use std::{ffi::OsStr, net::TcpListener};

use crate::services::{ServiceKind, SERVICE_KINDS};

/// Desktop workspace UI surface. Workbench is the default; LegacyDashboard is an
/// explicit opt-in escape hatch (`LOOPX_DESKTOP_SURFACE=legacy|dashboard`) while
/// remaining legacy dashboard panels are absorbed and retired.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum WorkspaceSurface {
    Workbench,
    LegacyDashboard,
}

impl WorkspaceSurface {
    pub fn from_env(value: Option<&OsStr>) -> std::io::Result<Self> {
        let Some(raw) = value else {
            return Ok(Self::Workbench);
        };
        let normalized = raw.to_string_lossy().trim().to_ascii_lowercase();
        match normalized.as_str() {
            "" | "workbench" => Ok(Self::Workbench),
            "legacy" | "dashboard" => Ok(Self::LegacyDashboard),
            _ => Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "LOOPX_DESKTOP_SURFACE must be workbench, legacy, or dashboard",
            )),
        }
    }
}

/// A native window keeps one endpoint set across runtime repairs. Normal
/// windows share the machine services; explicit private endpoints are opt-in.
#[derive(Clone, Copy)]
pub(crate) struct ServiceEndpoints {
    status: u16,
    chat: u16,
    workbench: u16,
    pub isolated: bool,
    pub surface: WorkspaceSurface,
}

impl ServiceEndpoints {
    #[cfg(test)]
    pub fn for_window(private_endpoints: Option<&OsStr>) -> std::io::Result<Self> {
        Self::for_window_with_surface(private_endpoints, None)
    }

    pub fn for_window_with_surface(
        private_endpoints: Option<&OsStr>,
        surface_override: Option<&OsStr>,
    ) -> std::io::Result<Self> {
        let isolated = match private_endpoints {
            None => false,
            Some(value) if value == "0" => false,
            Some(value) if value == "1" => true,
            _ => {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidInput,
                    "LOOPX_DESKTOP_PRIVATE_ENDPOINTS must be 0 or 1",
                ))
            }
        };
        let surface = WorkspaceSurface::from_env(surface_override)?;
        Self::allocate_for_surface(isolated, surface)
    }

    #[cfg(test)]
    pub fn allocate(isolated: bool) -> std::io::Result<Self> {
        Self::allocate_for_surface(isolated, WorkspaceSurface::Workbench)
    }

    pub fn allocate_for_surface(
        isolated: bool,
        surface: WorkspaceSurface,
    ) -> std::io::Result<Self> {
        if !isolated {
            return Ok(Self {
                status: 8766,
                chat: 8767,
                workbench: 8796,
                isolated,
                surface,
            });
        }
        // Keep all reservations until distinct ports have been chosen.
        // The CLI owns binding; an intervening listener fails closed at start.
        let status = reserve_private_endpoint()?;
        let chat = reserve_private_endpoint()?;
        let workbench = reserve_private_endpoint()?;
        Ok(Self {
            status: status.local_addr()?.port(),
            chat: chat.local_addr()?.port(),
            workbench: workbench.local_addr()?.port(),
            isolated,
            surface,
        })
    }

    #[cfg(all(test, unix))]
    pub(crate) fn allocate_recovery_fixture() -> std::io::Result<Self> {
        // Keep the recovery fixtures outside the default ephemeral port range.
        // A parallel test's bind-to-zero must not take the port between this
        // reservation and the simulated Core child binding it.
        let start = 20_000 + (std::process::id() % 128) as u16 * 32;
        let mut available =
            (start..start + 32).filter_map(|port| TcpListener::bind(("127.0.0.1", port)).ok());
        let mut reserve = || {
            available.next().ok_or_else(|| {
                std::io::Error::new(
                    std::io::ErrorKind::AddrInUse,
                    "no free loopback port for the service recovery fixture",
                )
            })
        };
        let status = reserve()?;
        let chat = reserve()?;
        let workbench = reserve()?;
        Ok(Self {
            status: status.local_addr()?.port(),
            chat: chat.local_addr()?.port(),
            workbench: workbench.local_addr()?.port(),
            isolated: true,
            surface: WorkspaceSurface::LegacyDashboard,
        })
    }

    pub fn port(self, kind: ServiceKind) -> u16 {
        match kind {
            ServiceKind::Status => self.status,
            ServiceKind::Chat => self.chat,
        }
    }

    pub fn workbench_port(self) -> u16 {
        self.workbench
    }

    pub fn required_services(self) -> &'static [ServiceKind] {
        const WORKBENCH_CORE_ONLY: [ServiceKind; 1] = [ServiceKind::Chat];
        match self.surface {
            WorkspaceSurface::Workbench => &WORKBENCH_CORE_ONLY,
            WorkspaceSurface::LegacyDashboard => &SERVICE_KINDS,
        }
    }

    #[cfg(any(not(dev), test))]
    pub fn workspace_origin(self) -> String {
        match self.surface {
            WorkspaceSurface::Workbench => format!("http://127.0.0.1:{}/", self.workbench),
            WorkspaceSurface::LegacyDashboard => format!("http://127.0.0.1:{}/chat/", self.chat),
        }
    }
}

fn reserve_private_endpoint() -> std::io::Result<TcpListener> {
    // A host may customize its ephemeral range to include the CLI ports.
    for _ in 0..8 {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        if ![8766, 8767, 8796].contains(&listener.local_addr()?.port()) {
            return Ok(listener);
        }
    }
    Err(std::io::Error::new(
        std::io::ErrorKind::AddrInUse,
        "could not reserve a private LoopX endpoint outside the CLI ports",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordinary_window_defaults_to_workbench_and_shares_machine_service_addresses() {
        for choice in [None, Some(OsStr::new("0"))] {
            let endpoints = ServiceEndpoints::for_window(choice).unwrap();
            assert_eq!(endpoints.surface, WorkspaceSurface::Workbench);
            assert_eq!(endpoints.port(ServiceKind::Status), 8766);
            assert_eq!(endpoints.port(ServiceKind::Chat), 8767);
            assert_eq!(endpoints.workbench_port(), 8796);
            assert_eq!(endpoints.required_services(), &[ServiceKind::Chat]);
            assert_eq!(endpoints.workspace_origin(), "http://127.0.0.1:8796/");
            assert!(!endpoints.isolated);
        }
        assert!(
            ServiceEndpoints::for_window(Some(OsStr::new("1")))
                .unwrap()
                .isolated
        );
    }

    #[test]
    fn explicit_legacy_surface_preserves_dashboard_origin_and_dual_services() {
        for choice in ["legacy", "dashboard", "LEGACY"] {
            let endpoints =
                ServiceEndpoints::for_window_with_surface(None, Some(OsStr::new(choice))).unwrap();
            assert_eq!(endpoints.surface, WorkspaceSurface::LegacyDashboard);
            assert_eq!(
                endpoints.required_services(),
                &[ServiceKind::Status, ServiceKind::Chat]
            );
            assert_eq!(endpoints.workspace_origin(), "http://127.0.0.1:8767/chat/");
        }
        let invalid =
            ServiceEndpoints::for_window_with_surface(None, Some(OsStr::new("unknown"))).err();
        assert_eq!(invalid.unwrap().kind(), std::io::ErrorKind::InvalidInput);
    }

    #[test]
    fn invalid_private_endpoint_choice_cannot_fall_through_to_machine_state() {
        for choice in ["", "true", "yes", "2"] {
            assert_eq!(
                ServiceEndpoints::for_window(Some(OsStr::new(choice)))
                    .err()
                    .unwrap()
                    .kind(),
                std::io::ErrorKind::InvalidInput
            );
        }
    }

    #[test]
    fn vite_keeps_its_proxy_endpoints() {
        let endpoints = ServiceEndpoints::allocate(false).unwrap();
        assert_eq!(endpoints.port(ServiceKind::Status), 8766);
        assert_eq!(endpoints.port(ServiceKind::Chat), 8767);
        assert_eq!(endpoints.workbench_port(), 8796);
        assert!(!endpoints.isolated);
    }

    #[test]
    fn packaged_windows_do_not_use_shared_or_duplicate_endpoints() {
        let endpoints = ServiceEndpoints::allocate(true).unwrap();
        assert!(endpoints.isolated);
        assert_ne!(endpoints.status, endpoints.chat);
        assert_ne!(endpoints.chat, endpoints.workbench);
        assert_ne!(endpoints.status, endpoints.workbench);
        assert!(![8766, 8767, 8796].contains(&endpoints.status));
        assert!(![8766, 8767, 8796].contains(&endpoints.chat));
        assert!(![8766, 8767, 8796].contains(&endpoints.workbench));
        assert_eq!(
            endpoints.workspace_origin(),
            format!("http://127.0.0.1:{}/", endpoints.workbench)
        );
        let legacy =
            ServiceEndpoints::allocate_for_surface(true, WorkspaceSurface::LegacyDashboard)
                .unwrap();
        assert_eq!(
            legacy.workspace_origin(),
            format!("http://127.0.0.1:{}/chat/", legacy.chat)
        );
    }
}
