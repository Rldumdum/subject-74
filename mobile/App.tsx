import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, useColorScheme, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { Api } from './src/lib/api';
import { type Connection, clearKey, loadConnection } from './src/lib/storage';
import { ChatScreen } from './src/screens/Chat';
import { ConnectScreen } from './src/screens/Connect';
import { dark, light, ThemeContext } from './src/theme';

export default function App() {
  const scheme = useColorScheme();
  const theme = scheme === 'dark' ? dark : light;
  const [ready, setReady] = useState(false);
  const [conn, setConn] = useState<Connection | null>(null);

  useEffect(() => {
    loadConnection()
      .then(setConn)
      .catch(() => {})
      .finally(() => setReady(true));
  }, []);

  const signOut = useCallback(() => {
    clearKey().catch(() => {});
    setConn(null);
  }, []);

  const api = useMemo(() => (conn ? new Api(conn.server, conn.key, signOut) : null), [conn, signOut]);

  return (
    <SafeAreaProvider>
      <ThemeContext.Provider value={theme}>
        <StatusBar style={theme.dark ? 'light' : 'dark'} />
        <View style={{ flex: 1, backgroundColor: theme.bg }}>
          {!ready ? (
            <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
              <ActivityIndicator color={theme.muted} />
            </View>
          ) : api ? (
            <ChatScreen key={conn?.server} api={api} onSignOut={signOut} />
          ) : (
            <ConnectScreen onConnected={setConn} />
          )}
        </View>
      </ThemeContext.Provider>
    </SafeAreaProvider>
  );
}
