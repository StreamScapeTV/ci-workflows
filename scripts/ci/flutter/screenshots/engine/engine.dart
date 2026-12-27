// @dart=3.10
/// Draws one device of a project's screens with `flutter test` (Agent State
/// NS-55.2). The project's `tools/screenshots/app.dart` says which screens
/// there are and opens them; this does the rest.
library;

import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'devices.dart';
import 'picture.dart';
import 'scan.dart';
import 'screens.dart';
import 'steps.dart';
import 'watch.dart';

/// `screens` of the project's `app.dart`.
typedef Screens = List<String> Function(String device);

/// `screens` of an `app.dart` that asks what the device is: it takes both as
/// optional named parameters.
typedef SizedScreens =
    List<String> Function(String device, {Size size, TargetPlatform platform});

/// Draws the pictures of [device]: every screen, the routes asked for, or the
/// steps of a walkthrough, as the environment of `draw.py` says. With
/// `SHOT_LIST` only the names of its screens are written into that folder, and
/// with `SHOT_SCAN` the controls of the screens that are drawn into that one.
void drawDevice(
  String device, {
  required Screens screens,
  required Open open,
  required Close close,
}) {
  final environment = Platform.environment;
  final binding = DrawingBinding.ensureInitialized();
  // A tap that lands on something else fails its step.
  WidgetController.hitTestWarningShouldBeFatal = true;
  reportFailures(device);

  testWidgets('draw $device', (tester) async {
    binding.framePolicy = LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;
    final shadows = debugDisableShadows;
    debugDisableShadows = false;
    final cursor = EditableText.debugDeterministicCursor;
    EditableText.debugDeterministicCursor = true;
    await loadFonts();
    final drawing = Drawing(
      tester,
      device,
      devices[device]!,
      open: open,
      close: close,
      out: '${environment['SHOT_OUT']}/$device',
    );
    drawing.surface.apply(tester);
    if (environment['SHOT_LIST'] case final String folder) {
      final listing = _Run(drawing, null, environment);
      File('$folder/$device').writeAsStringSync(
        jsonEncode(listing.paths(listing._listed(screens)).toList()),
      );
      drawing.surface.reset(tester);
      debugDisableShadows = shadows;
      EditableText.debugDeterministicCursor = cursor;
      return;
    }
    final named = words(environment['SCREENSHOT_APPEARANCES']).toSet();
    final steps = readStepsAt(environment['SCREENSHOT_STEPS']);
    final run = _Run(drawing, named.isEmpty ? null : named, environment);
    if (environment['SHOT_SCAN'] case final String folder) {
      run.scan = Scan(File('$folder/$device'));
    }
    await drawing.watch.run(
      () => steps == null
          ? run.tour(screens, words(environment['SHOT_ROUTES']))
          : run.walk(screens, steps),
    );
    await tester.pumpWidget(const SizedBox.shrink());
    drawing.surface.reset(tester);
    debugDisableShadows = shadows;
    EditableText.debugDeterministicCursor = cursor;
    // `draw.py` tells a finished device from a broken run.
    run.mark(device);
  }, timeout: Timeout.none);
}

/// Says what failed the run outside of a screen. It is set before the test,
/// which checks that its body leaves it as it was.
void reportFailures(String device) {
  final report = reportTestException;
  reportTestException = (details, description) {
    final where = '${details.stack}'.split('\n').take(8).join(' | ');
    say('FAIL $device: ${firstLine(details.exception)}');
    say('     at $where');
    report(details, description);
  };
}

class _Run {
  _Run(this.drawing, this.appearances, this.environment);

  final Drawing drawing;

  /// The appearances asked for; null draws light, or what a route says.
  final Set<String>? appearances;
  final Map<String, String> environment;

  /// Set when the controls of the screens are read too.
  Scan? scan;

  /// Every screen, or those the [routes] ask for.
  Future<void> tour(Screens screens, List<String> routes) async {
    final listed = paths(_listed(screens));
    final looks = <({String path, bool dark})>{};
    if (routes.isEmpty) {
      for (final path in listed) {
        looks.addAll(looksOf(path, appearances));
      }
    }
    for (final (number, route) in routes.indexed) {
      final asked = routeLook(route);
      for (final path in listed) {
        if (!routeWanted(path, asked.screen, listed)) continue;
        mark('route-$number@${drawing.device}');
        looks.addAll(looksOf(path, appearances, dark: asked.dark));
      }
    }
    // Each screen is read once: in light when it is drawn in both.
    final light = {
      for (final look in looks)
        if (!look.dark) look.path,
    };
    for (final look in looks) {
      final drawn = await drawing.draw(look.path, dark: look.dark);
      if (look.dark && light.contains(look.path)) {
        if (!drawn) scan?.whole = false;
      } else if (drawn) {
        await scan?.read(drawing, look.path, dark: look.dark);
      } else {
        scan?.whole = false;
      }
    }
    scan?.write();
  }

  Future<void> walk(Screens screens, List<WayStep> steps) async {
    // Steps change their screens; a scan reads the screens of a tour alone.
    scan
      ?..whole = false
      ..write();
    final listed = paths(_listed(screens));
    for (final step in steps) {
      mark('asked-${step.step}');
      if (!step.isFor(drawing.device)) continue;
      final route = routeLook(step.place);
      if (!listed.contains(route.screen)) continue;
      mark('drew-${step.step}@${drawing.device}');
      for (final look in looksOf(route.screen, appearances, dark: route.dark)) {
        await drawing.draw(look.path, dark: look.dark, step: step);
      }
    }
  }

  /// What `app.dart` lists for this device.
  List<String> _listed(Screens screens) {
    final Surface(:size, :platform) = drawing.surface;
    return screens is SizedScreens
        ? screens(drawing.device, size: size, platform: platform)
        : screens(drawing.device);
  }

  /// The paths of the screens the project lists; one that cannot be the name
  /// of a picture fails alone.
  Set<String> paths(List<String> listed) {
    final found = <String>{};
    for (final screen in listed) {
      if (isScreen(screen)) {
        found.add(routePath(screen));
      } else {
        say('FAIL ${drawing.device}/$screen: not a route with its state');
        scan?.whole = false;
      }
    }
    return found;
  }

  /// Leaves a mark for `draw.py` to read.
  void mark(String name) {
    if (environment['SHOT_DONE'] case final String done) {
      File('$done/$name').createSync(recursive: true);
    }
  }
}

List<String> words(String? text) => [
  for (final word in (text ?? '').split(' '))
    if (word.isNotEmpty) word,
];
