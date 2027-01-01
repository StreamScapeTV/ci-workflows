/// Garden notes: an invented app with just enough for every action of a step.
library;

import 'dart:async';
import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

class GardenApp extends StatelessWidget {
  const GardenApp({
    required this.start,
    this.plants = const ['Basil'],
    this.wide = false,
    super.key,
  });

  final String start;
  final List<String> plants;

  /// Which letters a [TypePage] shows.
  final bool wide;

  @override
  Widget build(BuildContext context) => MaterialApp(
    theme: ThemeData.light(),
    darkTheme: ThemeData.dark(),
    initialRoute: start,
    onGenerateRoute: (settings) => MaterialPageRoute<void>(
      settings: settings,
      builder: (_) => switch (settings.name) {
        '/' => const HomePage(),
        '/plants' => PlantsPage(plants),
        '/pages' => const SwipePage(),
        // Longer than a scan scrolls; its buttons are far apart.
        '/long' => Scaffold(
          body: ListView.builder(
            itemExtent: 100,
            itemCount: 2000,
            itemBuilder: (_, i) => Semantics(
              identifier: 'row-${i ~/ 100}',
              child: TextButton(onPressed: () {}, child: const Text('Row')),
            ),
          ),
        ),
        '/controls' => ControlsPage(empty: false, menu: settings.name!),
        '/controls-empty' => ControlsPage(empty: true, menu: settings.name!),
        '/overflow' => const OverflowPage(),
        '/unawaited' => const UnawaitedPage(),
        '/on-tap' => const UnawaitedPage(quiet: true),
        '/spinner' => const Scaffold(
          body: Center(child: CircularProgressIndicator()),
        ),
        '/slow' => const PicturePage(Duration(seconds: 3)),
        '/quick' => const PicturePage(Duration.zero),
        '/stuck' => const StuckPage(),
        '/slower' => const PicturePage(Duration(milliseconds: 4500)),
        '/never' => const PicturePage(null),
        '/bad-image' => const BadImagePage(),
        '/late' => const LatePage(),
        '/busy-list' => const BusyListPage(),
        final name? when name.startsWith('/type/') => TypePage(
          family: name.split('/').last,
          wide: wide,
        ),
        // Chinese and Japanese words; the state names the font that has them.
        '/words' => Scaffold(
          body: Text(
            'Plant 植物 カタ',
            style: TextStyle(
              fontFamily: 'Roboto',
              fontFamilyFallback: wide ? const ['Noto Sans CJK'] : null,
            ),
          ),
        ),
        _ => Scaffold(appBar: AppBar(title: const Text('One plant'))),
      },
    ),
  );
}

/// A few letters in one font family: narrow ones or wide ones, which a font
/// draws differently and the box glyph does not.
class TypePage extends StatelessWidget {
  const TypePage({required this.family, required this.wide, super.key});

  final String family;
  final bool wide;

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Center(
      child: Text(
        wide ? 'WWWWWW' : 'iiiiii',
        style: TextStyle(fontFamily: family, fontSize: 40),
      ),
    ),
  );
}

class HomePage extends StatefulWidget {
  const HomePage({super.key});

  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  var _note = '';
  var _held = false;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Garden')),
    body: ListView(
      children: [
        const TextField(decoration: InputDecoration(labelText: 'Note')),
        TextButton(
          onPressed: () => setState(() => _note = 'Watered'),
          child: const Text('Water'),
        ),
        GestureDetector(
          onLongPress: () => setState(() => _held = true),
          child: const ListTile(title: Text('Hold me')),
        ),
        Text(_note),
        if (_held) const Text('Held'),
        IconButton(
          tooltip: 'Open plants',
          icon: const Icon(Icons.list),
          onPressed: () => Navigator.of(context).pushNamed('/plants'),
        ),
        const SizedBox(height: 1500),
        const TextField(decoration: InputDecoration(labelText: 'Last note')),
        const Text('The end', key: Key('end')),
      ],
    ),
  );
}

class PlantsPage extends StatelessWidget {
  const PlantsPage(this.plants, {super.key});

  final List<String> plants;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Plants')),
    body: plants.isEmpty
        ? const Center(child: Text('Nothing planted'))
        : ListView(
            children: [
              for (final plant in plants) ListTile(title: Text(plant)),
            ],
          ),
  );
}

/// One control of each kind a scan tells apart, with a navigation bar.
class ControlsPage extends StatelessWidget {
  const ControlsPage({required this.empty, required this.menu, super.key});

  final bool empty;
  final String menu;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Controls')),
    bottomNavigationBar: NavigationBar(
      destinations: const [
        NavigationDestination(
          key: Key('nav-home'),
          icon: Icon(Icons.home),
          label: 'Home',
        ),
        NavigationDestination(
          key: Key('nav-plants'),
          icon: Icon(Icons.list),
          label: 'Plants',
        ),
      ],
    ),
    body: ListView(
      children: empty
          ? [
              TextButton(
                key: const Key('add'),
                onPressed: () {},
                child: const Text('Add a plant'),
              ),
            ]
          : [
              Semantics(
                identifier: 'water',
                child: TextButton(
                  onPressed: () {},
                  child: const Text('Water now'),
                ),
              ),
              TextButton(onPressed: () {}, child: const Text('Nameless')),
              const TextButton(
                key: Key('feed'),
                onPressed: null,
                child: Text('Feed'),
              ),
              IconButton(
                key: const Key('delete-plant'),
                tooltip: 'Delete',
                icon: const Icon(Icons.delete),
                onPressed: () => throw StateError('a scan tapped Delete'),
              ),
              const SizedBox(height: 1500),
              Semantics(
                identifier: 'remind',
                child: Switch(value: true, onChanged: (_) {}),
              ),
            ],
    ),
  );
}

/// Three pages side by side, the middle one over three pages one above the
/// other: a swipe of each direction lands somewhere else.
class SwipePage extends StatefulWidget {
  const SwipePage({super.key});

  @override
  State<SwipePage> createState() => _SwipePageState();
}

class _SwipePageState extends State<SwipePage> {
  final _across = PageController(initialPage: 1);
  final _down = PageController(initialPage: 1);

  @override
  Widget build(BuildContext context) => Scaffold(
    body: PageView(
      controller: _across,
      children: [
        const Center(child: Text('Left page')),
        PageView(
          controller: _down,
          scrollDirection: Axis.vertical,
          children: const [
            Center(child: Text('Top page')),
            Center(child: Text('Middle page')),
            Center(child: Text('Bottom page')),
          ],
        ),
        const Center(child: Text('Right page')),
      ],
    ),
  );
}

/// A row wider than any screen: a layout error.
class OverflowPage extends StatelessWidget {
  const OverflowPage({super.key});

  @override
  Widget build(BuildContext context) =>
      const Scaffold(body: Row(children: [SizedBox(width: 5000, height: 20)]));
}

/// Calls a plugin that is not there and does not wait for it.
class UnawaitedPage extends StatefulWidget {
  const UnawaitedPage({this.quiet = false, super.key});

  /// Calls only when the button is tapped.
  final bool quiet;

  @override
  State<UnawaitedPage> createState() => _UnawaitedPageState();
}

class _UnawaitedPageState extends State<UnawaitedPage> {
  @override
  void initState() {
    super.initState();
    if (!widget.quiet) {
      unawaited(const MethodChannel('garden/missing').invokeMethod('water'));
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Center(
      child: TextButton(
        onPressed: () => unawaited(
          const MethodChannel('garden/missing').invokeMethod('feed'),
        ),
        child: const Text('Feed'),
      ),
    ),
  );
}

/// Takes twelve seconds to say whether it can be left.
class StuckPage extends StatelessWidget {
  const StuckPage({super.key});

  @override
  Widget build(BuildContext context) => WillPopScope(
    onWillPop: () async {
      debugPrint('asked to leave');
      await Future<void>.delayed(const Duration(seconds: 12));
      return true;
    },
    child: const Scaffold(body: Center(child: Text('Stuck'))),
  );
}

/// One picture that takes [delay] to decode.
class PicturePage extends StatelessWidget {
  const PicturePage(this.delay, {super.key});

  final Duration? delay;

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Center(
      child: Image(image: LateImage(delay), width: 200, height: 200),
    ),
  );
}

class LateImage extends ImageProvider<LateImage> {
  const LateImage(this.delay);

  /// Null: the picture never comes.
  final Duration? delay;

  @override
  Future<LateImage> obtainKey(ImageConfiguration configuration) =>
      SynchronousFuture(this);

  @override
  ImageStreamCompleter loadImage(LateImage key, ImageDecoderCallback decode) =>
      OneFrameImageStreamCompleter(_paint());

  Future<ImageInfo> _paint() async {
    final wait = delay;
    if (wait == null) return Completer<ImageInfo>().future;
    await Future<void>.delayed(wait);
    final recorder = ui.PictureRecorder();
    Canvas(recorder).drawColor(const Color(0xFF2E7D32), BlendMode.src);
    final image = await recorder.endRecording().toImage(8, 8);
    return ImageInfo(image: image);
  }

  @override
  bool operator ==(Object other) => other is LateImage && other.delay == delay;

  @override
  int get hashCode => delay.hashCode;
}

/// Data that is no picture, which the page handles.
class BadImagePage extends StatelessWidget {
  const BadImagePage({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Center(
      child: Image.memory(
        Uint8List.fromList([1, 2, 3]),
        errorBuilder: (_, _, _) => const Text('No picture'),
      ),
    ),
  );
}

/// Work that fails two seconds after the page was opened.
class LatePage extends StatefulWidget {
  const LatePage({super.key});

  @override
  State<LatePage> createState() => _LatePageState();
}

class _LatePageState extends State<LatePage> {
  @override
  void initState() {
    super.initState();
    Timer(const Duration(seconds: 2), () => throw StateError('late water'));
  }

  @override
  Widget build(BuildContext context) =>
      const Scaffold(body: Center(child: Text('Waiting')));
}

/// A long list under a bar that never stops.
class BusyListPage extends StatelessWidget {
  const BusyListPage({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Column(
      children: [
        const LinearProgressIndicator(),
        Expanded(
          child: ListView(
            children: const [
              SizedBox(height: 2500),
              Text('The end', key: Key('end')),
            ],
          ),
        ),
      ],
    ),
  );
}
