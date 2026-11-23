import { type ReactNode, useMemo } from 'react';
import { Linking, StyleSheet, Text } from 'react-native';
import MarkdownDisplay, { type ASTNode, type RenderRules } from 'react-native-markdown-display';
import { useTheme } from '../theme';

const CITE = /\[(\d{1,3})\](?!\()/g;

/** Assistant markdown; `[n]` markers become tappable citation pills. */
export function Markdown({ text, onCite }: { text: string; onCite?: (n: number) => void }) {
  const t = useTheme();
  const source = useMemo(() => text.replace(CITE, '[$1](#cite-$1)'), [text]);

  const style = useMemo(
    () =>
      StyleSheet.create({
        body: { color: t.ink, fontSize: 16, lineHeight: 24 },
        paragraph: { marginTop: 0, marginBottom: 10 },
        heading1: { fontSize: 22, fontWeight: '700', marginTop: 8, marginBottom: 8, color: t.ink },
        heading2: { fontSize: 19, fontWeight: '700', marginTop: 8, marginBottom: 6, color: t.ink },
        heading3: { fontSize: 17, fontWeight: '700', marginTop: 6, marginBottom: 4, color: t.ink },
        strong: { fontWeight: '700' },
        link: { color: t.accent },
        bullet_list: { marginBottom: 8 },
        ordered_list: { marginBottom: 8 },
        list_item: { marginBottom: 4 },
        code_inline: {
          backgroundColor: t.elev,
          color: t.ink,
          borderRadius: 4,
          paddingHorizontal: 4,
          fontFamily: 'Menlo',
          fontSize: 14,
        },
        code_block: {
          backgroundColor: t.elev,
          color: t.ink,
          borderRadius: 10,
          padding: 12,
          fontFamily: 'Menlo',
          fontSize: 13,
          borderWidth: 0,
        },
        fence: {
          backgroundColor: t.elev,
          color: t.ink,
          borderRadius: 10,
          padding: 12,
          fontFamily: 'Menlo',
          fontSize: 13,
          borderWidth: 0,
          marginBottom: 10,
        },
        blockquote: { backgroundColor: t.panel, borderLeftColor: t.line, borderLeftWidth: 3, paddingHorizontal: 10 },
        hr: { backgroundColor: t.line, marginVertical: 10 },
        table: { borderColor: t.line, borderRadius: 6, marginBottom: 10 },
        th: { padding: 6, borderColor: t.line },
        td: { padding: 6, borderColor: t.line },
        tr: { borderColor: t.line },
      }),
    [t],
  );

  const rules = useMemo<RenderRules>(
    () => ({
      link: (node: ASTNode, children: ReactNode[]) => {
        const href = String(node.attributes?.href ?? '');
        const m = /^#cite-(\d+)$/.exec(href);
        if (m) {
          const n = Number(m[1]);
          return (
            <Text
              key={node.key}
              onPress={() => onCite?.(n)}
              style={{
                color: t.accent,
                backgroundColor: t.accentSoft,
                fontSize: 12,
                fontWeight: '700',
              }}
            >
              {` ${n} `}
            </Text>
          );
        }
        return (
          <Text key={node.key} style={{ color: t.accent }} onPress={() => Linking.openURL(href).catch(() => {})}>
            {children}
          </Text>
        );
      },
    }),
    [onCite, t],
  );

  return (
    <MarkdownDisplay style={style} rules={rules}>
      {source}
    </MarkdownDisplay>
  );
}
