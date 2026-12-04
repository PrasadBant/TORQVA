// Configuration: four sections and a backup, in one tab. The section is part of the URL (#/device/configuration/<section>).
import React from 'react';
import { Tabs, TabPanel } from '../components/components.jsx';
import { PinMapping } from './PinMapping.jsx';
import { Calibration } from './Calibration.jsx';
import { MotorConfig } from './MotorConfig.jsx';
import { Peripherals } from './Peripherals.jsx';
import { BackupRestore } from './BackupRestore.jsx';

import { CONFIG_SECTIONS } from './hwTabs.js';
const TABS = [{ key: 'pins', label: 'Pin Mapping' }, { key: 'calibration', label: 'Sensor Calibration' }, { key: 'motor', label: 'Motor Configuration' }, { key: 'peripherals', label: 'Peripherals' }];

export function ConfigurationTab({ stream, role, sub, onSub }) {
  const section = CONFIG_SECTIONS.includes(sub) ? sub : 'pins';
  return (
    <div className="hw-page" data-testid="hw-configuration">
      <Tabs label="Configuration sections" idBase="tq-cfg" value={section} onChange={onSub} tabs={TABS} />
      <TabPanel tab={section} idBase="tq-cfg">
        {section === 'pins' && <PinMapping stream={stream} />}
        {section === 'calibration' && <Calibration role={role} />}
        {section === 'motor' && <MotorConfig role={role} />}
        {section === 'peripherals' && <Peripherals stream={stream} role={role} />}
      </TabPanel>
      <BackupRestore role={role} />
    </div>);
}
