/**
 * Job panel (EXAMCRAFT-309): a job that finished with a non-empty `error_log`
 * reads «Abgeschlossen mit Fehlern», and failed files are counted apart from
 * the processed ones.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { PortfolioJobPanel } from '../PortfolioJobPanel';
import type { PortfolioAssessmentJob } from '../../../types/portfolio';

function job(overrides: Partial<PortfolioAssessmentJob> = {}): PortfolioAssessmentJob {
  return {
    id: 'job-1',
    job_type: 'classify',
    status: 'completed',
    files_total: 4,
    files_done: 4,
    files_failed: 0,
    error_log: null,
    created_at: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

describe('PortfolioJobPanel', () => {
  it('zeigt einen sauber abgeschlossenen Job als «Abgeschlossen»', () => {
    render(<PortfolioJobPanel job={job()} runningSince={null} />);

    expect(screen.getByText('Abgeschlossen')).toBeInTheDocument();
    expect(screen.queryByText('Abgeschlossen mit Fehlern')).not.toBeInTheDocument();
  });

  it('zeigt «Abgeschlossen mit Fehlern», wenn der error_log nicht leer ist', () => {
    render(
      <PortfolioJobPanel
        job={job({
          files_done: 1,
          files_failed: 3,
          error_log: [
            {
              code: 'portfolio_classification_batch_failed',
              reason: 'RuntimeError',
              document_ids: ['a', 'b', 'c'],
            },
          ],
        })}
        runningSince={null}
      />,
    );

    expect(screen.getByText('Abgeschlossen mit Fehlern')).toBeInTheDocument();
    expect(screen.queryByText('Abgeschlossen')).not.toBeInTheDocument();
  });

  it('nennt gescheiterte Dateien getrennt von den verarbeiteten', () => {
    render(
      <PortfolioJobPanel
        job={job({
          files_done: 1,
          files_failed: 3,
          error_log: [{ code: 'portfolio_classification_batch_failed', document_ids: ['a'] }],
        })}
        runningSince={null}
      />,
    );

    expect(screen.getByText('1 von 4 Dateien, 3 fehlgeschlagen')).toBeInTheDocument();
  });

  it('lässt «fehlgeschlagen» weg, solange files_failed fehlt oder 0 ist', () => {
    render(<PortfolioJobPanel job={job({ files_failed: undefined })} runningSince={null} />);

    expect(screen.getByText('4 von 4 Dateien')).toBeInTheDocument();
  });

  it('lässt einen fehlgeschlagenen Job «Fehlgeschlagen» heissen', () => {
    render(
      <PortfolioJobPanel
        job={job({
          status: 'failed',
          files_done: 0,
          files_failed: 4,
          error_log: [{ code: 'portfolio_classification_batch_failed', document_ids: ['a'] }],
        })}
        runningSince={null}
      />,
    );

    expect(screen.getByText('Fehlgeschlagen')).toBeInTheDocument();
  });

  it('zeigt das Label nicht für einen Grading-Job mit rein informativen Einträgen', () => {
    render(
      <PortfolioJobPanel
        job={job({
          job_type: 'grade',
          error_log: [{ code: 'portfolio_grading_documents_omitted', paths: ['a.txt'] }],
        })}
        runningSince={null}
      />,
    );

    expect(screen.getByText('Abgeschlossen')).toBeInTheDocument();
    expect(screen.queryByText('Abgeschlossen mit Fehlern')).not.toBeInTheDocument();
  });

  it('behandelt einen leeren error_log wie keinen', () => {
    render(<PortfolioJobPanel job={job({ error_log: [] })} runningSince={null} />);

    expect(screen.getByText('Abgeschlossen')).toBeInTheDocument();
  });

  it('zählt gescheiterte Dateien in den Fortschrittsbalken ein, solange der Job läuft', () => {
    const startedAt = new Date();
    render(
      <PortfolioJobPanel
        job={job({
          status: 'running',
          files_total: 4,
          files_done: 1,
          files_failed: 1,
          error_log: [{ code: 'portfolio_classification_batch_failed', document_ids: ['a'] }],
        })}
        runningSince={{ at: startedAt, approximate: false }}
      />,
    );

    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50');
  });
});
