// @dart=3.10
/// Finds the text on screen that `flutter test` draws as boxes: a font family
/// nobody loaded, or a character no font of the text has.
library;

import 'dart:typed_data';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';

/// What would be drawn as boxes on screen, in words, or null. A text with a
/// loaded family among its fallbacks has one.
String? missingFont(WidgetTester tester) {
  final families = <String>{};
  final characters = <int>{};

  void check(String text, TextStyle? style) {
    final family = style?.fontFamily;
    if (text.isEmpty || family == null) return;
    final fonts = [
      for (final name in [family, ...?style?.fontFamilyFallback])
        ...?loadedFonts[name],
    ];
    if (fonts.isEmpty) {
      families.add(family);
      return;
    }
    characters.addAll(
      text.runes.where(
        (rune) => !_unseen(rune) && !fonts.any((font) => hasGlyph(font, rune)),
      ),
    );
  }

  void look(InlineSpan span, TextStyle? inherited) {
    if (span is! TextSpan) return;
    final style = inherited?.merge(span.style) ?? span.style;
    check(span.text ?? '', style);
    for (final child in span.children ?? const <InlineSpan>[]) {
      look(child, style);
    }
  }

  for (final widget in tester.widgetList<RichText>(find.byType(RichText))) {
    look(widget.text, null);
  }
  for (final field in tester.widgetList<EditableText>(
    find.byType(EditableText),
  )) {
    if (!field.obscureText) check(field.controller.text, field.style);
  }
  if (families.isNotEmpty) {
    return 'there is no font for the family "${families.join('", "')}": its '
        'text would be drawn as boxes';
  }
  if (characters.isEmpty) return null;
  return 'no font of its text has "${String.fromCharCodes(characters)}", which '
      'would be drawn as boxes; name a font that has them in the style\'s '
      'fontFamilyFallback (the drawing loads "Noto Sans CJK")';
}

final _space = RegExp(r'\s');

/// Characters that draw nothing: controls, spaces, joiners and selectors.
bool _unseen(int rune) =>
    rune < 0x20 ||
    (rune >= 0x7f && rune < 0xa0) ||
    rune == 0xad ||
    rune == 0x34f ||
    (rune >= 0x200b && rune <= 0x200f) ||
    (rune >= 0x2028 && rune <= 0x202e) ||
    (rune >= 0x2060 && rune <= 0x206f) ||
    (rune >= 0xfe00 && rune <= 0xfe0f) ||
    (rune >= 0xe0000 && rune <= 0xe0fff) ||
    rune == 0xfffc ||
    _space.hasMatch(String.fromCharCode(rune));

/// Whether the character map of the font file has a glyph for [rune]. A file
/// this cannot read (a collection, another format of the map) has every one.
bool hasGlyph(ByteData font, int rune) {
  int u16(int at) => font.getUint16(at);
  int u32(int at) => font.getUint32(at);

  if (u32(0) == 0x74746366) return true; // 'ttcf'
  var map = 0;
  for (var i = 0; i < u16(4); i++) {
    if (u32(12 + 16 * i) == 0x636d6170) map = u32(20 + 16 * i); // 'cmap'
  }
  if (map == 0) return true;
  var read = false;
  for (var i = 0; i < u16(map + 2); i++) {
    final platform = u16(map + 4 + 8 * i);
    // Unicode, or Windows with Unicode (1, 10); a symbol map is not read.
    if (platform != 0 && (platform != 3 || u16(map + 6 + 8 * i) == 0)) continue;
    final table = map + u32(map + 8 + 8 * i);
    switch (u16(table)) {
      case 4:
        read = true;
        if (rune > 0xffff) break;
        final size = u16(table + 6);
        for (var end = table + 14; end < table + 14 + size; end += 2) {
          if (rune > u16(end)) continue;
          final start = u16(end + size + 2);
          if (rune < start) break;
          final delta = u16(end + 2 * size + 2);
          final at = end + 3 * size + 2;
          final offset = u16(at);
          final glyph = offset == 0 ? rune : u16(at + offset + 2 * (rune - start));
          if (offset != 0 && glyph == 0) break;
          if ((glyph + delta) & 0xffff != 0) return true;
          break;
        }
      case 12:
        read = true;
        for (var group = 0; group < u32(table + 12); group++) {
          final at = table + 16 + 12 * group;
          if (rune >= u32(at) && rune <= u32(at + 4)) return true;
        }
    }
  }
  return !read;
}
