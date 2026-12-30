import React, { useState, useEffect, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Container,
  Typography,
  Box,
  Paper,
  Button,
  TextField,
  Card,
  CardContent,
  CardActions,
  Grid,
  Chip,
  CircularProgress,
  Alert,
  FormControl,
  InputLabel,
  Select,
  MenuItem,
  SelectChangeEvent
} from '@mui/material';
import { Add, Search, Edit, Delete, History } from '@mui/icons-material';
import { promptsApi, Prompt } from '../../api/promptsApi';
import { translateError } from '../../errors';
import { PromptVisibility } from '../../types/prompt';
import type { TFunction } from 'i18next';
import { usePromptActivation } from './usePromptActivation';
import { WiderVersionsAlert } from './WiderVersionsAlert';

/** TF-410/TF-641: small chip describing a prompt's visibility tier. */
const renderVisibilityChip = (prompt: Prompt, t: TFunction) => {
  if (prompt.visibility === PromptVisibility.SYSTEM) {
    return (
      <Chip
        label={t('admin.promptLibrary.visibilitySystem')}
        size="small"
        color="secondary"
        variant="outlined"
      />
    );
  }
  if (prompt.visibility === PromptVisibility.TEAM) {
    return (
      <Chip
        label={t('admin.promptLibrary.visibilityTeam')}
        size="small"
        color="primary"
        variant="outlined"
      />
    );
  }
  if (prompt.visibility === PromptVisibility.INSTITUTION) {
    return (
      <Chip
        label={
          prompt.is_institution_default
            ? t('admin.promptLibrary.visibilityInstitutionDefault')
            : t('admin.promptLibrary.visibilityInstitution')
        }
        size="small"
        color="info"
        variant="outlined"
      />
    );
  }
  if (prompt.visibility === PromptVisibility.PRIVATE) {
    return (
      <Chip
        label={t('admin.promptLibrary.visibilityPrivate')}
        size="small"
        color="default"
        variant="outlined"
      />
    );
  }
  return null;
};

interface PromptLibraryProps {
  onEditPrompt?: (promptId: string) => void;
  onCreateNew?: () => void;
  onShowVersions?: (promptId: string, promptName: string) => void;
}

export const PromptLibrary: React.FC<PromptLibraryProps> = ({
  onEditPrompt,
  onCreateNew,
  onShowVersions
}) => {
  const { t } = useTranslation();
  const [prompts, setPrompts] = useState<Prompt[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [categoryFilter, setCategoryFilter] = useState<string>('all');
  const [statusFilter, setStatusFilter] = useState<string>('all'); // all, active, inactive

  const [stillWider, setStillWider] = useState<Prompt>();
  const { activate, activationDialog } = usePromptActivation();

  const loadPrompts = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);

      // Build filters
      const filters: any = {};
      if (categoryFilter !== 'all') {
        filters.category = categoryFilter;
      }
      // Don't filter by is_active - we want to see all prompts
      // Filter will be applied in UI

      const data = await promptsApi.listPrompts(filters);

      // Apply status filter in frontend
      let filteredData = data;
      if (statusFilter === 'active') {
        filteredData = data.filter(p => p.is_active);
      } else if (statusFilter === 'inactive') {
        filteredData = data.filter(p => !p.is_active);
      }

      setPrompts(filteredData);
    } catch (err) {
      setError(translateError(err, t, 'admin.promptLibrary.failedLoad'));
    } finally {
      setLoading(false);
    }
  }, [categoryFilter, statusFilter]);

  useEffect(() => {
    loadPrompts();
  }, [loadPrompts]);

  const handleDelete = async (id: string) => {
    if (!window.confirm(t('admin.promptLibrary.confirmDelete'))) {
      return;
    }

    try {
      await promptsApi.deletePrompt(id);
      await loadPrompts();
    } catch (err) {
      setError(translateError(err, t, 'admin.promptLibrary.failedDelete'));
    }
  };

  const handleToggleActive = async (id: string, currentStatus: boolean) => {
    const confirmMsg = currentStatus
      ? t('admin.promptLibrary.confirmDeactivate')
      : t('admin.promptLibrary.confirmActivate');
    if (!window.confirm(confirmMsg)) {
      return;
    }

    try {
      setStillWider(undefined);
      if (currentStatus) {
        await promptsApi.toggleActive(id, false);
      } else {
        const activated = await activate(id);
        if (!activated) return;
        setStillWider(activated);
      }
      await loadPrompts();
    } catch (err) {
      setError(translateError(err, t, 'admin.promptLibrary.failedToggle'));
    }
  };

  const filteredPrompts = prompts.filter(p =>
    p.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
    p.description?.toLowerCase().includes(searchQuery.toLowerCase()) ||
    p.tags.some(tag => tag.name.toLowerCase().includes(searchQuery.toLowerCase()))
  );

  const getCategoryColor = (category: string) => {
    switch (category) {
      case 'system_prompt': return 'primary';
      case 'user_prompt': return 'secondary';
      case 'few_shot_example': return 'success';
      case 'template': return 'warning';
      default: return 'default';
    }
  };

  const getCategoryLabel = (category: string) => {
    switch (category) {
      case 'system_prompt': return 'System Prompt';
      case 'user_prompt': return 'User Prompt';
      case 'few_shot_example': return 'Few-Shot Example';
      case 'template': return 'Template';
      default: return category;
    }
  };

  return (
    <Container maxWidth="lg" sx={{ py: 4 }}>
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 4 }}>
        <Box>
          <Typography variant="h4" component="h1" gutterBottom>
            {t('admin.promptLibrary.title')}
          </Typography>
          <Typography variant="body1" color="text.secondary">
            {t('admin.promptLibrary.subtitle')}
          </Typography>
        </Box>
        <Button
          variant="contained"
          startIcon={<Add />}
          onClick={onCreateNew}
          size="large"
        >
          {t('admin.promptLibrary.btnNew')}
        </Button>
      </Box>

      {/* Search and Filter */}
      <Paper elevation={2} sx={{ p: 3, mb: 4 }}>
        <Grid container spacing={2}>
          <Grid item xs={12} md={6}>
            <TextField
              fullWidth
              placeholder={t('admin.promptLibrary.searchPlaceholder')}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              InputProps={{
                startAdornment: <Search sx={{ mr: 1, color: 'text.secondary' }} />
              }}
            />
          </Grid>
          <Grid item xs={12} md={3}>
            <FormControl fullWidth>
              <InputLabel>{t('admin.promptLibrary.categoryLabel')}</InputLabel>
              <Select
                value={categoryFilter}
                label={t('admin.promptLibrary.categoryLabel')}
                onChange={(e: SelectChangeEvent) => setCategoryFilter(e.target.value)}
              >
                <MenuItem value="all">{t('admin.promptLibrary.categoryAll')}</MenuItem>
                <MenuItem value="system_prompt">{t('admin.promptLibrary.categorySystem')}</MenuItem>
                <MenuItem value="user_prompt">{t('admin.promptLibrary.categoryUser')}</MenuItem>
                <MenuItem value="few_shot_example">{t('admin.promptLibrary.categoryFewShot')}</MenuItem>
                <MenuItem value="template">{t('admin.promptLibrary.categoryTemplate')}</MenuItem>
              </Select>
            </FormControl>
          </Grid>
          <Grid item xs={12} md={3}>
            <FormControl fullWidth>
              <InputLabel>{t('admin.promptLibrary.statusLabel')}</InputLabel>
              <Select
                value={statusFilter}
                label={t('admin.promptLibrary.statusLabel')}
                onChange={(e: SelectChangeEvent) => setStatusFilter(e.target.value)}
              >
                <MenuItem value="all">{t('admin.promptLibrary.statusAll')}</MenuItem>
                <MenuItem value="active">{t('admin.promptLibrary.statusActive')}</MenuItem>
                <MenuItem value="inactive">{t('admin.promptLibrary.statusInactive')}</MenuItem>
              </Select>
            </FormControl>
          </Grid>
        </Grid>
      </Paper>

      {/* Loading State */}
      {loading && (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
          <CircularProgress />
        </Box>
      )}

      {/* Error State */}
      {error && (
        <Alert severity="error" sx={{ mb: 3 }}>
          {error}
        </Alert>
      )}

      <WiderVersionsAlert
        versions={stillWider?.still_wider_versions}
        promptName={stillWider?.name}
        onClose={() => setStillWider(undefined)}
      />
      {activationDialog}

      {/* Prompts Grid */}
      {!loading && !error && (
        <>
          {filteredPrompts.length === 0 ? (
            <Paper elevation={1} sx={{ p: 8, textAlign: 'center' }}>
              <Typography variant="h6" color="text.secondary" gutterBottom>
                {t('admin.promptLibrary.emptyTitle')}
              </Typography>
              <Typography variant="body2" color="text.secondary" sx={{ mb: 3 }}>
                {searchQuery ? t('admin.promptLibrary.emptySearch') : t('admin.promptLibrary.emptyCreate')}
              </Typography>
              {!searchQuery && (
                <Button variant="contained" startIcon={<Add />} onClick={onCreateNew}>
                  {t('admin.promptLibrary.btnCreateFirst')}
                </Button>
              )}
            </Paper>
          ) : (
            <Grid container spacing={3}>
              {filteredPrompts.map((prompt) => (
                <Grid item xs={12} md={6} lg={4} key={prompt.id}>
                  <Card
                    elevation={2}
                    sx={{
                      height: '100%',
                      display: 'flex',
                      flexDirection: 'column',
                      transition: 'transform 0.2s, box-shadow 0.2s',
                      '&:hover': {
                        transform: 'translateY(-4px)',
                        boxShadow: 4
                      }
                    }}
                  >
                    <CardContent sx={{ flexGrow: 1 }}>
                      {/* Header */}
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'start', mb: 2 }}>
                        <Typography variant="h6" component="h3" sx={{ fontWeight: 600 }}>
                          {prompt.name}
                        </Typography>
                        <Chip
                          label={`v${prompt.version}`}
                          size="small"
                          color={prompt.is_active ? 'success' : 'default'}
                        />
                      </Box>

                      {/* Description */}
                      {prompt.description && (
                        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                          {prompt.description}
                        </Typography>
                      )}

                      {/* Category and Use Case */}
                      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, mb: 2 }}>
                        <Chip
                          label={getCategoryLabel(prompt.category)}
                          size="small"
                          color={getCategoryColor(prompt.category)}
                        />
                        {prompt.use_case && (
                          <Chip
                            label={prompt.use_case}
                            size="small"
                            variant="outlined"
                          />
                        )}
                        {!prompt.is_active && (
                          <Chip
                            label={t('admin.promptLibrary.statusInactive')}
                            size="small"
                            color="warning"
                            sx={{ fontWeight: 600 }}
                          />
                        )}
                        {/* TF-410: visibility tier badge */}
                        {renderVisibilityChip(prompt, t)}
                        {/* TF-410: fail-safe — treat unknown can_edit as read-only */}
                        {prompt.can_edit !== true && (
                          <Chip
                            label={t('admin.promptLibrary.readOnly')}
                            size="small"
                            variant="outlined"
                            color="default"
                          />
                        )}
                      </Box>

                      {/* Tags */}
                      {prompt.tags.length > 0 && (
                        <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5, mb: 2 }}>
                          {prompt.tags.slice(0, 3).map(tag => (
                            <Chip
                              key={tag.id}
                              label={`#${tag.name}`}
                              size="small"
                              variant="outlined"
                              sx={{ fontSize: '0.7rem' }}
                            />
                          ))}
                          {prompt.tags.length > 3 && (
                            <Chip
                              label={`+${prompt.tags.length - 3}`}
                              size="small"
                              variant="outlined"
                              sx={{ fontSize: '0.7rem' }}
                            />
                          )}
                        </Box>
                      )}

                      {/* Usage Stats */}
                      <Typography variant="caption" color="text.secondary">
                        {t('admin.promptLibrary.usedCount', { count: prompt.usage_count || 0 })}
                      </Typography>
                    </CardContent>

                    <CardActions sx={{ justifyContent: 'space-between', px: 2, pb: 2 }}>
                      <Box>
                        <Button
                          size="small"
                          startIcon={<Edit />}
                          disabled={prompt.can_edit !== true}
                          onClick={() => onEditPrompt?.(prompt.id)}
                        >
                          {t('admin.promptLibrary.btnEdit')}
                        </Button>
                        <Button
                          size="small"
                          color={prompt.is_active ? 'warning' : 'success'}
                          disabled={prompt.can_edit !== true}
                          onClick={() => handleToggleActive(prompt.id, prompt.is_active)}
                        >
                          {prompt.is_active ? t('admin.promptLibrary.btnDeactivate') : t('admin.promptLibrary.btnActivate')}
                        </Button>
                      </Box>
                      <Box>
                        <Button
                          size="small"
                          startIcon={<History />}
                          onClick={() => onShowVersions?.(prompt.id, prompt.name)}
                        >
                          {t('admin.promptLibrary.btnVersions')}
                        </Button>
                        <Button
                          size="small"
                          color="error"
                          startIcon={<Delete />}
                          disabled={prompt.can_edit !== true}
                          onClick={() => handleDelete(prompt.id)}
                        >
                          {t('admin.promptLibrary.btnDelete')}
                        </Button>
                      </Box>
                    </CardActions>
                  </Card>
                </Grid>
              ))}
            </Grid>
          )}
        </>
      )}
    </Container>
  );
};
