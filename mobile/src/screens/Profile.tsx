import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { Button, IconButton, Sheet } from '../components/ui';
import type { Api, Me, Stats } from '../lib/api';
import { useTheme } from '../theme';

export function ProfileSheet({
  api,
  visible,
  onClose,
  onSignOut,
  toast,
}: {
  api: Api;
  visible: boolean;
  onClose: () => void;
  onSignOut: () => void;
  toast: (s: string) => void;
}) {
  const t = useTheme();
  const [me, setMe] = useState<Me | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [name, setName] = useState('');
  const [facts, setFacts] = useState<string[]>([]);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!visible) return;
    api.me().then(setMe).catch(() => {});
    api.stats().then(setStats).catch(() => {});
    api
      .profile()
      .then((p) => {
        setName(p.name ?? '');
        setFacts(p.facts);
      })
      .catch(() => {});
  }, [visible, api]);

  const save = async () => {
    setSaving(true);
    try {
      const f = draft.trim() ? [...facts, draft.trim()] : facts;
      const p = await api.saveProfile({ name: name.trim() || null, facts: f });
      setFacts(p.facts);
      setDraft('');
      toast('Profile saved');
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const input = [styles.input, { backgroundColor: t.panel, borderColor: t.line, color: t.ink }];
  return (
    <Sheet visible={visible} onClose={onClose} title="Profile">
      <ScrollView contentContainerStyle={{ padding: 16, gap: 8 }} keyboardShouldPersistTaps="handled">
        {me ? <Text style={{ color: t.muted }}>{me.email}</Text> : null}
        {stats ? (
          <View style={styles.stats}>
            {(
              [
                ['Documents', stats.documents],
                ['Chats', stats.conversations],
                ['Memories', stats.memories],
                ['Chunks', stats.chunks],
              ] as const
            ).map(([k, v]) => (
              <View key={k} style={[styles.stat, { backgroundColor: t.panel, borderColor: t.line }]}>
                <Text style={{ color: t.ink, fontSize: 18, fontWeight: '700' }}>{v}</Text>
                <Text style={{ color: t.faint, fontSize: 11 }}>{k}</Text>
              </View>
            ))}
          </View>
        ) : null}

        <Text style={[styles.label, { color: t.muted }]}>What should Subject 74 call you?</Text>
        <TextInput value={name} onChangeText={setName} placeholder="Your name" placeholderTextColor={t.faint} style={input} />

        <Text style={[styles.label, { color: t.muted }]}>Things it remembers about you</Text>
        {facts.length === 0 ? <Text style={{ color: t.faint }}>Nothing yet.</Text> : null}
        {facts.map((f, i) => (
          <View key={`${i}-${f}`} style={[styles.fact, { backgroundColor: t.panel, borderColor: t.line }]}>
            <Text style={{ color: t.ink, flex: 1 }}>{f}</Text>
            <IconButton name="x" size={16} label="Remove" onPress={() => setFacts(facts.filter((_, j) => j !== i))} />
          </View>
        ))}
        <TextInput value={draft} onChangeText={setDraft} placeholder="Add a fact…" placeholderTextColor={t.faint} style={input} />
        <Button title="Save" onPress={save} busy={saving} style={{ marginTop: 8 }} />

        <Text style={[styles.label, { color: t.muted, marginTop: 24 }]}>Connection</Text>
        <Text style={{ color: t.faint }}>{api.base}</Text>
        <Button title="Sign out" kind="ghost" icon="log-out" onPress={onSignOut} style={{ marginTop: 8 }} />
      </ScrollView>
    </Sheet>
  );
}

const styles = StyleSheet.create({
  input: { height: 46, borderWidth: 1, borderRadius: 12, paddingHorizontal: 14, fontSize: 16 },
  label: { fontSize: 13, fontWeight: '600', marginTop: 16 },
  stats: { flexDirection: 'row', gap: 8, marginTop: 8 },
  stat: { flex: 1, borderWidth: 1, borderRadius: 12, padding: 10, alignItems: 'center' },
  fact: { flexDirection: 'row', alignItems: 'center', borderWidth: 1, borderRadius: 10, paddingLeft: 12 },
});
