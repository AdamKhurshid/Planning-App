/** Agent tab: live-streaming chat with the local Gemma model, tool-call chips,
 * undo, model switching (from `ollama list`), New chat and Clear memory. */
import { Ionicons } from "@expo/vector-icons";
import { useFocusEffect } from "expo-router";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Animated,
  Pressable,
  ScrollView,
  ScrollViewInstance,
  Text,
  TextInput,
  View,
} from "react-native";

import { agentApi, formatModelSize, type AgentMessage, type AgentStatus, type ModelInfo, type ToolCallEntry } from "@/api/agent";
import { Screen } from "@/components/ui";
import { colors } from "@/theme";

/** Three pulsing dots — the "model is thinking" indicator. */
function ThinkingDots({ label }: { label: string }) {
  const anim = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(anim, { toValue: 1, duration: 900, useNativeDriver: true }),
        Animated.timing(anim, { toValue: 0, duration: 900, useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [anim]);
  const phase = (offset: number) =>
    anim.interpolate({ inputRange: [0, 0.5, 1], outputRange: [0.25, 1, 0.25] });
  const opacity0 = anim.interpolate({ inputRange: [0, 0.33, 0.66, 1], outputRange: [0.25, 1, 0.25, 0.25] });
  const opacity1 = anim.interpolate({ inputRange: [0, 0.33, 0.66, 1], outputRange: [0.25, 0.25, 1, 0.25] });
  const opacity2 = anim.interpolate({ inputRange: [0, 0.33, 0.66, 1], outputRange: [1, 0.25, 0.25, 1] });
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 8, paddingVertical: 8 }}>
      <View style={{ flexDirection: "row", gap: 4 }}>
        {[opacity0, opacity1, opacity2].map((o, i) => (
          <Animated.View key={i} style={{ width: 7, height: 7, borderRadius: 4, backgroundColor: colors.primary, opacity: o }} />
        ))}
      </View>
      <Text style={{ color: colors.muted, fontSize: 13 }}>{label}</Text>
    </View>
  );
}

function ToolChip({ entry }: { entry: ToolCallEntry }) {
  const ok = entry.ok !== false;
  const tint = entry.ok === false ? colors.danger : entry.duplicate ? colors.muted : colors.success;
  return (
    <View
      style={{
        flexDirection: "row", alignItems: "center", gap: 6, flexWrap: "wrap",
        backgroundColor: colors.bg, borderRadius: 8, paddingHorizontal: 8, paddingVertical: 4,
        marginVertical: 2, alignSelf: "flex-start",
      }}
    >
      <Ionicons name={ok ? (entry.duplicate ? "copy-outline" : "checkmark") : "close"} size={13} color={tint} />
      <Text style={{ fontSize: 12, color: colors.text }}>
        {entry.tool}
        {entry.summary ? ` — ${entry.summary}` : ""}
      </Text>
      {entry.error ? <Text style={{ fontSize: 12, color: colors.danger }}>{entry.error}</Text> : null}
    </View>
  );
}

function Bubble({ message, onUndo }: { message: AgentMessage; onUndo: (id: number) => void }) {
  const isUser = message.role === "user";
  return (
    <View style={{ marginVertical: 6 }}>
      <View
        style={{
          maxWidth: "88%",
          backgroundColor: isUser ? colors.primary : colors.card,
          borderRadius: 14,
          paddingHorizontal: 12,
          paddingVertical: 8,
          alignSelf: isUser ? "flex-end" : "flex-start",
        }}
      >
        <Text style={{ color: isUser ? colors.onPrimary : colors.text, fontSize: 14, lineHeight: 21 }}>
          {message.content}
        </Text>
      </View>
      {message.tool_calls?.length ? (
        <View style={{ marginTop: 4 }}>
          {message.tool_calls.map((entry, i) => (
            <ToolChip key={i} entry={entry} />
          ))}
        </View>
      ) : null}
      {message.backup ? (
        <Pressable
          onPress={() => onUndo(message.id)}
          style={{ flexDirection: "row", alignItems: "center", gap: 4, marginTop: 4, alignSelf: "flex-start" }}
        >
          <Ionicons name="arrow-undo-outline" size={13} color={colors.muted} />
          <Text style={{ fontSize: 12, color: colors.muted }}>Undo changes</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

function Confirm({ text, onYes, onNo }: { text: string; onYes: () => void; onNo: () => void }) {
  return (
    <View style={{ backgroundColor: colors.bg, borderRadius: 12, padding: 12, marginVertical: 8 }}>
      <Text style={{ color: colors.text, fontSize: 13, marginBottom: 8 }}>{text}</Text>
      <View style={{ flexDirection: "row", gap: 8 }}>
        <Pressable onPress={onYes} style={{ backgroundColor: colors.danger, borderRadius: 8, paddingHorizontal: 12, paddingVertical: 6 }}>
          <Text style={{ color: colors.onPrimary, fontSize: 13 }}>Yes, do it</Text>
        </Pressable>
        <Pressable onPress={onNo} style={{ backgroundColor: colors.card, borderRadius: 8, paddingHorizontal: 12, paddingVertical: 6, borderWidth: 1, borderColor: colors.border }}>
          <Text style={{ color: colors.text, fontSize: 13 }}>Cancel</Text>
        </Pressable>
      </View>
    </View>
  );
}

export default function AgentScreen() {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [undoable, setUndoable] = useState<number[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [liveText, setLiveText] = useState("");
  const [liveTools, setLiveTools] = useState<ToolCallEntry[]>([]);
  const [thinkingLabel, setThinkingLabel] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [confirmAction, setConfirmAction] = useState<"reset" | "memory" | null>(null);
  const [modelMenu, setModelMenu] = useState(false);
  const [models, setModels] = useState<ModelInfo[] | null>(null);
  const scrollRef = useRef<ScrollViewInstance | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [s, m] = await Promise.all([agentApi.status(), agentApi.messages()]);
      setStatus(s);
      setMessages(m.messages);
      setUndoable(m.undoable_ids);
    } catch {
      setErrorMsg("Could not reach the backend.");
    }
  }, []);

  useFocusEffect(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

  useEffect(() => {
    scrollRef.current?.scrollToEnd({ animated: true });
  }, [messages, liveText, liveTools]);

  const send = useCallback(async () => {
    const text = input.trim();
    if (!text || streaming) return;
    setInput("");
    setErrorMsg(null);
    setStreaming(true);
    setLiveText("");
    setLiveTools([]);
    setThinkingLabel("Gemma is thinking");
    const userMsg: AgentMessage = { id: -Date.now(), role: "user", content: text, ts: "" };
    setMessages((prev) => [...prev, userMsg]);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await agentApi.streamChat(text, (event) => {
        switch (event.type) {
          case "meta":
            break;
          case "thinking":
            setThinkingLabel(`Gemma is thinking (round ${event.round})`);
            break;
          case "delta":
            setThinkingLabel(null);
            setLiveText((prev) => prev + event.text);
            break;
          case "round_reset":
            // a round turned out to be a tool call — drop its provisional text
            setLiveText("");
            break;
          case "tool":
            setLiveTools((prev) => [...prev, event.entry]);
            break;
          case "done": {
            setMessages((prev) => {
              // swap the temporary user bubble for the persisted pair
              const withoutPlaceholder = prev.filter((m) => m.id !== userMsg.id);
              const persistedUser: AgentMessage = {
                id: event.assistant.id - 1,
                role: "user",
                content: text,
                ts: event.assistant.ts,
              };
              return [...withoutPlaceholder, persistedUser, event.assistant];
            });
            if (event.undoable) setUndoable((prev) => [...prev, event.assistant.id]);
            break;
          }
          case "error":
            setErrorMsg(event.detail || "The turn failed.");
            break;
        }
      }, controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) {
        setErrorMsg(err instanceof Error ? err.message : "Streaming failed.");
      }
    } finally {
      setStreaming(false);
      setThinkingLabel(null);
      setLiveText("");
      setLiveTools([]);
      abortRef.current = null;
      void refresh();
    }
  }, [input, streaming]);

  const undo = useCallback(async (id: number) => {
    const res = await agentApi.undo(id);
    if (!res.ok) setErrorMsg(res.error ?? "Nothing to undo.");
    void refresh();
  }, []);

  const switchModel = useCallback(async (name: string) => {
    setModelMenu(false);
    try {
      await agentApi.setModel(name);
      setErrorMsg(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Model switch failed.");
    }
    void refresh();
  }, []);

  const openModels = useCallback(async () => {
    setModelMenu((open) => !open);
    if (!models) {
      try {
        const res = await agentApi.models();
        setModels(res.models);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : "Could not list models.");
        setModelMenu(false);
      }
    }
  }, [models]);

  const modeLabel = status?.mode === "native" ? "native tools" : status?.mode === "json" ? "json mode" : "…";
  const dotColor = status?.ollama.ok ? (status.ollama.pulled === false ? colors.holiday : colors.success) : colors.danger;

  return (
    <Screen>
      {/* header: status dot + model switcher + history controls */}
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: 5 }}>
          <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: dotColor }} />
          <Text style={{ fontSize: 13, color: colors.muted }}>
            {status ? `${status.model} · ${modeLabel}` : "connecting…"}
          </Text>
        </View>
        <Pressable onPress={openModels} style={{ flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 8, paddingVertical: 4 }}>
          <Ionicons name="swap-horizontal" size={13} color={colors.primary} />
          <Text style={{ fontSize: 12, color: colors.text }}>Model</Text>
        </Pressable>
        <Pressable
          onPress={() => setConfirmAction("reset")}
          style={{ flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 8, paddingVertical: 4 }}
        >
          <Ionicons name="refresh-outline" size={13} color={colors.muted} />
          <Text style={{ fontSize: 12, color: colors.text }}>New chat</Text>
        </Pressable>
        <Pressable
          onPress={() => setConfirmAction("memory")}
          style={{ flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 8, paddingHorizontal: 8, paddingVertical: 4 }}
        >
          <Ionicons name="trash-outline" size={13} color={colors.muted} />
          <Text style={{ fontSize: 12, color: colors.text }}>Clear memory</Text>
        </Pressable>
      </View>

      {modelMenu ? (
        <View style={{ backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 12, marginBottom: 8, maxHeight: 220 }}>
          {models === null ? (
            <ActivityIndicator style={{ padding: 12 }} />
          ) : models.length === 0 ? (
            <Text style={{ padding: 12, color: colors.muted, fontSize: 13 }}>
              No models yet — run “ollama pull &lt;tag&gt;” in a terminal, then reopen.
            </Text>
          ) : (
            <ScrollView>
              {models.map((m) => (
                <Pressable
                  key={m.name}
                  onPress={() => void switchModel(m.name)}
                  style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingHorizontal: 12, paddingVertical: 9, borderTopWidth: 1, borderTopColor: colors.bg }}
                >
                  <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
                    {m.name === status?.model ? (
                      <Ionicons name="checkmark-circle" size={14} color={colors.success} />
                    ) : (
                      <Ionicons name="cube-outline" size={14} color={colors.muted} />
                    )}
                    <Text style={{ fontSize: 13, color: colors.text }}>{m.name}</Text>
                  </View>
                  <Text style={{ fontSize: 12, color: colors.muted }}>{formatModelSize(m.size)}</Text>
                </Pressable>
              ))}
            </ScrollView>
          )}
        </View>
      ) : null}

      {confirmAction ? (
        <Confirm
          text={
            confirmAction === "reset"
              ? "Start a new chat? The current conversation is cleared (data changes are kept — use Undo before this if needed)."
              : "Clear the agent's memory? All remembered notes are deleted. The chat stays."
          }
          onYes={async () => {
            const action = confirmAction;
            setConfirmAction(null);
            if (action === "reset") {
              await agentApi.reset();
              setMessages([]);
              setUndoable([]);
            } else {
              await agentApi.clearMemory();
            }
            void refresh();
          }}
          onNo={() => setConfirmAction(null)}
        />
      ) : null}

      {errorMsg ? (
        <View style={{ backgroundColor: colors.bg, borderRadius: 10, padding: 10, marginBottom: 6 }}>
          <Text style={{ color: colors.danger, fontSize: 13 }}>{errorMsg}</Text>
        </View>
      ) : null}

      <ScrollView ref={scrollRef} style={{ flex: 1 }}>
        {messages.length === 0 && !streaming ? (
          <Text style={{ color: colors.muted, fontSize: 13, paddingVertical: 12 }}>
            Ask the agent to plan, create or schedule — e.g. “Add a task called Read 10 pages”.
          </Text>
        ) : null}
        {messages.map((m) => (
          <Bubble key={m.id} message={m} onUndo={(id) => void undo(id)} />
        ))}
        {liveTools.length ? (
          <View style={{ marginVertical: 4 }}>
            {liveTools.map((entry, i) => (
              <ToolChip key={i} entry={entry} />
            ))}
          </View>
        ) : null}
        {liveText ? (
          <View style={{ marginVertical: 6 }}>
            <View style={{ maxWidth: "88%", backgroundColor: colors.card, borderRadius: 14, paddingHorizontal: 12, paddingVertical: 8, alignSelf: "flex-start" }}>
              <Text style={{ color: colors.text, fontSize: 14, lineHeight: 21 }}>{liveText}</Text>
            </View>
          </View>
        ) : null}
        {thinkingLabel ? <ThinkingDots label={thinkingLabel} /> : null}
        {streaming && !thinkingLabel ? <ThinkingDots label="Gemma is writing" /> : null}
      </ScrollView>

      <View style={{ flexDirection: "row", alignItems: "flex-end", gap: 8, paddingTop: 8 }}>
        <TextInput
          value={input}
          onChangeText={setInput}
          placeholder="Ask the agent to plan, create or schedule…"
          placeholderTextColor={colors.muted}
          multiline
          style={{
            flex: 1, minHeight: 42, maxHeight: 120, backgroundColor: colors.card,
            borderWidth: 1, borderColor: colors.border, borderRadius: 12,
            paddingHorizontal: 12, paddingVertical: 10, color: colors.text, fontSize: 14,
          }}
        />
        <Pressable
          onPress={() => {
            if (streaming) abortRef.current?.abort();
            else void send();
          }}
          style={{ backgroundColor: streaming ? colors.danger : colors.primary, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 12 }}
        >
          <Ionicons name={streaming ? "stop" : "send"} size={16} color={colors.onPrimary} />
        </Pressable>
      </View>
    </Screen>
  );
}
