// @dart=3.10
/// A step of a walkthrough (Agent State NS-55.8), as `SCREENSHOT_STEPS` lists
/// it: a route and what to do there.
library;

import 'dart:convert';
import 'dart:io';

import 'screens.dart';

typedef WayAction = Map<String, dynamic>;

const _directions = ['up', 'down', 'left', 'right'];

/// Words in lower case with single `_`, at most 64 characters.
final _shotName = RegExp(r'^(?=.{1,64}$)[a-z0-9]+(_[a-z0-9]+)*$');

class WayStep {
  const WayStep({
    required this.step,
    required this.route,
    this.actions = const [],
    this.state,
    this.device,
    this.target,
  });

  factory WayStep.fromJson(Map<String, dynamic> json) {
    final step = json['step'];
    final route = json['route'];
    if (step is! int || route is! String || route.isEmpty) {
      throw const FormatException('A step needs "step" and "route"');
    }
    return WayStep(
      step: step,
      route: route,
      actions: [
        for (final action in json['actions'] as List? ?? const [])
          (action as Map).cast<String, dynamic>(),
      ],
      state: json['state'] as String?,
      device: json['device'] as String?,
      target: json['target'] as String?,
    );
  }

  final int step;
  final String route;
  final List<WayAction> actions;
  final String? state;

  /// The one device the step is pictured on; null for every device.
  final String? device;

  /// `android`, `ios`, `macos`, ...; null for every target.
  final String? target;

  /// Whether the step is pictured on [on].
  bool isFor(String on) =>
      (device == null || device == on) &&
      switch (target) {
        null => true,
        'ios' => on == 'iphone' || on == 'ipad',
        'android' => on.startsWith('android'),
        final other => on == other,
      };

  /// The route as a path, with [state] when it does not carry one itself.
  String get place {
    final (:screen, :dark) = routeLook(route);
    if (state == null || screen.contains('@')) return routePath(route);
    return dark ? darkPath('$screen@$state') : '$screen@$state';
  }

  /// The pictures this step gives of the screen at [screen].
  List<String> shotsOf(String screen, {required bool dark}) {
    final shots = [
      for (final action in actions)
        if (action['do'] == 'shot' && wayProblem(action) == null)
          shotOf('${action['name']}', screen, dark: dark),
    ];
    if (shots.isNotEmpty) return shots;
    return [dark ? darkPath(screen) : screen];
  }

  /// The picture of the shot [name] of the screen at [screen]:
  /// `<route>@<step>-<shot>`, `@dark` last.
  String shotOf(String name, String screen, {required bool dark}) {
    final path = '$screen@$step-$name';
    return dark ? darkPath(path) : path;
  }
}

/// The steps of the file at [path]; null when none is named.
List<WayStep>? readStepsAt(String? path) => path == null || path.isEmpty
    ? null
    : [
        for (final step in jsonDecode(File(path).readAsStringSync()) as List)
          WayStep.fromJson((step as Map).cast<String, dynamic>()),
      ];

/// What is wrong with [action] before it is tried, else null.
String? wayProblem(WayAction action) {
  final what = action['do'];
  return switch (what) {
    'tap' || 'long_press' when action['on'] is! String => '"$what" needs "on"',
    'type' when action['text'] is! String => '"type" needs "text"',
    'swipe' when !_directions.contains(action['direction']) =>
      '"swipe" needs a "direction": ${_directions.join(', ')}',
    'wait' when action['seconds'] is! num && action['text'] is! String =>
      '"wait" needs "seconds" or "text"',
    'shot' when !_shotName.hasMatch('${action['name']}') =>
      '"shot" needs a "name" of lower-case words with single _',
    'tap' ||
    'long_press' ||
    'type' ||
    'scroll' ||
    'swipe' ||
    'back' ||
    'wait' ||
    'shot' => null,
    _ => 'there is no action "$what"',
  };
}
