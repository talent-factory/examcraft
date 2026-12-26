import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { PromptLibrary } from './PromptLibrary';
import { PromptEditor } from './PromptEditor';
import { PromptVersionHistory } from './PromptVersionHistory';
import { SemanticSearchTester } from './SemanticSearchTester';
import { Box, Paper, Tabs, Tab } from '@mui/material';
import { LibraryBooks, Search } from '@mui/icons-material';

type ViewMode = 'library' | 'editor' | 'versions' | 'search';

export const PromptManagement: React.FC = () => {
  const { t } = useTranslation();
  const [viewMode, setViewMode] = useState<ViewMode>('library');
  const [selectedPromptId, setSelectedPromptId] = useState<string | undefined>();
  const [selectedPromptName, setSelectedPromptName] = useState<string>('');

  const handleEditPrompt = (promptId: string) => {
    setSelectedPromptId(promptId);
    setViewMode('editor');
  };

  const handleCreateNew = () => {
    setSelectedPromptId(undefined);
    setViewMode('editor');
  };

  const handleSaveComplete = () => {
    setViewMode('library');
    setSelectedPromptId(undefined);
  };

  const handleCancel = () => {
    setViewMode('library');
    setSelectedPromptId(undefined);
  };

  const handleShowVersions = (promptId: string, promptName: string) => {
    setSelectedPromptId(promptId);
    setSelectedPromptName(promptName);
    setViewMode('versions');
  };

  const handleBackToLibrary = () => {
    setViewMode('library');
    setSelectedPromptId(undefined);
    setSelectedPromptName('');
  };

  return (
    <Box>
      {/* Tab Navigation for different views */}
      {viewMode === 'library' && (
        <Box>
          <Paper elevation={2} sx={{ mb: 3 }}>
            <Tabs value={0} variant="fullWidth">
              <Tab label={t('admin.promptManagement.tabLibrary')} icon={<LibraryBooks />} />
              <Tab
                label={t('admin.promptManagement.tabSearch')}
                icon={<Search />}
                onClick={() => setViewMode('search')}
              />
            </Tabs>
          </Paper>
          <PromptLibrary
            onEditPrompt={handleEditPrompt}
            onCreateNew={handleCreateNew}
            onShowVersions={handleShowVersions}
          />
        </Box>
      )}

      {viewMode === 'search' && (
        <Box>
          <Paper elevation={2} sx={{ mb: 3 }}>
            <Tabs value={1} variant="fullWidth">
              <Tab
                label={t('admin.promptManagement.tabLibrary')}
                icon={<LibraryBooks />}
                onClick={() => setViewMode('library')}
              />
              <Tab label={t('admin.promptManagement.tabSearch')} icon={<Search />} />
            </Tabs>
          </Paper>
          <SemanticSearchTester />
        </Box>
      )}

      {viewMode === 'editor' && (
        <PromptEditor
          promptId={selectedPromptId}
          onSave={handleSaveComplete}
          onCancel={handleCancel}
        />
      )}

      {viewMode === 'versions' && selectedPromptId && (
        <PromptVersionHistory
          promptId={selectedPromptId}
          promptName={selectedPromptName}
          onBack={handleBackToLibrary}
        />
      )}
    </Box>
  );
};
