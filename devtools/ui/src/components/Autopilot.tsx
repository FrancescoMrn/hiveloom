/** Autopilot on this machine: its mode, its budget, and the cases it learns from. */
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { AutopilotStatus, HarnessDetail, HarnessDataset } from '../types'
import { ContextPick } from './ContextPick'
import { Label, Stat, StatRow, when } from './common'

const MODES = [
  { id: 'off', label: 'Off', note: 'Changes come only from the proposals above.' },
  { id: 'manual', label: 'Ask me first', note: 'Every improvement waits as a proposal.' },
  { id: 'auto_declarative', label: 'Auto, except code', note: 'Tested changes go live. New code waits for you.' },
  { id: 'auto_confirmed', label: 'Auto', note: 'Tested changes go live, and are undone if results drop.' },
]

const ORIGIN: Record<string, string> = {
  seed: 'an example you gave',
  harvest_failure: 'a failed run',
  harvest_friction: 'a run that struggled',
  outcome_failure: 'marked wrong',
  outcome_success: 'marked right',
  graduated: 'kept from a cycle',
}

export function Autopilot({
  harness,
  onChanged,
  onOpenRun,
}: {
  harness: HarnessDetail
  onChanged: () => Promise<void>
  onOpenRun: (id: string) => void
}) {
  const [status, setStatus] = useState<AutopilotStatus | null>(null)
  const [dataset, setDataset] = useState<HarnessDataset | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [nextStatus, nextDataset] = await Promise.all([api.autopilot(harness.id), api.dataset(harness.id)])
      setStatus(nextStatus)
      setDataset(nextDataset)
    } catch (exc) {
      setError(String(exc))
    }
  }, [harness.id])

  useEffect(() => {
    void load()
  }, [load])

  // A cycle runs in its own process: follow it until it ends.
  const running = status?.running ?? false
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => void load(), 3000)
    return () => window.clearInterval(timer)
  }, [running, load])

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await work()
      await Promise.all([load(), onChanged()])
    } catch (exc) {
      setError(String(exc))
    } finally {
      setBusy(false)
    }
  }

  if (!status || !dataset) return error ? <div className="copilot-error">{error}</div> : null
  const mode = status.config.enabled ? status.config.mode : 'off'
  const { working_cases: open, regression_cases: sealed } = status.dataset

  return (
    <section className="autopilot">
      <div className="autopilot-head">
        <Label>Autopilot</Label>
        <ContextPick
          label="When it finds an improvement"
          icon="ph-shield-check"
          value={mode}
          options={MODES}
          disabled={busy || running}
          onChange={(next) => {
            if (next !== mode) void act(() => api.setAutopilot(harness.id, next))
          }}
        />
        {mode !== 'off' && (
          <div className="autopilot-actions">
            <button
              className="v-btn v-btn-sm"
              disabled={busy || running || status.paused || open === 0}
              title={open === 0 ? 'There are no open test cases to learn from yet' : 'Runs with your own model key'}
              onClick={() => void act(() => api.autopilotAction(harness.id, 'run'))}
            >
              <i className={`ph ${running ? 'ph-circle-notch spin' : 'ph-play'}`} /> {running ? 'Running' : 'Run now'}
            </button>
            <button
              className="v-btn v-btn-ghost v-btn-sm"
              disabled={busy}
              onClick={() => void act(() => api.autopilotAction(harness.id, status.paused ? 'resume' : 'pause'))}
            >
              {status.paused ? 'Resume' : 'Pause'}
            </button>
            {status.active_promotion && (
              <button
                className="v-btn v-btn-ghost v-btn-sm"
                disabled={busy || running}
                onClick={() => void act(() => api.autopilotAction(harness.id, 'rollback'))}
              >
                Roll back
              </button>
            )}
          </div>
        )}
      </div>
      <p className="evolve-note">{MODES.find((item) => item.id === mode)?.note}</p>
      {error && <div className="copilot-error">{error}</div>}
      {mode !== 'off' && (
        <StatRow>
          <Stat label="Cycles" value={String(status.cycles)} />
          <Stat label="Rolled back" value={String(status.rollbacks)} />
          <Stat label={`Spent of $${status.config.max_total_usd}`} value={`$${status.spent_usd.toFixed(2)}`} />
        </StatRow>
      )}

      <Label>
        Test cases · {open} open, {sealed} sealed
      </Label>
      {dataset.criteria.length > 0 && (
        <ul className="autopilot-criteria">
          {dataset.criteria.map((item) => (
            <li key={item.id}>{item.says}</li>
          ))}
        </ul>
      )}
      {dataset.cases.length === 0 ? (
        <p className="evolve-note">
          None yet. Failed runs, and answers your backend marks as right or wrong, become test cases while autopilot is on.
        </p>
      ) : (
        <div className="autopilot-cases">
          {dataset.cases.map((item) => (
            <details key={item.id}>
              <summary>
                <span className="ellipsis">{item.input}</span>
                <em>
                  {ORIGIN[item.provenance] ?? item.provenance} · {when(item.created_at)}
                </em>
              </summary>
              <pre className="canvas-output">{item.input}</pre>
              {Object.keys(item.expected).length > 0 && (
                <>
                  <Label>Expected</Label>
                  <pre className="canvas-output">{JSON.stringify(item.expected, null, 2)}</pre>
                </>
              )}
              {item.source_run_id && (
                <button className="v-btn v-btn-ghost v-btn-sm" onClick={() => onOpenRun(item.source_run_id!)}>
                  <i className="ph ph-path" /> Open the run
                </button>
              )}
            </details>
          ))}
        </div>
      )}
      {sealed > 0 && (
        <p className="evolve-note">Sealed cases are not shown: they only confirm a change, so nothing should be tuned to them.</p>
      )}
    </section>
  )
}
