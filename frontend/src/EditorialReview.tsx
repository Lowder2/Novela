import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, put, streamApproval, streamDraft, type Chapter, type Model, type Result } from './api';
import type { ContinuityChoice } from './Continuity';
import type { ProfileChoice, ProfileContext } from './api';
import { ProfileContextChoices } from './CharacterProfile';
import { completionBudgetLabel, previewCostLabel } from './CompletionBudget';
import type { CompletionSettings } from './api';

const passes = [
  ['dialogue', 'Dialogue and personality', 'Check character voice, dialogue, and behavioral consistency.'],
  ['continuity', 'Lore and continuity', 'Check established facts and internal contradictions.'],
  ['sequencing', 'Action and sequencing', 'Check movement, logical progression, and event sequencing.'],
  ['prose', 'Prose authenticity', 'Check repetitive patterns, unnatural phrasing, and excessive exposition.'],
  ['appearance', 'Appearance and visual continuity', 'Check physical descriptions, clothing, and visual consistency.'],
] as const;
type Pass = typeof passes[number][0];
type Decision = 'open' | 'dismissed' | 'manual' | 'selected' | 'addressed';
type Preferences = {
  shared: string; enabled: Pass[]; overrides: Partial<Record<Pass, string>>;
  sharedStructured: boolean; structured: Partial<Record<Pass, boolean>>;
  sharedLimit: string; limits: Partial<Record<Pass, string>>;
};
type Evidence = { context_paths: string[]; continuity: ContinuityChoice[]; profiles?: ProfileChoice[] };
type Finding = {
  id: string; pass: Pass; quote: string; priority: string; reason: string; evidence: string; suggestion: string;
  location: string; span: [number, number] | null; decision: Decision; evidence_verified: boolean;
};
export type ManualFinding = { batchId: string; item: Finding; saved: boolean };
type ReviewPass = {
  kind: Pass; status: 'queued' | 'running' | 'completed' | 'failed' | 'incomplete' | 'cancelled';
  findings: Finding[]; limited?: boolean;
  requested_model: string; resolved_model?: string | null; estimated_cost_usd?: number | null;
  usage?: Record<string, number | null> | null; error?: { message: string };
  settings?: Evidence & { kind: Pass; model: string; max_completion_tokens: number | null; structured: boolean };
};
type Source = { chapter_id: string; body: string; candidate_id: string | null; creative_model: string | null;
  manuscript_sha256: string; project_sha256: string; source_body_sha256: string };
type Batch = {
  run_id: string; status: string; passes: ReviewPass[]; source: Omit<Source, 'body'>;
  started_at: string; retryable_passes: Pass[]; stale: boolean; revision_ready: boolean; retry_of: string | null; error?: { message: string };
};
type BatchPreview = {
  approval_id: string; estimated_cost_usd: number | null; max_cost_usd: number | null; unpriced_passes: Pass[];
  passes: { kind: Pass; model: string; provider_url: string; sources: string[]; request_preview: object; estimated_input_tokens: number;
    estimated_total_tokens: number; max_completion_tokens: number | null; context_capacity: number | null;
    budget_status: string; estimated_cost_usd: number | null; max_cost_usd: number | null }[];
};
type ReviewProgress = { kind: Pass; status: 'running' } | ReviewPass;
type ReviewExecution = {
  preview: BatchPreview; sourceBodyHash: string; passes: ReviewPass[]; runId: string;
  startedAt: number; finishedAt: number | null; cancelRequested: boolean; error?: string;
};
type ReplacementPreview = {
  sources: string[];
  approval_id: string; request_preview: object; selected: string; budget: {
    estimated_input_tokens: number; reserved_completion_tokens: number | null; estimated_cost_usd: number | null;
    max_cost_usd: number | null; status: string;
  };
};
type EvidenceFile = { path: string; label: string; profile_context?: ProfileContext };

const defaults: Preferences = {
  shared: '', enabled: ['dialogue', 'continuity', 'sequencing'], overrides: {}, sharedStructured: false, structured: {},
  sharedLimit: '', limits: {},
};
const noEvidence: Evidence = { context_paths: [], continuity: [] };
const validOverride = (value: number) => Number.isInteger(value) && value >= 128 && value <= 12000;
const money = (value?: number | null) => value == null ? 'Unpriced' : '$' + value.toFixed(6);
const labelFor = (kind: string) => passes.find(([value]) => value === kind)?.[1] ?? kind;
const evidenceCount = (value: Evidence = noEvidence) => value.context_paths.length + value.continuity.length;
const passStatus: Record<ReviewPass['status'], string> = {
  queued: 'Waiting', running: 'Reviewing', completed: 'Completed',
  failed: 'Failed', incomplete: 'Incomplete', cancelled: 'Cancelled',
};

function ReviewPassStatuses({ rows }: { rows: ReviewPass[] }) {
  return <ul className="review-status-list">
    {rows.map(pass => {
      const status = pass.status === 'incomplete' && pass.error ? 'Failed' : passStatus[pass.status];
      return <li key={pass.kind}>
        <div className="review-status-row">
          <strong>{labelFor(pass.kind)}</strong>
          <span role="status" aria-label={labelFor(pass.kind)}>
            {status}{pass.status === 'completed' && !pass.findings.length && ' · No findings'}
          </span>
        </div>
        <div className="hint">Model {pass.resolved_model || pass.requested_model}{pass.limited && ' · Limited to five findings'}</div>
        {pass.error && <p className="review-status-error">{pass.error.message}</p>}
        {(pass.usage || pass.estimated_cost_usd != null || pass.status === 'completed' || pass.error) && <div className="hint">
          {pass.usage ? <>{pass.usage.prompt_tokens?.toLocaleString() ?? 'Unknown'} input /{' '}
            {pass.usage.completion_tokens?.toLocaleString() ?? 'unknown'} output tokens
            {pass.usage.reasoning_tokens != null && <> ({pass.usage.reasoning_tokens.toLocaleString()} reasoning)</>}
            {pass.usage.total_tokens != null && <> · {pass.usage.total_tokens.toLocaleString()} total tokens</>}
          </> : 'Usage unavailable'} ·{' '}
          {pass.estimated_cost_usd == null ? 'Cost unavailable' : 'Estimated cost ' + money(pass.estimated_cost_usd)}
        </div>}
      </li>;
    })}
  </ul>;
}

function FindingPriority({ priority }: { priority: string }) {
  return <span className="finding-badge" data-priority={priority}>
    <span className="visually-hidden">Priority </span>{priority}
  </span>;
}

function FindingGuidance({ item }: { item: Finding }) {
  return <>
    <section className="finding-comment">
      <h5>Editorial comment</h5>
      <p>{item.reason}</p>
    </section>
    <section className="finding-suggestion">
      <div className="finding-heading">
        <h5>Suggested fix</h5>
        {item.suggestion && <small>Reviewer guidance</small>}
      </div>
      {item.suggestion ? <p>{item.suggestion}</p> : <p className="finding-help">No recommendation provided.</p>}
    </section>
  </>;
}

export function ManualFindingPanel({ item, busy, onBack }: { item: Finding; busy: boolean; onBack: () => void }) {
  const content = <>
    <div className="finding-heading"><h4>{labelFor(item.pass)}</h4><FindingPriority priority={item.priority} /></div>
    <FindingGuidance item={item} />
    <button type="button" disabled={busy} onClick={onBack}>Back to finding</button>
  </>;
  return <>
    <aside className="manual-finding-panel manual-finding-sidebar" aria-label="Active finding">
      <h3>Active finding</h3>
      {content}
    </aside>
    <details className="manual-finding-panel manual-finding-disclosure" open>
      <summary>Active finding</summary>
      {content}
    </details>
  </>;
}

function EditorialFinding({ item, batch, matchingSource, pending, reviewRunning, locked, canAddress, onJump, onDecide }: {
  item: Finding; batch?: Batch; matchingSource: boolean; pending: boolean; reviewRunning: boolean; locked: boolean;
  canAddress: boolean; onJump: (span: [number, number]) => void; onDecide: (item: Finding, decision: Decision) => void;
}) {
  const span = item.location === 'exact' ? item.span : null;
  const stale = !!batch?.stale;
  const canEdit = !!batch?.revision_ready && !locked;
  const selected = item.decision === 'selected';
  const addressed = item.decision === 'addressed';
  const closed = item.decision === 'dismissed' || addressed;

  return <article className="editorial-finding" aria-labelledby={`finding-${item.id}`}>
    <header className="finding-header">
      <h4 id={`finding-${item.id}`} tabIndex={-1}>{labelFor(item.pass)}</h4>
      <div className="finding-heading">
        {addressed && <span className="finding-badge" data-decision="addressed">Addressed</span>}
        <FindingPriority priority={item.priority} />
      </div>
    </header>

    <section className="finding-passage">
      <div className="finding-heading">
        <h5>Manuscript passage</h5>
        <span className="finding-badge" data-verification={span && !stale ? 'verified' : 'unverified'}>
          {!span ? 'Unverified passage' : stale ? 'Earlier version' : 'Verified passage'}
        </span>
      </div>
      <blockquote className="prose">{item.quote}</blockquote>
      {span && matchingSource && !stale && <button type="button" className="finding-jump"
        disabled={pending && !reviewRunning} onClick={() => onJump(span)}>Jump to passage</button>}
      {!span ? <p className="finding-help">
        {item.location === 'ambiguous' ? 'This quotation appears more than once in the reviewed prose.'
          : 'This quotation was not found in the reviewed prose.'}{' '}
        Jump to passage and revision selection require a unique match.
        {canEdit && ' Edit myself opens the manuscript without selecting a passage.'}
      </p> : stale ? <p className="finding-help">The reviewed prose has changed. Jump to passage and revision selection are unavailable.</p>
        : !matchingSource && <p className="finding-help">Open the matching review source to jump to this passage.</p>}
    </section>

    <FindingGuidance item={item} />

    <details className="finding-evidence">
      <summary>Supporting evidence
        {item.evidence && <span className="finding-badge" data-verification={item.evidence_verified ? 'verified' : 'unverified'}>
          {item.evidence_verified ? 'Verified quotation' : 'Unverified quotation'}
        </span>}
      </summary>
      {item.evidence ? <blockquote>{item.evidence}</blockquote> : <p className="finding-help">No supporting quotation provided.</p>}
    </details>

    <footer className="actions finding-actions" role="group" aria-label="Author actions">
      <button type="button" disabled={pending || !batch} onClick={() => onDecide(item, closed ? 'open' : 'dismissed')}>
        {closed ? 'Reopen finding' : 'Dismiss'}
      </button>
      {!addressed && <>
        <button type="button" disabled={pending || !canEdit} onClick={() => onDecide(item, 'manual')}>Edit myself</button>
        <button type="button" disabled={pending || !span || !batch || stale} aria-pressed={selected}
          onClick={() => onDecide(item, selected ? 'open' : 'selected')}>
          {selected ? 'Remove from revision' : 'Select for revision'}
        </button>
      </>}
      {canAddress && item.decision === 'manual' && <button type="button" disabled={pending}
        onClick={() => onDecide(item, 'addressed')}>Mark as addressed</button>}
    </footer>
  </article>;
}

function ReviewExecutionStatus({ execution, onCancel }: { execution: ReviewExecution; onCancel: () => void }) {
  const { passes: rows, runId, startedAt, finishedAt, cancelRequested, error } = execution;
  const [now, setNow] = useState(() => performance.now());
  const statusHeading = useRef<HTMLHeadingElement>(null);
  const running = finishedAt === null;
  const completed = rows.filter(pass => pass.status === 'completed').length;
  const elapsed = Math.floor(Math.max(0, (finishedAt ?? now) - startedAt) / 1000);
  const clock = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0');
  const unresolved = rows.some(pass => pass.status === 'queued' || pass.status === 'running');
  const finishedMessage = !runId ? 'The batch start could not be confirmed.'
    : unresolved ? 'Showing the last reported statuses for unfinished reviews.' : 'Batch finished.';

  useEffect(() => {
    statusHeading.current?.focus();
  }, [startedAt]);

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(performance.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running, startedAt]);

  return <section className="review-execution" aria-labelledby="review-execution-heading">
    <div className="review-header">
      <h3 id="review-execution-heading" ref={statusHeading} tabIndex={-1}>Batch execution</h3>
      {running && runId && <button type="button" disabled={cancelRequested} onClick={onCancel}>
        {cancelRequested ? 'Cancellation requested' : 'Cancel reviews'}
      </button>}
    </div>
    <div className="review-status-row">
      <strong role="status">{completed} of {rows.length} reviews completed</strong>
      <span>Elapsed {clock}</span>
    </div>
    <progress aria-label="Completed reviews" value={completed} max={rows.length} />
    <p className="hint" id="review-execution-note" role="status">
      {running ? <>
        {runId ? (cancelRequested ? 'Novela will stop at the next cancellation check.' : 'Reviews are running in sequence.')
          : 'Validating the approved preview…'} Configuration is temporarily locked to preserve the approved requests.
      </> : finishedMessage}
    </p>
    {error && <p role="alert" className="review-status-error">{error}</p>}
    <details className="review-secondary">
      <summary>Review diagnostics</summary>
      <ReviewPassStatuses rows={rows} />
    </details>
  </section>;
}

function storedPreferences(key: string): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null') as Preferences | null;
    if (value && Array.isArray(value.enabled) && typeof value.shared === 'string') return { ...defaults, ...value };
  } catch { /* Storage is optional. */ }
  return defaults;
}

function EvidenceChoices({ files, continuity, value, onChange }: {
  files: EvidenceFile[]; continuity: ContinuityChoice[]; value: Evidence; onChange: (evidence: Evidence) => void;
}) {
  return <>
    {!files.length && !continuity.length && <p className="hint">No eligible files or selected continuity excerpts.</p>}
    {files.map(file => <div key={file.path}>
      <label className="context-choice">
        <input type="checkbox" checked={value.context_paths.includes(file.path)} onChange={e => onChange({ ...value,
          context_paths: e.target.checked ? [...value.context_paths, file.path] : value.context_paths.filter(path => path !== file.path),
          profiles: value.profiles?.filter(choice => choice.path !== file.path),
        })} />{file.label}
      </label>
      {value.context_paths.includes(file.path) && <ProfileContextChoices file={file}
        choice={value.profiles?.find(choice => choice.path === file.path)}
        onChange={choice => onChange({ ...value, profiles: [...(value.profiles ?? []).filter(item => item.path !== file.path), choice] })} />}
    </div>)}
    {continuity.map(choice => <label key={`${choice.chapter_id}:${choice.id}`} className="context-choice">
      <input type="checkbox" checked={value.continuity.some(item => item.chapter_id === choice.chapter_id && item.id === choice.id)}
        onChange={e => onChange({ ...value,
          continuity: e.target.checked ? [...value.continuity, choice] : value.continuity.filter(item =>
            item.chapter_id !== choice.chapter_id || item.id !== choice.id),
      })} />Continuity from {choice.chapter_id} ({choice.excerpt})
    </label>)}
  </>;
}

export function EditorialReview({ chapter, chapterId, workspaceId, projectId, projectHash, candidateId, models, catalogVersion,
  completionSettings,
  catalogLoading, catalogError, files, continuity, returnFinding,
  busy, unsaved, retainPrompt, onRefreshModels, onAction, onClose, onSaved, onManualEdit, renderProse, renderCandidateStatus, onCopyCandidate }: {
  chapter: Chapter; chapterId: string; workspaceId: string; projectId: string; projectHash: string; candidateId: string | null;
  models: Model[]; catalogVersion: number; catalogLoading: boolean; catalogError: string;
  completionSettings: CompletionSettings;
  files: EvidenceFile[]; continuity: ContinuityChoice[]; busy: boolean; unsaved: boolean; retainPrompt: boolean;
  onRefreshModels: () => void; onAction: (label: string, action: () => Promise<void>) => void;
  returnFinding: ManualFinding | null;
  onClose: () => void; onSaved: () => Promise<void>; onManualEdit: (finding: ManualFinding) => void;
  renderProse: (text: string) => ReactNode;
  renderCandidateStatus: (result: Result) => ReactNode;
  onCopyCandidate: (text: string) => void;
}) {
  const storageKey = 'novela.review.' + projectId;
  const [prefs, setPrefs] = useState(() => storedPreferences(storageKey));
  const [loadedSource, setSource] = useState<Source | null>(null);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [batchId, setBatchId] = useState(returnFinding?.batchId ?? '');
  const [prepared, setPrepared] = useState<{
    preview: BatchPreview; source: Source; catalogVersion: number; retainPrompt: boolean;
  } | null>(null);
  const [evidence, setEvidence] = useState<Partial<Record<Pass, Evidence>>>({});
  const [evidencePass, setEvidencePass] = useState<Pass | null>(null);
  const { completion_limits_enabled: limitsEnabled, default_completion_tokens: defaultCeiling } = completionSettings;
  const [showKeep, setShowKeep] = useState(returnFinding?.item.priority === 'KEEP');
  const [showDismissed, setShowDismissed] = useState(false);
  const [error, setError] = useState('');
  const [execution, setExecution] = useState<ReviewExecution | null>(null);
  const [activeRun, setActiveRun] = useState('');
  const [reader, setReader] = useState<{ span?: [number, number] } | null>(null);
  const [working, setWorking] = useState(false);
  const [manualModel, setManualModel] = useState<string | null>(null);
  const [revisionInstruction, setRevisionInstruction] = useState('');
  const [revisionEvidence, setRevisionEvidence] = useState<Evidence>(noEvidence);
  const [replacementPreview, setReplacementPreview] = useState<ReplacementPreview | null>(null);
  const [replacement, setReplacement] = useState<{ result: Result; text: string; selected: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const returnFocus = useRef(returnFinding?.item.id);
  const readerDialog = useRef<HTMLDialogElement>(null);
  const markedPassage = useRef<HTMLElement>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const route = '/reviews?chapter_id=' + encodeURIComponent(chapterId);
  const available = models.filter(model => model.offline !== true);
  const sharedModel = prefs.shared.trim();
  const modelFor = (kind: Pass) => prefs.overrides[kind] || sharedModel;
  const limitOverrideFor = (kind: Pass) => prefs.limits[kind] || prefs.sharedLimit;
  const supportsStructured = (model: string) => !!available.find(item => item.id === model)?.review_capabilities?.structured;
  const selectedPass = evidencePass ?? prefs.enabled[0] ?? passes[0][0];
  const source = loadedSource?.chapter_id === chapterId && loadedSource.candidate_id === candidateId &&
    loadedSource.manuscript_sha256 === chapter.manuscript.sha256 && loadedSource.project_sha256 === projectHash ? loadedSource : null;
  const preview = source && prepared?.source === source && prepared.catalogVersion === catalogVersion &&
    prepared.retainPrompt === retainPrompt ? prepared.preview : null;
  const reviewRunning = execution?.finishedAt === null;
  const displayedPreview = reviewRunning ? execution.preview : preview;
  const chapterTitle = String(chapter.manuscript.metadata.title ?? 'Chapter');
  const wordCount = source?.candidate_id ? (source.body.replace(/<!--[\s\S]*?-->/g, '').match(/\S+/gu)?.length ?? 0) : chapter.word_count;
  const sourceDetails = (candidateId ? 'Candidate' : 'Saved manuscript') +
    (source ? ` · ${wordCount.toLocaleString()} ${wordCount === 1 ? 'word' : 'words'}` : '');
  const batch = !reviewRunning ? batches.find(value => value.run_id === batchId) : undefined;
  const streamedRun = execution?.runId && !batches.some(value => value.run_id === execution.runId) ? execution.runId : '';
  const streamedPasses = execution && (reviewRunning || (streamedRun && streamedRun === batchId))
    ? execution.passes : null;
  const findingPasses = streamedPasses ?? batch?.passes ?? [];
  const matchingSource = !!source && source.source_body_sha256 ===
    (streamedPasses ? execution?.sourceBodyHash : batch?.source.source_body_sha256);
  const retrySourceMatches = matchingSource && source?.candidate_id === batch?.source.candidate_id &&
    source?.manuscript_sha256 === batch?.source.manuscript_sha256 && source?.project_sha256 === batch?.source.project_sha256;
  const chosen = batch?.passes.flatMap(pass => pass.findings.filter(item => item.decision === 'selected')) ?? [];
  const samePassage = chosen.length > 0 && chosen.every(item => String(item.span) === String(chosen[0].span));
  const originalModel = batch?.source.creative_model;
  const revisionModel = manualModel ?? (available.some(model => model.id === originalModel) ? originalModel ?? '' : '');
  const locked = String(chapter.manuscript.metadata.status).trim().toLowerCase() === 'locked';

  useEffect(() => {
    reviewHeading.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    let ignore = false;
    const sourceRoute = '/reviews/source?chapter_id=' + encodeURIComponent(chapterId) +
      (candidateId ? '&candidate_id=' + encodeURIComponent(candidateId) : '');
    api<Source>(sourceRoute, undefined, workspaceId).then(value => { if (!ignore) setSource(value); })
      .catch(err => { if (!ignore) setError(errorMessage(err)); });
    api<{ batches: Batch[] }>(route, undefined, workspaceId).then(value => {
      if (!ignore) {
        setBatches(value.batches);
        setBatchId(current => value.batches.some(batch => batch.run_id === current) ? current : (value.batches[0]?.run_id ?? ''));
      }
    }).catch(err => { if (!ignore) setError(errorMessage(err)); });
    return () => { ignore = true; controller.current?.abort(); };
  }, [route, chapter.manuscript.sha256, projectHash, candidateId, chapterId, workspaceId]);

  useEffect(() => {
    const id = returnFocus.current;
    if (!id || !batch || batch.run_id !== returnFinding?.batchId || busy || working) return;
    const finding = document.getElementById(`finding-${id}`);
    if (!finding) return;
    returnFocus.current = undefined;
    finding.focus({ preventScroll: true });
    finding.scrollIntoView({ block: 'start' });
  }, [batch, returnFinding, busy, working]);

  useEffect(() => {
    const modal = readerDialog.current;
    if (!modal || !reader || !source) return;
    if (!modal.open) modal.showModal();
    const mark = markedPassage.current;
    const prose = mark?.parentElement;
    if (mark && prose) {
      prose.scrollTop = mark.getBoundingClientRect().top - prose.getBoundingClientRect().top - prose.clientHeight / 3;
    }
  }, [reader, source]);

  useEffect(() => {
    if (preview) previewHeading.current?.focus();
  }, [preview]);

  useEffect(() => {
    setPrepared(null);
    setReplacementPreview(null);
  }, [limitsEnabled, defaultCeiling]);

  function updatePrefs(value: Preferences) {
    setPrefs(value);
    setPrepared(null);
    try { localStorage.setItem(storageKey, JSON.stringify(value)); } catch { /* Storage is optional. */ }
  }

  function act(label: string, task: () => Promise<void>) {
    setWorking(true); setError('');
    onAction(label, async () => {
      try { await task(); }
      catch (err) { setError(errorMessage(err)); }
      finally { setWorking(false); }
    });
  }

  function selectBatch(result: Batch) {
    setBatches(previous => [result, ...previous.filter(item => item.run_id !== result.run_id)]);
    setBatchId(result.run_id);
    setExecution(current => current && { ...current, passes: result.passes, error: result.error?.message });
  }

  function prepare(retry?: Batch) {
    setPrepared(null);
    act('Preparing reviews…', async () => {
      if (!source) return;
      const kinds = retry?.retryable_passes ?? prefs.enabled;
      const settings = passes.filter(([kind]) => kinds.includes(kind)).map(([kind]) => {
        const previous = retry?.passes.find(row => row.kind === kind);
        if (previous?.settings) {
          const { context_paths, continuity, profiles, model, max_completion_tokens, structured } = previous.settings;
          return { kind, context_paths, continuity, profiles, model, max_completion_tokens, structured };
        }
        const model = previous?.requested_model || modelFor(kind);
        const override = Number(limitOverrideFor(kind));
        return { kind, model, ...(evidence[kind] ?? noEvidence),
          max_completion_tokens: validOverride(override) ? override : undefined,
          structured: supportsStructured(model) && (prefs.structured[kind] ?? prefs.sharedStructured) };
      });
      const result = await api<BatchPreview>('/reviews/preview', {
        chapter_id: chapterId, manuscript_sha256: source.manuscript_sha256, project_sha256: source.project_sha256,
        candidate_id: source.candidate_id, passes: settings, retain_prompt: retainPrompt, retry_batch_id: retry?.run_id,
      }, workspaceId);
      setPrepared({ preview: result, source, catalogVersion, retainPrompt });
    });
  }

  function runReviews() {
    if (!preview || !source || preview.approval_id === execution?.preview.approval_id) return;
    setExecution({
      preview, sourceBodyHash: source.source_body_sha256, runId: '',
      passes: preview.passes.map(pass => ({ kind: pass.kind, requested_model: pass.model, status: 'queued', findings: [] })),
      startedAt: performance.now(), finishedAt: null, cancelRequested: false,
    });
    act('Running editorial reviews…', async () => {
      const abort = new AbortController();
      controller.current = abort;
      let run = '';
      let streamError = '';
      let refreshHistory = false;
      try {
        await streamApproval<Batch, ReviewProgress>('/reviews', preview.approval_id, workspaceId, abort.signal, event => {
          if (event.kind === 'start') {
            run = event.data.run_id;
            setBatchId(run);
            setExecution(current => current && { ...current, runId: run });
            setEvidence(previous => Object.fromEntries(Object.entries(previous).map(([key, value]) =>
              [key, { ...value, profiles: [] }])));
          }
          if (event.kind === 'review_progress') {
            const update = event.data;
            setExecution(current => current && { ...current,
              passes: current.passes.map(pass => pass.kind === update.kind ? { ...pass, ...update } : pass),
            });
          }
          if (event.kind === 'done') {
            selectBatch(event.data);
            refreshHistory = !!event.data.retry_of;
          }
        });
      } catch (err) {
        streamError = errorMessage(err);
        if (run && !abort.signal.aborted) {
          try {
            const saved = await api<{ batches: Batch[] }>(route, undefined, workspaceId);
            const recovered = saved.batches.find(item => item.run_id === run && item.status !== 'running');
            if (recovered) {
              selectBatch(recovered);
              setBatches(saved.batches);
            }
          } catch { /* Keep the most recent streamed results when the saved batch is unavailable. */ }
        }
      } finally {
        controller.current = null;
        const finishedAt = performance.now();
        setExecution(current => current && { ...current, finishedAt, error: current.error ?? (streamError || undefined) });
      }
      if (refreshHistory) {
        const saved = await api<{ batches: Batch[] }>(route, undefined, workspaceId);
        setBatches(saved.batches);
      }
    });
  }

  async function cancelReviews() {
    const runId = execution?.runId;
    if (!runId || !reviewRunning || execution.cancelRequested) return;
    setExecution(current => current && { ...current, cancelRequested: true, error: undefined });
    try {
      await api('/generations/' + runId + '/cancel', {}, workspaceId);
    } catch (err) {
      setExecution(current => current?.runId === runId && current.finishedAt === null
        ? { ...current, cancelRequested: false, error: errorMessage(err) } : current);
    }
  }

  async function cancel() {
    try {
      if (activeRun) await api('/generations/' + activeRun + '/cancel', {}, workspaceId);
      else controller.current?.abort();
    } catch (err) { setError(errorMessage(err)); }
  }

  function decide(item: Finding, decision: Decision) {
    if (!batch) return;
    setReplacementPreview(null);
    act('Saving review decision…', async () => {
      const updated = await put<Batch>('/reviews/' + batch.run_id + '/findings/' + item.id, { decision }, workspaceId);
      setBatches(previous => previous.map(value => value.run_id === updated.run_id ? updated : value));
      if (decision === 'manual') {
        if (!updated.revision_ready || updated.source.source_body_sha256 !== chapter.source_body_sha256) {
          throw new Error('The reviewed prose changed. Reopen the chapter before editing this finding.');
        }
        onManualEdit({ batchId: batch.run_id, item, saved: false });
      }
    });
  }

  function prepareRevision() {
    if (!batch) return;
    setReplacementPreview(null);
    setReplacement(null);
    act('Preparing replacement preview…', async () => {
      setReplacementPreview(await api<ReplacementPreview>('/reviews/revision/preview', {
        batch_id: batch.run_id, finding_ids: chosen.map(item => item.id), model: revisionModel,
        manuscript_sha256: chapter.manuscript.sha256, project_sha256: projectHash,
        instruction: revisionInstruction, ...revisionEvidence, retain_prompt: retainPrompt,
      }, workspaceId));
    });
  }

  function generateReplacement() {
    if (!replacementPreview) return;
    const approval = replacementPreview;
    setReplacementPreview(null);
    act('Generating replacement…', async () => {
      const abort = new AbortController();
      controller.current = abort;
      let text = '';
      try {
        await streamDraft(approval.approval_id, workspaceId, abort.signal, event => {
          if (event.kind === 'start') setActiveRun(event.data.run_id);
          if (event.kind === 'delta') text += event.data.text;
          if (event.kind === 'done') setReplacement({ result: event.data, text, selected: approval.selected });
        });
      } finally { controller.current = null; setActiveRun(''); }
    });
  }

  function applyReplacement(accept: boolean) {
    if (!replacement) return;
    act(accept ? 'Accepting replacement…' : 'Rejecting replacement…', async () => {
      await api('/generations/' + replacement.result.run_id + (accept ? '/accept' : '/reject'), {}, workspaceId);
      setReplacement(null);
      if (accept) await onSaved();
    });
  }

  const groups = new Map<string, Finding[]>();
  const findingsByCategory = findingPasses.map(pass => {
    const visible = pass.findings.filter(item => (showKeep || item.priority !== 'KEEP') &&
      (showDismissed || item.decision !== 'dismissed'));
    for (const item of visible) {
      const key = item.span ? `span:${item.span.join(':')}` : `quote:${item.quote}`;
      groups.set(key, [...groups.get(key) ?? [], item]);
    }
    return { kind: pass.kind, count: visible.length };
  }).filter(category => category.count > 0);
  const hasFindings = findingPasses.some(pass => pass.findings.length > 0);
  const pending = working || busy;
  const validLimits = !limitsEnabled || prefs.enabled.every(kind => !limitOverrideFor(kind) || validOverride(Number(limitOverrideFor(kind))));
  const previewLimit = displayedPreview?.passes[0]?.max_completion_tokens ?? null;
  const missingModel = prefs.enabled.some(kind => !available.some(model => model.id === modelFor(kind)));
  const modelOptions = available.map(model => <option key={model.id} value={model.id}>{model.id}</option>);
  const unavailableOption = (model?: string) => model && !available.some(item => item.id === model)
    ? <option value={model}>{model} (unavailable)</option> : null;
  const selectedEvidencePaths = prefs.enabled.flatMap(kind => {
    const choice = evidence[kind] ?? noEvidence;
    return [...choice.context_paths, ...choice.continuity.map(item => `chapters/${item.chapter_id}/continuity.md`)];
  });
  const evidencePaths = preview ? preview.passes.flatMap(pass => pass.sources) : selectedEvidencePaths;
  const hasBible = evidencePaths.some(path => path.startsWith('bible/'));
  const hasPrevious = evidencePaths.some(path => path.startsWith('chapters/') && path.split('/')[1] !== chapterId);
  const hasOther = evidencePaths.some(path => path === 'memory/shared.md' || path === `chapters/${chapterId}/notes.md`);
  const contextualChapter = !!preview || (!!source && prefs.enabled.length > 0);
  const referenceStatus = (attached: boolean) => attached ? (preview ? 'Included' : 'Selected') : 'Not attached';
  const passage = source && reader?.span ? Array.from(source.body) : null;
  return <section className="chapter-editor editorial-panel" aria-labelledby="review-heading">
    <header className="review-header">
      <div>
        <h2 id="review-heading" ref={reviewHeading} tabIndex={-1}>Review chapter</h2>
        <p className="hint">{sourceDetails}</p>
      </div>
      <div className="actions">
        <button type="button" disabled={!source} onClick={() => setReader({})}>Read reviewed prose</button>
        <button type="button" disabled={pending} onClick={onClose}>Back to reading</button>
        {!reviewRunning && controller.current && <button type="button" onClick={() => void cancel()}>Cancel generation</button>}
      </div>
    </header>
    {error && <p role="alert" className="notice">{error}</p>}
    {unsaved && <p className="hint">Your unsaved edits are still in the editor. Save or discard them before applying a replacement.</p>}
    {reader && source && <dialog ref={readerDialog} className="workspace-dialog review-reader" aria-labelledby="review-reader-title"
      onClose={() => setReader(null)}>
      <header className="review-header">
        <div>
          <h2 id="review-reader-title">{chapterTitle}</h2>
          <p className="hint">{sourceDetails}</p>
        </div>
        <button type="button" autoFocus onClick={() => readerDialog.current?.close()}>Close reading</button>
      </header>
      {passage && reader.span ? <pre className="prose review-reader-prose" tabIndex={0} aria-label="Reviewed passage" role="region">
        {passage.slice(0, reader.span[0]).join('')}
        <mark ref={markedPassage}>{passage.slice(...reader.span).join('')}</mark>
        {passage.slice(reader.span[1]).join('')}
      </pre>
        : <div className="review-reader-prose" tabIndex={0} aria-label="Reviewed prose" role="region">{renderProse(source.body)}</div>}
    </dialog>}
    <fieldset disabled={pending} aria-label="Review configuration"
      aria-describedby={reviewRunning ? 'review-execution-note' : undefined}>
      <div className="review-catalog">
        <label htmlFor="shared-review-model">Review model</label>
        <select id="shared-review-model" value={sharedModel} disabled={catalogLoading}
          onChange={e => updatePrefs({ ...prefs, shared: e.target.value })}>
          <option value="">Choose a model</option>
          {unavailableOption(sharedModel)}
          {modelOptions}
        </select>
        <button type="button" aria-label="Refresh review models" disabled={catalogLoading} onClick={() => {
          setPrepared(null); onRefreshModels();
        }}>{catalogLoading ? 'Refreshing…' : 'Refresh'}</button>
      </div>
      {catalogError && <p className="notice" role="alert">Model catalog unavailable. {catalogError}</p>}
      {!catalogLoading && !catalogError && !available.length && <p className="hint">Refresh to load the review model catalog.</p>}
      {missingModel && prefs.enabled.some(kind => modelFor(kind)) && <p className="hint">Choose an available model for each selected review.</p>}

      <section className="review-pass-picker" aria-labelledby="review-passes-title">
        <div className="review-header">
          <div className="review-pass-heading">
            <h3 id="review-passes-title">Review passes</h3>
            <small role="status">{prefs.enabled.length} of {passes.length} selected</small>
          </div>
          <div className="actions review-selection-actions">
            <button type="button" disabled={prefs.enabled.length === passes.length}
              onClick={() => updatePrefs({ ...prefs, enabled: passes.map(([kind]) => kind) })}>Select all</button>
            <button type="button" disabled={!prefs.enabled.length}
              onClick={() => updatePrefs({ ...prefs, enabled: [] })}>Clear all</button>
          </div>
        </div>
        {passes.map(([kind, title, description]) => <label className="review-pass-choice" key={kind}>
          <input type="checkbox" checked={prefs.enabled.includes(kind)} aria-labelledby={`review-pass-${kind}`}
            aria-describedby={`review-description-${kind}${prefs.overrides[kind] ? ` review-override-${kind}` : ''}`}
            onChange={e => updatePrefs({ ...prefs, enabled: e.target.checked ? [...prefs.enabled, kind] :
              prefs.enabled.filter(value => value !== kind) })} />
          <span>
            <span id={`review-pass-${kind}`}>{title}</span>
            {prefs.overrides[kind] && <small id={`review-override-${kind}`} className="review-model-override">Custom model · {prefs.overrides[kind]}</small>}
            <small id={`review-description-${kind}`}>{description}</small>
          </span>
        </label>)}
      </section>

      <section className="review-context" aria-label="Review context">
        <details className="review-disclosure">
          <summary>Evidence and references</summary>
          <p className="hint">Choose evidence for each pass separately.</p>
          <label htmlFor="review-evidence-pass">Evidence for</label>
          <select id="review-evidence-pass" value={selectedPass} onChange={e => setEvidencePass(e.target.value as Pass)}>
            {passes.map(([kind, title]) => <option key={kind} value={kind}>
              {title} ({evidenceCount(evidence[kind])}){prefs.enabled.includes(kind) ? '' : ' · not selected'}
            </option>)}
          </select>
          <div key={selectedPass} className="review-evidence-choices">
            <EvidenceChoices files={files} continuity={continuity} value={evidence[selectedPass] ?? noEvidence}
              onChange={value => { setEvidence({ ...evidence, [selectedPass]: value }); setPrepared(null); }} />
          </div>
        </details>
        <dl className="review-context-summary">
          <div><dt>Current chapter</dt><dd>{contextualChapter ? 'Included' : 'Not attached'}</dd></div>
          <div><dt>Original plot beats</dt><dd>{referenceStatus(evidencePaths.includes(`chapters/${chapterId}/outline.md`))}</dd></div>
          <div><dt>Story Bible</dt><dd>{referenceStatus(hasBible)}</dd></div>
          <div><dt>Previous chapters</dt><dd>{referenceStatus(hasPrevious)}</dd></div>
          {hasOther && <div><dt>Other references</dt><dd>{referenceStatus(hasOther)}</dd></div>}
        </dl>
        {(prefs.enabled.length > 0 || preview) && !evidencePaths.length &&
          <p className="hint">Reviews will check consistency within this chapter only.</p>}
      </section>

      <details className="review-disclosure review-advanced">
        <summary>Advanced settings</summary>
        <div className="review-shared-settings">
          {limitsEnabled && <label>Shared completion ceiling (tokens) <input type="number" min={128} max={12000}
            value={prefs.sharedLimit} placeholder={String(defaultCeiling)}
            onChange={e => updatePrefs({ ...prefs, sharedLimit: e.target.value })} /></label>}
          <label className="context-choice"><input type="checkbox" checked={prefs.sharedStructured}
            disabled={!passes.some(([kind]) => supportsStructured(modelFor(kind)))}
            onChange={e => updatePrefs({ ...prefs, sharedStructured: e.target.checked })} />
            Use structured output where supported</label>
        </div>
        <div className="review-header">
          {limitsEnabled && <p className="hint">A blank ceiling uses the shared review ceiling or the global default.</p>}
          <button type="button" disabled={!passes.some(([kind]) => prefs.overrides[kind])}
            onClick={() => updatePrefs({ ...prefs, overrides: {} })}>Use shared model for all</button>
        </div>
        {passes.map(([kind, title]) => {
          const canStructure = supportsStructured(modelFor(kind));
          return <fieldset className="review-pass-settings" key={kind}>
            <legend>{title}</legend>
            <div className="review-pass-settings-grid">
              <div>
                <label htmlFor={`review-model-${kind}`}>Model</label>
                <select id={`review-model-${kind}`} value={prefs.overrides[kind] ?? ''}
                  onChange={e => updatePrefs({ ...prefs, overrides: { ...prefs.overrides, [kind]: e.target.value } })}>
                  <option value="">Use shared model</option>
                  {unavailableOption(prefs.overrides[kind])}
                  {modelOptions}
                </select>
              </div>
              {limitsEnabled && <label>Completion ceiling <input type="number" min={128} max={12000}
                value={prefs.limits[kind] ?? ''} placeholder={prefs.sharedLimit || String(defaultCeiling)}
                onChange={e => updatePrefs({ ...prefs, limits: { ...prefs.limits, [kind]: e.target.value } })} /></label>}
              <div>
                <label htmlFor={`review-structured-${kind}`}>Structured output</label>
                <select id={`review-structured-${kind}`} disabled={!canStructure}
                  value={canStructure ? String(prefs.structured[kind] ?? '') : 'unsupported'}
                  onChange={e => updatePrefs({ ...prefs, structured: { ...prefs.structured,
                    [kind]: e.target.value === '' ? undefined : e.target.value === 'true' } })}>
                  <option value="">Use shared setting</option>
                  <option value="true">On</option>
                  <option value="false">Off</option>
                  {!canStructure && <option value="unsupported">Unavailable for this model</option>}
                </select>
              </div>
            </div>
          </fieldset>;
        })}
      </details>
      {!validLimits && <p className="notice">Enter a completion ceiling from 128 to 12,000 tokens for each selected review.</p>}
      <button type="button" className={preview ? undefined : 'primary'}
        disabled={!source || !prefs.enabled.length || missingModel || !validLimits || catalogLoading} onClick={() => prepare()}>
        Preview reviews
      </button>
    </fieldset>
    {displayedPreview && <section className="review-batch-preview" aria-labelledby="review-preview-heading">
      <h3 id="review-preview-heading" ref={previewHeading} tabIndex={-1}>Review preview</h3>
      {previewLimit === null && <p>{completionBudgetLabel(null)}</p>}
      <p><strong>{previewCostLabel(previewLimit, displayedPreview.estimated_cost_usd, displayedPreview.max_cost_usd)}</strong> · {displayedPreview.passes.length}{' '}
        {displayedPreview.passes.length === 1 ? 'request' : 'requests'}</p>
      {!!displayedPreview.unpriced_passes.length && <p className="hint">Unpriced passes · {displayedPreview.unpriced_passes.map(labelFor).join(', ')}</p>}
      {displayedPreview.passes.map(pass => <section key={pass.kind} className="review-request">
        <h4>{labelFor(pass.kind)}</h4>
        <p>{pass.model} · {previewCostLabel(pass.max_completion_tokens, pass.estimated_cost_usd, pass.max_cost_usd)}</p>
        <p className="hint">{pass.estimated_input_tokens.toLocaleString()} estimated input tokens ·
          {pass.max_completion_tokens !== null && <> {' '}{completionBudgetLabel(pass.max_completion_tokens)} ·</>}
          {' '}{pass.estimated_total_tokens.toLocaleString()} with margin
          {pass.context_capacity ? ' / ' + pass.context_capacity.toLocaleString() + ' capacity' : ' · capacity unknown'}</p>
        {pass.budget_status === 'exceeded' && <p className="notice">This request exceeds model capacity. Adjust evidence, completion ceiling, or model.</p>}
        {pass.budget_status === 'unknown' && <p className="notice">This model is unavailable or lacks a known context capacity. Refresh the catalog or choose an available model.</p>}
        <p className="hint">Current chapter included · {pass.sources.length ? 'Attached references' : 'No references attached'}</p>
        {pass.sources.length > 0 && <ul className="sources">{pass.sources.map((path, index) =>
          <li key={`${path}:${index}`}>{path}</li>)}</ul>}
        <details>
          <summary>Exact outgoing payload<span className="visually-hidden"> for {labelFor(pass.kind)}</span></summary>
          <p className="hint">{pass.provider_url}</p>
          <pre className="payload" tabIndex={0} aria-label={`Outgoing payload for ${labelFor(pass.kind)}`}>{JSON.stringify(pass.request_preview, null, 2)}</pre>
        </details>
      </section>)}
      <button type="button" className="primary" disabled={pending || catalogLoading ||
        displayedPreview.approval_id === execution?.preview.approval_id || displayedPreview.passes.some(pass => pass.budget_status !== 'within')}
        onClick={runReviews}>Run selected reviews</button>
    </section>}
    {execution && <ReviewExecutionStatus execution={execution} onCancel={() => void cancelReviews()} />}

    {(batch || streamedPasses || (!reviewRunning && batches.length > 0)) && <section className="review-findings" aria-labelledby="review-findings-heading">
      <h3 id="review-findings-heading">Findings</h3>
      {findingsByCategory.length > 0 && <dl className="findings-summary" aria-label="Visible findings by review category">
        {findingsByCategory.map(({ kind, count }) => <div key={kind}>
          <dt>{labelFor(kind)}</dt><dd>{count}</dd>
        </div>)}
      </dl>}
      {hasFindings && <div className="actions findings-filters">
        <label><input type="checkbox" checked={showKeep} onChange={e => setShowKeep(e.target.checked)} /> Show KEEP</label>
        <label><input type="checkbox" checked={showDismissed} onChange={e => setShowDismissed(e.target.checked)} /> Show dismissed</label>
      </div>}
      {batch?.stale && <p className="hint">These findings refer to an earlier version of the reviewed prose.</p>}
      {batch && !batch.stale && !batch.revision_ready && <p className="hint">Accept the reviewed candidate before editing or applying a manuscript revision from these findings.</p>}
      {locked && hasFindings && <p className="hint">Unlock the chapter to edit the manuscript or apply a revision.</p>}
      {reviewRunning && hasFindings && <p className="hint">Author actions are available when the batch finishes.</p>}
      {!groups.size && <p className="hint">{hasFindings ? 'No findings match these filters.'
        : reviewRunning ? 'No findings reported yet.' : 'This batch reported no findings.'}</p>}
      {[...groups.entries()].map(([key, group]) => <div className="finding-group" key={key}>
        {group.map(item => <EditorialFinding key={item.id} item={item} batch={batch} matchingSource={matchingSource}
          pending={pending} reviewRunning={reviewRunning} locked={locked}
          canAddress={!!returnFinding?.saved && returnFinding.batchId === batch?.run_id && returnFinding.item.id === item.id}
          onJump={span => setReader({ span })} onDecide={decide} />)}
      </div>)}
      {chosen.length > 0 && <fieldset className="review-revision" disabled={pending || locked || unsaved || !batch?.revision_ready}>
        <legend>Revise selected passage</legend>
        {!samePassage && <p className="hint">Choose findings on the same passage for one replacement.</p>}
        <label>Revision model <select value={revisionModel} onChange={e => { setManualModel(e.target.value); setReplacementPreview(null); }}>
          <option value="">Choose model</option>
          {available.map(model => <option key={model.id}>{model.id}</option>)}
        </select></label>
        <label>Revision instruction <textarea maxLength={2000} value={revisionInstruction}
          onChange={e => { setRevisionInstruction(e.target.value); setReplacementPreview(null); }} /></label>
        <details className="optional">
          <summary>Evidence ({evidenceCount(revisionEvidence)})</summary>
          <EvidenceChoices files={files} continuity={continuity} value={revisionEvidence}
            onChange={value => { setRevisionEvidence(value); setReplacementPreview(null); }} />
        </details>
        <button disabled={!samePassage || !revisionModel} onClick={prepareRevision}>Preview replacement request</button>
        {replacementPreview && <details open className="optional">
          <summary>Replacement request</summary>
          <p>{replacementPreview.budget.estimated_input_tokens} estimated input tokens ·
            {' '}{completionBudgetLabel(replacementPreview.budget.reserved_completion_tokens)}</p>
          <p className="hint">{previewCostLabel(replacementPreview.budget.reserved_completion_tokens,
            replacementPreview.budget.estimated_cost_usd, replacementPreview.budget.max_cost_usd)}</p>
          {replacementPreview.sources.length > 0 && (
            <ul className="sources">{replacementPreview.sources.map((path, index) => (
              <li key={path + ':' + index}>{path}</li>
            ))}</ul>
          )}
          <pre>{JSON.stringify(replacementPreview.request_preview, null, 2)}</pre>
          <button disabled={replacementPreview.budget.status === 'exceeded'} onClick={generateReplacement}>Approve replacement request</button>
        </details>}
        {replacement && <>
          <div className="reading-columns">
            <section><h4>Before</h4>{renderProse(replacement.selected)}</section>
            <section><h4>Proposed replacement</h4>{renderProse(replacement.text)}</section>
          </div>
          {renderCandidateStatus(replacement.result)}
          <div className="actions">
            <button disabled={!replacement.text} onClick={() => onCopyCandidate(replacement.text)}>Copy all</button>
            <button disabled={replacement.result.status !== 'completed' || !replacement.text.trim()}
              onClick={() => applyReplacement(true)}>Accept replacement</button>
            <button onClick={() => applyReplacement(false)}>Reject replacement</button>
          </div>
        </>}
      </fieldset>}
      {batch && batch.run_id !== execution?.runId && <details key={batch.run_id} className="review-secondary">
        <summary>Review diagnostics</summary>
        {batch.error && <p className="review-status-error">{batch.error.message}</p>}
        <ReviewPassStatuses rows={batch.passes} />
      </details>}
      {!!batch?.retryable_passes.length && <button type="button" className="review-retry"
        disabled={pending || !retrySourceMatches || batch.stale} onClick={() => prepare(batch)}>Preview retry for failed passes</button>}
      {!reviewRunning && batches.length > 0 && <details className="review-secondary">
        <summary>Review history</summary>
        <label>Review batch <select value={batchId} disabled={pending} onChange={e => {
          setBatchId(e.target.value); setReplacementPreview(null); setReplacement(null); setManualModel(null);
        }}>
          {streamedRun && <option value={streamedRun}>Current batch · streamed results</option>}
          {batches.map(value => <option key={value.run_id} value={value.run_id}>
            {new Date(value.started_at).toLocaleString()} · {value.status} · {value.source.candidate_id ? 'candidate' : 'saved manuscript'}
          </option>)}
        </select></label>
      </details>}
    </section>}
  </section>;
}
