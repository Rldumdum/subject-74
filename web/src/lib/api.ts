export const API_BASE = (process.env.NEXT_PUBLIC_SUBJECT74_API ?? "http://127.0.0.1:8100").replace(/\/$/, "");

/** Exact area to highlight: fractions of the page/image, top-left origin. page_index null = whole image. */
export type Region = { page_index: number | null; bbox: [number, number, number, number] };

export type Asset = {
  id: string;
  page_index: number | null;
  kind: "page_scan" | "figure";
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

/** A file Subject 74 made in the chat (page, document, diagram, code or PDF). */
export type ArtifactKind = "html" | "markdown" | "svg" | "code" | "pdf";
export type ArtifactRef = { id: string; title: string; kind: ArtifactKind; language?: string | null; filename: string; size: number };
export type Artifact = ArtifactRef & { content?: string; url: string; created_at: string };

export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  created_at?: string;
  /** Said out loud in Talk mode. */
  voice?: boolean;
  /** The answer was cut off (the user spoke over it or left mid-reply). */
  interrupted?: boolean;
  artifacts?: ArtifactRef[];
  // client-side streaming state
  pending?: boolean;
  stage?: Stage | null;
  /** What she's doing with a tool right now, e.g. "Opening the browser". */
  toolLabel?: string | null;
  /** A live transcript line from a call (not saved yet). */
  live?: boolean;
  sources?: SourcePreview[];
  error?: string;
  usage?: Usage | null;
};

export type Conversation = { id: string; title: string; created_at: string; updated_at: string };

export type Source = {
  id: string;
  kind: "pdf" | "docx" | "text" | "markdown" | "image" | "conversation";
  title: string;
  filename: string | null;
  status: "queued" | "processing" | "ready" | "failed";
  error: string | null;
  meta: {
    pages?: number;
    chunks?: number;
    needs_ocr_pages?: number[];
    ocr_pages?: number[];
    images?: number;
    ocr_chunks?: number;
    progress?: { stage: "reading" | "pages" | "embedding"; done: number; total: number };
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
/** What Subject 74 has learned about the user (updated in the background; editable). */
export type Profile = { name: string | null; facts: string[]; updated_at: string | null };
export type Stage = "thinking" | "searching" | "answering" | "tool";

export type ChatEvent =
  | { event: "meta"; data: { conversation_id: string; user_message_id: string; title: string } }
  | { event: "status"; data: { stage: Stage; tool?: string; label?: string } }
  | { event: "artifact"; data: ArtifactRef }
  | { event: "sources"; data: { sources: SourcePreview[] } }
  | { event: "delta"; data: { text: string } }
  | { event: "citation"; data: Citation }
  | {
      event: "done";
      data: {
        message_id: string;
        conversation_id: string;
        citations: Citation[];
        artifacts?: ArtifactRef[];
        stop_reason: string | null;
        usage: Usage | null;
      };
    }
  | { event: "error"; data: { message: string } };

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export class Api {
  constructor(private key: string, private onUnauthorized: () => void = () => {}) {}

  private async req<T>(path: string, init: RequestInit = {}): Promise<T> {
    let res: Response;
    try {
      res = await fetch(`${API_BASE}${path}`, {
        ...init,
        headers: { Authorization: `Bearer ${this.key}`, ...(init.headers ?? {}) },
      });
    } catch {
      throw new ApiError(0, `Can't reach Subject 74 at ${API_BASE}. Is \`uv run subject74 serve\` running?`);
    }
    if (res.status === 401) {
      this.onUnauthorized();
      throw new ApiError(401, "Invalid API key");
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new ApiError(res.status, typeof body.detail === "string" ? body.detail : res.statusText);
    }
    return (res.status === 204 ? null : await res.json()) as T;
  }

  private json<T>(path: string, method: string, body: unknown) {
    return this.req<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }

  me = () => this.req<Me>("/api/me");
  stats = () => this.req<Stats>("/api/stats");
  profile = () => this.req<Profile>("/api/profile");
  saveProfile = (p: Pick<Profile, "name" | "facts">) => this.json<Profile>("/api/profile", "PUT", p);
  sources = () => this.req<Source[]>("/api/sources");
  deleteSource = (id: string) => this.req<null>(`/api/sources/${id}`, { method: "DELETE" });
  reindex = (id: string) => this.req<Source>(`/api/sources/${id}/reindex`, { method: "POST" });
  assets = async (id: string) =>
    (await this.req<Asset[]>(`/api/sources/${id}/assets`)).map((a) => ({ ...a, url: `${API_BASE}${a.url}` }));
  addNote = (title: string, text: string) => this.json<Source>("/api/notes", "POST", { title, text });
  search = (query: string, k = 8) => this.json<SearchHit[]>("/api/search", "POST", { query, k });
  conversations = () => this.req<Conversation[]>("/api/conversations");
  messages = (id: string) => this.req<Message[]>(`/api/conversations/${id}/messages`);
  rename = (id: string, title: string) => this.json<{ title: string }>(`/api/conversations/${id}`, "PATCH", { title });
  deleteConversation = (id: string) => this.req<null>(`/api/conversations/${id}`, { method: "DELETE" });
  /** Push-to-talk: local Whisper on the API host. */
  transcribe = (audio: Blob) => {
    const form = new FormData();
    form.append("audio", audio, `speech.${audio.type.includes("ogg") ? "ogg" : audio.type.includes("mp4") ? "m4a" : "webm"}`);
    return this.req<Transcription>("/api/transcribe", { method: "POST", body: form });
  };
  /** LiveKit room token; the Subject 74 voice agent joins the room. */
  voiceSession = (conversationId: string | null) =>
    this.json<VoiceSession>("/api/voice/session", "POST", { conversation_id: conversationId });

  /** An artifact with its content (text kinds) and a short-lived signed file URL. */
  artifact = async (id: string) => {
    const a = await this.req<Artifact>(`/api/artifacts/${id}`);
    return { ...a, url: `${API_BASE}${a.url}` };
  };

  async fileUrl(sourceId: string): Promise<string> {
    const { url } = await this.req<{ url: string }>(`/api/sources/${sourceId}/link`);
    return `${API_BASE}${url}`;
  }

  /** Upload with progress (fetch can't report upload progress, so this uses XHR). */
  upload(file: File, onProgress?: (fraction: number) => void): Promise<Source> {
    const form = new FormData();
    form.append("file", file);
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/sources`);
      xhr.setRequestHeader("Authorization", `Bearer ${this.key}`);
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
      xhr.onerror = () => reject(new ApiError(0, `Can't reach Subject 74 at ${API_BASE}.`));
      xhr.onload = () => {
        let body: { detail?: unknown } & Partial<Source> = {};
        try {
          body = JSON.parse(xhr.responseText);
        } catch {}
        if (xhr.status === 401) this.onUnauthorized();
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as Source);
        else reject(new ApiError(xhr.status, typeof body.detail === "string" ? body.detail : xhr.statusText || "Upload failed"));
      };
      xhr.send(form);
    });
  }

  /** POST /api/chat and yield parsed server-sent events as they arrive. */
  async *chat(body: { message: string; conversation_id: string | null }, signal: AbortSignal): AsyncGenerator<ChatEvent> {
    let res: Response;
    try {
      res = await fetch(`${API_BASE}/api/chat`, {
        method: "POST",
        headers: { Authorization: `Bearer ${this.key}`, "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      });
    } catch (e) {
      if (signal.aborted) return;
      throw new ApiError(0, `Can't reach Subject 74 at ${API_BASE}.` + (e instanceof Error ? "" : ""));
    }
    if (res.status === 401) this.onUnauthorized();
    if (!res.ok || !res.body) {
      const detail = await res.json().then((b) => b.detail).catch(() => res.statusText);
      throw new ApiError(res.status, String(detail));
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
        let cut: number;
        while ((cut = buf.indexOf("\n\n")) >= 0) {
          const raw = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          let event = "";
          const data: string[] = [];
          for (const line of raw.split("\n")) {
            if (line.startsWith("event:")) event = line.slice(6).trim();
            else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
          }
          if (event && data.length) yield { event, data: JSON.parse(data.join("\n")) } as ChatEvent;
        }
      }
    } catch (e) {
      if (signal.aborted) return;
      throw e;
    }
  }
}
