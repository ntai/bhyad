import { Refine, Authenticated } from "@refinedev/core";
import { DevtoolsPanel, DevtoolsProvider } from "@refinedev/devtools";
import { RefineKbar, RefineKbarProvider } from "@refinedev/kbar";

import {
  ErrorComponent,
  useNotificationProvider,
  ThemedLayout,
  ThemedSider,
} from "@refinedev/antd";
import "@refinedev/antd/dist/reset.css";

import { App as AntdApp } from "antd";
import { BrowserRouter, Route, Routes, Outlet } from "react-router";
import routerProvider, {
  NavigateToResource,
  UnsavedChangesNotifier,
  DocumentTitleHandler,
} from "@refinedev/react-router";
import { VmList, VmShow, VmCreatePage, VmEditPage } from "./pages/vms";
import { IsoLibrary } from "./pages/isos";
import { SwitchList } from "./pages/switches";
import { SettingsPage } from "./pages/settings";
import { Dashboard } from "./pages/dashboard";
import { Login } from "./pages/login";
import { ColorModeContextProvider } from "./contexts/color-mode";
import { Header } from "./components/header";
import { dataProvider } from "./providers/data";
import { authProvider } from "./providers/auth";
import { i18nProvider } from "./providers/i18n";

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
                    meta: { label: "Dashboard" },
                  },
                  {
                    name: "vms",
                    list: "/vms",
                    show: "/vms/show/:id",
                    create: "/vms/create",
                    edit: "/vms/edit/:id",
                    meta: { label: "VMs" },
                  },
                  {
                    name: "isos",
                    list: "/isos",
                    meta: { label: "Storage" },
                  },
                  {
                    name: "switches",
                    list: "/switches",
                    meta: { label: "Switches" },
                  },
                  {
                    name: "settings",
                    list: "/settings",
                    meta: { label: "Settings" },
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
                    <Route path="/isos" element={<IsoLibrary />} />
                    <Route path="/switches" element={<SwitchList />} />
                    <Route path="/settings" element={<SettingsPage />} />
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
