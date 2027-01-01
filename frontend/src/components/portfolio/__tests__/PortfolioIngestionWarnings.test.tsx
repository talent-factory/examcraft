/** Import warnings stay visible once a later job has replaced the import (EXAMCRAFT-452). */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { PortfolioIngestionWarnings } from '../PortfolioIngestionWarnings';
import type { PortfolioAssessmentJob, PortfolioJobType } from '../../../types/portfolio';

function job(job_type: PortfolioJobType): PortfolioAssessmentJob {
  return {
    id: 'job-1',
    job_type,
    status: 'completed',
    files_total: 1,
    files_done: 1,
    error_log: null,
    created_at: null,
    started_at: null,
    finished_at: null,
  };
}

const warnings = [
  { code: 'portfolio_ingestion_files_skipped', paths: ['design/mockup.png'], paths_total: 5 },
];

describe('PortfolioIngestionWarnings', () => {
  it('zeigt die Hinweise des Einlesens nach dem Start der Klassifikation', () => {
    render(
      <PortfolioIngestionWarnings
        assessment={{ job: job('classify'), ingestion_warnings: warnings }}
      />,
    );
    expect(screen.getByText('Hinweise zum Einlesen')).toBeInTheDocument();
    expect(screen.getByText(/Diese Dateien wurden nicht übernommen/)).toBeInTheDocument();
    expect(screen.getByText('design/mockup.png')).toBeInTheDocument();
    expect(screen.getByText('… und 4 weitere')).toBeInTheDocument();
  });

  it('wiederholt sie nicht, solange das Job-Panel sie zeigt', () => {
    const { container } = render(
      <PortfolioIngestionWarnings
        assessment={{ job: job('ingest'), ingestion_warnings: warnings }}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('bleibt ohne Hinweise leer, auch bei älteren Antworten ohne das Feld', () => {
    const { container } = render(<PortfolioIngestionWarnings assessment={{ job: job('classify') }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
