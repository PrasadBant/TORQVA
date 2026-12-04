// Hardware Manager: four tabs and nothing else. The backend owns the one transport, the registry and the evidence; this page reads and asks.
//   Connections · Hardware · Configuration · Diagnostics
// Firmware Manager owns flashing, OTA and firmware history; the two share the bridge, the authentication and the operation lock.
import React, { Suspense } from 'react';
import { Usb, Cpu, SlidersHorizontal, Activity } from 'lucide-react';
import { PageHead, Pill, Tabs, TabPanel } from '../components/components.jsx';
import { ConnectionsTab } from './ConnectionsTab.jsx';
import { HardwareTab } from './HardwareTab.jsx';
import { ConfigurationTab } from './ConfigurationTab.jsx';
import { DiagnosticsTab } from './DiagnosticsTab.jsx';
import '../app/styles/hardware.css';

import { HW_TABS } from './hwTabs.js';
import { HwBoundary } from './HwBoundary.jsx';
const TABS = [{ key: 'connections', label: 'Connections', icon: Usb }, { key: 'hardware', label: 'Hardware', icon: Cpu },
  { key: 'configuration', label: 'Configuration', icon: SlidersHorizontal }, { key: 'diagnostics', label: 'Diagnostics', icon: Activity }];

export function HardwareManager({ stream, role, user, simMode, physicalMode, tab, sub, onTab, onSub, auditRows, auditError }) {
  const t = HW_TABS.includes(tab) ? tab : 'connections';
  return (
    <div className="hw-shell">
      <PageHead title="Hardware Manager" right={<Pill tone="info">{physicalMode ? 'Physical mode' : 'Simulation mode'}</Pill>} />
      <Tabs label="Hardware Manager sections" idBase="tq-dev" value={t} onChange={onTab} tabs={TABS} />
      <TabPanel tab={t} idBase="tq-dev">
        <HwBoundary resetKey={`${t}/${sub}`}>
        {t === 'connections' && <ConnectionsTab stream={stream} role={role} physicalMode={physicalMode} simMode={simMode} />}
        {t === 'hardware' && <HardwareTab stream={stream} role={role} />}
        {t === 'configuration' && <ConfigurationTab stream={stream} role={role} sub={sub} onSub={onSub} />}
        {t === 'diagnostics' && <DiagnosticsTab stream={stream} role={role} user={user} auditRows={auditRows} auditError={auditError} />}
        </HwBoundary>
      </TabPanel>
    </div>);
}
