import { Feather } from '@expo/vector-icons';
import { type ReactNode, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Animated,
  Easing,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  type StyleProp,
  StyleSheet,
  Text,
  View,
  type ViewStyle,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { shortDate } from '../lib/util';
import { useTheme } from '../theme';

export type IconName = keyof typeof Feather.glyphMap;

export function Icon({ name, size = 18, color }: { name: IconName; size?: number; color?: string }) {
  const t = useTheme();
  return <Feather name={name} size={size} color={color ?? t.ink} />;
}

export function IconButton({
  name,
  onPress,
  size = 20,
  color,
  bg,
  disabled,
  label,
  style,
}: {
  name: IconName;
  onPress?: () => void;
  size?: number;
  color?: string;
  bg?: string;
  disabled?: boolean;
  label: string;
  style?: StyleProp<ViewStyle>;
}) {
  const t = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      onPress={onPress}
      disabled={disabled}
      hitSlop={6}
      style={({ pressed }) => [
        styles.iconBtn,
        { backgroundColor: bg ?? (pressed ? t.elev : 'transparent'), opacity: disabled ? 0.4 : pressed && bg ? 0.8 : 1 },
        style,
      ]}
    >
      <Feather name={name} size={size} color={color ?? t.ink} />
    </Pressable>
  );
}

export function Button({
  title,
  onPress,
  kind = 'primary',
  icon,
  disabled,
  busy,
  style,
}: {
  title: string;
  onPress?: () => void;
  kind?: 'primary' | 'ghost' | 'danger';
  icon?: IconName;
  disabled?: boolean;
  busy?: boolean;
  style?: StyleProp<ViewStyle>;
}) {
  const t = useTheme();
  const bg = kind === 'primary' ? t.accent : kind === 'danger' ? t.danger : t.elev;
  const fg = kind === 'primary' ? t.accentInk : kind === 'danger' ? '#fff' : t.ink;
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled || busy}
      style={({ pressed }) => [styles.btn, { backgroundColor: bg, opacity: disabled ? 0.5 : pressed ? 0.85 : 1 }, style]}
    >
      {busy ? <ActivityIndicator size="small" color={fg} /> : icon ? <Feather name={icon} size={16} color={fg} /> : null}
      <Text style={[styles.btnText, { color: fg }]}>{title}</Text>
    </Pressable>
  );
}

export function KindIcon({ kind, size = 14, color }: { kind: string; size?: number; color?: string }) {
  const name: IconName =
    kind === 'conversation' ? 'message-circle' : kind === 'image' ? 'image' : kind === 'pdf' || kind === 'docx' ? 'file-text' : 'edit-3';
  return <Icon name={name} size={size} color={color} />;
}

export function whereLabel(c: { source_kind: string; pages: string[]; at?: string | null }): string {
  if (c.source_kind === 'conversation') return c.at ? `Conversation · ${shortDate(c.at)}` : 'Past conversation';
  if (!c.pages.length) return c.source_kind === 'markdown' ? 'Note' : c.source_kind === 'image' ? 'Image' : c.source_kind.toUpperCase();
  return c.pages.length === 1 ? `Page ${c.pages[0]}` : `Pages ${c.pages[0]}–${c.pages[c.pages.length - 1]}`;
}

/** The assistant's mark: a soft gradient-ish dot that breathes while busy. */
export function Orb({ busy, size = 22 }: { busy?: boolean; size?: number }) {
  const t = useTheme();
  const [v] = useState(() => new Animated.Value(0));
  useEffect(() => {
    if (!busy) {
      v.stopAnimation();
      v.setValue(0);
      return;
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(v, { toValue: 1, duration: 700, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
        Animated.timing(v, { toValue: 0, duration: 700, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [busy, v]);
  const scale = v.interpolate({ inputRange: [0, 1], outputRange: [1, 1.18] });
  const halo = v.interpolate({ inputRange: [0, 1], outputRange: [0, 0.45] });
  return (
    <View style={{ width: size, height: size, alignItems: 'center', justifyContent: 'center' }}>
      <Animated.View
        style={{
          position: 'absolute',
          width: size * 1.5,
          height: size * 1.5,
          borderRadius: size,
          backgroundColor: t.accent,
          opacity: halo,
          transform: [{ scale }],
        }}
      />
      <Animated.View
        style={{
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: t.accent,
          borderWidth: size / 6,
          borderColor: t.accentSoft,
          transform: [{ scale }],
        }}
      />
    </View>
  );
}

export function Toast({ text }: { text: string | null }) {
  const t = useTheme();
  const insets = useSafeAreaInsets();
  if (!text) return null;
  return (
    <View pointerEvents="none" style={[styles.toastWrap, { top: insets.top + 56 }]}>
      <View style={[styles.toast, { backgroundColor: t.ink }]}>
        <Text style={{ color: t.bg, fontSize: 14 }}>{text}</Text>
      </View>
    </View>
  );
}

/** Bottom sheet / full-screen page presented modally. */
export function Sheet({
  visible,
  onClose,
  title,
  right,
  children,
  full,
}: {
  visible: boolean;
  onClose: () => void;
  title: string;
  right?: ReactNode;
  children: ReactNode;
  full?: boolean;
}) {
  const t = useTheme();
  const insets = useSafeAreaInsets();
  return (
    <Modal
      visible={visible}
      animationType="slide"
      presentationStyle={full ? 'fullScreen' : 'pageSheet'}
      onRequestClose={onClose}
    >
      <KeyboardAvoidingView
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        style={{ flex: 1, backgroundColor: t.bg, paddingTop: full ? insets.top : 0 }}
      >
        <View style={[styles.sheetHead, { borderColor: t.line }]}>
          <IconButton name={full ? 'chevron-left' : 'x'} label="Close" onPress={onClose} />
          <Text numberOfLines={1} style={[styles.sheetTitle, { color: t.ink }]}>
            {title}
          </Text>
          <View style={{ minWidth: 36, flexDirection: 'row', justifyContent: 'flex-end' }}>{right}</View>
        </View>
        {children}
      </KeyboardAvoidingView>
    </Modal>
  );
}

export function Pill({ children, color, bg }: { children: ReactNode; color?: string; bg?: string }) {
  const t = useTheme();
  return (
    <View style={[styles.pill, { backgroundColor: bg ?? t.elev }]}>
      <Text style={{ color: color ?? t.muted, fontSize: 11, fontWeight: '600' }}>{children}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  iconBtn: { width: 38, height: 38, borderRadius: 19, alignItems: 'center', justifyContent: 'center' },
  btn: {
    flexDirection: 'row',
    gap: 8,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 16,
    height: 44,
    borderRadius: 12,
  },
  btnText: { fontSize: 15, fontWeight: '600' },
  toastWrap: { position: 'absolute', left: 16, right: 16, alignItems: 'center', zIndex: 50 },
  toast: { paddingHorizontal: 16, paddingVertical: 10, borderRadius: 12, maxWidth: 420 },
  sheetHead: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 8,
    height: 52,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  sheetTitle: { flex: 1, textAlign: 'center', fontSize: 16, fontWeight: '600' },
  pill: { paddingHorizontal: 6, paddingVertical: 2, borderRadius: 6 },
});
