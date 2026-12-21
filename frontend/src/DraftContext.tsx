import type { ReactNode } from 'react';
import type { ChapterSummary, ContextSuggestion, LibraryEntry, PreviousSummary, ProfileChoice } from './api';
import { ProfileContextChoices } from './CharacterProfile';

export function contextTitle(entry: LibraryEntry | undefined, path: string) {
  if (entry?.bible) return entry.bible.title;
  if (entry?.summary) return entry.summary.title + ' summary';
  return path;
}

export function DraftContext({ files, previous, enabled, selected, suggestions, suggestionIssue, disabled,
  profiles, onProfile, onPreference, onToggle, onRefresh, onUpdate, destination, insertion, contextIssue, children }: {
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
  destination: string;
  insertion?: { position: number; chapters: ChapterSummary[]; onPosition: (position: number) => void };
  contextIssue?: string;
  children?: ReactNode;
}) {
  const available = files.filter(file => !file.issue && !selected.includes(file.path)
    && (file.bible || file.path === 'memory/shared.md' || file.path.startsWith('chapters/')));
  const availableSuggestions = suggestions.filter(suggestion => !selected.includes(suggestion.path));
  return (
    <section className="context draft-context" aria-labelledby="draft-context-title">
      <h3 id="draft-context-title">Chapter context</h3>
      <div className="writing-destination">
        <small>Writing destination</small>
        <strong>{destination}</strong>
        {insertion && <span className="hint">New chapter</span>}
      </div>
      {insertion && <label>Insert after
        <select disabled={disabled} value={insertion.position} onChange={event => insertion.onPosition(Number(event.target.value))}>
          <option value={0}>Before the first chapter</option>
          {insertion.chapters.map((chapter, index) => <option key={chapter.id} value={index + 1}>
            {chapter.title}{index === insertion.chapters.length - 1 ? ' (end of novel)' : ''}
          </option>)}
        </select>
      </label>}
      {contextIssue && <p className="notice" role="status">{contextIssue}</p>}
      <fieldset disabled={disabled}>
        <label className="context-choice">
          <input type="checkbox" checked={enabled} onChange={event => onPreference(event.target.checked)} />
          Use previous chapter summary
        </label>
        {!contextIssue && (!previous ? <p className="hint">This destination has no earlier timeline chapter.</p> : previous.issue ? (
          <div className="notice">
            <p>Previous recap unavailable for {previous.title}. You can preview without it.</p>
            <small>{previous.issue}</small>
            {previous.can_update &&
              <button type="button" onClick={() => onUpdate(previous.chapter_id)}>Open previous chapter record</button>}
          </div>
        ) : !selected.includes(previous.path) ? <p className="hint">Available previous summary · {previous.title}</p> : null)}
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
                {path === previous?.path && <small>Previous chapter summary</small>}
                {file?.issue && <small>{file.issue}</small>}
                {file?.warnings.map(warning => <small key={warning}>{warning}</small>)}
                {file?.profile_context && <ProfileContextChoices file={file} choice={profiles[path]} onChange={onProfile} />}
                {!file && <small>Source is missing from this workspace.</small>}
              </li>
            );
          })}
        </ul> : <p className="hint">No chapter references selected.</p>}
        {available.length > 0 && <details className="optional">
          <summary>Add chapter or Story Bible references</summary>
          <ul className="sources">{available.map(file => (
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
        {children}
      </fieldset>
      <button type="button" disabled={disabled} onClick={onRefresh}>Refresh context choices</button>
    </section>
  );
}
