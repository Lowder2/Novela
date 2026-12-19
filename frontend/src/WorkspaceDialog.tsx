import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage } from './api';

type LocalSettings = {
  workspace_home: string;
  default_workspace_home: string;
  venice_api_key_configured: boolean;
};

export type SettingsUpdate = {
  workspace_home: string;
  venice_api_key?: string;
};

export function WorkspaceDialog({ title, busy, onClose, children }: {
  title: string;
  busy: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const modal = dialog.current;
    modal?.showModal();
    return () => modal?.close();
  }, []);
  return (
    <dialog className="workspace-dialog" ref={dialog} aria-labelledby="workspace-dialog-title"
      onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
      <h2 id="workspace-dialog-title">{title}</h2>
      {children}
    </dialog>
  );
}

export function WorkspaceSettings({ busy, error, onClose, onSave }: {
  busy: boolean;
  error: string;
  onClose: () => void;
  onSave: (values: SettingsUpdate) => void;
}) {
  const [settings, setSettings] = useState<LocalSettings | null>(null);
  const [loadError, setLoadError] = useState('');
  const [folder, setFolder] = useState('');
  const [key, setKey] = useState('');
  const [removeKey, setRemoveKey] = useState(false);

  useEffect(() => {
    let mounted = true;
    void api<LocalSettings>('/settings').then(values => {
      if (mounted) {
        setSettings(values);
        setFolder(values.workspace_home);
      }
    }).catch(failure => { if (mounted) setLoadError(errorMessage(failure)); });
    return () => { mounted = false; };
  }, []);

  return (
    <WorkspaceDialog title="Novela settings" busy={busy} onClose={onClose}>
      {loadError && <p role="alert">{loadError}</p>}
      {!settings && !loadError && <p role="status">Loading settings…</p>}
      <form onSubmit={event => {
        event.preventDefault();
        if (!settings || !folder.trim() || busy) return;
        const update: SettingsUpdate = { workspace_home: folder.trim() };
        if (removeKey) update.venice_api_key = '';
        else if (key.trim()) update.venice_api_key = key.trim();
        onSave(update);
      }}>
        {settings && <>
          <label htmlFor="workspace-home">Workspace folder</label>
          <input id="workspace-home" value={folder} required maxLength={4096} spellCheck={false}
            disabled={busy} onChange={event => setFolder(event.target.value)} />
          <button type="button" className="use-default-folder" disabled={busy || folder === settings.default_workspace_home}
            onClick={() => setFolder(settings.default_workspace_home)}>Use default folder</button>
          <label htmlFor="venice-key">Venice API key</label>
          <input id="venice-key" type="password" autoComplete="off" spellCheck={false} maxLength={2048}
            placeholder={settings.venice_api_key_configured ? 'Leave blank to keep the configured key' : 'Optional for offline writing'}
            disabled={busy || removeKey} value={key} onChange={event => setKey(event.target.value)} />
          {settings.venice_api_key_configured && (
            <label className="settings-check">
              <input type="checkbox" checked={removeKey} disabled={busy}
                onChange={event => { setRemoveKey(event.target.checked); setKey(''); }} />
              Remove configured key
            </label>
          )}
          <p className="hint">Settings are saved to the local .env file.</p>
        </>}
        {error && <p role="alert">{error}</p>}
        <div className="actions">
          <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="primary" disabled={busy || !settings || !folder.trim()}>{busy ? 'Saving…' : 'Save settings'}</button>
        </div>
      </form>
    </WorkspaceDialog>
  );
}
