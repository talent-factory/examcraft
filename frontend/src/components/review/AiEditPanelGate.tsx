/**
 * Gate for the AI editing panel (EXAMCRAFT-231, decision EXAMCRAFT-226).
 *
 * The panel (chat, quick actions, LLM check) lives in `premium/` and is loaded
 * at runtime, same pattern as `componentLoader`/`PortfolioGate`. No premium
 * code in `core/`:
 *
 * - Core deployment, or `premium/` missing or without the panel: renders
 *   nothing, no notice, no error, no request.
 * - No `edit_questions` permission: hidden.
 * - Tier below Professional: visible but locked with a "from Professional" hint.
 * - Otherwise the panel gets the shared draft through `panelProps`.
 */
import React, { Suspense, lazy, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, CircularProgress } from '@mui/material';
import { useAuth } from '../../contexts/AuthContext';
import { useFeatures } from '../../hooks/useFeatures';
import { isFullDeployment } from '../../utils/deploymentMode';
import { QuestionDraft, DraftBlock } from '../../hooks/useQuestionDraft';

const TIER_RANK: Record<string, number> = { free: 0, starter: 1, professional: 2, enterprise: 3 };
const REQUIRED_TIER = 'professional';

export interface AiEditPanelProps {
  questionId: number;
  baseVersionId: number | null;
  draft: QuestionDraft;
  /** "Vorschlag behalten": applies the text of exactly one block to the draft. */
  onKeepSuggestion: (block: DraftBlock, text: string) => void;
}

/** Renders nothing when the premium package has no panel (Core mirror, older build). */
const Missing: React.FC<AiEditPanelProps> = () => null;

/** A crashing panel must not take the review page and its unsaved draft down. */
class PanelBoundary extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    console.error('[AiEditPanelGate] AI panel crashed:', error);
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

const AiEditPanelGate: React.FC<AiEditPanelProps> = (props) => {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { tier, isLoading } = useFeatures();
  const full = isFullDeployment();

  const Panel = useMemo(
    () =>
      full
        ? lazy<React.ComponentType<AiEditPanelProps>>(() =>
            import(/* webpackChunkName: "premium-ai-edit-panel" */ '@examcraft/premium')
              .then((module) => ({ default: module.AiEditPanel ?? Missing }))
              .catch((error) => {
                // Core mirror: the module is an empty stub and resolves fine. A
                // rejection in a Full deployment is a real load failure
                // (chunk, init error), so it must not pass unnoticed.
                console.error('[AiEditPanelGate] Failed to load premium AI panel:', error);
                return { default: Missing };
              }),
          )
        : null,
    [full],
  );

  if (!Panel || !hasPermission('edit_questions')) return null;
  if (isLoading) return null;

  const rank = tier !== null && Object.prototype.hasOwnProperty.call(TIER_RANK, tier)
    ? TIER_RANK[tier]
    : null;
  if (rank !== null && rank < TIER_RANK[REQUIRED_TIER]) {
    return (
      <Alert severity="info" data-testid="ai-edit-tier-locked" sx={{ mb: 3 }}>
        {t('components.questionDraft.aiTierLocked')}
      </Alert>
    );
  }

  return (
    <PanelBoundary>
      <Suspense fallback={<CircularProgress size={20} />}>
        <Panel {...props} />
      </Suspense>
    </PanelBoundary>
  );
};

export default AiEditPanelGate;
