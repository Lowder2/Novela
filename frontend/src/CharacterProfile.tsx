import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  api, errorMessage, put, type BibleEntry, type BibleSummary, type ChapterSummary, type LibraryEntry,
  type LoreFact, type Model, type ProfileChoice, type ProfileSection,
} from './api';
import { CharacterHistoryEditor, type CharacterHistory, type HistoryDetails } from './CharacterHistory';
import { ProfileProposal } from './ChapterRecord';
import { ProfileAttributes } from './ProfileAttributes';
import { TextProfileAnalysis } from './ProfileAnalysis';
import { VisualReferences } from './VisualReferences';

type Visibility = 'private' | 'selected' | 'eligible';
type Section = ProfileSection;
export type Attribute = { id: string; group: string; label: string; value: string; visibility: Visibility; section: Section;
  provenance?: object; available_after?: string | null; locked?: boolean };
type Outfit = { id: string; name: string; description: string; visibility: 'private' | 'selected'; available_after: string | null };
type Change = { field_id: string; after_chapter: string; value: string };
export type Profile = { fields: Attribute[]; outfits: Outfit[]; changes: Change[] };
export type ProfileDetails = HistoryDetails & { sha256: string; profile_version: number | null; profile: Profile | null; writing_reference: string;
  reference_approved: boolean; original: string; groups: Record<string, string[]>; suggestions?: Suggestion[];
  chapter_profile_review?: { summary_sha256: string; source_body_sha256: string; stale: boolean; facts: LoreFact[] } };
type Suggestion = Pick<Attribute, 'group' | 'label' | 'section' | 'value'> & { start: number; end: number; excerpt: string };
const profileEndpoint = (path: string) => '/character-profile/' + path.split('/').map(encodeURIComponent).join('/');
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
      <option value="">Use chapter outfit</option>
      {Object.entries(context.outfits).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select></label>}
  </details>;
}

const emptyHistory: CharacterHistory = { changes: [], notes: [] };

export function CharacterProfile({ entry, workspaceId, completionSettingsKey, chapters, chapterId, renderMarkdown,
  onOpenEntry, onSave, onEditingChange, models, preferredModel }: {
  entry: BibleEntry; workspaceId: string; completionSettingsKey: string; chapters: ChapterSummary[];
  chapterId: string; renderMarkdown: (text: string) => ReactNode; onOpenEntry: (entry: BibleSummary) => void; onSave: () => Promise<void>;
  onEditingChange: (editing: boolean) => void;
  models: Model[] | null; preferredModel: string;
}) {
  const [details, setDetails] = useState<ProfileDetails>();
  const [profile, setProfile] = useState<Profile>(empty);
  const [history, setHistory] = useState<CharacterHistory>(emptyHistory);
  const [reference, setReference] = useState('');
  const [approve, setApprove] = useState(false);
  const [tab, setTab] = useState<'Profile' | 'Chapter state' | 'Reference notes'>('Profile');
  const [profileView, setProfileView] = useState<'Appearance' | 'Personality' | 'Writing reference' | 'Original'>('Appearance');
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  const [notice, setNotice] = useState('');
  const [stagedFacts, setStagedFacts] = useState<number[]>([]);
  const [requestedField, setRequestedField] = useState<{ id: string }>();
  const [visualOpened, setVisualOpened] = useState(false);
  const [visualVisible, setVisualVisible] = useState(false);
  const visualPanel = useRef<HTMLDivElement>(null);
  const profileDirty = details && (JSON.stringify(details.profile ?? empty) !== JSON.stringify(profile) ||
    details.writing_reference !== reference);
  const historyDirty = !!details && JSON.stringify(details.history) !== JSON.stringify(history);
  const dirty = profileDirty || historyDirty;
  const section: Section = profileView === 'Personality' ? 'personality' : 'appearance';
  const suggestions = Object.fromEntries(Object.entries(details?.groups ?? {})
    .filter(([group]) => isPersonality(group) === (section === 'personality')));
  const invalidAttribute = profile.fields.some(field => !field.label.trim() || !field.group.trim() || !field.value.trim());
  const chapterOptions = chapters.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>);

  useEffect(() => {
    onEditingChange(!!dirty || approve || busy);
    return () => onEditingChange(false);
  }, [dirty, approve, busy, onEditingChange]);
  useEffect(() => {
    if (visualVisible) visualPanel.current?.querySelector('h3')?.focus();
  }, [visualVisible]);

  function receive(result: ProfileDetails) {
    setDetails(previous => ({ ...result, suggestions: result.suggestions ?? previous?.suggestions }));
    setProfile(result.profile ?? empty);
    if (result.history) setHistory(result.history);
    setReference(result.writing_reference);
    setApprove(false);
    setStagedFacts([]);
    setRequestedField(undefined);
  }
  useEffect(() => {
    let current = true;
    api<ProfileDetails>(profileEndpoint(entry.path) + '?chapter_id=' + encodeURIComponent(chapterId), undefined, workspaceId)
      .then(result => { if (current) receive(result); })
      .catch(error => { if (current) setIssue(errorMessage(error)); });
    return () => { current = false; };
  }, [entry.path, entry.sha256, workspaceId, chapterId]);

  function add(group: string, label: string, value: string, target: Section, provenance?: object) {
    setProfile(previous => ({ ...previous, fields: [...previous.fields,
      { id: id(), group, label, value, section: target, ...(provenance ? { provenance } : {}),
        visibility: provenance || sensitive(group, label) ? 'selected' : 'eligible' }] }));
    setApprove(false);
  }
  function update(item: Attribute) {
    setProfile(previous => ({ ...previous, fields: previous.fields.map(field => field.id === item.id ? item : field) }));
    setApprove(false);
  }
  const chapterReview = details?.chapter_profile_review;
  function useChapterAttribute(fact: LoreFact) {
    const { index, section, group, label } = fact;
    if (!chapterReview || chapterReview.stale || index === undefined || !section || !group || !label ||
        fact.destination !== 'profile' || fact.field_id || fact.match_ambiguous) return;
    const provenance = {
      chapter_id: chapterId, evidence: fact.evidence, source_body_sha256: chapterReview.source_body_sha256,
    };
    add(group, label, fact.fact, section, provenance);
    setStagedFacts(previous => [...previous, index]);
    setProfileView(section === 'appearance' ? 'Appearance' : 'Personality');
  }
  function removeAttribute(id: string) {
    setProfile(previous => ({ ...previous, fields: previous.fields.filter(item => item.id !== id),
      changes: previous.changes.filter(change => change.field_id !== id) }));
    setApprove(false);
  }
  function moveAttribute(id: string, neighborId: string) {
    setProfile(previous => {
      const first = previous.fields.findIndex(field => field.id === id);
      const second = previous.fields.findIndex(field => field.id === neighborId);
      const fields = [...previous.fields];
      [fields[first], fields[second]] = [fields[second], fields[first]];
      return { ...previous, fields };
    });
    setApprove(false);
  }
  async function save() {
    if (!details || invalidAttribute) return;
    setBusy(true); setIssue(''); setNotice('');
    try {
      const stored = await put<ProfileDetails>('/character-profile', {
        path: entry.path, sha256: details.sha256, chapter_id: chapterId,
        profile: profileDirty || approve ? profile : null,
        ...(historyDirty ? { history } : {}),
        ...(stagedFacts.length ? { chapter_review_sha256: chapterReview?.summary_sha256 } : {}),
        writing_reference: reference, approve_reference: approve,
      }, workspaceId);
      receive(stored);
      await onSave();
      setNotice(profileDirty && !stored.reference_approved
        ? 'Character saved. Review the compact writing reference to use it in requests.' : 'Character saved.');
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }
  if (!details) return <p className="hint" role={issue ? 'alert' : undefined}>{issue || 'Opening character profile…'}</p>;

  return <section className="character-profile optional" aria-labelledby="character-profile-title">
    <h2 id="character-profile-title">Character profile</h2>
    {issue && <p role="alert" className="notice">{issue}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    <fieldset disabled={busy}>
      <div className="actions character-tabs" aria-label="Character sections">
        {(['Profile', 'Chapter state', 'Reference notes'] as const).map(name =>
          <button key={name} type="button" aria-pressed={tab === name} onClick={() => setTab(name)}>{name}</button>)}
      </div>
      {tab !== 'Profile' && <CharacterHistoryEditor mode={tab} details={details} history={history} chapters={chapters}
        chapterId={chapterId} outfits={profile.outfits} onChange={setHistory} onOpenEntry={onOpenEntry} />}
      {tab === 'Profile' && <>
        <p className="hint">{details.profile ? (details.reference_approved && !profileDirty
          ? 'Compact writing reference approved.' : 'Review the compact writing reference before selecting this character for generation.')
          : 'Legacy Markdown entry. Converting the profile preserves its original text.'}</p>
        {chapterReview && <details className="optional" open>
          <summary>Finish Chapter profile proposals</summary>
          {chapterReview.stale && <p className="notice">The chapter or Story Bible changed. Regenerate the chapter record to use these proposals.</p>}
          {chapterReview.facts.map(fact => {
            const field = profile.fields.find(item => item.id === fact.field_id);
            const savedField = details.profile?.fields.find(item => item.id === fact.field_id);
            const staged = fact.index !== undefined && stagedFacts.includes(fact.index);
            const canAdd = fact.destination === 'profile' && !fact.field_id && !fact.match_ambiguous
              && !!fact.section && !!fact.group && !!fact.label;
            return <ProfileProposal key={fact.index} fact={fact} savedValue={savedField?.value} renderMarkdown={renderMarkdown}>
              {staged && <p className="hint">Added to your edits. Save the character to keep this change.</p>}
              {!staged && canAdd && <button type="button" disabled={chapterReview.stale}
                onClick={() => useChapterAttribute(fact)}>Add proposed attribute</button>}
              {field && !fact.match_ambiguous && <button type="button" onClick={() => {
                setProfileView(field.section === 'appearance' ? 'Appearance' : 'Personality');
                setRequestedField({ id: field.id });
              }}>Edit {field.label} manually</button>}
            </ProfileProposal>;
          })}
        </details>}
        <div className="actions" aria-label="Profile views">
          {(['Appearance', 'Personality', 'Writing reference', 'Original'] as const).map(name =>
            <button key={name} type="button" aria-pressed={profileView === name} onClick={() => setProfileView(name)}>{name}</button>)}
        </div>
      </>}
      {tab === 'Profile' && (profileView === 'Appearance' || profileView === 'Personality') &&
        <ProfileAttributes key={section} title={profileView} attributes={profile.fields.filter(field => field.section === section)}
          allAttributes={profile.fields} suggestions={suggestions} renderMarkdown={renderMarkdown}
          availabilityChapters={chapters.filter(chapter => chapter.canon_status === 'canonical')}
          requestedField={requestedField}
          headingAction={profileView === 'Appearance' && <button type="button" aria-expanded={visualVisible}
            aria-controls={visualOpened ? 'character-visual-analysis' : undefined} onClick={() => {
              setVisualOpened(true);
              setVisualVisible(visible => !visible);
            }}>Analyze image</button>}
          historicalFields={new Set(profile.changes.map(change => change.field_id))}
          onAdd={attribute => {
            setProfile(previous => ({ ...previous, fields: [...previous.fields, { ...attribute, id: id(), section }] }));
            setApprove(false);
          }}
          onUpdate={update} onRemove={removeAttribute} onMove={moveAttribute} />}
      {visualOpened && <div ref={visualPanel} id="character-visual-analysis"
        hidden={tab !== 'Profile' || profileView !== 'Appearance' || !visualVisible}>
        <VisualReferences path={entry.path} workspaceId={workspaceId} completionSettingsKey={completionSettingsKey}
          models={models} preferredModel={preferredModel} chapters={chapters} chapterId={chapterId}
          canApply={!dirty && !approve && !busy} onApply={async result => { receive(result); await onSave(); }} />
      </div>}
      {tab === 'Chapter state' && <details className="optional">
        <summary>Outfit variants</summary>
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
      </details>}
      {tab === 'Profile' && (profileView === 'Appearance' || profileView === 'Personality') && <details className="optional">
        <summary>Historical profile changes</summary>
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
      </details>}
      {tab === 'Profile' && profileView === 'Writing reference' && <>
        <label>Optional compact reference (Markdown)
          <textarea rows={5} value={reference} onChange={event => { setReference(event.target.value); setApprove(false); }} />
        </label>
        <h3>Eligible fields</h3>
        <pre className="bible-source-text">{profile.fields.filter(item => item.visibility === 'eligible' && item.value.trim())
          .map(item => (item.section === 'appearance' ? 'Appearance' : 'Personality') + ' · ' + item.label + ': ' + item.value).join('\n')}</pre>
      </>}
      {tab === 'Profile' && profileView === 'Original' && <>
        <pre className="bible-source-text">{details.original}</pre>
        <TextProfileAnalysis path={entry.path} original={details.original} chapters={chapters} workspaceId={workspaceId}
          completionSettingsKey={completionSettingsKey}
          onUse={item => add(item.group, item.field, item.value, isPersonality(item.group) ? 'personality' : 'appearance', item)} />
        {(details.suggestions ?? []).map(suggestion => {
          const matches = profile.fields.filter(item =>
            item.section === suggestion.section && item.group === suggestion.group && item.label === suggestion.label);
          const existing = matches.length === 1 ? matches[0] : undefined;
          return <details className="optional" key={suggestion.start}>
            <summary>{suggestion.group} · {suggestion.label}</summary>
            <div className="bible-comparison"><pre className="bible-source-text">{suggestion.excerpt}</pre>
              <pre className="bible-source-text">{suggestion.value}</pre></div>
            <button type="button" onClick={() => {
              if (existing) update({ ...existing, value: suggestion.value });
              else add(suggestion.group, suggestion.label, suggestion.value, suggestion.section);
            }}>{existing ? 'Use proposed value for ' + existing.label : 'Use proposed field'}</button>
          </details>;
        })}
      </>}
      {(profileDirty || (details.profile && !details.reference_approved) ||
        (tab === 'Profile' && profileView === 'Writing reference')) &&
        <label className="context-choice profile-approval"><input type="checkbox" checked={approve}
          onChange={event => setApprove(event.target.checked)} />Approve this writing reference and eligible attributes when saving</label>}
      {invalidAttribute && <p role="alert" className="notice">Enter a name, group and value for every attribute before saving.</p>}
      <div className="actions"><button className="primary" disabled={invalidAttribute || (!dirty && !approve)} onClick={() => void save()}>
        {!details.profile && (profileDirty || approve) ? 'Convert and save profile' : 'Save character'}</button></div>
    </fieldset>
  </section>;
}
