import * as DocumentPicker from 'expo-document-picker';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Alert, FlatList, Linking, RefreshControl, StyleSheet, Text, TextInput, View } from 'react-native';
import { Button, IconButton, KindIcon, Pill, Sheet } from '../components/ui';
import type { Api, Source } from '../lib/api';
import { formatBytes, shortDate } from '../lib/util';
import { useTheme } from '../theme';

export function DocumentsSheet({ api, visible, onClose, toast }: { api: Api; visible: boolean; onClose: () => void; toast: (s: string) => void }) {
  const t = useTheme();
  const [items, setItems] = useState<Source[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [upload, setUpload] = useState<{ name: string; p: number } | null>(null);
  const [noteOpen, setNoteOpen] = useState(false);
  const [noteTitle, setNoteTitle] = useState('');
  const [noteText, setNoteText] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setItems((await api.sources()).filter((s) => s.kind !== 'conversation'));
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [api, toast]);

  useEffect(() => {
    if (visible) Promise.resolve().then(load);
  }, [visible, load]);

  // Poll while something is still indexing.
  useEffect(() => {
    if (!visible || !items?.some((s) => s.status === 'queued' || s.status === 'processing')) return;
    const id = setInterval(() => api.sources().then((l) => setItems(l.filter((s) => s.kind !== 'conversation'))).catch(() => {}), 2500);
    return () => clearInterval(id);
  }, [visible, items, api]);

  const pick = async () => {
    const res = await DocumentPicker.getDocumentAsync({ multiple: true, copyToCacheDirectory: true });
    if (res.canceled) return;
    for (const a of res.assets) {
      setUpload({ name: a.name, p: 0 });
      try {
        const s = await api.upload({ uri: a.uri, name: a.name, type: a.mimeType ?? 'application/octet-stream' }, (p) =>
          setUpload({ name: a.name, p }),
        );
        toast(s.duplicate ? `${a.name} is already in your library` : `Added ${a.name}`);
      } catch (e) {
        toast((e as Error).message);
      }
    }
    setUpload(null);
    load();
  };

  const saveNote = async () => {
    try {
      await api.addNote(noteTitle.trim() || 'Note', noteText);
      setNoteOpen(false);
      setNoteTitle('');
      setNoteText('');
      toast('Note saved');
      load();
    } catch (e) {
      toast((e as Error).message);
    }
  };

  const actions = (s: Source) =>
    Alert.alert(s.title, undefined, [
      {
        text: 'Open file',
        onPress: () => api.fileUrl(s.id).then(Linking.openURL).catch((e) => toast((e as Error).message)),
      },
      { text: 'Re-index', onPress: () => api.reindex(s.id).then(load).catch((e) => toast((e as Error).message)) },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: () => api.deleteSource(s.id).then(load).catch((e) => toast((e as Error).message)),
      },
      { text: 'Cancel', style: 'cancel' },
    ]);

  const status = (s: Source) => {
    if (s.status === 'ready') return null;
    if (s.status === 'failed') return <Pill color={t.danger}>Failed</Pill>;
    const pr = s.meta.progress;
    return <Pill color={t.warn}>{pr ? `${pr.stage} ${pr.done}/${pr.total}` : s.status}</Pill>;
  };

  return (
    <Sheet visible={visible} onClose={onClose} title="Library" right={<IconButton name="edit-3" label="New note" onPress={() => setNoteOpen((v) => !v)} />}>
      <View style={{ padding: 16, gap: 10 }}>
        <Button title={upload ? `Uploading ${Math.round(upload.p * 100)}%` : 'Upload documents'} icon="upload" onPress={pick} busy={!!upload} />
        {upload ? (
          <Text numberOfLines={1} style={{ color: t.muted, fontSize: 12 }}>
            {upload.name}
          </Text>
        ) : null}
        {noteOpen ? (
          <View style={[styles.note, { backgroundColor: t.panel, borderColor: t.line }]}>
            <TextInput
              value={noteTitle}
              onChangeText={setNoteTitle}
              placeholder="Title"
              placeholderTextColor={t.faint}
              style={{ color: t.ink, fontSize: 16, fontWeight: '600', paddingVertical: 6 }}
            />
            <TextInput
              value={noteText}
              onChangeText={setNoteText}
              placeholder="Write something Subject 74 should know…"
              placeholderTextColor={t.faint}
              multiline
              style={{ color: t.ink, fontSize: 15, minHeight: 100, textAlignVertical: 'top' }}
            />
            <Button title="Save note" onPress={saveNote} disabled={!noteText.trim()} />
          </View>
        ) : null}
      </View>
      <FlatList
        data={items ?? []}
        keyExtractor={(s) => s.id}
        refreshControl={<RefreshControl refreshing={loading} onRefresh={load} tintColor={t.muted} />}
        ListEmptyComponent={
          items === null ? (
            <ActivityIndicator style={{ marginTop: 24 }} color={t.muted} />
          ) : (
            <Text style={{ color: t.muted, textAlign: 'center', marginTop: 24 }}>No documents yet. Upload a PDF, Word file, image or note.</Text>
          )
        }
        renderItem={({ item: s }) => (
          <View style={[styles.row, { borderColor: t.line }]}>
            <View style={[styles.kind, { backgroundColor: t.elev }]}>
              <KindIcon kind={s.kind} color={t.muted} />
            </View>
            <View style={{ flex: 1 }}>
              <Text numberOfLines={1} style={{ color: t.ink, fontSize: 15, fontWeight: '500' }}>
                {s.title}
              </Text>
              <Text style={{ color: t.faint, fontSize: 12, marginTop: 2 }}>
                {[s.kind.toUpperCase(), s.meta.pages ? `${s.meta.pages} pages` : null, formatBytes(s.meta.bytes), shortDate(s.created_at)]
                  .filter(Boolean)
                  .join(' · ')}
              </Text>
              {s.error ? (
                <Text numberOfLines={2} style={{ color: t.danger, fontSize: 12, marginTop: 2 }}>
                  {s.error}
                </Text>
              ) : null}
            </View>
            {status(s)}
            <IconButton name="more-horizontal" label="Actions" onPress={() => actions(s)} />
          </View>
        )}
      />
    </Sheet>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 16, paddingVertical: 10, borderBottomWidth: StyleSheet.hairlineWidth },
  kind: { width: 36, height: 36, borderRadius: 10, alignItems: 'center', justifyContent: 'center' },
  note: { borderWidth: 1, borderRadius: 12, padding: 12, gap: 8 },
});
