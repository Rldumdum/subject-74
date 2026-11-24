import AsyncStorage from '@react-native-async-storage/async-storage';

const KEY = 'subject74.connection';

export type Connection = { server: string; key: string };

export async function loadConnection(): Promise<Connection | null> {
  try {
    const raw = await AsyncStorage.getItem(KEY);
    if (!raw) return null;
    const c = JSON.parse(raw) as Partial<Connection>;
    return c.server && c.key ? { server: c.server, key: c.key } : null;
  } catch {
    return null;
  }
}

export async function saveConnection(c: Connection): Promise<void> {
  await AsyncStorage.setItem(KEY, JSON.stringify(c));
}

/** Sign out keeps the server address so reconnecting only needs the key. */
export async function clearKey(): Promise<void> {
  const c = await loadConnection();
  if (c) await AsyncStorage.setItem(KEY, JSON.stringify({ server: c.server, key: '' }));
}

const WAKE_KEY = 'subject74.wakeWord';

/** "Say 'Subject 74' to talk" — on unless the user turned it off. */
export async function loadWakeWord(): Promise<boolean> {
  try {
    return (await AsyncStorage.getItem(WAKE_KEY)) !== 'off';
  } catch {
    return true;
  }
}

export async function saveWakeWord(on: boolean): Promise<void> {
  await AsyncStorage.setItem(WAKE_KEY, on ? 'on' : 'off').catch(() => {});
}

export async function lastServer(): Promise<string | null> {
  try {
    const raw = await AsyncStorage.getItem(KEY);
    return raw ? ((JSON.parse(raw) as Partial<Connection>).server ?? null) : null;
  } catch {
    return null;
  }
}
