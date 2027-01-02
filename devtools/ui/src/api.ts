import {
  HiveloomApiError,
  type ApiError,
  type AutopilotStatus,
  type Attachment,
  type Catalog,
  type CopilotInfo,
  type ConversationMessage,
  type ConversationRecord,
  type ConversationSelection,
  type ConversationSummary,
  type Harness,
  type HarnessDataset,
  type HarnessDetail,
  type ApplyResult,
  type Comparison,
  type ForkResult,
  type MaterializedContext,
  type MemoryRecord,
  type Proposal,
  type Provider,
  type ResearchDetail,
  type ResearchJob,
  type ResearchProgramRow,
  type RunResult,
  type RunDetail,
  type RunRow,
  type ServedMessage,
  type ServedSession,
  type TraceEvent,
  type VersionTags,
  type WorkbenchDirectory,
} from './types'

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'content-type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!response.ok) {
    // The server answers every failure with the same envelope; anything else
    // means the API process is not the thing on the other end (a stale proxy,
    // a wrong port), which is worth saying plainly rather than as "unexpected
    // token < in JSON".
    let info: ApiError
    try {
      info = ((await response.json()) as { error: ApiError }).error
    } catch {
      info = { code: 'unreachable', message: `${response.status} ${response.statusText}` }
    }
    throw new HiveloomApiError(info)
  }
  return (await response.json()) as T
}

export const api = {
  researchPrograms: (harnessId: string) =>
    call<{
      programs: ResearchProgramRow[]
      charter_template: string
      charter_templates: Record<string, string>
      form?: import('./components/Research').CharterForm
    }>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research`,
    ),

  createResearch: (harnessId: string, name: string, charter: string) =>
    call<ResearchDetail>(`/api/harnesses/${encodeURIComponent(harnessId)}/research`, {
      method: 'POST',
      body: JSON.stringify({ name, charter }),
    }),

  research: (harnessId: string, name: string) =>
    call<ResearchDetail>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research/${encodeURIComponent(name)}`,
    ),

  runResearch: (harnessId: string, name: string, until: 'unit' | 'round' | 'done') =>
    call<{ job: ResearchJob }>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research/${encodeURIComponent(name)}/run`,
      { method: 'POST', body: JSON.stringify({ until }) },
    ),

  approveResearch: (harnessId: string, name: string, contract?: string) =>
    call<ResearchDetail>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research/${encodeURIComponent(name)}/approve`,
      { method: 'POST', body: JSON.stringify(contract ? { contract } : {}) },
    ),

  answerResearch: (harnessId: string, name: string, questionId: string, answer: string) =>
    call<Record<string, unknown>>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research/${encodeURIComponent(name)}/questions/${encodeURIComponent(questionId)}`,
      { method: 'POST', body: JSON.stringify({ answer }) },
    ),

  stopResearch: (harnessId: string, name: string) =>
    call<{ ok: boolean }>(
      `/api/harnesses/${encodeURIComponent(harnessId)}/research/${encodeURIComponent(name)}/stop`,
      { method: 'POST', body: '{}' },
    ),

  copilot: () => call<CopilotInfo>('/api/copilot'),

  conversations: () =>
    call<{ conversations: ConversationSummary[] }>('/api/conversations').then(
      (result) => result.conversations,
    ),

  createConversation: () =>
    call<ConversationRecord>('/api/conversations', {
      method: 'POST',
      body: JSON.stringify({}),
    }),

  conversation: (id: string) => call<ConversationRecord>(`/api/conversations/${id}`),

  saveConversation: (
    id: string,
    body: {
      messages?: ConversationMessage[]
      selection?: ConversationSelection
      title?: string
    },
  ) =>
    call<ConversationRecord>(`/api/conversations/${id}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  deleteConversation: (id: string) =>
    call<{ ok: true }>(`/api/conversations/${id}`, { method: 'DELETE' }),

  memories: (harnessId?: string) =>
    call<{ memories: MemoryRecord[] }>(
      `/api/memories${harnessId ? `?harness=${encodeURIComponent(harnessId)}` : ''}`,
    ).then((result) => result.memories),

  remember: (content: string, harnessId?: string) =>
    call<MemoryRecord>('/api/memories', {
      method: 'POST',
      body: JSON.stringify({ content, ...(harnessId ? { harness_id: harnessId } : {}) }),
    }),

  forget: (memoryId: string) =>
    call<{ ok: true }>(`/api/memories/${memoryId}`, { method: 'DELETE' }),

  harnesses: () => call<{ harnesses: Harness[] }>('/api/harnesses').then((r) => r.harnesses),

  harness: (id: string) => call<HarnessDetail>(`/api/harnesses/${id}`),

  saveSpec: (id: string, yaml: string) =>
    call<{ ok: true; id: string }>(`/api/harnesses/${id}/spec`, {
      method: 'PUT',
      body: JSON.stringify({ yaml }),
    }),

  validate: (id: string) =>
    call<{ ok: true; name: string }>(`/api/harnesses/${id}/validate`, { method: 'POST' }),

  runs: (id: string) => call<{ runs: RunRow[] }>(`/api/harnesses/${id}/runs`).then((r) => r.runs),

  run: (runId: string) => call<RunDetail>(`/api/runs/${runId}`),

  context: (runId: string, seq: number) =>
    call<MaterializedContext>(`/api/runs/${runId}/context/${seq}`),

  catalog: () => call<{ catalog: Catalog }>('/api/catalog').then((r) => r.catalog),

  /**
   * The model directory as *one harness* sees it. Without the id the answer is
   * still correct, only broader: a provider a harness extension registered is
   * reported unavailable, because nothing said which harness is asking.
   */
  /** The providers this workbench is set up with, and what they enable. */
  workbenchProviders: () => call<WorkbenchDirectory>('/api/workbench/providers'),

  /**
   * Add or edit a provider. `api_key` is write-only: send it to set or replace
   * the key, omit it to keep the stored one. It is never returned.
   */
  putProvider: (
    name: string,
    body: { api_key?: string; models?: string[]; label?: string; base_url?: string },
  ) =>
    call<WorkbenchDirectory>(`/api/workbench/providers/${encodeURIComponent(name)}`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    }),

  deleteProvider: (name: string) =>
    call<WorkbenchDirectory>(`/api/workbench/providers/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  setDefaultModel: (model: string) =>
    call<WorkbenchDirectory>('/api/workbench/default-model', {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ model }),
    }),

  providers: (harnessId?: string) =>
    call<{ providers: Provider[] }>(
      harnessId ? `/api/providers?harness=${encodeURIComponent(harnessId)}` : '/api/providers',
    ).then((r) => r.providers),

  /**
   * Provider and id move together — the spec validates them against each
   * other — and the two sampling limits ride along, each its own validated
   * commit. Omitted fields are left alone.
   */
  setModel: (
    id: string,
    body: { selector?: string; temperature?: number | ''; max_input_tokens?: number },
  ) =>
    call<{
      ok: true
      provider: string
      id: string
      temperature: number | null
      max_input_tokens: number
    }>(`/api/harnesses/${id}/model`, { method: 'PUT', body: JSON.stringify(body) }),

  /* ------------------------------------------------- version labels */

  tags: (id: string) =>
    call<{ tags: VersionTags }>(`/api/harnesses/${id}/tags`).then((r) => r.tags),

  /** An empty label clears it; the server keeps the file, not the browser. */
  setTag: (id: string, version: string, label: string) =>
    call<{ ok: true; tags: VersionTags }>(`/api/harnesses/${id}/tags`, {
      method: 'PUT',
      body: JSON.stringify({ version, label }),
    }).then((r) => r.tags),

  /** An empty alias clears it, falling back to the run's auto-alias. */
  setRunAlias: (id: string, runId: string, alias: string) =>
    call<{ ok: true; run_id: string; alias: string | null }>(
      `/api/harnesses/${id}/runs/${runId}/alias`,
      { method: 'PUT', body: JSON.stringify({ alias }) },
    ),

  /* ---------------------------------------------------- attachments */

  /**
   * Put a file in the harness's workspace and get back the path a turn can
   * name. Base64 rather than multipart so the API keeps its single JSON
   * envelope and adds no dependency.
   */
  upload: async (id: string, file: File): Promise<Attachment> => {
    const bytes = new Uint8Array(await file.arrayBuffer())
    let binary = ''
    // In chunks: spreading a multi-megabyte array into String.fromCharCode
    // overflows the argument list.
    for (let index = 0; index < bytes.length; index += 8192) {
      binary += String.fromCharCode(...bytes.subarray(index, index + 8192))
    }
    const result = await call<{ ok: true; path: string; bytes: number; sha256: string }>(
      `/api/harnesses/${id}/files`,
      {
        method: 'POST',
        body: JSON.stringify({ name: file.name, content_base64: btoa(binary) }),
      },
    )
    return { name: file.name, path: result.path, bytes: result.bytes, sha256: result.sha256 }
  },

  /** Graceful: the run finishes its turn and lands as `stopped`, journal intact. */
  stop: (runId: string, reason?: string) =>
    call<{ ok: true; stopping: true }>(`/api/runs/${runId}/stop`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  /* --------------------------------------------------------- autopilot */

  autopilot: (id: string) => call<AutopilotStatus>(`/api/harnesses/${id}/autopilot`),
  setAutopilot: (id: string, mode: string) =>
    call<AutopilotStatus>(`/api/harnesses/${id}/autopilot`, { method: 'PUT', body: JSON.stringify({ mode }) }),
  autopilotAction: (id: string, action: 'run' | 'pause' | 'resume' | 'rollback') =>
    call<{ ok?: true }>(`/api/harnesses/${id}/autopilot/${action}`, { method: 'POST', body: '{}' }),
  dataset: (id: string) => call<HarnessDataset>(`/api/harnesses/${id}/dataset`),

  /* ------------------------------ conversations kept by `hiveloom serve` */

  sessions: (id: string) =>
    call<{ sessions: ServedSession[] }>(`/api/harnesses/${id}/sessions`).then((r) => r.sessions),
  sessionMessages: (id: string, sessionId: string) =>
    call<{ messages: ServedMessage[] }>(`/api/harnesses/${id}/sessions/${encodeURIComponent(sessionId)}`).then(
      (r) => r.messages,
    ),

  /* --------------------------------------------------------- evolution */

  proposals: (id: string, status?: string) =>
    call<{ proposals: Proposal[] }>(
      `/api/harnesses/${id}/proposals${status ? `?status=${status}` : ''}`,
    ).then((r) => r.proposals),

  /**
   * Drafts only — applying is a separate, explicit call.
   *
   * `fromParent` analyses the parent run's version instead of the one on disk:
   * a fork has no runs of its own until it is resumed, so its evidence is the
   * parent's. Only meaningful on a fork; the server refuses it elsewhere.
   */
  propose: (id: string, model?: string, fromParent?: boolean) =>
    call<{ ok: true; changed: boolean; reason?: string } & Partial<Proposal>>(
      `/api/harnesses/${id}/evolve/propose`,
      { method: 'POST', body: JSON.stringify({ model, from_parent: fromParent }) },
    ),

  /** File changes stay pending unless named in their matching approval list. */
  applyProposal: (
    id: string,
    proposalId: string,
    approveCode: string[],
    approveProse: string[],
  ) =>
    call<ApplyResult>(`/api/harnesses/${id}/proposals/${proposalId}/apply`, {
      method: 'POST',
      body: JSON.stringify({
        approve_code: approveCode,
        approve_prose: approveProse,
        apply_yaml: true,
      }),
    }),

  rejectProposal: (proposalId: string, reason: string) =>
    call<{ ok: true }>(`/api/proposals/${proposalId}/reject`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  compare: (id: string, left: string, right: string) =>
    call<Comparison>(
      `/api/harnesses/${id}/compare?left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}`,
    ),

  fork: (
    runId: string,
    body: { at?: number; name?: string; model?: string; provider?: string },
  ) =>
    call<ForkResult>(`/api/runs/${runId}/fork`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}

/**
 * Run a harness, delivering trace events as they arrive.
 *
 * The response is NDJSON — the same event vocabulary `hiveloom run --stream`
 * prints — so a chunk may split a line and a chunk may carry several. The
 * buffer below is what makes the difference invisible to callers.
 */
export async function streamRun(
  id: string,
  body: ({ input: string } | { messages: { role: string; content: string }[] }) & {
    /**
     * `provider/model-id` for this run only. Queued as an operator model
     * switch the loop consumes before its first call, so the run records a
     * `model_swap` and the harness on disk is left alone.
     */
    model?: string
  },
  onEvent: (event: TraceEvent) => void,
  signal?: AbortSignal,
  /** Called with the run id from the opening `run_accepted` frame, before the
   *  first model call returns — which is what makes stop and steer reachable. */
  onAccepted?: (runId: string) => void,
): Promise<RunResult | { type: 'error'; error: string }> {
  return streamEndpoint(
    `/api/harnesses/${id}/run`,
    body,
    onEvent,
    signal,
    onAccepted,
  )
}

/**
 * Resume a fork from the journal point it was created at: the parent's
 * conversation is replayed verbatim against the fork's harness and the run
 * continues from there. No new input — that is what makes the two comparable.
 */
export async function streamResume(
  harnessId: string,
  onEvent: (event: TraceEvent) => void,
  signal?: AbortSignal,
  onAccepted?: (runId: string) => void,
): Promise<RunResult | { type: 'error'; error: string }> {
  return streamEndpoint(`/api/harnesses/${harnessId}/resume`, {}, onEvent, signal, onAccepted)
}

/** Run the bundled Hiveloom expert. Target harnesses are tools of this run. */
export async function streamCopilot(
  body: ({ input: string } | { messages: { role: string; content: string }[] }) & {
    model?: string
    selection?: { harness_id?: string; run_id?: string }
  },
  onEvent: (event: TraceEvent) => void,
  signal?: AbortSignal,
  onAccepted?: (runId: string) => void,
): Promise<RunResult | { type: 'error'; error: string }> {
  return streamEndpoint('/api/copilot/chat', body, onEvent, signal, onAccepted)
}

async function streamEndpoint(
  path: string,
  body: unknown,
  onEvent: (event: TraceEvent) => void,
  signal?: AbortSignal,
  onAccepted?: (runId: string) => void,
): Promise<RunResult | { type: 'error'; error: string }> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
  if (!response.ok || !response.body) {
    let info: ApiError
    try {
      info = ((await response.json()) as { error: ApiError }).error
    } catch {
      info = { code: 'unreachable', message: `${response.status} ${response.statusText}` }
    }
    throw new HiveloomApiError(info)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let outcome: RunResult | { type: 'error'; error: string } | null = null

  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (!line.trim()) continue
      const frame = JSON.parse(line)
      if (frame.type === 'run_accepted') {
        onAccepted?.(frame.run_id as string)
      } else if (frame.type === 'run_result' || frame.type === 'error') {
        outcome = frame
      } else {
        onEvent(frame as TraceEvent)
      }
    }
  }

  return outcome ?? { type: 'error', error: 'the run ended without a result' }
}
