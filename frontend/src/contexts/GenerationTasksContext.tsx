import React, {
  createContext,
  useContext,
  useState,
  useRef,
  useEffect,
  useCallback,
} from 'react';
import { useAuth } from './AuthContext';
import i18n from '../i18n';
import { AppError } from '../errors';
import { readParams } from '../errors/errorBody';
import {
  readSessionSnapshot,
  writeSessionSnapshot,
} from '../utils/sessionSnapshot';
import type {
  GenerationTaskState,
  GenerationTasksContextType,
  RAGExamRequest,
  TaskStatusMessage,
} from '../types';
import { isJobStateUnknown } from '../utils/generationTaskDisplay';
import { reportUnexpectedError } from '../utils/errorReporting';

const GenerationTasksContext = createContext<GenerationTasksContextType | undefined>(undefined);

const FLUSH_INTERVAL_MS = 500;
const WS_RECONNECT_MAX_RETRIES = 3;
const WS_RECONNECT_BASE_DELAY_MS = 1000;
// Close codes of /ws/tasks (docs/developer/websocket-close-codes.md).
// 4401: the handshake had no valid session. 1008: policy violation of a valid
// session (foreign task/origin). 1006: abnormal closure, which is also what a
// browser reports when a proxy rejects the handshake.
const WS_CLOSE_UNAUTHENTICATED = 4401;
const WS_CLOSE_POLICY = 1008;
const WS_CLOSE_ABNORMAL = 1006;
const TERMINAL_STATUSES = new Set(['SUCCESS', 'FAILURE', 'REVOKED']);

// TF-608: dismissed tasks survive the reload. Without this, the recently
// completed jobs that `/active-tasks` has included since TF-608 would
// reappear on every page load — exactly the notice the user just closed.
// TF-736: the backend now remembers the dismissal as well
// (POST /tasks/{task_id}/dismiss), which also covers new tabs, a new login
// and other devices. This tab-local copy stays as the immediate guard: it
// holds while the request is in flight or failed, and for entries the backend
// deliberately doesn't mark (unfinished jobs, a superuser's foreign jobs).
const DISMISSED_TASKS_KEY = 'dismissedGenerationTasks';
const DISMISSED_TASKS_VERSION = 1;
// Caps the snapshot; completed jobs are recoverable for 30 minutes, under-
// filled ones for 8 hours (COMPLETED_TASK_MAX_AGE /
// CONTEXT_LIMITED_TASK_MAX_AGE in the backend).
const DISMISSED_TASKS_MAX = 50;

const readDismissedTaskIds = (): string[] => {
  const stored = readSessionSnapshot<string[]>(DISMISSED_TASKS_KEY, DISMISSED_TASKS_VERSION);
  // `readSessionSnapshot` only version-gates the envelope, not the payload
  // shape — an entry from an incompatible previous build could pass
  // `Array.isArray` while containing non-string elements. Filter defensively
  // so a corrupted entry just fails to un-dismiss a task, instead of silently
  // producing a `string[]` that isn't one.
  return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === 'string') : [];
};

const rememberDismissedTaskId = (taskId: string): void => {
  const next = [taskId, ...readDismissedTaskIds().filter((id) => id !== taskId)].slice(
    0,
    DISMISSED_TASKS_MAX
  );
  writeSessionSnapshot(DISMISSED_TASKS_KEY, DISMISSED_TASKS_VERSION, next);
};

export const GenerationTasksProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { isAuthenticated, user, checkSession } = useAuth();
  // The identity behind the session cookie: it changes on an impersonation
  // start/end, where the open sockets (authenticated at their handshake) and
  // the recovered task list belong to the previous identity.
  const userId = user?.id ?? null;
  const [tasks, setTasks] = useState<Record<string, GenerationTaskState>>({});
  // TF-608: lets the recovery effect below read the *current* task state
  // (in particular an already-fetched `result`) without depending on `tasks`
  // itself — depending on it would re-run the recovery effect on every
  // state update it causes, i.e. an infinite loop. Kept in sync by the
  // effect right after this declaration, which always runs before the
  // recovery effect (source order = commit order for same-phase effects).
  const tasksRef = useRef<Record<string, GenerationTaskState>>({});
  const progressRef = useRef<Record<string, Partial<GenerationTaskState>>>({});
  // Synchronous record of which task_ids have reached a terminal state. Updated
  // INSIDE `setTasks` updaters (sync) before the React commit phase, so the
  // sticky-terminal guards in `ws.onmessage`/`ws.onclose` cannot lose a race
  // against the post-render `useEffect` that would mirror full task state.
  // The race scenario: server sends FAILURE, then closes the socket in the
  // same JS turn — `ws.onclose` fires before React re-renders, so a `tasks`-
  // mirror ref would still show pre-FAILURE state. The Set is the minimal
  // sync witness needed to make the guards reliable.
  const terminalTaskIdsRef = useRef<Set<string>>(new Set());
  const wsRef = useRef<Record<string, WebSocket>>({});
  const flushIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // Scheduled reconnects per task: cancelled on cleanup, so a logout or an
  // identity switch cannot revive a socket afterwards.
  const reconnectTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  // Bumped on every cleanup; an async close handler that finishes after a
  // cleanup (session probe in flight) sees a changed value and does nothing.
  const generationRef = useRef(0);
  const checkSessionRef = useRef(checkSession);
  useEffect(() => {
    checkSessionRef.current = checkSession;
  }, [checkSession]);

  // Keep `tasksRef` mirroring `tasks` after every commit. Unlike
  // `terminalTaskIdsRef` above, this doesn't need same-turn sync (no
  // WebSocket-callback race to beat) — an ordinary post-commit effect is
  // enough, and it must run before the recovery effect further below, which
  // source order guarantees for same-phase effects.
  useEffect(() => {
    tasksRef.current = tasks;
  }, [tasks]);

  // Flush progress from ref to state periodically
  useEffect(() => {
    flushIntervalRef.current = setInterval(() => {
      const pending = progressRef.current;
      if (Object.keys(pending).length === 0) return;

      setTasks((prev) => {
        const next = { ...prev };
        for (const [taskId, updates] of Object.entries(pending)) {
          if (next[taskId]) {
            next[taskId] = { ...next[taskId], ...updates };
          }
        }
        return next;
      });
      progressRef.current = {};
    }, FLUSH_INTERVAL_MS);

    return () => {
      if (flushIntervalRef.current) clearInterval(flushIntervalRef.current);
    };
  }, []);

  // Connect WebSocket for a task
  const connectWebSocket = useCallback((taskId: string, retryCount = 0) => {
    clearTimeout(reconnectTimersRef.current[taskId]);
    delete reconnectTimersRef.current[taskId];
    if (wsRef.current[taskId]) {
      // Detach first: closing the replaced socket must not run its reconnect logic.
      wsRef.current[taskId].onclose = null;
      wsRef.current[taskId].close();
    }

    const apiBaseUrl = process.env.REACT_APP_API_URL || 'http://localhost:8000';
    const wsBase = apiBaseUrl.replace(/^http/, 'ws');
    // The session cookie authenticates the handshake (EXAMCRAFT-126): the
    // socket must target the same origin as the API, nothing is sent after open.
    const ws = new WebSocket(`${wsBase}/ws/tasks/${taskId}`);
    wsRef.current[taskId] = ws;

    // Reconnects since the last message from the server. A waiting job keeps its
    // socket for hours, so the limit applies per outage, not per job.
    let attempts = retryCount;
    // The server could not read the job's state and is about to close the socket.
    let stateUnreadable = false;

    const markUnknown = (reason: string) => {
      console.warn(
        `[GenerationTasks] Task ${taskId} marked UNKNOWN: ${reason}`
      );
      // A buffered PROGRESS must not flush over the UNKNOWN status.
      delete progressRef.current[taskId];
      setTasks((prev) => {
        const current = prev[taskId];
        // A task that reached a terminal state meanwhile keeps it.
        if (!current || TERMINAL_STATUSES.has(current.status)) return prev;
        return { ...prev, [taskId]: { ...current, status: 'UNKNOWN' } };
      });
    };

    const scheduleReconnect = () => {
      if (attempts >= WS_RECONNECT_MAX_RETRIES) {
        markUnknown('reconnect attempts exhausted');
        return;
      }
      const delay = WS_RECONNECT_BASE_DELAY_MS * Math.pow(2, attempts);
      reconnectTimersRef.current[taskId] = setTimeout(() => {
        delete reconnectTimersRef.current[taskId];
        connectWebSocket(taskId, attempts + 1);
      }, delay);
    };

    ws.onmessage = (event) => {
      let data: TaskStatusMessage;
      try {
        data = JSON.parse(event.data);
      } catch (parseErr) {
        console.warn('[GenerationTasks] Failed to parse WebSocket message:', parseErr);
        return;
      }

      // Sticky-terminal guard: once a task has reached SUCCESS/FAILURE/REVOKED,
      // ignore any further messages (eg stale Redis state on reconnect, late
      // PROGRESS from a worker that doesn't know it failed). The Set check is
      // synchronous — no React-render race like a `tasks`-mirror ref would have.
      if (terminalTaskIdsRef.current.has(taskId)) {
        return;
      }

      if (isJobStateUnknown(data.error_code)) {
        // Not a failure of the job: it may still wait or run (EXAMCRAFT-356).
        stateUnreadable = true;
        return;
      }
      attempts = 0;

      if (data.status === 'SUCCESS') {
        terminalTaskIdsRef.current.add(taskId);
        setTasks((prev) => ({
          ...prev,
          [taskId]: {
            ...prev[taskId],
            status: 'SUCCESS',
            progress: 100,
            message: data.message || i18n.t('contexts.generationTasks.done'),
            result: data.result ?? null,
          },
        }));
        delete progressRef.current[taskId];
      } else if (data.status === 'FAILURE' || data.status === 'REVOKED') {
        terminalTaskIdsRef.current.add(taskId);
        setTasks((prev) => ({
          ...prev,
          [taskId]: {
            ...prev[taskId],
            status: data.status,
            progress: prev[taskId]?.progress ?? 0,
            message: data.error || i18n.t('contexts.generationTasks.errorOccurred'),
            // TF-967: rendered in the current language by errorMessageOf;
            // `message` above is only the fallback when the code is missing
            // or unknown.
            errorCode: data.error_code ?? null,
            errorParams: readParams(data.error_params) ?? null,
            result: null,
          },
        }));
        delete progressRef.current[taskId];
      } else {
        // PROGRESS / PENDING / STARTED / RETRY - buffer in ref
        progressRef.current[taskId] = {
          status: data.status,
          progress: data.progress ?? 0,
          message: data.message ?? null,
          // TF-736: rendered in the user's language by progressMessageOf.
          messageCode: data.message_code ?? null,
          messageParams: data.message_params ?? null,
        };
      }
    };

    ws.onclose = (event) => {
      // A newer socket for the same task may already own the slot.
      if (wsRef.current[taskId] === ws) delete wsRef.current[taskId];

      // Sticky-terminal guard: if the task already reached a terminal state
      // (set sync inside the `ws.onmessage` handler before the `setTasks`
      // call), NEVER reconnect. Reconnecting would re-fetch possibly-stale
      // Redis state and could overwrite the committed terminal status with
      // PROGRESS/PENDING from a stale worker.
      if (terminalTaskIdsRef.current.has(taskId)) {
        return;
      }

      if (stateUnreadable) {
        scheduleReconnect();
        return;
      }

      if (event.code === 1000 || event.code === 1001) return;

      // Policy violation of a valid session (foreign task/origin): retrying
      // cannot help.
      if (event.code === WS_CLOSE_POLICY) {
        markUnknown(`rejected by the server (close code ${event.code})`);
        return;
      }

      // A rejected handshake (4401) or an abnormal closure (1006) must not be
      // retried blindly: check the session first. On 401 the auth context signs
      // the user out and the task ends as UNKNOWN. A still valid session means
      // the cause was transient (e.g. a lapsed impersonation cookie), so the
      // bounded reconnect applies.
      if (event.code === WS_CLOSE_UNAUTHENTICATED || event.code === WS_CLOSE_ABNORMAL) {
        const generation = generationRef.current;
        void checkSessionRef.current().then((sessionValid) => {
          // Gone or finished meanwhile (cleanup, dismiss, retry, terminal state):
          // nothing to revive and nothing to overwrite.
          if (
            generation !== generationRef.current ||
            !tasksRef.current[taskId] ||
            terminalTaskIdsRef.current.has(taskId)
          ) {
            return;
          }
          if (sessionValid) scheduleReconnect();
          else markUnknown(`session no longer valid (close code ${event.code})`);
        });
        return;
      }

      scheduleReconnect();
    };

    ws.onerror = (event) => {
      console.warn(`[GenerationTasks] WebSocket error for task ${taskId}:`, event);
      // onclose will fire after onerror and handle reconnection
    };
  }, []);

  // Recovery: fetch recoverable tasks on mount when authenticated
  useEffect(() => {
    if (!isAuthenticated) return;

    const recover = async () => {
      try {
        const { loadRAGService } = await import('../utils/componentLoader');
        const RAGService = await loadRAGService();
        if (!RAGService) return;

        const response = await RAGService.getActiveTasks();
        const dismissed = new Set(readDismissedTaskIds());

        const recovered: Record<string, GenerationTaskState> = {};
        // TF-608: tasks that finished during a page navigation are now
        // included as terminal entries since TF-608. There's no WebSocket
        // left for them (the task is done) — their result is fetched via
        // HTTP so the result view stays reachable.
        const terminalTaskIds: string[] = [];
        for (const task of response.tasks) {
          if (dismissed.has(task.task_id)) continue;

          // TF-608 fix: this effect runs not only on mount but again on
          // every `isAuthenticated`/user change (see the dependency array below)
          // — mid-session, not only after a reload.
          // Without `tasksRef`, a `result` already loaded via WebSocket or a
          // previous recovery pass would get overwritten here with `null`
          // and would stay unreachable until the (possibly failing) refetch
          // further below.
          const existingTask = tasksRef.current[task.task_id];
          const existingResult = existingTask?.result ?? null;
          recovered[task.task_id] = {
            taskId: task.task_id,
            status: task.status as GenerationTaskState['status'],
            progress: task.progress,
            message: task.message,
            messageCode: task.message_code ?? null,
            messageParams: task.message_params ?? null,
            topic: task.topic,
            questionCount: task.question_count,
            createdAt: task.created_at,
            result: existingResult,
            // TF-736: carried over alongside `result` for the same reason —
            // a repeated recovery pass must not wipe out an under-fill notice
            // that a previous recovery pass already fetched from the job row.
            generatedQuestionCount: existingTask?.generatedQuestionCount ?? null,
            contextLimited: existingTask?.contextLimited ?? false,
            // TF-967: same reason — /active-tasks carries no error, and the
            // refetch below may find the Celery result expired.
            errorCode: existingTask?.errorCode ?? null,
            errorParams: existingTask?.errorParams ?? null,
          };

          if (TERMINAL_STATUSES.has(task.status)) {
            // Set the sticky-terminal guard up front: a straggling PROGRESS
            // message arriving later from an old connection must not demote
            // an already-finished task.
            terminalTaskIdsRef.current.add(task.task_id);
            // Only refetch if we don't already have the result — saves an
            // unnecessary roundtrip and prevents a failing refetch (Celery
            // result meanwhile expired) from making an already-visible
            // result unreachable.
            if (!existingResult) {
              terminalTaskIds.push(task.task_id);
            }
          } else {
            connectWebSocket(task.task_id);
          }
        }

        if (Object.keys(recovered).length > 0) {
          setTasks((prev) => ({ ...prev, ...recovered }));
        }

        // Refetch results one by one. Swallow errors per task: an expired
        // Celery result entry must not drag down the others — the task then
        // simply stays visible without a detail view.
        await Promise.all(
          terminalTaskIds.map(async (taskId) => {
            try {
              const detail = await RAGService.getTaskResult(taskId);
              setTasks((prev) =>
                prev[taskId]
                  ? {
                      ...prev,
                      [taskId]: {
                        ...prev[taskId],
                        result: detail.result ?? null,
                        message: detail.error ?? prev[taskId].message,
                        // TF-967: kept as code, like the WebSocket path.
                        errorCode: detail.error_code ?? prev[taskId].errorCode ?? null,
                        errorParams: detail.error_code
                          ? readParams(detail.error_params) ?? null
                          : prev[taskId].errorParams ?? null,
                        // TF-736: kept from the job row so the under-fill
                        // notice survives an expired Celery result.
                        questionCount:
                          detail.requested_question_count ?? prev[taskId].questionCount,
                        generatedQuestionCount: detail.generated_question_count ?? null,
                        contextLimited: detail.context_limited === true,
                      },
                    }
                  : prev
              );
            } catch (err) {
              console.warn(
                `[GenerationTasks] Failed to recover result for task ${taskId}:`,
                err
              );
            }
          })
        );
      } catch (err) {
        console.error('[GenerationTasks] Failed to recover active tasks:', err);
      }
    };

    recover();

    return () => {
      // Detach onclose first: a stale socket of the previous identity must not
      // schedule a reconnect after a logout or an impersonation switch.
      generationRef.current += 1;
      Object.values(reconnectTimersRef.current).forEach(clearTimeout);
      reconnectTimersRef.current = {};
      Object.values(wsRef.current).forEach((ws) => {
        ws.onclose = null;
        ws.close(1000);
      });
      wsRef.current = {};
    };
  }, [isAuthenticated, userId, connectWebSocket]);

  const startGeneration = useCallback(async (request: RAGExamRequest): Promise<string> => {
    const { loadRAGService } = await import('../utils/componentLoader');
    const RAGService = await loadRAGService();
    if (!RAGService) throw new AppError('rag_not_available_in_core', 'RAGService not available in Core mode');

    const { task_id } = await RAGService.triggerGeneration(request);

    setTasks((prev) => ({
      ...prev,
      [task_id]: {
        taskId: task_id,
        status: 'PENDING',
        progress: 0,
        message: i18n.t('contexts.generationTasks.started'),
        topic: request.topic,
        questionCount: request.question_count,
        createdAt: new Date().toISOString(),
        result: null,
      },
    }));

    connectWebSocket(task_id);

    return task_id;
  }, [connectWebSocket]);

  const retryTask = useCallback(async (taskId: string): Promise<string> => {
    const { loadRAGService } = await import('../utils/componentLoader');
    const RAGService = await loadRAGService();
    if (!RAGService) throw new AppError('rag_not_available_in_core', 'RAGService not available in Core mode');

    const { task_id: newTaskId } = await RAGService.retryGeneration(taskId);

    // Close old WebSocket to prevent resource leak
    clearTimeout(reconnectTimersRef.current[taskId]);
    delete reconnectTimersRef.current[taskId];
    if (wsRef.current[taskId]) {
      // Detach first: a close without a code reports 1005, which would
      // otherwise schedule a reconnect for a task that is gone.
      wsRef.current[taskId].onclose = null;
      wsRef.current[taskId].close(1000);
      delete wsRef.current[taskId];
    }

    setTasks((prev) => {
      const oldTask = prev[taskId];
      const next = { ...prev };
      delete next[taskId];
      next[newTaskId] = {
        taskId: newTaskId,
        status: 'PENDING',
        progress: 0,
        message: i18n.t('contexts.generationTasks.retrying'),
        topic: oldTask?.topic ?? null,
        questionCount: oldTask?.questionCount ?? null,
        createdAt: new Date().toISOString(),
        result: null,
      };
      return next;
    });

    connectWebSocket(newTaskId);

    return newTaskId;
  }, [connectWebSocket]);

  const dismissTask = useCallback((taskId: string) => {
    rememberDismissedTaskId(taskId);
    // TF-736: fire-and-forget. A failed request only means the entry may come
    // back in another tab; this tab is covered by the sessionStorage copy.
    void (async () => {
      try {
        const { loadRAGService } = await import('../utils/componentLoader');
        const RAGService = await loadRAGService();
        await RAGService?.dismissTask(taskId);
      } catch (err) {
        console.warn(`[GenerationTasks] Failed to record dismissal of task ${taskId}:`, err);
        // Otherwise invisible: the entry would just keep coming back in other
        // tabs for up to 8 hours.
        reportUnexpectedError(err, { op: 'generationTasks.dismiss', taskId });
      }
    })();
    setTasks((prev) => {
      const next = { ...prev };
      delete next[taskId];
      return next;
    });
    clearTimeout(reconnectTimersRef.current[taskId]);
    delete reconnectTimersRef.current[taskId];
    if (wsRef.current[taskId]) {
      // Detach first: a close without a code reports 1005, which would
      // otherwise schedule a reconnect for a task that is gone.
      wsRef.current[taskId].onclose = null;
      wsRef.current[taskId].close(1000);
      delete wsRef.current[taskId];
    }
  }, []);

  const getTask = useCallback((taskId: string) => tasks[taskId], [tasks]);

  const activeTasks = Object.values(tasks).filter((t) => !TERMINAL_STATUSES.has(t.status));
  const completedTasks = Object.values(tasks).filter((t) => TERMINAL_STATUSES.has(t.status));

  return (
    <GenerationTasksContext.Provider
      value={{ tasks, activeTasks, completedTasks, startGeneration, retryTask, dismissTask, getTask }}
    >
      {children}
    </GenerationTasksContext.Provider>
  );
};

export const useGenerationTasks = (): GenerationTasksContextType => {
  const context = useContext(GenerationTasksContext);
  if (!context) {
    throw new Error('useGenerationTasks must be used within GenerationTasksProvider');
  }
  return context;
};
