/** Notes API: Markdown note CRUD, picture uploads (alt text required), and
 * the special AI section (Memory / Chat notes synthesized by the backend). */
import { api, API_URL, getAuthToken } from "./client";

export interface NoteEntry {
  id: number;
  title: string;
  body: string;
  category: string;
  pinned: boolean;
  preview: string;
  created_at: string;
  updated_at: string;
}

export interface AiNote {
  id: string; // "ai:memory" | "ai:chat"
  title: string;
  category: "ai";
  body: string;
  readonly: boolean;
  updated_at: string;
}

export const notesApi = {
  list: (params?: { category?: string; q?: string }) =>
    api<{ notes: NoteEntry[] }>("/api/notes/", { params }),
  get: (id: number) => api<{ note: NoteEntry }>(`/api/notes/${id}/`),
  create: (body: { title?: string; body?: string; category?: string }) =>
    api<{ note: NoteEntry }>("/api/notes/", { method: "POST", body }),
  update: (id: number, body: { title?: string; body?: string; pinned?: boolean }) =>
    api<{ note: NoteEntry }>(`/api/notes/${id}/`, { method: "PATCH", body }),
  remove: (id: number) => api<{ ok: boolean }>(`/api/notes/${id}/`, { method: "DELETE" }),
  aiNotes: () => api<{ notes: AiNote[] }>("/api/notes/ai/"),

  /** Upload one picture; `alt` is required server-side. `image` is a File on
   * web. Never set Content-Type manually — the browser adds the boundary. */
  uploadImage: async (image: File, alt: string): Promise<{ url: string; alt: string }> => {
    const form = new FormData();
    form.append("image", image);
    form.append("alt", alt);
    const headers: Record<string, string> = { Accept: "application/json" };
    const token = getAuthToken();
    if (token) headers.Authorization = `Token ${token}`;
    const res = await fetch(`${API_URL}/api/notes/images/`, {
      method: "POST",
      headers,
      body: form,
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}) as { error?: string });
      throw new Error(data.error ?? `Upload failed (HTTP ${res.status})`);
    }
    return (await res.json()) as { url: string; alt: string };
  },
};
