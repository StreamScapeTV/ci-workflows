// @dart=3.10
/// One picture: open the screen, do the step, take it, close. A screen that
/// fails gets one more try and leaves no picture.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';
import 'missing_fonts.dart';
import 'screens.dart';
import 'steps.dart';
import 'way.dart';

/// How long one try may take, and how long one that took longer may take to
/// end before nothing can follow it.
const _limit = Duration(seconds: 90);
const _grace = Duration(minutes: 5);

/// `open` and `close` of the project's `app.dart`.
typedef Open = Future<void> Function(WidgetTester tester, String screen);
typedef Close =
    Future<void> Function(WidgetTester tester, {required bool failed});

/// A line of the job's result.
// ignore: avoid_print
void say(String line) => print(line);

String firstLine(Object error) =>
    '$error'.split('\n').first.replaceFirst('Bad state: ', '');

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

  /// Set when a try did not end even long after its time was up. It still
  /// drives the app, so nothing can follow it.
  var _hung = false;

  /// Draws the screen at [path], or does [step] there, and says what came of
  /// it.
  Future<void> draw(String path, {required bool dark, WayStep? step}) async {
    final name = dark ? darkPath(path) : path;
    final watch = Stopwatch()..start();
    var result = await _try(path, dark, step);
    if (result.failure != null && !_hung) {
      result = await _try(path, dark, step);
    }
    if (result.failure case final failure?) {
      final of = step == null ? '' : 'step ${step.step}: ';
      say('FAIL $device/$name.png: $of$failure');
    } else {
      for (final shot in result.shots) {
        say('ok   $device/$shot.png ${watch.elapsedMilliseconds}ms');
      }
    }
  }

  Future<({String? failure, Set<String> shots})> _try(
    String path,
    bool dark,
    WayStep? step,
  ) async {
    if (_hung) {
      return (failure: 'not drawn: an earlier screen hung', shots: <String>{});
    }
    final shots = <String>{};
    final reporter = FlutterError.onError;
    // What the app reports does not fail a screen: an error box does, and
    // `close` says what else is wrong.
    FlutterError.onError = (details) {};
    String? failure;
    var closed = false;
    try {
      await _guarded(() async {
        await _open(path, dark);
        await _take(path, dark, step, shots);
        await close(tester, failed: false);
        closed = true;
      });
    } catch (error) {
      failure = firstLine(error);
    }
    if (!closed && !_hung) await _discard();
    FlutterError.onError = reporter;
    tester.takeException();
    debugDefaultTargetPlatformOverride = surface.platform;
    if (failure != null) {
      for (final shot in shots) {
        final file = File('$out/$shot.png');
        if (file.existsSync()) file.deleteSync();
      }
    }
    return (failure: failure, shots: shots);
  }

  /// Lets the app throw its data away after a try that failed.
  Future<void> _discard() async {
    try {
      await _guarded(() => close(tester, failed: true));
    } catch (error) {
      say('     $device: close after a failed screen: ${firstLine(error)}');
    }
  }

  Future<void> _open(String path, bool dark) async {
    // The earlier app goes first: nothing of it is left in the next.
    await tester.pumpWidget(const SizedBox.shrink());
    surface.apply(tester, dark: dark);
    await open(tester, path == 'index' ? '/' : _screen(path));
    await settle(tester);
  }

  /// The screen as `app.dart` lists it.
  String _screen(String path) =>
      path.startsWith('index@') ? '/${path.substring(5)}' : '/$path';

  Future<void> _take(
    String path,
    bool dark,
    WayStep? step,
    Set<String> shots,
  ) async {
    Future<void> capture(String name) async {
      if (find.byType(ErrorWidget).evaluate().isNotEmpty) {
        final box = tester.widget<ErrorWidget>(find.byType(ErrorWidget).first);
        throw StateError('the screen threw: ${firstLine(box.message)}');
      }
      for (final family in newMissingFamilies(tester)) {
        say(
          'FONT $device/$name.png: there is no font for the family '
          '"$family": its text is drawn as boxes',
        );
      }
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
    if (shots.isEmpty) await capture(dark ? darkPath(path) : path);
  }

  /// Runs [body], keeping errors thrown outside its own futures.
  Future<void> _guarded(Future<void> Function() body) {
    final done = Completer<void>();
    runZonedGuarded(() async {
      try {
        await body();
        done.complete();
      } catch (error, stack) {
        done.completeError(error, stack);
      }
    }, (error, _) => say('     $device: ${firstLine(error)}'));
    return done.future.timeout(
      _limit,
      onTimeout: () async {
        // Going on beside a try that still drives the app would fail every
        // later one with "Guarded function conflict".
        try {
          await done.future.timeout(_grace);
        } on TimeoutException {
          _hung = true;
        } catch (_) {
          // It failed late; the run can go on.
        }
        throw TimeoutException('took more than ${_limit.inSeconds} seconds');
      },
    );
  }
}
