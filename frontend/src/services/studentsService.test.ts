import { StudentsService } from './studentsService';

describe('StudentsService.erase', () => {
  const originalFetch = global.fetch;

  afterEach(() => {
    global.fetch = originalFetch;
  });

  it('resolves on the empty 204 response of the server', async () => {
    const json = jest.fn().mockRejectedValue(new SyntaxError('Unexpected end of JSON input'));
    const fetchMock = jest.fn().mockResolvedValue({ ok: true, status: 204, json });
    global.fetch = fetchMock as unknown as typeof fetch;

    await expect(StudentsService.erase(7, 'S-7')).resolves.toBeUndefined();

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/students\/7\/erasure$/);
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body)).toEqual({
      external_id: 'S-7',
      retention_confirmed: true,
    });
  });
});
