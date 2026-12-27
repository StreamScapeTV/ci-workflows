/// The screens of Garden notes, how each is opened, and its made-up data.
library;

import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:garden_notes/main.dart';

var _opened = 0;
var _screen = '';

/// GARDEN_SCREENS adds screens for one run of the test.
List<String> screens(String device) => [
  '/',
  '/plants',
  '/plants@empty',
  '/plants/[id]',
  // These two show what a failure does.
  '/broken',
  '/flaky',
  if (device == 'ipad') '/tablet',
  for (final screen in (Platform.environment['GARDEN_SCREENS'] ?? '').split(
    ' ',
  ))
    if (screen.isNotEmpty) screen,
];

Future<void> open(WidgetTester tester, String screen) async {
  if (screen == '/flaky') _opened++;
  _screen = screen;
  // A screen that moves for good says so.
  if (screen.endsWith('@declared')) {
    tester.platformDispatcher.accessibilityFeaturesTestValue =
        const FakeAccessibilityFeatures(disableAnimations: true);
  }
  await tester.pumpWidget(
    screen == '/broken'
        ? Builder(builder: (_) => throw StateError('the pot is broken'))
        : GardenApp(
            start: screen == '/controls@empty'
                ? '/controls-empty'
                : screen.split('@').first,
            wide: screen.endsWith('@wide'),
            plants: screen.endsWith('@empty') ? const [] : const ['Basil'],
          ),
  );
}

Future<void> close(WidgetTester tester, {required bool failed}) async {
  if (_screen == '/overflow') {
    debugPrint('close saw ${tester.takeException() != null}');
  }
  // Wrong the first time only: the second try draws it.
  if (!failed && _opened == 1) {
    _opened++;
    throw StateError('not ready yet');
  }
}
