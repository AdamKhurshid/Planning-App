/** Notes tab: Markdown notes with a Google-Docs-style editor (toolbar, live
 * preview, autosave, picture uploads with alt text) and the special AI
 * section — the agent's Memory and Chat transcript, auto-synced. */
import { Ionicons } from "@expo/vector-icons";
import { useFocusEffect } from "expo-router";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Image,
  Pressable,
  ScrollView,
  Text,
  TextInput,
  TextInputInstance,
  View,
} from "react-native";

import { notesApi, type AiNote, type NoteEntry } from "@/api/notes";
import { Markdown } from "@/components/markdown";
import { Screen } from "@/components/ui";
import { colors } from "@/theme";

type EditorNote =
  | { kind: "user"; id: number; title: string; body: string }
  | { kind: "ai"; key: string; title: string; body: string };

/** Insert `snippet` at the cursor (or replace the selection). */
function splice(text: string, selection: { start: number; end: number }, snippet: string): {
  text: string;
  cursor: number;
} {
  const start = Math.min(selection.start ?? 0, text.length);
  const end = Math.min(selection.end ?? start, text.length);
  return { text: text.slice(0, start) + snippet + text.slice(end), cursor: start + snippet.length };
}

const TOOLBAR: { label: string; title: string; wrap?: [string, string]; prefix?: string }[] = [
  { label: "B", title: "Bold", wrap: ["**", "**"] },
  { label: "I", title: "Italic", wrap: ["*", "*"] },
  { label: "H1", title: "Heading", prefix: "# " },
  { label: "H2", title: "Subheading", prefix: "## " },
  { label: "•", title: "Bullet list", prefix: "- " },
  { label: "1.", title: "Numbered list", prefix: "1. " },
  { label: "</>", title: "Code", wrap: ["`", "`"] },
  { label: "🔗", title: "Link", wrap: ["[", "](https://)"] },
];

export default function NotesScreen() {
  const [notes, setNotes] = useState<NoteEntry[]>([]);
  const [aiNotes, setAiNotes] = useState<AiNote[]>([]);
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<EditorNote | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [mine, ai] = await Promise.all([notesApi.list(query ? { q: query } : undefined), notesApi.aiNotes()]);
      setNotes(mine.notes);
      setAiNotes(ai.notes);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load notes.");
    } finally {
      setLoading(false);
    }
  }, [query]);

  useFocusEffect(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

  const createNote = useCallback(async () => {
    const res = await notesApi.create({ title: "Untitled note", body: "", category: "general" });
    setEditor({ kind: "user", id: res.note.id, title: res.note.title, body: res.note.body });
    void refresh();
  }, []);

  if (editor) {
    return <NoteEditor editor={editor} onClose={() => { setEditor(null); void refresh(); }} />;
  }

  return (
    <Screen>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 10 }}>
        <TextInput
          value={query}
          onChangeText={setQuery}
          placeholder="Search notes…"
          placeholderTextColor={colors.muted}
          style={{
            flex: 1, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border,
            borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8, color: colors.text, fontSize: 14,
          }}
        />
        <Pressable onPress={() => void createNote()} style={{ backgroundColor: colors.primary, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 9 }}>
          <Ionicons name="add" size={18} color={colors.onPrimary} />
        </Pressable>
      </View>

      {error ? <Text style={{ color: colors.danger, fontSize: 13, marginBottom: 8 }}>{error}</Text> : null}

      <ScrollView style={{ flex: 1 }}>
        {/* --- AI section --- */}
        <Text style={{ fontSize: 13, fontWeight: "700", color: colors.muted, marginTop: 4, marginBottom: 6 }}>
          AI · auto-synced
        </Text>
        {aiNotes.map((ai) => (
          <Pressable
            key={ai.id}
            onPress={() => setEditor({ kind: "ai", key: ai.id, title: ai.title, body: ai.body })}
            style={{
              backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border,
              borderLeftWidth: 3, borderLeftColor: colors.primary,
              borderRadius: 12, padding: 12, marginBottom: 8,
            }}
          >
            <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
              <Ionicons name="sparkles-outline" size={14} color={colors.primary} />
              <Text style={{ fontSize: 14, fontWeight: "700", color: colors.text }}>{ai.title}</Text>
              <Text style={{ fontSize: 11, color: colors.muted }}>· auto-synced · read-only</Text>
            </View>
            <Text numberOfLines={2} style={{ fontSize: 12, color: colors.muted, marginTop: 4 }}>
              {ai.body.split("\n").filter((l) => l.trim() && !l.trim().startsWith("#")).slice(1, 3).join(" ") ?? ""}
            </Text>
          </Pressable>
        ))}

        {/* --- user notes --- */}
        <Text style={{ fontSize: 13, fontWeight: "700", color: colors.muted, marginVertical: 6 }}>
          Your notes {notes.length ? `(${notes.length})` : ""}
        </Text>
        {loading ? <Text style={{ color: colors.muted, fontSize: 13 }}>Loading…</Text> : null}
        {!loading && notes.length === 0 ? (
          <Text style={{ color: colors.muted, fontSize: 13 }}>
            No notes yet — tap + to write your first Markdown note.
          </Text>
        ) : null}
        {notes.map((note) => (
          <Pressable
            key={note.id}
            onPress={() => setEditor({ kind: "user", id: note.id, title: note.title, body: note.body })}
            style={{ backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 12, padding: 12, marginBottom: 8 }}
          >
            <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
              {note.pinned ? <Ionicons name="star" size={13} color={colors.holiday} /> : null}
              <Text style={{ fontSize: 14, fontWeight: "700", color: colors.text, flex: 1 }}>{note.title}</Text>
              {note.category ? (
                <Text style={{ fontSize: 11, color: colors.muted, backgroundColor: colors.bg, borderRadius: 6, paddingHorizontal: 6, paddingVertical: 2 }}>
                  {note.category}
                </Text>
              ) : null}
            </View>
            {note.preview ? (
              <Text numberOfLines={2} style={{ fontSize: 12, color: colors.muted, marginTop: 4 }}>{note.preview}</Text>
            ) : null}
            <Text style={{ fontSize: 11, color: colors.muted, marginTop: 4 }}>
              edited {note.updated_at.slice(0, 16).replace("T", " ")}
            </Text>
          </Pressable>
        ))}
      </ScrollView>
    </Screen>
  );
}

function NoteEditor({ editor, onClose }: { editor: EditorNote; onClose: () => void }) {
  const [title, setTitle] = useState(editor.title);
  const [body, setBody] = useState(editor.body);
  const [showPreview, setShowPreview] = useState(editor.kind === "ai");
  const [selection, setSelection] = useState({ start: 0, end: 0 });
  const [altText, setAltText] = useState<string | null>(null); // holds pending file
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [saveState, setSaveState] = useState<"saved" | "saving" | "dirty">("saved");
  const [notice, setNotice] = useState<string | null>(null);
  const bodyRef = useRef<TextInputInstance | null>(null);
  const fileRef = useRef<any>(null);
  const dirtyRef = useRef({ title, body });
  const readonly = editor.kind === "ai";
  dirtyRef.current = { title, body };

  // Autosave (user notes only): debounce 800ms after the last keystroke.
  useEffect(() => {
    if (readonly || editor.kind !== "user") return;
    if (title === editor.title && body === editor.body) return;
    setSaveState("dirty");
    const timer = setTimeout(async () => {
      setSaveState("saving");
      try {
        await notesApi.update(editor.id, { title, body });
        setSaveState("saved");
      } catch (err) {
        setSaveState("dirty");
        setNotice(err instanceof Error ? err.message : "Save failed.");
      }
    }, 800);
    return () => clearTimeout(timer);
  }, [title, body, readonly, editor]);

  const applySnippet = useCallback((snippet: string, wrapSel?: (sel: string) => string) => {
    const current = dirtyRef.current.body;
    const sel = { start: selection.start, end: selection.end };
    let next: string;
    if (wrapSel && sel.start !== sel.end) {
      const inner = current.slice(sel.start, sel.end);
      next = splice(current, sel, wrapSel(inner)).text;
    } else {
      next = splice(current, sel, snippet).text;
    }
    setBody(next);
    requestAnimationFrame(() => {
      bodyRef.current?.focus();
      const cursor = sel.start + snippet.length;
      bodyRef.current?.setSelection?.(cursor, cursor);
    });
  }, [selection]);

  const insertImageMarkdown = useCallback((url: string, alt: string) => {
    applySnippet(`\n![${alt}](${url})\n`);
  }, [applySnippet]);

  const pickFile = () => {
    if (fileRef.current) {
      (fileRef.current as HTMLInputElement).click();
    }
  };

  const onFileChosen = (event: any) => {
    const file: File | undefined = event.target?.files?.[0];
    if (file) {
      setPendingFile(file);
      setAltText(""); // opens the alt-text modal
    }
    event.target.value = "";
  };

  const confirmAlt = async () => {
    const alt = (altText ?? "").trim();
    if (!alt || !pendingFile) { setAltText(null); setPendingFile(null); return; }
    try {
      const res = await notesApi.uploadImage(pendingFile, alt);
      insertImageMarkdown(res.url, res.alt);
      setNotice(null);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Upload failed.");
    }
    setAltText(null);
    setPendingFile(null);
  };

  const toolButton = (spec: (typeof TOOLBAR)[number]) => (
    <Pressable
      key={spec.label}
      onPress={() => {
        if (spec.wrap) applySnippet(spec.wrap[0], (sel) => `${spec.wrap![0]}${sel}${spec.wrap![1]}`);
        else if (spec.prefix) applySnippet(`\n${spec.prefix}`);
      }}
      style={{ backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 9, paddingVertical: 6, marginRight: 6 }}
    >
      <Text style={{ fontSize: 13, fontWeight: "700", color: colors.text }}>{spec.label}</Text>
    </Pressable>
  );

  return (
    <Screen>
      {/* header */}
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 10 }}>
        <Pressable onPress={() => { if (saveState !== "saving") onClose(); }} style={{ padding: 6 }}>
          <Ionicons name="arrow-back" size={20} color={colors.text} />
        </Pressable>
        <Text style={{ flex: 1, fontSize: 15, fontWeight: "700", color: colors.text }} numberOfLines={1}>
          {title || "Untitled note"}
        </Text>
        {!readonly ? (
          <>
            <Text style={{ fontSize: 11, color: colors.muted }}>
              {saveState === "saving" ? "Saving…" : saveState === "dirty" ? "Unsaved" : "Saved"}
            </Text>
            <Pressable onPress={() => setShowPreview((p) => !p)} style={{ backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 10, paddingVertical: 6 }}>
              <Ionicons name={showPreview ? "create-outline" : "eye-outline"} size={15} color={colors.text} />
            </Pressable>
          </>
        ) : (
          <Ionicons name="lock-closed-outline" size={14} color={colors.muted} />
        )}
      </View>

      {notice ? <Text style={{ color: colors.danger, fontSize: 12, marginBottom: 6 }}>{notice}</Text> : null}

      {/* toolbar */}
      {!readonly && !showPreview ? (
        <View style={{ flexDirection: "row", flexWrap: "wrap", alignItems: "center", marginBottom: 8 }}>
          {TOOLBAR.map(toolButton)}
          <Pressable onPress={pickFile} style={{ backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 9, paddingVertical: 6, marginRight: 6 }}>
            <Ionicons name="image-outline" size={14} color={colors.text} />
          </Pressable>
        </View>
      ) : null}

      {/* hidden web file input for picture uploads */}
      {!readonly ? (
        <View>
          <input
            ref={fileRef as any}
            type="file"
            accept="image/png,image/jpeg,image/gif,image/webp"
            style={{ display: "none" }}
            onChange={onFileChosen}
          />
        </View>
      ) : null}

      {showPreview || readonly ? (
        <ScrollView style={{ flex: 1 }}>
          {editor.kind === "user" ? (
            <Text style={{ fontSize: 22, fontWeight: "700", color: colors.text, marginBottom: 6 }}>{title}</Text>
          ) : null}
          <Markdown content={body} />
        </ScrollView>
      ) : (
        <>
          <TextInput
            value={title}
            onChangeText={setTitle}
            placeholder="Note title"
            placeholderTextColor={colors.muted}
            style={{ fontSize: 22, fontWeight: "700", color: colors.text, marginBottom: 8 }}
          />
          <TextInput
            ref={bodyRef}
            value={body}
            onChangeText={setBody}
            onSelectionChange={(e) => setSelection(e.nativeEvent.selection)}
            multiline
            placeholder="Write Markdown here…"
            placeholderTextColor={colors.muted}
            style={{
              flex: 1, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border,
              borderRadius: 12, padding: 12, color: colors.text, fontSize: 14, lineHeight: 22,
            }}
          />
        </>
      )}

      {/* alt-text modal */}
      {altText !== null ? (
        <View style={{ position: "absolute", left: 0, right: 0, top: 0, bottom: 0, backgroundColor: "rgba(17,24,39,0.45)", justifyContent: "center", padding: 24 }}>
          <View style={{ backgroundColor: colors.card, borderRadius: 14, padding: 16 }}>
            <Text style={{ fontSize: 14, fontWeight: "700", color: colors.text, marginBottom: 6 }}>Describe the picture (alt text)</Text>
            <Text style={{ fontSize: 12, color: colors.muted, marginBottom: 10 }}>
              Alt text keeps the note readable and accessible — it is required.
            </Text>
            <TextInput
              value={altText}
              onChangeText={setAltText}
              autoFocus
              placeholder="e.g. Whiteboard sketch of the launch timeline"
              placeholderTextColor={colors.muted}
              style={{ borderWidth: 1, borderColor: colors.border, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8, color: colors.text, fontSize: 14 }}
            />
            <View style={{ flexDirection: "row", gap: 8, marginTop: 12 }}>
              <Pressable onPress={() => void confirmAlt()} style={{ backgroundColor: colors.primary, borderRadius: 10, paddingHorizontal: 14, paddingVertical: 8 }}>
                <Text style={{ color: colors.onPrimary, fontSize: 13 }}>Insert image</Text>
              </Pressable>
              <Pressable onPress={() => { setAltText(null); setPendingFile(null); }} style={{ borderWidth: 1, borderColor: colors.border, borderRadius: 10, paddingHorizontal: 14, paddingVertical: 8 }}>
                <Text style={{ color: colors.text, fontSize: 13 }}>Cancel</Text>
              </Pressable>
            </View>
          </View>
        </View>
      ) : null}
    </Screen>
  );
}
