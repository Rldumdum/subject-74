import { fetch as streamFetch } from 'expo/fetch';

export const DEFAULT_SERVER = 'http://192.168.1.2:8100';

export function normalizeServer(raw: string): string {
  let s = raw.trim().replace(/\/+$/, '');
  if (!s) return DEFAULT_SERVER;
  if (!/^https?:\/\//i.test(s)) s = `http://${s}`;
  // bare host -> default API port
  if (!/:\d+$/.test(s.replace(/^https?:\/\//i, ''))) s = `${s}:8100`;
  return s;
}

/** Exact area to highlight: fractions of the page/image, top-left origin. */
export type Region = { page_index: number | null; bbox: [number, number, number, number] };

export type Asset = {
  id: string;
  page_index: number | null;
  kind: 'page_scan' | 'figure';
  width: number;
  height: number;
  bbox: [number, number, number, number] | null;
  ocr_text: string;
  ocr_confidence: number | null;
  url: string;
};

export type Citation = {
  n: number;
  chunk_id: string;
  source_id: string;
  source_kind: string;
  title: string;
  pages: string[];
  page_indexes?: number[];
  regions?: Region[];
  ocr?: boolean;
  cited_text: string;
  conversation_id?: string | null;
  at?: string | null;
};

export type SourcePreview = {
  index: number;
  chunk_id: string;
  source_id: string;
  source_kind: string;
  title: string;
  pages: string[];
  page_indexes?: number[];
  regions?: Region[];
  snippet: string;
  conversation_id?: string | null;
};

export type Usage = { model: string; input_tokens: number; output_tokens: number; cache_read_tokens: number };

export type ArtifactKind = 'html' | 'markdown' | 'svg' | 'code' | 'pdf';
export type ArtifactRef = { id: string; title: string; kind: ArtifactKind; language?: string | null; filename: string; size: number };
export type Artifact = ArtifactRef & { content?: string; url: string; created_at: string };

export type Stage = 'thinking' | 'searching' | 'answering' | 'tool';

export type Message = {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations: Citation[];
  created_at?: string;
  voice?: boolean;
  interrupted?: boolean;
  artifacts?: ArtifactRef[];
  pending?: boolean;
  stage?: Stage | null;
  toolLabel?: string | null;
  live?: boolean;
  sources?: SourcePreview[];
  error?: string;
  usage?: Usage | null;
};

export type Conversation = { id: string; title: string; created_at: string; updated_at: string };

export type Source = {
  id: string;
  kind: 'pdf' | 'docx' | 'text' | 'markdown' | 'image' | 'conversation';
  title: string;
  filename: string | null;
  status: 'queued' | 'processing' | 'ready' | 'failed';
  error: string | null;
  meta: {
    pages?: number;
    chunks?: number;
    ocr_pages?: number[];
    images?: number;
    progress?: { stage: 'reading' | 'pages' | 'embedding'; done: number; total: number };
    bytes?: number;
    conversation_id?: string;
  };
  created_at: string;
  updated_at: string;
  duplicate?: boolean;
};

export type SearchHit = {
  chunk_id: string;
  source_id: string;
  kind: string;
  title: string;
  context: string;
  pages: string[];
  page_indexes?: number[];
  snippet: string;
  score: number;
};

export type Transcription = { text: string; language: string; duration: number; elapsed: number };
export type VoiceSession = { url: string; token: string; room: string; tts: boolean };
export type Stats = { documents: number; conversations: number; memories: number; chunks: number };
export type Me = { id: string; email: string; tenant_id: string; role: string; host_tools?: string[] };
export type Profile = { name: string | null; facts: string[]; updated_at: string | null };

export type ChatEvent =
  | { event: 'meta'; data: { conversation_id: string; user_message_id: string; title: string } }
  | { event: 'status'; data: { stage: Stage; tool?: string; label?: string } }
  | { event: 'artifact'; data: ArtifactRef }
  | { event: 'sources'; data: { sources: SourcePreview[] } }
  | { event: 'delta'; data: { text: string } }
  | { event: 'citation'; data: Citation }
  | {
      event: 'done';
      data: {
        message_id: string;
        conversation_id: string;
        citations: Citation[];
        artifacts?: ArtifactRef[];
        stop_reason: string | null;
        usage: Usage | null;
      };
    }
  | { event: 'error'; data: { message: string } };

/** A file picked on the phone (document picker or recorder output). */
export type LocalFile = { uri: string; name: string; type: string };

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export class Api {
  constructor(
    public base: string,
    private key: string,
    private onUnauthorized: () => void = () => {},
  ) {}

  private unreachable() {
    return new ApiError(
      0,
      `Can't reach Subject 74 at ${this.base}. Is it running with \`uv run subject74 serve --host 0.0.0.0\`, and is the phone on the same Wi-Fi?`,
    );
  }

  private async req<T>(path: string, init: RequestInit = {}): Promise<T> {
    let res: Response;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 20_000);
    try {
      res = await fetch(`${this.base}${path}`, {
        ...init,
        signal: ctl.signal,
        headers: { Authorization: `Bearer ${this.key}`, ...((init.headers as Record<string, string>) ?? {}) },
      });
    } catch {
      throw this.unreachable();
    } finally {
      clearTimeout(timer);
    }
    if (res.status === 401) {
      this.onUnauthorized();
      throw new ApiError(401, 'Invalid API key');
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new ApiError(res.status, typeof body.detail === 'string' ? body.detail : res.statusText || `HTTP ${res.status}`);
    }
    return (res.status === 204 ? null : await res.json()) as T;
  }

  private json<T>(path: string, method: string, body: unknown) {
    return this.req<T>(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  }

  abs = (url: string) => (/^https?:\/\//i.test(url) ? url : `${this.base}${url}`);

  me = () => this.req<Me>('/api/me');
  stats = () => this.req<Stats>('/api/stats');
  profile = () => this.req<Profile>('/api/profile');
  saveProfile = (p: Pick<Profile, 'name' | 'facts'>) => this.json<Profile>('/api/profile', 'PUT', p);
  sources = () => this.req<Source[]>('/api/sources');
  deleteSource = (id: string) => this.req<null>(`/api/sources/${id}`, { method: 'DELETE' });
  reindex = (id: string) => this.req<Source>(`/api/sources/${id}/reindex`, { method: 'POST' });
  assets = async (id: string) => (await this.req<Asset[]>(`/api/sources/${id}/assets`)).map((a) => ({ ...a, url: this.abs(a.url) }));
  addNote = (title: string, text: string) => this.json<Source>('/api/notes', 'POST', { title, text });
  search = (query: string, k = 8) => this.json<SearchHit[]>('/api/search', 'POST', { query, k });
  conversations = () => this.req<Conversation[]>('/api/conversations');
  messages = (id: string) => this.req<Message[]>(`/api/conversations/${id}/messages`);
  rename = (id: string, title: string) => this.json<{ title: string }>(`/api/conversations/${id}`, 'PATCH', { title });
  deleteConversation = (id: string) => this.req<null>(`/api/conversations/${id}`, { method: 'DELETE' });

  /** Dictation: the recorder's .m4a goes to the API (Groq Whisper, local fallback). */
  transcribe = (uri: string) =>
    this.multipart<Transcription>('/api/transcribe', 'audio', { uri, name: 'speech.m4a', type: 'audio/m4a' });

  /** LiveKit room token; the voice agent joins the room. A loopback URL is pointed at the server host. */
  voiceSession = async (conversationId: string | null, opening?: string | null) => {
    const s = await this.json<VoiceSession>('/api/voice/session', 'POST', {
      conversation_id: conversationId,
      opening: opening?.trim() || null,
    });
    const host = this.base.replace(/^https?:\/\//i, '').replace(/:\d+$/, '');
    const url = s.url.replace(/^(wss?:\/\/)(127\.0\.0\.1|localhost|\[::1\])(?=[:/]|$)/i, `$1${host}`);
    return { ...s, url };
  };

  artifact = async (id: string) => {
    const a = await this.req<Artifact>(`/api/artifacts/${id}`);
    return { ...a, url: this.abs(a.url) };
  };

  async fileUrl(sourceId: string): Promise<string> {
    const { url } = await this.req<{ url: string }>(`/api/sources/${sourceId}/link`);
    return this.abs(url);
  }

  upload(file: LocalFile, onProgress?: (fraction: number) => void): Promise<Source> {
    return this.multipart<Source>('/api/sources', 'file', file, onProgress);
  }

  /** Multipart POST with XHR (RN FormData takes {uri,name,type}; XHR reports upload progress). */
  private multipart<T>(path: string, field: string, file: LocalFile, onProgress?: (f: number) => void): Promise<T> {
    const form = new FormData();
    form.append(field, file as unknown as Blob);
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${this.base}${path}`);
      xhr.setRequestHeader('Authorization', `Bearer ${this.key}`);
      if (onProgress) xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
      xhr.onerror = () => reject(this.unreachable());
      xhr.onload = () => {
        let body: { detail?: unknown } = {};
        try {
          body = JSON.parse(xhr.responseText);
        } catch {}
        if (xhr.status === 401) this.onUnauthorized();
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as T);
        else reject(new ApiError(xhr.status, typeof body.detail === 'string' ? body.detail : xhr.statusText || 'Upload failed'));
      };
      xhr.send(form);
    });
  }

  /** POST /api/chat and yield parsed server-sent events as they arrive (expo/fetch streams bodies). */
  async *chat(body: { message: string; conversation_id: string | null }, signal: AbortSignal): AsyncGenerator<ChatEvent> {
    let res: Awaited<ReturnType<typeof streamFetch>>;
    try {
      res = await streamFetch(`${this.base}/api/chat`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${this.key}`, 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body),
        signal,
      });
    } catch {
      if (signal.aborted) return;
      throw this.unreachable();
    }
    if (res.status === 401) this.onUnauthorized();
    if (!res.ok || !res.body) {
      const detail = await res
        .json()
        .then((b: { detail?: unknown }) => b.detail)
        .catch(() => res.statusText);
      throw new ApiError(res.status, String(detail ?? `HTTP ${res.status}`));
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
        let cut: number;
        while ((cut = buf.indexOf('\n\n')) >= 0) {
          const raw = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          let event = '';
          const data: string[] = [];
          for (const line of raw.split('\n')) {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
          }
          if (event && data.length) yield { event, data: JSON.parse(data.join('\n')) } as ChatEvent;
        }
      }
    } catch (e) {
      if (signal.aborted) return;
      throw e;
    }
  }
}
