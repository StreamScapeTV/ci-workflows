// @dart=3.10
/// Watches the run: every error of the app is kept for the screen that is open,
/// and every part of a screen has its time.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';

/// How long one that took too long may take to end before nothing can follow
/// it: it still drives the app.
const _grace = Duration(minutes: 5);

/// A line of the job's result.
// ignore: avoid_print
void say(String line) => print(line);

String firstLine(Object error) =>
    '$error'.split('\n').first.replaceFirst('Bad state: ', '');

class Watch {
  final _errors = <String>[];

  /// The first error since [clear].
  String? get first => _errors.isEmpty ? null : _errors.first;

  void clear() => _errors.clear();

  /// Runs [body] so that no error of the app ends the test: layout and paint
  /// errors, and those thrown by work nobody waits for. `close` can still see
  /// the first kind with `takeException`.
  Future<void> run(WidgetTester tester, Future<void> Function() body) async {
    final reporter = FlutterError.onError;
    FlutterError.onError = (details) {
      _errors.add(firstLine(details.exception));
      reporter?.call(details);
    };
    final done = Completer<void>();
    runZonedGuarded(
      () async {
        // A frame's errors go to the zone that asked for the frames: this one.
        _takeFrames(tester);
        try {
          await body();
          done.complete();
        } catch (error, stack) {
          done.completeError(error, stack);
        }
      },
      (error, _) {
        _errors.add(firstLine(error));
        say('     error: ${firstLine(error)}');
      },
    );
    try {
      await done.future;
    } finally {
      _takeFrames(tester);
      FlutterError.onError = reporter;
    }
  }

  /// The engine calls a frame in the zone its callback was set in.
  void _takeFrames(WidgetTester tester) {
    final dispatcher = tester.platformDispatcher;
    final begin = dispatcher.onBeginFrame;
    final draw = dispatcher.onDrawFrame;
    dispatcher
      ..onBeginFrame = begin
      ..onDrawFrame = draw;
  }
}

/// A part of a screen that ran out of time; the screen is not tried again.
class Overdue implements Exception {
  Overdue(this.message, {required this.hung});

  final String message;

  /// It did not end even long after: nothing can follow it.
  final bool hung;

  @override
  String toString() => message;
}

/// Runs [body], which may take [limit].
Future<void> inTime(Duration limit, Future<void> Function() body) async {
  final work = body();
  var tooLong = false;
  await work.timeout(limit, onTimeout: () => tooLong = true);
  if (!tooLong) return;
  var hung = false;
  // Going on beside it would fail every later screen with "Guarded function
  // conflict".
  try {
    await work.timeout(_grace, onTimeout: () => hung = true);
  } catch (_) {
    // It failed late; the run can go on.
  }
  throw Overdue('took more than ${limit.inSeconds} seconds', hung: hung);
}
