import { useRef, useState } from 'react'
import { api, streamRun } from '../api'
import { runLabel } from '../runs'
import type { Attachment, HarnessDetail, RunResult, TraceEvent } from '../types'
import { Label, StatusPill, VerdictChip } from './common'
import { ServedSessions } from './ServedSessions'

/**
 * Run the selected harness, and see how a backend would run it.
 *
 * This is a developer's test form, not an end-user page: a harness's users
 * reach it through the application in front of it, over the same HTTP API the
 * snippet below calls.
 */
export function UseHarness({
  harness,
  onChanged,
  onOpenRun,
}: {
  harness: HarnessDetail
  onChanged: () => Promise<void>
  onOpenRun: (runId: string) => void
}) {
  const abort = useRef<AbortController | null>(null)
  const filePicker = useRef<HTMLInputElement | null>(null)
  const [input, setInput] = useState('')
  const [uploaded, setUploaded] = useState<Attachment | null>(null)
  const [run, setRun] = useState<RunResult | null>(null)
  const [running, setRunning] = useState(false)
  const [liveRunId, setLiveRunId] = useState<string | null>(null)
  const [progress, setProgress] = useState('')
  const [error, setError] = useState<string | null>(null)

  const attach = async (file: File) => {
    setError(null)
    try {
      const attachment = await api.upload(harness.id, file)
      setUploaded(attachment)
      setInput((current) => current.trim() ? `${current.trimEnd()}\n${attachment.path}` : attachment.path)
    } catch (exc) {
      setError(String(exc))
    }
  }

  const submit = async () => {
    if (running || !input.trim()) return
    const controller = new AbortController()
    abort.current = controller
    setRunning(true)
    setRun(null)
    setError(null)
    setProgress('Preparing the harness…')
    try {
      const outcome = await streamRun(
        harness.id,
        { input },
        (event) => {
          const next = runProgress(event)
          if (next) setProgress(next)
        },
        controller.signal,
        (runId) => {
          setLiveRunId(runId)
          setProgress('Harness started…')
        },
      )
      if (outcome.type === 'error') throw new Error(outcome.error)
      setRun(outcome)
      try { await onChanged() } catch { /* The completed run remains valid and visible. */ }
    } catch (exc) {
      setError(exc instanceof DOMException && exc.name === 'AbortError'
        ? 'The run was stopped.'
        : String(exc))
    } finally {
      setRunning(false)
      setLiveRunId(null)
      abort.current = null
    }
  }

  return (
    <div className="use-harness">
      <form
        className="use-form"
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
      >
        <Label>Task input</Label>
        <textarea
          className="v-input"
          rows={6}
          value={input}
          disabled={running}
          placeholder={harness.description || 'What should this harness do?'}
          aria-label="Task input"
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
              event.preventDefault()
              void submit()
            }
          }}
        />
        <div className="use-actions">
          <input
            ref={filePicker}
            type="file"
            hidden
            onChange={(event) => {
              const file = event.target.files?.[0]
              event.target.value = ''
              if (file) void attach(file)
            }}
          />
          <button
            type="button"
            className="v-btn v-btn-ghost v-btn-sm"
            disabled={running}
            onClick={() => filePicker.current?.click()}
          >
            <i className="ph ph-paperclip" /> Add a file
          </button>
          {uploaded && <span className="mono canvas-note">{uploaded.path}</span>}
          <button type="submit" className="v-btn v-btn-sm" disabled={running || !input.trim()}>
            <i className="ph ph-play" /> Run
          </button>
        </div>
      </form>

      {running && (
        <div className="use-run-meta live">
          <i className="ph ph-circle-notch spin" />
          <span>{progress}</span>
          {liveRunId && <span className="mono">{liveRunId}</span>}
          <button
            className="v-btn v-btn-ghost v-btn-sm"
            onClick={() => {
              if (liveRunId) void api.stop(liveRunId, 'stopped from the Use view')
              else abort.current?.abort()
            }}
          >
            <i className="ph ph-stop" /> Stop
          </button>
        </div>
      )}
      {error && <div className="copilot-error">{error}</div>}
      {run && (
        <section className="use-result">
          <div className="use-run-meta">
            <StatusPill status={run.status} />
            <span title={run.run_id}>{runLabel(run)}</span>
            <span>{run.turns} turns</span>
            <span>${run.cost_usd.toFixed(4)}</span>
            {(run.verdicts ?? []).map((verdict) => (
              <VerdictChip
                key={verdict.verifier}
                name={verdict.verifier}
                passed={Boolean(verdict.passed)}
                title={verdict.feedback}
              />
            ))}
            <button className="v-btn v-btn-ghost v-btn-sm" onClick={() => onOpenRun(run.run_id)}>
              <i className="ph ph-path" /> Open trace
            </button>
          </div>
          <pre className="canvas-output">{run.output || run.reason || 'The run produced no output.'}</pre>
        </section>
      )}

      <section className="use-api">
        <Label>Call it from a backend</Label>
        <pre className="canvas-output">{backendSnippet(harness.path, input)}</pre>
        <p className="canvas-note">
          In a project with several harnesses the path is{' '}
          <span className="mono">/v1/harnesses/&#123;slug&#125;/runs</span>.
        </p>
      </section>
      <ServedSessions harnessId={harness.id} onOpenRun={onOpenRun} />
    </div>
  )
}

/** The two commands that turn this folder into an HTTP API and call it once. */
function backendSnippet(path: string, input: string): string {
  const body = JSON.stringify({ input: input.trim() || 'your task input' })
  return [
    `hiveloom serve ${shellQuote(path)} --port 8080`,
    '',
    'curl -X POST http://localhost:8080/v1/runs \\',
    "  -H 'Content-Type: application/json' \\",
    `  -d ${shellQuote(body)}`,
  ].join('\n')
}

function shellQuote(value: string): string {
  return /^[\w./~-]+$/.test(value) ? value : `'${value.replaceAll("'", `'\\''`)}'`
}

function runProgress(event: TraceEvent): string {
  const payload = event.payload ?? {}
  if (event.type === 'model_call') {
    return `Calling the model${payload.turn ? ` · turn ${String(payload.turn)}` : ''}…`
  }
  if (event.type === 'tool_call') return `Running ${String(payload.name ?? 'a tool')}…`
  if (event.type === 'verification_result') {
    return payload.passed ? 'Verification passed.' : 'Verification requested another attempt…'
  }
  if (event.type === 'guardrail_triggered') return 'A guardrail stopped the run.'
  return ''
}
