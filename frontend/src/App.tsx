import { Refine, Authenticated } from "@refinedev/core";
import { DevtoolsPanel, DevtoolsProvider } from "@refinedev/devtools";
import { RefineKbar, RefineKbarProvider } from "@refinedev/kbar";
import {
  DashboardOutlined,
  DesktopOutlined,
  HddOutlined,
  ClusterOutlined,
  ContainerOutlined,
  RocketOutlined,
  SettingOutlined,
  TeamOutlined,
} from "@ant-design/icons";

import {
  ErrorComponent,
  useNotificationProvider,
  ThemedLayout,
  ThemedSider,
} from "@refinedev/antd";
import "@refinedev/antd/dist/reset.css";

import { App as AntdApp } from "antd";
import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes, Outlet } from "react-router";
import routerProvider, {
  NavigateToResource,
  UnsavedChangesNotifier,
  DocumentTitleHandler,
} from "@refinedev/react-router";
import { VmList, VmShow, VmCreatePage, VmEditPage } from "./pages/vms";
import { IsoLibrary } from "./pages/isos";
import { PresetsPage } from "./pages/presets";
import { JailsPage } from "./pages/jails";
import { SwitchList } from "./pages/switches";
import { SettingsPage } from "./pages/settings";
import { UsersPage } from "./pages/users";
import { Dashboard } from "./pages/dashboard";
import { Login } from "./pages/login";
import { ColorModeContextProvider } from "./contexts/color-mode";
import { Header } from "./components/header";
import { dataProvider } from "./providers/data";
import { authProvider } from "./providers/auth";
import { i18nProvider } from "./providers/i18n";
import { AUTH_BACKEND } from "./providers/constants";

// Loaded on demand: the terminal and VNC libraries are only needed here.
const VmConsole = lazy(() =>
  import("./pages/vms/console").then((m) => ({ default: m.VmConsole })),
);
const JailConsole = lazy(() =>
  import("./pages/jails/console").then((m) => ({ default: m.JailConsole })),
);

// The Users page manages Keycloak accounts via its Admin API — meaningless
// (and would just 503) under the local/PAM backend, so it's hidden there
// rather than registered at all.
const usersEnabled = AUTH_BACKEND !== "local";

function App() {
  return (
    <BrowserRouter>
      <RefineKbarProvider>
        <ColorModeContextProvider>
          <AntdApp>
            <DevtoolsProvider>
              <Refine
                notificationProvider={useNotificationProvider}
                routerProvider={routerProvider}
                dataProvider={dataProvider}
                authProvider={authProvider}
                i18nProvider={i18nProvider}
                resources={[
                  {
                    name: "dashboard",
                    list: "/",
                    meta: { label: "Dashboard", icon: <DashboardOutlined /> },
                  },
                  {
                    name: "vms",
                    list: "/vms",
                    show: "/vms/show/:id",
                    create: "/vms/create",
                    edit: "/vms/edit/:id",
                    meta: { label: "VMs", icon: <DesktopOutlined /> },
                  },
                  {
                    name: "presets",
                    list: "/templates",
                    meta: { label: "Templates", icon: <RocketOutlined /> },
                  },
                  {
                    name: "jails",
                    list: "/jails",
                    meta: { label: "Jails", icon: <ContainerOutlined /> },
                  },
                  {
                    name: "isos",
                    list: "/storage",
                    meta: { label: "Storage", icon: <HddOutlined /> },
                  },
                  {
                    name: "switches",
                    list: "/switches",
                    meta: { label: "Switches", icon: <ClusterOutlined /> },
                  },
                  {
                    name: "settings",
                    list: "/settings",
                    meta: { label: "Settings", icon: <SettingOutlined /> },
                  },
                  {
                    name: "users",
                    list: "/users",
                    meta: { label: "Users", hide: !usersEnabled, icon: <TeamOutlined /> },
                  },
                ]}
                options={{
                  syncWithLocation: true,
                  warnWhenUnsavedChanges: true,
                  projectId: "jmSdSE-qQGydx-SNaJbS",
                  title: {
                    text: "Bhyad",
                    icon: <img src="/bhyad-icon.svg" alt="" style={{ width: 24, height: 24 }} />,
                  },
                }}
              >
                <Routes>
                  <Route
                    element={
                      <Authenticated key="authenticated" redirectOnFail="/login">
                        <ThemedLayout
                          Header={() => <Header sticky />}
                          Sider={(props) => <ThemedSider {...props} fixed />}
                        >
                          <Outlet />
                        </ThemedLayout>
                      </Authenticated>
                    }
                  >
                    <Route index element={<Dashboard />} />
                    <Route path="/vms">
                      <Route index element={<VmList />} />
                      <Route path="create" element={<VmCreatePage />} />
                      <Route path="edit/:id" element={<VmEditPage />} />
                      <Route path="show/:id" element={<VmShow />} />
                      <Route
                        path="console/:id"
                        element={
                          <Suspense fallback={null}>
                            <VmConsole />
                          </Suspense>
                        }
                      />
                    </Route>
                    <Route path="/templates" element={<PresetsPage />} />
                    <Route path="/jails" element={<JailsPage />} />
                    <Route
                      path="/jails/console/:id"
                      element={
                        <Suspense fallback={null}>
                          <JailConsole />
                        </Suspense>
                      }
                    />
                    <Route path="/storage" element={<IsoLibrary />} />
                    <Route path="/switches" element={<SwitchList />} />
                    <Route path="/settings" element={<SettingsPage />} />
                    <Route
                      path="/users"
                      element={usersEnabled ? <UsersPage /> : <Navigate to="/" replace />}
                    />
                    <Route path="*" element={<ErrorComponent />} />
                  </Route>
                  <Route
                    element={
                      <Authenticated key="auth-pages" fallback={<Outlet />}>
                        <NavigateToResource resource="dashboard" />
                      </Authenticated>
                    }
                  >
                    <Route path="/login" element={<Login />} />
                  </Route>
                </Routes>

                <RefineKbar />
                <UnsavedChangesNotifier />
                <DocumentTitleHandler />
              </Refine>
              <DevtoolsPanel />
            </DevtoolsProvider>
          </AntdApp>
        </ColorModeContextProvider>
      </RefineKbarProvider>
    </BrowserRouter>
  );
}

export default App;
