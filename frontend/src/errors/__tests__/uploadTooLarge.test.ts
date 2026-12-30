import {
  AppErrorCode,
  appErrorFromApiError,
  appErrorFromAxios,
  appErrorFromResponse,
  promptsError,
} from '..';
import { ApiError } from '../../services/submissionsService';
import AuthService, { AVATAR_MAX_FILE_MB } from '../../services/AuthService';
import { DOCUMENT_MAX_FILE_MB, DocumentService } from '../../services/DocumentService';

/** EXAMCRAFT-429: what the user reads when an upload is too large. */

const NGINX_PAGE = '<html><head><title>413 Request Entity Too Large</title></head></html>';

const constructors: Array<
  [string, (status: number, code: string | undefined, fallback: AppErrorCode) => Promise<unknown>]
> = [
  [
    'fetch',
    (status, code, fallback) =>
      appErrorFromResponse(
        {
          status,
          json: async () => {
            if (!code) throw new SyntaxError('Unexpected token <');
            return { error_code: code };
          },
        } as unknown as Response,
        fallback,
      ),
  ],
  [
    'axios',
    async (status, code, fallback) =>
      appErrorFromAxios(
        { response: { status, data: code ? { error_code: code } : NGINX_PAGE } },
        fallback,
      ),
  ],
  [
    'prompts',
    async (status, code, fallback) =>
      promptsError(
        { response: { status, data: code ? { error_code: code } : NGINX_PAGE } },
        fallback,
      ),
  ],
  [
    'ApiError',
    async (status, code, fallback) =>
      appErrorFromApiError(
        new ApiError({ kind: 'too_large', status, message: 'HTTP', errorCode: code }),
        fallback,
      ),
  ],
];

describe.each(constructors)('413 über %s', (_name, build) => {
  it('ohne error_code (nginx) wird zu upload_too_large', async () => {
    expect(await build(413, undefined, 'prompts_bulk_upload_failed')).toMatchObject({
      code: 'upload_too_large',
      status: 413,
    });
  });

  it('der Code des Backends hat Vorrang', async () => {
    expect(
      await build(413, 'submissions_import_file_too_large', 'prompts_bulk_upload_failed'),
    ).toMatchObject({ code: 'submissions_import_file_too_large' });
  });

  it('andere Status behalten den Fallback', async () => {
    expect(await build(502, undefined, 'prompts_bulk_upload_failed')).toMatchObject({
      code: 'prompts_bulk_upload_failed',
    });
  });
});

describe('Prüfung vor dem Upload', () => {
  const fetchMock = jest.fn();
  const originalFetch = global.fetch;

  beforeEach(() => {
    fetchMock.mockReset().mockResolvedValue({ ok: true, json: async () => ({}) });
    global.fetch = fetchMock;
  });
  afterEach(() => {
    global.fetch = originalFetch;
  });

  const fileOf = (size: number): File => {
    const file = new File(['x'], 'datei');
    Object.defineProperty(file, 'size', { value: size });
    return file;
  };

  it.each([
    [
      'Dokument',
      (file: File) => DocumentService.uploadDocument(file),
      DOCUMENT_MAX_FILE_MB,
      'documents_file_too_large',
    ],
    [
      'Profilbild',
      (file: File) => AuthService.uploadAvatar(file),
      AVATAR_MAX_FILE_MB,
      'auth_avatar_too_large',
    ],
  ] as const)('%s: genau an der Grenze ja, darüber nein', async (_name, upload, maxMb, code) => {
    await upload(fileOf(maxMb * 1024 * 1024));
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await expect(upload(fileOf(maxMb * 1024 * 1024 + 1))).rejects.toMatchObject({
      code,
      params: { max_mb: maxMb },
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
