import { create } from 'zustand';

type Theme = 'light' | 'dark';
const themeKey = 'repolens-theme';

function initialTheme(): Theme {
  try {
    const stored = localStorage.getItem(themeKey);
    if (stored === 'light' || stored === 'dark') return stored;
  } catch { /* Storage can be disabled in private or embedded browsers. */ }
  return matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

type WorkspaceUI = {
  navigationOpen: boolean;
  setNavigationOpen: (open: boolean) => void;
  railCollapsed: boolean;
  toggleRail: () => void;
  theme: Theme;
  toggleTheme: () => void;
};

export const useWorkspaceUI = create<WorkspaceUI>((set, get) => ({
  navigationOpen: false,
  setNavigationOpen: (navigationOpen) => set({ navigationOpen }),
  railCollapsed: false,
  toggleRail: () => set((state) => ({ railCollapsed: !state.railCollapsed })),
  theme: initialTheme(),
  toggleTheme: () => {
    const theme = get().theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(themeKey, theme); } catch { /* Keep the current session preference. */ }
    set({ theme });
  },
}));
