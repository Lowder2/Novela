import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, put, streamApproval, streamDraft, type Chapter, type Model, type Result } from './api';
import type { ContinuityChoice } from './Continuity';
import type { ProfileChoice, ProfileContext } from './api';
import { ProfileContextChoices } from './CharacterProfile';
import { completionBudgetLabel, previewCostLabel } from './CompletionBudget';
import type { CompletionSettings } from './api';

const passes = [
  ['dialogue', 'Dialogue & personality', 'Check character voice, dialogue, and behavioral consistency.'],
  ['continuity', 'Lore & continuity', 'Check established facts and internal contradictions.'],
  ['sequencing', 'Action & sequencing', 'Check movement, logical progression, and event sequencing.'],
  ['prose', 'Prose authenticity', 'Check repetitive patterns, unnatural phrasing, and excessive exposition.'],
  ['appearance', 'Appearance & continuity', 'Check physical descriptions, clothing, and visual consistency.'],
] as const;
type Pass = typeof passes[number][0];
type Decision = 'open' | 'dismissed' | 'manual' | 'selected' | 'addressed';
type Preferences = {
  shared: string; enabled: Pass[]; overrides: Partial<Record<Pass, string>>;
  sharedLimit: string; limits: Partial<Record<Pass, string>>;
};
type Evidence = { context_paths: string[]; continuity: ContinuityChoice[]; profiles?: ProfileChoice[] };
type ReferencePreferences = { shared: Evidence; overrides: Partial<Record<Pass, Evidence>> };
type Finding = {
  id: string; pass: Pass; quote: string; priority: string; reason: string; evidence: string; suggestion: string;
  location: string; span: [number, number] | null; decision: Decision; evidence_verified: boolean;
};
export type ManualFinding = { batchId: string; item: Finding; span: [number, number] | null; saved: boolean };
type ReviewPass = {
  kind: Pass; status: 'queued' | 'running' | 'completed' | 'completed_with_unparsed_feedback' | 'failed' | 'incomplete' | 'cancelled';
  findings: Finding[]; limited?: boolean;
  original_feedback?: string; feedback_truncated?: boolean;
  requested_model: string; resolved_model?: string | null; estimated_cost_usd?: number | null;
  usage?: Record<string, number | null> | null; error?: { message: string };
  settings?: Evidence & { kind: Pass; model: string; max_completion_tokens: number | null };
};
type Source = { chapter_id: string; body: string; candidate_id: string | null; creative_model: string | null;
  manuscript_sha256: string; project_sha256: string; source_body_sha256: string };
type Batch = {
  run_id: string; status: string; passes: ReviewPass[]; source: Omit<Source, 'body'>;
  started_at: string; retryable_passes: Pass[]; stale: boolean; revision_ready: boolean; retry_of: string | null; error?: { message: string };
};
type BatchPreview = {
  approval_id: string; estimated_cost_usd: number | null; max_cost_usd: number | null; unpriced_passes: Pass[];
  passes: { kind: Pass; model: string; provider_url: string; sources: string[]; source_tokens?: { source: string; estimated_tokens: number }[];
    request_preview: { messages: { role: string; content: string }[] }; estimated_input_tokens: number;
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
  shared: '', enabled: ['dialogue', 'continuity', 'sequencing'], overrides: {},
  sharedLimit: '', limits: {},
};
const noEvidence: Evidence = { context_paths: [], continuity: [] };
const defaultReferences: ReferencePreferences = { shared: noEvidence, overrides: {} };
const validOverride = (value: number) => Number.isInteger(value) && value >= 128 && value <= 12000;
const money = (value?: number | null) => value == null ? 'Unpriced' : '$' + value.toFixed(6);
const labelFor = (kind: string) => passes.find(([value]) => value === kind)?.[1] ?? kind;
const evidenceCount = (value: Evidence = noEvidence) => value.context_paths.length + value.continuity.length;
const sameExcerpt = (a: ContinuityChoice, b: ContinuityChoice) => a.chapter_id === b.chapter_id && a.id === b.id;
const passStatus: Record<ReviewPass['status'], string> = {
  queued: 'Waiting', running: 'Reviewing', completed: 'Completed',
  completed_with_unparsed_feedback: 'Completed with unparsed feedback',
  failed: 'Failed provider request', incomplete: 'Incomplete provider response', cancelled: 'Cancelled',
};
const providerCompleted = (pass: ReviewPass) => pass.status === 'completed' || pass.status === 'completed_with_unparsed_feedback';

function ReviewPassStatuses({ rows, diagnostics = false }: { rows: ReviewPass[]; diagnostics?: boolean }) {
  return <ul className="review-status-list">
    {rows.map(pass => {
      const status = passStatus[pass.status];
      return <li key={pass.kind}>
        <div className="review-status-row">
          <strong>{labelFor(pass.kind)}</strong>
          <span role="status" aria-label={labelFor(pass.kind)}>
            {status}{pass.status === 'completed' && !pass.findings.length && ' · No findings'}
          </span>
        </div>
        {diagnostics && <div className="hint">Model {pass.resolved_model || pass.requested_model}{pass.limited && ' · Limited to five findings'}</div>}
        {pass.status === 'completed_with_unparsed_feedback' && !pass.feedback_truncated && !pass.original_feedback?.trim() &&
          <p className="hint">The reviewer returned no visible feedback.</p>}
        {pass.error && <p className="review-status-error">{pass.error.message}</p>}
        {diagnostics && <div className="hint">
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

function OriginalFeedback({ rows }: { rows: ReviewPass[] }) {
  return rows.filter(pass => pass.feedback_truncated || pass.original_feedback?.trim()).map(pass =>
    <details key={pass.kind} className="review-secondary" open={pass.status !== 'completed'}>
      <summary>View original feedback · {labelFor(pass.kind)}</summary>
      {pass.status !== 'completed' && <p className="hint">{passStatus[pass.status]}</p>}
      {pass.feedback_truncated && <p className="hint">Only the first 100,000 characters were saved.</p>}
      {pass.original_feedback?.trim() && <pre>{pass.original_feedback}</pre>}
    </details>
  );
}

function FindingPriority({ priority }: { priority: string }) {
  return <span className="finding-badge" data-priority={priority}>
    <span className="visually-hidden">Priority </span>{priority}
  </span>;
}

function FeedbackText({ text }: { text: string }) {
  if (text.length <= 450) return <p>{text}</p>;
  const split = text.lastIndexOf(' ', 360);
  const short = text.slice(0, split > 0 ? split : 360);
  return <details className="finding-long-feedback">
    <summary><span>{short}… </span>Read full feedback</summary>
    <p>{text}</p>
  </details>;
}

function FindingGuidance({ item }: { item: Finding }) {
  return <>
    <section className="finding-comment">
      <h4>Editorial comment</h4>
      <FeedbackText text={item.reason} />
    </section>
    <section className="finding-suggestion">
      <h4>Suggested fix</h4>
      {item.suggestion ? <FeedbackText text={item.suggestion} /> : <p className="finding-help">No recommendation provided.</p>}
    </section>
  </>;
}

function EditorialFinding({ item, batch, span, pending, locked, unsaved, editing, canEditCurrent, renderedPassage, canAddress, onJump, onDecide }: {
  item: Finding; batch?: Batch; span: [number, number] | null; pending: boolean; locked: boolean; unsaved: boolean;
  editing: boolean; canEditCurrent: boolean; renderedPassage: boolean; canAddress: boolean; onJump: () => void; onDecide: (item: Finding, decision: Decision) => void;
}) {
  const canEdit = (!!batch?.revision_ready || canEditCurrent) && !locked && !unsaved;
  const selected = item.decision === 'selected';
  const addressed = item.decision === 'addressed';
  const closed = item.decision === 'dismissed' || addressed;
  const passageIssue = item.location === 'ambiguous' ? 'This quotation appears more than once in the reviewed prose.'
    : item.location !== 'exact' ? 'This quotation could not be matched exactly in the reviewed prose.'
    : batch?.stale ? 'The reviewed prose has changed.' : 'This passage belongs to a different source version.';

  return <article className="editorial-finding">
    <header className="finding-header">
      <h3>{labelFor(item.pass)}</h3>
      <div className="finding-heading">
        {closed && <span className="finding-badge" data-decision={item.decision}>{addressed ? 'Addressed' : 'Dismissed'}</span>}
        <FindingPriority priority={item.priority} />
      </div>
    </header>
    <FindingGuidance item={item} />
    <details className="finding-evidence" open={span && renderedPassage ? undefined : true}>
      <summary>{span ? 'Verified passage' : 'Reported passage'}</summary>
      <blockquote className="prose">{item.quote}</blockquote>
      {span && !renderedPassage && <p className="finding-help">The exact quotation includes Markdown that cannot be highlighted in the reader.</p>}
      {!span && <p className="finding-help">{passageIssue} Precise targeting is unavailable.
        {canEdit && ' You can edit the chapter manually.'}</p>}
    </details>
    <details className="finding-evidence">
      <summary>Supporting evidence
        {item.evidence && <span className="finding-badge" data-verification={item.evidence_verified ? 'verified' : 'unverified'}>
          {item.evidence_verified ? 'Verified quotation' : 'Unverified quotation'}
        </span>}
      </summary>
      {item.evidence ? <blockquote>{item.evidence}</blockquote> : <p className="finding-help">No supporting quotation provided.</p>}
    </details>

    {!editing && <footer className="actions finding-actions" role="group" aria-label="Author actions">
      {span && <button type="button" onClick={onJump}>Return to passage</button>}
      {!addressed && <>
        <button type="button" className="primary" disabled={pending || !canEdit}
          onClick={() => onDecide(item, 'manual')}>
          {span ? 'Edit passage' : batch?.stale ? 'Edit current manuscript' : 'Edit chapter manually'}
        </button>
        <button type="button" disabled={pending || !span || !batch || locked || unsaved} aria-pressed={selected}
          onClick={() => onDecide(item, selected ? 'open' : 'selected')}>
          {selected ? 'Remove from revision' : 'Select for revision'}
        </button>
      </>}
      <button type="button" disabled={pending || !batch} onClick={() => onDecide(item, closed ? 'open' : 'dismissed')}>
        {closed ? 'Reopen finding' : 'Dismiss'}
      </button>
      {canAddress && item.decision === 'manual' && <button type="button" disabled={pending}
        onClick={() => onDecide(item, 'addressed')}>Mark as addressed</button>}
    </footer>}
  </article>;
}

function reviewScope(count: number) {
  if (count === 0) return 'This chapter only';
  return 'Chapter + ' + count + (count === 1 ? ' reference' : ' references');
}

function PreviewDetails({ preview, expanded }: { preview: BatchPreview; expanded?: boolean }) {
  return <details className="review-secondary" open={expanded}>
    <summary>Requests, references and estimates</summary>
    {preview.passes.map(pass => <section key={pass.kind} className="review-request">
      <h4>{labelFor(pass.kind)}</h4>
      <p>{pass.model} · {previewCostLabel(pass.max_completion_tokens, pass.estimated_cost_usd, pass.max_cost_usd)}</p>
      <p className="hint">{pass.estimated_input_tokens.toLocaleString()} estimated input tokens ·
        {' '}{completionBudgetLabel(pass.max_completion_tokens)} ·{' '}
        {pass.estimated_total_tokens.toLocaleString()} with margin
        {pass.context_capacity ? ' / ' + pass.context_capacity.toLocaleString() + ' capacity' : ' · capacity unknown'}</p>
      <p className="hint">{reviewScope(pass.sources.length)}</p>
      {pass.sources.length > 0 && <ul className="sources">{pass.sources.map((path, index) =>
        <li key={path + ':' + index}>{path}
          {pass.source_tokens?.[index] && <small className="hint"> · about {pass.source_tokens[index].estimated_tokens.toLocaleString()} tokens</small>}
        </li>)}</ul>}
      <details>
        <summary>Exact outgoing payload<span className="visually-hidden"> for {labelFor(pass.kind)}</span></summary>
        <p className="hint">{pass.provider_url}</p>
        <pre className="payload" tabIndex={0} aria-label={'Outgoing payload for ' + labelFor(pass.kind)}>{JSON.stringify(pass.request_preview, null, 2)}</pre>
      </details>
    </section>)}
  </details>;
}

function ReviewExecutionStatus({ execution, onCancel }: { execution: ReviewExecution; onCancel: () => void }) {
  const { passes: rows, runId, startedAt, cancelRequested, error } = execution;
  const [now, setNow] = useState(() => performance.now());
  const statusHeading = useRef<HTMLHeadingElement>(null);
  const completed = rows.filter(providerCompleted).length;
  const elapsed = Math.floor(Math.max(0, now - startedAt) / 1000);
  const clock = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0');
  useEffect(() => {
    statusHeading.current?.focus();
  }, [startedAt]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(performance.now()), 1000);
    return () => window.clearInterval(timer);
  }, [startedAt]);

  return <section className="review-execution" aria-labelledby="review-execution-heading">
    <div className="review-header">
      <h3 id="review-execution-heading" ref={statusHeading} tabIndex={-1}>Batch execution</h3>
      {runId && <button type="button" disabled={cancelRequested} onClick={onCancel}>
        {cancelRequested ? 'Cancellation requested' : 'Cancel reviews'}
      </button>}
    </div>
    <div className="review-status-row">
      <strong role="status">{completed} of {rows.length} reviews completed</strong>
      <span>Elapsed {clock}</span>
    </div>
    <progress aria-label="Completed reviews" value={completed} max={rows.length} />
    <p className="hint" id="review-execution-note" role="status">
      {runId ? (cancelRequested ? 'Novela will stop at the next cancellation check.' : 'Checks run in sequence.')
        : 'Validating the approved preview…'}
    </p>
    {error && <p role="alert" className="review-status-error">{error}</p>}
    <ReviewPassStatuses rows={rows} />
    <OriginalFeedback rows={rows} />
    <PreviewDetails preview={execution.preview} />
  </section>;
}

function storedPreferences(key: string): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null') as Preferences | null;
    if (value && Array.isArray(value.enabled) && typeof value.shared === 'string') {
      return { enabled: value.enabled, shared: value.shared, overrides: value.overrides ?? {},
        sharedLimit: value.sharedLimit ?? '', limits: value.limits ?? {} };
    }
  } catch { /* Storage is optional. */ }
  return defaults;
}

function storedReferencePreferences(key: string): ReferencePreferences | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? 'null') as ReferencePreferences | null;
    if (Array.isArray(value?.shared?.context_paths) && Array.isArray(value.shared.continuity) && value.overrides) {
      return value;
    }
  } catch { /* Storage is optional. */ }
  return null;
}

function migratedReferences(batches: Batch[]): ReferencePreferences | null {
  // Older versions saved reference choices with approved passes, including empty choices.
  const original = batches.find(batch => !batch.retry_of && batch.passes.some(pass => pass.settings));
  if (!original) return null;
  const overrides: ReferencePreferences['overrides'] = {};
  for (const { kind, settings } of original.passes) {
    if (settings) {
      const { context_paths = [], continuity = [], profiles } = settings;
      overrides[kind] = { context_paths, continuity, profiles };
    }
  }
  return { shared: noEvidence, overrides };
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
      <input type="checkbox" checked={value.continuity.some(item => sameExcerpt(item, choice))}
        onChange={e => onChange({ ...value,
          continuity: e.target.checked ? [...value.continuity, choice] : value.continuity.filter(item => !sameExcerpt(item, choice)),
      })} />Continuity from {choice.chapter_id} ({(value.continuity.find(item => sameExcerpt(item, choice)) ?? choice).excerpt})
    </label>)}
  </>;
}

function ReviewReferenceChoices({ chapterId, files, continuity, value, onChange }: {
  chapterId: string; files: EvidenceFile[]; continuity: ContinuityChoice[];
  value: Evidence; onChange: (evidence: Evidence) => void;
}) {
  const missing = value.context_paths.filter(path => !files.some(file => file.path === path));
  const excerpts = [...continuity, ...value.continuity.filter(choice => !continuity.some(item => sameExcerpt(item, choice)))];
  const groups = [
    { title: 'Story Bible', files: files.filter(file => file.path.startsWith('bible/')), excerpts: [] },
    { title: 'Earlier chapters', files: files.filter(file => file.path.startsWith('chapters/') &&
      file.path.split('/')[1] !== chapterId), excerpts },
    { title: 'Other references', files: files.filter(file => !file.path.startsWith('bible/') &&
      (!file.path.startsWith('chapters/') || file.path.split('/')[1] === chapterId)), excerpts: [] },
  ];
  return <div className="review-evidence-choices">
    {missing.length > 0 && <details open>
      <summary>Unavailable selections</summary>
      <p className="hint">Clear these references to preview with the remaining selections.</p>
      <EvidenceChoices files={missing.map(path => ({ path, label: path }))} continuity={[]} value={value} onChange={onChange} />
    </details>}
    {groups.map(group => <details key={group.title}>
      <summary>{group.title}</summary>
      <EvidenceChoices files={group.files} continuity={group.excerpts} value={value} onChange={onChange} />
    </details>)}
  </div>;
}

export function EditorialReview({ chapter, chapterId, workspaceId, projectId, projectHash, candidateId, models, catalogVersion,
  completionSettings,
  catalogLoading, catalogError, files, returnFinding,
  busy, unsaved, retainPrompt, draftReferences, editor, onRefreshModels, onAction, onSaved, onManualEdit, onExit, renderProse, renderCandidateStatus, onCopyCandidate }: {
  chapter: Chapter; chapterId: string; workspaceId: string; projectId: string; projectHash: string; candidateId: string | null;
  models: Model[]; catalogVersion: number; catalogLoading: boolean; catalogError: string;
  completionSettings: CompletionSettings;
  files: EvidenceFile[]; busy: boolean; unsaved: boolean; retainPrompt: boolean;
  onRefreshModels: () => void; onAction: (label: string, action: () => Promise<void>) => void;
  returnFinding: ManualFinding | null;
  draftReferences: Evidence; editor: ReactNode;
  onSaved: () => Promise<void>; onManualEdit: (finding: ManualFinding) => void; onExit: () => void;
  renderProse: (text: string, span?: [number, number]) => ReactNode;
  renderCandidateStatus: (result: Result) => ReactNode;
  onCopyCandidate: (text: string) => void;
}) {
  const storageKey = 'novela.review.' + projectId;
  const referenceKey = storageKey + '.references.' + JSON.stringify([workspaceId, chapterId]);
  const [prefs, setPrefs] = useState(() => storedPreferences(storageKey));
  const [savedReferences, setReferences] = useState(() => storedReferencePreferences(referenceKey));
  const references = savedReferences ?? defaultReferences;
  const { continuity } = draftReferences;
  const [loadedSource, setSource] = useState<Source | null>(null);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [batchId, setBatchId] = useState('');
  const [stage, setStage] = useState<'loading' | 'setup' | 'notes'>('loading');
  const [activeId, setActiveId] = useState('');
  const [checkFilter, setCheckFilter] = useState('');
  const [priorityFilter, setPriorityFilter] = useState('');
  const [collapsed, setCollapsed] = useState(false);
  const [renderedPassage, setRenderedPassage] = useState(true);
  const [prepared, setPrepared] = useState<{
    preview: BatchPreview; source: Source; catalogVersion: number; retainPrompt: boolean;
  } | null>(null);
  const { completion_limits_enabled: limitsEnabled, default_completion_tokens: defaultCeiling } = completionSettings;
  const [showKeep, setShowKeep] = useState(false);
  const [showDismissed, setShowDismissed] = useState(false);
  const [error, setError] = useState('');
  const [execution, setExecution] = useState<ReviewExecution | null>(null);
  const [activeRun, setActiveRun] = useState('');
  const [working, setWorking] = useState(false);
  const [manualModel, setManualModel] = useState<string | null>(null);
  const [revisionInstruction, setRevisionInstruction] = useState('');
  const [revisionEvidence, setRevisionEvidence] = useState<Evidence>(noEvidence);
  const [replacementPreview, setReplacementPreview] = useState<ReplacementPreview | null>(null);
  const [replacement, setReplacement] = useState<{ result: Result; text: string; selected: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const readingPane = useRef<HTMLDivElement>(null);
  const readingPositionBeforeEdit = useRef<number | null>(null);
  const sidebar = useRef<HTMLElement>(null);
  const submitted = useRef('');
  const initialized = useRef(false);
  const previewHeading = useRef<HTMLButtonElement>(null);
  const route = '/reviews?chapter_id=' + encodeURIComponent(chapterId);
  const available = models.filter(model => model.offline !== true);
  const sharedModel = prefs.shared.trim();
  const modelFor = (kind: Pass) => prefs.overrides[kind] || sharedModel;
  const limitOverrideFor = (kind: Pass) => prefs.limits[kind] || prefs.sharedLimit;
  const evidenceFor = (kind: Pass) => references.overrides[kind] ?? references.shared;
  const source = loadedSource?.chapter_id === chapterId && loadedSource.candidate_id === candidateId &&
    loadedSource.manuscript_sha256 === chapter.manuscript.sha256 && loadedSource.project_sha256 === projectHash ? loadedSource : null;
  const preview = source && prepared?.source === source && prepared.catalogVersion === catalogVersion &&
    prepared.retainPrompt === retainPrompt ? prepared.preview : null;
  const reviewRunning = execution?.finishedAt === null;
  const chapterTitle = String(chapter.manuscript.metadata.title ?? 'Chapter');
  const wordCount = source?.candidate_id ? (source.body.replace(/<!--[\s\S]*?-->/g, '').match(/\S+/gu)?.length ?? 0) : chapter.word_count;
  const sourceDetails = (candidateId ? 'Candidate' : 'Saved manuscript') +
    (source || !candidateId ? ` · ${wordCount.toLocaleString()} ${wordCount === 1 ? 'word' : 'words'}` : '');
  const batch = batches.find(value => value.run_id === batchId);
  const runningBatch = batches.find(value => value.status === 'running');
  const observing = !reviewRunning && batch?.status === 'running';
  const externalRunId = !reviewRunning ? runningBatch?.run_id : undefined;
  const [cancelledRun, setCancelledRun] = useState('');
  const notes = stage === 'notes' && !preview && !reviewRunning;
  const streamedRun = execution?.runId && !batches.some(value => value.run_id === execution.runId) ? execution.runId : '';
  const streamedPasses = execution && (reviewRunning || (streamedRun && streamedRun === batchId))
    ? execution.passes : null;
  const findingPasses = streamedPasses ?? batch?.passes ?? [];
  const matchingSource = !!source && (streamedPasses ? source.source_body_sha256 === execution?.sourceBodyHash :
    source.source_body_sha256 === batch?.source.source_body_sha256 &&
    (source.candidate_id === batch.source.candidate_id || (!source.candidate_id && batch.revision_ready)));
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

  const noteKey = storageKey + '.note.' + chapterId + '.' + (candidateId ?? 'manuscript');
  const findings = findingPasses.flatMap(pass => pass.findings);
  const priorities = [...new Set(findings.map(item => item.priority))];
  const visible = findings.filter(item =>
    (!checkFilter || item.pass === checkFilter) && (!priorityFilter || item.priority === priorityFilter) &&
    (showKeep || priorityFilter === 'KEEP' || item.priority !== 'KEEP') &&
    (showDismissed || (item.decision !== 'dismissed' && item.decision !== 'addressed')));
  const index = Math.max(0, visible.findIndex(item => item.id === activeId));
  const active = visible[index];
  const span = notes && matchingSource && !batch?.stale && active?.location === 'exact' && active.span && source &&
    Array.from(source.body).slice(...active.span).join('') === active.quote ? active.span : null;

  const canEditCurrent = !!source && !source.candidate_id && !!batch && !batch.source.candidate_id && !span;

  function revealPassage(focus = false) {
    const pane = readingPane.current;
    if (!pane) return;
    const mark = pane.querySelector('[data-review-passage]');
    const target = mark ?? pane.querySelector('[data-review-anchor]');
    if (target) pane.scrollTop += target.getBoundingClientRect().top - pane.getBoundingClientRect().top - pane.clientHeight / 3;
    setRenderedPassage(!!mark);
    if (focus) pane.focus({ preventScroll: true });
  }

  useLayoutEffect(() => {
    if (editor) return;
    if (span) revealPassage();
    else if (readingPane.current && readingPositionBeforeEdit.current !== null) {
      readingPane.current.scrollTop = readingPositionBeforeEdit.current;
    }
    readingPositionBeforeEdit.current = null;
  }, [active?.id, span, editor, collapsed]);

  useEffect(() => {
    if (!active || !notes || !batch || !matchingSource) return;
    try { localStorage.setItem(noteKey, JSON.stringify({ batch: batch.run_id, note: active.id, hash: source?.source_body_sha256 })); }
    catch { /* Storage is optional. */ }
  }, [active?.id, notes, batch?.run_id, matchingSource, noteKey, source?.source_body_sha256]);

  useEffect(() => {
    let ignore = false;
    const sourceRoute = '/reviews/source?chapter_id=' + encodeURIComponent(chapterId) +
      (candidateId ? '&candidate_id=' + encodeURIComponent(candidateId) : '');
    void Promise.allSettled([
      api<Source>(sourceRoute, undefined, workspaceId),
      api<{ batches: Batch[] }>(route, undefined, workspaceId),
    ]).then(([snapshot, history]) => {
      if (ignore) return;
      if (snapshot.status === 'fulfilled') {
        setSource(snapshot.value);
        if (snapshot.value.manuscript_sha256 !== chapter.manuscript.sha256 || snapshot.value.project_sha256 !== projectHash) {
          setError('The saved chapter or project changed. Reopen the chapter to review the current version.');
        }
      } else setError(errorMessage(snapshot.reason));
      if (history.status === 'fulfilled') setBatches(history.value.batches);
      else setError(errorMessage(history.reason));
      if (initialized.current) return;
      initialized.current = true;
      if (!savedReferences && history.status === 'fulfilled') {
        const migrated = migratedReferences(history.value.batches);
        if (migrated) updateReferences(migrated);
      }
      const current = snapshot.status === 'fulfilled' ? snapshot.value : null;
      const matching = current && history.status === 'fulfilled' ? history.value.batches.filter(value =>
        !value.stale && value.source.candidate_id === current.candidate_id &&
        value.source.source_body_sha256 === current.source_body_sha256) : [];
      const recent = matching[0];
      let remembered: { batch: string; note: string; hash: string } | null = null;
      try { remembered = JSON.parse(localStorage.getItem(noteKey) ?? 'null'); } catch { /* Storage is optional. */ }
      const openNotes = (value: Batch) => value.passes.flatMap(row => row.findings).filter(item =>
        item.decision !== 'dismissed' && item.decision !== 'addressed');
      const previous = remembered?.hash === current?.source_body_sha256 &&
        matching.find(value => value.run_id === remembered?.batch && openNotes(value).some(item => item.id === remembered?.note));
      const interrupted = recent?.status === 'running' || recent?.status === 'incomplete';
      const resume = interrupted ? recent
        : previous || (recent?.status === 'partial' || recent?.status === 'completed_with_unparsed_feedback'
          ? recent : matching.find(value => openNotes(value).length));
      if (resume) {
        const list = openNotes(resume);
        const note = (resume.run_id === remembered?.batch && list.find(item => item.id === remembered?.note)) ||
          list.find(item => item.priority !== 'KEEP') || list[0];
        setBatchId(resume.run_id);
        setActiveId(note ? note.id : '');
        setShowKeep(note ? note.priority === 'KEEP' : false);
      }
      setStage(resume ? 'notes' : 'setup');
    });
    return () => { ignore = true; };
  }, [route, noteKey, chapter.manuscript.sha256, projectHash, candidateId, chapterId, workspaceId]);

  useEffect(() => () => controller.current?.abort(), []);

  useEffect(() => {
    if (!externalRunId) return;
    let ignore = false;
    let timer: number;
    async function refresh() {
      try {
        const result = await api<{ batches: Batch[] }>(route, undefined, workspaceId);
        if (!ignore) setBatches(result.batches);
      } catch (err) {
        if (!ignore) setError(errorMessage(err));
      } finally {
        if (!ignore) timer = window.setTimeout(() => void refresh(), 3000);
      }
    }
    timer = window.setTimeout(() => void refresh(), 3000);
    return () => { ignore = true; window.clearTimeout(timer); };
  }, [externalRunId, route, workspaceId]);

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

  function updateReferences(value: ReferencePreferences) {
    setReferences(value);
    setPrepared(null);
    try { localStorage.setItem(referenceKey, JSON.stringify(value)); } catch { /* Storage is optional. */ }
  }

  function customizeReferences(kind: Pass, value?: Evidence) {
    const overrides = { ...references.overrides };
    if (value) overrides[kind] = value;
    else delete overrides[kind];
    updateReferences({ ...references, overrides });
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
    if (busy || working || externalRunId || !source) return;
    setPrepared(null);
    act('Preparing reviews…', async () => {
      if (!source) return;
      const kinds = retry?.retryable_passes ?? prefs.enabled;
      const settings = passes.filter(([kind]) => kinds.includes(kind)).map(([kind]) => {
        const previous = retry?.passes.find(row => row.kind === kind);
        if (previous?.settings) {
          const { context_paths, continuity, profiles, model, max_completion_tokens } = previous.settings;
          return { kind, context_paths, continuity, profiles, model, max_completion_tokens };
        }
        const model = previous?.requested_model || modelFor(kind);
        const override = Number(limitOverrideFor(kind));
        return { kind, model, ...(retry ? noEvidence : evidenceFor(kind)),
          max_completion_tokens: validOverride(override) ? override : undefined };
      });
      const result = await api<BatchPreview>('/reviews/preview', {
        chapter_id: chapterId, manuscript_sha256: source.manuscript_sha256, project_sha256: source.project_sha256,
        candidate_id: source.candidate_id, passes: settings, retain_prompt: retainPrompt, retry_batch_id: retry?.run_id,
      }, workspaceId);
      setPrepared({ preview: result, source, catalogVersion, retainPrompt });
    });
  }

  function runReviews() {
    if (!preview || !source || busy || working || externalRunId || preview.approval_id === submitted.current) return;
    submitted.current = preview.approval_id;
    setPrepared(null);
    setBatchId('');
    resetNoteFilters();
    setStage('notes');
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
            if (recovered) selectBatch(recovered);
            setBatches(saved.batches);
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

  async function cancelObserved() {
    if (!externalRunId || cancelledRun === externalRunId) return;
    setCancelledRun(externalRunId);
    try {
      await api('/generations/' + externalRunId + '/cancel', {}, workspaceId);
    } catch (err) {
      setCancelledRun('');
      setError(errorMessage(err));
    }
  }

  async function cancel() {
    try {
      if (activeRun) await api('/generations/' + activeRun + '/cancel', {}, workspaceId);
      else controller.current?.abort();
    } catch (err) { setError(errorMessage(err)); }
  }

  function decide(item: Finding, decision: Decision) {
    if (!batch || busy || working || editor) return;
    const manual = decision === 'manual';
    if (manual && (locked || unsaved || (!batch.revision_ready && !canEditCurrent))) return;
    setReplacementPreview(null);
    act('Saving review decision…', async () => {
      if (manual) {
        const current = await api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, workspaceId);
        if (current.manuscript.sha256 !== chapter.manuscript.sha256) {
          throw new Error('The saved chapter changed. Reopen it before editing this finding.');
        }
      }
      const updated = await put<Batch>('/reviews/' + batch.run_id + '/findings/' + item.id, { decision }, workspaceId);
      setBatches(previous => previous.map(value => value.run_id === updated.run_id ? updated : value));
      if (decision === 'dismissed' || decision === 'addressed') {
        if (!showDismissed) setActiveId((visible[index + 1] ?? visible[index - 1])?.id ?? '');
      }
      if (manual) {
        const savedMatches = updated.revision_ready && updated.source.source_body_sha256 === chapter.source_body_sha256;
        if (!savedMatches && !canEditCurrent) throw new Error('The reviewed prose changed. Reopen the chapter before editing.');
        readingPositionBeforeEdit.current = readingPane.current?.scrollTop ?? null;
        onManualEdit({ batchId: batch.run_id, item, span: savedMatches ? span : null, saved: false });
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

  function resetNoteFilters() {
    setActiveId('');
    setCheckFilter('');
    setPriorityFilter('');
    setShowKeep(false);
    setShowDismissed(false);
  }

  function showBatch(id: string) {
    resetNoteFilters();
    setBatchId(id);
    setPrepared(null);
    setReplacementPreview(null);
    setReplacement(null);
    setManualModel(null);
    setStage('notes');
  }

  function newReview() {
    if (pending || editor) return;
    setPrepared(null);
    setError('');
    setStage('setup');
    sidebar.current?.scrollTo(0, 0);
  }

  const pending = working || busy;
  const validLimits = !limitsEnabled || prefs.enabled.every(kind => !limitOverrideFor(kind) || validOverride(Number(limitOverrideFor(kind))));
  const missingModel = prefs.enabled.some(kind => !available.some(model => model.id === modelFor(kind)));
  const modelOptions = available.map(model => <option key={model.id} value={model.id}>{model.id}</option>);
  const unavailableOption = (model?: string) => model && !available.some(item => item.id === model)
    ? <option value={model}>{model} (unavailable)</option> : null;
  const varyingReferences = preview && new Set(preview.passes.map(pass =>
    pass.request_preview.messages.find(message => message.role === 'user')?.content)).size > 1;
  const referenceOverrideCount = prefs.enabled.filter(kind => references.overrides[kind]).length;
  const modelOrLimitOverrides = prefs.enabled.some(kind => prefs.overrides[kind] || (limitsEnabled && prefs.limits[kind]));
  const modelsInUse = [...new Set(prefs.enabled.map(modelFor).filter(Boolean))];
  const effectiveModel = sharedModel || (modelsInUse.length === 1 && prefs.enabled.every(modelFor) ? modelsInUse[0] : '');
  const count = prefs.enabled.length;
  const reusablePaths = draftReferences.context_paths.filter(path =>
    !path.endsWith('/notes.md') && files.some(file => file.path === path));
  function reuseDraftReferences() {
    const shared = references.shared;
    updateReferences({ ...references, shared: {
      context_paths: [...new Set([...shared.context_paths, ...reusablePaths])],
      continuity: [...shared.continuity, ...continuity.filter(choice => !shared.continuity.some(item => sameExcerpt(item, choice)))],
      profiles: [...(shared.profiles ?? []), ...(draftReferences.profiles ?? []).filter(choice =>
        reusablePaths.includes(choice.path) && !shared.profiles?.some(item => item.path === choice.path))],
    } });
  }
  const rows = findingPasses;
  const completed = rows.filter(providerCompleted).length;
  const clean = rows.length > 0 && rows.every(row => row.status === 'completed');
  const hasUnparsedFeedback = rows.some(row => row.status === 'completed_with_unparsed_feedback');
  const relatedExecution = execution && (batch?.run_id === execution.runId || (streamedRun && streamedRun === batchId) ||
    (!execution.runId && !batchId)) ? execution : null;
  const incompleteLabel = !completed ? 'No checks completed' : completed + ' of ' + rows.length + ' checks completed';
  const resultLabel = clean ? (findings.length ? findings.length + (findings.length === 1 ? ' note' : ' notes') : 'No findings')
    : observing ? 'Review in progress'
      : hasUnparsedFeedback && completed === rows.length ? 'Completed with unparsed feedback' : incompleteLabel;

  useEffect(() => {
    sidebar.current?.scrollTo(0, 0);
  }, [stage, batchId, preview, reviewRunning]);

  const wasEditing = useRef(false);
  useEffect(() => {
    if (wasEditing.current && !editor) reviewHeading.current?.focus({ preventScroll: true });
    wasEditing.current = !!editor;
  }, [editor]);

  return <>
    <main className={'review-main' + (editor ? ' review-editing' : '')}>
      <header className="review-chapter-heading">
        <div className="chapter-heading"><h1>{chapterTitle}</h1></div>
        <div className="review-source-row">
          <p className="hint">{editor ? 'Editing saved manuscript' : sourceDetails}{locked && ' · Locked'}</p>
          <button type="button" disabled={busy || working} onClick={onExit}>Exit review</button>
        </div>
      </header>
      <div className="review-reading" ref={readingPane} role="region" tabIndex={0}
        aria-label={editor ? 'Chapter editor' : 'Reviewed prose'}>
        {editor || (source ? renderProse(source.body, span ?? undefined)
          : candidateId ? <p role="status">{error ? 'Candidate prose is unavailable.' : 'Loading the reviewed candidate…'}</p>
            : renderProse(chapter.manuscript.body))}
      </div>
    </main>
    <aside className="draft-panel review-sidebar" aria-label="Chapter review" ref={sidebar} data-collapsed={collapsed}>
      <header className="review-header review-sidebar-header">
        <h2 id="review-heading" ref={reviewHeading} tabIndex={-1}>
          {reviewRunning || observing ? 'Reviewing chapter' : preview ? 'Review preview' : notes ? 'Review notes' : 'Review chapter'}
        </h2>
        {notes && !observing && <button type="button" className="review-quiet" disabled={pending || !!editor} onClick={newReview}>New review</button>}
        <button type="button" className="review-panel-toggle" aria-expanded={!collapsed} aria-controls="review-sidebar-content"
          onClick={() => setCollapsed(value => !value)}>{collapsed ? 'Show panel' : 'Collapse panel'}</button>
      </header>
      <div id="review-sidebar-content">
        {error && <p role="alert" className="notice">{error}</p>}
        {unsaved && !editor && <p className="hint">The review uses saved prose. Your unsaved edits are still in the manuscript editor.</p>}
        {stage === 'loading' && <p role="status">Opening review…</p>}
        {externalRunId && !observing && <p className="hint" role="status">A review batch is active. <button type="button"
          disabled={!!editor || pending} onClick={() => showBatch(externalRunId)}>View progress</button></p>}
        {stage === 'setup' && !preview && !reviewRunning && <fieldset disabled={pending || !!externalRunId} aria-label="Review configuration">
          <section className="review-pass-picker" aria-labelledby="review-passes-title">
            <div className="review-header">
              <h3 id="review-passes-title">What should I check?</h3>
              <button type="button" className="review-quiet" onClick={() => updatePrefs({ ...prefs,
                enabled: count === passes.length ? [] : passes.map(([kind]) => kind) })}>
                {count === passes.length ? 'Clear all' : 'Select all'}
              </button>
            </div>
            {passes.map(([kind, title, description]) => <label className="review-pass-choice" key={kind} title={description}>
              <input type="checkbox" checked={prefs.enabled.includes(kind)} aria-describedby={'review-description-' + kind}
                onChange={e => updatePrefs({ ...prefs, enabled: e.target.checked ? [...prefs.enabled, kind] :
                  prefs.enabled.filter(value => value !== kind) })} />
              {title}<span className="visually-hidden" id={'review-description-' + kind}>{description}</span>
            </label>)}
          </section>

          <details className="review-disclosure review-reference-picker">
            <summary className="review-setting-row"><span>Shared references</span><span>{reviewScope(evidenceCount(references.shared))}</span></summary>
            <p className="hint">Selected checks use these references unless customized in Advanced settings.</p>
            {(reusablePaths.length > 0 || continuity.length > 0) &&
              <button type="button" className="review-quiet" onClick={reuseDraftReferences}>Reuse eligible draft references</button>}
            <ReviewReferenceChoices chapterId={chapterId} files={files} continuity={continuity} value={references.shared}
              onChange={shared => updateReferences({ ...references, shared })} />
          </details>

          <details className="review-disclosure">
            <summary className="review-setting-row"><span>Model</span><span title={effectiveModel}>
              {effectiveModel || (missingModel || !modelsInUse.length ? 'Choose a model' : 'Per-check models')}
            </span></summary>
            <div className="review-catalog">
              <label htmlFor="shared-review-model">Shared review model</label>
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
            {!catalogLoading && !catalogError && !available.length && <p className="hint">Refresh to load available review models.</p>}
          </details>

          <details className="review-disclosure review-advanced">
            <summary>Advanced settings <span className="hint">· {referenceOverrideCount} reference {referenceOverrideCount === 1 ? 'override' : 'overrides'}
              {modelOrLimitOverrides && ' · Model or ceiling overrides'}</span></summary>
            {limitsEnabled && <div className="review-shared-settings">
              <label>Shared completion ceiling (tokens) <input type="number" min={128} max={12000}
                value={prefs.sharedLimit} placeholder={String(defaultCeiling)}
                onChange={e => updatePrefs({ ...prefs, sharedLimit: e.target.value })} /></label>
              <p className="hint">A blank ceiling uses the shared review ceiling or the global default.</p>
            </div>}
            <div className="review-header">
              <button type="button" disabled={!passes.some(([kind]) => references.overrides[kind])}
                onClick={() => updateReferences({ ...references, overrides: {} })}>Use shared references for all</button>
              <button type="button" disabled={!passes.some(([kind]) => prefs.overrides[kind])}
                onClick={() => updatePrefs({ ...prefs, overrides: {} })}>Use shared model for all</button>
            </div>
            {passes.map(([kind, title]) => {
              const override = references.overrides[kind];
              return <fieldset className="review-pass-settings" key={kind}>
                <legend>{title}</legend>
                <div className="review-pass-settings-grid">
                  <div>
                    <label htmlFor={`review-references-${kind}`}>References</label>
                    <select id={`review-references-${kind}`} value={override ? 'custom' : 'shared'}
                      onChange={e => customizeReferences(kind, e.target.value === 'custom' ? references.shared : undefined)}>
                      <option value="shared">Use shared references</option>
                      <option value="custom">Customize references</option>
                    </select>
                  </div>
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
                </div>
                {override && <details className="review-custom-references">
                  <summary>{reviewScope(evidenceCount(override))}</summary>
                  <ReviewReferenceChoices chapterId={chapterId} files={files} continuity={continuity} value={override}
                    onChange={value => customizeReferences(kind, value)} />
                </details>}
              </fieldset>;
            })}
          </details>

          {!count && <p className="hint" role="status">Select at least one check to preview the review.</p>}
          {count > 0 && missingModel && <p className="hint" role="status">Choose an available model for the selected checks.</p>}
          {!validLimits && <p className="notice">Enter a completion ceiling from 128 to 12,000 tokens for each selected check.</p>}
          <button type="button" className="primary review-preview-action"
            disabled={!source || !count || missingModel || !validLimits || catalogLoading} onClick={() => prepare()}>
            {count ? 'Preview ' + count + (count === 1 ? ' check' : ' checks') : 'Preview checks'}
          </button>
          <p className="hint review-preview-hint">Preview the requests before approving a paid run.</p>
        </fieldset>}

        {preview && !reviewRunning && <section className="review-batch-preview" aria-label="Review request preview">
          <p>{chapterTitle} · {sourceDetails}</p>
          <p><strong>Checks</strong> {preview.passes.map(pass => labelFor(pass.kind)).join(' · ')}</p>
          <p><strong>Scope</strong> {varyingReferences ? 'References vary by check' : reviewScope(preview.passes[0].sources.length)}</p>
          <p><strong>{previewCostLabel(preview.passes[0].max_completion_tokens,
            preview.estimated_cost_usd, preview.max_cost_usd)}</strong></p>
          {!!preview.unpriced_passes.length && <p className="hint">Unpriced checks · {preview.unpriced_passes.map(labelFor).join(', ')}</p>}
          {preview.passes.some(pass => pass.budget_status !== 'within') &&
            <p className="notice" role="alert">Some requests exceed capacity or have unknown capacity. Go back to adjust references, limits or models.</p>}
          <PreviewDetails preview={preview} expanded />
          <div className="actions">
            <button type="button" ref={previewHeading} disabled={pending} onClick={() => setPrepared(null)}>Back</button>
            <button type="button" className="primary" disabled={pending || catalogLoading || !!externalRunId ||
              preview.passes.some(pass => pass.budget_status !== 'within')} onClick={runReviews}>Approve and run paid checks</button>
          </div>
        </section>}

        {reviewRunning && <ReviewExecutionStatus execution={execution} onCancel={() => void cancelReviews()} />}
        {reviewRunning && findings.length > 0 && <details className="review-secondary">
          <summary>Notes received ({findings.length})</summary>
          {findings.map(item => <section key={item.id} className="review-streamed-note">
            <h3>{labelFor(item.pass)} · {item.priority}</h3>
            <blockquote>{item.quote}</blockquote>
            <FindingGuidance item={item} />
          </section>)}
        </details>}

        {notes && <section aria-label="Review findings">
          <div className="review-note-toolbar">
            <details className="review-note-menu">
              <summary>All notes</summary>
              <label>Check <select value={checkFilter} disabled={!!editor} onChange={event => setCheckFilter(event.target.value)}>
                <option value="">All checks</option>{passes.map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
              </select></label>
              <label>Priority <select value={priorityFilter} disabled={!!editor} onChange={event => setPriorityFilter(event.target.value)}>
                <option value="">All priorities</option>{priorities.map(value => <option key={value}>{value}</option>)}
              </select></label>
              <label className="context-choice"><input type="checkbox" checked={showKeep} disabled={!!editor}
                onChange={event => setShowKeep(event.target.checked)} />Show KEEP notes</label>
              <label className="context-choice"><input type="checkbox" checked={showDismissed} disabled={!!editor}
                onChange={event => setShowDismissed(event.target.checked)} />Show dismissed and addressed notes</label>
              <ol aria-label="Filtered notes">
                {visible.map(item => <li key={item.id}><button type="button" disabled={!!editor}
                  aria-current={item.id === active?.id ? 'true' : undefined} onClick={event => {
                    const menu = event.currentTarget.closest('details');
                    setActiveId(item.id);
                    if (menu) { menu.open = false; menu.querySelector('summary')?.focus(); }
                  }}>
                  <strong>{labelFor(item.pass)} · {item.priority}</strong>
                  <span>{item.quote}</span>
                </button></li>)}
              </ol>
            </details>
            {active && <div className="review-note-pagination">
              <span role="status">{index + 1} of {visible.length}</span>
              <button type="button" aria-label="Previous note" disabled={!!editor || index === 0}
                onClick={() => setActiveId(visible[index - 1].id)}>‹</button>
              <button type="button" aria-label="Next note" disabled={!!editor || index + 1 >= visible.length}
                onClick={() => setActiveId(visible[index + 1].id)}>›</button>
            </div>}
          </div>
          {(!clean || !active) && <p className="review-result" role="status"><strong>{resultLabel}</strong>
            {clean && !findings.length && ' · All selected checks completed.'}
            {!clean && !observing && completed < rows.length && (completed ? ' · Some checks did not complete.'
              : batch?.retryable_passes.length && retrySourceMatches ? ' · Open Run details or preview a retry.'
                : ' · Open Run details or start a new review.')}
          </p>}
          {observing && <>
            <p className="hint" role="status">Showing the latest saved check statuses.</p>
            <button type="button" disabled={cancelledRun === externalRunId} onClick={() => void cancelObserved()}>
              {cancelledRun === externalRunId ? 'Cancellation requested' : 'Cancel reviews'}
            </button>
            <ReviewPassStatuses rows={rows} />
          </>}
          {active ? <EditorialFinding key={active.id} item={active} batch={batch} span={span}
            pending={pending || !!externalRunId} locked={locked} unsaved={unsaved} editing={!!editor}
            canEditCurrent={canEditCurrent} renderedPassage={renderedPassage} canAddress={!!returnFinding?.saved && returnFinding.batchId === batch?.run_id && returnFinding.item.id === active.id}
            onJump={() => revealPassage(true)} onDecide={decide} /> : !!findings.length &&
            <p className="hint">No notes match the current filters.</p>}
          <OriginalFeedback rows={rows} />
          {!reviewRunning && activeRun && <button type="button" onClick={() => void cancel()}>Cancel generation</button>}
      {chosen.length > 0 && !editor && <details className="review-secondary">
        <summary>Revise selected passage ({chosen.length})</summary>
        <fieldset className="review-revision" disabled={pending || locked || unsaved || !batch?.revision_ready}>
        <legend className="visually-hidden">Revise selected passage</legend>
        {!batch?.revision_ready && <p className="hint">Preparing a replacement requires the exact reviewed version in the saved manuscript.</p>}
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
      </fieldset></details>}

          {!!batch?.retryable_passes.length && !editor && <button type="button" className="review-retry"
            disabled={pending || !!externalRunId || !retrySourceMatches || batch.stale || catalogLoading} onClick={() => prepare(batch)}>
            Preview retry for unsuccessful checks
          </button>}
          {(batch || relatedExecution) && <details className="review-secondary">
            <summary>Run details</summary>
            {(batch?.error?.message || relatedExecution?.error) &&
              <p className="review-status-error">{batch?.error?.message ?? relatedExecution?.error}</p>}
            {relatedExecution?.finishedAt != null && <p className="hint">Elapsed {Math.floor((relatedExecution.finishedAt - relatedExecution.startedAt) / 1000)} seconds</p>}
            {!observing && rows.some(row => ['queued', 'running'].includes(row.status)) &&
              <p className="hint">The stream ended before all outcomes were confirmed. These are the last reported statuses.</p>}
            <ReviewPassStatuses rows={rows} diagnostics />
            {relatedExecution && <PreviewDetails preview={relatedExecution.preview} />}
          </details>}
        </section>}

        {!reviewRunning && !preview && batches.length > 0 && <details className="review-secondary">
          <summary>History</summary>
          <ul className="review-history">
            {batches.map(value => <li key={value.run_id}><button type="button" disabled={pending || !!editor}
              aria-current={notes && value.run_id === batchId ? 'true' : undefined} onClick={() => showBatch(value.run_id)}>
              {new Date(value.started_at).toLocaleString()} · {value.status === 'completed_with_unparsed_feedback'
                ? passStatus.completed_with_unparsed_feedback : value.status} · {value.source.candidate_id ? 'Candidate' : 'Saved manuscript'}
              {value.stale && ' · Earlier version'}
            </button></li>)}
          </ul>
        </details>}
      </div>
    </aside>
  </>;
}
