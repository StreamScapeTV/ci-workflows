/// Garden notes: an invented app with just enough for every action of a step.
library;

import 'package:flutter/material.dart';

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
        final name? when name.startsWith('/type/') => TypePage(
          family: name.split('/').last,
          wide: wide,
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
