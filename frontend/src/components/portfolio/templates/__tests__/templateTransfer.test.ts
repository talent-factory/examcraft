/**
 * Export/import file format of portfolio templates (EXAMCRAFT-415).
 */
import type { PortfolioTemplate } from '../../../../types/portfolio';
import { phasesPayloadFromTemplate } from '../templateDraft';
import {
  buildTemplateFile,
  ImportedTemplate,
  MAX_IMPORT_CRITERIA,
  MAX_IMPORT_FILE_BYTES,
  MAX_IMPORT_PHASES,
  MAX_IMPORT_RUBRIC_SCORES,
  parseTemplateFile,
  readTemplateFile,
  templateFileName,
} from '../templateTransfer';

function template(): PortfolioTemplate {
  return {
    id: 't-1',
    name: 'Projektmappe',
    description: 'Vorlage für Projekte',
    visibility: 'team',
    org_unit_id: 4,
    institution_id: 7,
    created_by: 9,
    version: 3,
    is_active: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: null,
    phases: [
      {
        id: 'p-2',
        position: 1,
        name: 'Abschluss',
        description: null,
        expected_folder_patterns: null,
        criteria: [
          {
            id: 'c-3',
            position: 0,
            name: 'Fazit',
            type_tag: null,
            max_points: 1,
            rubric_by_score: { '0': 'fehlt', '1': 'vorhanden' },
            checklist_items: null,
          },
        ],
      },
      {
        id: 'p-1',
        position: 0,
        name: 'Planung',
        description: 'Ziele festlegen',
        expected_folder_patterns: ['01_plan', 'planung'],
        criteria: [
          {
            id: 'c-2',
            position: 1,
            name: 'Termine',
            type_tag: '[P]',
            max_points: 2,
            rubric_by_score: { '0': 'a', '1': 'b', '2': 'c' },
            checklist_items: ['Meilensteine', 'Reserve'],
          },
          {
            id: 'c-1',
            position: 0,
            name: 'Ziele',
            type_tag: null,
            max_points: 1,
            rubric_by_score: { '0': 'x', '1': 'y' },
            checklist_items: null,
          },
        ],
      },
    ],
  };
}

// Loosely typed on purpose: the tests break the structure.
/* eslint-disable @typescript-eslint/no-explicit-any */
const fileContent = (): any => JSON.parse(JSON.stringify(buildTemplateFile(template())));

function parseChanged(change: (file: any) => void) {
  const file = fileContent();
  change(file);
  return parseTemplateFile(JSON.stringify(file));
}
/* eslint-enable @typescript-eslint/no-explicit-any */

function parsed(result: ReturnType<typeof parseTemplateFile>): ImportedTemplate {
  if (!result.ok) throw new Error(`unexpected import error ${JSON.stringify(result.error)}`);
  return result.imported;
}

describe('buildTemplateFile', () => {
  it('contains the content in list order and nothing about origin or state', () => {
    const file = buildTemplateFile(template());
    expect(file).toEqual({
      format: 'examcraft-portfolio-template',
      format_version: 1,
      template: {
        name: 'Projektmappe',
        description: 'Vorlage für Projekte',
        phases: [
          {
            name: 'Planung',
            description: 'Ziele festlegen',
            expected_folder_patterns: ['01_plan', 'planung'],
            criteria: [
              {
                name: 'Ziele',
                type_tag: null,
                max_points: 1,
                rubric_by_score: { '0': 'x', '1': 'y' },
                checklist_items: null,
              },
              {
                name: 'Termine',
                type_tag: '[P]',
                max_points: 2,
                rubric_by_score: { '0': 'a', '1': 'b', '2': 'c' },
                checklist_items: ['Meilensteine', 'Reserve'],
              },
            ],
          },
          {
            name: 'Abschluss',
            description: null,
            expected_folder_patterns: null,
            criteria: [
              {
                name: 'Fazit',
                type_tag: null,
                max_points: 1,
                rubric_by_score: { '0': 'fehlt', '1': 'vorhanden' },
                checklist_items: null,
              },
            ],
          },
        ],
      },
    });
  });
});

describe('templateFileName', () => {
  it.each([
    ['Name des Templates', 1, 'name-des-templates-v1.json'],
    ['Übung: Größe / Maß', 12, 'uebung-groesse-mass-v12.json'],
    ['Évaluation à l’école', 2, 'evaluation-a-l-ecole-v2.json'],
    ['../../etc', 1, 'etc-v1.json'],
    ['評価', 1, 'portfolio-template-v1.json'],
    [`${'a'.repeat(79)} b${'c'.repeat(50)}`, 1, `${'a'.repeat(79)}-v1.json`],
  ])('%p v%p → %p', (name, version, expected) => {
    expect(templateFileName({ name, version })).toBe(expected);
  });
});

describe('parseTemplateFile — valid files', () => {
  it('round-trips phases and criteria', () => {
    const source = template();
    const imported = parsed(parseTemplateFile(JSON.stringify(buildTemplateFile(source))));
    expect(imported.name).toBe(source.name);
    expect(imported.description).toBe(source.description);
    expect(imported.phases).toEqual(phasesPayloadFromTemplate(source));
    expect(imported.notices).toEqual([]);
  });

  it('exports a legacy dict of folder patterns as a list', () => {
    const legacy = template();
    (legacy.phases[1] as { expected_folder_patterns: unknown }).expected_folder_patterns = { plan: true, ziele: 1 };
    const imported = parsed(parseTemplateFile(JSON.stringify(buildTemplateFile(legacy))));
    expect(imported.phases[0].expected_folder_patterns).toEqual(['plan', 'ziele']);
  });

  it('accepts absent optional fields and takes over known fields only', () => {
    const imported = parsed(
      parseChanged((file) => {
        delete file.template.description;
        delete file.template.phases[0].description;
        delete file.template.phases[0].expected_folder_patterns;
        delete file.template.phases[0].criteria[0].type_tag;
        delete file.template.phases[0].criteria[0].checklist_items;
        file.template.visibility = 'system';
        file.template.is_active = false;
        file.template.phases[0].id = 'fremd';
      }),
    );
    expect(Object.keys(imported).sort()).toEqual(['description', 'name', 'notices', 'phases']);
    expect(imported.description).toBeNull();
    expect(imported.phases[0]).not.toHaveProperty('id');
    expect(imported.phases[0]).toMatchObject({ description: null, expected_folder_patterns: null });
    expect(imported.phases[0].criteria[0]).toMatchObject({ type_tag: null, checklist_items: null });
    expect(imported.notices).toEqual([
      { kind: 'unknownFields', values: ['visibility', 'is_active'] },
      { kind: 'unknownFields', phase: 1, values: ['id'] },
    ]);
  });

  it('names misspelled optional fields instead of losing them silently', () => {
    const imported = parsed(
      parseChanged((file) => {
        file.comment = 'x';
        file.template.phases[1].criteria[0].checklist = ['a'];
      }),
    );
    expect(imported.notices).toEqual([
      { kind: 'unknownFields', values: ['comment'] },
      { kind: 'unknownFields', phase: 2, criterion: 1, values: ['checklist'] },
    ]);
  });

  it('leaves out and names rubric scores above max_points', () => {
    const imported = parsed(
      parseChanged((file) => (file.template.phases[0].criteria[0].rubric_by_score['5'] = 'unsichtbar')),
    );
    expect(imported.phases[0].criteria[0].rubric_by_score).toEqual({ '0': 'x', '1': 'y' });
    expect(imported.notices).toEqual([{ kind: 'surplusRubric', phase: 1, criterion: 1, values: ['5'] }]);
  });

  it('trims list items and leaves out blank ones, as the editor does', () => {
    const imported = parsed(
      parseChanged((file) => {
        file.template.phases[0].expected_folder_patterns = [' ', ''];
        file.template.phases[0].criteria[0].checklist_items = ['Quellen ', '', ' Aufbau'];
      }),
    );
    expect(imported.phases[0].expected_folder_patterns).toBeNull();
    expect(imported.phases[0].criteria[0].checklist_items).toEqual(['Quellen', 'Aufbau']);
    expect(imported.notices).toEqual([
      { kind: 'blankItems', phase: 1, values: ['expected_folder_patterns'] },
      { kind: 'blankItems', phase: 1, criterion: 1, values: ['checklist_items'] },
    ]);
  });

  it('trims names and type, and accepts emoji', () => {
    const imported = parsed(
      parseChanged((file) => {
        file.template.name = ' Mappe 📁 ';
        file.template.phases[0].name = `${'x'.repeat(255)} `;
        file.template.phases[0].criteria[0].type_tag = ' [T] ';
      }),
    );
    expect(imported.name).toBe('Mappe 📁');
    expect(imported.phases[0].name).toHaveLength(255);
    expect(imported.phases[0].criteria[0].type_tag).toBe('[T]');
  });

  it.each<[string, number, number, number]>([
    ['phases', MAX_IMPORT_PHASES, 1, 1],
    ['criteria', 1, MAX_IMPORT_CRITERIA, 9],
    ['points', 1, 1, 100],
  ])('accepts the maximum of %s', (_label, phases, criteria, points) => {
    const result = parseChanged((file) => {
      const [phase] = file.template.phases;
      phase.criteria = Array(criteria).fill({ ...phase.criteria[0], max_points: points });
      file.template.phases = Array(phases).fill(phase);
    });
    expect(result.ok).toBe(true);
  });

  it('keeps an incomplete rubric incomplete', () => {
    const imported = parsed(parseChanged((file) => delete file.template.phases[0].criteria[1].rubric_by_score['1']));
    expect(imported.phases[0].criteria[1].rubric_by_score).toEqual({ '0': 'a', '2': 'c' });
  });
});

describe('parseTemplateFile — values the editor cannot hold', () => {
  it('keeps them and names each place', () => {
    const imported = parsed(
      parseChanged((file) => {
        const [phase] = file.template.phases;
        phase.expected_folder_patterns = ['a, b', 'c'];
        phase.criteria[0].checklist_items = ['eins\nzwei', 'drei\rvier'];
      }),
    );
    expect(imported.phases[0].expected_folder_patterns).toEqual(['a, b', 'c']);
    expect(imported.phases[0].criteria[0].checklist_items).toEqual(['eins\nzwei', 'drei\rvier']);
    expect(imported.notices).toEqual([
      { kind: 'folderPatterns', phase: 1, values: ['a, b'] },
      { kind: 'checklist', phase: 1, criterion: 1, values: ['eins\nzwei', 'drei\rvier'] },
    ]);
  });

  it('points out characters lost to a wrong encoding', () => {
    const imported = parsed(parseChanged((file) => (file.template.name = 'Pr\uFFFDfung')));
    expect(imported.notices).toEqual([{ kind: 'encoding' }]);
  });
});

describe('parseTemplateFile — rejected files', () => {
  it.each(['', '{', 'Name;Phase'])('invalid JSON %p', (text) => {
    expect(parseTemplateFile(text)).toEqual({ ok: false, error: { kind: 'invalidJson' } });
  });

  it.each(['null', '[]', '"text"', '{}', '{"format":"other","format_version":1}'])('foreign format %p', (text) => {
    expect(parseTemplateFile(text)).toEqual({ ok: false, error: { kind: 'wrongFormat' } });
  });

  it('newer format version, even if the structure is unknown', () => {
    const text = JSON.stringify({ format: 'examcraft-portfolio-template', format_version: 2, content: [] });
    expect(parseTemplateFile(text)).toEqual({ ok: false, error: { kind: 'newerVersion', version: 2 } });
  });

  /* eslint-disable @typescript-eslint/no-explicit-any */
  it.each<[string, (file: any) => void, object]>([
    ['format_version missing', (f) => delete f.format_version, { kind: 'missing', field: 'format_version' }],
    ['format_version as text', (f) => (f.format_version = '1'), { kind: 'invalid', field: 'format_version' }],
    ['format_version 0', (f) => (f.format_version = 0), { kind: 'invalid', field: 'format_version' }],
    ['template missing', (f) => delete f.template, { kind: 'missing', field: 'template' }],
    ['template a list', (f) => (f.template = []), { kind: 'invalid', field: 'template' }],
    ['name missing', (f) => delete f.template.name, { kind: 'missing', field: 'name' }],
    ['name a number', (f) => (f.template.name = 5), { kind: 'invalid', field: 'name' }],
    ['name with NUL', (f) => (f.template.name = 'a\0b'), { kind: 'invalid', field: 'name' }],
    ['name with half a character', (f) => (f.template.name = 'a\ud83d'), { kind: 'invalid', field: 'name' }],
    ['name with a line break', (f) => (f.template.name = 'a\nb'), { kind: 'invalid', field: 'name' }],
    [
      'type_tag with a line break',
      (f) => (f.template.phases[0].criteria[0].type_tag = 'a\rb'),
      { kind: 'invalid', field: 'type_tag', phase: 1, criterion: 1 },
    ],
    ['description a number', (f) => (f.template.description = 5), { kind: 'invalid', field: 'description' }],
    ['phases missing', (f) => delete f.template.phases, { kind: 'missing', field: 'phases' }],
    ['phases empty', (f) => (f.template.phases = []), { kind: 'missing', field: 'phases' }],
    ['phases an object', (f) => (f.template.phases = {}), { kind: 'invalid', field: 'phases' }],
    ['phase null', (f) => (f.template.phases[1] = null), { kind: 'invalid', field: 'phases', phase: 2 }],
    ['phase name missing', (f) => delete f.template.phases[1].name, { kind: 'missing', field: 'name', phase: 2 }],
    [
      'folder patterns as text',
      (f) => (f.template.phases[0].expected_folder_patterns = 'a'),
      { kind: 'invalid', field: 'expected_folder_patterns', phase: 1 },
    ],
    [
      'folder pattern a number',
      (f) => (f.template.phases[0].expected_folder_patterns = ['a', 1]),
      { kind: 'invalid', field: 'expected_folder_patterns', phase: 1 },
    ],
    ['criteria empty', (f) => (f.template.phases[0].criteria = []), { kind: 'missing', field: 'criteria', phase: 1 }],
    [
      'max_points missing',
      (f) => delete f.template.phases[0].criteria[1].max_points,
      { kind: 'missing', field: 'max_points', phase: 1, criterion: 2 },
    ],
    ...[0, 101, 1.5, 1e9, '2'].map((value): [string, (file: any) => void, object] => [
      `max_points ${JSON.stringify(value)}`,
      (f) => (f.template.phases[0].criteria[1].max_points = value),
      { kind: 'maxPoints', field: 'max_points', phase: 1, criterion: 2 },
    ]),
    [
      'rubric missing',
      (f) => delete f.template.phases[0].criteria[0].rubric_by_score,
      { kind: 'missing', field: 'rubric_by_score', phase: 1, criterion: 1 },
    ],
    [
      'rubric a list',
      (f) => (f.template.phases[0].criteria[0].rubric_by_score = ['x', 'y']),
      { kind: 'invalid', field: 'rubric_by_score', phase: 1, criterion: 1 },
    ],
    [
      'rubric text a number',
      (f) => (f.template.phases[0].criteria[0].rubric_by_score['1'] = 1),
      { kind: 'invalid', field: 'rubric_by_score', phase: 1, criterion: 1 },
    ],
    ...['gut', '01', '-1', '1.0', ''].map((key): [string, (file: any) => void, object] => [
      `rubric key «${key}»`,
      (f) => (f.template.phases[0].criteria[0].rubric_by_score[key] = 'x'),
      { kind: 'invalid', field: 'rubric_by_score', phase: 1, criterion: 1 },
    ]),
    [
      'type_tag a number',
      (f) => (f.template.phases[0].criteria[0].type_tag = 1),
      { kind: 'invalid', field: 'type_tag', phase: 1, criterion: 1 },
    ],
    [
      'checklist an object',
      (f) => (f.template.phases[0].criteria[0].checklist_items = {}),
      { kind: 'invalid', field: 'checklist_items', phase: 1, criterion: 1 },
    ],
    [
      'too many phases',
      (f) => (f.template.phases = Array(MAX_IMPORT_PHASES + 1).fill(f.template.phases[1])),
      { kind: 'tooMany' },
    ],
    [
      'too many rubric scores in few criteria',
      (f) => {
        const [p] = f.template.phases;
        const count = Math.floor(MAX_IMPORT_RUBRIC_SCORES / 101) + 1;
        p.criteria = Array(count).fill({ ...p.criteria[0], max_points: 100, rubric_by_score: {} });
      },
      { kind: 'tooMany' },
    ],
    [
      'too many criteria over all phases',
      (f) => {
        const half = MAX_IMPORT_CRITERIA / 2 + 1;
        f.template.phases.forEach((p: any) => (p.criteria = Array(half).fill(p.criteria[0])));
      },
      { kind: 'tooMany' },
    ],
  ])('%s', (_label, change, error) => {
    expect(parseChanged(change)).toEqual({ ok: false, error });
  });
  /* eslint-enable @typescript-eslint/no-explicit-any */
});

describe('readTemplateFile', () => {
  it('reads and parses a file', async () => {
    const file = new File([JSON.stringify(buildTemplateFile(template()))], 'x.json');
    expect(parsed(await readTemplateFile(file)).name).toBe('Projektmappe');
  });

  it('points out a file that is not UTF-8', async () => {
    const json = JSON.stringify(buildTemplateFile({ ...template(), name: 'Pr\u00fcfung' }));
    const latin1 = Uint8Array.from(json, (char) => char.charCodeAt(0));
    const imported = parsed(await readTemplateFile(new File([latin1], 'x.json')));
    expect(imported.notices).toEqual([{ kind: 'encoding' }]);
  });

  it('refuses a file above the limit without reading it', async () => {
    const read = jest.spyOn(FileReader.prototype, 'readAsText');
    const file = new File(['x'.repeat(MAX_IMPORT_FILE_BYTES + 1)], 'x.json');
    expect(await readTemplateFile(file)).toEqual({ ok: false, error: { kind: 'tooLarge' } });
    expect(read).not.toHaveBeenCalled();
    read.mockRestore();
  });

  it('reports a file that cannot be read', async () => {
    const read = jest.spyOn(FileReader.prototype, 'readAsText').mockImplementation(function (this: FileReader) {
      this.onerror?.(new ProgressEvent('error') as ProgressEvent<FileReader>);
    });
    expect(await readTemplateFile(new File(['{}'], 'x.json'))).toEqual({
      ok: false,
      error: { kind: 'unreadable' },
    });
    read.mockRestore();
  });
});
