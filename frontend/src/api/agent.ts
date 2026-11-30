/** Agent API: status, history, streaming chat (NDJSON), undo, model switch,
 * and memory/chat clearing. Streaming uses a raw fetch because the generic
 * api() helper JSON-stringifies bodies and buffers responses. */
import { api, API_URL, getAuthToken } from "./client";

export interface ToolCallEntry {
  tool: string;
  arguments?: Record<string, unknown>;
  ok?: boolean;
  duplicate?: boolean;
  summary?: string;
  error?: string;
  ids?: Record<string, number>;
}

export interface AgentMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  tool_calls?: ToolCallEntry[];
  backup?: string | null;
  ts: string;
}

export interface OllamaStatus {
  ok: boolean;
  version?: string;
  pulled?: boolean;
  models?: number;
  error?: string;
  detail?: string;
}

export interface AgentStatus {
  model: string;
  env_default: string;
  mode: string;
  ollama: OllamaStatus;
  memory_entries: number;
  messages: number;
}

export interface ModelInfo {
  name: string;
  size: number;
  family: string;
}

export type StreamEvent =
  | { type: "meta"; model: string; mode: string }
  | { type: "thinking"; round: number }
  | { type: "delta"; text: string }
  | { type: "round_reset" }
  | { type: "tool"; entry: ToolCallEntry }
  | { type: "done"; assistant: AgentMessage; mode: string; rounds: number; undoable: boolean }
  | { type: "error"; code: string; detail: string };

export const agentApi = {
  status: () => api<AgentStatus>("/api/agent/status/"),
  messages: () =>
    api<{ mode: string | null; messages: AgentMessage[]; undoable_ids: number[] }>(
      "/api/agent/messages/",
    ),
  undo: (messageId: number) =>
    api<{ ok: boolean; restored_from?: string; error?: string }>("/api/agent/undo/", {
      method: "POST",
      body: { message_id: messageId },
    }),
  reset: () => api<{ ok: boolean }>("/api/agent/reset/", { method: "POST", body: {} }),
  clearMemory: () =>
    api<{ ok: boolean; removed: number }>("/api/agent/clear-memory/", {
      method: "POST",
      body: {},
    }),
  models: () =>
    api<{ models: ModelInfo[]; active: string; env_default: string }>("/api/agent/models/"),
  setModel: (model: string) =>
    api<{ ok: boolean; active: string; mode: string }>("/api/agent/model/", {
      method: "POST",
      body: { model },
    }),

  /** Stream one agent turn; calls onEvent per NDJSON line as it arrives. */
  streamChat: async (
    message: string,
    onEvent: (event: StreamEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> => {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      // DRF content negotiation must accept this; the response body is NDJSON.
      Accept: "application/json",
    };
    const token = getAuthToken();
    if (token) headers.Authorization = `Token ${token}`;
    const res = await fetch(`${API_URL}/api/agent/chat/stream/`, {
      method: "POST",
      headers,
      body: JSON.stringify({ message }),
      signal,
    });
    if (!res.ok || !res.body) {
      throw new Error(`The agent could not be reached (HTTP ${res.status}).`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          onEvent(JSON.parse(line) as StreamEvent);
        } catch {
          // skip malformed partial lines
        }
      }
    }
  },
};

export function formatModelSize(bytes: number): string {
  if (!bytes) return "";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  return `${Math.round(bytes / 1e6)} MB`;
}
