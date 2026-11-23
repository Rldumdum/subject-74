import { createContext, useContext } from 'react';

export type Theme = {
  dark: boolean;
  bg: string;
  panel: string;
  elev: string;
  line: string;
  ink: string;
  muted: string;
  faint: string;
  accent: string;
  accentSoft: string;
  accentInk: string;
  danger: string;
  ok: string;
  warn: string;
};

export const light: Theme = {
  dark: false,
  bg: '#f6f6f3',
  panel: '#ffffff',
  elev: '#f0f0ec',
  line: '#e4e4de',
  ink: '#17191e',
  muted: '#6b7080',
  faint: '#9a9fac',
  accent: '#0b7fbf',
  accentSoft: '#e3f1fa',
  accentInk: '#ffffff',
  danger: '#c0352b',
  ok: '#138a5e',
  warn: '#b26a00',
};

export const dark: Theme = {
  dark: true,
  bg: '#0a0c10',
  panel: '#10131a',
  elev: '#171b24',
  line: '#222836',
  ink: '#e7e9ef',
  muted: '#8d93a5',
  faint: '#5c6273',
  accent: '#6cc7f5',
  accentSoft: '#12283a',
  accentInk: '#061018',
  danger: '#ff7b72',
  ok: '#4fd1a1',
  warn: '#f2b45a',
};

export const ThemeContext = createContext<Theme>(light);
export const useTheme = () => useContext(ThemeContext);
