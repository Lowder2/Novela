import { useEffect, useState } from 'react';
import { api, errorMessage, put, type BibleEntry, type ChapterSummary, type LibraryEntry, type ProfileChoice } from './api';
import { TextProfileAnalysis } from './ProfileAnalysis';
import { VisualReferences } from './VisualReferences';

type Visibility = 'private' | 'selected' | 'eligible';
type Section = 'appearance' | 'personality';
export type Attribute = { id: string; group: string; label: string; value: string; visibility: Visibility; section: Section };
type Outfit = { id: string; name: string; description: string; visibility: 'private' | 'selected'; available_after: string | null };
type Change = { field_id: string; after_chapter: string; value: string };
export type Profile = { fields: Attribute[]; outfits: Outfit[]; changes: Change[] };
export type ProfileDetails = { sha256: string; profile_version: number | null; profile: Profile | null; writing_reference: string;
  reference_approved: boolean; original: string; groups: Record<string, string[]>; suggestions?: Suggestion[] };
type Suggestion = Pick<Attribute, 'group' | 'label' | 'section' | 'value'> & { start: number; end: number; excerpt: string };
const profileEndpoint = (path: string) => '/character-profile/' + path.split('/').map(encodeURIComponent).join('/');
const visibility: Record<Visibility, string> = {
  private: 'Private', selected: 'Only when selected', eligible: 'Eligible for writing reference',
};
const isPersonality = (group: string) => group.startsWith('Personality');
const empty: Profile = { fields: [], outfits: [], changes: [] };
const id = () => crypto.randomUUID();
const sensitive = (group: string, label: string) => group === 'Adult anatomy' || label === 'Measurements';

export function ProfileContextChoices({ file, choice, onChange }: {
  file: Pick<LibraryEntry, 'path' | 'profile_context'>; choice?: ProfileChoice; onChange: (choice: ProfileChoice) => void;
}) {
  const context = file.profile_context;
  if (!context) return null;
  const current = choice ?? { path: file.path, fields: [], outfit: null };
  return <details className="optional">
    <summary>Character details · about {context.estimated_tokens} tokens before extras</summary>
    {context.text && <pre className="bible-source-text">{context.text}</pre>}
    {Object.entries(context.fields).map(([key, label]) => <label key={key} className="context-choice">
      <input type="checkbox" checked={current.fields.includes(key)} onChange={event => onChange({
        ...current, fields: event.target.checked ? [...current.fields, key] : current.fields.filter(field => field !== key),
      })} />{label}
    </label>)}
    {Object.keys(context.outfits).length > 0 && <label>Outfit for this request <select value={current.outfit ?? ''}
      onChange={event => onChange({ ...current, outfit: event.target.value || null })}>
      <option value="">No outfit</option>
      {Object.entries(context.outfits).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select></label>}
  </details>;
}

export function CharacterProfile({ entry, workspaceId, completionSettingsKey, chapters, onSave }: {
  entry: BibleEntry; workspaceId: string; completionSettingsKey: string; chapters: ChapterSummary[]; onSave: () => Promise<void>;
}) {
  const [details, setDetails] = useState<ProfileDetails>();
  const [profile, setProfile] = useState<Profile>(empty);
  const [reference, setReference] = useState('');
  const [approve, setApprove] = useState(false);
  const [tab, setTab] = useState('Overview');
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  const [notice, setNotice] = useState('');
  const [customGroup, setCustomGroup] = useState('');
  const [customLabel, setCustomLabel] = useState('');
  const dirty = details && (JSON.stringify(details.profile ?? empty) !== JSON.stringify(profile) ||
    details.writing_reference !== reference);
  const section: Section = tab === 'Personality' ? 'personality' : 'appearance';
  const grouped = Object.entries(details?.groups ?? {}).filter(([group]) => isPersonality(group) === (section === 'personality'));
  const custom = profile.fields.filter(item => item.section === section &&
    !grouped.some(([group, labels]) => group === item.group && labels.includes(item.label)));
  const chapterOptions = chapters.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>);

  function receive(result: ProfileDetails) {
    setDetails(previous => ({ ...result, suggestions: result.suggestions ?? previous?.suggestions }));
    setProfile(result.profile ?? empty);
    setReference(result.writing_reference);
    setApprove(false);
  }
  useEffect(() => {
    let current = true;
    api<ProfileDetails>(profileEndpoint(entry.path), undefined, workspaceId)
      .then(result => { if (current) receive(result); })
      .catch(error => { if (current) setIssue(errorMessage(error)); });
    return () => { current = false; };
  }, [entry.path, entry.sha256, workspaceId]);

  function add(group: string, label: string, value = '', target = section, provenance?: object) {
    setProfile(previous => ({ ...previous, fields: [...previous.fields,
      { id: id(), group, label, value, section: target, ...(provenance ? { provenance } : {}),
        visibility: provenance || sensitive(group, label) ? 'selected' : 'eligible' }] }));
    setApprove(false);
  }
  function update(item: Attribute) {
    setProfile(previous => ({ ...previous, fields: previous.fields.map(field => field.id === item.id ? item : field) }));
    setApprove(false);
  }
  function fieldEditor(field: Attribute, custom = false) {
    return <div className="optional" key={field.id}>
      {custom && <>
        <label>Group <input value={field.group} onChange={event => update({ ...field, group: event.target.value })} /></label>
        <label>Label <input value={field.label} onChange={event => update({ ...field, label: event.target.value })} /></label>
      </>}
      <label>{field.label}<textarea rows={3} value={field.value}
        onChange={event => update({ ...field, value: event.target.value })} /></label>
      <label>Visibility <select value={field.visibility}
        onChange={event => update({ ...field, visibility: event.target.value as Visibility })}>
        {Object.entries(visibility).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
      </select></label>
      <button onClick={() => {
        setProfile({ ...profile, fields: profile.fields.filter(item => item.id !== field.id),
          changes: profile.changes.filter(item => item.field_id !== field.id) });
        setApprove(false);
      }}>Remove {field.label}</button>
    </div>;
  }
  async function save() {
    if (!details) return;
    setBusy(true); setIssue(''); setNotice('');
    try {
      const stored = await put<ProfileDetails>('/character-profile', {
        path: entry.path, sha256: details.sha256, profile: { ...profile,
          fields: profile.fields.filter(field => field.value.trim() || profile.changes.some(change => change.field_id === field.id)) },
        writing_reference: reference, approve_reference: approve,
      }, workspaceId);
      receive(stored);
      await onSave();
      setNotice(stored.reference_approved ? 'Profile and writing reference saved.' : 'Profile saved. The writing reference awaits review.');
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }
  if (!details) return <p className="hint" role={issue ? 'alert' : undefined}>{issue || 'Opening character profile…'}</p>;

  return <section className="character-profile optional" aria-labelledby="character-profile-title">
    <h2 id="character-profile-title">Character profile</h2>
    {issue && <p role="alert" className="notice">{issue}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    <fieldset disabled={busy}>
      <div className="actions" aria-label="Character profile sections">
        {['Overview', 'Appearance', 'Personality', 'Outfits and changes', 'Writing reference', 'Original'].map(name =>
          <button key={name} aria-pressed={tab === name} onClick={() => setTab(name)}>{name}</button>)}
      </div>
      {tab === 'Overview' && <>
        <p>{details.profile ? 'Structured profile' : 'Legacy Markdown entry'}</p>
        <p className="hint">{details.profile ? (details.reference_approved && !dirty
          ? 'Compact writing reference approved.' : 'Review the writing reference before selecting this character for generation.')
          : 'Saving a profile preserves the original Markdown and enables field-by-field context.'}</p>
        <p className="hint">Edits to unrelated manuscript prose remain under your control.</p>
      </>}
      {(tab === 'Appearance' || tab === 'Personality') && <>
        {grouped.map(([group, labels]) => <details key={group} className="optional">
          <summary>{group}</summary>
          {labels.map(label => {
            const field = profile.fields.find(item => item.group === group && item.label === label);
            return field ? fieldEditor(field) : <button key={label} onClick={() => add(group, label)}>Add {label}</button>;
          })}
        </details>)}
        <details className="optional"><summary>Custom fields</summary>
          {custom.map(field => fieldEditor(field, true))}
          <label>Group <input value={customGroup} onChange={event => setCustomGroup(event.target.value)} /></label>
          <label>Label <input value={customLabel} onChange={event => setCustomLabel(event.target.value)} /></label>
          <button disabled={!customGroup.trim() || !customLabel.trim()} onClick={() => {
            add(customGroup.trim(), customLabel.trim()); setCustomGroup(''); setCustomLabel('');
          }}>Add custom field</button>
        </details>
      </>}
      {tab === 'Outfits and changes' && <>
        <h3>Outfit variants</h3>
        {profile.outfits.map((item, index) => {
          function edit(values: Partial<Outfit>) {
            setProfile({ ...profile, outfits: profile.outfits.map((value, position) => position === index ? { ...value, ...values } : value) });
            setApprove(false);
          }
          return <details className="optional" key={item.id} open>
            <summary>{item.name || 'New outfit'}</summary>
            <label>Outfit name <input value={item.name} onChange={event => edit({ name: event.target.value })} /></label>
            <label>Description <textarea rows={3} value={item.description}
              onChange={event => edit({ description: event.target.value })} /></label>
            <label>Outfit visibility <select value={item.visibility}
              onChange={event => edit({ visibility: event.target.value as Outfit['visibility'] })}>
              <option value="selected">Only when selected</option><option value="private">Private</option>
            </select></label>
            <label>Available after <select value={item.available_after ?? ''}
              onChange={event => edit({ available_after: event.target.value || null })}>
              <option value="">From the beginning</option>{chapterOptions}
            </select></label>
            <button onClick={() => { setProfile({ ...profile, outfits: profile.outfits.filter(value => value.id !== item.id) });
              setApprove(false); }}>Remove outfit</button>
          </details>;
        })}
        <button onClick={() => { setProfile({ ...profile, outfits: [...profile.outfits,
          { id: id(), name: '', description: '', visibility: 'selected', available_after: null }] }); setApprove(false); }}>Add outfit</button>
        <h3>Timeline changes</h3>
        {profile.changes.map((item, index) => {
          function edit(values: Partial<Change>) {
            setProfile({ ...profile, changes: profile.changes.map((value, position) => position === index ? { ...value, ...values } : value) });
            setApprove(false);
          }
          return <div className="optional" key={index}>
            <label>Field <select value={item.field_id} onChange={event => edit({ field_id: event.target.value })}>
              {profile.fields.map(field => <option key={field.id} value={field.id}>{field.group} · {field.label}</option>)}
            </select></label>
            <label>After chapter <select value={item.after_chapter} onChange={event => edit({ after_chapter: event.target.value })}>
              {chapterOptions}
            </select></label>
            <label>Changed value <textarea rows={3} value={item.value} onChange={event => edit({ value: event.target.value })} /></label>
            <button onClick={() => { setProfile({ ...profile, changes: profile.changes.filter((_, position) => position !== index) });
              setApprove(false); }}>Remove timeline change</button>
          </div>;
        })}
        <button disabled={!profile.fields.length || !chapters.length} onClick={() => {
          setProfile({ ...profile, changes: [...profile.changes, { field_id: profile.fields[0].id,
            after_chapter: chapters[0].id, value: '' }] }); setApprove(false);
        }}>Add timeline change</button>
      </>}
      {tab === 'Writing reference' && <>
        <label>Optional compact reference (Markdown)
          <textarea rows={5} value={reference} onChange={event => { setReference(event.target.value); setApprove(false); }} />
        </label>
        <h3>Eligible fields</h3>
        <pre className="bible-source-text">{profile.fields.filter(item => item.visibility === 'eligible' && item.value.trim())
          .map(item => (item.section === 'appearance' ? 'Appearance' : 'Personality') + ' · ' + item.label + ': ' + item.value).join('\n')}</pre>
        <label className="context-choice"><input type="checkbox" checked={approve} onChange={event => setApprove(event.target.checked)} />
          Approve this writing reference and eligible fields when saving
        </label>
      </>}
      {tab === 'Original' && <>
        <pre className="bible-source-text">{details.original}</pre>
        <TextProfileAnalysis path={entry.path} original={details.original} chapters={chapters} workspaceId={workspaceId}
          completionSettingsKey={completionSettingsKey}
          onUse={item => add(item.group, item.field, item.value, isPersonality(item.group) ? 'personality' : 'appearance', item)} />
        {(details.suggestions ?? []).map(suggestion => <details className="optional" key={suggestion.start}>
          <summary>{suggestion.group} · {suggestion.label}</summary>
          <div className="bible-comparison"><pre className="bible-source-text">{suggestion.excerpt}</pre>
            <pre className="bible-source-text">{suggestion.value}</pre></div>
          <button onClick={() => {
            const existing = profile.fields.find(item => item.group === suggestion.group && item.label === suggestion.label);
            if (existing) update({ ...existing, value: suggestion.value });
            else add(suggestion.group, suggestion.label, suggestion.value, suggestion.section);
          }}>Use proposed field</button>
        </details>)}
      </>}
      <div className="actions"><button className="primary" disabled={!dirty && !approve} onClick={() => void save()}>
        {details.profile ? 'Save profile' : 'Convert and save profile'}</button></div>
    </fieldset>
    <VisualReferences path={entry.path} workspaceId={workspaceId} completionSettingsKey={completionSettingsKey} profile={details.profile}
      canAdopt={!!details.profile && !dirty && !busy} onAdopt={async result => { receive(result); await onSave(); }} />
  </section>;
}
