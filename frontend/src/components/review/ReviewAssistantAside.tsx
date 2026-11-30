/**
 * Fixed, collapsible side column for the AI assistant on the review page
 * (EXAMCRAFT-267, variant 1B).
 *
 * Wide screens: a sticky column next to the question area that stays in view
 * while the page scrolls; it collapses to a narrow strip (remembered per
 * browser, default open). Narrow screens (< 760 px): a button opens the same
 * element as a bottom panel.
 *
 * The children are rendered once, at one place in the tree, in every state
 * (collapsed, closed, wide, narrow): only the frame around them changes. The
 * AI panel keeps its chat and the kept suggestions it still has to log, even
 * when the window crosses the breakpoint.
 */
import React, { useState } from 'react';
import { Box, Fab, IconButton, Tooltip, useMediaQuery } from '@mui/material';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesome';
import CloseIcon from '@mui/icons-material/Close';
import { useTranslation } from 'react-i18next';
import { useStoredFlag, StoredFlagKey } from '../../hooks/useStoredFlag';

export const ASIDE_COLLAPSED_KEY: StoredFlagKey = 'examcraft_review_ai_aside_collapsed';
const NARROW_QUERY = '(max-width:759.95px)';

const ReviewAssistantAside: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { t } = useTranslation();
  const narrow = useMediaQuery(NARROW_QUERY);
  const [collapsed, setCollapsed] = useStoredFlag(ASIDE_COLLAPSED_KEY, false);
  const [panelOpen, setPanelOpen] = useState(false);
  const label = t('components.reviewAside.label');
  const toggleLabel = collapsed ? t('components.reviewAside.expand') : t('components.reviewAside.collapse');

  // Wide: sticky column (or strip). Narrow: fixed bottom panel, shown on demand.
  const frame = narrow
    ? {
        position: 'fixed' as const,
        left: 0,
        right: 0,
        bottom: 0,
        maxHeight: '85vh',
        overflowY: 'auto' as const,
        p: 2,
        bgcolor: 'background.paper',
        boxShadow: 8,
        zIndex: (th: { zIndex: { drawer: number } }) => th.zIndex.drawer + 1,
        display: panelOpen ? 'block' : 'none',
      }
    : {
        flex: `0 0 ${collapsed ? 48 : 400}px`,
        width: collapsed ? 48 : 400,
        minWidth: 0,
        position: 'sticky' as const,
        top: 16,
        alignSelf: 'flex-start' as const,
        maxHeight: 'calc(100vh - 32px)',
        overflowY: collapsed ? ('visible' as const) : ('auto' as const),
      };

  return (
    <>
      {narrow && !panelOpen && (
        <Fab
          color="primary"
          variant="extended"
          onClick={() => setPanelOpen(true)}
          sx={{ position: 'fixed', right: 16, bottom: 16, zIndex: (th) => th.zIndex.drawer }}
          data-testid="ai-aside-open"
        >
          <AutoAwesomeIcon sx={{ mr: 1 }} />
          {label}
        </Fab>
      )}
      <Box
        component="aside"
        aria-label={label}
        data-testid="ai-aside"
        data-collapsed={narrow ? undefined : collapsed}
        sx={frame}
      >
        <Box sx={{ display: 'flex', justifyContent: collapsed && !narrow ? 'center' : 'flex-end', mb: 1 }}>
          {narrow ? (
            <IconButton
              size="small"
              onClick={() => setPanelOpen(false)}
              aria-label={t('components.reviewAside.close')}
              data-testid="ai-aside-close"
            >
              <CloseIcon />
            </IconButton>
          ) : (
            <Tooltip title={toggleLabel}>
              <IconButton
                size="small"
                onClick={() => setCollapsed(!collapsed)}
                aria-expanded={!collapsed}
                aria-label={toggleLabel}
                data-testid="ai-aside-toggle"
              >
                {collapsed ? <ChevronLeftIcon /> : <ChevronRightIcon />}
              </IconButton>
            </Tooltip>
          )}
        </Box>
        {/* Hidden, never unmounted: the chat keeps its history. */}
        <Box hidden={collapsed && !narrow}>{children}</Box>
      </Box>
    </>
  );
};

export default ReviewAssistantAside;
