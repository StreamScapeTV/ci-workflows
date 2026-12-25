/// The screens of Garden notes, how each is opened, and its made-up data.
library;

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:garden_notes/main.dart';

var _opened = 0;

List<String> screens(String device, {required bool whole}) => [
  '/',
  '/plants',
  '/plants@empty',
  '/plants/[id]',
  // A screen only a run that asks for it draws.
  if (!whole) '/pages',
  if (!whole)
    for (final family in ['Menlo', 'monospace', 'Nowhere']) ...[
      '/type/$family',
      '/type/$family@wide',
    ],
  // These two show what a failure does.
  '/broken',
  '/flaky',
];

Future<void> open(WidgetTester tester, String screen) async {
  if (screen == '/flaky') _opened++;
  await tester.pumpWidget(
    screen == '/broken'
        ? Builder(builder: (_) => throw StateError('the pot is broken'))
        : GardenApp(
            start: screen.split('@').first,
            wide: screen.endsWith('@wide'),
            plants: screen.endsWith('@empty') ? const [] : const ['Basil'],
          ),
  );
}

Future<void> close(WidgetTester tester, {required bool failed}) async {
  // Wrong the first time only: the second try draws it.
  if (!failed && _opened == 1) {
    _opened++;
    throw StateError('not ready yet');
  }
}
