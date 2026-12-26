// @dart=3.10
/// Finds the text on screen whose font family nobody loaded: `flutter test`
/// draws it as boxes.
library;

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';

/// The families on screen without a font. A text with a loaded family among its
/// fallbacks has one.
Set<String> missingFamilies(WidgetTester tester) {
  final found = <String>{};

  void check(String text, TextStyle? style) {
    final family = style?.fontFamily;
    if (text.isEmpty || family == null) return;
    final has = [family, ...?style?.fontFamilyFallback];
    if (!has.any(loadedFamilies.contains)) found.add(family);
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
    check(field.controller.text, field.style);
  }
  return found;
}
