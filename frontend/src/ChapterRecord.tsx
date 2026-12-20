import type { ContinuityProposal } from './Continuity';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { BibleSummary, ChapterRecord, LoreFact, LoreSuggestion, Preview } from './api';
import { categoryLabel, LoreEvidence } from './StoryBible';

export type ChapterRecordActivity = 'preview' | 'starting' | 'generating' | 'stopping' | 'loading';

const activityLabels: Record<ChapterRecordActivity, { title: string; detail?: string }> = {
  preview: { title: 'Preparing summary preview…', detail: 'You’ll be able to review the request before approving it.' },
  starting: { title: 'Starting summary generation…' },
  generating: { title: 'Generating chapter summary…' },
  stopping: { title: 'Stopping summary generation…', detail: 'The current provider response may take a moment to finish.' },
  loading: { title: 'Loading the saved chapter record…', detail: 'Summary generation completed.' },
};

function ChapterRecordLoading({ activity, onStop }: { activity: ChapterRecordActivity; onStop: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [elapsed, setElapsed] = useState(0);
  const { title, detail } = activityLabels[activity];

  useEffect(() => {
    heading.current?.focus();
    const startedAt = performance.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((performance.now() - startedAt) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <div className="record-loading">
      <span className="record-spinner" aria-hidden="true" />
      <div role="status">
        <h3 ref={heading} tabIndex={-1}>{title}</h3>
        {detail && <p>{detail}</p>}
      </div>
      <p className="hint">Elapsed {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}</p>
      {(activity === 'starting' || activity === 'generating' || activity === 'stopping') &&
        <button type="button" disabled={activity === 'stopping'} onClick={onStop}>Stop summary generation</button>}
    </div>
  );
}

function factDestination(fact: LoreFact) {
  switch (fact.destination) {
    case 'profile': return ['Profile', fact.label].filter(Boolean).join(' · ');
    case 'discrepancy': return 'Profile · Review discrepancy';
    case 'reference': return 'Reference notes · ' + fact.note_category;
    case 'relationship': return ['Chapter state', fact.phase ?? 'ending', fact.label, fact.related_title].filter(Boolean).join(' · ');
    case 'outfit':
    case 'presentation':
    case 'condition': return ['Chapter state', fact.phase ?? 'ending', fact.destination, fact.label].filter(Boolean).join(' · ');
    default: return '';
  }
}

function LoreSuggestionCard({ suggestion, excluded, busy, stale, onSelectFact, onReviewDraft, onReviewEntry }: {
  suggestion: LoreSuggestion;
  excluded: number[];
  busy: boolean;
  stale: boolean;
  onSelectFact: (index: number, selected: boolean) => void;
  onReviewDraft: (suggestion: LoreSuggestion, selected: LoreFact[]) => void;
  onReviewEntry: (entry: BibleSummary) => void;
}) {
  const { subject, category, facts, matches } = suggestion;
  const [referenceEdits, setReferenceEdits] = useState<Record<number, string>>({});
  const classified = facts.some(fact => !!fact.destination);
  const eligible = (fact: LoreFact) => !fact.kind && (!classified || !!fact.destination);
  const selectableCount = facts.filter(eligible).length;
  const selected = facts.filter((fact, index) => eligible(fact) && !excluded.includes(fact.index ?? index))
    .map(fact => fact.destination === 'reference' && fact.index !== undefined && referenceEdits[fact.index] !== undefined
      ? { ...fact, edited_value: referenceEdits[fact.index].trim() } : fact);
  const invalidEdit = selected.some(fact => fact.edited_value === '');
  const status = suggestion.target_path ? 'Existing entry'
    : facts.some(fact => fact.kind === 'ambiguous') ? 'Uncertain match'
    : matches.length ? 'Possible update' : 'New entry';

  return (
    <details className="record-suggestion">
      <summary>
        <strong>{subject}</strong>
        <span className="hint">{categoryLabel(category)} · {status}</span>
        {facts.some(fact => fact.kind === 'conflict') && <span className="hint">Potential canon conflict</span>}
      </summary>
      <fieldset disabled={busy || stale || suggestion.review_stale} aria-label={'Facts about ' + subject}>
        {facts.map((item, position) => {
          const index = item.index ?? position;
          const destination = factDestination(item);
          const key = item.index === undefined ? 'legacy-' + position : 'fact-' + item.index;
          return eligible(item) ? (
            <div key={key}>
              <label className="context-choice">
                <input type="checkbox" checked={!excluded.includes(index)}
                  onChange={event => onSelectFact(index, event.target.checked)} />
                <span>{destination && <small className="hint fact-destination">{destination}</small>}{item.fact}</span>
              </label>
              {item.destination === 'reference' && !excluded.includes(index) && <details className="optional">
                <summary>Edit proposed note</summary>
                <label>Reference note <textarea rows={3} maxLength={2400} value={referenceEdits[index] ?? item.fact}
                  onChange={event => {
                    const value = event.target.value;
                    setReferenceEdits(previous => ({ ...previous, [index]: value }));
                  }} /></label>
              </details>}
            </div>
          ) : (
            <p key={key}><strong>{destination || (item.kind === 'conflict' ? 'Potential canon conflict' :
              item.kind === 'ambiguous' ? 'Uncertain identity' : 'Unclassified')}</strong> · {item.fact}</p>
          );
        })}
      </fieldset>
      <LoreEvidence facts={facts} />
      {matches.length > 0 && <div className="actions">
        {matches.map(match => <button type="button" key={match.path} disabled={busy}
          title={match.path} onClick={() => onReviewEntry(match)}>
          Review existing entry · {match.title} · {categoryLabel(match.category)}
        </button>)}
      </div>}
      {suggestion.review_stale && <p className="notice">The Story Bible or timeline changed. Regenerate the record to review this suggestion.</p>}
      {selectableCount > 0 && <div className="actions record-suggestion-actions">
        <button type="button" disabled={busy || stale || suggestion.review_stale || selected.length === 0 || invalidEdit}
          onClick={() => onReviewDraft(suggestion, selected)}>
          {classified ? (suggestion.target_path ? 'Approve selected character changes' : 'Save selected facts as character draft')
            : (suggestion.target_path ? 'Review dated addition' : 'Review Story Bible draft')}
        </button>
        <span className="hint">{selected.length} of {selectableCount} selected</span>
      </div>}
    </details>
  );
}

export function ChapterRecordView({ record, edit, preview, model, busy, canPrepare, modelOffline, proseWords,
  savedBody, proposeContinuity, onProposeContinuity, onReviewProposal, onDismissProposal, excludedLore, onSelectLoreFact,
  activity, error, notice, onStop, onModelChange, onPrepare, onApprove, onBack, onEdit, onSave,
  onCancelEdit, onReviewDraft, onReviewEntry, renderMarkdown, renderPreview }: {
  savedBody: string;
  proposeContinuity: boolean;
  onProposeContinuity: (value: boolean) => void;
  onReviewProposal: (proposal: ContinuityProposal) => void;
  onDismissProposal: (proposal: ContinuityProposal) => void;
  record: ChapterRecord | null;
  edit: string | null;
  preview: Preview | null;
  model: string;
  busy: boolean;
  activity: ChapterRecordActivity | null;
  error: string;
  notice: string;
  canPrepare: boolean;
  modelOffline: boolean;
  proseWords: number;
  onStop: () => void;
  onModelChange: (value: string) => void;
  onPrepare: (excludedBiblePaths?: string[]) => void;
  onApprove: () => void;
  onBack: () => void;
  onEdit: (value: string) => void;
  onSave: () => void;
  onCancelEdit: () => void;
  excludedLore: Record<string, number[]>;
  onSelectLoreFact: (key: string, index: number, selected: boolean) => void;
  onReviewDraft: (suggestion: LoreSuggestion, selected: LoreFact[]) => void;
  onReviewEntry: (entry: BibleSummary) => void;
  renderMarkdown: (text: string) => ReactNode;
  renderPreview: (preview: Preview) => ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const working = activity !== null;
  const summary = record?.summary;
  const omittedLore = record?.omitted_lore_suggestions ?? 0;
  const knownLore = record?.known_lore_facts ?? 0;
  const [bibleChoices, setBibleChoices] = useState<{ approvalId: string; excluded: string[] }>();
  const comparisonSources = preview?.manifest.filter(source => source.can_compare) ?? [];
  const previewExcluded = comparisonSources.filter(source => !source.comparison).map(source => source.path);
  const excludedBiblePaths = bibleChoices?.approvalId === preview?.approval_id && bibleChoices
    ? bibleChoices.excluded : previewExcluded;
  const comparisonChanged = comparisonSources.some(source => !!source.comparison === excludedBiblePaths.includes(source.path));

  useEffect(() => {
    if (!working) heading.current?.focus();
  }, [working]);

  return (
    <section className="chapter-editor chapter-record" aria-labelledby="chapter-record-title">
      <h2 id="chapter-record-title" ref={heading} tabIndex={-1}>Chapter record</h2>
      {error && <p className="record-feedback" role="alert">{error}</p>}
      {notice && <p className="record-feedback" role="status">{notice}</p>}
      {activity ? <ChapterRecordLoading activity={activity} onStop={onStop} /> : edit !== null ? (
        <form onSubmit={event => { event.preventDefault(); onSave(); }}>
          <fieldset disabled={busy}>
            {record?.stale && <div className="reading-columns">
              <section><h3>Current saved prose</h3>{renderMarkdown(savedBody)}</section>
              <section><label htmlFor="recap-edit">Summary Markdown</label>
                <textarea id="recap-edit" rows={12} value={edit} required onChange={event => onEdit(event.target.value)} /></section>
            </div>}
            {!record?.stale && <><label htmlFor="recap-edit">Summary Markdown</label>
            <textarea id="recap-edit" rows={12} value={edit} required onChange={event => onEdit(event.target.value)} /></>}
            <div className="actions">
              <button className="primary" type="submit" disabled={!edit.trim()}>{record?.stale ? 'Confirm against saved prose' : 'Save summary'}</button>
              <button type="button" onClick={onCancelEdit}>Discard edits</button>
            </div>
          </fieldset>
        </form>
      ) : <>
        <p className="hint">Source: saved manuscript · {proseWords.toLocaleString()} words</p>
        {record?.stale && <p className="notice">The saved manuscript has changed since this summary was generated.</p>}
        <div className="actions manuscript-actions">
          <button type="button" disabled={busy} onClick={onBack}>
            {summary ? 'Back to manuscript' : 'Skip and return to manuscript'}
          </button>
          {summary && <button type="button" disabled={busy} onClick={() => onEdit(summary.body)}>
            {record?.stale ? 'Review and confirm summary' : 'Edit summary'}
          </button>}
        </div>
        {summary && renderMarkdown(summary.body)}
        {record?.suggestions_issue && <p className="notice">{record.suggestions_issue}</p>}
        {omittedLore > 0 && <p className="notice">
          {omittedLore === 1 ? '1 suggested fact was' : omittedLore + ' suggested facts were'} omitted due to
          invalid fields or quotations that did not match the saved manuscript verbatim.
        </p>}
        {record && summary && (
          <section className="record-suggestions" aria-labelledby="lore-suggestions-title">
            <h3 id="lore-suggestions-title">Story Bible suggestions</h3>
            {knownLore > 0 && <p className="hint">{knownLore} already-known {knownLore === 1 ? 'fact omitted' : 'facts omitted'}.</p>}
            {!record.suggestions.length && <p className="hint">No Story Bible suggestions for this record.</p>}
            {record.suggestions.map(suggestion => {
              const key = JSON.stringify([summary.sha256, suggestion.id]);
              return <LoreSuggestionCard key={key} suggestion={suggestion} excluded={excludedLore[key] ?? []}
                busy={busy} stale={record.stale} onSelectFact={(index, selected) => onSelectLoreFact(key, index, selected)}
                onReviewDraft={onReviewDraft} onReviewEntry={onReviewEntry} />;
            })}
          </section>
        )}
        {!!record?.omitted_continuity_proposals && <p className="notice">
          {record.omitted_continuity_proposals} invalid continuity {record.omitted_continuity_proposals === 1 ? 'proposal omitted' : 'proposals omitted'}.
        </p>}
        {!!record?.continuity_proposals?.length && <section>
          <h3>Proposed continuity details</h3>
          {record.continuity_proposals.map(proposal => <article className="notice" key={proposal.index}>
            <p>{proposal.description || proposal.kind}</p><blockquote>{proposal.evidence}</blockquote>
            <div className="actions">
              <button disabled={busy} onClick={() => onReviewProposal(proposal)}>Review and save detail</button>
              <button disabled={busy} onClick={() => onDismissProposal(proposal)}>Dismiss</button>
            </div>
          </article>)}
        </section>}
        {record && (
          <div className="record-generation">
            {!proseWords && <p className="hint">Save some manuscript prose before generating a summary.</p>}
            <label htmlFor="record-model">Summary model</label>
            <input id="record-model" list="models" value={model} autoComplete="off" disabled={busy}
              onChange={event => onModelChange(event.target.value)} />
            <label className="context-choice record-continuity-choice">
              <input type="checkbox" checked={proposeContinuity} disabled={busy}
                aria-labelledby="record-continuity-label" aria-describedby="record-continuity-help"
                onChange={event => onProposeContinuity(event.target.checked)} />
              <span>
                <span id="record-continuity-label">Suggest continuity details</span>
                <small id="record-continuity-help" className="hint">
                  Ask the summary model to flag details worth tracking in later chapters, such as promises or what a character knows. You can review each suggestion before saving it.
                </small>
              </span>
            </label>
            <button type="button" disabled={busy || !canPrepare || !model.trim() || modelOffline}
              onClick={() => onPrepare(excludedBiblePaths)}>
              {preview ? 'Update request preview' : summary ? 'Preview regeneration' : 'Generate chapter summary'}
            </button>
            {preview && <>
              {comparisonSources.length > 0 && <details className="optional" open={preview.budget.status === 'exceeded' || undefined}>
                <summary>Story Bible contents ({comparisonSources.length - excludedBiblePaths.length} selected)</summary>
                <p className="hint">All entry identities stay in the request. Choose which eligible entries to compare in full.</p>
                {comparisonSources.map(source => <label className="context-choice" key={source.path} title={source.path}>
                  <input type="checkbox" checked={!excludedBiblePaths.includes(source.path)} disabled={busy}
                    onChange={event => setBibleChoices({ approvalId: preview.approval_id,
                      excluded: event.target.checked ? excludedBiblePaths.filter(path => path !== source.path)
                        : [...excludedBiblePaths, source.path] })} />
                  <span>{source.title ?? source.path}</span>
                </label>)}
              </details>}
              {comparisonChanged ? <p className="notice">Update the request preview to apply your Story Bible choices.</p> : renderPreview(preview)}
              {preview.budget.estimated_cost_usd == null && <p className="hint">Estimated cost is unavailable for this model.</p>}
              <p className="hint">Approval sends this request to the provider and may incur a charge.</p>
              <button type="button" className="primary" disabled={busy || modelOffline || comparisonChanged || preview.budget.status === 'exceeded'}
                onClick={onApprove}>Approve summary generation</button>
            </>}
          </div>
        )}
      </>}
    </section>
  );
}
