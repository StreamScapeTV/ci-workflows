// @dart=3.10
/// Screens are written as routes, `/things/[id]@state`; a picture's path is
/// that without the leading slash, `index` for `/`, and `@dark` last.
library;

final _screen = RegExp(
  r'^(/|(/(?!\.)[A-Za-z0-9_.\[\]+-]+)+)(@(?!(light|dark)(@|$))[A-Za-z0-9_-]+)*$',
);

/// Whether [screen] can be the name of a picture, in its light form.
bool isScreen(String screen) => _screen.hasMatch(screen);

String darkPath(String path) => '$path@dark';

/// A route as typed (`/settings/about`, `/`) in the shape of a path.
String routePath(String route) {
  final path = route.replaceFirst(RegExp('^/+'), '');
  return path.isEmpty || path.startsWith('@') ? 'index$path' : path;
}

/// A route asked for, as the path of its screen and whether it asks for dark,
/// with `@dark` or the older `-dark`.
({String screen, bool dark}) routeLook(String route) {
  final path = routePath(route);
  final screen = path.replaceFirst(RegExp(r'[@-]dark$'), '');
  return (screen: screen, dark: screen != path);
}

/// Whether the screen at [path] is one [route] asks for: that screen alone, or,
/// for a route that only has pictures with a state, each of them.
bool routeWanted(String path, String route, Set<String> listed) =>
    path == route ||
    (!route.contains('@') &&
        !listed.contains(route) &&
        path.startsWith('$route@'));

/// The pictures of one screen: one in each of the [appearances] asked for,
/// else the light one, or the [dark] one a route asks for.
Iterable<({String path, bool dark})> looksOf(
  String path,
  Set<String>? appearances, {
  bool dark = false,
}) => [
  if (appearances?.contains('light') ?? !dark) (path: path, dark: false),
  if (appearances?.contains('dark') ?? dark) (path: path, dark: true),
];
