import type { ContinuityProposal } from './Continuity';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { ChapterRecord, LoreSuggestion, Preview } from './api';
import { categoryLabel } from './StoryBible';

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

export function ChapterRecordView({ record, edit, preview, model, busy, canPrepare, modelOffline, proseWords,
  savedBody, proposeContinuity, onProposeContinuity, onReviewProposal, onDismissProposal,
  activity, error, notice, onStop, onModelChange, onPrepare, onApprove, onBack, onEdit, onSave,
  onCancelEdit, onUseSuggestion, renderMarkdown, renderPreview }: {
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
  onPrepare: () => void;
  onApprove: () => void;
  onBack: () => void;
  onEdit: (value: string) => void;
  onSave: () => void;
  onCancelEdit: () => void;
  onUseSuggestion: (suggestion: LoreSuggestion) => void;
  renderMarkdown: (text: string) => ReactNode;
  renderPreview: (preview: Preview) => ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const working = activity !== null;
  const summary = record?.summary;
  const omittedLore = record?.omitted_lore_suggestions ?? 0;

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
          {omittedLore === 1 ? '1 lore suggestion was' : omittedLore + ' lore suggestions were'} skipped because the
          evidence did not match the saved manuscript verbatim.
        </p>}
        {!!record?.suggestions.length && (
          <section className="record-suggestions" aria-labelledby="lore-suggestions-title">
            <h3 id="lore-suggestions-title">Proposed lore</h3>
            {record.suggestions.map((suggestion, index) => (
              <details className="optional" key={index}>
                <summary>{suggestion.subject} · {categoryLabel(suggestion.category)}</summary>
                <p>{suggestion.fact}</p>
                <blockquote>{suggestion.evidence}</blockquote>
                {suggestion.matches.length > 0 && (
                  <div className="notice">
                    <p>Compare with existing entries</p>
                    {suggestion.matches.map(match => (
                      <details key={match.path}>
                        <summary>{match.title} · {categoryLabel(match.category)} · {match.status ?? 'Untagged'}</summary>
                        {match.contains_fact && <p className="hint">This entry already contains the proposed wording.</p>}
                        <small>{match.path}</small>
                        {match.body !== undefined ? renderMarkdown(match.body) : <p>Review this file in the Story Bible.</p>}
                      </details>
                    ))}
                  </div>
                )}
                <button type="button" disabled={busy || record.stale} onClick={() => onUseSuggestion(suggestion)}>
                  Use in new Story Bible draft
                </button>
              </details>
            ))}
          </section>
        )}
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
            <button type="button" disabled={busy || !canPrepare || !model.trim() || modelOffline} onClick={onPrepare}>
              {summary ? 'Preview regeneration' : 'Generate summary and suggest lore'}
            </button>
            {preview && <>
              {renderPreview(preview)}
              {preview.budget.estimated_cost_usd == null && <p className="hint">Estimated cost is unavailable for this model.</p>}
              <p className="hint">Approval sends this request to the provider and may incur a charge.</p>
              <button type="button" className="primary" disabled={busy || modelOffline || preview.budget.status === 'exceeded'}
                onClick={onApprove}>Approve summary generation</button>
            </>}
          </div>
        )}
      </>}
    </section>
  );
}
