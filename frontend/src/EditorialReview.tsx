import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, put, streamApproval, streamDraft, type Chapter, type Model, type Result } from './api';
import type { ContinuityChoice } from './Continuity';
import type { ProfileChoice, ProfileContext } from './api';
import { ProfileContextChoices } from './CharacterProfile';

const passes = [
  ['dialogue', 'Dialogue and personality'],
  ['continuity', 'Lore and continuity'],
  ['sequencing', 'Action and sequencing'],
  ['prose', 'Prose authenticity'],
  ['appearance', 'Appearance and visual continuity'],
] as const;
type Pass = typeof passes[number][0];
type Decision = 'open' | 'dismissed' | 'manual' | 'selected';
type Preferences = {
  shared: string; enabled: Pass[]; overrides: Partial<Record<Pass, string>>;
  structured: Partial<Record<Pass, boolean>>;
};
type Evidence = { context_paths: string[]; continuity: ContinuityChoice[]; profiles?: ProfileChoice[] };
type Finding = {
  id: string; pass: Pass; quote: string; priority: string; reason: string; evidence: string; suggestion: string;
  location: string; span: [number, number] | null; decision: Decision; evidence_verified: boolean;
};
type ReviewPass = {
  kind: Pass; status: string; findings: Finding[]; limited?: boolean;
  requested_model: string; resolved_model?: string; estimated_cost_usd?: number | null;
  usage?: Record<string, number | null>; error?: { message: string };
  settings?: Evidence & { kind: Pass; model: string; max_completion_tokens: number; structured: boolean };
};
type Source = { chapter_id: string; body: string; candidate_id: string | null; creative_model: string | null;
  manuscript_sha256: string; project_sha256: string; source_body_sha256: string };
type Batch = {
  run_id: string; status: string; passes: ReviewPass[]; source: Omit<Source, 'body'>;
  started_at: string; retryable_passes: Pass[]; stale: boolean; revision_ready: boolean; retry_of: string | null; error?: { message: string };
};
type BatchPreview = {
  approval_id: string; estimated_cost_usd: number | null; unpriced_passes: Pass[];
  passes: { kind: Pass; model: string; provider_url: string; sources: string[]; request_preview: object; estimated_input_tokens: number;
    estimated_total_tokens: number; max_completion_tokens: number; context_capacity: number | null;
    budget_status: string; estimated_cost_usd: number | null }[];
};
type ReplacementPreview = {
  sources: string[];
  approval_id: string; request_preview: object; selected: string; budget: {
    estimated_input_tokens: number; reserved_completion_tokens: number; estimated_cost_usd: number | null; status: string;
  };
};
type EvidenceFile = { path: string; label: string; profile_context?: ProfileContext };

const defaults: Preferences = {
  shared: '', enabled: ['dialogue', 'continuity', 'sequencing'], overrides: {}, structured: {},
};
const noEvidence: Evidence = { context_paths: [], continuity: [] };
const money = (value?: number | null) => value == null ? 'Unpriced' : '$' + value.toFixed(6);
const labelFor = (kind: string) => passes.find(([value]) => value === kind)?.[1] ?? kind;

function storedPreferences(key: string): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null') as Preferences | null;
    if (value && Array.isArray(value.enabled) && typeof value.shared === 'string') return { ...defaults, ...value };
  } catch { /* Storage is optional. */ }
  return defaults;
}

function EvidencePicker({ files, continuity, value, onChange }: {
  files: EvidenceFile[]; continuity: ContinuityChoice[]; value: Evidence; onChange: (evidence: Evidence) => void;
}) {
  return <details className="optional">
    <summary>Evidence ({value.context_paths.length + value.continuity.length})</summary>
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
    {continuity.map(choice => <label key={choice.id} className="context-choice">
      <input type="checkbox" checked={value.continuity.some(item => item.id === choice.id)} onChange={e => onChange({ ...value,
        continuity: e.target.checked ? [...value.continuity, choice] : value.continuity.filter(item => item.id !== choice.id),
      })} />Continuity from {choice.chapter_id} ({choice.excerpt})
    </label>)}
  </details>;
}

export function EditorialReview({ chapter, chapterId, workspaceId, projectId, projectHash, candidateId, models, files, continuity,
  busy, unsaved, retainPrompt, onRefreshModels, onAction, onClose, onSaved, onManualEdit, renderProse, renderCandidateStatus, onCopyCandidate }: {
  chapter: Chapter; chapterId: string; workspaceId: string; projectId: string; projectHash: string; candidateId: string | null;
  models: Model[]; files: EvidenceFile[]; continuity: ContinuityChoice[]; busy: boolean; unsaved: boolean; retainPrompt: boolean;
  onRefreshModels: () => void; onAction: (label: string, action: () => Promise<void>) => void;
  onClose: () => void; onSaved: () => Promise<void>; onManualEdit: (span: [number, number] | null) => void;
  renderProse: (text: string) => ReactNode;
  renderCandidateStatus: (result: Result) => ReactNode;
  onCopyCandidate: (text: string) => void;
}) {
  const storageKey = 'novela.review.' + projectId;
  const [prefs, setPrefs] = useState(() => storedPreferences(storageKey));
  const [source, setSource] = useState<Source | null>(null);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [batchId, setBatchId] = useState('');
  const [preview, setPreview] = useState<BatchPreview | null>(null);
  const [evidence, setEvidence] = useState<Partial<Record<Pass, Evidence>>>({});
  const [limits, setLimits] = useState<Partial<Record<Pass, number>>>({});
  const [showKeep, setShowKeep] = useState(false);
  const [showDismissed, setShowDismissed] = useState(false);
  const [showReading, setShowReading] = useState(true);
  const [error, setError] = useState('');
  const [progress, setProgress] = useState('');
  const [activeRun, setActiveRun] = useState('');
  const [jump, setJump] = useState<[number, number] | null>(null);
  const [working, setWorking] = useState(false);
  const [manualModel, setManualModel] = useState<string | null>(null);
  const [revisionInstruction, setRevisionInstruction] = useState('');
  const [revisionEvidence, setRevisionEvidence] = useState<Evidence>(noEvidence);
  const [replacementPreview, setReplacementPreview] = useState<ReplacementPreview | null>(null);
  const [replacement, setReplacement] = useState<{ result: Result; text: string; selected: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const reading = useRef<HTMLTextAreaElement | null>(null);
  const route = '/reviews?chapter_id=' + encodeURIComponent(chapterId);
  const available = models.filter(model => model.offline !== true);
  const sharedModel = prefs.shared.trim();
  const batch = batches.find(value => value.run_id === batchId);
  const matchingSource = !!source && source.source_body_sha256 === batch?.source.source_body_sha256;
  const retrySourceMatches = matchingSource && source?.candidate_id === batch?.source.candidate_id &&
    source?.manuscript_sha256 === batch?.source.manuscript_sha256 && source?.project_sha256 === batch?.source.project_sha256;
  const chosen = batch?.passes.flatMap(pass => pass.findings.filter(item => item.decision === 'selected')) ?? [];
  const samePassage = chosen.length > 0 && chosen.every(item => String(item.span) === String(chosen[0].span));
  const originalModel = batch?.source.creative_model;
  const revisionModel = manualModel ?? (available.some(model => model.id === originalModel) ? originalModel ?? '' : '');
  const locked = String(chapter.manuscript.metadata.status).trim().toLowerCase() === 'locked';

  useEffect(() => {
    let ignore = false;
    const sourceRoute = '/reviews/source?chapter_id=' + encodeURIComponent(chapterId) +
      (candidateId ? '&candidate_id=' + encodeURIComponent(candidateId) : '');
    api<Source>(sourceRoute, undefined, workspaceId).then(value => { if (!ignore) setSource(value); })
      .catch(err => { if (!ignore) setError(errorMessage(err)); });
    api<{ batches: Batch[] }>(route, undefined, workspaceId).then(value => {
      if (!ignore) { setBatches(value.batches); setBatchId(value.batches[0]?.run_id ?? ''); }
    }).catch(err => { if (!ignore) setError(errorMessage(err)); });
    return () => { ignore = true; controller.current?.abort(); };
  }, [route, chapter.manuscript.sha256, projectHash, candidateId, chapterId, workspaceId]);

  useEffect(() => {
    const input = reading.current;
    if (!input || !jump || !source) return;
    const chars = Array.from(source.body);
    const offset = (end: number) => chars.slice(0, end).join('').replace(/\r\n/g, '\n').length;
    input.focus();
    input.setSelectionRange(offset(jump[0]), offset(jump[1]));
  }, [jump, source]);

  function updatePrefs(value: Preferences) {
    setPrefs(value);
    setPreview(null);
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

  async function reload(prefer?: string) {
    const response = await api<{ batches: Batch[] }>(route, undefined, workspaceId);
    setBatches(response.batches);
    if (prefer) setBatchId(prefer);
  }

  function prepare(retry?: Batch) {
    setPreview(null);
    act('Preparing reviews…', async () => {
      if (!source) return;
      const kinds = retry?.retryable_passes ?? prefs.enabled;
      const settings = passes.filter(([kind]) => kinds.includes(kind)).map(([kind]) => {
        const previous = retry?.passes.find(row => row.kind === kind);
        if (previous?.settings) {
          const { context_paths, continuity, profiles, model, max_completion_tokens, structured } = previous.settings;
          return { kind, context_paths, continuity, profiles, model, max_completion_tokens, structured };
        }
        const model = previous?.requested_model || prefs.overrides[kind] || sharedModel;
        const caps = available.find(item => item.id === model)?.review_capabilities;
        return { kind, model, ...(evidence[kind] ?? noEvidence), max_completion_tokens: limits[kind] ?? 1600,
          structured: !!caps?.structured && !!prefs.structured[kind] };
      });
      setPreview(await api<BatchPreview>('/reviews/preview', {
        chapter_id: chapterId, manuscript_sha256: source.manuscript_sha256, project_sha256: source.project_sha256,
        candidate_id: source.candidate_id, passes: settings, retain_prompt: retainPrompt, retry_batch_id: retry?.run_id,
      }, workspaceId));
    });
  }

  function runReviews() {
    if (!preview) return;
    const approval = preview.approval_id;
    setPreview(null);
    act('Running editorial reviews…', async () => {
      const abort = new AbortController();
      controller.current = abort;
      let run = '';
      setProgress('Waiting for approval validation…');
      try {
        await streamApproval<Batch>('/reviews', approval, workspaceId, abort.signal, event => {
          if (event.kind === 'start') {
            run = event.data.run_id;
            setActiveRun(run);
            setEvidence(previous => Object.fromEntries(Object.entries(previous).map(([key, value]) =>
              [key, { ...value, profiles: [] }])));
          }
          if (event.kind === 'review_progress') setProgress(labelFor(event.data.kind) + ' · ' + event.data.status);
          if (event.kind === 'done') {
            setBatches(previous => [event.data, ...previous.filter(item => item.run_id !== event.data.run_id)]);
            setBatchId(event.data.run_id);
          }
        });
      } finally {
        controller.current = null; setActiveRun(''); setProgress('');
        if (run) await reload(run);
      }
    });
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
      if (decision === 'manual') onManualEdit(item.span);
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
  for (const pass of batch?.passes ?? []) {
    for (const item of pass.findings) {
      if ((!showKeep && item.priority === 'KEEP') || (!showDismissed && item.decision === 'dismissed')) continue;
      const key = item.span?.join(':') ?? item.quote;
      groups.set(key, [...groups.get(key) ?? [], item]);
    }
  }
  const pending = working || busy;
  return <section className="chapter-editor editorial-panel" aria-labelledby="review-heading">
    <h2 id="review-heading">Review chapter</h2>
    <div className="actions">
      <button type="button" disabled={pending} onClick={onClose}>Back to reading</button>
      {controller.current && <button type="button" onClick={() => void cancel()}>Cancel generation</button>}
    </div>
    {error && <p role="alert" className="notice">{error}</p>}
    {progress && <p role="status">{progress}</p>}
    {source && <>
      {unsaved && <p className="hint">Your unsaved edits are still in the editor. Save or discard them before applying a replacement.</p>}
      <p className="hint">Source · {source.candidate_id ? 'Full proposed chapter' : 'Saved manuscript'}</p>
      <details open={showReading} onToggle={e => setShowReading(e.currentTarget.open)}>
        <summary>Read reviewed prose</summary>
        {jump ? <textarea aria-label="Reviewed passage" rows={12} readOnly ref={reading} value={source.body.replace(/\r\n/g, '\n')} />
          : renderProse(source.body)}
      </details>
    </>}
    <fieldset disabled={pending}>
      <legend>Review passes</legend>
      <label htmlFor="shared-review-model">Shared review model</label>
      <input id="shared-review-model" list="review-models" value={prefs.shared} autoComplete="off"
        onChange={e => updatePrefs({ ...prefs, shared: e.target.value })} />
      <datalist id="review-models">
        {available.map(model => <option key={model.id} value={model.id} />)}
      </datalist>
      <button type="button" onClick={onRefreshModels}>Refresh review models</button>
      {passes.map(([kind, title]) => {
        const model = available.find(item => item.id === (prefs.overrides[kind] || sharedModel));
        return <div className="notice" key={kind}>
          <label className="context-choice"><input type="checkbox" checked={prefs.enabled.includes(kind)}
            onChange={e => updatePrefs({ ...prefs, enabled: e.target.checked ? [...prefs.enabled, kind] :
              prefs.enabled.filter(value => value !== kind) })} />{title}</label>
          <label>Model for {title.toLowerCase()} <select value={prefs.overrides[kind] ?? ''}
            onChange={e => updatePrefs({ ...prefs, overrides: { ...prefs.overrides, [kind]: e.target.value } })}>
            <option value="">Use shared review model</option>
            {available.map(item => <option key={item.id}>{item.id}</option>)}
          </select></label>
          <label>Completion ceiling <input type="number" min={128} max={12000} value={limits[kind] ?? 1600} onChange={e => {
            setLimits({ ...limits, [kind]: Number(e.target.value) }); setPreview(null);
          }} /></label>
          {model?.review_capabilities?.structured && <label><input type="checkbox" checked={!!prefs.structured[kind]}
            onChange={e => updatePrefs({ ...prefs, structured: { ...prefs.structured, [kind]: e.target.checked } })} /> Use structured output</label>}
          <EvidencePicker files={files} continuity={continuity} value={evidence[kind] ?? noEvidence}
            onChange={value => { setEvidence({ ...evidence, [kind]: value }); setPreview(null); }} />
        </div>;
      })}
      <button disabled={!source || !prefs.enabled.length || prefs.enabled.some(kind =>
        !available.some(model => model.id === (prefs.overrides[kind] || sharedModel)))} onClick={() => prepare()}>
        Preview reviews
      </button>
      {preview && <section className="notice">
        <h3>Batch preview</h3>
        <p>Estimated batch cost · {money(preview.estimated_cost_usd)}</p>
        {!!preview.unpriced_passes.length && <p>Unpriced passes · {preview.unpriced_passes.map(labelFor).join(', ')}</p>}
        {preview.passes.map(pass => <details key={pass.kind} className="optional">
          <summary>{labelFor(pass.kind)} · {pass.model} · {money(pass.estimated_cost_usd)}</summary>
          <p>{pass.provider_url}</p>
          <p>{pass.estimated_input_tokens} estimated input tokens · {pass.max_completion_tokens} completion ceiling ·
            {' '}{pass.estimated_total_tokens} total with margin{pass.context_capacity ? ' / ' + pass.context_capacity + ' capacity' : ' · capacity unknown'}</p>
          {pass.budget_status === 'exceeded' && <p className="notice">This request exceeds model capacity. Adjust evidence, completion ceiling, or model.</p>}
          <p>Evidence · {pass.sources.join(', ') || 'None'}</p>
          <pre>{JSON.stringify(pass.request_preview, null, 2)}</pre>
        </details>)}
        <button className="primary" disabled={preview.passes.some(pass => pass.budget_status === 'exceeded')}
          onClick={runReviews}>Run selected reviews</button>
      </section>}
    </fieldset>

    {batches.length > 0 && <section className="review-findings">
      <h3>Findings</h3>
      <label>Review batch <select value={batchId} disabled={pending} onChange={e => {
        setBatchId(e.target.value); setJump(null); setReplacementPreview(null); setReplacement(null); setManualModel(null);
      }}>
        {batches.map(value => <option key={value.run_id} value={value.run_id}>
          {new Date(value.started_at).toLocaleString()} · {value.status} · {value.source.candidate_id ? 'candidate' : 'saved manuscript'}
        </option>)}
      </select></label>
      {batch && <>
        {batch.stale && <p className="notice">The reviewed prose has changed. These findings refer to the earlier version.</p>}
        {!batch.stale && !batch.revision_ready && <p className="hint">Accept the reviewed candidate before applying a manuscript revision.</p>}
        {batch.error && <p className="notice">{batch.error.message}</p>}
        <ul>
          {batch.passes.map(pass => <li key={pass.kind}>
            {labelFor(pass.kind)} · {pass.resolved_model || pass.requested_model} · {pass.status}
            {pass.limited ? ' · limited to five findings' : ''}
            {pass.status === 'completed' && !pass.findings.length ? ' · no findings' : ''}
            {pass.usage && <> · {pass.usage.prompt_tokens ?? 'unknown'} input / {pass.usage.completion_tokens ?? 'unknown'} output tokens
              {pass.usage.reasoning_tokens != null && <> ({pass.usage.reasoning_tokens} reasoning)</>} · {money(pass.estimated_cost_usd)}</>}
            {pass.error && <div className="hint">{pass.error.message}</div>}
          </li>)}
        </ul>
        {!!batch.retryable_passes.length && <button disabled={pending || !retrySourceMatches || batch.stale} onClick={() => prepare(batch)}>Preview retry for failed passes</button>}
        <div className="actions">
          <label><input type="checkbox" checked={showKeep} onChange={e => setShowKeep(e.target.checked)} /> Show KEEP</label>
          <label><input type="checkbox" checked={showDismissed} onChange={e => setShowDismissed(e.target.checked)} /> Show dismissed</label>
        </div>
        {[...groups.entries()].map(([key, group]) => <article className="notice" key={key}>
          <blockquote>{group[0].quote}</blockquote>
          {group.map(item => <section className="editorial-finding" key={item.id}>
            <h4>{labelFor(item.pass)} · {item.priority}</h4>
            <p>{item.reason}</p>
            {item.evidence && <blockquote>{item.evidence}{!item.evidence_verified && <small> · Citation unverified</small>}</blockquote>}
            {item.suggestion && <p>{item.suggestion}</p>}
            {item.location !== 'exact' && <p className="hint">Passage {item.location}</p>}
            <div className="actions">
              <button disabled={!item.span || !matchingSource || batch.stale || pending} onClick={() => {
                setShowReading(true); setJump(item.span && [...item.span]);
              }}>Jump to passage</button>
              <button disabled={pending} onClick={() => decide(item, item.decision === 'dismissed' ? 'open' : 'dismissed')}>
                {item.decision === 'dismissed' ? 'Reopen finding' : 'Dismiss'}
              </button>
              <button disabled={pending || locked || !batch.revision_ready}
                onClick={() => decide(item, 'manual')}>Edit myself</button>
              <button disabled={pending || !item.span || batch.stale} aria-pressed={item.decision === 'selected'}
                onClick={() => decide(item, item.decision === 'selected' ? 'open' : 'selected')}>
                {item.decision === 'selected' ? 'Remove from revision' : 'Select for revision'}
              </button>
            </div>
          </section>)}
        </article>)}
        {chosen.length > 0 && <fieldset disabled={pending || locked || unsaved || !batch.revision_ready}>
          <legend>Revise selected passage</legend>
          {!samePassage && <p className="hint">Choose findings on the same passage for one replacement.</p>}
          <label>Revision model <select value={revisionModel} onChange={e => { setManualModel(e.target.value); setReplacementPreview(null); }}>
            <option value="">Choose model</option>
            {available.map(model => <option key={model.id}>{model.id}</option>)}
          </select></label>
          <label>Revision instruction <textarea maxLength={2000} value={revisionInstruction}
            onChange={e => { setRevisionInstruction(e.target.value); setReplacementPreview(null); }} /></label>
          <EvidencePicker files={files} continuity={continuity} value={revisionEvidence}
            onChange={value => { setRevisionEvidence(value); setReplacementPreview(null); }} />
          <button disabled={!samePassage || !revisionModel} onClick={prepareRevision}>Preview replacement request</button>
          {replacementPreview && <details open className="optional">
            <summary>Replacement request · {money(replacementPreview.budget.estimated_cost_usd)}</summary>
            <p>{replacementPreview.budget.estimated_input_tokens} estimated input tokens ·
              {' '}{replacementPreview.budget.reserved_completion_tokens} completion ceiling</p>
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
      </>}
    </section>}
  </section>;
}
