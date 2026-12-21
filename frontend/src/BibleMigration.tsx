import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, streamApproval, type Model, type Project } from './api';
import type { Attribute } from './CharacterProfile';
import { ProfileAttributes } from './ProfileAttributes';
import { AnalysisRequest, AnalysisUsage, type AnalysisPreview, type AnalysisResult } from './ProfileAnalysis';

const endpoint = '/bible-import/analysis';
const categories: Record<string, string> = {
  character: 'Character', location: 'Location', relationship: 'Relationship', lore: 'Lore', directive: 'Writing rules',
};
const states = { new: 'New information', established: 'Already established', conflict: 'Conflicting information', uncertain: 'Uncertain' };
const dated = new Set(['clothing', 'equipment', 'relationship', 'note']);

export type ImportSourceInfo = { name: string; encoding: string | null; bytes: number; sha256: string; pasted: boolean;
  sample?: string; windows_sample?: string; issue?: string };
type Run = AnalysisResult<never> & { finding_count: number; rejected_findings?: number };
type Batch = { index: number; units: { id: string; source: number; title: string }[]; attempts: Run[];
  status: string; successful: boolean };
export type MigrationState = { session?: string; snapshot: string; sources?: ImportSourceInfo[]; batches?: Batch[];
  already_imported?: boolean };
type Evidence = { source: number; start: number; end: number; quote: string };
export type MigrationDetail = { id: string; kind: string; label: string; group: string; value: string;
  citations: Evidence[]; state: keyof typeof states; established: string[]; chapter_hint: string; related: string;
  confirm_conflict?: boolean };
type Entry = { id: string; title: string; category: string; evidence: Evidence[]; details: MigrationDetail[];
  targets: { id: string; path: string; title: string; status: string; readable: boolean }[] };
export type MigrationReview = { entries: Entry[]; characters: { id: string; title: string }[];
  sources: ImportSourceInfo[]; confirmation: string };
type DetailChoice = { id: string; label?: string; group?: string; value?: string; chapter?: string;
  phase?: string; other?: string; confirm_conflict?: boolean; accepted?: boolean };
type Choice = { id: string; title: string; target?: string; included: boolean; details: Record<string, DetailChoice> };

export function EvidenceQuotes({ citations, sources }: { citations: Evidence[]; sources: ImportSourceInfo[] }) {
  return <>{citations.map(citation => <blockquote className="import-quote" key={
    [citation.source, citation.start, citation.end].join(':')
  }>
    <span className="hint">{sources[citation.source]?.name} · characters {citation.start + 1}–{citation.end}</span>
    <div>{citation.quote}</div>
  </blockquote>)}</>;
}

export function MigrationAnalysis({ state, workspaceId, models, model, selectModel, onRefresh, catalogLoading,
  catalogError, completionSettingsKey, completionLimitsEnabled, onState, onActive }: {
  state: MigrationState; workspaceId: string; models: Model[] | null; model: string; selectModel: (model: string) => void;
  onRefresh: () => Promise<void>; catalogLoading: boolean; catalogError: string; completionSettingsKey: string;
  completionLimitsEnabled: boolean;
  onState: (state: MigrationState) => void; onActive: (active: boolean) => void;
}) {
  const [prepared, setPrepared] = useState<{ index: number; key: string; request: AnalysisPreview }>();
  const [issue, setIssue] = useState('');
  const [busy, setBusy] = useState(false);
  const [runId, setRunId] = useState('');
  const [runningBatch, setRunningBatch] = useState<number>();
  const [ceiling, setCeiling] = useState('');
  const [response, setResponse] = useState<{ run: string; text: string }>();
  const controller = useRef<AbortController>(null);
  const session = state.session;
  const limit = completionLimitsEnabled ? ceiling : '';
  const key = [session, model, limit, completionSettingsKey].join(':');
  const preview = prepared?.key === key ? prepared : undefined;

  useEffect(() => () => controller.current?.abort(), [workspaceId, session]);

  async function run(task: () => Promise<void>) {
    setIssue('');
    setBusy(true);
    onActive(true);
    try { await task(); } catch (failure) { setIssue(errorMessage(failure)); }
    finally { setBusy(false); onActive(false); }
  }
  async function approve() {
    if (!preview || !session) return;
    const abort = new AbortController();
    controller.current = abort;
    setPrepared(undefined);
    setRunningBatch(preview.index);
    await run(async () => {
      try {
        await streamApproval<Run>(endpoint + '/run', preview.request.approval_id, workspaceId, abort.signal, event => {
          if (event.kind === 'start') setRunId(event.data.run_id);
        });
      } finally {
        setRunId('');
        setRunningBatch(undefined);
        controller.current = null;
        if (!abort.signal.aborted) onState(await api<MigrationState>(endpoint + '/' + session, undefined, workspaceId));
      }
    });
  }
  if (!session) return null;
  return <div>
    {issue && <p className="notice" role="alert">{issue}</p>}
    {catalogError && <p className="notice" role="alert">{catalogError}</p>}
    {!!state.batches?.length && <>
      {!state.already_imported && <>
      <div className="actions import-model">
        <label>Analysis model <input list="import-models" value={model} onChange={event => selectModel(event.target.value)}
          disabled={busy || catalogLoading} placeholder="Choose a model" /></label>
        <datalist id="import-models">{models?.map(item => <option key={item.id} value={item.id} />)}</datalist>
        <button disabled={busy || catalogLoading} onClick={() => {
          setPrepared(undefined);
          void onRefresh();
        }}>{catalogLoading ? 'Loading models…' : models ? 'Refresh models' : 'Load provider models'}</button>
      </div>
      {completionLimitsEnabled && <details className="optional">
        <summary>Completion budget</summary>
        <label>Completion token ceiling <input type="number" min={128} max={64000} value={ceiling} disabled={busy}
          onChange={event => setCeiling(event.target.value)} placeholder="Use provider settings" /></label>
      </details>}
      </>}
      <p className="hint">{state.batches.filter(batch => batch.successful).length} of {state.batches.length} batches completed.
        {!state.already_imported && ' Preview and approve each request to send its excerpts and comparison material to the provider.'}</p>
    </>}
    {!state.batches?.length && <p className="hint">There is no decoded text to analyze. You can archive the original sources.</p>}
    {state.batches?.map(batch => <section className="optional import-batch" key={batch.index}>
      <h3>Batch {batch.index + 1} <span className="hint">· {runningBatch === batch.index ? 'analyzing' : batch.status}</span></h3>
      <p className="hint">{[...new Set(batch.units.map(unit =>
        state.sources?.[unit.source]?.name + (unit.title ? ' / ' + unit.title : '')))].join(', ')}</p>
      {batch.attempts.map(attempt => <div key={attempt.run_id} className="import-attempt">
        <p>{attempt.finding_count} verified {attempt.finding_count === 1 ? 'entry' : 'entries'}
          {attempt.rejected_findings ? ' · ' + attempt.rejected_findings + ' unverified findings' : ''}
          <AnalysisUsage result={attempt} /></p>
        {attempt.error && <p className="hint">{attempt.error.message}</p>}
        <button disabled={busy} onClick={() => void run(async () => {
          if (response?.run === attempt.run_id) { setResponse(undefined); return; }
          const raw = await api<{ text: string }>(endpoint + '/' + session + '/raw/' + attempt.run_id, undefined, workspaceId);
          setResponse({ run: attempt.run_id, text: raw.text });
        })}>{response?.run === attempt.run_id ? 'Hide raw response' : 'View raw response'}</button>
        {response?.run === attempt.run_id && <pre className="bible-source-text">{response.text || 'No response text received.'}</pre>}
      </div>)}
      {!state.already_imported && !batch.successful && preview?.index !== batch.index && <button disabled={
        busy || catalogLoading || !models?.some(item => item.id === model) ||
        (!!limit && (!Number.isInteger(Number(limit)) || Number(limit) < 128 || Number(limit) > 64000))
      } onClick={() => void run(async () => {
        setPrepared(undefined);
        const request = await api<AnalysisPreview>(endpoint + '/preview', {
          session, batch: batch.index, model, ...(limit ? { max_completion_tokens: Number(limit) } : {}),
        }, workspaceId);
        setPrepared({ index: batch.index, request, key });
      })}>{batch.attempts.length ? 'Preview retry' : 'Preview analysis request'}</button>}
      {preview?.index === batch.index && <AnalysisRequest value={preview.request}
        sendLabel="Approve and analyze batch" onSend={() => void approve()} onDiscard={() => setPrepared(undefined)} />}
      {runningBatch === batch.index && runId && <div className="actions"><span role="status">Analyzing source excerpts…</span>
        <button onClick={() => void api('/generations/' + runId + '/cancel', {}, workspaceId)
          .catch(error => setIssue(errorMessage(error)))}>Stop analysis</button></div>}
    </section>)}
  </div>;
}

function DetailApproval({ detail, selection, sources, chapters, characters, existingTarget, onChange }: {
  detail: MigrationDetail; selection: DetailChoice; sources: ImportSourceInfo[];
  chapters: Project['chapters']; characters: MigrationReview['characters']; existingTarget: boolean;
  onChange: (changes: Partial<DetailChoice>) => void;
}) {
  const requiresDate = dated.has(detail.kind);
  return <div className="import-detail-approval">
    <div className="actions">
      <label><input type="checkbox" checked={!!selection.accepted} onChange={event =>
        onChange({ accepted: event.target.checked, confirm_conflict: false })} /> Accept {detail.label}</label>
      <span className={detail.state === 'conflict' ? 'notice' : 'hint'}>{states[detail.state]}</span>
    </div>
    {!!detail.established.length && <p className="hint">Saved value {detail.established.join(' · ')}</p>}
    <details className="optional" open={detail.state === 'conflict' || undefined}>
      <summary>Source evidence</summary>
      <EvidenceQuotes citations={detail.citations} sources={sources} />
    </details>
    {selection.accepted && <div className="import-detail-options">
      {(detail.state === 'conflict' || (existingTarget && (requiresDate || !!selection.label || !!selection.value))) &&
        <label><input type="checkbox" checked={!!selection.confirm_conflict}
          onChange={event => onChange({ confirm_conflict: event.target.checked })} /> Approve a change to a matching saved value</label>}
      {requiresDate && <label>Chapter <select value={selection.chapter ?? ''} onChange={event =>
        onChange({ chapter: event.target.value || undefined })}>
        <option value="">Choose a chapter</option>
        {chapters.filter(chapter => chapter.canon_status === 'canonical').map(chapter =>
          <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
      </select></label>}
      {requiresDate && detail.kind !== 'note' && <label>Effective at <select value={selection.phase ?? ''} onChange={event =>
        onChange({ phase: event.target.value || undefined })}>
        <option value="">Choose opening or ending</option><option value="opening">Chapter opening</option>
        <option value="ending">Chapter ending</option>
      </select></label>}
      {detail.kind === 'relationship' && <label>Other character <select value={selection.other ?? ''} onChange={event =>
        onChange({ other: event.target.value || undefined })}>
        <option value="">Choose a character</option>
        {characters.map(character => <option key={character.id} value={character.id}>{character.title}</option>)}
      </select></label>}
    </div>}
    {detail.chapter_hint && <p className="hint">Chapter mentioned in the source · {detail.chapter_hint}</p>}
    {detail.related && <p className="hint">Related character in the source · {detail.related}</p>}
  </div>;
}

export function ReviewMigration({ review, chapters, incomplete, renderMarkdown, onCommit }: {
  review: MigrationReview; chapters: Project['chapters']; incomplete: boolean;
  renderMarkdown: (value: string) => ReactNode;
  onCommit: (body: object) => void;
}) {
  const [choices, setChoices] = useState<Record<string, Choice>>(() => Object.fromEntries(review.entries.map(entry => [
    entry.id, { id: entry.id, title: entry.title, target: entry.targets.length === 1 ? entry.targets[0].id : undefined,
      included: false, details: {} },
  ])));
  const [confirmPartial, setConfirmPartial] = useState(false);
  const [filter, setFilter] = useState<keyof typeof states | ''>('');
  const chosen = Object.values(choices).filter(choice => choice.included);
  const complete = chosen.every(choice => {
    const entry = review.entries.find(item => item.id === choice.id)!;
    const selected = entry.details.filter(detail => choice.details[detail.id]?.accepted);
    return !!choice.title.trim() && (!entry.targets.length || entry.targets.some(target => target.id === choice.target && target.readable))
      && !!selected.length && selected.every(detail => {
        const item = choice.details[detail.id];
        return (detail.state !== 'conflict' || item.confirm_conflict) &&
          (!dated.has(detail.kind) || (item.chapter && (detail.kind === 'note' || item.phase))) &&
          (detail.kind !== 'relationship' || item.other) &&
          !!(item.label ?? detail.label).trim() && !!(item.value ?? detail.value).trim() && !!(item.group ?? detail.group).trim();
      });
  });
  const characters = [...review.characters, ...review.entries.filter(entry =>
    entry.category === 'character' && choices[entry.id].included && !choices[entry.id].target
  ).map(entry => ({ id: entry.id, title: choices[entry.id].title }))];
  return <div>
    {review.entries.length === 0 && <p className="hint">No verified entry drafts are available from these batches.</p>}
    {review.entries.length > 0 && <label>Show details <select value={filter} onChange={event =>
      setFilter(event.target.value as typeof filter)}>
      <option value="">All proposed details</option>
      {Object.entries(states).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>}
    {review.entries.map(entry => {
      const choice = choices[entry.id];
      function change(patch: Partial<Choice>) {
        setChoices(previous => ({ ...previous, [entry.id]: { ...previous[entry.id], ...patch } }));
      }
      function detailChange(detail: MigrationDetail, patch: Partial<DetailChoice>) {
        setChoices(previous => {
          const current = previous[entry.id];
          const changesConflict = ['label', 'value', 'chapter', 'phase', 'other'].some(key => key in patch);
          return { ...previous, [entry.id]: { ...current, details: { ...current.details,
            [detail.id]: { ...current.details[detail.id], ...(changesConflict ? { confirm_conflict: false } : {}),
              ...patch, id: detail.id } } } };
        });
      }
      const visible = entry.details.filter(detail => !filter || detail.state === filter);
      if (visible.length === 0) return null;
      const attributes: Attribute[] = visible.filter(detail => detail.kind === 'appearance' || detail.kind === 'personality')
        .map(detail => ({ ...detail, visibility: 'selected', section: detail.kind as Attribute['section'],
          ...choice.details[detail.id] }));
      const detailControls = (detail: MigrationDetail) => <DetailApproval detail={detail}
        selection={choice.details[detail.id] ?? { id: detail.id }} sources={review.sources} chapters={chapters}
        characters={characters.filter(character => character.id !== entry.id && character.id !== choice.target)}
        existingTarget={!!choice.target} onChange={patch => detailChange(detail, patch)} />;
      return <details className="optional import-entry" key={entry.id}>
        <summary>{choice.title || entry.title} · {categories[entry.category]}
          {' · '}{entry.targets.length ? 'Proposed update' : 'New draft'}{choice.included ? ' · selected' : ''}</summary>
        <label><input type="checkbox" checked={choice.included} onChange={event =>
          change({ included: event.target.checked })} /> Include {entry.title}</label>
        {!entry.targets.length && <label>Entry title <input value={choice.title} maxLength={240}
          onChange={event => change({ title: event.target.value })} /></label>}
        {entry.targets.length > 0 && <label>Existing destination <select value={choice.target ?? ''} onChange={event =>
          change({ target: event.target.value || undefined })}>
          <option value="">Choose the matching entry</option>
          {entry.targets.map(target => <option key={target.id} value={target.id} disabled={!target.readable}>
            {target.title} · {target.path}</option>)}
        </select></label>}
        <details className="optional"><summary>Entry evidence</summary><EvidenceQuotes citations={entry.evidence} sources={review.sources} /></details>
        {(['appearance', 'personality'] as const).map(section => {
          const fields = attributes.filter(attribute => attribute.section === section);
          return fields.length > 0 && <ProfileAttributes key={section} title={section === 'appearance' ? 'Appearance' : 'Personality'}
            attributes={fields} allAttributes={attributes} suggestions={{}} historicalFields={new Set()}
            onUpdate={attribute => {
              const detail = entry.details.find(item => item.id === attribute.id)!;
              detailChange(detail, { label: attribute.label, group: attribute.group, value: attribute.value });
            }}
            renderMarkdown={renderMarkdown}
            renderProposal={attribute => detailControls(entry.details.find(item => item.id === attribute.id)!)} />;
        })}
        {visible.filter(detail => !attributes.some(attribute => detail.id === attribute.id)).map(detail =>
          <div key={detail.id} className="optional import-detail-card">
            <h4>{detail.label} <span className="hint">· {detail.kind}</span></h4>
            <label>Proposed value <textarea rows={2} maxLength={2400} value={choice.details[detail.id]?.value ?? detail.value}
              onChange={event => detailChange(detail, { value: event.target.value })} /></label>
            {detailControls(detail)}
          </div>
        )}
      </details>;
    })}
    {incomplete && <label className="notice"><input type="checkbox" checked={confirmPartial} onChange={event =>
      setConfirmPartial(event.target.checked)} /> Archive with the available results. Some batches are still incomplete.</label>}
    <div className="actions">
      <button className="primary" disabled={!complete || (incomplete && !confirmPartial)} onClick={() => onCommit({
        confirmation: review.confirmation,
        allow_partial: confirmPartial,
        entries: chosen.map(({ id, title, target, details }) => ({
          id, title, target, details: Object.values(details).filter(detail => detail.accepted)
            .map(({ accepted: _accepted, ...detail }) => detail),
        })),
      })}>{chosen.length ? 'Archive sources and import selected drafts' : 'Archive sources only'}</button>
    </div>
  </div>;
}
