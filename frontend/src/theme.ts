export type Theme = 'light' | 'dark';

const storageKey = 'novela.theme';

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}

export function restoreTheme() {
  try {
    if (localStorage.getItem(storageKey) === 'dark') document.documentElement.dataset.theme = 'dark';
  } catch { /* The stylesheet defaults to light when browser storage is unavailable. */ }
}

export function saveTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem(storageKey, theme); } catch { /* Keep the theme for this page. */ }
}
