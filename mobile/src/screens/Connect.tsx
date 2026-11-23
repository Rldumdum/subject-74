import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Button, Orb } from '../components/ui';
import { Api, DEFAULT_SERVER, normalizeServer } from '../lib/api';
import { type Connection, lastServer } from '../lib/storage';
import { useTheme } from '../theme';

export function ConnectScreen({ onConnected }: { onConnected: (c: Connection) => void }) {
  const t = useTheme();
  const insets = useSafeAreaInsets();
  const [server, setServer] = useState('');
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    lastServer().then((s) => s && setServer(s));
  }, []);

  const connect = async () => {
    setBusy(true);
    setError(null);
    const c = { server: normalizeServer(server), key: key.trim() };
    try {
      await new Api(c.server, c.key).me();
      onConnected(c);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const input = [styles.input, { backgroundColor: t.panel, borderColor: t.line, color: t.ink }];
  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: t.bg }}
      contentContainerStyle={[styles.wrap, { paddingTop: insets.top + 48, paddingBottom: insets.bottom + 24 }]}
      keyboardShouldPersistTaps="handled"
    >
      <View style={{ alignItems: 'center', marginBottom: 28 }}>
        <Orb size={44} />
        <Text style={[styles.title, { color: t.ink }]}>Subject 74</Text>
        <Text style={{ color: t.muted, textAlign: 'center', fontSize: 15 }}>
          Connect to the Subject 74 server running on your computer.
        </Text>
      </View>

      <Text style={[styles.label, { color: t.muted }]}>Server</Text>
      <TextInput
        value={server}
        onChangeText={setServer}
        placeholder={DEFAULT_SERVER}
        placeholderTextColor={t.faint}
        autoCapitalize="none"
        autoCorrect={false}
        keyboardType="url"
        style={input}
      />
      <Text style={[styles.hint, { color: t.faint }]}>
        Your computer&apos;s LAN IP (e.g. 192.168.1.2) or a tunnel URL. Port 8100 is assumed when omitted.
      </Text>

      <Text style={[styles.label, { color: t.muted }]}>API key</Text>
      <TextInput
        value={key}
        onChangeText={setKey}
        placeholder="s74_…"
        placeholderTextColor={t.faint}
        autoCapitalize="none"
        autoCorrect={false}
        secureTextEntry
        style={input}
        onSubmitEditing={connect}
      />
      <Text style={[styles.hint, { color: t.faint }]}>Create one in the web app under Settings → API keys.</Text>

      {error ? <Text style={{ color: t.danger, marginBottom: 12 }}>{error}</Text> : null}
      <Button title="Connect" onPress={connect} busy={busy} disabled={!key.trim()} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  wrap: { paddingHorizontal: 20, maxWidth: 520, width: '100%', alignSelf: 'center' },
  title: { fontSize: 28, fontWeight: '700', marginTop: 16, marginBottom: 6 },
  label: { fontSize: 13, fontWeight: '600', marginBottom: 6, textTransform: 'uppercase', letterSpacing: 0.5 },
  input: { height: 48, borderWidth: 1, borderRadius: 12, paddingHorizontal: 14, fontSize: 16 },
  hint: { fontSize: 12, marginTop: 6, marginBottom: 18 },
});
