import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, type CompletionSettings } from './api';
import { currentTheme, type Theme } from './theme';

type LocalSettings = CompletionSettings & {
  workspace_home: string;
  default_workspace_home: string;
  venice_api_key_configured: boolean;
};

export type SettingsUpdate = CompletionSettings & {
  workspace_home: string;
  venice_api_key?: string;
};

export function WorkspaceDialog({ title, busy, onClose, children, className, initialFocus, withCloseButton }: {
  title: string;
  busy: boolean;
  onClose: () => void;
  children: ReactNode;
  className?: string;
  initialFocus?: string;
  withCloseButton?: boolean;
}) {
  const headingId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const modal = dialog.current;
    modal?.showModal();
    if (initialFocus) modal?.querySelector<HTMLElement>(initialFocus)?.focus();
    return () => modal?.close();
  }, [initialFocus]);
  return (
    <dialog className={['workspace-dialog', className].filter(Boolean).join(' ')} ref={dialog} aria-labelledby={headingId}
      onCancel={event => { event.preventDefault(); event.stopPropagation(); if (!busy) onClose(); }}>
      {withCloseButton ? <div className="workspace-dialog-heading">
        <h2 id={headingId}>{title}</h2>
        <button type="button" className="workspace-dialog-close" aria-label="Close dialog" disabled={busy}
          onClick={onClose}>×</button>
      </div> : <h2 id={headingId}>{title}</h2>}
      {children}
    </dialog>
  );
}

export function WorkspaceSettings({ busy, error, onClose, onSave }: {
  busy: boolean;
  error: string;
  onClose: () => void;
  onSave: (theme: Theme, values?: SettingsUpdate) => void;
}) {
  const [theme, setTheme] = useState(currentTheme);
  const [settings, setSettings] = useState<LocalSettings | null>(null);
  const [loadError, setLoadError] = useState('');
  const [folder, setFolder] = useState('');
  const [key, setKey] = useState('');
  const [removeKey, setRemoveKey] = useState(false);
  const [limitsEnabled, setLimitsEnabled] = useState(false);
  const [defaultCeiling, setDefaultCeiling] = useState('');
  const ceiling = Number(defaultCeiling);
  const validCeiling = Number.isInteger(ceiling) && ceiling >= 1 && ceiling <= 2_147_483_647;

  useEffect(() => {
    let mounted = true;
    void api<LocalSettings>('/settings').then(values => {
      if (mounted) {
        setSettings(values);
        setFolder(values.workspace_home);
        setLimitsEnabled(values.completion_limits_enabled);
        setDefaultCeiling(String(values.default_completion_tokens));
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
        if (!settings || !folder.trim() || busy || (limitsEnabled && !validCeiling)) return;
        const update: SettingsUpdate = {
          workspace_home: folder.trim(), completion_limits_enabled: limitsEnabled,
          default_completion_tokens: validCeiling ? ceiling : settings.default_completion_tokens,
        };
        if (removeKey) update.venice_api_key = '';
        else if (key.trim()) update.venice_api_key = key.trim();
        const serverSettingsChanged = update.workspace_home !== settings.workspace_home ||
          limitsEnabled !== settings.completion_limits_enabled ||
          update.default_completion_tokens !== settings.default_completion_tokens ||
          update.venice_api_key !== undefined;
        onSave(theme, serverSettingsChanged ? update : undefined);
      }}>
        {settings && <>
          <label htmlFor="novela-theme">Appearance</label>
          <select id="novela-theme" value={theme} disabled={busy}
            onChange={event => setTheme(event.target.value === 'dark' ? 'dark' : 'light')}>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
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
          <label className="settings-check">
            <input type="checkbox" checked={limitsEnabled} disabled={busy}
              onChange={event => setLimitsEnabled(event.target.checked)} />
            Enable completion token limits
          </label>
          {limitsEnabled ? <>
            <label htmlFor="default-completion-ceiling">Default completion ceiling (tokens)</label>
            <input id="default-completion-ceiling" type="number" min={1} max={2147483647} required disabled={busy}
              value={defaultCeiling} onChange={event => setDefaultCeiling(event.target.value)} />
            <p className="hint">Used when a workflow has no override. Novela checks the selected model's capacity at preview and approval.</p>
          </> : <p className="hint">Provider-managed completion budget. Your saved ceiling is kept for when you enable limits again.</p>}
          <p className="hint">Appearance is saved in this browser. Other settings are saved to the local .env file.</p>
        </>}
        {error && <p role="alert">{error}</p>}
        <div className="actions">
          <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="primary" disabled={busy || !settings || !folder.trim() || (limitsEnabled && !validCeiling)}>
            {busy ? 'Saving…' : 'Save settings'}
          </button>
        </div>
      </form>
    </WorkspaceDialog>
  );
}
