import { useState } from 'react';
import type { BibleCategory, BibleChanges, BibleEntry, BibleSeed, BibleSummary, ChapterSummary, LoreFact, NewBibleEntry } from './api';

const categories: Record<BibleCategory, string> = {
  character: 'Character',
  location: 'Location',
  relationship: 'Relationship',
  lore: 'Lore',
};

export function categoryLabel(category: BibleSummary['category']) {
  return category ? categories[category] : 'Other';
}

export function matchesBible(entry: BibleSummary, search: string) {
  const normalize = (text: string) => text.normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' ');
  const query = normalize(search);
  return !query || [entry.title, ...entry.aliases].some(name => normalize(name).includes(query));
}

export function LoreEvidence({ facts }: { facts: LoreFact[] }) {
  return (
    <details className="lore-evidence">
      <summary>View manuscript evidence</summary>
      <dl>
        {facts.map(({ fact, evidence }, index) => (
          <div key={index}>
            <dt>{fact}</dt>
            <dd><blockquote>{evidence}</blockquote></dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

export function BibleEditor({ entry, seed, chapters, busy, matches, clearMatches, onCreate, onSave, onCancel }: {
  entry?: BibleEntry;
  seed?: BibleSeed;
  chapters: ChapterSummary[];
  busy: boolean;
  matches: BibleSummary[];
  clearMatches: () => void;
  onCreate: (data: NewBibleEntry) => void;
  onSave: (data: BibleChanges) => void;
  onCancel: () => void;
}) {
  const originalBody = entry?.body.replace(/\r\n?/g, '\n') ?? '';
  const originalAliases = entry?.aliases.join('\n') ?? '';
  const [category, setCategory] = useState<BibleCategory>(seed?.category ?? 'character');
  const [title, setTitle] = useState(entry?.has_title ? entry.title : seed?.title ?? '');
  const [body, setBody] = useState(seed?.body ?? originalBody);
  const [aliases, setAliases] = useState(originalAliases);
  const [status, setStatus] = useState(entry?.status ?? '');
  const [after, setAfter] = useState(entry?.available_after ?? seed?.available_after ?? '');
  const unknownChapter = after && !chapters.some(chapter => chapter.id === after);
  const earliestChapter = seed ? chapters.findIndex(chapter => chapter.id === seed.available_after) : 0;

  function submit(confirm: boolean) {
    const names = aliases.split('\n').map(name => name.trim()).filter(Boolean);
    if (!entry) {
      onCreate({
        category, title: title.trim(), body, aliases: names, available_after: after || null,
        confirmed_duplicates: confirm ? matches.map(match => match.path) : [],
        record_suggestion: seed?.recordSuggestion,
      });
      return;
    }
    const changes: BibleChanges = {};
    if (title.trim() !== (entry.has_title ? entry.title : '')) changes.title = title.trim();
    if (body !== originalBody) {
      changes.body = entry.body.includes('\r\n') && !entry.body.replaceAll('\r\n', '').includes('\n')
        ? body.replaceAll('\n', '\r\n') : body;
    }
    if (aliases !== originalAliases) changes.aliases = names;
    if (status !== entry.status && (status === 'draft' || status === 'canon')) changes.status = status;
    if (after !== (entry.available_after ?? '')) changes.available_after = after || null;
    onSave(changes);
  }

  return (
    <form className="chapter-editor bible-editor" onSubmit={event => { event.preventDefault(); submit(false); }}>
      <h1>{entry ? 'Edit entry' : seed?.updateTitle ? 'Review dated Story Bible addition' : 'New Story Bible entry'}</h1>
      <fieldset disabled={busy}>
        {seed?.updateTitle ? <p className="hint">Dated lore linked to {seed.updateTitle}.</p>
          : entry ? <p className="hint">{categoryLabel(entry.category)}</p> : <>
          <label htmlFor="bible-category">Category</label>
          <select id="bible-category" value={category} onChange={event => {
            setCategory(event.target.value as BibleCategory);
            clearMatches();
          }}>
            {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </>}
        <label htmlFor="bible-title">Title</label>
        <input id="bible-title" maxLength={240} required={!entry || entry.has_title}
          placeholder={entry?.has_title === false ? entry.title : undefined}
          value={title} onChange={event => { setTitle(event.target.value); clearMatches(); }} />
        <label htmlFor="bible-body">Content (Markdown)</label>
        <textarea id="bible-body" rows={12} required={!entry}
          value={body} onChange={event => { setBody(event.target.value); clearMatches(); }} />
        {seed && <LoreEvidence facts={seed.sourceFacts} />}
        {entry && <>
          <label htmlFor="bible-status">Status</label>
          <select id="bible-status" value={status} onChange={event => setStatus(event.target.value)}>
            {entry.status !== 'draft' && entry.status !== 'canon' &&
              <option value={entry.status ?? ''}>{entry.status || 'Untagged'}</option>}
            <option value="draft">Draft</option>
            <option value="canon">Canon</option>
          </select>
        </>}
        <div className="bible-fields">
          <label htmlFor="bible-after">Available after</label>
          <select id="bible-after" value={after} onChange={event => setAfter(event.target.value)}>
            {!seed && <option value="">From the beginning</option>}
            {unknownChapter && <option value={after}>{after} (missing chapter)</option>}
            {chapters.map((chapter, index) => (
              <option key={chapter.id} value={chapter.id} disabled={index < earliestChapter}>
                {index + 1}. {chapter.title}
              </option>
            ))}
          </select>
          <label htmlFor="bible-aliases">Aliases (one per line)</label>
          <textarea id="bible-aliases" rows={3} value={aliases}
            onChange={event => { setAliases(event.target.value); clearMatches(); }} />
        </div>
        {matches.length > 0 && (
          <div className="notice" role="status">
            <p>Possible duplicate entries share this title or alias.</p>
            <ul>
              {matches.map(match => (
                <li key={match.path}>
                  {match.title} · {categoryLabel(match.category)}
                  <small>{match.path}</small>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="actions">
          {matches.length ? <button type="button" className="primary" onClick={() => submit(true)}>Create anyway</button> :
            <button className="primary" type="submit" disabled={!entry && (!title.trim() || !body.trim())}>
              {entry ? 'Save entry' : 'Create draft entry'}
            </button>}
          <button type="button" onClick={onCancel}>Cancel</button>
        </div>
      </fieldset>
    </form>
  );
}
