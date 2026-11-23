import * as Clipboard from 'expo-clipboard';
import {
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
  useAudioRecorderState,
} from 'expo-audio';
import { memo, useCallback, useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  FlatList,
  KeyboardAvoidingView,
  Linking,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { WebView } from 'react-native-webview';
import { Markdown } from '../components/Markdown';
import { Button, Icon, IconButton, KindIcon, Orb, Sheet, Toast, whereLabel } from '../components/ui';
import type { Api, ArtifactRef, Citation, Conversation, Message, Stage } from '../lib/api';
import { useVoiceCall, type VoiceCall } from '../lib/useVoiceCall';
import { greeting, groupConversations, useSmoothText } from '../lib/util';
import { useTheme } from '../theme';
import { DocumentsSheet } from './Documents';
import { ProfileSheet } from './Profile';

const STAGE_LABEL: Record<Stage, string> = {
  thinking: 'Thinking…',
  searching: 'Searching your documents…',
  answering: 'Writing…',
  tool: 'Working…',
};

const uid = () => `local-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

export function ChatScreen({ api, onSignOut }: { api: Api; onSignOut: () => void }) {
  const t = useTheme();
  const insets = useSafeAreaInsets();

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [convId, setConvId] = useState<string | null>(null);
  const [title, setTitle] = useState('New chat');
  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [draft, setDraft] = useState('');
  const [streaming, setStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<FlatList<Message>>(null);
  const convIdRef = useRef<string | null>(null);
  convIdRef.current = convId;

  const [drawer, setDrawer] = useState(false);
  const [docs, setDocs] = useState(false);
  const [profile, setProfile] = useState(false);
  const [citation, setCitation] = useState<Citation | null>(null);
  const [artifact, setArtifact] = useState<ArtifactRef | null>(null);

  const [toastText, setToastText] = useState<string | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const toast = useCallback((s: string) => {
    setToastText(s);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToastText(null), 2600);
  }, []);
  useEffect(() => () => void (toastTimer.current && clearTimeout(toastTimer.current)), []);

  const refreshConversations = useCallback(() => {
    api
      .conversations()
      .then(setConversations)
      .catch(() => {});
  }, [api]);
  useEffect(refreshConversations, [refreshConversations]);

  const loadMessages = useCallback(
    async (id: string) => {
      try {
        const list = await api.messages(id);
        if (convIdRef.current === id) setMessages(list);
      } catch (e) {
        toast((e as Error).message);
      }
    },
    [api, toast],
  );

  // ---- voice call ----
  const call = useVoiceCall({
    api,
    onConversation: (id, newTitle) => {
      if (convIdRef.current !== id) {
        convIdRef.current = id;
        setConvId(id);
      }
      if (newTitle) setTitle(newTitle);
      refreshConversations();
    },
    onTurn: async () => {
      const id = convIdRef.current;
      if (id) await loadMessages(id);
    },
  });

  // ---- conversation switching ----
  const openConversation = useCallback(
    async (c: Conversation | null) => {
      abortRef.current?.abort();
      setDrawer(false);
      setConvId(c?.id ?? null);
      convIdRef.current = c?.id ?? null;
      setTitle(c?.title ?? 'New chat');
      setMessages([]);
      if (call.active && c) call.followConversation(c.id);
      if (!c) return;
      setLoadingMessages(true);
      await loadMessages(c.id);
      setLoadingMessages(false);
    },
    [call, loadMessages],
  );

  const renameConversation = (c: Conversation) => {
    Alert.prompt?.(
      'Rename chat',
      undefined,
      async (value) => {
        const next = value?.trim();
        if (!next) return;
        try {
          await api.rename(c.id, next);
          if (c.id === convIdRef.current) setTitle(next);
          refreshConversations();
        } catch (e) {
          toast((e as Error).message);
        }
      },
      'plain-text',
      c.title,
    );
  };

  const deleteConversation = (c: Conversation) => {
    Alert.alert('Delete chat?', `"${c.title}" will be removed.`, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: async () => {
          try {
            await api.deleteConversation(c.id);
            if (c.id === convIdRef.current) openConversation(null);
            refreshConversations();
          } catch (e) {
            toast((e as Error).message);
          }
        },
      },
    ]);
  };

  // ---- sending ----
  const patchAssistant = (id: string, fn: (m: Message) => Message) =>
    setMessages((list) => list.map((m) => (m.id === id ? fn(m) : m)));

  const send = useCallback(
    async (text: string) => {
      const message = text.trim();
      if (!message || streaming) return;
      setDraft('');
      const userMsg: Message = { id: uid(), role: 'user', content: message, citations: [] };
      const asstId = uid();
      const asst: Message = { id: asstId, role: 'assistant', content: '', citations: [], pending: true, live: true, stage: 'thinking' };
      setMessages((list) => [...list, userMsg, asst]);
      setStreaming(true);
      const ctl = new AbortController();
      abortRef.current = ctl;
      let current = asstId;
      try {
        for await (const ev of api.chat({ message, conversation_id: convIdRef.current }, ctl.signal)) {
          switch (ev.event) {
            case 'meta':
              if (convIdRef.current !== ev.data.conversation_id) {
                convIdRef.current = ev.data.conversation_id;
                setConvId(ev.data.conversation_id);
              }
              setTitle(ev.data.title);
              setMessages((list) => list.map((m) => (m.id === userMsg.id ? { ...m, id: ev.data.user_message_id } : m)));
              break;
            case 'status':
              patchAssistant(current, (m) => ({ ...m, stage: ev.data.stage, toolLabel: ev.data.label ?? ev.data.tool ?? null }));
              break;
            case 'sources':
              patchAssistant(current, (m) => ({ ...m, sources: ev.data.sources }));
              break;
            case 'artifact':
              patchAssistant(current, (m) => ({ ...m, artifacts: [...(m.artifacts ?? []).filter((a) => a.id !== ev.data.id), ev.data] }));
              break;
            case 'delta':
              patchAssistant(current, (m) => ({ ...m, pending: false, stage: 'answering', content: m.content + ev.data.text }));
              break;
            case 'citation':
              patchAssistant(current, (m) => ({ ...m, citations: [...m.citations.filter((c) => c.n !== ev.data.n), ev.data] }));
              break;
            case 'done': {
              const d = ev.data;
              patchAssistant(current, (m) => ({
                ...m,
                id: d.message_id,
                pending: false,
                live: false,
                stage: null,
                toolLabel: null,
                citations: d.citations?.length ? d.citations : m.citations,
                artifacts: d.artifacts ?? m.artifacts,
                usage: d.usage,
              }));
              current = d.message_id;
              break;
            }
            case 'error':
              patchAssistant(current, (m) => ({ ...m, pending: false, live: false, stage: null, error: ev.data.message }));
              break;
          }
        }
        if (ctl.signal.aborted) {
          patchAssistant(current, (m) => ({ ...m, pending: false, live: false, stage: null, interrupted: true }));
        }
      } catch (e) {
        patchAssistant(current, (m) => ({ ...m, pending: false, live: false, stage: null, error: (e as Error).message }));
      } finally {
        patchAssistant(current, (m) => (m.live ? { ...m, live: false, pending: false, stage: null } : m));
        setStreaming(false);
        abortRef.current = null;
        refreshConversations();
      }
    },
    [api, streaming, refreshConversations],
  );

  const stop = () => abortRef.current?.abort();
  useEffect(() => () => abortRef.current?.abort(), []);

  // ---- dictation ----
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  const recState = useAudioRecorderState(recorder);
  const [transcribing, setTranscribing] = useState(false);

  const toggleDictation = async () => {
    if (recState.isRecording) {
      await recorder.stop();
      await setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true }).catch(() => {});
      const uri = recorder.uri;
      if (!uri) return;
      setTranscribing(true);
      try {
        const res = await api.transcribe(uri);
        const text = res.text.trim();
        if (text) setDraft((d) => (d ? `${d.trimEnd()} ${text}` : text));
        else toast("Didn't catch that");
      } catch (e) {
        toast((e as Error).message);
      } finally {
        setTranscribing(false);
      }
      return;
    }
    const perm = await requestRecordingPermissionsAsync();
    if (!perm.granted) {
      toast('Microphone access is off. Enable it in Settings.');
      return;
    }
    try {
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      await recorder.prepareToRecordAsync();
      recorder.record();
    } catch (e) {
      toast(`Can't record: ${(e as Error).message}`);
    }
  };

  const startCall = () => {
    if (streaming) stop();
    call.start(convIdRef.current);
  };

  // keep the newest message in view
  useEffect(() => {
    if (messages.length) requestAnimationFrame(() => listRef.current?.scrollToEnd({ animated: true }));
  }, [messages]);

  const canSend = draft.trim().length > 0 && !streaming;

  return (
    <View style={{ flex: 1, backgroundColor: t.bg }}>
      <View style={[styles.header, { paddingTop: insets.top, borderColor: t.line, backgroundColor: t.bg }]}>
        <IconButton name="menu" label="Chats" onPress={() => setDrawer(true)} />
        <Text numberOfLines={1} style={[styles.headerTitle, { color: t.ink }]}>
          {title}
        </Text>
        <IconButton name="edit" label="New chat" onPress={() => openConversation(null)} />
        <IconButton name="folder" label="Documents" onPress={() => setDocs(true)} />
        <IconButton name="user" label="Profile" onPress={() => setProfile(true)} />
      </View>

      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        {loadingMessages ? (
          <View style={styles.center}>
            <ActivityIndicator color={t.muted} />
          </View>
        ) : messages.length === 0 ? (
          <Empty onPick={(s) => send(s)} />
        ) : (
          <FlatList
            ref={listRef}
            data={messages}
            keyExtractor={(m) => m.id}
            contentContainerStyle={{ padding: 16, paddingBottom: 24, gap: 18 }}
            keyboardDismissMode="interactive"
            renderItem={({ item }) =>
              item.role === 'user' ? (
                <UserBubble m={item} />
              ) : (
                <AssistantMessage m={item} onCite={setCitation} onArtifact={setArtifact} toast={toast} />
              )
            }
          />
        )}

        <View style={[styles.composerWrap, { paddingBottom: Math.max(insets.bottom, 10), borderColor: t.line }]}>
          {recState.isRecording || transcribing ? (
            <View style={[styles.recBar, { backgroundColor: t.accentSoft }]}>
              {transcribing ? <ActivityIndicator size="small" color={t.accent} /> : <View style={[styles.recDot, { backgroundColor: t.danger }]} />}
              <Text style={{ color: t.ink, flex: 1 }}>
                {transcribing ? 'Transcribing…' : `Listening… ${Math.floor((recState.durationMillis ?? 0) / 1000)}s`}
              </Text>
            </View>
          ) : null}
          <View style={[styles.composer, { backgroundColor: t.panel, borderColor: t.line }]}>
            <TextInput
              value={draft}
              onChangeText={setDraft}
              placeholder="Ask Subject 74…"
              placeholderTextColor={t.faint}
              multiline
              style={[styles.input, { color: t.ink }]}
            />
            <View style={styles.composerRow}>
              <IconButton
                name={recState.isRecording ? 'square' : 'mic'}
                label={recState.isRecording ? 'Stop dictation' : 'Dictate'}
                color={recState.isRecording ? t.danger : t.muted}
                disabled={transcribing || call.active}
                onPress={toggleDictation}
              />
              <IconButton name="phone" label="Voice call" color={t.muted} disabled={call.active} onPress={startCall} />
              <View style={{ flex: 1 }} />
              {streaming ? (
                <IconButton name="square" label="Stop" bg={t.ink} color={t.bg} size={16} onPress={stop} />
              ) : (
                <IconButton
                  name="arrow-up"
                  label="Send"
                  bg={canSend ? t.accent : t.elev}
                  color={canSend ? t.accentInk : t.faint}
                  disabled={!canSend}
                  onPress={() => send(draft)}
                />
              )}
            </View>
          </View>
        </View>
      </KeyboardAvoidingView>

      {call.active ? <CallOverlay call={call} /> : null}

      <ConversationsSheet
        visible={drawer}
        onClose={() => setDrawer(false)}
        list={conversations}
        current={convId}
        onOpen={openConversation}
        onRename={renameConversation}
        onDelete={deleteConversation}
      />
      <CitationSheet api={api} citation={citation} onClose={() => setCitation(null)} toast={toast} />
      <ArtifactSheet api={api} artifact={artifact} onClose={() => setArtifact(null)} toast={toast} />
      <DocumentsSheet api={api} visible={docs} onClose={() => setDocs(false)} toast={toast} />
      <ProfileSheet
        api={api}
        visible={profile}
        onClose={() => setProfile(false)}
        onSignOut={() => {
          setProfile(false);
          call.end();
          onSignOut();
        }}
        toast={toast}
      />
      <Toast text={toastText} />
    </View>
  );
}

// ---------------------------------------------------------------------------

function Empty({ onPick }: { onPick: (s: string) => void }) {
  const t = useTheme();
  const ideas = ['What did I upload recently?', 'Summarize my latest document', 'What do you remember about me?'];
  return (
    <ScrollView contentContainerStyle={styles.empty} keyboardShouldPersistTaps="handled">
      <Orb size={34} />
      <Text style={[styles.emptyTitle, { color: t.ink }]}>{greeting()}</Text>
      <Text style={{ color: t.muted, textAlign: 'center', marginBottom: 18 }}>Ask about your documents, notes and past chats.</Text>
      {ideas.map((s) => (
        <Pressable key={s} onPress={() => onPick(s)} style={[styles.idea, { borderColor: t.line, backgroundColor: t.panel }]}>
          <Text style={{ color: t.ink }}>{s}</Text>
        </Pressable>
      ))}
    </ScrollView>
  );
}

const UserBubble = memo(function UserBubble({ m }: { m: Message }) {
  const t = useTheme();
  return (
    <View style={{ alignItems: 'flex-end' }}>
      <View style={[styles.userBubble, { backgroundColor: t.accentSoft }]}>
        <Text selectable style={{ color: t.ink, fontSize: 16, lineHeight: 22 }}>
          {m.content}
        </Text>
      </View>
      {m.voice ? (
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 4 }}>
          <Icon name="mic" size={11} color={t.faint} />
          <Text style={{ color: t.faint, fontSize: 11 }}>Voice</Text>
        </View>
      ) : null}
    </View>
  );
});

function AssistantMessage({
  m,
  onCite,
  onArtifact,
  toast,
}: {
  m: Message;
  onCite: (c: Citation) => void;
  onArtifact: (a: ArtifactRef) => void;
  toast: (s: string) => void;
}) {
  const t = useTheme();
  const text = useSmoothText(m.content, !!m.live);
  const busy = !!m.live;
  const cites = [...m.citations].sort((a, b) => a.n - b.n);
  const status = m.stage && (m.pending || m.stage !== 'answering') ? m.toolLabel || STAGE_LABEL[m.stage] : null;

  return (
    <View style={{ gap: 8 }}>
      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
        <Orb busy={busy} size={16} />
        {status ? <Text style={{ color: t.muted, fontSize: 13 }}>{status}</Text> : null}
        {m.sources?.length && busy ? <Text style={{ color: t.faint, fontSize: 12 }}>· {m.sources.length} sources</Text> : null}
      </View>

      {text ? (
        <Markdown
          text={text}
          onCite={(n) => {
            const c = m.citations.find((x) => x.n === n);
            if (c) onCite(c);
          }}
        />
      ) : null}

      {m.error ? (
        <View style={[styles.errorBox, { borderColor: t.danger }]}>
          <Icon name="alert-circle" size={14} color={t.danger} />
          <Text style={{ color: t.danger, flex: 1 }}>{m.error}</Text>
        </View>
      ) : null}
      {m.interrupted ? <Text style={{ color: t.faint, fontSize: 12 }}>Stopped</Text> : null}

      {m.artifacts?.length ? (
        <View style={{ gap: 6 }}>
          {m.artifacts.map((a) => (
            <Pressable key={a.id} onPress={() => onArtifact(a)} style={[styles.artifact, { borderColor: t.line, backgroundColor: t.panel }]}>
              <Icon name={a.kind === 'code' ? 'code' : a.kind === 'pdf' ? 'file' : 'layout'} size={16} color={t.accent} />
              <View style={{ flex: 1 }}>
                <Text numberOfLines={1} style={{ color: t.ink, fontWeight: '600' }}>
                  {a.title}
                </Text>
                <Text style={{ color: t.muted, fontSize: 12 }}>{a.filename}</Text>
              </View>
              <Icon name="chevron-right" size={16} color={t.faint} />
            </Pressable>
          ))}
        </View>
      ) : null}

      {cites.length ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 6 }}>
          {cites.map((c) => (
            <Pressable key={c.n} onPress={() => onCite(c)} style={[styles.chip, { backgroundColor: t.elev }]}>
              <Text style={{ color: t.accent, fontWeight: '700', fontSize: 12 }}>{c.n}</Text>
              <KindIcon kind={c.source_kind} size={12} color={t.muted} />
              <Text numberOfLines={1} style={{ color: t.ink, fontSize: 12, maxWidth: 160 }}>
                {c.title}
              </Text>
            </Pressable>
          ))}
        </ScrollView>
      ) : null}

      {!busy && m.content ? (
        <View style={{ flexDirection: 'row', marginLeft: -8 }}>
          <IconButton
            name="copy"
            label="Copy"
            size={15}
            color={t.faint}
            onPress={async () => {
              await Clipboard.setStringAsync(m.content);
              toast('Copied');
            }}
          />
        </View>
      ) : null}
    </View>
  );
}

function ConversationsSheet({
  visible,
  onClose,
  list,
  current,
  onOpen,
  onRename,
  onDelete,
}: {
  visible: boolean;
  onClose: () => void;
  list: Conversation[];
  current: string | null;
  onOpen: (c: Conversation | null) => void;
  onRename: (c: Conversation) => void;
  onDelete: (c: Conversation) => void;
}) {
  const t = useTheme();
  const groups = groupConversations(list);
  return (
    <Sheet visible={visible} onClose={onClose} title="Chats" right={<IconButton name="edit" label="New chat" onPress={() => onOpen(null)} />}>
      <ScrollView contentContainerStyle={{ padding: 12, paddingBottom: 40 }}>
        {groups.length === 0 ? <Text style={{ color: t.muted, textAlign: 'center', marginTop: 40 }}>No chats yet</Text> : null}
        {groups.map((g) => (
          <View key={g.label} style={{ marginBottom: 14 }}>
            <Text style={[styles.groupLabel, { color: t.faint }]}>{g.label}</Text>
            {g.items.map((c) => (
              <Pressable
                key={c.id}
                onPress={() => onOpen(c)}
                onLongPress={() =>
                  Alert.alert(c.title, undefined, [
                    ...(Platform.OS === 'ios' ? [{ text: 'Rename', onPress: () => onRename(c) }] : []),
                    { text: 'Delete', style: 'destructive' as const, onPress: () => onDelete(c) },
                    { text: 'Cancel', style: 'cancel' as const },
                  ])
                }
                style={({ pressed }) => [
                  styles.convRow,
                  { backgroundColor: c.id === current ? t.accentSoft : pressed ? t.elev : 'transparent' },
                ]}
              >
                <Text numberOfLines={1} style={{ color: t.ink, fontSize: 15, flex: 1 }}>
                  {c.title}
                </Text>
              </Pressable>
            ))}
          </View>
        ))}
        <Text style={{ color: t.faint, fontSize: 12, textAlign: 'center' }}>Long-press a chat to rename or delete it.</Text>
      </ScrollView>
    </Sheet>
  );
}

function CitationSheet({
  api,
  citation,
  onClose,
  toast,
}: {
  api: Api;
  citation: Citation | null;
  onClose: () => void;
  toast: (s: string) => void;
}) {
  const t = useTheme();
  const [opening, setOpening] = useState(false);
  const c = citation;
  const openFile = async () => {
    if (!c) return;
    setOpening(true);
    try {
      const url = await api.fileUrl(c.source_id);
      const page = c.page_indexes?.[0];
      await Linking.openURL(c.source_kind === 'pdf' && page != null ? `${url}#page=${page + 1}` : url);
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setOpening(false);
    }
  };
  return (
    <Sheet visible={!!c} onClose={onClose} title={c ? `Source ${c.n}` : ''}>
      {c ? (
        <ScrollView contentContainerStyle={{ padding: 16, gap: 12 }}>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
            <KindIcon kind={c.source_kind} size={16} color={t.accent} />
            <Text style={{ color: t.ink, fontSize: 17, fontWeight: '600', flex: 1 }}>{c.title}</Text>
          </View>
          <Text style={{ color: t.muted }}>
            {whereLabel(c)}
            {c.ocr ? ' · read from scan' : ''}
          </Text>
          <View style={[styles.quote, { borderColor: t.accent, backgroundColor: t.panel }]}>
            <Text selectable style={{ color: t.ink, fontSize: 15, lineHeight: 22 }}>
              {c.cited_text}
            </Text>
          </View>
          {c.source_kind !== 'conversation' ? (
            <Button title="Open file" icon="external-link" kind="ghost" busy={opening} onPress={openFile} />
          ) : null}
        </ScrollView>
      ) : null}
    </Sheet>
  );
}

function ArtifactSheet({
  api,
  artifact,
  onClose,
  toast,
}: {
  api: Api;
  artifact: ArtifactRef | null;
  onClose: () => void;
  toast: (s: string) => void;
}) {
  const t = useTheme();
  const [loaded, setLoaded] = useState<{ id: string; url: string } | null>(null);
  const url = loaded && artifact && loaded.id === artifact.id ? loaded.url : null;
  useEffect(() => {
    if (!artifact) return;
    let live = true;
    const id = artifact.id;
    api
      .artifact(id)
      .then((a) => live && setLoaded({ id, url: a.url }))
      .catch((e) => {
        toast((e as Error).message);
        onClose();
      });
    return () => {
      live = false;
    };
  }, [api, artifact, onClose, toast]);
  return (
    <Sheet
      visible={!!artifact}
      onClose={onClose}
      title={artifact?.title ?? ''}
      full
      right={url ? <IconButton name="external-link" label="Open in browser" onPress={() => Linking.openURL(url)} /> : null}
    >
      {url ? (
        <WebView source={{ uri: url }} style={{ flex: 1, backgroundColor: t.bg }} originWhitelist={['*']} />
      ) : (
        <View style={styles.center}>
          <ActivityIndicator color={t.muted} />
        </View>
      )}
    </Sheet>
  );
}

function CallOverlay({ call }: { call: VoiceCall }) {
  const t = useTheme();
  const insets = useSafeAreaInsets();
  const recent = call.lines.slice(-4);
  const label =
    call.error ??
    (call.state === 'thinking' && (call.toolLabel || call.stage)
      ? call.toolLabel || STAGE_LABEL[call.stage as Stage]
      : {
          connecting: 'Connecting…',
          initializing: 'Starting…',
          listening: call.muted ? 'Muted' : 'Listening',
          thinking: 'Thinking…',
          speaking: 'Speaking',
          idle: 'Ready',
          disconnected: 'Disconnected',
        }[call.state]);
  return (
    <View style={[styles.call, { backgroundColor: t.panel, borderColor: t.line, paddingBottom: Math.max(insets.bottom, 12) }]}>
      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
        <Orb busy={call.state === 'speaking' || call.state === 'thinking'} size={20} />
        <Text style={{ color: call.error ? t.danger : t.ink, fontWeight: '600', flex: 1 }} numberOfLines={2}>
          {label}
        </Text>
      </View>
      {recent.length ? (
        <View style={{ gap: 4 }}>
          {recent.map((l) => (
            <Text key={l.id} numberOfLines={3} style={{ color: l.who === 'you' ? t.muted : t.ink, opacity: l.final ? 1 : 0.7 }}>
              {l.who === 'you' ? 'You: ' : ''}
              {l.text}
            </Text>
          ))}
        </View>
      ) : null}
      <View style={{ flexDirection: 'row', justifyContent: 'center', gap: 18 }}>
        <IconButton name={call.muted ? 'mic-off' : 'mic'} label={call.muted ? 'Unmute' : 'Mute'} bg={t.elev} onPress={call.toggleMute} />
        <IconButton
          name={call.speaker ? 'volume-2' : 'volume-1'}
          label={call.speaker ? 'Use earpiece' : 'Use speaker'}
          bg={t.elev}
          onPress={call.toggleSpeaker}
        />
        <IconButton name="phone-off" label="End call" bg={t.danger} color="#fff" disabled={call.ending} onPress={call.end} />
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 6,
    minHeight: 52,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  headerTitle: { flex: 1, fontSize: 16, fontWeight: '600', marginHorizontal: 4 },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  empty: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', padding: 24, gap: 8 },
  emptyTitle: { fontSize: 24, fontWeight: '700', marginTop: 10 },
  idea: { borderWidth: StyleSheet.hairlineWidth, borderRadius: 14, paddingHorizontal: 14, paddingVertical: 10, alignSelf: 'stretch' },
  userBubble: { maxWidth: '85%', borderRadius: 18, borderBottomRightRadius: 6, paddingHorizontal: 14, paddingVertical: 10 },
  errorBox: { flexDirection: 'row', gap: 8, alignItems: 'center', borderWidth: 1, borderRadius: 10, padding: 10 },
  artifact: { flexDirection: 'row', alignItems: 'center', gap: 10, borderWidth: StyleSheet.hairlineWidth, borderRadius: 12, padding: 12 },
  chip: { flexDirection: 'row', alignItems: 'center', gap: 5, paddingHorizontal: 8, paddingVertical: 5, borderRadius: 8 },
  composerWrap: { paddingHorizontal: 12, paddingTop: 8, gap: 8 },
  composer: { borderWidth: StyleSheet.hairlineWidth, borderRadius: 20, paddingTop: 8, paddingHorizontal: 6 },
  input: { fontSize: 16, maxHeight: 140, minHeight: 36, paddingHorizontal: 10, paddingVertical: 6 },
  composerRow: { flexDirection: 'row', alignItems: 'center', paddingBottom: 6, gap: 2 },
  recBar: { flexDirection: 'row', alignItems: 'center', gap: 10, borderRadius: 12, paddingHorizontal: 12, paddingVertical: 8 },
  recDot: { width: 10, height: 10, borderRadius: 5 },
  groupLabel: { fontSize: 12, fontWeight: '600', textTransform: 'uppercase', marginBottom: 4, marginLeft: 8 },
  convRow: { paddingHorizontal: 10, paddingVertical: 11, borderRadius: 10 },
  quote: { borderLeftWidth: 3, borderRadius: 8, padding: 12 },
  call: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    padding: 16,
    gap: 12,
  },
});
