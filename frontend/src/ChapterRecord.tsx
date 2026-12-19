import type { ReactNode } from 'react';
import type { ChapterRecord, LoreSuggestion, Preview } from './api';
import { categoryLabel } from './StoryBible';

export function ChapterRecordView({ record, edit, preview, model, busy, canPrepare, modelOffline, proseWords,
  onModelChange, onPrepare, onApprove, onBack, onEdit, onSave, onCancelEdit, onUseSuggestion, renderMarkdown, renderPreview }: {
  record: ChapterRecord | null;
  edit: string | null;
  preview: Preview | null;
  model: string;
  busy: boolean;
  canPrepare: boolean;
  modelOffline: boolean;
  proseWords: number;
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
  const summary = record?.summary;
  return (
    <section className="chapter-editor chapter-record" aria-labelledby="chapter-record-title">
      <h2 id="chapter-record-title">Chapter record</h2>
      {edit !== null ? (
        <form onSubmit={event => { event.preventDefault(); onSave(); }}>
          <fieldset disabled={busy}>
            <label htmlFor="recap-edit">Summary Markdown</label>
            <textarea id="recap-edit" rows={12} value={edit} required onChange={event => onEdit(event.target.value)} />
            <div className="actions">
              <button className="primary" type="submit" disabled={!edit.trim()}>Save summary</button>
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
            Edit summary
          </button>}
        </div>
        {summary && renderMarkdown(summary.body)}
        {record?.suggestions_issue && <p className="notice">{record.suggestions_issue}</p>}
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
        {record && (
          <div className="record-generation">
            {!proseWords && <p className="hint">Save some manuscript prose before generating a summary.</p>}
            <label htmlFor="record-model">Summary model</label>
            <input id="record-model" list="models" value={model} autoComplete="off" disabled={busy}
              onChange={event => onModelChange(event.target.value)} />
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
