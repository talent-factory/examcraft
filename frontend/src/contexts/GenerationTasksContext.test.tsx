import { render, act, waitFor } from '@testing-library/react';
import React from 'react';
import { GenerationTasksProvider, useGenerationTasks } from './GenerationTasksContext';

// Mock the AuthContext to provide a stable token by default; overridable
// per-test (mockUseAuth.mockReturnValue(...)) to simulate a identity change
// (impersonation start/end), which changes `user.id` and re-runs the recovery effect.
const mockCheckSession = jest.fn(() => Promise.resolve(true));
const mockUseAuth = jest.fn(() => ({
  isAuthenticated: true,
  user: { id: 1 },
  checkSession: mockCheckSession,
}));
jest.mock('./AuthContext', () => ({
  useAuth: () => mockUseAuth(),
}));

// Mock i18n to bypass translations
jest.mock('../i18n', () => ({
  __esModule: true,
  default: { t: (key: string) => key },
}));

// Mock the dynamic loader so startGeneration / retryTask never reach the network.
// The recovery-facing methods are jest.fn()s so individual tests can re-programme
// them (see the TF-608 block below).
const mockGetActiveTasks = jest.fn(() => Promise.resolve({ tasks: [] as any[] }));
const mockGetTaskResult = jest.fn((_taskId: string) =>
  Promise.resolve({ task_id: _taskId, status: 'SUCCESS', result: null, error: null }),
);
const mockDismissTask = jest.fn((_taskId: string) => Promise.resolve());

jest.mock('../utils/componentLoader', () => ({
  loadRAGService: () => Promise.resolve({
    getActiveTasks: () => mockGetActiveTasks(),
    getTaskResult: (taskId: string) => mockGetTaskResult(taskId),
    triggerGeneration: () => Promise.resolve({ task_id: 'task-1' }),
    retryGeneration: () => Promise.resolve({ task_id: 'task-2' }),
    dismissTask: (taskId: string) => mockDismissTask(taskId),
  }),
}));

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  url: string;
  readyState = 0;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  sentMessages: string[] = [];

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sentMessages.push(data);
  }

  closeCodes: Array<number | undefined> = [];

  close(code?: number) {
    this.readyState = 3;
    this.closeCodes.push(code);
  }

  // Test helpers
  emitOpen() {
    this.readyState = 1;
    this.onopen?.(new Event('open'));
  }
  emitMessage(payload: object) {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent);
  }
  emitClose(code: number) {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }
}

beforeEach(() => {
  MockWebSocket.instances = [];
  (global as any).WebSocket = MockWebSocket;
  window.sessionStorage.clear();
  mockGetActiveTasks.mockReset();
  mockGetActiveTasks.mockResolvedValue({ tasks: [] });
  mockGetTaskResult.mockReset();
  mockDismissTask.mockReset();
  mockDismissTask.mockResolvedValue(undefined);
  mockGetTaskResult.mockImplementation((taskId: string) =>
    Promise.resolve({ task_id: taskId, status: 'SUCCESS', result: null, error: null }),
  );
  mockUseAuth.mockReset();
  mockCheckSession.mockReset();
mockCheckSession.mockResolvedValue(true);
mockUseAuth.mockReturnValue({
  isAuthenticated: true,
  user: { id: 1 },
  checkSession: mockCheckSession,
});
});

// Helper component exposes context to tests
let captured: ReturnType<typeof useGenerationTasks> | null = null;
const Capture: React.FC = () => {
  captured = useGenerationTasks();
  return null;
};

const renderProvider = () =>
  render(
    <GenerationTasksProvider>
      <Capture />
    </GenerationTasksProvider>,
  );

const startTaskAndGetWs = async (): Promise<MockWebSocket> => {
  await act(async () => {
    await captured!.startGeneration({
      topic: 'T',
      question_count: 1,
      question_types: ['single_choice'],
      difficulty: 'medium',
      language: 'de',
      document_ids: null,
      context_chunks_per_question: 3,
      prompt_config: null,
    } as any);
  });
  await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0));
  return MockWebSocket.instances[MockWebSocket.instances.length - 1];
};

describe('GenerationTasksProvider — sticky terminal state (TF-328)', () => {
  it('does NOT reconnect WebSocket when task is already FAILURE', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    // Server sends FAILURE
    act(() => {
      ws.emitMessage({ status: 'FAILURE', progress: 0, error: 'boom' });
    });
    await waitFor(() => expect(captured!.getTask('task-1')?.status).toBe('FAILURE'));

    // Connection drops abnormally (NOT code 1000/1001) — without the fix
    // this would schedule a reconnect after 1 s.
    act(() => {
      ws.emitClose(1006);
    });

    // Wait long enough for the legacy 1 s reconnect delay to fire if buggy
    await new Promise((r) => setTimeout(r, 1500));

    // Only the original WS instance should exist — no reconnect attempted.
    expect(MockWebSocket.instances.length).toBe(1);
    expect(captured!.getTask('task-1')?.status).toBe('FAILURE');
  });

  it('does NOT reconnect WebSocket when task is already REVOKED', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    act(() => {
      ws.emitMessage({ status: 'REVOKED', progress: 0, error: 'cancelled' });
    });
    await waitFor(() => expect(captured!.getTask('task-1')?.status).toBe('REVOKED'));

    act(() => {
      ws.emitClose(1006);
    });
    await new Promise((r) => setTimeout(r, 1500));

    expect(MockWebSocket.instances.length).toBe(1);
    expect(captured!.getTask('task-1')?.status).toBe('REVOKED');
  });

  it('ignores PROGRESS messages once task has reached FAILURE', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    act(() => {
      ws.emitMessage({ status: 'FAILURE', progress: 0, error: 'boom' });
    });
    await waitFor(() => expect(captured!.getTask('task-1')?.status).toBe('FAILURE'));

    // Server (somehow — eg stale connection) sends a late PROGRESS update.
    act(() => {
      ws.emitMessage({ status: 'PROGRESS', progress: 42, message: 'still going' });
    });

    // Wait past the 500 ms flush interval
    await new Promise((r) => setTimeout(r, 600));

    // Status must remain FAILURE, progress must NOT advance to 42.
    expect(captured!.getTask('task-1')?.status).toBe('FAILURE');
    expect(captured!.getTask('task-1')?.progress).toBe(0);
  });

  it('stores the progress code and params of a PROGRESS message (TF-736)', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    act(() => {
      ws.emitMessage({
        status: 'PROGRESS',
        progress: 50,
        message: null,
        message_code: 'question_generated',
        message_params: { current: 2, total: 6 },
      });
    });

    await waitFor(() =>
      expect(captured!.getTask('task-1')?.messageCode).toBe('question_generated'),
    );
    expect(captured!.getTask('task-1')?.messageParams).toEqual({ current: 2, total: 6 });
    expect(captured!.getTask('task-1')?.progress).toBe(50);
  });

  it('stores the error code and params of a FAILURE message (TF-967)', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    act(() => {
      ws.emitMessage({
        status: 'FAILURE',
        progress: 0,
        error: 'Verarbeitung fehlgeschlagen.',
        error_code: 'rag_task_failed',
        error_params: { attempt: 2 },
      });
    });

    await waitFor(() => expect(captured!.getTask('task-1')?.status).toBe('FAILURE'));
    const task = captured!.getTask('task-1')!;
    // The code is what errorMessageOf renders; the German text stays only as
    // fallback, not as the text of record.
    expect(task.errorCode).toBe('rag_task_failed');
    expect(task.errorParams).toEqual({ attempt: 2 });
  });

  it('shows a waiting job as queued (EXAMCRAFT-356)', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitMessage({ status: 'PENDING', progress: 0, message_code: 'task_queued', message_params: {} });
    });
    await waitFor(() => expect(captured!.getTask('task-1')?.messageCode).toBe('task_queued'));
    expect(captured!.activeTasks).toHaveLength(1);
  });

  it.each([
    ['rag_task_status_unavailable', 1000],
    ['rag_task_stream_error', 1011],
  ])('reconnects after %s instead of showing the job as failed', async (code, closeCode) => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitMessage({ status: 'FAILURE', progress: 0, error: 'x', error_code: code });
      ws.emitClose(closeCode);
    });
    expect(captured!.getTask('task-1')?.status).toBe('PENDING');

    await waitFor(() => expect(MockWebSocket.instances.length).toBe(2), { timeout: 3000 });
    act(() => {
      MockWebSocket.instances[1].emitMessage({ status: 'SUCCESS', progress: 100, result: null });
    });
    await waitFor(() => expect(captured!.getTask('task-1')?.status).toBe('SUCCESS'));
  });

  it('limits reconnects per outage, not per job', async () => {
    renderProvider();
    await startTaskAndGetWs();
    jest.useFakeTimers();
    try {
      const last = () => MockWebSocket.instances[MockWebSocket.instances.length - 1];
      const drop = () => {
        act(() => last().emitClose(1011));
        act(() => {
          jest.advanceTimersByTime(10_000);
        });
      };
      // Four outages, each followed by a message from the server.
      for (let i = 0; i < 4; i += 1) {
        drop();
        act(() => last().emitMessage({ status: 'PENDING', progress: 0, message_code: 'task_queued' }));
      }
      expect(MockWebSocket.instances).toHaveLength(5);
      expect(captured!.getTask('task-1')?.status).toBe('PENDING');

      // One outage without any message in between: three attempts, then unknown.
      for (let i = 0; i < 4; i += 1) drop();
      expect(MockWebSocket.instances).toHaveLength(8);
      expect(captured!.getTask('task-1')?.status).toBe('UNKNOWN');
    } finally {
      jest.useRealTimers();
    }
  });

  it('still reconnects on abnormal close when task is non-terminal', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    // Task is still PENDING — abnormal close should trigger reconnect.
    act(() => {
      ws.emitClose(1006);
    });
    await waitFor(() => expect(mockCheckSession).toHaveBeenCalled());

    await waitFor(
      () => expect(MockWebSocket.instances.length).toBe(2),
      { timeout: 3000 },
    );
  });

  it('does not reconnect on the auth close code when the session is gone', async () => {
    mockCheckSession.mockResolvedValue(false);
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    act(() => {
      ws.emitClose(4401);
    });

    await waitFor(() => expect(captured!.tasks['task-1'].status).toBe('UNKNOWN'));
    expect(mockCheckSession).toHaveBeenCalledTimes(1);
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('retries after the auth close code only while the session is still valid', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(4401);
    });
    await waitFor(() => expect(MockWebSocket.instances.length).toBe(2), { timeout: 3000 });
    expect(mockCheckSession).toHaveBeenCalledTimes(1);
  });

  it('does not revive a socket when the provider is torn down during the session check', async () => {
    let resolveProbe: (v: boolean) => void = () => {};
    mockCheckSession.mockReturnValue(new Promise<boolean>((r) => (resolveProbe = r)));
    const { unmount } = render(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1006);
    });
    unmount();
    await act(async () => {
      resolveProbe(true);
    });
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('does not revive a task dismissed during the session check', async () => {
    let resolveProbe: (v: boolean) => void = () => {};
    mockCheckSession.mockReturnValue(new Promise<boolean>((r) => (resolveProbe = r)));
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1006);
    });
    act(() => {
      captured!.dismissTask('task-1');
    });
    await act(async () => {
      resolveProbe(true);
    });
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('does not reconnect after dismissing a task whose socket reports a code-less close', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      captured!.dismissTask('task-1');
    });
    // The browser reports 1005 for a close without a status code.
    act(() => {
      ws.emitClose(1005);
    });
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
    expect(captured!.tasks['task-1']).toBeUndefined();
  });

  it('cancels a pending reconnect when the task is dismissed', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1011);
    });
    act(() => {
      captured!.dismissTask('task-1');
    });
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('does not reconnect on a policy close (1008) and keeps the session', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    // A PROGRESS buffered before the close must not flush over UNKNOWN.
    act(() => {
      ws.emitMessage({ task_id: 'task-1', status: 'PROGRESS', progress: 40 });
    });
    act(() => {
      ws.emitClose(1008);
    });
    expect(captured!.tasks['task-1'].status).toBe('UNKNOWN');
    expect(mockCheckSession).not.toHaveBeenCalled();
    await new Promise((r) => setTimeout(r, 1300));
    expect(captured!.tasks['task-1'].status).toBe('UNKNOWN');
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('does not reconnect after an abnormal close when the session is gone', async () => {
    mockCheckSession.mockResolvedValue(false);
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1006);
    });
    await waitFor(() => expect(captured!.tasks['task-1'].status).toBe('UNKNOWN'));
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });

  it('cancels a pending reconnect when the provider unmounts', async () => {
    const { unmount } = render(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1011);
    });
    unmount();
    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances.length).toBe(1);
  });
});

describe('GenerationTasksProvider — recovery of completed tasks (TF-608)', () => {
  const EXAM_RESULT = { exam_id: 'exam-9', questions: [{ question_text: 'Q?' }] };

  const completedTask = (taskId: string, status = 'SUCCESS') => ({
    task_id: taskId,
    status,
    progress: status === 'SUCCESS' ? 100 : 0,
    message: null,
    created_at: new Date().toISOString(),
    topic: 'Heapsort',
    question_count: 5,
  });

  it('pulls the result for a task that finished while the page was away', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-done')] });
    mockGetTaskResult.mockResolvedValue({
      task_id: 'task-done',
      status: 'SUCCESS',
      result: EXAM_RESULT,
      error: null,
    });

    renderProvider();

    await waitFor(() => expect(captured!.getTask('task-done')?.result).toEqual(EXAM_RESULT));
    expect(captured!.completedTasks).toHaveLength(1);
    expect(mockGetTaskResult).toHaveBeenCalledWith('task-done');
  });

  it('opens no WebSocket for an already-terminal task', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-done')] });

    renderProvider();

    await waitFor(() => expect(captured!.getTask('task-done')).toBeDefined());
    // The task is done — a connection for it would just be dead weight, and
    // an expired Redis entry could even demote it back to PENDING.
    expect(MockWebSocket.instances).toHaveLength(0);
  });

  it('still connects a WebSocket for a task that is still running', async () => {
    mockGetActiveTasks.mockResolvedValue({
      tasks: [{ ...completedTask('task-running'), status: 'PROGRESS', progress: 40 }],
    });

    renderProvider();

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    expect(mockGetTaskResult).not.toHaveBeenCalled();
  });

  it('keeps a task visible when its result can no longer be fetched', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-expired')] });
    mockGetTaskResult.mockRejectedValue(new Error('HTTP 404'));
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});

    renderProvider();

    await waitFor(() => expect(captured!.getTask('task-expired')?.status).toBe('SUCCESS'));
    expect(captured!.getTask('task-expired')?.result).toBeNull();
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  // TF-736: once the Celery result has expired, `result` is null — the
  // under-fill must then still be known from the job row.
  it('keeps the job-row outcome when the Celery result has expired', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-limited')] });
    mockGetTaskResult.mockResolvedValue({
      task_id: 'task-limited',
      status: 'SUCCESS',
      result: null,
      error: null,
      requested_question_count: 15,
      generated_question_count: 6,
      context_limited: true,
    });

    renderProvider();

    await waitFor(() => expect(captured!.getTask('task-limited')?.contextLimited).toBe(true));
    const task = captured!.getTask('task-limited')!;
    expect(task.result).toBeNull();
    expect(task.questionCount).toBe(15);
    expect(task.generatedQuestionCount).toBe(6);
  });

  // Regression: the recovery effect re-runs on every user/auth change
  // (e.g. impersonation start/end), not only on mount, and used to rebuild each
  // task from scratch — carrying over `result` but dropping
  // `contextLimited`/`generatedQuestionCount`. If the second refetch then
  // fails (eg the Celery result really has expired by then), the under-fill
  // notice used to be lost for the rest of the session.
  it('does not lose the recovered under-fill flags on an identity change', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-limited')] });
    mockGetTaskResult.mockResolvedValueOnce({
      task_id: 'task-limited',
      status: 'SUCCESS',
      result: null,
      error: null,
      requested_question_count: 15,
      generated_question_count: 6,
      context_limited: true,
    });

    const { rerender } = renderProvider();
    await waitFor(() => expect(captured!.getTask('task-limited')?.contextLimited).toBe(true));

    mockGetTaskResult.mockRejectedValueOnce(new Error('HTTP 404'));
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    mockUseAuth.mockReturnValue({ isAuthenticated: true, user: { id: 2 } });
    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );

    await waitFor(() => expect(mockGetActiveTasks).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(warn).toHaveBeenCalled());

    // Without the fix, the rebuild step would have reset these to
    // undefined/false before the (here: failed) refetch could restore them.
    expect(captured!.getTask('task-limited')?.contextLimited).toBe(true);
    expect(captured!.getTask('task-limited')?.generatedQuestionCount).toBe(6);
    warn.mockRestore();
  });

  it('surfaces the error message of a recovered FAILURE task', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-failed', 'FAILURE')] });
    mockGetTaskResult.mockResolvedValue({
      task_id: 'task-failed',
      status: 'FAILURE',
      result: null,
      error: 'Claude timeout',
    });

    renderProvider();

    await waitFor(() =>
      expect(captured!.getTask('task-failed')?.message).toBe('Claude timeout'),
    );
  });

  it('carries the error code of a recovered FAILURE task (TF-967)', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-failed', 'FAILURE')] });
    mockGetTaskResult.mockResolvedValue({
      task_id: 'task-failed',
      status: 'FAILURE',
      result: null,
      error: 'Die ausgewählten Dokumente enthalten zu wenig durchsuchbaren Inhalt …',
      error_code: 'rag_task_no_context',
      error_params: null,
    });

    renderProvider();

    await waitFor(() =>
      expect(captured!.getTask('task-failed')?.errorCode).toBe('rag_task_no_context'),
    );
    expect(captured!.getTask('task-failed')?.errorParams).toBeNull();
  });

  // Same trap as the under-fill flags above: the rebuild on a silent token
  // refresh must not drop the error code when the refetch then fails.
  it('does not lose the recovered error code on an identity change (TF-967)', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-failed', 'FAILURE')] });
    mockGetTaskResult.mockResolvedValueOnce({
      task_id: 'task-failed',
      status: 'FAILURE',
      result: null,
      error: 'Verarbeitung fehlgeschlagen. Bitte versuch es erneut.',
      error_code: 'rag_task_failed',
    });

    const { rerender } = renderProvider();
    await waitFor(() =>
      expect(captured!.getTask('task-failed')?.errorCode).toBe('rag_task_failed'),
    );

    mockGetTaskResult.mockRejectedValueOnce(new Error('HTTP 404'));
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    mockUseAuth.mockReturnValue({ isAuthenticated: true, user: { id: 2 } });
    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );

    await waitFor(() => expect(mockGetActiveTasks).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(warn).toHaveBeenCalled());

    expect(captured!.getTask('task-failed')?.errorCode).toBe('rag_task_failed');
    warn.mockRestore();
  });

  it('does not resurrect a task the user dismissed before the reload', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-done')] });
    mockGetTaskResult.mockResolvedValue({
      task_id: 'task-done',
      status: 'SUCCESS',
      result: EXAM_RESULT,
      error: null,
    });

    const view = renderProvider();
    await waitFor(() => expect(captured!.getTask('task-done')?.result).toEqual(EXAM_RESULT));

    act(() => {
      captured!.dismissTask('task-done');
    });
    expect(captured!.getTask('task-done')).toBeUndefined();

    // Simulate a reload: new provider, same sessionStorage.
    view.unmount();
    mockGetTaskResult.mockClear();
    renderProvider();

    await waitFor(() => expect(mockGetActiveTasks).toHaveBeenCalledTimes(2));
    expect(captured!.getTask('task-done')).toBeUndefined();
    expect(mockGetTaskResult).not.toHaveBeenCalled();
  });

  // TF-736: sessionStorage only covers this tab. Under-filled jobs now stay
  // listed for 8 hours, so the dismissal is also recorded server-side.
  it('records the dismissal on the server', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-done')] });
    renderProvider();
    await waitFor(() => expect(captured!.getTask('task-done')).toBeDefined());

    act(() => {
      captured!.dismissTask('task-done');
    });

    await waitFor(() => expect(mockDismissTask).toHaveBeenCalledWith('task-done'));
  });

  it('still hides the task when recording the dismissal fails', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    mockDismissTask.mockRejectedValue(new Error('offline'));
    mockGetActiveTasks.mockResolvedValue({ tasks: [completedTask('task-done')] });
    renderProvider();
    await waitFor(() => expect(captured!.getTask('task-done')).toBeDefined());

    act(() => {
      captured!.dismissTask('task-done');
    });

    await waitFor(() => expect(warn).toHaveBeenCalled());
    expect(captured!.getTask('task-done')).toBeUndefined();
    warn.mockRestore();
  });

  it('carries the progress code of a recovered running task (TF-736)', async () => {
    mockGetActiveTasks.mockResolvedValue({
      tasks: [
        {
          task_id: 'task-running',
          status: 'PROGRESS',
          progress: 50,
          message: null,
          message_code: 'question_generated',
          message_params: { current: 2, total: 6 },
          created_at: '2026-01-01T00:00:00Z',
          topic: 'T',
          question_count: 15,
        },
      ],
    });
    renderProvider();

    await waitFor(() =>
      expect(captured!.getTask('task-running')?.messageCode).toBe('question_generated'),
    );
    expect(captured!.getTask('task-running')?.messageParams).toEqual({ current: 2, total: 6 });
  });
});

describe('GenerationTasksProvider — Cookie-Session (EXAMCRAFT-137)', () => {
  const runningTask = (taskId: string) => ({
    task_id: taskId,
    status: 'PROGRESS',
    progress: 10,
    message: null,
    created_at: new Date().toISOString(),
    topic: 'Heapsort',
    question_count: 5,
  });

  it('übergibt beim Handshake kein Token und sendet nach dem Öffnen nichts', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    ws.emitOpen();

    expect(ws.url).toMatch(/^wss?:\/\/[^?]+\/ws\/tasks\/task-1$/);
    expect(ws.url).not.toMatch(/token|access|auth|\?/i);
    expect(ws.sentMessages).toEqual([]);
  });

  it('schliesst die Sockets des alten Benutzers bei einem Identitätswechsel und verbindet neu', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [runningTask('task-run')] });
    const { rerender } = renderProvider();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const oldSocket = MockWebSocket.instances[0];

    mockUseAuth.mockReturnValue({
      isAuthenticated: true,
      user: { id: 2 },
      checkSession: mockCheckSession,
    });
    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );

    await waitFor(() => expect(oldSocket.closeCodes).toEqual([1000]));
    // Der Handler des alten Sockets ist abgehängt: ein spätes Close plant nichts mehr.
    expect(oldSocket.onclose).toBeNull();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    expect(MockWebSocket.instances[1]).not.toBe(oldSocket);
  });

  it('verbindet nach einem abnormalen Close mit gültiger Session neu (Positivkontrolle)', async () => {
    renderProvider();
    const ws = await startTaskAndGetWs();
    act(() => {
      ws.emitClose(1011);
    });
    // Ohne diese Kontrolle bewiese der Logout-Test unten nichts: er prüft, dass
    // der Reconnect ausbleibt, den es hier nachweislich gibt.
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), { timeout: 3000 });
  });

  it('schliesst die Sockets nicht, wenn sich bei einem Re-Render die Identität nicht ändert', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [runningTask('task-run')] });
    const { rerender } = renderProvider();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = MockWebSocket.instances[0];

    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );
    await act(async () => {
      await Promise.resolve();
    });

    expect(socket.closeCodes).toEqual([]);
    expect(socket.onclose).not.toBeNull();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(mockGetActiveTasks).toHaveBeenCalledTimes(1);
  });

  it('verbindet nach einem Logout nicht mehr neu, auch nicht über geplante Reconnects', async () => {
    const { rerender } = renderProvider();
    const ws = await startTaskAndGetWs();
    // Geplanter Reconnect (1 s), dann Logout, bevor er feuert.
    act(() => {
      ws.emitClose(1011);
    });

    mockUseAuth.mockReturnValue({
      isAuthenticated: false,
      user: null,
      checkSession: mockCheckSession,
    });
    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );

    await new Promise((r) => setTimeout(r, 1300));
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  it('schliesst offene Sockets beim Logout und holt keine Tasks mehr', async () => {
    mockGetActiveTasks.mockResolvedValue({ tasks: [runningTask('task-run')] });
    const { rerender } = renderProvider();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = MockWebSocket.instances[0];
    expect(mockGetActiveTasks).toHaveBeenCalledTimes(1);

    mockUseAuth.mockReturnValue({
      isAuthenticated: false,
      user: null,
      checkSession: mockCheckSession,
    });
    rerender(
      <GenerationTasksProvider>
        <Capture />
      </GenerationTasksProvider>,
    );

    await waitFor(() => expect(socket.closeCodes).toEqual([1000]));
    expect(socket.onclose).toBeNull();
    expect(mockGetActiveTasks).toHaveBeenCalledTimes(1);
    expect(MockWebSocket.instances).toHaveLength(1);
  });
});
