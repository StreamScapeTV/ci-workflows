// @dart=3.10
/// Watches the run: every error of the app is kept for the screen that is open,
/// and every part of a screen has its time.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';

import 'devices.dart';

/// How long one that took too long may take to end before nothing can follow
/// it: it still drives the app.
const _grace = Duration(minutes: 5);

/// A line of the job's result.
// ignore: avoid_print
void say(String line) => print(line);

String firstLine(Object error) =>
    '$error'.split('\n').first.replaceFirst('Bad state: ', '');

/// The errors of one try of a screen.
class Tried {
  final errors = <String>[];

  /// What an error does once the try is over.
  void Function(String error) afterwards = (error) =>
      say('     error of a try that was already over: $error');
  var _over = false;

  String? get first => errors.isEmpty ? null : errors.first;

  void add(String error) => _over ? afterwards(error) : errors.add(error);
}

class Watch {
  Watch(this.device);

  final String device;
  Tried? _open;

  /// Runs [body] so that no error of the app ends the test: layout and paint
  /// errors, and those thrown by work nobody waits for. `close` can still see
  /// the first kind with `takeException`.
  Future<void> run(Future<void> Function() body) async {
    final reporter = FlutterError.onError;
    FlutterError.onError = (details) {
      _add(Zone.current, firstLine(details.exception));
      reporter?.call(details);
    };
    final done = Completer<void>();
    runZoned(
      () async {
        DrawingBinding.ensureInitialized().appZone = Zone.current;
        try {
          await body();
          done.complete();
        } catch (error, stack) {
          done.completeError(error, stack);
        }
      },
      zoneSpecification: ZoneSpecification(
        handleUncaughtError: (_, _, zone, error, _) {
          say('     error: ${firstLine(error)}');
          _add(zone, firstLine(error));
        },
      ),
    );
    try {
      await done.future;
    } finally {
      DrawingBinding.ensureInitialized().appZone = null;
      FlutterError.onError = reporter;
    }
  }

  /// Runs a try of a screen in a zone of its own, so that what its work throws
  /// later still has its name. It is no error zone of its own: a future of the
  /// app that failed can be waited for from any screen.
  Future<T> during<T>(Tried tried, Future<T> Function() body) async {
    final binding = DrawingBinding.ensureInitialized();
    final outer = binding.appZone;
    final zone = Zone.current.fork(zoneValues: {#tried: tried});
    _open = tried;
    binding.appZone = zone;
    try {
      return await zone.run(body);
    } finally {
      tried._over = true;
      _open = null;
      binding.appZone = outer;
    }
  }

  void _add(Zone zone, String error) {
    final tried = zone[#tried] as Tried? ?? _open;
    if (tried == null) return say('FAIL $device: $error');
    tried.add(error);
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
