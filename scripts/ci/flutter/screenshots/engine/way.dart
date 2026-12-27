// @dart=3.10
/// Carries the actions of a step out on the open app.
library;

import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'steps.dart';
import 'watch.dart';

/// How long `wait` looks for a text.
const _textLimit = Duration(seconds: 30);

/// How long one action may take, beside its own waiting.
final _actionSeconds =
    int.tryParse(Platform.environment['SHOT_ACTION_SECONDS'] ?? '') ?? 60;

/// After this long without any change, a pending image that leaves no blank spot
/// failed to decode and the app shows something else.
const _stallTime = Duration(seconds: 5);

/// The pending images that were given up on.
var _stalled = 0;

/// Drops the images of the screen that is left, the pending ones too.
void forgetImages() {
  imageCache
    ..clear()
    ..clearLiveImages();
  _stalled = 0;
}

/// Waits until nothing moves and no image is being decoded, at most 20 seconds.
/// An app that turned animations off (`disableAnimations` of the test's
/// accessibility features) says that its screen may go on moving; it is then
/// waited for at most [moving].
Future<void> settle(
  WidgetTester tester, {
  Duration moving = const Duration(seconds: 4),
}) async {
  final mayMove =
      tester.platformDispatcher.accessibilityFeatures.disableAnimations;
  const limit = Duration(seconds: 20);
  final watch = Stopwatch()..start();
  final unchanged = Stopwatch()..start();
  var pending = imageCache.pendingImageCount;
  var quiet = 0;
  while (quiet < 3) {
    await tester.pump(const Duration(milliseconds: 60));
    final moves = tester.binding.hasScheduledFrame;
    final now = imageCache.pendingImageCount;
    if (now != pending || (moves && !mayMove)) unchanged.reset();
    pending = now;
    if (now < _stalled) _stalled = now;
    if (now > _stalled && unchanged.elapsed >= _stallTime && !_blank()) {
      _stalled = now;
      say('     an image does not load: drawn without it');
    }
    final loading = now > _stalled;
    quiet = moves || loading ? 0 : quiet + 1;
    if (mayMove && !loading && watch.elapsed >= moving) return;
    if (quiet < 3 && watch.elapsed >= limit) {
      throw StateError(
        'still ${loading ? 'loading an image' : 'moving'} after '
        '${limit.inSeconds} seconds',
      );
    }
  }
}

/// Whether an image on screen still has nothing to show.
bool _blank() => find
    .byType(RawImage)
    .evaluate()
    .any((element) => (element.widget as RawImage).image == null);

/// Does [actions] in order and hands the name of every `shot` to [shot]. An
/// action that cannot be done, or takes too long, is named in the error.
Future<void> doActions(
  WidgetTester tester,
  List<WayAction> actions,
  Future<void> Function(String name) shot,
) async {
  for (final (i, action) in actions.indexed) {
    final on = action['on'] ?? action['to'] ?? action['text'];
    final named =
        'action ${i + 1} ${action['do']}${on == null ? '' : ' "$on"'}';
    try {
      await inTime(_limitOf(action), () => _perform(tester, action, shot));
    } on Overdue catch (error) {
      throw Overdue('$named: ${error.message}', hung: error.hung);
    } catch (error) {
      throw StateError('$named: ${firstLine(error)}');
    }
  }
}

Duration _limitOf(WayAction action) {
  final own = action['do'] == 'wait' ? action['seconds'] : null;
  return Duration(seconds: _actionSeconds + (own is num ? own.ceil() : 0));
}

Future<void> _perform(
  WidgetTester tester,
  WayAction action,
  Future<void> Function(String name) shot,
) async {
  final problem = wayProblem(action);
  if (problem != null) throw StateError(problem);
  if (action['do'] == 'shot') return shot('${action['name']}');
  await _do(tester, action);
  await settle(tester);
}

Future<void> _do(WidgetTester tester, WayAction action) async {
  final on = action['on'] as String?;
  switch (action['do']) {
    case 'tap':
      await tester.tap((await _reachable(tester, on!)).first);
    case 'long_press':
      await tester.longPress((await _reachable(tester, on!)).first);
    case 'type':
      final field = on == null ? _focused() : await _field(tester, on);
      await tester.enterText(field.first, action['text'] as String);
    case 'scroll':
      if (action['to'] case final String to) {
        await _reachable(tester, to);
      } else {
        await _scrollDown(tester, 600);
      }
    case 'swipe':
      await _swipe(tester, action['direction'] as String, on);
    case 'back':
      await _back(tester);
    case 'wait':
      await _wait(tester, action);
  }
}

/// A quick drag, on [on] or across the middle of the screen.
Future<void> _swipe(WidgetTester tester, String direction, String? on) async {
  final view = tester.view.physicalSize / tester.view.devicePixelRatio;
  final by = switch (direction) {
    'up' => Offset(0, -view.height * 0.6),
    'down' => Offset(0, view.height * 0.6),
    'left' => Offset(-view.width * 0.6, 0),
    _ => Offset(view.width * 0.6, 0),
  };
  final from = on == null
      ? view.center(Offset.zero) - by / 2
      : tester.getCenter((await _reachable(tester, on)).first);
  await tester.flingFrom(from, by, 1000);
}

Future<void> _back(WidgetTester tester) async {
  final open = tester
      .stateList<NavigatorState>(find.byType(Navigator))
      .where((navigator) => navigator.canPop());
  if (open.isEmpty) throw StateError('there is nothing to go back from');
  await open.last.maybePop();
}

Future<void> _wait(WidgetTester tester, WayAction action) async {
  if (action['seconds'] case final num seconds) {
    await tester.pump(Duration(milliseconds: (seconds * 1000).round()));
  }
  if (action['text'] case final String text) {
    final shown = find.textContaining(text);
    final watch = Stopwatch()..start();
    while (shown.evaluate().isEmpty) {
      if (watch.elapsed > _textLimit) {
        throw StateError('not there after ${_textLimit.inSeconds} seconds');
      }
      await tester.pump(const Duration(milliseconds: 200));
    }
  }
}

/// The frontmost vertical list; text fields scroll too and are not meant.
Finder _list() => find.byElementPredicate((element) {
  final widget = element.widget;
  return widget is Scrollable &&
      widget.axisDirection == AxisDirection.down &&
      element.size!.height >= 120;
});

Future<void> _scrollDown(WidgetTester tester, double by) async {
  final list = _list();
  if (list.evaluate().isEmpty) throw StateError('there is no list to scroll');
  await tester.drag(list.last, Offset(0, -by), warnIfMissed: false);
  // A drag ends where it is let go; what still moves is not the list.
  await settle(tester, moving: Duration.zero);
}

/// What [on] names: a test key, a semantics identifier, a text, a tooltip or
/// a label. The list in
/// front is scrolled until one of them is built, and then it into view.
Future<Finder> _reachable(WidgetTester tester, String on) async {
  final candidates = [
    find.byKey(Key(on)),
    find.bySemanticsIdentifier(on),
    find.text(on),
    find.byTooltip(on),
    find.bySemanticsLabel(on),
  ];
  Finder? present() {
    for (final finder in candidates) {
      if (finder.evaluate().isNotEmpty) return finder;
    }
    return null;
  }

  for (var i = 0; i < 25 && present() == null; i++) {
    if (_list().evaluate().isEmpty) break;
    await _scrollDown(tester, 250);
  }
  final found = present() ?? (throw StateError('not on screen'));
  if (found.hitTestable().evaluate().isEmpty) {
    await tester.ensureVisible(found.first);
    await settle(tester, moving: Duration.zero);
  }
  final hit = found.hitTestable();
  return hit.evaluate().isEmpty ? found : hit;
}

/// The text field labelled, hinted or keyed [on]. A field is known by the name
/// of its type, whichever library it comes from.
Future<Finder> _field(WidgetTester tester, String on) async {
  final labelled = find.ancestor(
    of: find.text(on),
    matching: find.byWidgetPredicate(
      (widget) => '${widget.runtimeType}'.endsWith('TextField'),
    ),
  );
  if (labelled.evaluate().isNotEmpty) return labelled;
  final found = await _reachable(tester, on);
  // Scrolling to the label built the field around it.
  return labelled.evaluate().isNotEmpty ? labelled : found;
}

/// The field that has the cursor.
Finder _focused() {
  final focused = find.byWidgetPredicate(
    (widget) => widget is EditableText && widget.focusNode.hasFocus,
  );
  if (focused.evaluate().isEmpty) {
    throw StateError('no field has the cursor; name one with "on"');
  }
  return focused;
}
