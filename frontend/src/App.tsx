import React from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { AppShell } from './components/layout/AppShell';
import { SettingsModal } from './components/settings/SettingsModal';
import { BrowserControlView } from './components/views/BrowserControlView';
import { CrossWebsiteView } from './components/views/CrossWebsiteView';
import { DashboardView } from './components/views/DashboardView';
import { DocumentIntelligenceView } from './components/views/DocumentIntelligenceView';
import { ExecutionVerificationView } from './components/views/ExecutionVerificationView';
import { GeneratedFilesView } from './components/views/GeneratedFilesView';
import { ReportsHistoryView } from './components/views/ReportsHistoryView';
import { TaskCentreView } from './components/views/TaskCentreView';
import { WorkflowsView } from './components/views/WorkflowsView';
import { OperatorProvider, useOperator } from './context/OperatorContext';

const ActiveWorkspace: React.FC = () => {
  const { activeSection } = useOperator();

  const renderView = () => {
    switch (activeSection) {
      case 'dashboard':
        return <DashboardView />;
      case 'task-centre':
        return <TaskCentreView />;
      case 'workflows':
        return <WorkflowsView />;
      case 'browser-control':
        return <BrowserControlView />;
      case 'execution-verification':
        return <ExecutionVerificationView />;
      case 'reports-history':
        return <ReportsHistoryView />;
      case 'document-intelligence':
        return <DocumentIntelligenceView />;
      case 'cross-website':
        return <CrossWebsiteView />;
      case 'generated-files':
        return <GeneratedFilesView />;
      default:
        return <DashboardView />;
    }
  };

  return (
    <AppShell>
      <AnimatePresence mode="wait">
        <motion.div
          key={activeSection}
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -6 }}
          transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
        >
          {renderView()}
        </motion.div>
      </AnimatePresence>
      <SettingsModal />
    </AppShell>
  );
};

export function App() {
  return (
    <OperatorProvider>
      <ActiveWorkspace />
    </OperatorProvider>
  );
}

export default App;
