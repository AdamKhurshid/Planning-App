/** Tiny Markdown renderer for note previews and AI notes (headings, lists,
 * quotes, fenced code, images with alt text, links, inline bold/italics/code).
 * Deliberately dependency-free — RN primitives only. */
import React from "react";
import { Image, Linking, Text, View } from "react-native";

import { colors } from "@/theme";

const INLINE = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|!\[[^\]]*\]\([^)]+\))/g;

function renderInline(text: string, keyBase: string): React.ReactNode[] {
  const parts = text.split(INLINE);
  return parts.filter(Boolean).map((part, i) => {
    const key = `${keyBase}-${i}`;
    const image = /^!\[([^\]]*)\]\(([^)]+)\)$/.exec(part);
    if (image) {
      return (
        <Image
          key={key}
          source={{ uri: image[2].startsWith("http") ? image[2] : `${globalThis.location?.origin ?? ""}${image[2]}` }}
          accessibilityLabel={image[1] || "note image"}
          style={{ width: 220, height: 140, borderRadius: 8, marginVertical: 6 }}
          resizeMode="cover"
        />
      );
    }
    const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
    if (link) {
      return (
        <Text key={key} style={{ color: colors.primary }} onPress={() => void Linking.openURL(link[2])}>
          {link[1]}
        </Text>
      );
    }
    if (part.startsWith("**") && part.endsWith("**")) {
      return <Text key={key} style={{ fontWeight: "700" }}>{part.slice(2, -2)}</Text>;
    }
    if (part.startsWith("*") && part.endsWith("*")) {
      return <Text key={key} style={{ fontStyle: "italic" }}>{part.slice(1, -1)}</Text>;
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return (
        <Text key={key} style={{ fontFamily: "monospace", backgroundColor: colors.bg }}>
          {part.slice(1, -1)}
        </Text>
      );
    }
    return <Text key={key}>{part}</Text>;
  });
}

function renderBlock(lines: string[], keyBase: string): React.ReactNode {
  const first = lines[0];
  if (first.startsWith("```")) {
    const code = lines.slice(1).join("\n");
    return (
      <Text key={keyBase} style={{ fontFamily: "monospace", fontSize: 12, backgroundColor: colors.bg, padding: 10, borderRadius: 8 }}>
        {code}
      </Text>
    );
  }
  const heading = /^(#{1,4})\s+(.*)$/.exec(first);
  if (heading) {
    const size = [22, 18, 16, 15][heading[1].length - 1];
    return (
      <Text key={keyBase} style={{ fontSize: size, fontWeight: "700", color: colors.text, marginTop: 10 }}>
        {renderInline(heading[2], keyBase)}
      </Text>
    );
  }
  if (first.startsWith(">")) {
    return (
      <View key={keyBase} style={{ borderLeftWidth: 3, borderLeftColor: colors.border, paddingLeft: 10, marginVertical: 4 }}>
        <Text style={{ color: colors.muted }}>{renderInline(lines.join(" ").replace(/^>\s?/gm, ""), keyBase)}</Text>
      </View>
    );
  }
  if (/^[-*]\s+/.test(first)) {
    return (
      <View key={keyBase} style={{ marginVertical: 2 }}>
        {lines.filter((l) => /^[-*]\s+/.test(l)).map((l, i) => (
          <Text key={`${keyBase}-li-${i}`} style={{ fontSize: 14, lineHeight: 21 }}>
            {"•  "}
            {renderInline(l.replace(/^[-*]\s+/, ""), `${keyBase}-${i}`)}
          </Text>
        ))}
      </View>
    );
  }
  if (/^\d+\.\s+/.test(first)) {
    return (
      <View key={keyBase} style={{ marginVertical: 2 }}>
        {lines.filter((l) => /^\d+\.\s+/.test(l)).map((l, i) => (
          <Text key={`${keyBase}-ol-${i}`} style={{ fontSize: 14, lineHeight: 21 }}>
            {`${i + 1}.  `}
            {renderInline(l.replace(/^\d+\.\s+/, ""), `${keyBase}-${i}`)}
          </Text>
        ))}
      </View>
    );
  }
  return (
    <Text key={keyBase} style={{ fontSize: 14, lineHeight: 21, color: colors.text, marginTop: 4 }}>
      {renderInline(lines.join("\n"), keyBase)}
    </Text>
  );
}

export function Markdown({ content }: { content: string }) {
  const blocks: React.ReactNode[] = [];
  let buffer: string[] = [];
  const flush = (key: string) => {
    if (buffer.length) {
      blocks.push(renderBlock(buffer, key));
      buffer = [];
    }
  };
  content.split("\n").forEach((line, i) => {
    if (!line.trim()) {
      flush(`b-${i}`);
      return;
    }
    if (/^(#{1,4}\s|>|- |-\s|\*\s|\d+\.\s|```)/.test(line) || buffer[0]?.startsWith("```")) {
      const startNewFence = line.startsWith("```") || buffer[0]?.startsWith("```");
      if (startNewFence && line !== "```" && buffer[0]?.startsWith("```")) {
        buffer.push(line);
        return;
      }
      flush(`b-${i}`);
      buffer = [line];
      if (line === "```") {
        // fence opened and closed on the same iteration cycle
      }
      return;
    }
    buffer.push(line);
  });
  flush("b-end");
  return <View>{blocks}</View>;
}
