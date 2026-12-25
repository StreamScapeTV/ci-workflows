// @dart=3.10
/// Finds the text on screen whose font family nobody loaded: `flutter test`
/// draws it as boxes.
library;

import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';

final _named = <String>{};

/// The families on screen without a font that were not returned before. A text
/// with a loaded family among its fallbacks has one.
List<String> newMissingFamilies(WidgetTester tester) {
  final found = <String>[];

  void look(InlineSpan span, TextStyle? inherited) {
    if (span is! TextSpan) return;
    final style = inherited?.merge(span.style) ?? span.style;
    final family = style?.fontFamily;
    final has = [?family, ...?style?.fontFamilyFallback];
    if ((span.text ?? '').isNotEmpty &&
        family != null &&
        !has.any(loadedFamilies.contains) &&
        _named.add(family)) {
      found.add(family);
    }
    for (final child in span.children ?? const <InlineSpan>[]) {
      look(child, style);
    }
  }

  void visit(RenderObject object) {
    final text = switch (object) {
      RenderParagraph() => object.text,
      RenderEditable() => object.text,
      _ => null,
    };
    if (text != null) look(text, null);
    object.visitChildren(visit);
  }

  visit(tester.binding.renderViews.first);
  return found;
}
