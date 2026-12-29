/**
 * Export and import of a template on the list page (EXAMCRAFT-415), with a
 * mocked API: an import only prefills the editor, «Save» creates.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PortfolioTemplatesPage from '../PortfolioTemplatesPage';
import { portfolioApi } from '../../../api/portfolioApi';
import { phasesPayloadFromTemplate } from '../../../components/portfolio/templates/templateDraft';
import {
  buildTemplateFile,
  MAX_IMPORT_FILE_BYTES,
} from '../../../components/portfolio/templates/templateTransfer';
import type { PortfolioTemplate } from '../../../types/portfolio';

let mockPermissions: string[] = [];
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, is_superuser: false },
    hasPermission: (permission: string) => mockPermissions.includes(permission),
  }),
}));

jest.mock('../../../api/portfolioApi', () => ({
  portfolioApi: { listTemplates: jest.fn(), createTemplate: jest.fn(), updateTemplate: jest.fn() },
}));

jest.mock('../../../services/orgUnitsService', () => ({
  OrgUnitsService: { mine: jest.fn().mockResolvedValue({ items: [] }) },
}));

const api = portfolioApi as jest.Mocked<typeof portfolioApi>;

function criterion(id: string, position: number, name: string) {
  return {
    id,
    position,
    name,
    type_tag: '[T]',
    max_points: 2,
    rubric_by_score: { '0': 'fehlt', '1': 'teilweise', '2': 'vollständig' },
    checklist_items: ['Quellen', 'Aufbau'],
  };
}

/** Somebody else's template, positions out of order. */
function template(): PortfolioTemplate {
  return {
    id: 't-1',
    name: 'Projektmappe',
    description: 'Vorlage',
    visibility: 'institution',
    org_unit_id: null,
    institution_id: 1,
    created_by: 99,
    version: 3,
    is_active: false,
    created_at: null,
    updated_at: null,
    phases: [
      {
        id: 'p-2',
        position: 1,
        name: 'Abschluss',
        description: null,
        expected_folder_patterns: null,
        criteria: [criterion('c-3', 0, 'Fazit')],
      },
      {
        id: 'p-1',
        position: 0,
        name: 'Planung',
        description: 'Ziele festlegen',
        expected_folder_patterns: ['01_plan', 'planung'],
        criteria: [criterion('c-2', 1, 'Termine'), criterion('c-1', 0, 'Ziele')],
      },
    ],
  };
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <PortfolioTemplatesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const jsonFile = (content: unknown) =>
  new File([typeof content === 'string' ? content : JSON.stringify(content)], 'template.json', {
    type: 'application/json',
  });

async function importFile(file: File) {
  await screen.findByTestId('pt-row-t-1');
  await userEvent.upload(screen.getByTestId('pt-import-input'), file);
}

async function importIntoEditor(content: unknown) {
  await importFile(jsonFile(content));
  // The dialog renders first; an effect then fills in the draft.
  await waitFor(() => expect(screen.getByTestId('pt-field-name')).not.toHaveValue(''));
}

async function savedPayload() {
  fireEvent.click(screen.getByTestId('pt-editor-save'));
  await waitFor(() => expect(api.createTemplate).toHaveBeenCalledTimes(1));
  return api.createTemplate.mock.calls[0][0];
}

beforeEach(() => {
  jest.clearAllMocks();
  mockPermissions = ['portfolio_templates:read', 'portfolio_templates:manage'];
  api.listTemplates.mockResolvedValue([template()]);
  api.createTemplate.mockResolvedValue(template());
});

describe('export', () => {
  const createObjectURL = jest.fn((_blob: Blob) => 'blob:x');
  const revokeObjectURL = jest.fn();
  let click: jest.SpyInstance;
  let downloadName: string | undefined;

  beforeEach(() => {
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    downloadName = undefined;
    click = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloadName = this.download;
    });
  });
  afterEach(() => click.mockRestore());

  it('downloads the template, also with read access only', async () => {
    mockPermissions = ['portfolio_templates:read'];
    renderPage();
    await userEvent.click(await screen.findByRole('button', { name: 'Exportieren: Projektmappe' }));

    expect(downloadName).toBe('projektmappe-v3.json');
    const blob = createObjectURL.mock.calls[0][0];
    const text = await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.readAsText(blob);
    });
    expect(JSON.parse(String(text))).toEqual(buildTemplateFile(template()));
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:x');
    expect(screen.queryByTestId('pt-export-warning')).not.toBeInTheDocument();
  });

  it('says at once if the import would refuse the file', async () => {
    const large = template();
    large.phases[0].criteria = Array.from({ length: 20 }, (_, i) => ({
      ...criterion(`x-${i}`, i, `Kriterium ${i}`),
      max_points: 100,
    }));
    api.listTemplates.mockResolvedValue([large]);
    renderPage();
    await userEvent.click(await screen.findByTestId('pt-export-t-1'));

    expect(downloadName).toBe('projektmappe-v3.json');
    const warning = screen.getByTestId('pt-export-warning');
    expect(warning).toHaveTextContent('«Projektmappe» wurde heruntergeladen');
    expect(warning).toHaveTextContent('2000 Rubrik-Stufen');
  });
});

describe('import', () => {
  it('is not offered without the manage permission', async () => {
    mockPermissions = ['portfolio_templates:read'];
    renderPage();
    await screen.findByTestId('pt-row-t-1');
    expect(screen.queryByTestId('pt-import')).not.toBeInTheDocument();
    expect(screen.queryByTestId('pt-import-input')).not.toBeInTheDocument();
  });

  it('the button opens the file dialog from the keyboard', async () => {
    renderPage();
    await screen.findByTestId('pt-row-t-1');
    const open = jest.spyOn(screen.getByTestId('pt-import-input'), 'click').mockImplementation(() => undefined);
    screen.getByRole('button', { name: 'Importieren' }).focus();
    await userEvent.keyboard('{Enter}');
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('prefills a new template and creates it only on save, private and active', async () => {
    renderPage();
    const file = JSON.parse(JSON.stringify(buildTemplateFile(template())));
    Object.assign(file.template, { visibility: 'system', is_active: false, org_unit_id: 5 });
    await importIntoEditor(file);

    expect(screen.getByText('Neues Portfolio-Template')).toBeInTheDocument();
    expect(screen.getByTestId('pt-field-name')).toHaveValue('Projektmappe');
    expect(screen.getByTestId('pt-phase-0-name')).toHaveValue('Planung');
    expect(screen.queryByTestId('pt-editor-field-hint')).not.toBeInTheDocument();
    expect(screen.queryByTestId('pt-import-notices')).not.toBeInTheDocument();
    expect(api.createTemplate).not.toHaveBeenCalled();

    expect(await savedPayload()).toEqual({
      name: 'Projektmappe',
      description: 'Vorlage',
      visibility: 'private',
      org_unit_id: null,
      is_active: true,
      phases: phasesPayloadFromTemplate(template()),
    });
    expect(api.updateTemplate).not.toHaveBeenCalled();
  });

  it('cancelling creates nothing, and the same file can be chosen again', async () => {
    renderPage();
    const file = jsonFile(buildTemplateFile(template()));
    await importFile(file);
    fireEvent.click(await screen.findByTestId('pt-editor-cancel'));
    await waitFor(() => expect(screen.queryByTestId('pt-editor-dialog')).not.toBeInTheDocument());
    expect(api.createTemplate).not.toHaveBeenCalled();
    // A browser fires no change event if the input still holds the file.
    expect(screen.getByTestId('pt-import-input')).toHaveValue('');

    await importFile(file);
    await waitFor(() => expect(screen.getByTestId('pt-field-name')).toHaveValue('Projektmappe'));
  });

  it('«New template» after a cancelled import starts empty', async () => {
    renderPage();
    await importIntoEditor(buildTemplateFile(template()));
    fireEvent.click(screen.getByTestId('pt-editor-cancel'));
    await waitFor(() => expect(screen.queryByTestId('pt-editor-dialog')).not.toBeInTheDocument());

    fireEvent.click(screen.getByTestId('pt-create'));
    expect(await screen.findByTestId('pt-field-name')).toHaveValue('');
    expect(screen.queryByTestId('pt-editor-field-hint')).not.toBeInTheDocument();
  });

  it('hints at an existing name without blocking, until it is changed', async () => {
    renderPage();
    await importIntoEditor(buildTemplateFile(template()));
    expect(screen.getByTestId('pt-import-name-taken')).toHaveTextContent('«Projektmappe» gibt es bereits');
    expect(screen.getByTestId('pt-editor-save')).toBeEnabled();

    fireEvent.change(screen.getByTestId('pt-field-name'), { target: { value: 'Projektmappe 2' } });
    expect(screen.queryByTestId('pt-import-name-taken')).not.toBeInTheDocument();
  });

  it('marks missing rubric scores at once and does not save them', async () => {
    const source = template();
    source.phases[1].criteria[1].rubric_by_score = { '0': 'fehlt', '2': 'vollständig' };
    renderPage();
    await importIntoEditor(buildTemplateFile(source));

    expect(screen.getByTestId('pt-editor-field-hint')).toBeInTheDocument();
    expect(screen.getByText('Rubrik-Text fehlt für: 1 Punkte')).toBeInTheDocument();
    expect(screen.getByTestId('pt-phase-0-criterion-0-rubric-1')).toHaveAttribute('aria-invalid', 'true');
    fireEvent.click(screen.getByTestId('pt-editor-save'));
    // A mutation calls the API only after a tick, so an immediate check proves nothing.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(api.createTemplate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByTestId('pt-phase-0-criterion-0-rubric-1'), { target: { value: 'teilweise' } });
    expect((await savedPayload()).phases).toEqual(phasesPayloadFromTemplate(template()));
  });

  describe('values the form cannot represent', () => {
    function awkward(): PortfolioTemplate {
      const source = template();
      source.phases[1].expected_folder_patterns = ['plan, entwurf', 'ziele'];
      source.phases[1].criteria[1].checklist_items = ['Quellen\nmit Datum'];
      return source;
    }

    it('are named and survive an untouched import', async () => {
      renderPage();
      await importIntoEditor(buildTemplateFile(awkward()));
      const notices = screen.getByTestId('pt-import-notices');
      expect(notices).toHaveTextContent('Phase 1: Ordner mit Komma');
      expect(notices).toHaveTextContent('«plan, entwurf»');
      expect(notices).toHaveTextContent('Phase 1, Kriterium 1: Punkte der Checkliste');

      fireEvent.change(screen.getByTestId('pt-field-name'), { target: { value: 'Umbenannt' } });
      const payload = await savedPayload();
      expect(payload.name).toBe('Umbenannt');
      expect(payload.phases).toEqual(phasesPayloadFromTemplate(awkward()));
    });

    it('are split once a phase is edited, as announced', async () => {
      renderPage();
      await importIntoEditor(buildTemplateFile(awkward()));
      fireEvent.change(screen.getByTestId('pt-phase-1-name'), { target: { value: 'Ende' } });
      expect(screen.getByTestId('pt-import-notices')).toBeInTheDocument();
      const payload = await savedPayload();
      const expected = phasesPayloadFromTemplate(awkward());
      expected[0].expected_folder_patterns = ['plan', 'entwurf', 'ziele'];
      expected[0].criteria[0].checklist_items = ['Quellen', 'mit Datum'];
      expected[1]!.name = 'Ende';
      expect(payload.phases).toEqual(expected);
    });

    it('names what was left out', async () => {
      const source = template();
      source.phases[1].criteria[1].rubric_by_score['3'] = 'übrig';
      renderPage();
      await importIntoEditor({ ...buildTemplateFile(source), notiz: 'x' });
      const omitted = screen.getByTestId('pt-import-omitted');
      expect(omitted).toHaveTextContent('Template: unbekannte Felder: «notiz»');
      expect(omitted).toHaveTextContent('Phase 1, Kriterium 1: Rubrik-Stufen über den maximalen Punkten: «3»');
      expect((await savedPayload()).phases).toEqual(phasesPayloadFromTemplate(template()));
    });

    it('warns about unreadable characters', async () => {
      renderPage();
      await importIntoEditor(buildTemplateFile({ ...template(), name: 'Pr\uFFFDfung' }));
      expect(screen.getByTestId('pt-import-encoding')).toHaveTextContent('UTF-8');
    });
  });

  const changed = (patch: object) => {
    const file = buildTemplateFile(template());
    return { ...file, template: { ...file.template, ...patch } };
  };
  const [phase] = buildTemplateFile(template()).template.phases;

  it.each<[string, unknown, string]>([
    ['invalid JSON', '{', 'enthält kein gültiges JSON'],
    ['a foreign format', { format: 'other' }, 'kein exportiertes Portfolio-Template'],
    ['a newer format', { ...changed({}), format_version: 2 }, 'neuere Formatversion 2'],
    ['a file above the limit', ' '.repeat(MAX_IMPORT_FILE_BYTES + 1), 'grösser als 1 MB'],
    ['a missing field', changed({ name: undefined }), '(Template): «name» fehlt oder ist leer'],
    [
      'a wrong type',
      changed({ phases: [{ ...phase, criteria: [{ ...phase.criteria[0], rubric_by_score: [] }] }] }),
      '(Phase 1, Kriterium 1): «rubric_by_score» hat einen ungültigen Wert',
    ],
    [
      'points out of range',
      changed({ phases: [phase, { ...phase, criteria: [{ ...phase.criteria[0], max_points: 101 }] }] }),
      '(Phase 2, Kriterium 1): «max_points» muss eine ganze Zahl von 1 bis 100 sein',
    ],
    ['too many phases', changed({ phases: Array(51).fill(phase) }), 'höchstens 50 Phasen, insgesamt 200 Kriterien und 2000 Rubrik-Stufen'],
  ])('refuses %s with a message and opens nothing', async (_label, content, message) => {
    renderPage();
    await importFile(jsonFile(content));
    expect(await screen.findByTestId('pt-import-error')).toHaveTextContent(message);
    expect(screen.queryByTestId('pt-editor-dialog')).not.toBeInTheDocument();
    expect(api.createTemplate).not.toHaveBeenCalled();
  });

  it('reports an unexpected failure instead of doing nothing', async () => {
    const read = jest.spyOn(FileReader.prototype, 'readAsText').mockImplementation(() => {
      throw new Error('unexpected');
    });
    renderPage();
    await importFile(jsonFile('{}'));
    expect(await screen.findByTestId('pt-import-error')).toHaveTextContent('konnte nicht gelesen werden');
    read.mockRestore();
  });

  it('a slow import does not replace an editor opened meanwhile', async () => {
    let finish: () => void = () => undefined;
    const original = FileReader.prototype.readAsText;
    const read = jest.spyOn(FileReader.prototype, 'readAsText').mockImplementation(function (
      this: FileReader,
      blob: Blob,
    ) {
      finish = () => original.call(this, blob);
    });
    renderPage();
    await importFile(jsonFile(buildTemplateFile({ ...template(), name: 'Aus Datei' })));
    fireEvent.click(screen.getByTestId('pt-create'));
    fireEvent.change(await screen.findByTestId('pt-field-name'), { target: { value: 'Getippt' } });

    await act(async () => {
      finish();
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(screen.getByTestId('pt-field-name')).toHaveValue('Getippt');
    read.mockRestore();
  });

  it('a valid file clears the previous error', async () => {
    renderPage();
    await importFile(jsonFile('{'));
    await screen.findByTestId('pt-import-error');
    await importIntoEditor(buildTemplateFile(template()));
    expect(screen.queryByTestId('pt-import-error')).not.toBeInTheDocument();
  });
});
