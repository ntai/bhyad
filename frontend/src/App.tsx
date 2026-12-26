import { useEffect, useState } from "react";
import { Refine, Authenticated } from "@refinedev/core";
import { DevtoolsPanel, DevtoolsProvider } from "@refinedev/devtools";
import { RefineKbar, RefineKbarProvider } from "@refinedev/kbar";
import {
  DashboardOutlined,
  DesktopOutlined,
  HddOutlined,
  ClusterOutlined,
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
import { BrowserRouter, Navigate, Route, Routes, Outlet } from "react-router";
import routerProvider, {
  NavigateToResource,
  UnsavedChangesNotifier,
  DocumentTitleHandler,
} from "@refinedev/react-router";
import { VmList, VmShow, VmCreatePage, VmEditPage } from "./pages/vms";
import { IsoLibrary } from "./pages/isos";
import { PresetsPage } from "./pages/presets";
import { SwitchList } from "./pages/switches";
import { SettingsPage } from "./pages/settings";
import { UsersPage } from "./pages/users";
import { Dashboard } from "./pages/dashboard";
import { Login } from "./pages/login";
import { ColorModeContextProvider } from "./contexts/color-mode";
import { Header } from "./components/header";
import { dataProvider } from "./providers/data";
import { authProvider, canOperate } from "./providers/auth";
import { i18nProvider } from "./providers/i18n";
import { initKeycloak } from "./providers/keycloak";

function App() {
  // canOperate() reads keycloak.realmAccess synchronously — on the very
  // first render that's always before Keycloak's async init() (fetching
  // the token/roles) resolves, so a plain `const operator = canOperate()`
  // freezes at "false" forever: nothing else ever causes this top-level
  // component to re-render. initKeycloak() is memoized (providers/
  // keycloak.ts), so this just awaits the same promise authProvider.check()
  // already triggers — once it resolves, re-read the real role.
  const [operator, setOperator] = useState(canOperate());
  useEffect(() => {
    initKeycloak().then(() => setOperator(canOperate()));
  }, []);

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
                    meta: { label: "Users", hide: !operator, icon: <TeamOutlined /> },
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
                    </Route>
                    <Route path="/templates" element={<PresetsPage />} />
                    <Route path="/storage" element={<IsoLibrary />} />
                    <Route path="/switches" element={<SwitchList />} />
                    <Route path="/settings" element={<SettingsPage />} />
                    <Route
                      path="/users"
                      element={operator ? <UsersPage /> : <Navigate to="/" replace />}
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
