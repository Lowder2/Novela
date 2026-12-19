import type { ContextSuggestion, LibraryEntry, PreviousSummary, ProfileChoice } from './api';
import { ProfileContextChoices } from './CharacterProfile';

export function contextTitle(entry: LibraryEntry | undefined, path: string) {
  if (entry?.bible) return entry.bible.title;
  if (entry?.summary) return entry.summary.title + ' summary';
  return path;
}

export function DraftContext({ files, previous, enabled, selected, suggestions, suggestionIssue, disabled,
  profiles, onProfile, onPreference, onToggle, onRefresh, onUpdate }: {
  files: LibraryEntry[];
  previous: PreviousSummary | null;
  enabled: boolean;
  selected: string[];
  suggestions: ContextSuggestion[];
  suggestionIssue: string;
  disabled: boolean;
  profiles: Record<string, ProfileChoice>;
  onProfile: (choice: ProfileChoice) => void;
  onPreference: (enabled: boolean) => void;
  onToggle: (path: string, included: boolean) => void;
  onRefresh: () => void;
  onUpdate: (chapterId: string) => void;
}) {
  const availableSummaries = files.filter(file => file.summary && !file.issue && !selected.includes(file.path));
  const availableSuggestions = suggestions.filter(suggestion => !selected.includes(suggestion.path));
  return (
    <section className="context draft-context" aria-labelledby="draft-context-title">
      <h3 id="draft-context-title">Chapter context</h3>
      <fieldset disabled={disabled}>
        <label className="context-choice">
          <input type="checkbox" checked={enabled} onChange={event => onPreference(event.target.checked)} />
          Use previous chapter summary
        </label>
        {enabled && (!previous ? <p className="hint">This chapter has no earlier timeline chapter.</p> : previous.issue ? (
          <div className="notice">
            <p>Previous recap unavailable for {previous.title}. You can preview without it.</p>
            <small>{previous.issue}</small>
            {previous.can_update &&
              <button type="button" onClick={() => onUpdate(previous.chapter_id)}>Open previous chapter record</button>}
          </div>
        ) : null)}
        {selected.length > 0 ? <ul className="sources">
          {selected.map(path => {
            const file = files.find(item => item.path === path);
            return (
              <li key={path}>
                <label className="context-choice">
                  <input type="checkbox" checked onChange={() => onToggle(path, false)} />
                  {contextTitle(file, path)}
                </label>
                {file?.summary?.estimated_tokens != null && <small>≈ {file.summary.estimated_tokens.toLocaleString()} tokens</small>}
                {file?.issue && <small>{file.issue}</small>}
                {file?.warnings.map(warning => <small key={warning}>{warning}</small>)}
                {file?.profile_context && <ProfileContextChoices file={file} choice={profiles[path]} onChange={onProfile} />}
                {!file && <small>Source is missing from this workspace.</small>}
              </li>
            );
          })}
        </ul> : <p className="hint">No chapter references selected.</p>}
        {availableSummaries.length > 0 && <details className="optional">
          <summary>Choose an earlier summary</summary>
          <ul className="sources">{availableSummaries.map(file => (
            <li key={file.path}>
              <label className="context-choice">
                <input type="checkbox" checked={false} onChange={() => onToggle(file.path, true)} />
                {contextTitle(file, file.path)}
              </label>
              {file.summary?.estimated_tokens != null && <small>≈ {file.summary.estimated_tokens.toLocaleString()} tokens</small>}
            </li>
          ))}</ul>
        </details>}
        {availableSuggestions.length > 0 && <details className="optional" open>
          <summary>Suggested Story Bible entries</summary>
          <ul className="sources">{availableSuggestions.map(suggestion => (
            <li key={suggestion.path}>
              <label className="context-choice">
                <input type="checkbox" checked={false} onChange={() => onToggle(suggestion.path, true)} />
                {suggestion.title}
              </label>
              <small>Matched {suggestion.matched_names.join(', ')}</small>
            </li>
          ))}</ul>
        </details>}
        {suggestionIssue && <p className="hint">{suggestionIssue}</p>}
        <button type="button" onClick={onRefresh}>Refresh context choices</button>
      </fieldset>
    </section>
  );
}
