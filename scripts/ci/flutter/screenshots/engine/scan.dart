// @dart=3.10
/// Reads the controls of the screen that is open from its semantics tree (Agent
/// State NS-55.12): what it shows, then what appears as it is scrolled down. It
/// only looks and scrolls, and taps nothing. `scan.py` judges what was read.
library;

import 'dart:convert';
import 'dart:io';

import 'package:flutter/rendering.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'picture.dart';
import 'watch.dart';
import 'way.dart';

/// A list longer than this many scrolls is read up to here, and the scan
/// counts it as cut.
const _maxScrolls = 100;

/// The side navigation and the tab bar of an app, by the name of their type.
const _navigation = {
  'NavigationBar',
  'NavigationRail',
  'NavigationDrawer',
  'BottomNavigationBar',
  'CupertinoTabBar',
  'Drawer',
};

/// What opens, closes or changes the tab: safe to tap.
const _openOrClose = {
  'BackButton',
  'CloseButton',
  'DrawerButton',
  'EndDrawerButton',
  'CupertinoNavigationBarBackButton',
  'TabBar',
};

/// What the framework puts around a screen that is no control of the app.
const _noControl = {'ModalBarrier', 'SelectableText'};

/// What was read of the screens of one device, written after each screen.
class Scan {
  Scan(this.file);

  final File file;
  final _screens = <Map<String, Object?>>[];

  /// The screens that could not be drawn or read.
  final failed = <String>{};

  /// Opens the screen at [path] once more and reads it.
  Future<void> read(Drawing drawing, String path, {required bool dark}) async {
    final time = Stopwatch()..start();
    final failure = await drawing.visit(path, dark, () async {
      final (:title, :positions, :ended) = await _positions(drawing.tester);
      _screens.add({
        'path': path,
        'title': title,
        'positions': positions,
        if (!ended) 'cut': true,
      });
      if (!ended) {
        say(
          '     scan ${drawing.device}/$path: the list goes on after '
          '$_maxScrolls scrolls',
        );
      }
    });
    if (failure == null) {
      say('scan ${drawing.device}/$path ${time.elapsedMilliseconds}ms');
    } else {
      failed.add(path);
      say('FAIL ${drawing.device}/$path.png: scan: $failure');
    }
    write();
  }

  void write() => file.writeAsStringSync(
    jsonEncode({'failed': failed.toList(), 'screens': _screens}),
  );
}

typedef _Read = ({String? title, List<Object> positions, bool ended});

Future<_Read> _positions(WidgetTester tester) async {
  String? title;
  final positions = <Object>[];
  for (var scrolls = 0; ; scrolls++) {
    final read = _controls(tester);
    title ??= read.title;
    positions.add(read.controls);
    final list = _mainList(tester);
    if (list == null || list.pixels >= list.maxScrollExtent - 1) {
      return (title: title, positions: positions, ended: true);
    }
    if (scrolls == _maxScrolls) {
      return (title: title, positions: positions, ended: false);
    }
    // A jump, not a drag: nothing is dismissed, refreshed or pressed.
    list.jumpTo(
      (list.pixels + list.viewportDimension * 0.65).clamp(
        list.minScrollExtent,
        list.maxScrollExtent,
      ),
    );
    await settle(tester, moving: Duration.zero);
  }
}

/// The largest part of the screen that scrolls up and down.
ScrollPosition? _mainList(WidgetTester tester) {
  final view = tester.view.physicalSize / tester.view.devicePixelRatio;
  final lists = find
      .byElementPredicate((element) {
        final widget = element.widget;
        return widget is Scrollable &&
            axisDirectionToAxis(widget.axisDirection) == Axis.vertical &&
            element.size!.height > view.height / 3;
      })
      .hitTestable()
      .evaluate();
  double area(Element e) => e.size!.width * e.size!.height;
  Element? largest;
  for (final list in lists) {
    if (largest == null || area(list) > area(largest)) largest = list;
  }
  if (largest == null) return null;
  return ((largest as StatefulElement).state as ScrollableState).position;
}

class _Node {
  _Node(this.node, this.data, this.rect);

  final SemanticsNode node;
  final SemanticsData data;

  /// In logical pixels of the window.
  final Rect rect;

  /// The controls at and below this node.
  final controls = <_Node>[];
  String id = '';

  // The one way to read flags that every SDK the engine runs on has.
  // ignore: deprecated_member_use
  bool has(SemanticsFlag flag) => data.hasFlag(flag);

  bool get disabled =>
      has(SemanticsFlag.hasEnabledState) && !has(SemanticsFlag.isEnabled);

  bool get marked =>
      has(SemanticsFlag.isButton) ||
      has(SemanticsFlag.isTextField) ||
      has(SemanticsFlag.isLink) ||
      has(SemanticsFlag.isSlider) ||
      has(SemanticsFlag.hasCheckedState) ||
      has(SemanticsFlag.hasToggledState);

  bool get pressed =>
      data.hasAction(SemanticsAction.tap) ||
      data.hasAction(SemanticsAction.longPress) ||
      data.hasAction(SemanticsAction.increase) ||
      data.hasAction(SemanticsAction.decrease);
}

/// The controls on screen now, and the title of the screen.
({String? title, List<Object> controls}) _controls(WidgetTester tester) {
  final ratio = tester.view.devicePixelRatio;
  final window = Offset.zero & tester.view.physicalSize / ratio;
  final root = tester
      .binding
      .renderViews
      .first
      .owner!
      .semanticsOwner!
      .rootSemanticsNode!;
  final all = <_Node>[];
  final found = <int, _Node>{};
  String? title;

  List<_Node> walk(SemanticsNode node, Matrix4 above) {
    final transform = node.transform == null
        ? above
        : above.multiplied(node.transform!);
    final read = _Node(
      node,
      node.getSemanticsData(),
      MatrixUtils.transformRect(transform, node.rect),
    );
    all.add(read);
    if (!node.mergeAllDescendantsIntoThisNode) {
      node.visitChildren((child) {
        read.controls.addAll(walk(child, transform));
        return true;
      });
    }
    final seen = read.rect.intersect(window);
    if (title == null &&
        read.has(SemanticsFlag.isHeader) &&
        read.data.label.isNotEmpty) {
      title = firstLine(read.data.label);
    }
    // What only catches taps around other controls, unnamed, is a background.
    final control =
        read.marked ||
        (read.pressed && (read.controls.isEmpty || read.data.label.isNotEmpty));
    if (control &&
        !read.has(SemanticsFlag.isHidden) &&
        seen.width > 1 &&
        seen.height > 1) {
      found[node.id] = read;
      read.controls.add(read);
    }
    return read.controls;
  }

  // The root's own transform is left out: its children scale to the pixels.
  walk(root, Matrix4.diagonal3Values(1 / ratio, 1 / ratio, 1));

  // A control's own identifier, else that of a wrapper around it alone.
  for (final read in all.reversed) {
    final identifier = read.data.identifier;
    if (identifier.isEmpty) continue;
    final one = found[read.node.id] ?? _only(read.controls, read.rect.center);
    if (one != null && one.id.isEmpty) one.id = identifier;
  }

  final navigation = <int>{};
  final safe = <int>{};
  final keyed = <({Set<int> nodes, Offset center, String key, double area})>[];
  for (final element in collectAllElementsFrom(
    tester.binding.rootElement!,
    skipOffstage: true,
  )) {
    final type = '${element.widget.runtimeType}'.split('<').first;
    if (_navigation.contains(type)) navigation.addAll(_nodesOf(element));
    if (_openOrClose.contains(type)) safe.addAll(_nodesOf(element));
    if (_noControl.contains(type)) _nodesOf(element).forEach(found.remove);
    if (element.widget.key case ValueKey<String>(:final value)) {
      if (element.renderObject case final RenderBox box when box.hasSize) {
        keyed.add((
          nodes: _nodesOf(element),
          center: box.localToGlobal(box.size.center(Offset.zero)),
          key: value,
          area: box.size.width * box.size.height,
        ));
      }
    }
  }
  // Without an identifier, the test key the steps find it by; the closest one.
  keyed.sort((a, b) => a.area.compareTo(b.area));
  for (final (:nodes, :center, :key, area: _) in keyed) {
    final one = _only([for (final id in nodes) ?found[id]], center);
    if (one != null && one.id.isEmpty) one.id = key;
  }

  return (
    title: title,
    controls: [
      for (final MapEntry(key: node, value: read) in found.entries)
        {
          'node': node,
          'id': read.id,
          'enabled': !read.disabled,
          'label': read.data.label.isNotEmpty || read.data.tooltip.isNotEmpty,
          'navigation': navigation.contains(node),
          'safe': safe.contains(node),
        },
    ],
  );
}

/// The one control of [controls], when a tap at [center] would reach it.
_Node? _only(List<_Node> controls, Offset center) {
  if (controls.length != 1) return null;
  return controls.first.rect.contains(center) ? controls.first : null;
}

/// The semantics nodes that the render objects of [element] made.
Set<int> _nodesOf(Element element) {
  final found = <int>{};
  void visit(RenderObject object) {
    final node = object.debugSemantics;
    if (node != null && !node.isMergedIntoParent) found.add(node.id);
    object.visitChildren(visit);
  }

  if (element.renderObject case final RenderObject object) visit(object);
  return found;
}
