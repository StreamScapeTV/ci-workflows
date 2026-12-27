// @dart=3.10
/// One picture: open the screen, do the step, take it, close. A screen that
/// fails gets one more try and leaves no picture.
library;

import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';
import 'missing_fonts.dart';
import 'screens.dart';
import 'steps.dart';
import 'watch.dart';
import 'way.dart';

/// How long `open`, `close` and the picture of a screen may each take.
const _limit = Duration(seconds: 90);

/// `open` and `close` of the project's `app.dart`.
typedef Open = Future<void> Function(WidgetTester tester, String screen);
typedef Close =
    Future<void> Function(WidgetTester tester, {required bool failed});

typedef _Result = ({
  String? failure,
  bool again,
  Set<String> shots,
  Tried tried,
});

class Drawing {
  Drawing(
    this.tester,
    this.device,
    this.surface, {
    required this.open,
    required this.close,
    required this.out,
  });

  final WidgetTester tester;
  final String device;
  final Surface surface;
  final Open open;
  final Close close;

  /// The folder of this device's pictures.
  final String out;

  /// Gives each try the errors of its own work.
  late final watch = Watch(device);

  /// Set when a try did not end even long after its time was up.
  var _hung = false;

  /// Opens the screen at [path] without taking a picture, for [body] to read;
  /// the failure, else null. `close` hears `failed`: nothing is to be checked.
  Future<String?> visit(
    String path,
    bool dark,
    Future<void> Function() body,
  ) async {
    if (_hung) return 'not read: an earlier screen hung';
    final tried = Tried();
    return watch.during(tried, () async {
      String? failure;
      var overdue = false;
      try {
        await inTime(_limit, () => _open(path, dark));
        await inTime(_limit, body);
      } on Overdue catch (error) {
        failure = error.message;
        overdue = true;
        _hung = error.hung;
      } catch (error) {
        failure = firstLine(error);
      }
      if (!_hung) await _discard();
      if (!_hung) await _leave();
      debugDefaultTargetPlatformOverride = surface.platform;
      return overdue ? failure : tried.first ?? failure;
    });
  }

  /// Draws the screen at [path], or does [step] there, says what came of it,
  /// and whether it was drawn.
  Future<bool> draw(String path, {required bool dark, WayStep? step}) async {
    final name = dark ? darkPath(path) : path;
    final of = step == null ? '' : 'step ${step.step}: ';
    final time = Stopwatch()..start();
    // No picture of an earlier run stays beside a failure.
    _delete(step?.shotsOf(path, dark: dark) ?? [name]);
    var result = await _try(path, dark, step);
    if (result.again && !_hung) result = await _try(path, dark, step);
    if (result.failure case final failure?) {
      say('FAIL $device/$name.png: $of$failure');
      return false;
    } else {
      for (final shot in result.shots) {
        say('ok   $device/$shot.png ${time.elapsedMilliseconds}ms');
      }
      _failLater(result.tried, name, of, result.shots);
    }
    return true;
  }

  /// The work of a screen that was drawn may still fail, after it was left.
  void _failLater(Tried tried, String name, String of, Set<String> shots) {
    var said = false;
    tried.afterwards = (error) {
      if (said) return;
      said = true;
      _delete(shots);
      say('FAIL $device/$name.png: $of$error (after the screen was left)');
    };
  }

  void _delete(Iterable<String> names) {
    for (final name in names) {
      final file = File('$out/$name.png');
      if (file.existsSync()) file.deleteSync();
    }
  }

  Future<_Result> _try(String path, bool dark, WayStep? step) async {
    final tried = Tried();
    if (_hung) {
      const failure = 'not drawn: an earlier screen hung';
      return (failure: failure, again: false, shots: <String>{}, tried: tried);
    }
    return watch.during(tried, () => _draw(tried, path, dark, step));
  }

  Future<_Result> _draw(
    Tried tried,
    String path,
    bool dark,
    WayStep? step,
  ) async {
    final shots = <String>{};
    String? failure;
    var overdue = false;
    var closed = false;
    try {
      await inTime(_limit, () => _open(path, dark));
      await _take(tried, path, dark, step, shots);
      await inTime(_limit, () => close(tester, failed: false));
      closed = true;
    } on Overdue catch (error) {
      failure = error.message;
      overdue = true;
      _hung = error.hung;
    } catch (error) {
      failure = firstLine(error);
    }
    if (!closed && !_hung) await _discard();
    if (!_hung) await _leave();
    if (!overdue) failure = tried.first ?? failure;
    debugDefaultTargetPlatformOverride = surface.platform;
    if (failure != null) _delete(shots);
    return (
      failure: failure,
      again: failure != null && !overdue,
      shots: shots,
      tried: tried,
    );
  }

  /// Lets the app throw its data away after a try that failed.
  Future<void> _discard() async {
    try {
      await inTime(_limit, () => close(tester, failed: true));
    } catch (error) {
      say('     $device: close after a failed screen: ${firstLine(error)}');
    }
  }

  /// Takes the app off the screen: what it still has to say belongs to it.
  Future<void> _leave() async {
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump(const Duration(milliseconds: 100));
    tester.takeException();
    forgetImages();
  }

  Future<void> _open(String path, bool dark) async {
    surface.apply(tester, dark: dark);
    await open(tester, path == 'index' ? '/' : _screen(path));
    await settle(tester);
  }

  /// The screen as `app.dart` lists it.
  String _screen(String path) =>
      path.startsWith('index@') ? '/${path.substring(5)}' : '/$path';

  Future<void> _take(
    Tried tried,
    String path,
    bool dark,
    WayStep? step,
    Set<String> shots,
  ) async {
    Future<void> capture(String name) async {
      _check(tried, name);
      final file = File('$out/$name.png')..parent.createSync(recursive: true);
      // A picture appears whole or not at all.
      final part = File('${file.path}.part')
        ..writeAsBytesSync(await renderPng(tester, surface));
      part.renameSync(file.path);
      shots.add(name);
    }

    if (step != null) {
      await doActions(
        tester,
        step.actions,
        (shot) => capture(step.shotOf(shot, path, dark: dark)),
      );
    }
    // Without a shot among the actions, the end is the route's picture.
    if (shots.isEmpty) {
      await inTime(_limit, () => capture(dark ? darkPath(path) : path));
    }
  }

  /// What would make a picture wrong.
  void _check(Tried tried, String name) {
    if (tried.first case final error?) throw StateError(error);
    if (missingFamilies(tester) case final missing when missing.isNotEmpty) {
      throw StateError(
        'there is no font for the family "${missing.join('", "')}": its text '
        'would be drawn as boxes',
      );
    }
    if (tester.binding.hasScheduledFrame) {
      say('     $device/$name.png: taken while it moves (animations off)');
    }
  }
}
